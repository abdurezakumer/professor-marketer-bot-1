-- Enforce the CBE top-up receiver, minimum package payment, and strict 72-hour window.
-- Also persists the package's ETB requirement for safe admin review decisions.

alter table public.system_coin_topup_requests
    add column if not exists payment_expected_amount_etb numeric(18,2),
    drop constraint if exists system_coin_topup_requests_status_check,
    add constraint system_coin_topup_requests_status_check
        check (status in ('PENDING','APPROVED','REJECTED','EXPIRED')),
    drop constraint if exists system_coin_topup_requests_payment_verification_status_check,
    add constraint system_coin_topup_requests_payment_verification_status_check
        check (payment_verification_status in ('NOT_CHECKED','VERIFIED','MANUAL_REVIEW','UNVERIFIED','DUPLICATE','EXPIRED')),
    drop constraint if exists system_coin_topup_requests_decision_source_check,
    add constraint system_coin_topup_requests_decision_source_check
        check (decision_source in ('ADMIN','AUTO_VERIFIED','SYSTEM_EXPIRED'));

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
declare
    req system_coin_topup_requests%rowtype;
    new_balance numeric(18,2);
    final_status text;
    receipt_expired boolean;
begin
    if p_provider not in ('cbe','telebirr')
       or p_verification_status not in ('VERIFIED','MANUAL_REVIEW','UNVERIFIED','DUPLICATE','EXPIRED') then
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
        return jsonb_build_object('id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,
            'status',req.status,'balance',coalesce(new_balance,0),'decision_source',req.decision_source);
    end if;

    receipt_expired := p_verification_status = 'EXPIRED'
        or (p_transaction_at is not null and
            (p_transaction_at < now() - interval '72 hours' or p_transaction_at > now()));

    update system_coin_topup_requests
       set payment_verification_status = case when receipt_expired then 'EXPIRED' else p_verification_status end,
           payment_verification_details = left(coalesce(p_verification_details,''),500),
           payment_verification_method = nullif(left(coalesce(p_verification_method,''),80),''),
           payment_amount_etb = case when p_amount_etb is null then null else round(p_amount_etb,2) end,
           payment_expected_amount_etb = case when p_expected_amount_etb is null then null else round(p_expected_amount_etb,2) end,
           payment_currency = nullif(upper(left(coalesce(p_currency,''),3)),''),
           payment_transaction_at = p_transaction_at,
           payment_payer_name = nullif(left(trim(coalesce(p_payer_name,'')),150),''),
           payment_receiver_name = nullif(left(trim(coalesce(p_receiver_name,'')),150),''),
           payment_receiver_account = nullif(left(trim(coalesce(p_receiver_account,'')),80),''),
           payment_verified_at = case when p_verified then now() else null end,
           updated_at = now()
     where id = req.id;

    if receipt_expired then
        update system_coin_topup_requests
           set status = 'EXPIRED', decided_at = now(), decided_by = 0,
               decision_source = 'SYSTEM_EXPIRED',
               payment_verification_status = 'EXPIRED',
               payment_verification_details = left(coalesce(nullif(trim(p_verification_details),''),
                   'Receipt is outside the strict 72-hour payment window.'),500),
               updated_at = now()
         where id = req.id;
        select balance into new_balance from system_coin_wallets where telegram_user_id = req.telegram_user_id;
        return jsonb_build_object('id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,
            'status','EXPIRED','balance',coalesce(new_balance,0),'decision_source','SYSTEM_EXPIRED');
    end if;

    if p_verified and p_auto_credit and p_verification_status = 'VERIFIED'
       and p_verification_method = 'official'
       and p_amount_etb is not null and p_expected_amount_etb is not null
       and round(p_amount_etb,2) >= round(p_expected_amount_etb,2)
       and upper(coalesce(p_currency,'')) = 'ETB'
       and p_transaction_at is not null
       and p_transaction_at >= now() - interval '72 hours'
       and p_transaction_at <= now()
       and regexp_replace(lower(coalesce(p_receiver_name,'')), '[^[:alnum:]]', '', 'g') = 'abedurazakumerimam'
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
               payment_verification_details = 'Provider verified; exact receiver, minimum amount, currency, and 72-hour date matched.',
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
declare
    req system_coin_topup_requests%rowtype;
    new_balance numeric(18,2);
begin
    if p_admin_telegram_user_id <= 0 or p_decision is null or p_decision not in ('APPROVE','REJECT') then
        raise exception 'Invalid top-up decision.';
    end if;
    select * into req from system_coin_topup_requests where id = p_request_id for update;
    if not found then raise exception 'Top-up request not found.'; end if;
    if req.status <> 'PENDING' then raise exception 'This top-up request has already been reviewed.'; end if;
    if p_review_note is not null and char_length(p_review_note) > 500 then raise exception 'Review note is too long.'; end if;

    if p_decision = 'APPROVE' then
        if req.payment_transaction_at is not null and
           (req.payment_transaction_at < now() - interval '72 hours' or req.payment_transaction_at > now()) then
            update system_coin_topup_requests set status='EXPIRED',payment_verification_status='EXPIRED',
                payment_verification_details='Receipt is outside the strict 72-hour payment window.',
                decided_at=now(),decided_by=0,decision_source='SYSTEM_EXPIRED',updated_at=now()
             where id=req.id;
            select balance into new_balance from system_coin_wallets where telegram_user_id=req.telegram_user_id;
            return jsonb_build_object('id',req.id,'telegram_user_id',req.telegram_user_id,'amount',req.amount,
                'status','EXPIRED','balance',coalesce(new_balance,0),'decision_source','SYSTEM_EXPIRED');
        end if;

        if req.payment_receiver_name is not null
           and regexp_replace(lower(req.payment_receiver_name), '[^[:alnum:]]', '', 'g') <> 'abedurazakumerimam' then
            raise exception 'The receipt receiver must be Abedurazak Umer Imam.';
        end if;
        if req.payment_amount_etb is not null and req.payment_expected_amount_etb is not null
           and req.payment_amount_etb < req.payment_expected_amount_etb then
            raise exception 'The receipt amount is below the selected package price.';
        end if;

        if req.payment_verification_method = 'official' then
            if req.payment_verification_status = 'UNVERIFIED' then
                raise exception 'The official receipt does not show a completed payment.';
            end if;
            if regexp_replace(lower(coalesce(req.payment_receiver_name,'')), '[^[:alnum:]]', '', 'g') <> 'abedurazakumerimam' then
                raise exception 'The official receipt receiver must be Abedurazak Umer Imam.';
            end if;
            if req.payment_amount_etb is null or req.payment_expected_amount_etb is null
               or req.payment_amount_etb < req.payment_expected_amount_etb then
                raise exception 'The official receipt amount is below the selected package price.';
            end if;
            if upper(coalesce(req.payment_currency,'')) <> 'ETB' then
                raise exception 'The official receipt must be in ETB.';
            end if;
            if req.payment_transaction_at is null then
                raise exception 'The official receipt transaction time is missing.';
            end if;
        end if;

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

revoke all on function public.record_system_coin_topup_verification(uuid,text,text,text,boolean,boolean,numeric,text,timestamptz,text,text,text,text,text,numeric,integer) from public, anon, authenticated;
revoke all on function public.decide_system_coin_topup(uuid,bigint,text,text) from public, anon, authenticated;
grant execute on function public.record_system_coin_topup_verification(uuid,text,text,text,boolean,boolean,numeric,text,timestamptz,text,text,text,text,text,numeric,integer) to service_role;
grant execute on function public.decide_system_coin_topup(uuid,bigint,text,text) to service_role;
