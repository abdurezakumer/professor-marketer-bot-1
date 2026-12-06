-- Register project staff, offer paid projects to several staff members, and
-- atomically award the assignment to the first staff member who accepts.

alter table public.academic_projects
    add column if not exists paid_system_coins numeric(18,2)
        check (paid_system_coins is null or paid_system_coins > 0);

alter table public.system_coin_ledger
    add column if not exists academic_project_id uuid unique
        references public.academic_projects(id) on delete restrict;

create table if not exists public.academic_project_staff (
    telegram_user_id bigint primary key check (telegram_user_id > 0),
    display_name text not null default '' check (char_length(display_name) <= 120),
    active boolean not null default true,
    registered_by bigint not null check (registered_by > 0),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.academic_project_staff_offers (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null references public.academic_projects(id) on delete restrict,
    staff_telegram_user_id bigint not null references public.academic_project_staff(telegram_user_id) on delete restrict,
    offered_by bigint not null check (offered_by > 0),
    status text not null default 'PENDING'
        check (status in ('PENDING','ACCEPTED','DECLINED','TAKEN')),
    offered_at timestamptz not null default now(),
    responded_at timestamptz,
    unique (project_id, staff_telegram_user_id)
);

create index if not exists academic_project_staff_offers_staff_idx
    on public.academic_project_staff_offers(staff_telegram_user_id, status, offered_at desc);
create index if not exists academic_project_staff_offers_project_idx
    on public.academic_project_staff_offers(project_id, status);

alter table public.academic_project_staff enable row level security;
alter table public.academic_project_staff_offers enable row level security;
revoke all on public.academic_project_staff, public.academic_project_staff_offers from public, anon, authenticated;
grant select, insert, update, delete on public.academic_project_staff, public.academic_project_staff_offers to service_role;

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

    -- Keep the intake rules aligned with academic_project_submit (migration 012).
    if project_row.service_type = 'RESEARCH_PROPOSAL' and not (
        nullif(trim(project_row.project_title), '') is not null
        and nullif(trim(project_row.academic_level), '') is not null
        and project_row.deadline is not null
        and (nullif(trim(project_row.instructions), '') is not null or exists (
            select 1 from public.academic_project_files f
             where f.project_id = project_row.id and f.category = 'CUSTOMER_INSTRUCTIONS'
        ))
    ) then
        return jsonb_build_object('outcome', 'INCOMPLETE');
    end if;
    if project_row.service_type = 'RESEARCH_PAPER' and not (
        nullif(trim(project_row.academic_level), '') is not null
        and project_row.deadline is not null
        and exists (
            select 1 from public.academic_project_files f
             where f.project_id = project_row.id and f.category = 'SUPPORTING_MATERIALS'
        )
        and exists (
            select 1 from public.academic_project_files f
             where f.project_id = project_row.id and f.category = 'RESEARCH_DATA'
        )
        and (nullif(trim(project_row.instructions), '') is not null or exists (
            select 1 from public.academic_project_files f
             where f.project_id = project_row.id and f.category = 'CUSTOMER_INSTRUCTIONS'
        ))
    ) then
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

create or replace function public.offer_academic_project_to_staff(
    p_project uuid,
    p_admin bigint,
    p_staff_ids bigint[]
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
    project_row public.academic_projects;
    staff_id bigint;
    offered_ids bigint[];
begin
    if p_admin is null or p_admin <= 0 then raise exception 'invalid_admin'; end if;
    if coalesce(cardinality(p_staff_ids), 0) = 0 then
        return jsonb_build_object('outcome', 'NO_STAFF_SELECTED', 'staff_ids', '[]'::jsonb);
    end if;
    select * into project_row from public.academic_projects where id = p_project for update;
    if not found or project_row.status <> 'PAID' or project_row.assigned_staff_telegram_user_id is not null then
        return jsonb_build_object('outcome', 'PROJECT_UNAVAILABLE', 'staff_ids', '[]'::jsonb);
    end if;

    foreach staff_id in array p_staff_ids loop
    insert into public.academic_project_staff_offers as existing_offer(project_id, staff_telegram_user_id, offered_by)
        select project_row.id, s.telegram_user_id, p_admin
          from public.academic_project_staff s
         where s.telegram_user_id = staff_id and s.active
        on conflict (project_id, staff_telegram_user_id) do update
            set status = 'PENDING', offered_by = excluded.offered_by,
                offered_at = now(), responded_at = null
            where existing_offer.status in ('DECLINED', 'TAKEN');
    end loop;

    select coalesce(array_agg(o.staff_telegram_user_id order by o.staff_telegram_user_id), '{}'::bigint[])
      into offered_ids
      from public.academic_project_staff_offers o
     where o.project_id = p_project and o.status = 'PENDING'
       and o.staff_telegram_user_id = any(p_staff_ids);
    if coalesce(cardinality(offered_ids), 0) = 0 then
        return jsonb_build_object('outcome', 'NO_ACTIVE_STAFF', 'staff_ids', '[]'::jsonb);
    end if;
    insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
    values(project_row.id, p_admin, 'STAFF_OFFERS_SENT', jsonb_build_object('staff_telegram_user_ids', offered_ids));
    return jsonb_build_object('outcome', 'OFFERED', 'staff_ids', to_jsonb(offered_ids));
end;
$$;

create or replace function public.respond_academic_project_offer(
    p_project uuid,
    p_staff bigint,
    p_accept boolean
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
    project_row public.academic_projects;
    offer_row public.academic_project_staff_offers;
    taken_ids bigint[];
begin
    if p_staff is null or p_staff <= 0 then raise exception 'invalid_staff'; end if;
    select * into project_row from public.academic_projects where id = p_project for update;
    if not found then return jsonb_build_object('outcome', 'PROJECT_UNAVAILABLE'); end if;
    select * into offer_row from public.academic_project_staff_offers
     where project_id = p_project and staff_telegram_user_id = p_staff for update;
    if not found then return jsonb_build_object('outcome', 'OFFER_NOT_FOUND'); end if;
    if offer_row.status <> 'PENDING' then
        return jsonb_build_object('outcome', offer_row.status, 'project', to_jsonb(project_row));
    end if;

    if not exists (
        select 1 from public.academic_project_staff
         where telegram_user_id = p_staff and active
    ) then
        update public.academic_project_staff_offers
           set status = 'DECLINED', responded_at = now()
         where id = offer_row.id;
        return jsonb_build_object('outcome', 'STAFF_INACTIVE');
    end if;
    if project_row.status <> 'PAID' or project_row.assigned_staff_telegram_user_id is not null then
        update public.academic_project_staff_offers
           set status = 'TAKEN', responded_at = now()
         where id = offer_row.id;
        return jsonb_build_object('outcome', 'TAKEN', 'project', to_jsonb(project_row));
    end if;

    if not p_accept then
        update public.academic_project_staff_offers
           set status = 'DECLINED', responded_at = now()
         where id = offer_row.id;
        insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
        values(project_row.id, p_staff, 'STAFF_OFFER_DECLINED', '{}'::jsonb);
        return jsonb_build_object('outcome', 'DECLINED');
    end if;

    update public.academic_projects
       set status = 'ASSIGNED', assigned_staff_telegram_user_id = p_staff, updated_at = now()
     where id = p_project
     returning * into project_row;
    update public.academic_project_staff_offers
       set status = 'ACCEPTED', responded_at = now()
     where id = offer_row.id;
    with changed as (
        update public.academic_project_staff_offers
           set status = 'TAKEN', responded_at = now()
         where project_id = p_project and status = 'PENDING' and staff_telegram_user_id <> p_staff
         returning staff_telegram_user_id
    )
    select coalesce(array_agg(staff_telegram_user_id), '{}'::bigint[])
      into taken_ids from changed;
    insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
    values(project_row.id, p_staff, 'STAFF_OFFER_ACCEPTED', jsonb_build_object('other_staff_notified', taken_ids));
    return jsonb_build_object(
        'outcome', 'ACCEPTED', 'project', to_jsonb(project_row), 'taken_staff_ids', to_jsonb(taken_ids)
    );
end;
$$;

create or replace function public.admin_take_academic_project(
    p_project uuid,
    p_admin bigint
) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
    project_row public.academic_projects;
    previous_staff bigint;
    taken_ids bigint[];
begin
    if p_admin is null or p_admin <= 0 then raise exception 'invalid_admin'; end if;
    select * into project_row from public.academic_projects where id = p_project for update;
    if not found or project_row.status not in ('PAID','ASSIGNED','IN_PROGRESS','REVISION_REQUESTED') then
        return jsonb_build_object('outcome', 'PROJECT_UNAVAILABLE');
    end if;
    previous_staff := project_row.assigned_staff_telegram_user_id;
    update public.academic_projects
       set status = 'IN_PROGRESS', assigned_staff_telegram_user_id = p_admin,
           progress_percent = case when project_row.status = 'REVISION_REQUESTED' then 90 else progress_percent end,
           updated_at = now()
     where id = p_project
     returning * into project_row;
    with changed as (
        update public.academic_project_staff_offers
           set status = 'TAKEN', responded_at = now()
         where project_id = p_project and status = 'PENDING'
         returning staff_telegram_user_id
    )
    select coalesce(array_agg(staff_telegram_user_id), '{}'::bigint[])
      into taken_ids from changed;
    insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
    values(project_row.id, p_admin, 'ADMIN_SELF_ASSIGNED', jsonb_build_object(
        'previous_assignee_telegram_user_id', previous_staff, 'other_staff_notified', taken_ids
    ));
    return jsonb_build_object(
        'outcome', 'ASSIGNED', 'project', to_jsonb(project_row),
        'previous_staff_id', previous_staff, 'taken_staff_ids', to_jsonb(taken_ids)
    );
end;
$$;

revoke all on function public.academic_project_submit_fixed_coin_payment(uuid,bigint,numeric,numeric,boolean) from public, anon, authenticated;
revoke all on function public.offer_academic_project_to_staff(uuid,bigint,bigint[]) from public, anon, authenticated;
revoke all on function public.respond_academic_project_offer(uuid,bigint,boolean) from public, anon, authenticated;
revoke all on function public.admin_take_academic_project(uuid,bigint) from public, anon, authenticated;
grant execute on function public.academic_project_submit_fixed_coin_payment(uuid,bigint,numeric,numeric,boolean) to service_role;
grant execute on function public.offer_academic_project_to_staff(uuid,bigint,bigint[]) to service_role;
grant execute on function public.respond_academic_project_offer(uuid,bigint,boolean) to service_role;
grant execute on function public.admin_take_academic_project(uuid,bigint) to service_role;
