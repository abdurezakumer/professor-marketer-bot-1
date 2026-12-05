-- Durable Telegram webhook deduplication and per-user multi-step workflow state.

create table if not exists public.telegram_user_state (
    telegram_user_id bigint primary key check (telegram_user_id > 0),
    state jsonb not null default '{}'::jsonb,
    updated_at timestamptz not null default now()
);

create index if not exists telegram_user_state_pending_membership_idx
    on public.telegram_user_state (updated_at)
    where state @> '{"membership_check_pending": true}'::jsonb;

alter table public.telegram_user_state enable row level security;
revoke all on public.telegram_user_state from public, anon, authenticated;
grant all on public.telegram_user_state to service_role;

create table if not exists public.telegram_webhook_updates (
    update_id bigint primary key,
    payload jsonb not null,
    status text not null default 'PENDING'
        check (status in ('PENDING', 'PROCESSING', 'PROCESSED', 'FAILED')),
    attempt_count integer not null default 0 check (attempt_count >= 0),
    lease_expires_at timestamptz,
    last_error_code text,
    received_at timestamptz not null default now(),
    processed_at timestamptz
);

create index if not exists telegram_webhook_updates_due_idx
    on public.telegram_webhook_updates (status, lease_expires_at, received_at)
    where status in ('PENDING', 'FAILED', 'PROCESSING');
create index if not exists telegram_webhook_updates_processed_idx
    on public.telegram_webhook_updates (processed_at)
    where status = 'PROCESSED';

alter table public.telegram_webhook_updates enable row level security;
revoke all on public.telegram_webhook_updates from public, anon, authenticated;
grant all on public.telegram_webhook_updates to service_role;

create or replace function public.claim_telegram_webhook_update(
    p_update_id bigint,
    p_payload jsonb,
    p_lease_seconds integer default 360
)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    insert into public.telegram_webhook_updates (update_id, payload, status)
    values (p_update_id, p_payload, 'PENDING')
    on conflict (update_id) do nothing;

    update public.telegram_webhook_updates
       set status = 'PROCESSING',
           attempt_count = attempt_count + 1,
           lease_expires_at = now() + make_interval(secs => greatest(30, least(p_lease_seconds, 3600))),
           last_error_code = null
     where update_id = p_update_id
       and (
           status in ('PENDING', 'FAILED')
           or (status = 'PROCESSING' and lease_expires_at < now())
       );
    return found;
end;
$$;

create or replace function public.claim_due_telegram_webhook_updates(
    p_limit integer default 5,
    p_lease_seconds integer default 360
)
returns table(update_id bigint, payload jsonb)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    return query
    with candidates as (
        select updates.update_id
          from public.telegram_webhook_updates as updates
         where updates.status in ('PENDING', 'FAILED')
            or (updates.status = 'PROCESSING' and updates.lease_expires_at < now())
         order by updates.received_at
         for update skip locked
         limit greatest(1, least(p_limit, 25))
    ), claimed as (
        update public.telegram_webhook_updates as updates
           set status = 'PROCESSING',
               attempt_count = updates.attempt_count + 1,
               lease_expires_at = now() + make_interval(secs => greatest(30, least(p_lease_seconds, 3600))),
               last_error_code = null
          from candidates
         where updates.update_id = candidates.update_id
        returning updates.update_id, updates.payload
    )
    select claimed.update_id, claimed.payload from claimed;
end;
$$;

create or replace function public.complete_telegram_webhook_update(p_update_id bigint)
returns void
language sql
security definer
set search_path = public, pg_temp
as $$
    update public.telegram_webhook_updates
       set status = 'PROCESSED',
           payload = '{}'::jsonb,
           lease_expires_at = null,
           last_error_code = null,
           processed_at = now()
     where update_id = p_update_id
       and status = 'PROCESSING';
$$;

create or replace function public.fail_telegram_webhook_update(p_update_id bigint, p_error_code text)
returns void
language sql
security definer
set search_path = public, pg_temp
as $$
    update public.telegram_webhook_updates
       set status = 'FAILED',
           lease_expires_at = null,
           last_error_code = left(coalesce(p_error_code, 'unknown'), 100)
     where update_id = p_update_id
       and status = 'PROCESSING';
$$;

create or replace function public.pending_telegram_membership_checks(p_limit integer default 25)
returns table(telegram_user_id bigint, state jsonb)
language sql
security definer
set search_path = public, pg_temp
as $$
    select users.telegram_user_id, users.state
      from public.telegram_user_state as users
     where users.state @> '{"membership_check_pending": true}'::jsonb
       and users.updated_at > now() - interval '30 days'
     order by users.updated_at
     limit greatest(1, least(p_limit, 100));
$$;

revoke all on function public.claim_telegram_webhook_update(bigint, jsonb, integer) from public, anon, authenticated;
grant execute on function public.claim_telegram_webhook_update(bigint, jsonb, integer) to service_role;
revoke all on function public.claim_due_telegram_webhook_updates(integer, integer) from public, anon, authenticated;
grant execute on function public.claim_due_telegram_webhook_updates(integer, integer) to service_role;
revoke all on function public.complete_telegram_webhook_update(bigint) from public, anon, authenticated;
grant execute on function public.complete_telegram_webhook_update(bigint) to service_role;
revoke all on function public.fail_telegram_webhook_update(bigint, text) from public, anon, authenticated;
grant execute on function public.fail_telegram_webhook_update(bigint, text) to service_role;
revoke all on function public.pending_telegram_membership_checks(integer) from public, anon, authenticated;
grant execute on function public.pending_telegram_membership_checks(integer) to service_role;
