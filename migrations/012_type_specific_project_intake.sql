-- Enforce each academic project type's required intake items in the database.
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
       and case
           when p.service_type='RESEARCH_PROPOSAL' then
               nullif(trim(p.project_title),'') is not null
               and nullif(trim(p.academic_level),'') is not null
               and p.deadline is not null
               and (nullif(trim(p.instructions),'') is not null or exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='CUSTOMER_INSTRUCTIONS'
               ))
           when p.service_type='RESEARCH_PAPER' then
               nullif(trim(p.academic_level),'') is not null
               and p.deadline is not null
               and exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='SUPPORTING_MATERIALS'
               )
               and exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='RESEARCH_DATA'
               )
               and (nullif(trim(p.instructions),'') is not null or exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='CUSTOMER_INSTRUCTIONS'
               ))
           else
               exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='SUPPORTING_MATERIALS'
               )
               and (nullif(trim(p.instructions),'') is not null or exists (
                   select 1 from public.academic_project_files f
                    where f.project_id=p.id and f.category='CUSTOMER_INSTRUCTIONS'
               ))
       end
    returning p.* into x;

    if not found then
        return;
    end if;

    insert into public.academic_project_events(project_id,actor_telegram_user_id,event_type,details)
    values(x.id,p_telegram_user_id,'SUBMITTED',jsonb_build_object('status',x.status));
    return next x;
end;
$$;

revoke all on function public.academic_project_submit(uuid,bigint) from public,anon,authenticated;
grant execute on function public.academic_project_submit(uuid,bigint) to service_role;
