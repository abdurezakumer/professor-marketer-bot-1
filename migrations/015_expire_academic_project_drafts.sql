-- Remove abandoned academic project drafts after seven days of inactivity.
-- Metadata and linked Telegram file references are deleted; storage-channel messages
-- are outside PostgreSQL and cannot be removed by this database job.

create extension if not exists pg_cron with schema pg_catalog;

create or replace function public.expire_academic_project_drafts()
returns integer
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    expired_ids uuid[];
    deleted_count integer := 0;
begin
    select coalesce(array_agg(stale.id), '{}'::uuid[])
      into expired_ids
      from (
          select p.id
            from public.academic_projects p
           where p.status = 'DRAFT'
             and greatest(
                 coalesce(p.updated_at, p.created_at),
                 coalesce((select max(e.created_at)
                             from public.academic_project_events e
                            where e.project_id = p.id), p.created_at),
                 coalesce((select max(f.created_at)
                             from public.academic_project_files f
                            where f.project_id = p.id), p.created_at)
             ) < now() - interval '7 days'
             -- Never delete a project that has a financial ledger reference.
             and not exists (
                 select 1
                   from public.system_coin_ledger l
                  where l.academic_project_id = p.id
             )
           order by p.created_at
           limit 200
           for update of p skip locked
      ) stale;

    if cardinality(expired_ids) = 0 then
        return 0;
    end if;

    delete from public.academic_project_staff_offers
     where project_id = any(expired_ids);
    delete from public.academic_project_events
     where project_id = any(expired_ids);
    delete from public.academic_project_files
     where project_id = any(expired_ids);
    delete from public.academic_projects
     where id = any(expired_ids)
       and status = 'DRAFT';

    get diagnostics deleted_count = row_count;
    return deleted_count;
end;
$$;

revoke all on function public.expire_academic_project_drafts() from public, anon, authenticated;
grant execute on function public.expire_academic_project_drafts() to postgres;

do $$
declare
    existing_job record;
begin
    for existing_job in
        select jobid from cron.job where jobname = 'expire-academic-project-drafts'
    loop
        perform cron.unschedule(existing_job.jobid);
    end loop;

    perform cron.schedule(
        'expire-academic-project-drafts',
        '0 * * * *',
        'select public.expire_academic_project_drafts();'
    );
end;
$$;
