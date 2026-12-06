-- Trigger the protected, single-run Vercel worker from Supabase Cron.
-- Add the Vercel URL and CRON_SECRET to Supabase Vault before relying on this job.

create extension if not exists pg_cron with schema pg_catalog;
create extension if not exists pg_net with schema extensions;

create or replace function public.invoke_vercel_scheduled_runtime()
returns bigint
language plpgsql
security definer
set search_path = pg_catalog, public, vault, net, extensions
as $$
declare
    app_url text;
    worker_secret text;
    request_id bigint;
begin
    select decrypted_secret into app_url
      from vault.decrypted_secrets
     where name = 'vercel_app_url'
     limit 1;

    select decrypted_secret into worker_secret
      from vault.decrypted_secrets
     where name = 'vercel_cron_secret'
     limit 1;

    -- Let the owner add the Vault values after applying this migration.
    if coalesce(trim(app_url), '') = '' or coalesce(trim(worker_secret), '') = '' then
        return null;
    end if;

    select net.http_get(
        url := rtrim(trim(app_url), '/') || '/api/cron/run',
        headers := jsonb_build_object(
            'Authorization', 'Bearer ' || worker_secret,
            'Accept', 'application/json'
        ),
        timeout_milliseconds := 10000
    ) into request_id;

    return request_id;
end;
$$;

revoke all on function public.invoke_vercel_scheduled_runtime() from public, anon, authenticated;
grant execute on function public.invoke_vercel_scheduled_runtime() to postgres;

do $$
declare
    existing_job record;
begin
    for existing_job in
        select jobid from cron.job where jobname = 'vercel-scheduled-runtime'
    loop
        perform cron.unschedule(existing_job.jobid);
    end loop;

    perform cron.schedule(
        'vercel-scheduled-runtime',
        '* * * * *',
        'select public.invoke_vercel_scheduled_runtime();'
    );
end;
$$;
