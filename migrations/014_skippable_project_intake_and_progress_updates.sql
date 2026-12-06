-- Allow customers to explicitly skip intake items and retain that choice on the project.
alter table public.academic_projects
    add column if not exists skipped_fields text[] not null default '{}'::text[];

create or replace function public.academic_project_intake_is_complete(p_project uuid)
returns boolean
language plpgsql security definer set search_path=public,pg_temp as $$
declare
    p public.academic_projects;
    skipped text[];
begin
    select * into p from public.academic_projects where id = p_project;
    if not found then return false; end if;
    skipped := coalesce(p.skipped_fields, '{}'::text[]);

    return case
        when p.service_type = 'RESEARCH_PROPOSAL' then
            (nullif(trim(p.project_title), '') is not null or 'project_title' = any(skipped))
            and (nullif(trim(p.academic_level), '') is not null or 'academic_level' = any(skipped))
            and (p.deadline is not null or 'deadline' = any(skipped))
            and (nullif(trim(p.instructions), '') is not null or exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'CUSTOMER_INSTRUCTIONS'
            ) or 'instructions' = any(skipped))
        when p.service_type = 'RESEARCH_PAPER' then
            (nullif(trim(p.academic_level), '') is not null or 'academic_level' = any(skipped))
            and (p.deadline is not null or 'deadline' = any(skipped))
            and (exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'SUPPORTING_MATERIALS'
            ) or 'file:supporting' = any(skipped))
            and (exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'RESEARCH_DATA'
            ) or 'file:research' = any(skipped))
            and (nullif(trim(p.instructions), '') is not null or exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'CUSTOMER_INSTRUCTIONS'
            ) or 'instructions' = any(skipped))
        else
            (exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'SUPPORTING_MATERIALS'
            ) or 'file:supporting' = any(skipped))
            and (nullif(trim(p.instructions), '') is not null or exists (
                select 1 from public.academic_project_files f
                 where f.project_id = p.id and f.category = 'CUSTOMER_INSTRUCTIONS'
            ) or 'instructions' = any(skipped))
    end;
end;
$$;

create or replace function public.academic_project_submit(p_project uuid, p_telegram_user_id bigint)
returns setof public.academic_projects
language plpgsql security definer set search_path=public,pg_temp as $$
declare x public.academic_projects;
begin
    update public.academic_projects p
       set status='SUBMITTED', submitted_at=now(), updated_at=now()
     where p.id=p_project
       and p.telegram_user_id=p_telegram_user_id
       and p.status='DRAFT'
       and public.academic_project_intake_is_complete(p.id)
    returning p.* into x;

    if not found then return; end if;
    insert into public.academic_project_events(project_id,actor_telegram_user_id,event_type,details)
    values(x.id,p_telegram_user_id,'SUBMITTED',jsonb_build_object('status',x.status,'skipped_fields',x.skipped_fields));
    return next x;
end;
$$;

create or replace function public.academic_project_submit_fixed_coin_payment(
    p_project uuid,
    p_telegram_user_id bigint,
    p_etb_per_coin numeric,
    p_max_reward_percentage numeric,
    p_risk_review_enabled boolean
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
    project_row public.academic_projects;
    fixed_etb numeric(12,2);
    coin_cost numeric(18,2);
    new_balance numeric(18,2);
    commission_result jsonb;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'invalid_customer';
    end if;
    if p_etb_per_coin is null or p_etb_per_coin <= 0 then
        raise exception 'invalid_coin_rate';
    end if;

    select * into project_row
      from public.academic_projects
     where id = p_project and telegram_user_id = p_telegram_user_id
     for update;
    if not found then
        return jsonb_build_object('outcome', 'NOT_FOUND');
    end if;
    if project_row.status <> 'DRAFT' then
        return jsonb_build_object('outcome', 'ALREADY_SUBMITTED', 'project', to_jsonb(project_row));
    end if;

    fixed_etb := case project_row.service_type
        when 'RESEARCH_PROPOSAL' then 2000.00
        when 'RESEARCH_PAPER' then 3000.00
        else null
    end;
    if fixed_etb is null then
        return jsonb_build_object('outcome', 'NOT_FIXED_PRICE_TYPE');
    end if;

    if not public.academic_project_intake_is_complete(project_row.id) then
        return jsonb_build_object('outcome', 'INCOMPLETE');
    end if;

    coin_cost := ceil((fixed_etb / p_etb_per_coin) * 100) / 100;
    insert into public.system_coin_wallets(telegram_user_id)
    values (p_telegram_user_id)
    on conflict (telegram_user_id) do nothing;
    select balance into new_balance
      from public.system_coin_wallets
     where telegram_user_id = p_telegram_user_id
     for update;
    if new_balance < coin_cost then
        return jsonb_build_object(
            'outcome', 'INSUFFICIENT_BALANCE',
            'balance', new_balance,
            'required_coins', coin_cost,
            'fixed_price_etb', fixed_etb
        );
    end if;

    update public.system_coin_wallets
       set balance = balance - coin_cost, updated_at = now()
     where telegram_user_id = p_telegram_user_id
     returning balance into new_balance;

    update public.academic_projects
       set status = 'PAID',
           quoted_amount = fixed_etb,
           quote_currency = 'ETB',
           paid_system_coins = coin_cost,
           submitted_at = now(),
           updated_at = now()
     where id = project_row.id
     returning * into project_row;

    insert into public.system_coin_ledger(
        telegram_user_id, academic_project_id, amount, balance_after, entry_type, note, created_by
    ) values (
        p_telegram_user_id, project_row.id, -coin_cost, new_balance, 'SPEND',
        'Fixed-price academic project ' || project_row.project_code || ' · ' || fixed_etb::text || ' ETB',
        p_telegram_user_id
    );
    insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
    values
        (project_row.id, p_telegram_user_id, 'SUBMITTED', jsonb_build_object('status', 'PAID')),
        (project_row.id, p_telegram_user_id, 'SYSTEM_COIN_PAYMENT', jsonb_build_object(
            'fixed_price_etb', fixed_etb, 'system_coins_spent', coin_cost, 'balance_after', new_balance
        ));

    commission_result := public.process_verified_referral_payment(
        jsonb_build_object(
            'payment_id', 'academic-project:' || project_row.id::text || ':coin-payment-v1',
            'order_id', project_row.project_code,
            'customer_id', project_row.customer_id::text,
            'customer_telegram_user_id', project_row.telegram_user_id,
            'amount_received', fixed_etb,
            'currency', 'ETB',
            'payment_status', 'VERIFIED',
            'refund_status', 'NOT_REFUNDED',
            'verified_at', now(),
            'service_key', project_row.service_type,
            'is_first_time_customer', false
        ),
        p_max_reward_percentage,
        p_risk_review_enabled
    );

    return jsonb_build_object(
        'outcome', 'PAID',
        'project', to_jsonb(project_row),
        'balance', new_balance,
        'commission', coalesce(commission_result, jsonb_build_object('outcome', 'NO_REWARD'))
    );
end;
$$;

revoke all on function public.academic_project_intake_is_complete(uuid) from public,anon,authenticated;
revoke all on function public.academic_project_submit(uuid,bigint) from public,anon,authenticated;
revoke all on function public.academic_project_submit_fixed_coin_payment(uuid,bigint,numeric,numeric,boolean) from public,anon,authenticated;
grant execute on function public.academic_project_intake_is_complete(uuid) to service_role;
grant execute on function public.academic_project_submit(uuid,bigint) to service_role;
grant execute on function public.academic_project_submit_fixed_coin_payment(uuid,bigint,numeric,numeric,boolean) to service_role;
