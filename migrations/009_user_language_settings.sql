-- Persist each Telegram user's language selection.

alter table public.crm_customers
    add column if not exists language_code text not null default 'en';

do $$
begin
    if not exists (
        select 1 from pg_constraint
         where conname = 'crm_customers_language_code_check'
           and conrelid = 'public.crm_customers'::regclass
    ) then
        alter table public.crm_customers
            add constraint crm_customers_language_code_check
            check (language_code in ('en','am'));
    end if;
end;
$$;

create or replace function public.crm_get_language(p_telegram_user_id bigint)
returns text
language sql
security definer
set search_path = public, pg_temp
as $$
    select coalesce(language_code, 'en')
      from public.crm_customers
     where telegram_user_id = p_telegram_user_id
     limit 1
$$;

create or replace function public.crm_set_language(p_telegram_user_id bigint, p_language_code text)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    if p_language_code not in ('en','am') then
        raise exception 'unsupported_language';
    end if;

    update public.crm_customers
       set language_code = p_language_code,
           last_interaction_at = now(),
           updated_at = now()
     where telegram_user_id = p_telegram_user_id;
    return found;
end;
$$;

revoke all on function public.crm_get_language(bigint) from public, anon, authenticated;
grant execute on function public.crm_get_language(bigint) to service_role;
revoke all on function public.crm_set_language(bigint, text) from public, anon, authenticated;
grant execute on function public.crm_set_language(bigint, text) to service_role;
