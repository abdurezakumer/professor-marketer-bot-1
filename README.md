# Professor Marketer Telegram Bot

A Telegram bot and admin Mini App backed by Supabase and deployed on Vercel. Telegram webhooks handle live user and admin actions. Supabase stores durable state and schedules the background worker; Vercel runs one bounded worker request at a time. There is no always-on VM and no Vercel Cron job.

## Payment and referral features

`DEMO_MODE=false` enables system coin top-ups and admin approval, project quotations and manual payment confirmation, and referral earnings, withdrawals, and admin payout review. These actions are guarded in both the Telegram UI and the application services. `DEMO_MODE=true` hides and blocks those financial actions for a personal demo. Vercel Hobby is restricted to personal, noncommercial use; use a commercial-eligible deployment plan before accepting payments or making payouts.

## Features

- Telegram admin Mini App for content strategy, AI drafts, review, calendars, scheduled channel posts, analytics, referrals, CRM, and system status. Telegram signed `initData` authenticates admins; no separate web password is used.
- Gemini, OpenAI, and DeepSeek adapters with provider/model settings stored in Supabase. API keys stay in server environment variables.
- Every generated post requires administrator approval. Supabase stores scheduled jobs and publishing attempts. Ambiguous Telegram send results pause for reconciliation instead of risking duplicate posts.
- Customer dashboard with Wallet, Start Writing, My Files, Referrals, language settings, and help. Academic project drafts and files persist in Supabase.
- CRM follow-ups, queued Telegram updates, pending membership checks, and channel publishing are processed by the one-shot worker invoked on a Supabase Cron schedule.
- CBE and Telebirr top-ups parse SMS text, `.txt` files, and screenshots, check provider receipt pages, and credit only the selected package when the verified receiver is `Abedurazak Umer Imam`, the ETB transfer covers the package price, and it is no more than 72 hours old. Unreachable or unmatched receipts go to admin review; each receipt can be used once.
- Academic project uploads are copied into a private Telegram storage channel. Intake offers academic-level buttons, lets customers explicitly skip individual fields or files, and marks skipped items in yellow before submission. Text and file submissions return a fresh message with the inline project keyboard. Admins and assigned staff choose files to copy into their private chat. Admins register staff from the dashboard and can offer one project to several staff; the first to accept gets it. Research proposals cost 2,000 ETB and research papers cost 3,000 ETB, charged from system coins at the configured ETB-per-coin rate when submitted. Both admins and assigned staff can post detailed progress notes; customers receive the note with a completion bar.

## Supabase setup

1. Create the Supabase project and apply migrations in order. Migration 010 enables the durable Telegram webhook queue. Migration 011 adds the Supabase Cron trigger for the Vercel worker. Migration 012 adds project-type-specific submission requirements. Migration 013 adds project staff offers and fixed-price coin payments. Migration 014 adds academic-level choices, explicit skipped-field tracking, and the corresponding submission checks. Migration 015 deletes abandoned draft projects after seven days of inactivity, using Supabase Cron hourly. Migration 016 enforces CBE receiver matching, the minimum package amount, and 72-hour receipt expiry. Apply any outstanding migrations in order; if 001–015 are already applied, apply only [`migrations/016_cbe_receipt_matching_and_expiry.sql`](migrations/016_cbe_receipt_matching_and_expiry.sql).

   Draft expiry deletes the project and its database records, including file references. Telegram storage-channel copies are separate messages and cannot be deleted by this database job; the Telegram Bot API only permits message deletion within 48 hours.
2. In Supabase Dashboard → Vault, add two secrets:

   - `vercel_app_url` = the production base URL, for example `https://professor-marketer-bot.vercel.app` (no path)
   - `vercel_cron_secret` = the same strong random value configured as `CRON_SECRET` in Vercel

3. In Supabase Dashboard → Integrations → Cron, confirm `vercel-scheduled-runtime` runs once per minute. Monitor failures there and inspect the Vercel function logs for worker errors. The trigger is a protected HTTP request from Supabase `pg_net` to `/api/cron/run`.

The migration is safe to apply before adding the Vault values; it will not trigger requests until both secrets exist. Rotate the two copies of `CRON_SECRET` together if it changes.

## Vercel deployment

Connect the repository to the Vercel project or deploy it with the Vercel CLI. Set these Production environment variables in Vercel:

```dotenv
TELEGRAM_BOT_TOKEN=...
TELEGRAM_ADMIN_IDS=123456789
TELEGRAM_CHANNEL_ID=@your_channel
TELEGRAM_PROJECT_STORAGE_CHANNEL_ID=-1001234567890
SYSTEM_COIN_TOPUP_ETB_PER_COIN=1
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_SERVICE_ROLE_KEY=...
GEMINI_API_KEY=...
REFERRAL_PAYOUT_ENCRYPTION_KEY=...
TELEGRAM_WEBHOOK_URL=https://your-project.vercel.app/api/telegram/webhook
TELEGRAM_WEBHOOK_SECRET=...
CRON_SECRET=...
TELEGRAM_WEBAPP_URL=https://your-project.vercel.app/admin
DEMO_MODE=false
ENABLE_LOCAL_ADMIN_SERVER=false
DEFAULT_TIMEZONE=Africa/Addis_Ababa
```

Set `SYSTEM_COIN_TOPUP_ETB_PER_COIN` to the real wallet conversion rate; `1` means 1 ETB per system coin. Fixed project charges use this same rate.

Use the exact Supabase project's URL and its service-role key. Keep service-role, Telegram, AI, webhook, and cron secrets in Vercel/Supabase secret storage only. Add the bot as an administrator of the private project storage channel so it can store uploads and retrieve them on request. Set optional membership variables as needed. The included `vercel.json` places the Python function in `lhr1` and allows up to 60 seconds for each request.

Generate the payout encryption key locally with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`, then store it in Vercel and local `.env`. Keep this key stable: rotating it without re-encrypting saved payout details makes existing details unreadable.

After deployment, set the Telegram webhook using the same token, URL, and webhook secret:

```powershell
Copy-Item .env.example .env
# Fill the local .env with the matching Telegram values, then:
python -m app.webhook_admin set
```

The command prints webhook status, not the bot token. The webhook URL must be the deployed Vercel URL. Do not run polling mode for the same bot token while this webhook is active. In the bot's private chat, `/admin` opens the Mini App.

## Local development

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Fill in the bot, Supabase, and AI credentials.
python -m app.main
```

Local polling starts the publishing and CRM workers directly. Stop it before setting the Telegram webhook. For a local webhook/Mini App URL, use a public HTTPS development tunnel and set `TELEGRAM_WEBAPP_URL` and `TELEGRAM_WEBHOOK_URL` accordingly.

## Free-tier limits

This is best-effort hosting, not guaranteed 24/7 service. Vercel Hobby is restricted to personal, noncommercial use, so it is unsuitable for a public bot that accepts payments and pays referral earnings. Supabase Free has database, network, and project-activity limits. Telegram may also rate-limit messages. Monitor provider dashboards. Vercel terms: [Vercel Hobby plan](https://vercel.com/docs/plans/hobby). Supabase scheduling: [Supabase Cron](https://supabase.com/docs/guides/cron) and [`pg_net`](https://supabase.com/docs/guides/database/extensions/pg_net).

## Configuration and project notes

Copy [.env.example](.env.example) for local settings. `TELEGRAM_REQUIRED_CHANNELS` accepts semicolon-separated `chat_id|invite_url|title` entries. When empty, `TELEGRAM_CHANNEL_ID` is the fallback required channel. The bot must be an administrator in each required channel for Telegram membership checks.

Apply SQL migrations manually; the application never runs migrations on startup. Migration 011 uses Supabase Vault values named `vercel_app_url` and `vercel_cron_secret`. Do not store secrets in source control, migration files, or public database settings.

The bot can generate marketing drafts, but Telegram channel posting is only done after explicit approval. CRM messages respect stored preferences, claim leases, and retry/reconciliation rules. Keep AI provider model identifiers current in the Supabase model catalog; a configured key does not guarantee access to every model.
