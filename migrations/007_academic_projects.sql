-- Academic project intake, files and lifecycle. Additive migration.
create table if not exists public.academic_projects (
    id uuid primary key default gen_random_uuid(),
    project_code text not null unique,
    customer_id uuid not null references public.crm_customers(id) on delete restrict,
    telegram_user_id bigint not null check (telegram_user_id > 0),
    service_type text not null check (service_type in (
        'ASSIGNMENT','RESEARCH_PROPOSAL','RESEARCH_PAPER','LAB_REPORT','LITERATURE_REVIEW',
        'THESIS_DISSERTATION','CASE_STUDY','PROJECT_REPORT','OTHER'
    )),
    project_title text check (project_title is null or char_length(project_title) <= 200),
    course_subject text check (course_subject is null or char_length(course_subject) <= 160),
    university text check (university is null or char_length(university) <= 160),
    department text check (department is null or char_length(department) <= 160),
    academic_level text check (academic_level is null or char_length(academic_level) <= 100),
    instructions text check (instructions is null or char_length(instructions) <= 4000),
    pages_word_count text check (pages_word_count is null or char_length(pages_word_count) <= 80),
    referencing_style text check (referencing_style is null or char_length(referencing_style) <= 80),
    deadline date,
    additional_notes text check (additional_notes is null or char_length(additional_notes) <= 2000),
    status text not null default 'DRAFT' check (status in (
        'DRAFT','SUBMITTED','UNDER_REVIEW','QUOTED','AWAITING_PAYMENT','PAID','ASSIGNED',
        'IN_PROGRESS','QUALITY_CONTROL','READY_FOR_DELIVERY','DELIVERY_RECONCILIATION','DELIVERED','REVISION_REQUESTED',
        'COMPLETED','CANCELLED'
    )),
    quoted_amount numeric(12,2) check (quoted_amount is null or quoted_amount > 0),
    quote_currency text not null default 'ETB' check (char_length(quote_currency) = 3),
    progress_percent smallint not null default 0 check (progress_percent between 0 and 100),
    assigned_staff_telegram_user_id bigint check (assigned_staff_telegram_user_id is null or assigned_staff_telegram_user_id > 0),
    submitted_at timestamptz,
    delivered_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check ((status = 'DRAFT' and submitted_at is null) or status <> 'DRAFT'),
    check ((status in ('DELIVERED','COMPLETED') and delivered_at is not null) or status not in ('DELIVERED','COMPLETED'))
);

create index if not exists academic_projects_customer_idx on public.academic_projects(telegram_user_id, created_at desc);
create index if not exists academic_projects_status_idx on public.academic_projects(status, updated_at desc);
create index if not exists academic_projects_staff_idx on public.academic_projects(assigned_staff_telegram_user_id, status, updated_at desc)
    where assigned_staff_telegram_user_id is not null;

create table if not exists public.academic_project_files (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null references public.academic_projects(id) on delete restrict,
    category text not null check (category in (
        'CUSTOMER_INSTRUCTIONS','SUPPORTING_MATERIALS','RESEARCH_DATA',
        'WORKING_DOCUMENTS','FINAL_DELIVERABLES','REVISION_DOCUMENTS'
    )),
    uploaded_by_telegram_user_id bigint not null check (uploaded_by_telegram_user_id > 0),
    uploader_role text not null check (uploader_role in ('CUSTOMER','STAFF','ADMIN')),
    file_name text not null check (char_length(file_name) between 1 and 255),
    mime_type text,
    file_size_bytes bigint check (file_size_bytes is null or file_size_bytes >= 0),
    telegram_file_id text not null,
    telegram_file_unique_id text,
    telegram_media_type text not null check (telegram_media_type in ('PHOTO','DOCUMENT')),
    source_chat_id bigint not null,
    source_message_id bigint not null,
    storage_channel_id bigint,
    storage_message_id bigint,
    sent_to_customer_at timestamptz,
    created_at timestamptz not null default now()
);
create index if not exists academic_project_files_project_idx on public.academic_project_files(project_id, category, created_at);
create index if not exists academic_project_files_storage_idx on public.academic_project_files(storage_channel_id, storage_message_id)
    where storage_channel_id is not null and storage_message_id is not null;

create table if not exists public.academic_project_events (
    id uuid primary key default gen_random_uuid(),
    project_id uuid not null references public.academic_projects(id) on delete restrict,
    actor_telegram_user_id bigint,
    event_type text not null check (char_length(event_type) between 1 and 80),
    details jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);
create index if not exists academic_project_events_project_idx on public.academic_project_events(project_id, created_at desc);

create or replace function public.academic_project_submit(p_project uuid, p_telegram_user_id bigint)
returns setof public.academic_projects
language plpgsql security definer set search_path=public,pg_temp as $$
declare x public.academic_projects;
begin
    update public.academic_projects p
       set status='SUBMITTED', submitted_at=now(), updated_at=now()
     where p.id=p_project and p.telegram_user_id=p_telegram_user_id and p.status='DRAFT'
       and nullif(trim(p.project_title),'') is not null
       and (nullif(trim(p.instructions),'') is not null or exists (
           select 1 from public.academic_project_files f
            where f.project_id=p.id and f.category='CUSTOMER_INSTRUCTIONS'
       ))
    returning p.* into x;
    if not found then return; end if;
    insert into public.academic_project_events(project_id,actor_telegram_user_id,event_type,details)
    values(x.id,p_telegram_user_id,'SUBMITTED',jsonb_build_object('status',x.status));
    return next x;
end;
$$;

alter table public.academic_projects enable row level security;
alter table public.academic_project_files enable row level security;
alter table public.academic_project_events enable row level security;
drop policy if exists service_role_all on public.academic_projects;
create policy service_role_all on public.academic_projects for all to service_role using (true) with check (true);
drop policy if exists service_role_all on public.academic_project_files;
create policy service_role_all on public.academic_project_files for all to service_role using (true) with check (true);
drop policy if exists service_role_all on public.academic_project_events;
create policy service_role_all on public.academic_project_events for all to service_role using (true) with check (true);
grant select,insert,update,delete on public.academic_projects,public.academic_project_files,public.academic_project_events to service_role;
revoke all on public.academic_projects,public.academic_project_files,public.academic_project_events from public,anon,authenticated;
revoke all on function public.academic_project_submit(uuid,bigint) from public,anon,authenticated;
grant execute on function public.academic_project_submit(uuid,bigint) to service_role;
