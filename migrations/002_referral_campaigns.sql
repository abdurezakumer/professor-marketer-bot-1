-- Phase 2 referral program. Additive only: it does not replace Phase 1 records.
-- Payment/order identifiers are external references because Phase 1 has no order or payment tables.

create table if not exists public.referral_campaigns (
    id uuid primary key default gen_random_uuid(),
    idempotency_key uuid unique,
    name text not null check (char_length(name) between 3 and 120),
    description text not null,
    objective text not null,
    status text not null default 'DRAFT'
      check (status in ('DRAFT','SCHEDULED','ACTIVE','PAUSED','COMPLETED','CANCELLED','EXHAUSTED')),
    reward_type text not null check (reward_type in ('FIXED','PERCENTAGE')),
    reward_amount numeric(18,4),
    reward_percentage numeric(7,4),
    currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
    currency_minor_units smallint not null check (currency_minor_units between 0 and 4),
    minimum_qualifying_amount numeric(18,4) not null default 0 check (minimum_qualifying_amount >= 0),
    maximum_reward_per_order numeric(18,4) check (maximum_reward_per_order is null or maximum_reward_per_order > 0),
    maximum_reward_per_customer numeric(18,4) check (maximum_reward_per_customer is null or maximum_reward_per_customer > 0),
    maximum_reward_per_referrer numeric(18,4) check (maximum_reward_per_referrer is null or maximum_reward_per_referrer > 0),
    minimum_withdrawal_amount numeric(18,4) not null check (minimum_withdrawal_amount > 0),
    budget_limit numeric(18,4) check (budget_limit is null or budget_limit > 0),
    budget_reserved numeric(18,4) not null default 0 check (budget_reserved >= 0),
    budget_spent numeric(18,4) not null default 0 check (budget_spent >= 0),
    budget_reserves_pending boolean not null default true,
    eligible_services text[] not null default '{}',
    target_audience text not null,
    landing_message text,
    campaign_start_at timestamptz not null,
    campaign_end_at timestamptz not null,
    attribution_policy text not null default 'first_valid' check (attribution_policy = 'first_valid'),
    attribution_window_days integer not null default 30 check (attribution_window_days between 1 and 365),
    new_customer_only boolean not null default true,
    reward_requires_manual_approval boolean not null default true,
    maximum_referrals_per_participant integer check (maximum_referrals_per_participant is null or maximum_referrals_per_participant > 0),
    maximum_referral_posts_per_week integer not null default 2 check (maximum_referral_posts_per_week between 0 and 20),
    minimum_promotion_spacing_hours integer not null default 72 check (minimum_promotion_spacing_hours between 0 and 8760),
    terms text not null,
    created_by bigint not null,
    activated_by bigint,
    activated_at timestamptz,
    configuration_version integer not null default 1 check (configuration_version > 0),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (campaign_end_at > campaign_start_at),
    check ((reward_type = 'FIXED' and reward_amount > 0 and reward_percentage is null)
        or (reward_type = 'PERCENTAGE' and reward_percentage > 0 and reward_percentage <= 100 and reward_amount is null))
);
create index if not exists referral_campaigns_status_time_idx on public.referral_campaigns(status, campaign_start_at, campaign_end_at);

create table if not exists public.referral_participants (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.referral_campaigns(id) on delete restrict,
    telegram_user_id bigint not null check (telegram_user_id > 0),
    referral_code text not null unique check (referral_code ~ '^[A-Z0-9]{10,32}$'),
    status text not null default 'ACTIVE' check (status in ('ACTIVE','SUSPENDED','CLOSED')),
    terms_accepted_at timestamptz not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (campaign_id, telegram_user_id),
    unique (id, campaign_id)
);
create index if not exists referral_participants_campaign_idx on public.referral_participants(campaign_id, created_at desc);
create index if not exists referral_participants_telegram_idx on public.referral_participants(telegram_user_id, created_at desc);

create table if not exists public.referral_attributions (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.referral_campaigns(id) on delete restrict,
    participant_id uuid not null references public.referral_participants(id) on delete restrict,
    referred_telegram_user_id bigint not null unique check (referred_telegram_user_id > 0),
    referral_code text not null,
    acquisition_source text not null default 'telegram_deep_link',
    attributed_at timestamptz not null default now(),
    first_bot_start_at timestamptz not null default now(),
    attribution_status text not null default 'ATTRIBUTED'
      check (attribution_status in ('ATTRIBUTED','QUALIFIED','EXPIRED','DISQUALIFIED','REVERSED')),
    qualification_status text not null default 'NOT_QUALIFIED'
      check (qualification_status in ('NOT_QUALIFIED','PENDING_VALIDATION','PENDING_APPROVAL','QUALIFIED','REJECTED','REVERSED')),
    qualified_order_id text,
    qualified_payment_id text,
    qualified_at timestamptz,
    risk_status text not null default 'CLEAR' check (risk_status in ('CLEAR','REVIEW','CONFIRMED')),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    foreign key (participant_id, campaign_id) references public.referral_participants(id, campaign_id) on delete restrict
);
create index if not exists referral_attributions_participant_idx on public.referral_attributions(participant_id, attributed_at desc);
create index if not exists referral_attributions_campaign_status_idx on public.referral_attributions(campaign_id, qualification_status, attributed_at desc);
create index if not exists referral_attributions_referred_idx on public.referral_attributions(referred_telegram_user_id, attributed_at desc);

create table if not exists public.referral_rewards (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.referral_campaigns(id) on delete restrict,
    participant_id uuid not null references public.referral_participants(id) on delete restrict,
    attribution_id uuid not null references public.referral_attributions(id) on delete restrict,
    referred_telegram_user_id bigint not null,
    qualifying_order_id text not null,
    qualifying_payment_id text not null unique,
    customer_was_first_time boolean not null default false,
    reward_type text not null check (reward_type in ('FIXED','PERCENTAGE')),
    reward_amount numeric(18,4) not null check (reward_amount > 0),
    currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
    qualifying_amount numeric(18,4) not null check (qualifying_amount > 0),
    calculation_basis text not null check (calculation_basis in ('fixed_per_qualifying_order','percentage_of_verified_payment')),
    campaign_snapshot jsonb not null,
    budget_reserved boolean not null default false,
    reversed_amount numeric(18,4) not null default 0 check (reversed_amount >= 0),
    status text not null check (status in ('PENDING_VALIDATION','PENDING_APPROVAL','APPROVED','AVAILABLE','RESERVED_FOR_WITHDRAWAL','PAID','REJECTED','REVERSED','EXPIRED')),
    risk_status text not null default 'CLEAR' check (risk_status in ('CLEAR','REVIEW','CONFIRMED')),
    approved_by bigint,
    approved_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists referral_rewards_participant_idx on public.referral_rewards(participant_id, created_at desc);
create index if not exists referral_rewards_campaign_status_idx on public.referral_rewards(campaign_id, status, created_at desc);
create index if not exists referral_rewards_order_idx on public.referral_rewards(qualifying_order_id);
create unique index if not exists referral_rewards_one_reward_per_order_idx
  on public.referral_rewards(campaign_id,qualifying_order_id);

create table if not exists public.withdrawal_requests (
    id uuid primary key default gen_random_uuid(),
    idempotency_key uuid not null unique,
    participant_id uuid not null references public.referral_participants(id) on delete restrict,
    requested_amount numeric(18,4) not null check (requested_amount > 0),
    currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
    status text not null default 'REQUESTED' check (status in ('REQUESTED','RESERVED','UNDER_REVIEW','APPROVED','PAID','REJECTED','CANCELLED')),
    payout_method text not null,
    payout_details_ciphertext text not null,
    payout_details_masked text not null,
    reserved_amount numeric(18,4) not null default 0 check (reserved_amount >= 0),
    available_balance_at_request numeric(18,4) not null,
    reviewed_by bigint,
    reviewed_at timestamptz,
    payment_reference text,
    paid_at timestamptz,
    rejection_reason text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists withdrawal_requests_queue_idx on public.withdrawal_requests(status, created_at desc);
create index if not exists withdrawal_requests_participant_idx on public.withdrawal_requests(participant_id, created_at desc);
create unique index if not exists withdrawal_one_open_per_participant_idx on public.withdrawal_requests(participant_id)
  where status in ('REQUESTED','RESERVED','UNDER_REVIEW','APPROVED');
create unique index if not exists withdrawal_unique_paid_reference_idx on public.withdrawal_requests(payout_method,payment_reference)
  where status='PAID' and payment_reference is not null;

create table if not exists public.reward_ledger (
    id uuid primary key default gen_random_uuid(),
    transaction_group_id uuid not null default gen_random_uuid(),
    participant_id uuid not null references public.referral_participants(id) on delete restrict,
    reward_id uuid references public.referral_rewards(id) on delete restrict,
    withdrawal_id uuid references public.withdrawal_requests(id) on delete restrict,
    transaction_type text not null check (transaction_type in ('REWARD_EARNED','WITHDRAWAL_RESERVED','WITHDRAWAL_RELEASED','WITHDRAWAL_PAID','REWARD_REVERSED','ADMIN_ADJUSTMENT')),
    balance_bucket text not null check (balance_bucket in ('AVAILABLE','RESERVED','PAID')),
    amount numeric(18,4) not null,
    currency char(3) not null check (currency ~ '^[A-Z]{3}$'),
    transaction_reference text,
    reversal_of_transaction_id uuid references public.reward_ledger(id) on delete restrict,
    reason text not null,
    actor_telegram_id bigint,
    created_at timestamptz not null default now(),
    check ((balance_bucket = 'PAID' and amount >= 0) or balance_bucket <> 'PAID')
);
create index if not exists reward_ledger_participant_idx on public.reward_ledger(participant_id, currency, created_at desc);
create index if not exists reward_ledger_reward_idx on public.reward_ledger(reward_id, balance_bucket);
create index if not exists reward_ledger_withdrawal_idx on public.reward_ledger(withdrawal_id, created_at);

create table if not exists public.referral_risk_events (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid references public.referral_campaigns(id) on delete restrict,
    participant_id uuid references public.referral_participants(id) on delete restrict,
    referred_telegram_user_id bigint,
    reward_id uuid references public.referral_rewards(id) on delete restrict,
    risk_type text not null,
    severity text not null check (severity in ('LOW','MEDIUM','HIGH')),
    details jsonb not null default '{}',
    status text not null default 'OPEN' check (status in ('OPEN','CLEARED','CONFIRMED')),
    reviewed_by bigint,
    review_reason text,
    reviewed_at timestamptz,
    created_at timestamptz not null default now()
);
create index if not exists referral_risk_queue_idx on public.referral_risk_events(status, severity, created_at desc);

create table if not exists public.referral_campaign_events (
    id uuid primary key default gen_random_uuid(),
    campaign_id uuid not null references public.referral_campaigns(id) on delete restrict,
    event_type text not null,
    participant_id uuid references public.referral_participants(id) on delete restrict,
    referred_telegram_user_id bigint,
    related_order_id text,
    related_payment_id text,
    metadata jsonb not null default '{}',
    occurred_at timestamptz not null default now()
);
create index if not exists referral_campaign_events_type_time_idx on public.referral_campaign_events(campaign_id, event_type, occurred_at desc);
create unique index if not exists referral_campaign_events_budget_notice_once_idx
  on public.referral_campaign_events(campaign_id) where event_type='BUDGET_THRESHOLD_80';

create table if not exists public.referral_refund_events (
    refund_id text primary key,
    qualifying_payment_id text not null,
    reward_id uuid not null references public.referral_rewards(id) on delete restrict,
    refund_amount numeric(18,4) not null check (refund_amount > 0),
    reversal_amount numeric(18,4) not null default 0 check (reversal_amount >= 0),
    outcome text not null check (outcome in ('PROCESSING','REVERSED','NO_ADJUSTMENT','MANUAL_REVIEW_REQUIRED','PAID_REWARD_REQUIRES_MANUAL_REVIEW')),
    actor_telegram_id bigint not null,
    created_at timestamptz not null default now()
);

do $$ begin
  if not exists(select 1 from pg_constraint where conname='content_posts_referral_campaign_fk') then
    alter table public.content_posts add constraint content_posts_referral_campaign_fk
      foreign key(campaign_id) references public.referral_campaigns(id) on delete restrict;
  end if;
end $$;

create or replace function public.referral_ledger_immutable()
returns trigger language plpgsql as $$
begin
    raise exception 'reward_ledger_is_append_only';
end $$;
drop trigger if exists reward_ledger_no_update on public.reward_ledger;
create trigger reward_ledger_no_update before update or delete on public.reward_ledger
for each row execute function public.referral_ledger_immutable();

create or replace function public.create_referral_campaign(p_campaign jsonb, p_admin bigint, p_idempotency_key uuid)
returns public.referral_campaigns language plpgsql security definer set search_path = public as $$
declare result public.referral_campaigns;
begin
    select * into result from referral_campaigns where idempotency_key = p_idempotency_key;
    if found then return result; end if;
    insert into referral_campaigns (
        idempotency_key,name,description,objective,reward_type,reward_amount,reward_percentage,currency,currency_minor_units,
        minimum_qualifying_amount,maximum_reward_per_order,maximum_reward_per_customer,maximum_reward_per_referrer,
        minimum_withdrawal_amount,budget_limit,budget_reserves_pending,eligible_services,target_audience,landing_message,
        campaign_start_at,campaign_end_at,attribution_window_days,new_customer_only,reward_requires_manual_approval,
        maximum_referrals_per_participant,maximum_referral_posts_per_week,minimum_promotion_spacing_hours,terms,created_by
    ) values (
        p_idempotency_key,p_campaign->>'name',p_campaign->>'description',p_campaign->>'objective',p_campaign->>'reward_type',
        nullif(p_campaign->>'reward_amount','')::numeric,nullif(p_campaign->>'reward_percentage','')::numeric,
        upper(p_campaign->>'currency'),(p_campaign->>'currency_minor_units')::smallint,
        coalesce(nullif(p_campaign->>'minimum_qualifying_amount','')::numeric,0),
        nullif(p_campaign->>'maximum_reward_per_order','')::numeric,nullif(p_campaign->>'maximum_reward_per_customer','')::numeric,
        nullif(p_campaign->>'maximum_reward_per_referrer','')::numeric,(p_campaign->>'minimum_withdrawal_amount')::numeric,
        nullif(p_campaign->>'budget_limit','')::numeric,coalesce((p_campaign->>'budget_reserves_pending')::boolean,true),
        coalesce(array(select jsonb_array_elements_text(coalesce(p_campaign->'eligible_services','[]'::jsonb))), '{}'),
        coalesce(p_campaign->>'target_audience',''),nullif(p_campaign->>'landing_message',''),
        (p_campaign->>'campaign_start_at')::timestamptz,(p_campaign->>'campaign_end_at')::timestamptz,
        coalesce((p_campaign->>'attribution_window_days')::integer,30),coalesce((p_campaign->>'new_customer_only')::boolean,true),
        coalesce((p_campaign->>'reward_requires_manual_approval')::boolean,true),
        nullif(p_campaign->>'maximum_referrals_per_participant','')::integer,
        coalesce((p_campaign->>'maximum_referral_posts_per_week')::integer,2),
        coalesce((p_campaign->>'minimum_promotion_spacing_hours')::integer,72),p_campaign->>'terms',p_admin
    ) returning * into result;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state)
    values(p_admin,'referral_campaign_created','referral_campaign',result.id::text,
        jsonb_build_object('status',result.status,'reward_type',result.reward_type,'currency',result.currency));
    return result;
end $$;

create or replace function public.update_referral_campaign_draft(p_campaign_id uuid,p_campaign jsonb,p_admin bigint)
returns public.referral_campaigns language plpgsql security definer set search_path = public as $$
declare result referral_campaigns;
begin
    update referral_campaigns set name=p_campaign->>'name',description=p_campaign->>'description',objective=p_campaign->>'objective',
      reward_type=p_campaign->>'reward_type',reward_amount=nullif(p_campaign->>'reward_amount','')::numeric,
      reward_percentage=nullif(p_campaign->>'reward_percentage','')::numeric,currency=upper(p_campaign->>'currency'),
      currency_minor_units=(p_campaign->>'currency_minor_units')::smallint,
      minimum_qualifying_amount=coalesce(nullif(p_campaign->>'minimum_qualifying_amount','')::numeric,0),
      maximum_reward_per_order=nullif(p_campaign->>'maximum_reward_per_order','')::numeric,
      maximum_reward_per_customer=nullif(p_campaign->>'maximum_reward_per_customer','')::numeric,
      maximum_reward_per_referrer=nullif(p_campaign->>'maximum_reward_per_referrer','')::numeric,
      minimum_withdrawal_amount=(p_campaign->>'minimum_withdrawal_amount')::numeric,
      budget_limit=nullif(p_campaign->>'budget_limit','')::numeric,
      budget_reserves_pending=coalesce((p_campaign->>'budget_reserves_pending')::boolean,true),
      eligible_services=coalesce(array(select jsonb_array_elements_text(coalesce(p_campaign->'eligible_services','[]'::jsonb))), '{}'),
      target_audience=p_campaign->>'target_audience',landing_message=nullif(p_campaign->>'landing_message',''),
      campaign_start_at=(p_campaign->>'campaign_start_at')::timestamptz,campaign_end_at=(p_campaign->>'campaign_end_at')::timestamptz,
      attribution_window_days=(p_campaign->>'attribution_window_days')::integer,
      new_customer_only=(p_campaign->>'new_customer_only')::boolean,
      reward_requires_manual_approval=(p_campaign->>'reward_requires_manual_approval')::boolean,
      maximum_referrals_per_participant=nullif(p_campaign->>'maximum_referrals_per_participant','')::integer,
      maximum_referral_posts_per_week=(p_campaign->>'maximum_referral_posts_per_week')::integer,
      minimum_promotion_spacing_hours=(p_campaign->>'minimum_promotion_spacing_hours')::integer,
      terms=p_campaign->>'terms',configuration_version=configuration_version+1,updated_at=now()
    where id=p_campaign_id and status='DRAFT' and budget_reserved=0 and budget_spent=0 returning * into result;
    if not found then raise exception 'draft_campaign_not_editable'; end if;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state)
    values(p_admin,'referral_campaign_draft_updated','referral_campaign',result.id::text,
      jsonb_build_object('configuration_version',result.configuration_version));
    return result;
end $$;

create or replace function public.set_referral_campaign_status(p_campaign_id uuid,p_status text,p_admin bigint)
returns public.referral_campaigns language plpgsql security definer set search_path = public as $$
declare result public.referral_campaigns; previous_status text; next_status text;
begin
    select * into result from referral_campaigns where id=p_campaign_id for update;
    if not found then raise exception 'campaign_not_found'; end if;
    previous_status := result.status;
    if p_status='ACTIVE' then
        if result.campaign_end_at <= now() then raise exception 'campaign_already_ended'; end if;
        if result.status not in ('DRAFT','SCHEDULED','PAUSED') then raise exception 'invalid_campaign_transition'; end if;
        if result.reward_type='FIXED' and result.reward_amount is null then raise exception 'campaign_reward_missing'; end if;
        if result.reward_type='PERCENTAGE' and result.reward_percentage is null then raise exception 'campaign_rate_missing'; end if;
        if result.budget_limit is not null and result.budget_reserved + result.budget_spent >= result.budget_limit then raise exception 'campaign_budget_exhausted'; end if;
        next_status := case when result.campaign_start_at > now() then 'SCHEDULED' else 'ACTIVE' end;
        update referral_campaigns set status=next_status,activated_by=p_admin,activated_at=now(),updated_at=now()
          where id=p_campaign_id returning * into result;
    elsif p_status='PAUSED' then
        if result.status not in ('ACTIVE','SCHEDULED') then raise exception 'invalid_campaign_transition'; end if;
        update referral_campaigns set status='PAUSED',updated_at=now() where id=p_campaign_id returning * into result;
        next_status := 'PAUSED';
    elsif p_status='CANCELLED' then
        if result.status not in ('DRAFT','SCHEDULED','ACTIVE','PAUSED') then raise exception 'invalid_campaign_transition'; end if;
        update referral_campaigns set status='CANCELLED',updated_at=now() where id=p_campaign_id returning * into result;
        next_status := 'CANCELLED';
    else
        raise exception 'invalid_campaign_transition';
    end if;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,previous_state,new_state)
    values(p_admin,'referral_campaign_status_changed','referral_campaign',result.id::text,
        jsonb_build_object('status',previous_status),jsonb_build_object('status',result.status));
    insert into referral_campaign_events(campaign_id,event_type,metadata)
    values(result.id,'CAMPAIGN_'||result.status,jsonb_build_object('actor_telegram_id',p_admin));
    return result;
end $$;

create or replace function public.process_referral_campaign_lifecycle()
returns table(campaign_id uuid,campaign_name text,event_type text,status text) language plpgsql security definer set search_path = public as $$
#variable_conflict use_column
begin
    return query with changed as (
        update referral_campaigns c set status=case
            when c.status='SCHEDULED' and c.campaign_start_at<=now() then 'ACTIVE'
            when c.status='ACTIVE' and c.budget_limit is not null and c.budget_reserved+c.budget_spent>=c.budget_limit then 'EXHAUSTED'
            when c.status='ACTIVE' and c.campaign_end_at<=now() then 'COMPLETED'
            else c.status end,
            updated_at=now()
        where (c.status='SCHEDULED' and c.campaign_start_at<=now())
           or (c.status='ACTIVE' and c.budget_limit is not null and c.budget_reserved+c.budget_spent>=c.budget_limit)
           or (c.status='ACTIVE' and c.campaign_end_at<=now())
        returning c.id,c.name,c.status
    ) select changed.id,changed.name,'CAMPAIGN_'||changed.status,changed.status from changed;
    insert into referral_campaign_events(campaign_id,event_type)
    select c.id,'CAMPAIGN_'||c.status from referral_campaigns c
    where c.updated_at>=now()-interval '2 seconds'
      and c.status in ('ACTIVE','COMPLETED','EXHAUSTED')
      and not exists(select 1 from referral_campaign_events e where e.campaign_id=c.id and e.event_type='CAMPAIGN_'||c.status and e.occurred_at>=now()-interval '2 seconds');
    return query
    with notices as (
      insert into referral_campaign_events(campaign_id,event_type,metadata)
      select c.id,'BUDGET_THRESHOLD_80',jsonb_build_object('budget_limit',c.budget_limit,'reserved',c.budget_reserved,'spent',c.budget_spent)
      from referral_campaigns c
      where c.status='ACTIVE' and c.budget_limit is not null and c.budget_reserved+c.budget_spent>=c.budget_limit*0.8
      on conflict (campaign_id) where event_type='BUDGET_THRESHOLD_80' do nothing
      returning campaign_id,event_type
    ) select c.id,c.name,n.event_type,c.status from notices n join referral_campaigns c on c.id=n.campaign_id;
end $$;

create or replace function public.register_referral_participant(p_telegram_user_id bigint,p_campaign_id uuid,p_referral_code text)
returns public.referral_participants language plpgsql security definer set search_path = public as $$
declare result public.referral_participants; campaign referral_campaigns;
begin
    select * into campaign from referral_campaigns where id=p_campaign_id for share;
    if not found or campaign.status<>'ACTIVE' or now()<campaign.campaign_start_at or now()>=campaign.campaign_end_at then raise exception 'campaign_not_open_for_enrollment'; end if;
    select * into result from referral_participants where campaign_id=p_campaign_id and telegram_user_id=p_telegram_user_id;
    if found then return result; end if;
    if p_referral_code !~ '^[A-Z0-9]{10,32}$' then raise exception 'invalid_referral_code'; end if;
    insert into referral_participants(campaign_id,telegram_user_id,referral_code,terms_accepted_at)
    values(p_campaign_id,p_telegram_user_id,p_referral_code,now()) returning * into result;
    insert into referral_campaign_events(campaign_id,event_type,participant_id,metadata)
    values(p_campaign_id,'PARTICIPANT_ENROLLED',result.id,jsonb_build_object('terms_accepted_at',result.terms_accepted_at));
    return result;
end $$;

create or replace function public.record_referral_start(p_referral_code text,p_referred_telegram_user_id bigint)
returns jsonb language plpgsql security definer set search_path = public as $$
declare participant referral_participants; campaign referral_campaigns; existing referral_attributions; ref_count integer; result referral_attributions;
begin
    if p_referral_code !~ '^[A-Z0-9]{10,32}$' then return jsonb_build_object('outcome','INVALID_CODE'); end if;
    select * into existing from referral_attributions where referred_telegram_user_id=p_referred_telegram_user_id;
    if found then
        insert into referral_campaign_events(campaign_id,event_type,referred_telegram_user_id,metadata)
        values(existing.campaign_id,'DUPLICATE_ATTRIBUTION_ATTEMPT',p_referred_telegram_user_id,jsonb_build_object('policy','first_valid'));
        return jsonb_build_object('outcome','EXISTING_ATTRIBUTION','campaign_id',existing.campaign_id);
    end if;
    select * into participant from referral_participants where referral_code=p_referral_code and status='ACTIVE' for update;
    if not found then return jsonb_build_object('outcome','INVALID_CODE'); end if;
    select * into campaign from referral_campaigns where id=participant.campaign_id for share;
    if campaign.status<>'ACTIVE' or now()<campaign.campaign_start_at or now()>=campaign.campaign_end_at then
        return jsonb_build_object('outcome','CAMPAIGN_NOT_ACTIVE');
    end if;
    if participant.telegram_user_id=p_referred_telegram_user_id then
        insert into referral_risk_events(campaign_id,participant_id,referred_telegram_user_id,risk_type,severity,details)
        values(campaign.id,participant.id,p_referred_telegram_user_id,'SELF_REFERRAL','HIGH','{"source":"telegram_deep_link"}');
        insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id)
        values(campaign.id,'SELF_REFERRAL_BLOCKED',participant.id,p_referred_telegram_user_id);
        return jsonb_build_object('outcome','SELF_REFERRAL_BLOCKED');
    end if;
    if campaign.maximum_referrals_per_participant is not null then
        select count(*) into ref_count from referral_attributions where participant_id=participant.id;
        if ref_count>=campaign.maximum_referrals_per_participant then return jsonb_build_object('outcome','PARTICIPANT_LIMIT_REACHED'); end if;
    end if;
    insert into referral_attributions(campaign_id,participant_id,referred_telegram_user_id,referral_code)
    values(campaign.id,participant.id,p_referred_telegram_user_id,p_referral_code) returning * into result;
    insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id)
    values(campaign.id,'REFERRAL_BOT_START',participant.id,p_referred_telegram_user_id);
    select count(*) into ref_count from referral_attributions where participant_id=participant.id and attributed_at>=now()-interval '24 hours';
    if ref_count>10 then
        insert into referral_risk_events(campaign_id,participant_id,referred_telegram_user_id,risk_type,severity,details)
        values(campaign.id,participant.id,p_referred_telegram_user_id,'HIGH_REFERRAL_VELOCITY','MEDIUM',jsonb_build_object('count_24h',ref_count));
    end if;
    return jsonb_build_object('outcome','ATTRIBUTED','campaign_id',campaign.id,'participant_id',participant.id,'referrer_telegram_user_id',participant.telegram_user_id);
exception when unique_violation then
    select * into existing from referral_attributions where referred_telegram_user_id=p_referred_telegram_user_id;
    return jsonb_build_object('outcome','EXISTING_ATTRIBUTION','campaign_id',existing.campaign_id);
end $$;

create or replace function public.check_referral_promotion(p_campaign_id uuid,p_post_id uuid default null)
returns boolean language plpgsql security definer set search_path = public as $$
declare c referral_campaigns; recent_count integer; last_promo timestamptz;
begin
    select * into c from referral_campaigns where id=p_campaign_id;
    if not found or c.status<>'ACTIVE' or now()<c.campaign_start_at or now()>=c.campaign_end_at then return false; end if;
    if c.budget_limit is not null and c.budget_reserved+c.budget_spent>=c.budget_limit then return false; end if;
    if c.maximum_referral_posts_per_week=0 then return false; end if;
    select count(*),max(coalesce(p.published_at,p.scheduled_at,p.created_at)) into recent_count,last_promo
      from content_posts p where p.campaign_id=c.id and p.category='referral_campaigns'
       and p.status<>'CANCELLED' and (p_post_id is null or p.id<>p_post_id)
       and p.created_at>=now()-interval '7 days';
    if recent_count>=c.maximum_referral_posts_per_week then return false; end if;
    if last_promo is not null and last_promo>now()-make_interval(hours=>c.minimum_promotion_spacing_hours) then return false; end if;
    return true;
end $$;

create or replace function public.process_verified_referral_payment(p_payment jsonb,p_max_reward_percentage numeric,p_risk_review_enabled boolean)
returns jsonb language plpgsql security definer set search_path = public as $$
declare a referral_attributions; c referral_campaigns; r referral_rewards; participant referral_participants;
  payment_id text; order_id text; amount numeric; reward numeric; cap_remaining numeric; budget_remaining numeric;
  verified_at timestamptz; status text; risk text:='CLEAR'; is_reserved boolean:=false;
begin
    if p_payment->>'payment_status'<>'VERIFIED' or coalesce(p_payment->>'refund_status','NOT_REFUNDED')<>'NOT_REFUNDED' then raise exception 'payment_not_eligible'; end if;
    payment_id:=p_payment->>'payment_id'; order_id:=p_payment->>'order_id'; amount:=(p_payment->>'amount_received')::numeric;
    verified_at:=(p_payment->>'verified_at')::timestamptz;
    if payment_id is null or order_id is null or amount<=0 or verified_at is null then raise exception 'invalid_verified_payment'; end if;
    select * into r from referral_rewards where qualifying_payment_id=payment_id;
    if found then return jsonb_build_object('outcome','DUPLICATE_EVENT','reward_id',r.id,'reward_amount',r.reward_amount,'currency',r.currency); end if;
    select * into a from referral_attributions where referred_telegram_user_id=(p_payment->>'customer_telegram_user_id')::bigint;
    if not found then return jsonb_build_object('outcome','NO_ATTRIBUTION'); end if;
    select * into participant from referral_participants where id=a.participant_id for update;
    select * into c from referral_campaigns where id=a.campaign_id for update;
    select * into r from referral_rewards where qualifying_payment_id=payment_id;
    if found then return jsonb_build_object('outcome','DUPLICATE_EVENT','reward_id',r.id,'reward_amount',r.reward_amount,'currency',r.currency); end if;
    if exists(select 1 from referral_rewards where campaign_id=c.id and qualifying_order_id=order_id) then
        return jsonb_build_object('outcome','ORDER_ALREADY_REWARDED');
    end if;
    if c.reward_type='FIXED' and exists(select 1 from referral_rewards where campaign_id=c.id and referred_telegram_user_id=a.referred_telegram_user_id and status not in ('REJECTED','REVERSED','EXPIRED')) then
        return jsonb_build_object('outcome','CUSTOMER_ALREADY_REWARDED');
    end if;
    if c.status<>'ACTIVE' then return jsonb_build_object('outcome','CAMPAIGN_NOT_ACTIVE'); end if;
    if verified_at<c.campaign_start_at or verified_at>=c.campaign_end_at then return jsonb_build_object('outcome','OUTSIDE_CAMPAIGN_PERIOD'); end if;
    if verified_at>a.attributed_at+make_interval(days=>c.attribution_window_days) then
        update referral_attributions set attribution_status='EXPIRED',updated_at=now() where id=a.id;
        return jsonb_build_object('outcome','ATTRIBUTION_EXPIRED');
    end if;
    if c.new_customer_only and coalesce((p_payment->>'is_first_time_customer')::boolean,false) is not true then
        update referral_attributions set attribution_status='DISQUALIFIED',qualification_status='REJECTED',updated_at=now() where id=a.id;
        insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id,related_order_id,related_payment_id)
        values(c.id,'EXISTING_CUSTOMER_DISQUALIFIED',participant.id,a.referred_telegram_user_id,order_id,payment_id);
        return jsonb_build_object('outcome','EXISTING_CUSTOMER_DISQUALIFIED');
    end if;
    if upper(p_payment->>'currency')<>c.currency then return jsonb_build_object('outcome','CURRENCY_MISMATCH'); end if;
    if amount<c.minimum_qualifying_amount then return jsonb_build_object('outcome','BELOW_MINIMUM'); end if;
    if cardinality(c.eligible_services)>0 and not ((p_payment->>'service_key')=any(c.eligible_services)) then return jsonb_build_object('outcome','SERVICE_NOT_ELIGIBLE'); end if;
    if c.reward_type='FIXED' then reward:=c.reward_amount;
    else
        if c.reward_percentage>p_max_reward_percentage then raise exception 'reward_percentage_exceeds_system_maximum'; end if;
        reward:=round(amount*c.reward_percentage/100,c.currency_minor_units);
    end if;
    if c.maximum_reward_per_order is not null then reward:=least(reward,c.maximum_reward_per_order); end if;
    if c.maximum_reward_per_customer is not null then
        select c.maximum_reward_per_customer-coalesce(sum(reward_amount-reversed_amount),0) into cap_remaining
          from referral_rewards where campaign_id=c.id and referred_telegram_user_id=a.referred_telegram_user_id and status not in ('REJECTED','REVERSED','EXPIRED');
        reward:=least(reward,greatest(0,cap_remaining));
    end if;
    if c.maximum_reward_per_referrer is not null then
        select c.maximum_reward_per_referrer-coalesce(sum(reward_amount-reversed_amount),0) into cap_remaining
          from referral_rewards where campaign_id=c.id and participant_id=participant.id and status not in ('REJECTED','REVERSED','EXPIRED');
        reward:=least(reward,greatest(0,cap_remaining));
    end if;
    reward:=round(reward,c.currency_minor_units);
    if reward<=0 then return jsonb_build_object('outcome','REWARD_CAP_REACHED'); end if;
    if c.budget_limit is not null then
        budget_remaining:=c.budget_limit-c.budget_reserved-c.budget_spent;
        if budget_remaining<reward then
            update referral_campaigns set status='EXHAUSTED',updated_at=now() where id=c.id;
            insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id,related_order_id,related_payment_id)
            values(c.id,'CAMPAIGN_EXHAUSTED',participant.id,a.referred_telegram_user_id,order_id,payment_id);
            return jsonb_build_object('outcome','BUDGET_EXHAUSTED');
        end if;
    end if;
    select count(*) into cap_remaining from referral_attributions where participant_id=participant.id and attributed_at>=now()-interval '24 hours';
    if cap_remaining>10 and p_risk_review_enabled then risk:='REVIEW'; end if;
    if risk='REVIEW' then status:='PENDING_VALIDATION';
    elsif c.reward_requires_manual_approval then status:='PENDING_APPROVAL';
    else status:='AVAILABLE'; end if;
    is_reserved:=status='AVAILABLE' or c.budget_reserves_pending;
    insert into referral_rewards(campaign_id,participant_id,attribution_id,referred_telegram_user_id,qualifying_order_id,
        qualifying_payment_id,customer_was_first_time,reward_type,reward_amount,currency,qualifying_amount,calculation_basis,campaign_snapshot,
        budget_reserved,status,risk_status)
    values(c.id,participant.id,a.id,a.referred_telegram_user_id,order_id,payment_id,
        coalesce((p_payment->>'is_first_time_customer')::boolean,false),c.reward_type,reward,c.currency,amount,
        case when c.reward_type='FIXED' then 'fixed_per_qualifying_order' else 'percentage_of_verified_payment' end,
        jsonb_build_object('configuration_version',c.configuration_version,'reward_type',c.reward_type,'reward_amount',c.reward_amount,
          'reward_percentage',c.reward_percentage,'minimum_qualifying_amount',c.minimum_qualifying_amount,
          'maximum_reward_per_order',c.maximum_reward_per_order,'maximum_reward_per_customer',c.maximum_reward_per_customer,
          'maximum_reward_per_referrer',c.maximum_reward_per_referrer,'currency',c.currency,'currency_minor_units',c.currency_minor_units,
          'campaign_start_at',c.campaign_start_at,'campaign_end_at',c.campaign_end_at,'attribution_window_days',c.attribution_window_days,
          'eligible_services',c.eligible_services,'new_customer_only',c.new_customer_only,'terms',c.terms,
          'calculation_basis','verified amount received from the trusted payment source; later refunds are processed separately'),
        is_reserved,status,risk) returning * into r;
    if is_reserved then update referral_campaigns set budget_reserved=budget_reserved+reward,updated_at=now() where id=c.id; end if;
    if status='AVAILABLE' then
        insert into reward_ledger(transaction_group_id,participant_id,reward_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason)
        values(gen_random_uuid(),participant.id,r.id,'REWARD_EARNED','AVAILABLE',reward,c.currency,payment_id,'Verified qualifying referral payment');
    end if;
    update referral_attributions set attribution_status=case when status='PENDING_VALIDATION' then 'ATTRIBUTED' else 'QUALIFIED' end,
        qualification_status=case when status='PENDING_VALIDATION' then 'PENDING_VALIDATION' else 'QUALIFIED' end,
        qualified_order_id=order_id,qualified_payment_id=payment_id,qualified_at=verified_at,risk_status=risk,updated_at=now() where id=a.id;
    insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id,related_order_id,related_payment_id,metadata)
    values(c.id,'QUALIFYING_PAYMENT_RECORDED',participant.id,a.referred_telegram_user_id,order_id,payment_id,
        jsonb_build_object('reward_id',r.id,'reward_amount',reward,'currency',c.currency,'status',status));
    if risk='REVIEW' then
        insert into referral_risk_events(campaign_id,participant_id,referred_telegram_user_id,reward_id,risk_type,severity,details)
        values(c.id,participant.id,a.referred_telegram_user_id,r.id,'HIGH_REFERRAL_VELOCITY','MEDIUM',jsonb_build_object('attributed_referrals_24h',cap_remaining));
    end if;
    return jsonb_build_object('outcome',status,'reward_id',r.id,'participant_id',participant.id,
        'referrer_telegram_user_id',participant.telegram_user_id,'reward_amount',reward,'currency',c.currency,'risk_status',risk);
end $$;

create or replace function public.approve_referral_reward(p_reward_id uuid,p_admin bigint)
returns public.referral_rewards language plpgsql security definer set search_path = public as $$
declare r referral_rewards; c referral_campaigns; participant referral_participants; effective_amount numeric;
begin
    select * into r from referral_rewards where id=p_reward_id;
    if not found then raise exception 'reward_not_found'; end if;
    select * into participant from referral_participants where id=r.participant_id for update;
    select * into c from referral_campaigns where id=r.campaign_id for update;
    select * into r from referral_rewards where id=p_reward_id for update;
    if r.status not in ('PENDING_VALIDATION','PENDING_APPROVAL') then raise exception 'invalid_reward_transition'; end if;
    if exists(select 1 from referral_risk_events where reward_id=r.id and status='OPEN') then raise exception 'risk_review_open'; end if;
    effective_amount:=r.reward_amount-r.reversed_amount;
    if effective_amount<=0 then raise exception 'reward_fully_reversed'; end if;
    if not r.budget_reserved and c.budget_limit is not null and c.budget_reserved+c.budget_spent+effective_amount>c.budget_limit then raise exception 'campaign_budget_exhausted'; end if;
    if not r.budget_reserved then
        update referral_campaigns set budget_reserved=budget_reserved+effective_amount where id=c.id;
    end if;
    update referral_rewards set status='APPROVED',risk_status='CLEAR',budget_reserved=true,approved_by=p_admin,approved_at=now(),updated_at=now()
      where id=r.id returning * into r;
    insert into reward_ledger(participant_id,reward_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
    values(r.participant_id,r.id,'REWARD_EARNED','AVAILABLE',effective_amount,r.currency,r.qualifying_payment_id,'Referral reward approved',p_admin);
    update referral_attributions set attribution_status='QUALIFIED',qualification_status='QUALIFIED',risk_status='CLEAR',updated_at=now() where id=r.attribution_id;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state)
    values(p_admin,'referral_reward_approved','referral_reward',r.id::text,jsonb_build_object('amount',r.reward_amount,'currency',r.currency));
    return r;
end $$;

create or replace function public.resolve_referral_risk_event(p_event_id uuid,p_outcome text,p_admin bigint,p_reason text)
returns public.referral_risk_events language plpgsql security definer set search_path = public as $$
declare e referral_risk_events; r referral_rewards; c referral_campaigns; effective_amount numeric;
begin
    if p_outcome not in ('CLEAR','CONFIRM_VIOLATION') or length(trim(p_reason))=0 then raise exception 'invalid_risk_decision'; end if;
    select * into e from referral_risk_events where id=p_event_id for update;
    if not found or e.status<>'OPEN' then raise exception 'risk_event_not_open'; end if;
    if e.reward_id is not null then
        select * into r from referral_rewards where id=e.reward_id;
        perform 1 from referral_participants where id=r.participant_id for update;
        select * into c from referral_campaigns where id=r.campaign_id for update;
        select * into r from referral_rewards where id=e.reward_id for update;
        if p_outcome='CLEAR' then
            update referral_rewards set risk_status='CLEAR',updated_at=now() where id=r.id;
            if not exists(select 1 from referral_risk_events where reward_id=r.id and status='OPEN' and id<>e.id) then
                if c.reward_requires_manual_approval then
                    update referral_rewards set status='PENDING_APPROVAL' where id=r.id and status='PENDING_VALIDATION';
                    update referral_attributions set attribution_status='QUALIFIED',qualification_status='QUALIFIED',risk_status='CLEAR',updated_at=now() where id=r.attribution_id;
                else
                    effective_amount:=r.reward_amount-r.reversed_amount;
                    if effective_amount<=0 then raise exception 'reward_fully_reversed'; end if;
                    if not r.budget_reserved and c.budget_limit is not null and c.budget_reserved+c.budget_spent+effective_amount>c.budget_limit then raise exception 'campaign_budget_exhausted'; end if;
                    if not r.budget_reserved then update referral_campaigns set budget_reserved=budget_reserved+effective_amount where id=c.id; end if;
                    update referral_rewards set status='AVAILABLE',budget_reserved=true where id=r.id and status='PENDING_VALIDATION';
                    insert into reward_ledger(participant_id,reward_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
                    select r.participant_id,r.id,'REWARD_EARNED','AVAILABLE',effective_amount,r.currency,r.qualifying_payment_id,'Referral reward cleared after risk review',p_admin
                    where r.status='PENDING_VALIDATION';
                    update referral_attributions set attribution_status='QUALIFIED',qualification_status='QUALIFIED',risk_status='CLEAR',updated_at=now() where id=r.attribution_id;
                end if;
            end if;
        else
            update referral_rewards set status='REJECTED',risk_status='CONFIRMED',updated_at=now() where id=r.id and status in ('PENDING_VALIDATION','PENDING_APPROVAL');
            if r.budget_reserved then update referral_campaigns set budget_reserved=greatest(0,budget_reserved-(r.reward_amount-r.reversed_amount)) where id=c.id; end if;
            update referral_rewards set budget_reserved=false where id=r.id;
            update referral_attributions set attribution_status='DISQUALIFIED',qualification_status='REJECTED',risk_status='CONFIRMED',updated_at=now() where id=r.attribution_id;
        end if;
    end if;
    update referral_risk_events set status=case when p_outcome='CLEAR' then 'CLEARED' else 'CONFIRMED' end,
      reviewed_by=p_admin,review_reason=left(trim(p_reason),500),reviewed_at=now() where id=e.id returning * into e;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state)
    values(p_admin,'referral_risk_reviewed','referral_risk_event',e.id::text,jsonb_build_object('outcome',p_outcome,'reason',left(p_reason,500)));
    return e;
end $$;

create or replace function public.request_referral_withdrawal(
 p_participant_id uuid,p_telegram_user_id bigint,p_amount numeric,p_currency text,p_payout_method text,
 p_payout_details_ciphertext text,p_payout_details_masked text,p_idempotency_key uuid
) returns public.withdrawal_requests language plpgsql security definer set search_path = public as $$
declare participant referral_participants; campaign referral_campaigns; result withdrawal_requests; group_id uuid;
  available numeric; remaining numeric; item record; take_amount numeric;
begin
    select * into result from withdrawal_requests where idempotency_key=p_idempotency_key;
    if found then return result; end if;
    select * into participant from referral_participants where id=p_participant_id and telegram_user_id=p_telegram_user_id and status='ACTIVE' for update;
    if not found then raise exception 'referral_participant_not_found'; end if;
    select * into result from withdrawal_requests where idempotency_key=p_idempotency_key;
    if found then return result; end if;
    select * into campaign from referral_campaigns where id=participant.campaign_id for share;
    if p_currency<>campaign.currency or p_amount<campaign.minimum_withdrawal_amount then raise exception 'withdrawal_below_threshold_or_currency_mismatch'; end if;
    select coalesce(sum(amount),0) into available from reward_ledger
      where participant_id=participant.id and currency=p_currency and balance_bucket='AVAILABLE';
    if p_amount>available then raise exception 'withdrawal_exceeds_available_balance'; end if;
    insert into withdrawal_requests(idempotency_key,participant_id,requested_amount,currency,status,payout_method,
      payout_details_ciphertext,payout_details_masked,reserved_amount,available_balance_at_request)
    values(p_idempotency_key,participant.id,p_amount,p_currency,left(p_payout_method,60),p_payout_details_ciphertext,
      p_payout_details_masked,p_amount,available) returning * into result;
    remaining:=p_amount;
    for item in
      select r.id,coalesce(sum(l.amount) filter (where l.balance_bucket='AVAILABLE'),0) as available_amount
      from referral_rewards r join reward_ledger l on l.reward_id=r.id
      where r.participant_id=participant.id and r.currency=p_currency and r.status in ('APPROVED','AVAILABLE')
      group by r.id,r.created_at order by r.created_at,r.id
    loop
      exit when remaining<=0;
      take_amount:=least(remaining,item.available_amount);
      if take_amount>0 then
        group_id:=gen_random_uuid();
        insert into reward_ledger(transaction_group_id,participant_id,reward_id,withdrawal_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
        values(group_id,participant.id,item.id,result.id,'WITHDRAWAL_RESERVED','AVAILABLE',-take_amount,p_currency,result.id::text,'Funds reserved for manual withdrawal',p_telegram_user_id),
              (group_id,participant.id,item.id,result.id,'WITHDRAWAL_RESERVED','RESERVED',take_amount,p_currency,result.id::text,'Funds reserved for manual withdrawal',p_telegram_user_id);
        remaining:=remaining-take_amount;
        if item.available_amount-take_amount<=0 then
          update referral_rewards set status='RESERVED_FOR_WITHDRAWAL',updated_at=now() where id=item.id and status in ('APPROVED','AVAILABLE');
        end if;
      end if;
    end loop;
    if remaining>0 then raise exception 'balance_changed_retry_withdrawal'; end if;
    update withdrawal_requests set status='RESERVED',updated_at=now() where id=result.id returning * into result;
    insert into referral_campaign_events(campaign_id,event_type,participant_id,metadata)
    values(participant.campaign_id,'WITHDRAWAL_REQUESTED',participant.id,jsonb_build_object('withdrawal_id',result.id,'amount',p_amount,'currency',p_currency));
    return result;
end $$;

create or replace function public.decide_referral_withdrawal(
 p_withdrawal_id uuid,p_decision text,p_admin bigint,p_reason text default '',p_payment_reference text default ''
) returns public.withdrawal_requests language plpgsql security definer set search_path = public as $$
declare w withdrawal_requests; participant referral_participants; item record; c referral_campaigns; remaining numeric; reserved numeric; group_id uuid;
begin
    select * into w from withdrawal_requests where id=p_withdrawal_id for update;
    if not found then raise exception 'withdrawal_not_found'; end if;
    select * into participant from referral_participants where id=w.participant_id for update;
    if p_decision='APPROVE' then
        if w.status not in ('RESERVED','UNDER_REVIEW') then raise exception 'invalid_withdrawal_transition'; end if;
        update withdrawal_requests set status='APPROVED',reviewed_by=p_admin,reviewed_at=now(),updated_at=now() where id=w.id returning * into w;
    elsif p_decision='REJECT' then
        if w.status not in ('RESERVED','UNDER_REVIEW','APPROVED') then raise exception 'invalid_withdrawal_transition'; end if;
        for item in select reward_id,sum(amount) as reserved_amount from reward_ledger where withdrawal_id=w.id and balance_bucket='RESERVED' group by reward_id loop
            group_id:=gen_random_uuid();
            insert into reward_ledger(transaction_group_id,participant_id,reward_id,withdrawal_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
            values(group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_RELEASED','RESERVED',-item.reserved_amount,w.currency,w.id::text,'Withdrawal rejected; reserved funds released',p_admin),
                  (group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_RELEASED','AVAILABLE',item.reserved_amount,w.currency,w.id::text,'Withdrawal rejected; reserved funds released',p_admin);
            update referral_rewards set status='APPROVED',updated_at=now() where id=item.reward_id and status='RESERVED_FOR_WITHDRAWAL';
        end loop;
        update withdrawal_requests set status='REJECTED',reviewed_by=p_admin,reviewed_at=now(),rejection_reason=left(p_reason,500),updated_at=now() where id=w.id returning * into w;
    elsif p_decision='PAID' then
        if w.status<>'APPROVED' or length(trim(p_payment_reference))=0 then raise exception 'withdrawal_payment_reference_required'; end if;
        for item in select reward_id,sum(amount) as reserved_amount from reward_ledger where withdrawal_id=w.id and balance_bucket='RESERVED' group by reward_id loop
            group_id:=gen_random_uuid();
            insert into reward_ledger(transaction_group_id,participant_id,reward_id,withdrawal_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
            values(group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_PAID','RESERVED',-item.reserved_amount,w.currency,left(p_payment_reference,160),'Manual payout recorded',p_admin),
                  (group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_PAID','PAID',item.reserved_amount,w.currency,left(p_payment_reference,160),'Manual payout recorded',p_admin);
            select * into c from referral_campaigns where id=(select campaign_id from referral_rewards where id=item.reward_id) for update;
            update referral_campaigns set budget_reserved=greatest(0,budget_reserved-item.reserved_amount),budget_spent=budget_spent+item.reserved_amount,updated_at=now() where id=c.id;
            select coalesce(sum(amount),0) into remaining from reward_ledger where reward_id=item.reward_id and balance_bucket='AVAILABLE';
            select coalesce(sum(amount),0) into reserved from reward_ledger where reward_id=item.reward_id and balance_bucket='RESERVED';
            update referral_rewards set status=case when remaining<=0 and reserved<=0 then 'PAID' when reserved>0 then 'RESERVED_FOR_WITHDRAWAL' else 'APPROVED' end,
              updated_at=now() where id=item.reward_id;
        end loop;
        update withdrawal_requests set status='PAID',reviewed_by=coalesce(reviewed_by,p_admin),reviewed_at=coalesce(reviewed_at,now()),
          payment_reference=left(p_payment_reference,160),paid_at=now(),updated_at=now() where id=w.id returning * into w;
    else
        raise exception 'invalid_withdrawal_decision';
    end if;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state,metadata)
    values(p_admin,'referral_withdrawal_'||lower(p_decision),'referral_withdrawal',w.id::text,
      jsonb_build_object('status',w.status,'amount',w.requested_amount,'currency',w.currency),
      jsonb_build_object('reason',left(p_reason,500),'payment_reference',left(p_payment_reference,160)));
    insert into referral_campaign_events(campaign_id,event_type,participant_id,metadata)
    values(participant.campaign_id,'WITHDRAWAL_'||p_decision,participant.id,jsonb_build_object('withdrawal_id',w.id));
    return w;
end $$;

create or replace function public.reverse_referral_payment_reward(p_payment_id text,p_refund_id text,p_refund_amount numeric,p_actor bigint)
returns jsonb language plpgsql security definer set search_path = public as $$
declare r referral_rewards; c referral_campaigns; reversed numeric; paid numeric; reserved numeric; available numeric; credit uuid; total_refunded numeric;
  w withdrawal_requests; item record; group_id uuid; result jsonb;
begin
    select * into r from referral_rewards where qualifying_payment_id=p_payment_id;
    if not found then return jsonb_build_object('outcome','NO_REWARD'); end if;
    if exists(select 1 from referral_refund_events where refund_id=p_refund_id) then
      return jsonb_build_object('outcome','DUPLICATE_REFUND_EVENT','reward_id',r.id);
    end if;
    perform 1 from referral_participants where id=r.participant_id for update;
    select * into c from referral_campaigns where id=r.campaign_id for update;
    select * into r from referral_rewards where id=r.id for update;
    if exists(select 1 from referral_refund_events where refund_id=p_refund_id) then
      return jsonb_build_object('outcome','DUPLICATE_REFUND_EVENT','reward_id',r.id);
    end if;
    if p_refund_amount<=0 then raise exception 'invalid_refund_amount'; end if;
    if r.status in ('REJECTED','REVERSED','EXPIRED') then return jsonb_build_object('outcome','NO_ADJUSTMENT','reward_id',r.id); end if;
    insert into referral_refund_events(refund_id,qualifying_payment_id,reward_id,refund_amount,outcome,actor_telegram_id)
      values(p_refund_id,p_payment_id,r.id,p_refund_amount,'PROCESSING',p_actor);
    if r.reward_type='FIXED' then
      select coalesce(sum(refund_amount),0) into total_refunded from referral_refund_events where qualifying_payment_id=p_payment_id;
      reversed:=case when total_refunded>=r.qualifying_amount then r.reward_amount-r.reversed_amount else 0 end;
    else reversed:=least(r.reward_amount-r.reversed_amount,round(r.reward_amount*least(p_refund_amount,r.qualifying_amount)/r.qualifying_amount,c.currency_minor_units)); end if;
    select coalesce(sum(amount),0) into paid from reward_ledger where reward_id=r.id and balance_bucket='PAID';
    select coalesce(sum(amount),0) into reserved from reward_ledger where reward_id=r.id and balance_bucket='RESERVED';
    select coalesce(sum(amount),0) into available from reward_ledger where reward_id=r.id and balance_bucket='AVAILABLE';
    if reversed<=0 then
      update referral_refund_events set outcome='NO_ADJUSTMENT' where refund_id=p_refund_id;
      return jsonb_build_object('outcome','NO_ADJUSTMENT');
    end if;
    if reserved>0 then
        for w in
          select wr.* from withdrawal_requests wr
          where wr.id in (select l.withdrawal_id from reward_ledger l where l.reward_id=r.id and l.balance_bucket='RESERVED' and l.amount>0)
            and wr.status in ('RESERVED','UNDER_REVIEW','APPROVED')
          order by wr.id for update
        loop
          for item in select reward_id,sum(amount) as reserved_amount from reward_ledger where withdrawal_id=w.id and balance_bucket='RESERVED' group by reward_id loop
            group_id:=gen_random_uuid();
            insert into reward_ledger(transaction_group_id,participant_id,reward_id,withdrawal_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
            values(group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_RELEASED','RESERVED',-item.reserved_amount,w.currency,w.id::text,'Withdrawal cancelled after a qualifying order refund',p_actor),
                  (group_id,w.participant_id,item.reward_id,w.id,'WITHDRAWAL_RELEASED','AVAILABLE',item.reserved_amount,w.currency,w.id::text,'Withdrawal cancelled after a qualifying order refund',p_actor);
            update referral_rewards set status='APPROVED',updated_at=now() where id=item.reward_id and status='RESERVED_FOR_WITHDRAWAL';
          end loop;
          update withdrawal_requests set status='CANCELLED',reserved_amount=0,rejection_reason='Cancelled after qualifying payment refund',updated_at=now() where id=w.id;
          insert into referral_campaign_events(campaign_id,event_type,participant_id,metadata)
          values(c.id,'WITHDRAWAL_CANCELLED_AFTER_REFUND',w.participant_id,jsonb_build_object('withdrawal_id',w.id,'refund_id',p_refund_id));
        end loop;
        select coalesce(sum(amount),0) into reserved from reward_ledger where reward_id=r.id and balance_bucket='RESERVED';
    end if;
    select coalesce(sum(amount),0) into available from reward_ledger where reward_id=r.id and balance_bucket='AVAILABLE';
    if available<=0 then
        if paid>0 then
          insert into referral_risk_events(campaign_id,participant_id,referred_telegram_user_id,reward_id,risk_type,severity,details)
          values(r.campaign_id,r.participant_id,r.referred_telegram_user_id,r.id,'REFUND_AFTER_PAYOUT','HIGH',jsonb_build_object('refund_id',p_refund_id,'amount',p_refund_amount,'already_paid',paid));
          update referral_refund_events set outcome='PAID_REWARD_REQUIRES_MANUAL_REVIEW' where refund_id=p_refund_id;
          return jsonb_build_object('outcome','PAID_REWARD_REQUIRES_MANUAL_REVIEW','reward_id',r.id);
        end if;
        -- No funds were credited yet. Preserve the event and invalidate the unpaid reward.
        update referral_rewards set reversed_amount=reversed_amount+least(reversed,reward_amount-reversed_amount),
          status=case when reversed_amount+least(reversed,reward_amount-reversed_amount)>=reward_amount then 'REVERSED' else status end,
          updated_at=now() where id=r.id returning * into r;
        if r.budget_reserved then
          update referral_campaigns set budget_reserved=greatest(0,budget_reserved-least(reversed,r.reward_amount)) where id=c.id;
          if r.status='REVERSED' then update referral_rewards set budget_reserved=false where id=r.id; end if;
        end if;
        insert into reward_ledger(participant_id,reward_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reason,actor_telegram_id)
        values(r.participant_id,r.id,'REWARD_REVERSED','AVAILABLE',0,r.currency,p_refund_id,'Unpaid reward invalidated after verified refund',p_actor);
        update referral_attributions set attribution_status=case when r.status='REVERSED' then 'REVERSED' else attribution_status end,
          qualification_status=case when r.status='REVERSED' then 'REVERSED' else qualification_status end,updated_at=now() where id=r.attribution_id;
        update referral_refund_events set reversal_amount=least(reversed,r.reward_amount),outcome='REVERSED' where refund_id=p_refund_id;
        return jsonb_build_object('outcome','REVERSED','reward_id',r.id,'reversed_amount',least(reversed,r.reward_amount),'currency',r.currency);
    end if;
    reversed:=least(reversed,available);
    select id into credit from reward_ledger where reward_id=r.id and transaction_type='REWARD_EARNED' and balance_bucket='AVAILABLE' order by created_at limit 1;
    insert into reward_ledger(participant_id,reward_id,transaction_type,balance_bucket,amount,currency,transaction_reference,reversal_of_transaction_id,reason,actor_telegram_id)
    values(r.participant_id,r.id,'REWARD_REVERSED','AVAILABLE',-reversed,r.currency,p_refund_id,credit,'Verified payment refund',p_actor);
    update referral_rewards set reversed_amount=reversed_amount+reversed,
      status=case when reversed_amount+reversed>=reward_amount then 'REVERSED' else status end,updated_at=now() where id=r.id returning * into r;
    if r.budget_reserved then update referral_campaigns set budget_reserved=greatest(0,budget_reserved-reversed),updated_at=now() where id=c.id; end if;
    update referral_attributions set attribution_status=case when r.status='REVERSED' then 'REVERSED' else attribution_status end,
      qualification_status=case when r.status='REVERSED' then 'REVERSED' else qualification_status end,updated_at=now() where id=r.attribution_id;
    insert into referral_campaign_events(campaign_id,event_type,participant_id,referred_telegram_user_id,related_order_id,related_payment_id,metadata)
    values(r.campaign_id,'REWARD_REVERSED',r.participant_id,r.referred_telegram_user_id,r.qualifying_order_id,p_payment_id,
      jsonb_build_object('refund_id',p_refund_id,'reversed_amount',reversed,'currency',r.currency));
    if paid>0 then
      insert into referral_risk_events(campaign_id,participant_id,referred_telegram_user_id,reward_id,risk_type,severity,details)
      values(r.campaign_id,r.participant_id,r.referred_telegram_user_id,r.id,'REFUND_AFTER_PARTIAL_PAYOUT','HIGH',jsonb_build_object('refund_id',p_refund_id,'already_paid',paid));
    end if;
    update referral_refund_events set reversal_amount=reversed,outcome='REVERSED' where refund_id=p_refund_id;
    return jsonb_build_object('outcome','REVERSED','reward_id',r.id,'reversed_amount',reversed,'currency',r.currency,'already_paid',paid);
end $$;

create or replace function public.referral_participant_dashboard(p_telegram_user_id bigint)
returns table(campaign_id uuid,campaign_name text,participant_id uuid,referral_code text,currency text,total_referrals bigint,
  qualified_referrals bigint,pending_rewards numeric,approved_rewards numeric,available_balance numeric,reserved_balance numeric,
  total_paid numeric,minimum_withdrawal_amount numeric)
language sql security definer set search_path = public as $$
    select c.id,c.name,p.id,p.referral_code,c.currency,
      (select count(*) from referral_attributions a where a.participant_id=p.id),
      (select count(*) from referral_attributions a where a.participant_id=p.id and a.qualification_status='QUALIFIED'),
      coalesce((select sum(r.reward_amount-r.reversed_amount) from referral_rewards r where r.participant_id=p.id and r.status in ('PENDING_VALIDATION','PENDING_APPROVAL')),0),
      coalesce((select sum(l.amount) from reward_ledger l where l.participant_id=p.id and l.currency=c.currency and l.balance_bucket in ('AVAILABLE','RESERVED','PAID')),0),
      coalesce((select sum(l.amount) from reward_ledger l where l.participant_id=p.id and l.currency=c.currency and l.balance_bucket='AVAILABLE'),0),
      coalesce((select sum(l.amount) from reward_ledger l where l.participant_id=p.id and l.currency=c.currency and l.balance_bucket='RESERVED'),0),
      coalesce((select sum(l.amount) from reward_ledger l where l.participant_id=p.id and l.currency=c.currency and l.balance_bucket='PAID'),0),
      c.minimum_withdrawal_amount
    from referral_participants p join referral_campaigns c on c.id=p.campaign_id
    where p.telegram_user_id=p_telegram_user_id and p.status='ACTIVE' order by p.created_at desc
$$;

create or replace function public.referral_analytics_report(p_from timestamptz,p_to timestamptz)
returns jsonb language sql security definer set search_path = public as $$
select jsonb_build_object(
  'period_from',p_from,'period_to',p_to,
  'active_campaigns',(select count(*) from referral_campaigns where status='ACTIVE'),
  'participants',(select count(distinct telegram_user_id) from referral_participants where created_at>=p_from and created_at<p_to),
  'attributed_bot_starts',(select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to),
  'qualified_referrals',(select count(*) from referral_attributions where qualification_status='QUALIFIED' and attributed_at>=p_from and attributed_at<p_to),
  'paying_customers',(select count(distinct a.referred_telegram_user_id) from referral_attributions a join referral_rewards r on r.attribution_id=a.id
      where a.attributed_at>=p_from and a.attributed_at<p_to and r.status not in ('REJECTED','REVERSED','EXPIRED')),
  'qualification_rate',case when (select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to)=0 then null else
    round(100.0*(select count(*) from referral_attributions where qualification_status='QUALIFIED' and attributed_at>=p_from and attributed_at<p_to)/
      (select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to),2) end,
  'purchase_conversion_rate',case when (select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to)=0 then null else
    round(100.0*(select count(distinct a.referred_telegram_user_id) from referral_attributions a join referral_rewards r on r.attribution_id=a.id
      where a.attributed_at>=p_from and a.attributed_at<p_to and r.status not in ('REJECTED','REVERSED','EXPIRED'))/
      (select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to),2) end,
   'first_time_paying_customers',(select count(distinct r.referred_telegram_user_id) from referral_rewards r
       join referral_attributions a on a.id=r.attribution_id where r.customer_was_first_time and a.qualified_at>=p_from and a.qualified_at<p_to
       and r.status not in ('REJECTED','REVERSED','EXPIRED')),
   'revenue_by_currency',(select coalesce(jsonb_agg(jsonb_build_object('currency',x.currency,'amount',x.amount)), '[]'::jsonb) from
       (select r.currency,sum(greatest(0,r.qualifying_amount-coalesce(f.refunded_amount,0))) amount
        from referral_rewards r left join (select qualifying_payment_id,sum(refund_amount) refunded_amount from referral_refund_events group by qualifying_payment_id) f
          on f.qualifying_payment_id=r.qualifying_payment_id
        join referral_attributions a on a.id=r.attribution_id
        where a.qualified_at>=p_from and a.qualified_at<p_to and r.status not in ('REJECTED','REVERSED','EXPIRED') group by r.currency) x),
  'pending_validation',(select count(*) from referral_rewards where status='PENDING_VALIDATION'),
  'pending_approval',(select count(*) from referral_rewards where status='PENDING_APPROVAL'),
   'approved_liabilities_by_currency',(select coalesce(jsonb_agg(jsonb_build_object('currency',x.currency,'amount',x.amount)), '[]'::jsonb) from
       (select currency,sum(amount) amount from reward_ledger where balance_bucket in ('AVAILABLE','RESERVED') group by currency) x),
  'paid_rewards_by_currency',(select coalesce(jsonb_agg(jsonb_build_object('currency',x.currency,'amount',x.amount)), '[]'::jsonb) from
      (select currency,sum(amount) amount from reward_ledger where balance_bucket='PAID' and created_at>=p_from and created_at<p_to group by currency) x),
  'withdrawals_awaiting_review',(select count(*) from withdrawal_requests where status in ('RESERVED','UNDER_REVIEW')),
  'campaign_budgets',(select coalesce(jsonb_agg(jsonb_build_object('id',id,'name',name,'currency',currency,'budget_limit',budget_limit,'reserved',budget_reserved,'spent',budget_spent)), '[]'::jsonb) from referral_campaigns),
  'cost_data_available',false,
  'contribution_margin',null
)
$$;

create or replace function public.referral_campaign_report(p_campaign_id uuid)
returns jsonb language sql security definer set search_path = public as $$
select jsonb_build_object('campaign_id',c.id,'campaign_name',c.name,'status',c.status,'currency',c.currency,
 'attributed_bot_starts',(select count(*) from referral_attributions a where a.campaign_id=c.id),
 'qualified_referrals',(select count(*) from referral_attributions a where a.campaign_id=c.id and a.qualification_status='QUALIFIED'),
  'paying_customers',(select count(distinct referred_telegram_user_id) from referral_rewards r where r.campaign_id=c.id and r.status not in ('REJECTED','REVERSED','EXPIRED')),
  'first_time_paying_customers',(select count(distinct referred_telegram_user_id) from referral_rewards r where r.campaign_id=c.id and r.customer_was_first_time and r.status not in ('REJECTED','REVERSED','EXPIRED')),
 'qualification_rate',case when (select count(*) from referral_attributions a where a.campaign_id=c.id)=0 then null else round(100.0*(select count(*) from referral_attributions a where a.campaign_id=c.id and a.qualification_status='QUALIFIED')/(select count(*) from referral_attributions a where a.campaign_id=c.id),2) end,
 'purchase_conversion_rate',case when (select count(*) from referral_attributions a where a.campaign_id=c.id)=0 then null else round(100.0*(select count(distinct r.referred_telegram_user_id) from referral_rewards r where r.campaign_id=c.id and r.status not in ('REJECTED','REVERSED','EXPIRED'))/(select count(*) from referral_attributions a where a.campaign_id=c.id),2) end,
  'qualifying_revenue',coalesce((select sum(greatest(0,r.qualifying_amount-coalesce(f.refunded_amount,0)))
    from referral_rewards r left join (select qualifying_payment_id,sum(refund_amount) refunded_amount from referral_refund_events group by qualifying_payment_id) f
      on f.qualifying_payment_id=r.qualifying_payment_id
    where r.campaign_id=c.id and r.status not in ('REJECTED','REVERSED','EXPIRED')),0),
  'reward_earned',coalesce((select sum(greatest(0,reward_amount-reversed_amount)) from referral_rewards r where r.campaign_id=c.id and r.status not in ('REJECTED','REVERSED','EXPIRED')),0),
  'reward_liability',c.budget_reserved,'reward_paid',c.budget_spent,
  'campaign_start_at',c.campaign_start_at,'campaign_end_at',c.campaign_end_at,
 'budget_limit',c.budget_limit,'budget_consumption_percent',case when c.budget_limit is null then null else round(100*(c.budget_reserved+c.budget_spent)/c.budget_limit,2) end,
 'contribution_margin',null,'cost_data_available',false)
from referral_campaigns c where c.id=p_campaign_id
$$;

create or replace function public.resolve_referral_campaign_for_content(p_campaign_id uuid,p_post_id uuid default null)
returns public.referral_campaigns language plpgsql security definer set search_path = public as $$
declare c referral_campaigns;
begin
    select * into c from referral_campaigns where id=p_campaign_id;
    if not found or not check_referral_promotion(p_campaign_id,p_post_id) then raise exception 'referral_campaign_not_publishable'; end if;
    return c;
end $$;

-- The Phase 1 draft RPC stored NULL for campaign_id. Correct this without touching existing drafts.
create or replace function public.create_content_draft(p_post jsonb,p_revision_reason text,p_admin bigint)
returns public.content_posts language plpgsql security definer set search_path = public as $$
declare result public.content_posts; campaign_id_value uuid;
begin
    campaign_id_value:=nullif(p_post->'structured_content'->>'campaign_id','')::uuid;
    if campaign_id_value is not null then
        perform resolve_referral_campaign_for_content(campaign_id_value,null);
    end if;
    insert into content_posts(calendar_id,title,topic,category,objective,target_audience,structured_content,rendered_content,status,
      normalized_text_hash,provider_key,model_id,campaign_id,quality_review,created_by)
    values(nullif(p_post->>'calendar_id','')::uuid,p_post->'structured_content'->>'title',p_post->'structured_content'->>'topic',
      p_post->'structured_content'->>'category',p_post->'structured_content'->>'objective',p_post->'structured_content'->>'target_audience',
      p_post->'structured_content',p_post->>'rendered_content','PENDING_APPROVAL',nullif(p_post->>'normalized_text_hash',''),
      p_post->>'provider_key',p_post->>'model_id',campaign_id_value,coalesce(p_post->'quality_review','{}'::jsonb),p_admin)
      returning * into result;
    insert into content_revisions(content_post_id,revision_number,structured_content,rendered_content,normalized_text_hash,revision_reason,provider_key,model_id,created_by)
    values(result.id,1,result.structured_content,result.rendered_content,result.normalized_text_hash,p_revision_reason,result.provider_key,result.model_id,p_admin);
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,new_state)
    values(p_admin,'content_generated','content_post',result.id::text,jsonb_build_object('status',result.status,'revision',1,'campaign_id',campaign_id_value));
    return result;
end $$;

create or replace function public.save_content_revision(
 p_content_post_id uuid,p_structured_content jsonb,p_rendered_content text,p_revision_reason text,
 p_provider_key text,p_model_id text,p_admin bigint,p_quality_review jsonb default '{}'::jsonb,p_normalized_text_hash text default null
) returns public.content_posts language plpgsql security definer set search_path = public as $$
declare old_row content_posts; result content_posts; next_revision integer;
begin
    select * into old_row from content_posts where id=p_content_post_id for update;
    if not found then raise exception 'content_not_found'; end if;
    if old_row.status not in ('PENDING_APPROVAL','REVISION_REQUESTED','REJECTED','APPROVED') then raise exception 'invalid_content_state'; end if;
    if old_row.campaign_id is not null then
        if nullif(p_structured_content->>'campaign_id','')::uuid is distinct from old_row.campaign_id then raise exception 'campaign_association_cannot_change'; end if;
        perform resolve_referral_campaign_for_content(old_row.campaign_id,old_row.id);
    end if;
    next_revision:=old_row.current_revision+1;
    insert into content_revisions(content_post_id,revision_number,structured_content,rendered_content,normalized_text_hash,revision_reason,provider_key,model_id,created_by)
    values(old_row.id,next_revision,p_structured_content,p_rendered_content,p_normalized_text_hash,p_revision_reason,p_provider_key,p_model_id,p_admin);
    update content_posts set title=p_structured_content->>'title',topic=p_structured_content->>'topic',category=p_structured_content->>'category',
      objective=p_structured_content->>'objective',target_audience=p_structured_content->>'target_audience',structured_content=p_structured_content,
      rendered_content=p_rendered_content,normalized_text_hash=p_normalized_text_hash,current_revision=next_revision,status='PENDING_APPROVAL',
      provider_key=p_provider_key,model_id=p_model_id,quality_review=coalesce(p_quality_review,'{}'::jsonb),updated_at=now()
    where id=old_row.id returning * into result;
    insert into admin_audit_logs(admin_telegram_id,action,entity_type,entity_id,previous_state,new_state)
    values(p_admin,'content_revised','content_post',result.id::text,jsonb_build_object('status',old_row.status,'revision',old_row.current_revision),
      jsonb_build_object('status',result.status,'revision',result.current_revision,'campaign_id',result.campaign_id,'reason',left(p_revision_reason,500)));
    return result;
end $$;

do $$ declare table_name text; begin
    foreach table_name in array array['referral_campaigns','referral_participants','referral_attributions','referral_rewards','reward_ledger','withdrawal_requests','referral_risk_events','referral_campaign_events','referral_refund_events'] loop
      execute format('alter table public.%I enable row level security',table_name);
      execute format('revoke all on public.%I from anon, authenticated',table_name);
      execute format('grant all on public.%I to service_role',table_name);
    end loop;
end $$;

revoke insert,update,delete,truncate on public.reward_ledger from service_role;
grant select on public.reward_ledger to service_role;

revoke all on function public.create_referral_campaign(jsonb,bigint,uuid) from public,anon,authenticated;
revoke all on function public.update_referral_campaign_draft(uuid,jsonb,bigint) from public,anon,authenticated;
revoke all on function public.set_referral_campaign_status(uuid,text,bigint) from public,anon,authenticated;
revoke all on function public.process_referral_campaign_lifecycle() from public,anon,authenticated;
revoke all on function public.register_referral_participant(bigint,uuid,text) from public,anon,authenticated;
revoke all on function public.record_referral_start(text,bigint) from public,anon,authenticated;
revoke all on function public.check_referral_promotion(uuid,uuid) from public,anon,authenticated;
revoke all on function public.process_verified_referral_payment(jsonb,numeric,boolean) from public,anon,authenticated;
revoke all on function public.approve_referral_reward(uuid,bigint) from public,anon,authenticated;
revoke all on function public.resolve_referral_risk_event(uuid,text,bigint,text) from public,anon,authenticated;
revoke all on function public.request_referral_withdrawal(uuid,bigint,numeric,text,text,text,text,uuid) from public,anon,authenticated;
revoke all on function public.decide_referral_withdrawal(uuid,text,bigint,text,text) from public,anon,authenticated;
revoke all on function public.reverse_referral_payment_reward(text,text,numeric,bigint) from public,anon,authenticated;
revoke all on function public.referral_participant_dashboard(bigint) from public,anon,authenticated;
revoke all on function public.referral_analytics_report(timestamptz,timestamptz) from public,anon,authenticated;
revoke all on function public.referral_campaign_report(uuid) from public,anon,authenticated;
revoke all on function public.resolve_referral_campaign_for_content(uuid,uuid) from public,anon,authenticated;
revoke all on function public.create_content_draft(jsonb,text,bigint) from public,anon,authenticated;
revoke all on function public.save_content_revision(uuid,jsonb,text,text,text,text,bigint,jsonb,text) from public,anon,authenticated;

grant execute on function public.create_referral_campaign(jsonb,bigint,uuid) to service_role;
grant execute on function public.update_referral_campaign_draft(uuid,jsonb,bigint) to service_role;
grant execute on function public.set_referral_campaign_status(uuid,text,bigint) to service_role;
grant execute on function public.process_referral_campaign_lifecycle() to service_role;
grant execute on function public.register_referral_participant(bigint,uuid,text) to service_role;
grant execute on function public.record_referral_start(text,bigint) to service_role;
grant execute on function public.check_referral_promotion(uuid,uuid) to service_role;
grant execute on function public.process_verified_referral_payment(jsonb,numeric,boolean) to service_role;
grant execute on function public.approve_referral_reward(uuid,bigint) to service_role;
grant execute on function public.resolve_referral_risk_event(uuid,text,bigint,text) to service_role;
grant execute on function public.request_referral_withdrawal(uuid,bigint,numeric,text,text,text,text,uuid) to service_role;
grant execute on function public.decide_referral_withdrawal(uuid,text,bigint,text,text) to service_role;
grant execute on function public.reverse_referral_payment_reward(text,text,numeric,bigint) to service_role;
grant execute on function public.referral_participant_dashboard(bigint) to service_role;
grant execute on function public.referral_analytics_report(timestamptz,timestamptz) to service_role;
grant execute on function public.referral_campaign_report(uuid) to service_role;
grant execute on function public.resolve_referral_campaign_for_content(uuid,uuid) to service_role;
grant execute on function public.create_content_draft(jsonb,text,bigint) to service_role;
grant execute on function public.save_content_revision(uuid,jsonb,text,text,text,text,bigint,jsonb,text) to service_role;

