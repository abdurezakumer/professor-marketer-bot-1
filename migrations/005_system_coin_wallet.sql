-- System coin wallet with manually reviewed top-ups. Referral rewards remain in
-- the separate referral reward ledger and are never converted into system coins.
create table if not exists public.system_coin_wallets (
    telegram_user_id bigint primary key check (telegram_user_id > 0),
    balance numeric(18,2) not null default 0 check (balance >= 0),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.system_coin_topup_requests (
    id uuid primary key default gen_random_uuid(),
    telegram_user_id bigint not null check (telegram_user_id > 0),
    idempotency_key uuid not null unique default gen_random_uuid(),
    amount numeric(18,2) not null check (amount > 0),
    payment_details text not null check (char_length(payment_details) between 2 and 500),
    status text not null default 'PENDING' check (status in ('PENDING','APPROVED','REJECTED')),
    review_note text check (review_note is null or char_length(review_note) <= 500),
    created_at timestamptz not null default now(),
    decided_at timestamptz,
    decided_by bigint,
    updated_at timestamptz not null default now(),
    check (
        (status = 'PENDING' and decided_at is null and decided_by is null)
        or (status <> 'PENDING' and decided_at is not null and decided_by is not null)
    )
);
create index if not exists system_coin_topups_status_created_idx
    on public.system_coin_topup_requests(status, created_at asc);
create index if not exists system_coin_topups_user_created_idx
    on public.system_coin_topup_requests(telegram_user_id, created_at desc);

create table if not exists public.system_coin_ledger (
    id uuid primary key default gen_random_uuid(),
    telegram_user_id bigint not null references public.system_coin_wallets(telegram_user_id) on delete restrict,
    topup_request_id uuid unique references public.system_coin_topup_requests(id) on delete restrict,
    amount numeric(18,2) not null check (amount <> 0),
    balance_after numeric(18,2) not null check (balance_after >= 0),
    entry_type text not null check (entry_type in ('TOPUP_CREDIT','SPEND','ADMIN_ADJUSTMENT')),
    note text not null default '' check (char_length(note) <= 500),
    created_by bigint not null check (created_by > 0),
    created_at timestamptz not null default now()
);
create index if not exists system_coin_ledger_user_created_idx
    on public.system_coin_ledger(telegram_user_id, created_at desc);

alter table public.system_coin_wallets enable row level security;
alter table public.system_coin_topup_requests enable row level security;
alter table public.system_coin_ledger enable row level security;
revoke all on public.system_coin_wallets, public.system_coin_topup_requests, public.system_coin_ledger from public, anon, authenticated;
grant select on public.system_coin_wallets to service_role;
grant select on public.system_coin_topup_requests to service_role;
grant select on public.system_coin_ledger to service_role;

create or replace function public.request_system_coin_topup(
    p_telegram_user_id bigint,
    p_amount numeric,
    p_payment_details text,
    p_idempotency_key uuid
) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare request_id uuid;
begin
    if p_telegram_user_id <= 0 or p_amount <= 0 or p_amount > 1000000000 then
        raise exception 'Invalid coin top-up amount.';
    end if;
    if char_length(trim(coalesce(p_payment_details, ''))) not between 2 and 500 then
        raise exception 'Provide payment method and transaction reference.';
    end if;
    insert into system_coin_wallets(telegram_user_id) values (p_telegram_user_id)
    on conflict (telegram_user_id) do nothing;
    if p_idempotency_key is null then raise exception 'An idempotency key is required.'; end if;
    insert into system_coin_topup_requests(telegram_user_id, idempotency_key, amount, payment_details)
    values (p_telegram_user_id, p_idempotency_key, round(p_amount, 2), trim(p_payment_details))
    on conflict (idempotency_key) do update set idempotency_key = excluded.idempotency_key
    returning id into request_id;
    return request_id;
end $$;

create or replace function public.decide_system_coin_topup(
    p_request_id uuid,
    p_admin_telegram_user_id bigint,
    p_decision text,
    p_review_note text default null
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare req system_coin_topup_requests%rowtype; new_balance numeric(18,2);
begin
    if p_admin_telegram_user_id <= 0 or p_decision is null or p_decision not in ('APPROVE','REJECT') then
        raise exception 'Invalid top-up decision.';
    end if;
    select * into req from system_coin_topup_requests where id = p_request_id for update;
    if not found then raise exception 'Top-up request not found.'; end if;
    if req.status <> 'PENDING' then raise exception 'This top-up request has already been reviewed.'; end if;
    if p_review_note is not null and char_length(p_review_note) > 500 then
        raise exception 'Review note is too long.';
    end if;

    if p_decision = 'APPROVE' then
        insert into system_coin_wallets(telegram_user_id) values (req.telegram_user_id)
        on conflict (telegram_user_id) do nothing;
        update system_coin_wallets
           set balance = balance + req.amount, updated_at = now()
         where telegram_user_id = req.telegram_user_id
         returning balance into new_balance;
        insert into system_coin_ledger(
            telegram_user_id, topup_request_id, amount, balance_after, entry_type, note, created_by
        ) values (
            req.telegram_user_id, req.id, req.amount, new_balance, 'TOPUP_CREDIT',
            'Manually approved top-up', p_admin_telegram_user_id
        );
        update system_coin_topup_requests
           set status = 'APPROVED', review_note = nullif(trim(p_review_note), ''),
               decided_at = now(), decided_by = p_admin_telegram_user_id, updated_at = now()
         where id = req.id;
    else
        update system_coin_topup_requests
           set status = 'REJECTED', review_note = nullif(trim(p_review_note), ''),
               decided_at = now(), decided_by = p_admin_telegram_user_id, updated_at = now()
         where id = req.id;
        select balance into new_balance from system_coin_wallets where telegram_user_id = req.telegram_user_id;
    end if;

    return jsonb_build_object(
        'id', req.id, 'telegram_user_id', req.telegram_user_id, 'amount', req.amount,
        'status', case when p_decision = 'APPROVE' then 'APPROVED' else 'REJECTED' end,
        'balance', coalesce(new_balance, 0), 'review_note', nullif(trim(p_review_note), '')
    );
end $$;

revoke all on function public.request_system_coin_topup(bigint,numeric,text,uuid) from public, anon, authenticated;
revoke all on function public.decide_system_coin_topup(uuid,bigint,text,text) from public, anon, authenticated;
grant execute on function public.request_system_coin_topup(bigint,numeric,text,uuid) to service_role;
grant execute on function public.decide_system_coin_topup(uuid,bigint,text,text) to service_role;
