from __future__ import annotations

import asyncio
import logging

from telegram import BotCommand, Update
from telegram.error import InvalidToken, TelegramError
from telegram.ext import Application, ContextTypes
from telegram.ext import AIORateLimiter

from app.ai.content_generator import ContentGenerator
from app.ai.registry import ProviderRegistry
from app.academic_projects import AcademicProjectRepository
from app.config import get_settings
from app.crm import CRMRepository
from app.crm.worker import CRMFollowupWorker
from app.database.client import SupabaseDatabase
from app.database.repositories import AnalyticsRepository, ContentRepository, SettingsRepository
from app.logging_config import configure_logging
from app.marketing.calendar import CalendarPlanner
from app.publishing.worker import PublishingWorker
from app.referrals import ReferralService
from app.referrals.worker import ReferralLifecycleWorker
from app.telegram.handlers import register_handlers
from app.telegram.access import TelegramAccess
from app.wallet import SystemCoinWalletService
from app.webadmin import start_admin_server, stop_admin_server

logger = logging.getLogger(__name__)


async def _ensure_bot_identity(application: Application) -> None:
    delay = 1
    while True:
        try:
            await application.bot.get_me()
            return
        except InvalidToken:
            raise
        except TelegramError as exc:
            logger.warning(
                "Telegram connection is not ready; retrying bot initialization",
                extra={"error_type": type(exc).__name__, "retry_in_seconds": delay},
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


async def post_init(application: Application) -> None:
    await _ensure_bot_identity(application)
    services = application.bot_data["services"]
    if services["config"].enable_local_admin_server and not services.get("web_server"):
        web_server, web_thread = start_admin_server(services["config"], services)
        services["web_server"] = web_server
        services["web_thread"] = web_thread
    if not services["config"].telegram_webapp_url:
        logger.warning("Telegram Admin Mini App button disabled until TELEGRAM_WEBAPP_URL is set to a public HTTPS URL")
    async def send_referral_notification(telegram_user_id: int, message: str) -> None:
        await application.bot.send_message(chat_id=telegram_user_id, text=message)

    services["referrals"].notification_sender = send_referral_notification
    # A small database read makes bad Supabase configuration visible before polling begins.
    await services["settings"].active_provider()
    await application.bot.set_my_commands([
        BotCommand("start", "Open the channel bot"),
        BotCommand("help", "Show available commands"),
        BotCommand("referrals", "Open student referral rewards"),
        BotCommand("admin", "Open admin dashboard and Mini App"),
        BotCommand("referraladmin", "Open referral campaign management"),
        BotCommand("crm", "Open the private CRM administrator menu"),
        BotCommand("preferences", "Manage optional messages"),
        BotCommand("health", "Admin system health check"),
        BotCommand("projects", "Open your academic projects"),
        BotCommand("staffprojects", "Open projects assigned to you"),
    ])
    worker = PublishingWorker(services["config"], services["content"], application.bot)
    services["worker"] = worker
    services["worker_task"] = application.create_task(worker.run(), name="persistent-publishing-worker")
    if not services["config"].demo_mode:
        try:
            await services["referrals"].ensure_service_commission_campaign()
            await services["referrals"].active_campaigns()
        except Exception:
            logger.warning("Automatic referral commission is unavailable; referral campaign processing is disabled", exc_info=True)
        else:
            referral_worker = ReferralLifecycleWorker(services["config"], services["referrals"], application.bot)
            services["referral_worker"] = referral_worker
            services["referral_worker_task"] = application.create_task(referral_worker.run(), name="referral-campaign-lifecycle-worker")
    try:
        await services["crm"].followup_settings()
    except Exception:
        logger.warning("Phase 3 CRM migration is not available; customer follow-up processing is disabled", exc_info=True)
    else:
        crm_worker = CRMFollowupWorker(services["config"], services["crm"], application.bot)
        services["crm_worker"] = crm_worker
        services["crm_worker_task"] = application.create_task(crm_worker.run(), name="persistent-crm-followup-worker")
    logger.info("Telegram bot initialized; persistent scheduler is running")


async def post_shutdown(application: Application) -> None:
    services = application.bot_data.get("services", {})
    worker = services.get("worker")
    task = services.get("worker_task")
    if worker:
        worker.stop()
    referral_worker = services.get("referral_worker")
    referral_task = services.get("referral_worker_task")
    if referral_worker:
        referral_worker.stop()
    crm_worker = services.get("crm_worker")
    crm_task = services.get("crm_worker_task")
    if crm_worker:
        crm_worker.stop()
    if task:
        try:
            await task
        except Exception:
            logger.exception("Publishing worker stopped with an error")
    if referral_task:
        try:
            await referral_task
        except Exception:
            logger.exception("Referral lifecycle worker stopped with an error")
    if crm_task:
        try:
            await crm_task
        except Exception:
            logger.exception("CRM follow-up worker stopped with an error")
    web_server = services.get("web_server")
    web_thread = services.get("web_thread")
    if web_server:
        stop_admin_server(web_server, web_thread)
        services["web_server"] = None
        services["web_thread"] = None


def build_application(*, webhook_mode: bool = False) -> Application:
    config = get_settings()
    config.validate_startup()
    configure_logging(config)

    db = SupabaseDatabase(config)
    content = ContentRepository(db, config)
    settings = SettingsRepository(db, config)
    registry = ProviderRegistry(config)
    services = {
        "config": config,
        "db": db,
        "content": content,
        "settings": settings,
        "registry": registry,
        "generator": ContentGenerator(config, db, content, settings, registry),
        "calendar": CalendarPlanner(config, db, content, settings, registry),
        "analytics": AnalyticsRepository(db),
        "referrals": ReferralService(db, config),
        "crm": CRMRepository(db),
        "academic_projects": AcademicProjectRepository(db),
        "wallet": SystemCoinWalletService(db, config),
        "channel_access": TelegramAccess(config, db),
    }
    builder = (
        Application.builder()
        .token(config.telegram_bot_token.get_secret_value())
        .rate_limiter(AIORateLimiter())
    )
    if not webhook_mode:
        builder = builder.post_init(post_init).post_shutdown(post_shutdown)
    if webhook_mode:
        from app.telegram.webhook_runtime import SupabaseTelegramPersistence

        builder = builder.updater(None).persistence(SupabaseTelegramPersistence(db))
    application = builder.build()
    application.bot_data["services"] = services
    register_handlers(application)
    return application


def main() -> None:
    application = build_application()
    services = application.bot_data["services"]
    if services["config"].enable_local_admin_server:
        web_server, web_thread = start_admin_server(services["config"], services)
        services["web_server"] = web_server
        services["web_thread"] = web_thread
    else:
        logger.info("Local admin HTTP server is disabled for this bot runtime")
    try:
        application.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=False,
            bootstrap_retries=-1,
        )
    finally:
        if services.get("web_server"):
            stop_admin_server(services["web_server"], services.get("web_thread"))


if __name__ == "__main__":
    main()

