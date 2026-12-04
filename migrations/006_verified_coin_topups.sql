-- Provider-verified, replay-protected system coin top-ups.
-- Requires migrations 001-005. Unverified payments remain pending for admin review.

alter table public.system_coin_topup_requests
    add column if not exists payment_provider text,
    add column if not exists payment_transaction_id text,
    add column if not exists payment_receipt_file_id text,
    add column if not exists payment_receipt_fingerprint text,
    add column if not exists payment_verification_status text not null default 'NOT_CHECKED',
    add column if not exists payment_verification_details text,
    add column if not exists payment_verification_method text,
    add column if not exists payment_amount_etb numeric(18,2),
    add column if not exists payment_currency text,
    add column if not exists payment_transaction_at timestamptz,
    add column if not exists payment_payer_name text,
    add column if not exists payment_receiver_name text,
    add column if not exists payment_receiver_account text,
    add column if not exists payment_verified_at timestamptz,
    add column if not exists decision_source text not null default 'ADMIN';

alter table public.system_coin_topup_requests
    drop constraint if exists system_coin_topup_requests_payment_provider_check,
    add constraint system_coin_topup_requests_payment_provider_check
        check (payment_provider is null or payment_provider in ('cbe','telebirr')),
    drop constraint if exists system_coin_topup_requests_payment_verification_status_check,
    add constraint system_coin_topup_requests_payment_verification_status_check
        check (payment_verification_status in ('NOT_CHECKED','VERIFIED','MANUAL_REVIEW','UNVERIFIED','DUPLICATE')),
    drop constraint if exists system_coin_topup_requests_decision_source_check,
    add constraint system_coin_topup_requests_decision_source_check
        check (decision_source in ('ADMIN','AUTO_VERIFIED'));

create unique index if not exists system_coin_topups_provider_transaction_unique
    on public.system_coin_topup_requests(payment_provider, payment_transaction_id)
    where payment_provider is not null and payment_transaction_id is not null;
create unique index if not exists system_coin_topups_receipt_fingerprint_unique
    on public.system_coin_topup_requests(payment_receipt_fingerprint)
    where payment_receipt_fingerprint is not null;
create index if not exists system_coin_topups_verification_status_created_idx
    on public.system_coin_topup_requests(payment_verification_status, created_at desc);

alter table public.system_coin_ledger
    drop constraint if exists system_coin_ledger_created_by_check,
    add constraint system_coin_ledger_created_by_check check (created_by >= 0);

create or replace function public.submit_system_coin_topup_receipt(
    p_telegram_user_id bigint,
    p_amount numeric,
    p_provider text,
    p_transaction_id text,
    p_payment_details text,
    p_receipt_file_id text,
    p_receipt_fingerprint text,
    p_idempotency_key uuid
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare request_id uuid; existing_status text;
begin
    if p_telegram_user_id <= 0 or p_amount <= 0 or p_amount > 1000000000 then
        raise exception 'Invalid coin top-up amount.';
    end if;
    if p_provider not in ('cbe','telebirr') then raise exception 'Unsupported payment provider.'; end if;
    if char_length(trim(coalesce(p_transaction_id,''))) not between 6 and 100 then
        raise exception 'A valid payment transaction reference is required.';
    end if;
    if char_length(trim(coalesce(p_payment_details,''))) not between 2 and 500 then
        raise exception 'Payment receipt details are required.';
    end if;
    if p_receipt_fingerprint is not null and p_receipt_fingerprint !~ '^[a-f0-9]{64}$' then
        raise exception 'Invalid receipt fingerprint.';
    end if;
    if p_idempotency_key is null then raise exception 'An idempotency key is required.'; end if;

    insert into system_coin_wallets(telegram_user_id) values (p_telegram_user_id)
    on conflict (telegram_user_id) do nothing;
    begin
        insert into system_coin_topup_requests(
            telegram_user_id, idempotency_key, amount, payment_details,
            payment_provider, payment_transaction_id, payment_receipt_file_id, payment_receipt_fingerprint
        ) values (
            p_telegram_user_id, p_idempotency_key, round(p_amount,2), trim(p_payment_details),
            p_provider, trim(p_transaction_id), nullif(trim(p_receipt_file_id),''), p_receipt_fingerprint
        ) returning id into request_id;
        return jsonb_build_object('id', request_id, 'duplicate', false, 'status', 'PENDING');
    exception when unique_violation then
        select id, status into request_id, existing_status
          from system_coin_topup_requests where idempotency_key = p_idempotency_key;
        if found then
            return jsonb_build_object('id', request_id, 'duplicate', false, 'status', existing_status);
        end if;
        return jsonb_build_object('id', null, 'duplicate', true, 'status', 'DUPLICATE');
    end;
end $$;

-- Remove the previous function shape if 006 was run before the receipt-page fields were finalized.
drop function if exists public.record_system_coin_topup_verification(uuid,text,text,text,boolean,boolean,numeric,text,timestamptz,text,text,text,text,numeric,integer);

create or replace function public.record_system_coin_topup_verification(
    p_request_id uuid,
    p_provider text,
    p_transaction_id text,
    p_verification_status text,
    p_verified boolean,
    p_auto_credit boolean,
    p_amount_etb numeric,
    p_currency text,
    p_transaction_at timestamptz,
    p_payer_name text,
    p_receiver_name text,
    p_receiver_account text,
    p_verification_method text,
    p_verification_details text,
    p_expected_amount_etb numeric,
    p_max_age_hours integer
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare req system_coin_topup_requests%rowtype; new_balance numeric(18,2); final_status text;
begin
    if p_provider not in ('cbe','telebirr') or p_verification_status not in ('VERIFIED','MANUAL_REVIEW','UNVERIFIED','DUPLICATE') then
        raise exception 'Invalid payment verification result.';
    end if;
    if p_max_age_hours < 1 or p_max_age_hours > 720 then raise exception 'Invalid receipt age limit.'; end if;
    select * into req from system_coin_topup_requests where id = p_request_id for update;
    if not found then raise exception 'Top-up request not found.'; end if;
    if req.payment_provider <> p_provider or req.payment_transaction_id <> p_transaction_id then
        raise exception 'Payment receipt does not match this top-up request.';
    end if;
    if req.status <> 'PENDING' then
        select balance into new_balance from system_coin_wallets where telegram_user_id = req.telegram_user_id;
        return jsonb_build_object('id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,'status',req.status,'balance',coalesce(new_balance,0),'decision_source',req.decision_source);
    end if;

    update system_coin_topup_requests
       set payment_verification_status = p_verification_status,
           payment_verification_details = left(coalesce(p_verification_details,''),500),
           payment_verification_method = nullif(left(coalesce(p_verification_method,''),80),''),
           payment_amount_etb = case when p_amount_etb is null then null else round(p_amount_etb,2) end,
           payment_currency = nullif(upper(left(coalesce(p_currency,''),3)),''),
           payment_transaction_at = p_transaction_at,
           payment_payer_name = nullif(left(trim(coalesce(p_payer_name,'')),150),''),
           payment_receiver_name = nullif(left(trim(coalesce(p_receiver_name,'')),150),''),
           payment_receiver_account = nullif(left(trim(coalesce(p_receiver_account,'')),80),''),
           payment_verified_at = case when p_verified then now() else null end,
           updated_at = now()
     where id = req.id;

    if p_verified and p_auto_credit and p_verification_status = 'VERIFIED'
       and p_verification_method = 'official'
       and p_amount_etb is not null and p_expected_amount_etb is not null
       and round(p_amount_etb,2) = round(p_expected_amount_etb,2)
       and upper(coalesce(p_currency,'')) = 'ETB'
       and p_transaction_at is not null
       and p_transaction_at >= now() - make_interval(hours => p_max_age_hours)
       and p_transaction_at <= now() + interval '5 minutes'
       and nullif(trim(coalesce(p_payer_name,'')),'') is not null then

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
            'Provider verified system coin top-up', 0
        );
        update system_coin_topup_requests
           set status = 'APPROVED', decided_at = now(), decided_by = 0,
               decision_source = 'AUTO_VERIFIED', payment_verification_status = 'VERIFIED',
               payment_verification_details = 'Provider verified; amount, destination, currency, and date matched.',
               updated_at = now()
         where id = req.id;
        final_status := 'APPROVED';
    else
        select balance into new_balance from system_coin_wallets where telegram_user_id = req.telegram_user_id;
        final_status := 'PENDING';
    end if;

    return jsonb_build_object(
        'id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,
        'status',final_status,'balance',coalesce(new_balance,0),
        'decision_source',case when final_status = 'APPROVED' then 'AUTO_VERIFIED' else 'ADMIN_REVIEW' end
    );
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
    if p_review_note is not null and char_length(p_review_note) > 500 then raise exception 'Review note is too long.'; end if;

    if p_decision = 'APPROVE' then
        insert into system_coin_wallets(telegram_user_id) values (req.telegram_user_id)
        on conflict (telegram_user_id) do nothing;
        update system_coin_wallets set balance = balance + req.amount, updated_at = now()
         where telegram_user_id = req.telegram_user_id returning balance into new_balance;
        insert into system_coin_ledger(telegram_user_id,topup_request_id,amount,balance_after,entry_type,note,created_by)
        values(req.telegram_user_id,req.id,req.amount,new_balance,'TOPUP_CREDIT',
            'Manually approved top-up',p_admin_telegram_user_id);
        update system_coin_topup_requests set status='APPROVED',review_note=nullif(trim(p_review_note),''),
            decided_at=now(),decided_by=p_admin_telegram_user_id,decision_source='ADMIN',updated_at=now()
         where id=req.id;
    else
        update system_coin_topup_requests set status='REJECTED',review_note=nullif(trim(p_review_note),''),
            decided_at=now(),decided_by=p_admin_telegram_user_id,decision_source='ADMIN',updated_at=now()
         where id=req.id;
        select balance into new_balance from system_coin_wallets where telegram_user_id=req.telegram_user_id;
    end if;
    return jsonb_build_object(
        'id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,
        'status',case when p_decision='APPROVE' then 'APPROVED' else 'REJECTED' end,
        'balance',coalesce(new_balance,0),'review_note',nullif(trim(p_review_note),'')
    );
end $$;

revoke all on function public.submit_system_coin_topup_receipt(bigint,numeric,text,text,text,text,text,uuid) from public, anon, authenticated;
revoke all on function public.record_system_coin_topup_verification(uuid,text,text,text,boolean,boolean,numeric,text,timestamptz,text,text,text,text,text,numeric,integer) from public, anon, authenticated;
revoke all on function public.decide_system_coin_topup(uuid,bigint,text,text) from public, anon, authenticated;
grant execute on function public.submit_system_coin_topup_receipt(bigint,numeric,text,text,text,text,text,uuid) to service_role;
grant execute on function public.record_system_coin_topup_verification(uuid,text,text,text,boolean,boolean,numeric,text,timestamptz,text,text,text,text,text,numeric,integer) to service_role;
grant execute on function public.decide_system_coin_topup(uuid,bigint,text,text) to service_role;

\n