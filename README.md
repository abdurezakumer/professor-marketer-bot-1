# AI Telegram Marketing Manager — Phases 1–5

An administrator controlled Telegram bot for marketing strategy, AI post generation, draft review, scheduling, publishing, and recorded performance reports. Drafts require explicit approval. Scheduled work is stored in Supabase PostgreSQL and survives process restarts.

## Repository assessment

The requested `peofessor marketer bot` directory was empty when implementation began. It contained no existing bot framework, entry point, migrations, deployment files, environment configuration, tests, or git history. A separate academic service bot exists in a neighboring assignment folder; this implementation does not modify it.

This project uses Python 3.11+, `python-telegram-bot` 22, Pydantic 2, the official Google Gen AI and OpenAI SDKs, and Supabase PostgreSQL. The Telegram bot uses polling. Run one bot process for polling; the database claim function supports multiple publishing workers without giving one scheduled job to two workers.

## Features

- `/admin` opens a mobile inline-keyboard dashboard for provider settings, generation, pipeline, calendar, schedules, published posts, strategy, analytics, and system health.
- Gemini, OpenAI, and DeepSeek use a shared adapter contract. The selected provider and model are stored in Supabase; API keys remain in runtime environment variables.
- Model identifiers are separate from display names. The catalog can be edited in Supabase. The initial catalog was checked on 2026-10-14 against the vendors' API documentation. It uses `gemini-3.8-flash`, `gpt-4.1-mini`, and `deepseek-flash` as current examples. The bot never silently switches models.
- Content is validated as structured JSON, rendered with escaped Telegram HTML, checked for prohibited promises, unauthorized testimonials, and recent duplication, then saved as a pending draft with revision history.
- Administrators can approve, reject, request an AI revision, edit a draft body, schedule approved posts, publish now through the same worker, or cancel schedules.
- AI calendar proposals are saved as proposed slots and require administrator approval. Calendar generation never publishes posts.
- The database atomically claims due jobs with `FOR UPDATE SKIP LOCKED`. A confirmed Telegram rate limit may be retried with bounded backoff. An uncertain network result is marked for reconciliation and is never retried automatically.
- Analytics are SQL aggregates over recorded data. Costs stay unavailable unless both provider token usage and configured prices exist. Views and impressions are explicitly not collected.
- `/start` records a bot-start event and an optional deep-link parameter. That is a bot start, not a measured link click, order, or sale.
- Private chats must join every configured required channel before using the bot. The bot rechecks membership on each private interaction and holds a referral start parameter until the user passes the join check.
- Administrators can add or remove required channels from `/admin` → **Required Channels** after applying migration 004. The bot must be an administrator in each channel so Telegram can verify membership.
- Verified non-admin users land on a customer dashboard with system coin balance, referral count, Wallet, Start Writing, My Files, Referrals, Settings, and Help & Support. Admin users keep the separate admin dashboard.
- **Start Writing** opens an inline service catalogue and creates a persistent academic project draft. Customers fill project fields in any order, upload instructions and supporting files, save progress automatically, review, and submit. They can resume from **My Projects** or `/projects`.
- Submitted projects appear in the administrator **Academic Projects** queue. Admins review, send ETB quotations, manually confirm project payment, assign a staff Telegram account, track progress, approve quality control, and deliver Telegram files. Assigned staff can view only projects assigned to their Telegram ID with `/staffprojects`, access the linked project files, upload working documents, and report progress. Customers can accept delivery or request revisions.
- Project files are recorded in Supabase and can be copied to a private Telegram storage channel using `TELEGRAM_PROJECT_STORAGE_CHANNEL_ID`. Without that setting, the bot retains the source bot-specific Telegram file ID and source message reference in the project record, but there is no channel archive. The storage channel should be private and accessible only to authorized people and the bot.
- System coin top-ups accept CBE/Telebirr SMS text, transaction references, or receipt screenshots. Provider-confirmed payments can credit automatically when verification and price settings match; all other cases stay in admin review. A receipt transaction can only be used once. Referral rewards remain a separate ledger and are never automatically converted into system coins.

### Phase 2 referrals

- The customer dashboard's **Referrals** button and `/referrals` open one referral dashboard. Regular users can review and join campaigns; enrolled referral marketers can manage links, campaign stats, referral/reward history, rules, and withdrawals there. Participants must accept campaign terms before they receive a campaign-specific link. The first valid attribution is retained; a bot start never creates a reward.
- `/referraladmin` and **Referral Management** in `/admin` open the private administrator dashboard for campaign setup, reporting, participant and reward review, risk events, and manual withdrawals.
- The automatic **Service Referral Commission** campaign is created and maintained at startup. Its default rate is 10%, configurable with `REFERRAL_SERVICE_COMMISSION_PERCENTAGE`; the rate cannot exceed `MAX_REFERRAL_REWARD_PERCENTAGE`. Every bot user receives a referral link automatically. Every administrator-confirmed academic project payment can earn commission for the referrer for 365 days from the referred customer's first valid attribution. There is no campaign budget or per-customer cap. Campaign rules are available under **Referrals**. Suspicious activity can hold a commission for review; verified refunds reverse the corresponding reward.
- Referral sharing opens Telegram's share/forward chooser, with the user's attributed deep link embedded in the shared message. **Settings** includes a persistent English/Amharic switch; language selection is per Telegram account.
- Project payment confirmation calls a database function that atomically marks the quoted project paid and processes its referral commission. The stable project/payment identifiers make retries idempotent. Other trusted order systems can use `ReferralService.on_qualifying_payment_verified(VerifiedPaymentEvent)` after server-side verification. For refunds, call `ReferralService.on_payment_refunded(payment_id, refund_id, amount, actor_id)` with a unique refund ID.
- Reward balances are derived from an append-only ledger. Refund events reverse unpaid rewards according to the documented fixed/percentage rules; already-paid rewards are flagged for manual review and are never automatically recovered. Withdrawals are paid manually by an administrator after approval and payment-reference recording.
- Payout details are encrypted with Fernet before storage and shown in full only to an administrator through a private bot chat. Configure a persistent `REFERRAL_PAYOUT_ENCRYPTION_KEY` before accepting withdrawal requests. Losing or changing the key without a rotation plan makes saved payout details unreadable.
- Referral promotional drafts use the existing AI provider, content review, approval, and publishing flow. The saved campaign terms are included in the prompt and machine-checkable currency, percentage, and ISO date claims are checked. Campaign promotions are blocked when a campaign is inactive, expired, out of budget, or over its posting limits. Cost data is not integrated, so contribution margin remains unavailable.

### Phase 3 CRM and follow-up

- `/start` upserts a private CRM profile keyed by Telegram user ID. Repeat starts update the same profile. Referral attribution is linked to the existing Phase 2 campaign and referrer when available; tagged `post_<UUID>` deep links are recorded against Phase 1 content posts.
- `/crm` opens the administrator CRM menu. It supports paginated customer search and lifecycle lists, customer order and feedback history, complaint review, follow-up queue visibility, timing and enable controls, aggregate analytics, and optional AI marketing hypotheses.
- There was no order submission or order database in Phases 1–2. An administrator can register a workflow order from `/crm` for a customer who has used `/start`. The record tracks service and status only; it does not establish payment. Administrators move it through receipt and work statuses, then explicitly confirm delivery. Only that final action records delivery and creates idempotent follow-up jobs.
- Delivery starts the default sequence: transactional delivery confirmation, satisfaction at 24 hours, academic outcome at three days, one feedback reminder at seven days, and retention at 30 days. Settings let administrators enable or disable each type and adjust its delay by one hour. The worker persists jobs in Supabase, claims them with `FOR UPDATE SKIP LOCKED`, applies an Addis Ababa quiet window and daily limit, skips jobs over 14 days past their scheduled time, retries confirmed Telegram rate limits with bounded backoff, and sends ambiguous outcomes to `RECONCILIATION` instead of blindly retrying.
- Satisfaction ratings are stored separately from voluntary academic outcomes. Grade values remain text with a separate format; no universal conversion is applied. Customers can report problems, which create complaints for administrator review. Duplicate ratings per order and duplicate delivery jobs are prevented by database constraints and idempotency keys.
- `/preferences` lets customers turn optional promotional messages and feedback requests on or off. Promotional messages default off. Necessary order updates are classified separately. Opting out cancels matching pending optional jobs.
- CRM analytics use database records for the selected 30-day view and include sample counts and denominators for feedback and complaint rates. Workflow order counts can be grouped by first acquisition source and tagged Phase 1 post; they are not payment evidence. Referral figures combine CRM-attributed order/delivery counts with Phase 2 verified qualification and reward records. AI suggestions receive aggregate counts only, use the currently selected provider and model, and do not send messages. Any promotional post must use the Phase 1 review and approval pipeline.

Phase 3 remains the CRM foundation for customer profiles and follow-ups. Academic writing requests are now stored in a separate project workflow instead of being treated as CRM orders. Project payments are manually confirmed by an administrator; they are not verified against a provider or deducted from system coins. Follow-up hours, timezone, retry limit, and daily cap use the migration defaults; only follow-up enablement and delay are currently editable in Telegram.

### Customer dashboard and system coin wallet

Regular users and enrolled referral marketers use the customer dashboard; administrators keep the separate admin dashboard. For system coin top-ups, users choose CBE or Telebirr and send the bank SMS, transaction ID, or a receipt screenshot. The bot reads screenshots locally and opens the matching public receipt page on CBE or Ethio telecom directly. It records the page's amount, date/time, payer, receiver, and receipt reference. Verified, recent receipts credit automatically only when the coin price, receiving account, and receiver name match. A database uniqueness constraint prevents reuse of a transaction reference or the same image. If the provider page cannot be reached, lacks receipt fields, or does not match, the request remains pending for an administrator in `/admin` → **Coin Top-Ups**. CBE Birr receipt pages may need the payer phone from the original SMS or receipt link. Referral rewards remain a separate ledger. Writing-service quotations are tracked in ETB; when an administrator confirms a project payment, the database records it and calculates any eligible referral commission in one transaction. System coin spending is not connected.

## Setup

1. Create a Supabase project. In the Supabase SQL Editor, inspect the project's existing tables and run [`migrations/001_phase1_marketing.sql`](migrations/001_phase1_marketing.sql), [`migrations/002_referral_campaigns.sql`](migrations/002_referral_campaigns.sql), [`migrations/003_phase3_crm.sql`](migrations/003_phase3_crm.sql), [`migrations/004_telegram_access.sql`](migrations/004_telegram_access.sql), [`migrations/005_system_coin_wallet.sql`](migrations/005_system_coin_wallet.sql), [`migrations/006_verified_coin_topups.sql`](migrations/006_verified_coin_topups.sql), [`migrations/007_academic_projects.sql`](migrations/007_academic_projects.sql), [`migrations/008_automatic_referral_commission.sql`](migrations/008_automatic_referral_commission.sql), and [`migrations/009_user_language_settings.sql`](migrations/009_user_language_settings.sql). The migrations are additive; they do not reset or drop application data. Migration 003 adds CRM records, 004 adds required channels and pending start parameters, 005 adds system coin wallets and the separate coin ledger, 006 adds provider receipt metadata, replay protection, and atomic auto-credit, 007 adds academic project intake and lifecycle records, 008 adds the rolling one-year service commission campaign and atomic project payment processing, and 009 adds persistent per-user language settings.
2. Create a Telegram bot with BotFather. Add the bot to the destination channel as an administrator with permission to post. Add it as an administrator in every required channel so it can check membership. For project file archiving, create a private storage channel, add the bot as an administrator, and set `TELEGRAM_PROJECT_STORAGE_CHANNEL_ID` to its numeric chat ID. Find the admin Telegram user IDs and channel IDs (or public `@username`).
3. Copy `.env.example` to `.env` and fill in `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_IDS`, `TELEGRAM_CHANNEL_ID`, `SUPABASE_URL`, and `SUPABASE_SERVICE_ROLE_KEY`. Add at least one AI provider key. For automatic CBE/Telebirr top-ups, configure `SYSTEM_COIN_TOPUP_ETB_PER_COIN`, `SYSTEM_COIN_TOPUP_RECEIVER_ACCOUNT`, and `SYSTEM_COIN_TOPUP_RECEIVER_NAME`; set `SYSTEM_COIN_TOPUP_PAYMENT_INSTRUCTIONS` to tell customers where to pay. No payment verification API key is used. If a provider website is unavailable or any match fails, receipts remain pending for manual review. Keep `.env` out of version control. The Supabase service-role key belongs only on the trusted bot server.
4. Install and run:

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   python -m app.main
   ```

   On Linux or macOS, activate with `source .venv/bin/activate` and run `python -m app.main`.

   Docker installs Tesseract OCR for receipt screenshots. For local runs, install Tesseract OCR on the host in addition to the Python requirements; otherwise users can still submit SMS text or type the transaction reference from their receipt.

5. In Telegram, run `/admin` as an allowed administrator. Open **AI Provider Settings**, select a provider and catalog model, then use **Test Current Configuration**. Run **Test Channel Connection** under System Status before scheduling content.

6. To enable referral withdrawals, generate a Fernet key and store it as `REFERRAL_PAYOUT_ENCRYPTION_KEY` in the private runtime environment (not in source control):

   ```powershell
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Keep this key stable and backed up securely. Without it, campaign participation still works, but payout details cannot be accepted and withdrawal requests are disabled.

7. Set `REFERRAL_SERVICE_COMMISSION_PERCENTAGE` (default `10`) and `REFERRAL_SERVICE_COMMISSION_MINIMUM_WITHDRAWAL` (default `100`) if you want different service commission terms. Apply migration 008, then restart the bot. The campaign stays active year-round, and every bot user receives a referral link automatically. Each referred customer qualifies for 365 days after their first valid attribution. Project payments qualify only after an administrator verifies and confirms them. Other order/payment backends must submit a server-verified event through `ReferralService.on_qualifying_payment_verified`; Telegram users cannot submit their own payment status or amount as purchase proof.

The application fails startup if the bot token, admin allowlist, Supabase URL, or service-role key is missing. AI provider keys are optional at startup; an unconfigured provider is shown as unavailable and cannot be selected or used.

## Telegram admin Mini App

The Mini App has an overview and admin workspaces for content, publishing, strategy, referrals, and CRM. In the bot's private chat, `/admin` shows an **Open Admin Mini App** button. Telegram's signed `initData` is verified by the backend and its Telegram user ID must be listed in `TELEGRAM_ADMIN_IDS`; there is no separate web password.

For local or single-host deployment, the bot serves the Mini App on `WEB_HOST:WEB_PORT` (defaults to `127.0.0.1:8765`). Set `TELEGRAM_WEBAPP_URL` to the host's public HTTPS `/admin` URL. On Vercel, `api/index.py` serves the Mini App and authenticated API, and a Vercel Daemon runs the Telegram polling bot plus its publishing, referral, and CRM workers. The daemon is configured as one instance in London so only one process polls the bot token; its local admin HTTP server is disabled because Daemons do not accept inbound HTTP.

## Configuration

See `.env.example` for all supported values. `TELEGRAM_ADMIN_IDS` accepts comma or semicolon separated numeric user IDs. `TELEGRAM_REQUIRED_CHANNELS` optionally configures membership gates as semicolon-separated `chat_id|invite_url|title` entries; a public `@username` can omit the invite URL. When unset, the existing `TELEGRAM_CHANNEL_ID` is used as the single required channel until administrators configure the list in `/admin`. `TELEGRAM_CHANNEL_ID` is held in backend configuration and copied into each scheduled job so a later environment change cannot redirect an already scheduled post. A mismatch stops the job and alerts admins.

Phase 2 settings include `DEFAULT_REFERRAL_CURRENCY`, `DEFAULT_REFERRAL_ATTRIBUTION_POLICY`, `REFERRAL_REWARD_REVIEW_REQUIRED`, `REFERRAL_RISK_REVIEW_ENABLED`, `MAX_REFERRAL_REWARD_PERCENTAGE`, and `REFERRAL_PAYOUT_ENCRYPTION_KEY`. Campaign-specific reward, currency, budget, and eligibility values are stored in Supabase. Withdrawals always require administrator approval and manual payment recording in this release.

The selected AI provider/model and generation parameters persist in `ai_provider_settings`. Secrets never enter database settings or audit rows. The initial model catalog is data, not source-code routing logic. If a vendor retires a model, disable it or mark it `VERIFY_REQUIRED` in `ai_model_catalog`; generation fails clearly until an administrator selects another model.

Model IDs and structured-output notes were checked in vendor primary documentation:

- [Gemini 3.8 Flash model page](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash)
- [OpenAI API models](https://platform.openai.com/docs/models)
- [DeepSeek API quick start](https://api-docs.deepseek.com/guides/codex) and [models and pricing](https://api-docs.deepseek.com/quick_start/pricing/)

Catalog state does not prove a specific API key has access. Use the provider test button to check the selected credentials and model.

## Database migration and deployment

Run migrations manually through the Supabase SQL Editor or your reviewed migration workflow. The bot does not apply migrations at startup. Preserve database backups and review the SQL before applying it to a production project.

This polling application needs a continuously running process. Vercel Daemons provide that runtime for the production bot, while Vercel Functions handle HTTP requests for the Mini App. Run exactly one daemon instance for a Telegram bot token; a second polling instance will conflict. Keep durable records in Supabase because a daemon can be restarted or replaced.

### Deploy the bot and Mini App on Vercel

The repository includes a Vercel Python function adapter for the Mini App and `Dockerfile.vercel` for the polling daemon. The Mini App function and bot daemon both run in London (`lhr1`); static files are served through Vercel's global CDN. Daemons are currently in public beta, run only in production, and use metered compute. Vercel's Hobby plan limits included Daemon usage and does not allow purchasing additional usage, so it may stop before a full month of continuous operation. Review [Vercel Daemons](https://vercel.com/daemons) and [Vercel pricing](https://vercel.com/pricing) before relying on Hobby for production uptime.

Deploy this workspace with the Vercel CLI (`npx vercel --prod`) or push to the connected Git repository. Add required production variables in Vercel project settings: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_IDS`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `TELEGRAM_WEBAPP_URL` set to `https://<your-project>.vercel.app/admin`. Add the configured AI provider keys, `REFERRAL_PAYOUT_ENCRYPTION_KEY`, and other operational settings needed by enabled features. Do not upload `.env`; it is excluded from deployments. Set `ENABLE_LOCAL_ADMIN_SERVER=false` for the daemon runtime; `Dockerfile.vercel` already sets this value.

The daemon polls Telegram and runs scheduled publishing, referrals, and CRM follow-ups. The Mini App's serverless API reads and updates the same Supabase records. Vercel deploys the daemon only in production and restarts it if the process exits; no local machine needs to remain online.

The migrations provide persistent tables for strategies, provider/model settings, calendar slots, posts, revisions, scheduled jobs, publication attempts, AI usage, marketing events, administrator audit records, referral campaigns and participants, attributions, rewards, refunds, a referral reward ledger, withdrawals, risk events, campaign events, CRM profiles, workflow orders, academic projects and their files/events, feedback, outcomes, complaints, contact preferences, follow-up jobs, system coin wallets, coin top-up requests, and a separate system coin ledger. CRM workflow orders do not represent payments. System coin spending/pricing has not been connected to writing requests; project quotations and payment confirmation are administrator-controlled.

## Tests

Run the offline suite with:

```powershell
python -m pytest -q
```

External AI and Telegram API calls are mocked in unit tests. CRM worker tests cover safe handling of ambiguous Telegram timeouts and rate limits. Supabase integration tests are skipped unless `RUN_SUPABASE_INTEGRATION=1` and test Supabase credentials are supplied. Live provider calls, migration application, and Telegram delivery have not been exercised.

## Publishing and delivery limits

Telegram does not provide a general idempotency key or a reliable query that proves whether a timed-out `sendMessage` was accepted. If the response is ambiguous, the worker moves the job to `RECONCILIATION`; an administrator must check the channel before resolving it. This is a deliberate at-most-one-automatic-retry behavior for uncertain sends, not an exactly-once guarantee.

Multi-message drafts are split at paragraph and word boundaries. If only part of a split post is accepted, the worker pauses it for reconciliation so that a retry does not repeat the visible part. Channel views, impressions, and link clicks are not inferred. A bot-start deep link can be recorded when the user opens the bot.

## Manual production checks

- Verify the Telegram bot is an administrator in the channel and can post.
- Confirm the Supabase migration succeeded and that the runtime key is the service-role key stored only on the server.
- Add the chosen Gemini, OpenAI, or DeepSeek key to the host environment; restart; select the provider and model in Telegram; run the provider test.
- Confirm timezone, approved services, calls to action, prohibited claims, and posting rules under Marketing Strategy.
- Use Test Channel Connection, generate a draft, inspect it, approve it, schedule a near-future post, and confirm publication plus database records.
- Keep the process running continuously. Review any reconciliation-required jobs in the admin dashboard before rescheduling them.
