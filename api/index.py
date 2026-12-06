from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from app.config import get_settings
from app.main import build_application
from app.webadmin import (
    MAX_BODY_BYTES,
    _ADMIN_HTML,
    _HTML,
    _dispatch_action,
    validate_init_data,
)
from app.telegram.webhook_runtime import (
    configure_runtime_notifications,
    process_webhook_update,
    run_scheduled_tasks,
)

logger = logging.getLogger("vercel_admin_miniapp")
_services_cache: dict[str, object] | None = None
_services_lock = threading.Lock()


def _services() -> dict[str, object]:
    global _services_cache
    if _services_cache is None:
        with _services_lock:
            if _services_cache is None:
                application = build_application()
                _services_cache = application.bot_data["services"]
    return _services_cache


class handler(BaseHTTPRequestHandler):
    """Vercel function adapter for the Telegram Admin Mini App."""

    server_version = "TelegramAdminMiniApp"
    sys_version = ""

    def _route_path(self) -> str:
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        routed_path = query.get("path", [urlsplit(self.path).path])[0]
        return urlsplit(routed_path).path or "/"

    def _respond(
        self,
        status: HTTPStatus,
        content_type: str,
        body: bytes,
        *,
        nonce: str | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        script_policy = f"'nonce-{nonce}' https://telegram.org" if nonce else "'none'"
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'none'; script-src {script_policy}; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self._route_path()
        if path == "/api/cron/run":
            self._handle_scheduled_runtime()
            return
        if path in {"/", "/admin", "/admin/"}:
            nonce = secrets.token_urlsafe(18)
            document = _ADMIN_HTML if path.startswith("/admin") else _HTML
            body = document.replace("__NONCE__", nonce).encode("utf-8")
            self._respond(HTTPStatus.OK, "text/html; charset=utf-8", body, nonce=nonce)
            return
        if path == "/healthz":
            self._respond(HTTPStatus.OK, "text/plain; charset=utf-8", b"ok")
            return
        self._respond(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found")

    def do_HEAD(self) -> None:  # noqa: N802
        path = self._route_path()
        if path in {"/", "/admin", "/admin/"}:
            self._respond(HTTPStatus.OK, "text/html; charset=utf-8", b"", head_only=True)
        elif path == "/healthz":
            self._respond(HTTPStatus.OK, "text/plain; charset=utf-8", b"", head_only=True)
        else:
            self._respond(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"", head_only=True)

    def do_POST(self) -> None:  # noqa: N802
        path = self._route_path()
        if path == "/api/telegram/webhook":
            self._handle_telegram_webhook()
            return
        if path not in {"/api/admin/dashboard", "/api/admin/action"}:
            self._respond(HTTPStatus.NOT_FOUND, "application/json", b'{"error":"not_found"}')
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = MAX_BODY_BYTES + 1
        if length < 1 or length > MAX_BODY_BYTES:
            self._respond(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid_request"}')
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = None
        init_data = payload.get("init_data") if isinstance(payload, dict) else None
        settings = get_settings()
        admin_id = validate_init_data(
            init_data,
            settings.telegram_bot_token.get_secret_value(),
            settings.admin_ids,
        ) if isinstance(init_data, str) else None
        if admin_id is None:
            self._respond(HTTPStatus.UNAUTHORIZED, "application/json", b'{"error":"telegram_auth_required"}')
            return

        try:
            if path == "/api/admin/dashboard":
                from app.webadmin import _load_dashboard

                data = _load_dashboard(settings)
            else:
                action = payload.get("action")
                params = payload.get("params", {})
                if not isinstance(action, str) or len(action) > 80 or not isinstance(params, dict):
                    self._respond(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid_action"}')
                    return
                data = asyncio.run(_dispatch_action(_services(), admin_id, action, params))
                if action == "status.get" and isinstance(data, dict):
                    data.update({
                        "scheduler_running": None,
                        "referral_worker_running": None,
                        "crm_worker_running": None,
                        "worker_status_note": "Scheduled publishing, referrals, CRM follow-ups, and membership checks are triggered by Supabase Cron. See Supabase Cron and Vercel function logs for worker activity.",
                    })
            body = json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
            self._respond(HTTPStatus.OK, "application/json; charset=utf-8", body)
        except ValueError as exc:
            body = json.dumps({"error": str(exc)[:500]}, ensure_ascii=False).encode("utf-8")
            self._respond(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", body)
        except Exception as exc:
            logger.error("Vercel Mini App action failed (%s)", type(exc).__name__)
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"admin_action_unavailable"}')

    def _read_json_body(self) -> dict[str, object] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 1 or length > MAX_BODY_BYTES:
            return None
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _handle_telegram_webhook(self) -> None:
        settings = get_settings()
        expected_secret = settings.telegram_webhook_secret.get_secret_value()
        supplied_secret = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not expected_secret:
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"webhook_not_configured"}')
            return
        if not hmac.compare_digest(expected_secret.encode("utf-8"), supplied_secret.encode("utf-8")):
            self._respond(HTTPStatus.FORBIDDEN, "application/json", b'{"error":"unauthorized"}')
            return

        payload = self._read_json_body()
        if payload is None or type(payload.get("update_id")) is not int or payload["update_id"] < 0:
            self._respond(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid_update"}')
            return
        try:
            asyncio.run(self._process_telegram_webhook(payload))
            self._respond(HTTPStatus.OK, "application/json", b'{"ok":true}')
        except Exception as exc:
            logger.error("Telegram webhook invocation failed (%s)", type(exc).__name__)
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"webhook_processing_failed"}')

    async def _process_telegram_webhook(self, payload: dict[str, object]) -> None:
        application = build_application(webhook_mode=True)
        initialized = False
        try:
            await application.initialize()
            initialized = True
            await configure_runtime_notifications(application)
            await process_webhook_update(application, payload)
        finally:
            if initialized:
                await application.shutdown()

    def _handle_scheduled_runtime(self) -> None:
        settings = get_settings()
        expected_secret = settings.cron_secret.get_secret_value()
        supplied = self.headers.get("Authorization", "")
        prefix = "Bearer "
        token = supplied[len(prefix):] if supplied.startswith(prefix) else ""
        if not expected_secret:
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"cron_not_configured"}')
            return
        if not hmac.compare_digest(expected_secret.encode("utf-8"), token.encode("utf-8")):
            self._respond(HTTPStatus.FORBIDDEN, "application/json", b'{"error":"unauthorized"}')
            return

        try:
            result = asyncio.run(self._run_scheduled_runtime())
            body = json.dumps({"ok": True, "processed": result}, separators=(",", ":")).encode("utf-8")
            self._respond(HTTPStatus.OK, "application/json; charset=utf-8", body)
        except Exception as exc:
            logger.error("Scheduled runtime invocation failed (%s)", type(exc).__name__)
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"scheduled_runtime_failed"}')

    async def _run_scheduled_runtime(self) -> dict[str, int]:
        application = build_application(webhook_mode=True)
        initialized = False
        try:
            await application.initialize()
            initialized = True
            await configure_runtime_notifications(application)
            return await run_scheduled_tasks(application)
        finally:
            if initialized:
                await application.shutdown()

    def log_message(self, format: str, *args: object) -> None:
        logger.info("Vercel Mini App request from %s", self.client_address[0])
