-- Phase 1 schema. Additive only; it does not alter or drop existing application data.
create table if not exists public.marketing_strategies (
    id uuid primary key default gen_random_uuid(),
    name text not null default 'Default marketing strategy',
    business_description text not null,
    target_audience text not null,
    geographic_market text not null default 'Ethiopia',
    marketing_objectives jsonb not null default '[]'::jsonb,
    available_services jsonb not null default '[]'::jsonb,
    brand_voice text not null default 'Helpful, clear, professional, and encouraging',
    language_preferences jsonb not null default '["English"]'::jsonb,
    channel_description text not null default 'Academic support tips and service information for university and college students.',
    content_rules jsonb not null default '{}'::jsonb,
    approved_ctas jsonb not null default '[]'::jsonb,
    approved_contact_details jsonb not null default '[]'::jsonb,
    prohibited_claims jsonb not null default '[]'::jsonb,
    default_timezone text not null default 'Africa/Addis_Ababa',
    posting_frequency text not null default '3 posts per week',
    preferred_posting_times jsonb not null default '["18:00"]'::jsonb,
    content_categories jsonb not null default '[]'::jsonb,
    promotional_content_limit text not null default 'No more than 1 promotional post for every 3 useful or engagement posts.',
    is_active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    updated_by bigint
);

create unique index if not exists marketing_strategies_one_active_idx
    on public.marketing_strategies (is_active) where is_active;

insert into public.marketing_strategies (
    name, business_description, target_audience, geographic_market,
    marketing_objectives, available_services, language_preferences,
    approved_ctas, prohibited_claims, content_categories
)
select
    'Default marketing strategy',
    'Academic support services that help students understand research and academic work.',
    'University and college students who need support with research proposals, assignments, research papers, academic formatting, research methodology, and data analysis.',
    'Ethiopia',
    '["Attract relevant Telegram subscribers", "Increase meaningful engagement", "Bring potential customers into the Telegram bot", "Generate qualified service inquiries", "Build trust through useful education", "Encourage repeat visits and community participation"]'::jsonb,
    '["Research proposals", "Assignments", "Research papers", "Academic formatting", "Research methodology", "Data analysis"]'::jsonb,
    '["English"]'::jsonb,
    '["Ask a question in the bot for service information.", "Share this tip with a classmate.", "Reply with the topic you are working on."]'::jsonb,
    '["Do not promise grades, acceptance, or guaranteed academic outcomes.", "Do not invent statistics, testimonials, prices, discounts, or deadlines.", "Do not present academic misconduct as a service."]'::jsonb,
    '["educational_tips", "research_methodology", "academic_writing", "referencing_formatting", "student_mistakes", "student_questions", "polls_engagement", "free_resources", "service_promotion", "verified_testimonials", "seasonal_academic", "weekly_recap"]'::jsonb
where not exists (select 1 from public.marketing_strategies);

create table if not exists public.ai_provider_settings (
    scope text primary key default 'global' check (scope = 'global'),
    active_provider text not null check (active_provider in ('gemini', 'openai', 'deepseek')),
    active_model_id text not null,
    active_model_display_name text not null,
    generation_parameters jsonb not null default '{}'::jsonb,
    updated_at timestamptz not null default now(),
    updated_by bigint
);

create table if not exists public.ai_model_catalog (
    id uuid primary key default gen_random_uuid(),
    provider_key text not null check (provider_key in ('gemini', 'openai', 'deepseek')),
    model_id text not null,
    display_name text not null,
    enabled boolean not null default true,
    availability_status text not null default 'AVAILABLE'
        check (availability_status in ('AVAILABLE', 'VERIFY_REQUIRED', 'DISABLED')),
    supports_structured_output boolean not null default false,
    supports_content_generation boolean not null default false,
    input_price_per_million_tokens numeric(14, 6),
    output_price_per_million_tokens numeric(14, 6),
    max_output_tokens integer check (max_output_tokens is null or max_output_tokens > 0),
    metadata jsonb not null default '{}'::jsonb,
    last_verified_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    unique (provider_key, model_id)
);

insert into public.ai_model_catalog (
    provider_key, model_id, display_name, enabled, availability_status,
    supports_structured_output, supports_content_generation, max_output_tokens,
    last_verified_at, metadata
) values
    ('gemini', 'gemini-3.8-flash', 'Gemini 3.8 Flash', true, 'AVAILABLE', true, true, 8192, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash"}'::jsonb),
    ('gemini', 'gemini-2.5-flash', 'Gemini 2.5 Flash', true, 'AVAILABLE', true, true, 8192, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash","note":"Google documents limited access for users with prior use; verify the key can access this model."}'::jsonb),
    ('gemini', 'gemini-2.5-pro', 'Gemini 2.5 Pro', true, 'AVAILABLE', true, true, 8192, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://ai.google.dev/gemini-api/docs/models"}'::jsonb),
    ('openai', 'gpt-4.1-mini', 'GPT-4.1 mini', true, 'AVAILABLE', true, true, 4096, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://platform.openai.com/docs/models"}'::jsonb),
    ('openai', 'gpt-4.1', 'GPT-4.1', true, 'AVAILABLE', true, true, 4096, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://platform.openai.com/docs/models"}'::jsonb),
    ('deepseek', 'deepseek-flash', 'DeepSeek Flash', true, 'AVAILABLE', true, true, 8192, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://api-docs.deepseek.com/guides/codex","note":"Current API model name; do not replace with legacy deepseek-chat."}'::jsonb),
    ('deepseek', 'deepseek-v4-pro', 'DeepSeek V4 Pro', true, 'AVAILABLE', true, true, 8192, '2026-10-14T00:00:00Z', '{"catalog_checked_on":"2026-10-14","source":"https://api-docs.deepseek.com/quick_start/pricing/"}'::jsonb)
on conflict (provider_key, model_id) do nothing;

create table if not exists public.content_calendar (
    id uuid primary key default gen_random_uuid(),
    planned_date date not null,
    planned_time time not null,
    timezone text not null default 'Africa/Addis_Ababa',
    category text not null,
    objective text not null,
    topic text not null,
    status text not null default 'PROPOSED' check (status in ('PROPOSED', 'APPROVED', 'GENERATED', 'CANCELLED')),
    strategy_id uuid references public.marketing_strategies(id) on delete set null,
    created_by bigint not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists content_calendar_date_status_idx on public.content_calendar(planned_date, status);

create table if not exists public.content_posts (
    id uuid primary key default gen_random_uuid(),
    calendar_id uuid references public.content_calendar(id) on delete set null,
    title text not null,
    topic text not null,
    category text not null,
    objective text not null,
    target_audience text not null,
    structured_content jsonb not null,
    rendered_content text not null,
    normalized_text_hash text,
    current_revision integer not null default 1 check (current_revision > 0),
    status text not null default 'PENDING_APPROVAL'
        check (status in ('DRAFT', 'PENDING_APPROVAL', 'REVISION_REQUESTED', 'APPROVED', 'REJECTED', 'SCHEDULED', 'PUBLISHED', 'FAILED', 'CANCELLED', 'RECONCILIATION_REQUIRED')),
    provider_key text check (provider_key in ('gemini', 'openai', 'deepseek')),
    model_id text,
    campaign_id uuid,
    quality_review jsonb not null default '{}'::jsonb,
    approved_by bigint,
    approved_at timestamptz,
    scheduled_at timestamptz,
    published_at timestamptz,
    telegram_chat_id text,
    telegram_message_id bigint,
    telegram_message_ids bigint[] not null default '{}',
    created_by bigint not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists content_posts_status_created_idx on public.content_posts(status, created_at desc);
create index if not exists content_posts_scheduled_idx on public.content_posts(scheduled_at) where status = 'SCHEDULED';
create index if not exists content_posts_category_created_idx on public.content_posts(category, created_at desc);
create unique index if not exists content_posts_unique_hash_idx on public.content_posts(normalized_text_hash)
    where normalized_text_hash is not null and status <> 'CANCELLED';

create table if not exists public.content_revisions (
    id uuid primary key default gen_random_uuid(),
    content_post_id uuid not null references public.content_posts(id) on delete cascade,
    revision_number integer not null check (revision_number > 0),
    structured_content jsonb not null,
    rendered_content text not null,
    normalized_text_hash text,
    revision_reason text,
    provider_key text check (provider_key in ('gemini', 'openai', 'deepseek')),
    model_id text,
    created_by bigint not null,
    created_at timestamptz not null default now(),
    unique (content_post_id, revision_number)
);

create table if not exists public.scheduled_jobs (
    id uuid primary key default gen_random_uuid(),
    job_type text not null default 'PUBLISH_CONTENT' check (job_type = 'PUBLISH_CONTENT'),
    related_record_id uuid not null references public.content_posts(id) on delete cascade,
    scheduled_at timestamptz not null,
    destination_chat_id text not null,
    status text not null default 'PENDING'
        check (status in ('PENDING', 'PROCESSING', 'RETRY_WAIT', 'FAILED', 'CANCELLED', 'COMPLETED', 'RECONCILIATION')),
    attempt_count integer not null default 0 check (attempt_count >= 0),
    max_attempts integer not null default 5 check (max_attempts > 0),
    last_attempt_at timestamptz,
    next_retry_at timestamptz,
    locked_at timestamptz,
    locked_by text,
    last_error text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    completed_at timestamptz
);
create index if not exists scheduled_jobs_due_idx on public.scheduled_jobs(status, scheduled_at, next_retry_at);
create index if not exists scheduled_jobs_related_record_idx on public.scheduled_jobs(related_record_id, created_at desc);

create table if not exists public.content_publications (
    id uuid primary key default gen_random_uuid(),
    content_post_id uuid not null references public.content_posts(id) on delete cascade,
    scheduled_job_id uuid not null references public.scheduled_jobs(id) on delete cascade,
    destination_chat_id text not null,
    telegram_message_id bigint,
    telegram_message_ids bigint[] not null default '{}',
    attempt_number integer not null check (attempt_number > 0),
    publication_status text not null default 'IN_PROGRESS'
        check (publication_status in ('IN_PROGRESS', 'SUCCEEDED', 'RETRY_WAIT', 'FAILED', 'AMBIGUOUS', 'RECONCILIATION')),
    error_code text,
    error_message text,
    attempted_at timestamptz not null default now(),
    completed_at timestamptz
);
create index if not exists content_publications_post_idx on public.content_publications(content_post_id, attempted_at desc);
create index if not exists content_publications_status_idx on public.content_publications(publication_status, attempted_at desc);

create table if not exists public.ai_usage_logs (
    id uuid primary key default gen_random_uuid(),
    provider_key text not null check (provider_key in ('gemini', 'openai', 'deepseek')),
    model_id text not null,
    operation_type text not null,
    content_post_id uuid references public.content_posts(id) on delete set null,
    input_tokens integer check (input_tokens is null or input_tokens >= 0),
    output_tokens integer check (output_tokens is null or output_tokens >= 0),
    estimated_cost numeric(14, 8),
    request_duration_ms integer check (request_duration_ms is null or request_duration_ms >= 0),
    request_status text not null check (request_status in ('SUCCEEDED', 'FAILED')),
    error_classification text check (error_classification is null or error_classification in ('TRANSIENT', 'PERMANENT', 'UNKNOWN')),
    error_code text,
    created_at timestamptz not null default now()
);
alter table public.ai_usage_logs add column if not exists error_classification text
    check (error_classification is null or error_classification in ('TRANSIENT', 'PERMANENT', 'UNKNOWN'));
create index if not exists ai_usage_created_idx on public.ai_usage_logs(created_at desc);
create index if not exists ai_usage_provider_model_idx on public.ai_usage_logs(provider_key, model_id, created_at desc);

create table if not exists public.marketing_events (
    id uuid primary key default gen_random_uuid(),
    event_type text not null,
    source text not null default 'telegram',
    campaign_id uuid,
    content_post_id uuid references public.content_posts(id) on delete set null,
    telegram_user_id bigint,
    metadata jsonb not null default '{}'::jsonb,
    occurred_at timestamptz not null default now()
);
create index if not exists marketing_events_type_time_idx on public.marketing_events(event_type, occurred_at desc);
create index if not exists marketing_events_campaign_idx on public.marketing_events(campaign_id, occurred_at desc) where campaign_id is not null;

create table if not exists public.admin_audit_logs (
    id uuid primary key default gen_random_uuid(),
    admin_telegram_id bigint not null,
    action text not null,
    entity_type text not null,
    entity_id text,
    previous_state jsonb,
    new_state jsonb,
    metadata jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);
create index if not exists admin_audit_logs_time_idx on public.admin_audit_logs(created_at desc);
create index if not exists admin_audit_logs_entity_idx on public.admin_audit_logs(entity_type, entity_id, created_at desc);

create or replace function public.set_active_ai_provider(
    p_provider text, p_model_id text, p_display_name text, p_parameters jsonb, p_admin bigint
) returns public.ai_provider_settings language plpgsql security definer set search_path = public as $$
declare spec ai_model_catalog; result ai_provider_settings; previous ai_provider_settings;
begin
    select * into spec from ai_model_catalog
      where provider_key = p_provider and model_id = p_model_id and enabled
        and availability_status = 'AVAILABLE' and supports_content_generation and supports_structured_output;
    if not found then raise exception 'model_not_available'; end if;
    select * into previous from ai_provider_settings where scope = 'global';
    insert into ai_provider_settings (scope, active_provider, active_model_id, active_model_display_name, generation_parameters, updated_by)
    values ('global', p_provider, p_model_id, p_display_name, coalesce(p_parameters, '{}'::jsonb), p_admin)
    on conflict (scope) do update set active_provider = excluded.active_provider,
      active_model_id = excluded.active_model_id, active_model_display_name = excluded.active_model_display_name,
      generation_parameters = excluded.generation_parameters, updated_at = now(), updated_by = excluded.updated_by
    returning * into result;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'ai_provider_changed', 'ai_provider_settings', 'global',
      case when previous.scope is null then null else jsonb_build_object('provider', previous.active_provider, 'model_id', previous.active_model_id) end,
      jsonb_build_object('provider', result.active_provider, 'model_id', result.active_model_id));
    return result;
end $$;

create or replace function public.cancel_scheduled_content(p_content_post_id uuid, p_admin bigint)
returns public.content_posts language plpgsql security definer set search_path = public as $$
declare old_row content_posts; result content_posts;
begin
    select * into old_row from content_posts where id = p_content_post_id for update;
    if not found or old_row.status <> 'SCHEDULED' then raise exception 'content_not_scheduled'; end if;
    if exists (select 1 from scheduled_jobs where related_record_id = old_row.id and status = 'PROCESSING') then
        raise exception 'publication_already_processing';
    end if;
    update scheduled_jobs set status = 'CANCELLED', updated_at = now()
      where related_record_id = old_row.id and status in ('PENDING', 'RETRY_WAIT');
    update content_posts set status = 'APPROVED', scheduled_at = null, updated_at = now()
      where id = old_row.id returning * into result;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'scheduled_post_cancelled', 'content_post', result.id::text,
      jsonb_build_object('status', old_row.status, 'scheduled_at', old_row.scheduled_at),
      jsonb_build_object('status', result.status));
    return result;
end $$;

create or replace function public.recover_failed_publication(p_content_post_id uuid, p_admin bigint)
returns public.content_posts language plpgsql security definer set search_path = public as $$
declare old_row content_posts; result content_posts;
begin
    select * into old_row from content_posts where id = p_content_post_id for update;
    if not found or old_row.status <> 'FAILED' then raise exception 'content_not_failed'; end if;
    update scheduled_jobs set status = 'CANCELLED', updated_at = now()
      where related_record_id = old_row.id and status = 'FAILED';
    update content_posts set status = 'APPROVED', scheduled_at = null, updated_at = now()
      where id = old_row.id returning * into result;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'failed_publication_recovered', 'content_post', old_row.id::text,
      jsonb_build_object('status', old_row.status), jsonb_build_object('status', result.status));
    return result;
end $$;

-- Initial creation and revision are one database transaction.
create or replace function public.create_calendar_proposals(p_slots jsonb, p_strategy_id uuid, p_admin bigint)
returns setof public.content_calendar language plpgsql security definer set search_path = public as $$
declare slot jsonb; result public.content_calendar;
begin
    if jsonb_typeof(p_slots) <> 'array' or jsonb_array_length(p_slots) < 1 or jsonb_array_length(p_slots) > 7 then
        raise exception 'invalid_calendar_proposal_count';
    end if;
    for slot in select value from jsonb_array_elements(p_slots) loop
        insert into content_calendar (
            planned_date, planned_time, timezone, category, objective, topic,
            status, strategy_id, created_by
        ) values (
            (slot->>'planned_date')::date, (slot->>'planned_time')::time,
            slot->>'timezone', slot->>'category', slot->>'objective', slot->>'topic',
            'PROPOSED', p_strategy_id, p_admin
        ) returning * into result;
        insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, new_state)
        values (p_admin, 'calendar_slot_proposed', 'content_calendar', result.id::text,
            jsonb_build_object('topic', result.topic, 'planned_date', result.planned_date, 'planned_time', result.planned_time));
        return next result;
    end loop;
    return;
end $$;

create or replace function public.create_content_draft(p_post jsonb, p_revision_reason text, p_admin bigint)
returns public.content_posts language plpgsql security definer set search_path = public as $$
declare result public.content_posts;
begin
    insert into content_posts (
        calendar_id, title, topic, category, objective, target_audience,
        structured_content, rendered_content, status, normalized_text_hash,
        provider_key, model_id, campaign_id, quality_review, created_by
    ) values (
        nullif(p_post->>'calendar_id', '')::uuid,
        p_post->'structured_content'->>'title',
        p_post->'structured_content'->>'topic',
        p_post->'structured_content'->>'category',
        p_post->'structured_content'->>'objective',
        p_post->'structured_content'->>'target_audience',
        p_post->'structured_content', p_post->>'rendered_content', 'PENDING_APPROVAL',
        nullif(p_post->>'normalized_text_hash', ''), p_post->>'provider_key', p_post->>'model_id', null,
        coalesce(p_post->'quality_review', '{}'::jsonb), p_admin
    ) returning * into result;
    insert into content_revisions (
        content_post_id, revision_number, structured_content, rendered_content, normalized_text_hash,
        revision_reason, provider_key, model_id, created_by
    ) values (
        result.id, 1, result.structured_content, result.rendered_content, result.normalized_text_hash,
        p_revision_reason, result.provider_key, result.model_id, p_admin
    );
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, new_state)
    values (p_admin, 'content_generated', 'content_post', result.id::text, jsonb_build_object('status', result.status, 'revision', 1));
    return result;
end $$;

create or replace function public.save_content_revision(
    p_content_post_id uuid, p_structured_content jsonb, p_rendered_content text,
    p_revision_reason text, p_provider_key text, p_model_id text, p_admin bigint,
    p_quality_review jsonb default '{}'::jsonb, p_normalized_text_hash text default null
) returns public.content_posts language plpgsql security definer set search_path = public as $$
declare old_row content_posts; result content_posts; next_revision integer;
begin
    select * into old_row from content_posts where id = p_content_post_id for update;
    if not found then raise exception 'content_not_found'; end if;
    if old_row.status not in ('PENDING_APPROVAL', 'REVISION_REQUESTED', 'REJECTED', 'APPROVED') then
        raise exception 'invalid_content_state';
    end if;
    next_revision := old_row.current_revision + 1;
    insert into content_revisions (
        content_post_id, revision_number, structured_content, rendered_content, normalized_text_hash,
        revision_reason, provider_key, model_id, created_by
    ) values (
        old_row.id, next_revision, p_structured_content, p_rendered_content, p_normalized_text_hash,
        p_revision_reason, p_provider_key, p_model_id, p_admin
    );
    update content_posts set
        title = p_structured_content->>'title', topic = p_structured_content->>'topic',
        category = p_structured_content->>'category', objective = p_structured_content->>'objective',
        target_audience = p_structured_content->>'target_audience',
        structured_content = p_structured_content, rendered_content = p_rendered_content,
        normalized_text_hash = p_normalized_text_hash,
        current_revision = next_revision, status = 'PENDING_APPROVAL',
        provider_key = p_provider_key, model_id = p_model_id,
        quality_review = coalesce(p_quality_review, '{}'::jsonb),
        updated_at = now()
    where id = old_row.id returning * into result;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'content_revised', 'content_post', result.id::text,
        jsonb_build_object('status', old_row.status, 'revision', old_row.current_revision),
        jsonb_build_object('status', result.status, 'revision', result.current_revision, 'reason', left(p_revision_reason, 500)));
    return result;
end $$;

create or replace function public.transition_content_post(
    p_content_post_id uuid, p_expected_status text, p_new_status text,
    p_admin bigint, p_note text default null
) returns public.content_posts language plpgsql security definer set search_path = public as $$
declare result content_posts;
begin
    if not ((p_expected_status = 'PENDING_APPROVAL' and p_new_status in ('APPROVED', 'REJECTED', 'REVISION_REQUESTED'))
        or (p_expected_status = 'SCHEDULED' and p_new_status in ('APPROVED', 'CANCELLED'))) then
        raise exception 'invalid_transition';
    end if;
    update content_posts set status = p_new_status,
        approved_by = case when p_new_status = 'APPROVED' then p_admin else approved_by end,
        approved_at = case when p_new_status = 'APPROVED' then now() else approved_at end,
        updated_at = now()
    where id = p_content_post_id and status = p_expected_status
    returning * into result;
    if not found then raise exception 'stale_content_state'; end if;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state, metadata)
    values (p_admin, 'content_' || lower(p_new_status), 'content_post', result.id::text,
        jsonb_build_object('status', p_expected_status), jsonb_build_object('status', p_new_status),
        jsonb_build_object('note', left(coalesce(p_note, ''), 500)));
    return result;
end $$;

create or replace function public.schedule_content_post(
    p_content_post_id uuid, p_scheduled_at timestamptz, p_admin bigint,
    p_destination_chat_id text, p_max_attempts integer default 5
) returns public.scheduled_jobs language plpgsql security definer set search_path = public as $$
declare post_row content_posts; result scheduled_jobs;
begin
    if nullif(trim(p_destination_chat_id), '') is null then raise exception 'channel_not_configured'; end if;
    select * into post_row from content_posts where id = p_content_post_id for update;
    if not found then raise exception 'content_not_found'; end if;
    if post_row.status not in ('APPROVED', 'SCHEDULED') then raise exception 'content_not_approved'; end if;
    if post_row.status = 'SCHEDULED' then
        update scheduled_jobs set status = 'CANCELLED', updated_at = now()
        where related_record_id = post_row.id and status in ('PENDING', 'RETRY_WAIT');
    end if;
    update content_posts set status = 'SCHEDULED', scheduled_at = p_scheduled_at,
        telegram_chat_id = p_destination_chat_id, updated_at = now()
    where id = post_row.id;
    insert into scheduled_jobs (related_record_id, scheduled_at, destination_chat_id, max_attempts)
    values (post_row.id, p_scheduled_at, p_destination_chat_id, greatest(1, p_max_attempts)) returning * into result;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'content_scheduled', 'content_post', post_row.id::text,
        jsonb_build_object('status', post_row.status, 'scheduled_at', post_row.scheduled_at),
        jsonb_build_object('status', 'SCHEDULED', 'scheduled_at', p_scheduled_at, 'job_id', result.id));
    return result;
end $$;

create or replace function public.claim_due_jobs(p_worker text, p_limit integer default 10)
returns setof public.scheduled_jobs language sql security definer set search_path = public as $$
    with due as (
        select j.id from scheduled_jobs j
        join content_posts p on p.id = j.related_record_id
        where j.job_type = 'PUBLISH_CONTENT'
          and j.status in ('PENDING', 'RETRY_WAIT')
          and j.scheduled_at <= now()
          and (j.next_retry_at is null or j.next_retry_at <= now())
          and j.attempt_count < j.max_attempts
          and p.status = 'SCHEDULED'
          and p.scheduled_at <= now()
        order by j.scheduled_at, j.created_at
        for update of j skip locked
        limit greatest(1, least(p_limit, 100))
    )
    update scheduled_jobs j set status = 'PROCESSING', locked_at = now(), locked_by = p_worker,
        attempt_count = attempt_count + 1, last_attempt_at = now(), updated_at = now()
    from due where j.id = due.id returning j.*;
$$;

create or replace function public.start_publication_attempt(
    p_job_id uuid, p_worker text, p_destination_chat_id text
) returns public.content_publications language plpgsql security definer set search_path = public as $$
declare job_row scheduled_jobs; post_row content_posts; result content_publications;
begin
    select * into job_row from scheduled_jobs where id = p_job_id for update;
    if not found or job_row.status <> 'PROCESSING' or job_row.locked_by <> p_worker then raise exception 'job_not_claimed'; end if;
    select * into post_row from content_posts where id = job_row.related_record_id for update;
    if not found or post_row.status <> 'SCHEDULED' or post_row.scheduled_at > now() then raise exception 'content_not_publishable'; end if;
    insert into content_publications (
        content_post_id, scheduled_job_id, destination_chat_id, attempt_number
    ) values (post_row.id, job_row.id, p_destination_chat_id, job_row.attempt_count) returning * into result;
    return result;
end $$;

create or replace function public.finish_publication_attempt(
    p_publication_id uuid, p_status text, p_message_ids bigint[],
    p_error_code text, p_error_message text, p_next_retry_at timestamptz default null
) returns void language plpgsql security definer set search_path = public as $$
declare publication content_publications; job scheduled_jobs; post content_posts;
begin
    if p_status not in ('SUCCEEDED', 'RETRY_WAIT', 'FAILED', 'AMBIGUOUS', 'RECONCILIATION') then raise exception 'invalid_publication_status'; end if;
    select * into publication from content_publications where id = p_publication_id for update;
    if not found or publication.publication_status <> 'IN_PROGRESS' then raise exception 'stale_publication_state'; end if;
    select * into job from scheduled_jobs where id = publication.scheduled_job_id for update;
    select * into post from content_posts where id = publication.content_post_id for update;
    update content_publications set publication_status = p_status,
        telegram_message_ids = coalesce(p_message_ids, '{}'),
        telegram_message_id = case when cardinality(coalesce(p_message_ids, '{}')) > 0 then p_message_ids[1] else null end,
        error_code = p_error_code, error_message = left(p_error_message, 1000), completed_at = now()
    where id = publication.id;
    if p_status = 'SUCCEEDED' then
        update scheduled_jobs set status = 'COMPLETED', completed_at = now(), locked_at = null, locked_by = null, updated_at = now() where id = job.id;
        update content_posts set status = 'PUBLISHED', published_at = now(), telegram_chat_id = publication.destination_chat_id,
            telegram_message_ids = coalesce(p_message_ids, '{}'),
            telegram_message_id = case when cardinality(coalesce(p_message_ids, '{}')) > 0 then p_message_ids[1] else null end,
            updated_at = now() where id = post.id;
    elsif p_status = 'RETRY_WAIT' then
        update scheduled_jobs set status = 'RETRY_WAIT', next_retry_at = p_next_retry_at,
            last_error = left(p_error_message, 1000), locked_at = null, locked_by = null, updated_at = now() where id = job.id;
    elsif p_status in ('AMBIGUOUS', 'RECONCILIATION') then
        update scheduled_jobs set status = 'RECONCILIATION', last_error = left(p_error_message, 1000),
            locked_at = null, locked_by = null, updated_at = now() where id = job.id;
        update content_posts set status = 'RECONCILIATION_REQUIRED', updated_at = now() where id = post.id;
    else
        update scheduled_jobs set status = 'FAILED', last_error = left(p_error_message, 1000),
            locked_at = null, locked_by = null, updated_at = now() where id = job.id;
        update content_posts set status = 'FAILED', updated_at = now() where id = post.id;
    end if;
end $$;

create or replace function public.reconcile_expired_publish_jobs(p_lease_seconds integer default 120)
returns integer language plpgsql security definer set search_path = public as $$
declare changed integer;
begin
    update scheduled_jobs j set status = 'RECONCILIATION', locked_at = null, locked_by = null,
        last_error = 'Worker lease expired during publication; check the channel before retrying.', updated_at = now()
    where j.status = 'PROCESSING' and j.locked_at < now() - make_interval(secs => greatest(30, p_lease_seconds));
    get diagnostics changed = row_count;
    update content_posts p set status = 'RECONCILIATION_REQUIRED', updated_at = now()
    where p.id in (select related_record_id from scheduled_jobs where status = 'RECONCILIATION');
    update content_publications cp set publication_status = 'RECONCILIATION',
        error_code = 'worker_lease_expired',
        error_message = 'Worker lease expired; delivery may have succeeded.', completed_at = now()
    where cp.publication_status = 'IN_PROGRESS'
      and cp.scheduled_job_id in (select id from scheduled_jobs where status = 'RECONCILIATION');
    return changed;
end $$;

create or replace function public.resolve_publication_reconciliation(
    p_content_post_id uuid, p_resolution text, p_admin bigint
) returns public.content_posts language plpgsql security definer set search_path = public as $$
declare old_row content_posts; result content_posts;
begin
    if p_resolution not in ('CONFIRMED_PUBLISHED', 'CONFIRMED_NOT_PUBLISHED', 'CANCEL') then
        raise exception 'invalid_reconciliation_resolution';
    end if;
    select * into old_row from content_posts where id = p_content_post_id for update;
    if not found or old_row.status <> 'RECONCILIATION_REQUIRED' then raise exception 'content_not_in_reconciliation'; end if;
    if p_resolution = 'CONFIRMED_PUBLISHED' then
        update scheduled_jobs set status = 'COMPLETED', completed_at = now(), updated_at = now()
          where related_record_id = old_row.id and status = 'RECONCILIATION';
        update content_publications set publication_status = 'SUCCEEDED', completed_at = now(),
          error_message = 'Administrator confirmed the post is visible in the channel.'
          where content_post_id = old_row.id and publication_status in ('AMBIGUOUS', 'RECONCILIATION');
        update content_posts set status = 'PUBLISHED', published_at = coalesce(published_at, now()), updated_at = now()
          where id = old_row.id returning * into result;
    elsif p_resolution = 'CONFIRMED_NOT_PUBLISHED' then
        update scheduled_jobs set status = 'CANCELLED', updated_at = now()
          where related_record_id = old_row.id and status = 'RECONCILIATION';
        update content_publications set publication_status = 'FAILED', completed_at = now(),
          error_message = 'Administrator confirmed the post is not visible; job was cleared for rescheduling.'
          where content_post_id = old_row.id and publication_status in ('AMBIGUOUS', 'RECONCILIATION');
        update content_posts set status = 'APPROVED', scheduled_at = null, updated_at = now()
          where id = old_row.id returning * into result;
    else
        update scheduled_jobs set status = 'CANCELLED', updated_at = now()
          where related_record_id = old_row.id and status = 'RECONCILIATION';
        update content_posts set status = 'CANCELLED', updated_at = now()
          where id = old_row.id returning * into result;
    end if;
    insert into admin_audit_logs (admin_telegram_id, action, entity_type, entity_id, previous_state, new_state)
    values (p_admin, 'publication_reconciliation_resolved', 'content_post', old_row.id::text,
      jsonb_build_object('status', old_row.status),
      jsonb_build_object('resolution', p_resolution, 'status', result.status));
    return result;
end $$;

create or replace function public.marketing_analytics_report(p_from timestamptz, p_to timestamptz)
returns jsonb language sql security definer set search_path = public as $$
    select jsonb_build_object(
        'from', p_from, 'to', p_to,
        'content', jsonb_build_object(
            'generated', (select count(*) from content_posts where created_at >= p_from and created_at < p_to),
            'approved', (select count(*) from admin_audit_logs where action = 'content_approved' and created_at >= p_from and created_at < p_to),
            'rejected', (select count(*) from admin_audit_logs where action = 'content_rejected' and created_at >= p_from and created_at < p_to),
            'published', (select count(*) from content_posts where published_at >= p_from and published_at < p_to),
            'pending_approval', (select count(*) from content_posts where status = 'PENDING_APPROVAL'),
            'by_category', coalesce((select jsonb_object_agg(category, count) from (
                select category, count(*) as count from content_posts where created_at >= p_from and created_at < p_to group by category
            ) categories), '{}'::jsonb)
        ),
        'publishing', jsonb_build_object(
            'succeeded', (select count(*) from content_publications where publication_status = 'SUCCEEDED' and attempted_at >= p_from and attempted_at < p_to),
            'failed', (select count(*) from content_publications where publication_status = 'FAILED' and attempted_at >= p_from and attempted_at < p_to),
            'retry_wait', (select count(*) from content_publications where publication_status = 'RETRY_WAIT' and attempted_at >= p_from and attempted_at < p_to),
            'reconciliation', (select count(*) from scheduled_jobs where status = 'RECONCILIATION'),
            'pending_jobs', (select count(*) from scheduled_jobs where status in ('PENDING', 'RETRY_WAIT'))
        ),
        'ai_usage', jsonb_build_object(
            'requests', (select count(*) from ai_usage_logs where created_at >= p_from and created_at < p_to),
            'succeeded', (select count(*) from ai_usage_logs where request_status = 'SUCCEEDED' and created_at >= p_from and created_at < p_to),
            'failed', (select count(*) from ai_usage_logs where request_status = 'FAILED' and created_at >= p_from and created_at < p_to),
            'input_tokens', (select sum(input_tokens) from ai_usage_logs where created_at >= p_from and created_at < p_to),
            'output_tokens', (select sum(output_tokens) from ai_usage_logs where created_at >= p_from and created_at < p_to),
            'estimated_cost', (select sum(estimated_cost) from ai_usage_logs where created_at >= p_from and created_at < p_to),
            'by_provider', coalesce((select jsonb_agg(row_to_json(usage_rows)) from (
                select provider_key, model_id, count(*) as requests, sum(input_tokens) as input_tokens,
                    sum(output_tokens) as output_tokens, sum(estimated_cost) as estimated_cost
                from ai_usage_logs where created_at >= p_from and created_at < p_to group by provider_key, model_id
            ) usage_rows), '[]'::jsonb)
        ),
        'bot_starts', (select count(*) from marketing_events where event_type = 'bot_start' and occurred_at >= p_from and occurred_at < p_to),
        'bot_starts_by_post', coalesce((select jsonb_agg(row_to_json(start_rows)) from (
            select content_post_id, count(*) as starts from marketing_events
            where event_type = 'bot_start' and content_post_id is not null and occurred_at >= p_from and occurred_at < p_to
            group by content_post_id order by starts desc limit 10
        ) start_rows), '[]'::jsonb),
        'unknown_metrics', jsonb_build_array('Channel views and post impressions are not collected by this bot.')
    );
$$;

-- Tables are backend-only. The service-role key must remain on the trusted bot server.
do $$ declare table_name text; begin
    foreach table_name in array array[
        'marketing_strategies', 'ai_provider_settings', 'ai_model_catalog', 'content_calendar',
        'content_posts', 'content_revisions', 'scheduled_jobs', 'content_publications',
        'ai_usage_logs', 'marketing_events', 'admin_audit_logs'
    ] loop
        execute format('alter table public.%I enable row level security', table_name);
        execute format('revoke all on public.%I from anon, authenticated', table_name);
        execute format('grant all on public.%I to service_role', table_name);
    end loop;
end $$;

revoke all on function public.create_content_draft(jsonb, text, bigint) from public, anon, authenticated;
revoke all on function public.create_calendar_proposals(jsonb, uuid, bigint) from public, anon, authenticated;
revoke all on function public.set_active_ai_provider(text, text, text, jsonb, bigint) from public, anon, authenticated;
revoke all on function public.cancel_scheduled_content(uuid, bigint) from public, anon, authenticated;
revoke all on function public.recover_failed_publication(uuid, bigint) from public, anon, authenticated;
revoke all on function public.save_content_revision(uuid, jsonb, text, text, text, text, bigint, jsonb, text) from public, anon, authenticated;
revoke all on function public.transition_content_post(uuid, text, text, bigint, text) from public, anon, authenticated;
revoke all on function public.schedule_content_post(uuid, timestamptz, bigint, text, integer) from public, anon, authenticated;
revoke all on function public.claim_due_jobs(text, integer) from public, anon, authenticated;
revoke all on function public.start_publication_attempt(uuid, text, text) from public, anon, authenticated;
revoke all on function public.finish_publication_attempt(uuid, text, bigint[], text, text, timestamptz) from public, anon, authenticated;
revoke all on function public.reconcile_expired_publish_jobs(integer) from public, anon, authenticated;
revoke all on function public.resolve_publication_reconciliation(uuid, text, bigint) from public, anon, authenticated;
revoke all on function public.marketing_analytics_report(timestamptz, timestamptz) from public, anon, authenticated;
grant execute on function public.create_content_draft(jsonb, text, bigint) to service_role;
grant execute on function public.create_calendar_proposals(jsonb, uuid, bigint) to service_role;
grant execute on function public.set_active_ai_provider(text, text, text, jsonb, bigint) to service_role;
grant execute on function public.cancel_scheduled_content(uuid, bigint) to service_role;
grant execute on function public.recover_failed_publication(uuid, bigint) to service_role;
grant execute on function public.save_content_revision(uuid, jsonb, text, text, text, text, bigint, jsonb, text) to service_role;
grant execute on function public.transition_content_post(uuid, text, text, bigint, text) to service_role;
grant execute on function public.schedule_content_post(uuid, timestamptz, bigint, text, integer) to service_role;
grant execute on function public.claim_due_jobs(text, integer) to service_role;
grant execute on function public.start_publication_attempt(uuid, text, text) to service_role;
grant execute on function public.finish_publication_attempt(uuid, text, bigint[], text, text, timestamptz) to service_role;
grant execute on function public.reconcile_expired_publish_jobs(integer) to service_role;
grant execute on function public.resolve_publication_reconciliation(uuid, text, bigint) to service_role;
grant execute on function public.marketing_analytics_report(timestamptz, timestamptz) to service_role;
