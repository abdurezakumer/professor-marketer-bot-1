-- Automatic service referral commission. Apply after migrations 001-007.

alter table public.referral_campaigns
    add column if not exists system_campaign_key text;

create unique index if not exists referral_campaigns_system_key_unique_idx
    on public.referral_campaigns(system_campaign_key)
    where system_campaign_key is not null;

create or replace function public.ensure_referral_service_commission_campaign(
    p_reward_percentage numeric,
    p_currency text,
    p_minimum_withdrawal_amount numeric
)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    c public.referral_campaigns;
    currency_code text := upper(trim(coalesce(p_currency, '')));
begin
    if p_reward_percentage is null or p_reward_percentage <= 0 or p_reward_percentage > 100 then
        raise exception 'invalid_service_commission_percentage';
    end if;
    if currency_code !~ '^[A-Z]{3}$' then
        raise exception 'invalid_service_commission_currency';
    end if;
    if p_minimum_withdrawal_amount is null or p_minimum_withdrawal_amount <= 0 then
        raise exception 'invalid_service_commission_withdrawal_minimum';
    end if;

    insert into public.referral_campaigns(
        system_campaign_key, name, description, objective, status, reward_type, reward_percentage,
        currency, currency_minor_units, minimum_qualifying_amount, minimum_withdrawal_amount,
        eligible_services, target_audience, landing_message, campaign_start_at, campaign_end_at,
        attribution_window_days, new_customer_only, reward_requires_manual_approval,
        maximum_referral_posts_per_week, minimum_promotion_spacing_hours, terms,
        created_by, activated_by, activated_at
    ) values (
        'service_commission_1y', 'Automatic Service Referral Commission',
        'Earn a percentage of every verified service payment made by each referred customer for one year after their referral.',
        'Reward referral marketers for customers who purchase the bot’s academic services.',
        'ACTIVE', 'PERCENTAGE', p_reward_percentage,
        currency_code, 2, 0, p_minimum_withdrawal_amount,
        '{}', 'Students and customers referred by enrolled marketers',
        'Share your unique referral link. Your referred customer’s eligible service payments can earn you commission for one year.',
        now(), '2100-01-01 00:00:00+00',
        365, false, false, 2, 72,
        format(
            'The first valid referral link used for a Telegram account is retained. Earn %s%% of each verified, non-refunded payment for an eligible service made by a referred customer during the 365 days after attribution. The reward is calculated from the verified payment amount in %s, rounded to the currency precision. Only payments confirmed by an administrator or trusted payment backend qualify. Rewards may be reviewed for suspicious activity, are reversed for refunds, and can be withdrawn after the stated minimum is reached. Referral links must be shared lawfully and without spam, misleading claims, self-referrals, or fake accounts. Earnings are not guaranteed.',
            p_reward_percentage::text, currency_code
        ),
        0, 0, now()
    )
    on conflict (system_campaign_key) where system_campaign_key is not null
    do update set
        description = excluded.description,
        objective = excluded.objective,
        reward_type = 'PERCENTAGE',
        reward_amount = null,
        reward_percentage = excluded.reward_percentage,
        currency = excluded.currency,
        currency_minor_units = excluded.currency_minor_units,
        minimum_qualifying_amount = 0,
        minimum_withdrawal_amount = excluded.minimum_withdrawal_amount,
        maximum_reward_per_order = null,
        maximum_reward_per_customer = null,
        maximum_reward_per_referrer = null,
        budget_limit = null,
        eligible_services = '{}',
        target_audience = excluded.target_audience,
        landing_message = excluded.landing_message,
        campaign_end_at = '2100-01-01 00:00:00+00',
        attribution_window_days = 365,
        new_customer_only = false,
        reward_requires_manual_approval = false,
        budget_reserves_pending = true,
        terms = excluded.terms,
        configuration_version = referral_campaigns.configuration_version
            + case when referral_campaigns.reward_percentage is distinct from excluded.reward_percentage
                or referral_campaigns.currency is distinct from excluded.currency then 1 else 0 end,
        updated_at = now()
    returning * into c;

    return to_jsonb(c);
end;
$$;

create or replace function public.academic_project_confirm_payment(
    p_project uuid,
    p_admin bigint,
    p_max_reward_percentage numeric,
    p_risk_review_enabled boolean
)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    project_row public.academic_projects;
    commission_result jsonb;
begin
    if p_admin is null or p_admin <= 0 then
        raise exception 'invalid_payment_confirmation_actor';
    end if;

    select * into project_row
      from public.academic_projects
     where id = p_project
     for update;
    if not found then
        raise exception 'academic_project_not_found';
    end if;

    if project_row.status = 'PAID' then
        return jsonb_build_object(
            'outcome', 'ALREADY_PAID',
            'project', to_jsonb(project_row),
            'commission', jsonb_build_object('outcome', 'DUPLICATE_EVENT')
        );
    end if;
    if project_row.status <> 'AWAITING_PAYMENT' or project_row.quoted_amount is null then
        raise exception 'academic_project_not_awaiting_payment';
    end if;

    update public.academic_projects
       set status = 'PAID', updated_at = now()
     where id = project_row.id
     returning * into project_row;

    insert into public.academic_project_events(project_id, actor_telegram_user_id, event_type, details)
    values(project_row.id, p_admin, 'PAYMENT_MANUALLY_CONFIRMED', jsonb_build_object(
        'amount', project_row.quoted_amount,
        'currency', project_row.quote_currency,
        'confirmation', 'administrator_verified'
    ));

    commission_result := public.process_verified_referral_payment(
        jsonb_build_object(
            'payment_id', 'academic-project:' || project_row.id::text || ':payment-v1',
            'order_id', project_row.project_code,
            'customer_id', project_row.customer_id::text,
            'customer_telegram_user_id', project_row.telegram_user_id,
            'amount_received', project_row.quoted_amount,
            'currency', upper(project_row.quote_currency),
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
        'outcome', 'PAYMENT_CONFIRMED',
        'project', to_jsonb(project_row),
        'commission', coalesce(commission_result, jsonb_build_object('outcome', 'NO_REWARD'))
    );
end;
$$;

revoke all on function public.ensure_referral_service_commission_campaign(numeric, text, numeric) from public, anon, authenticated;
grant execute on function public.ensure_referral_service_commission_campaign(numeric, text, numeric) to service_role;
revoke all on function public.academic_project_confirm_payment(uuid, bigint, numeric, boolean) from public, anon, authenticated;
grant execute on function public.academic_project_confirm_payment(uuid, bigint, numeric, boolean) to service_role;
