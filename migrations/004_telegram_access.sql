create table if not exists public.required_telegram_channels (
    id uuid primary key default gen_random_uuid(),
    telegram_chat_id text not null unique,
    title text not null,
    invite_url text not null,
    is_active boolean not null default true,
    created_by bigint,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (char_length(telegram_chat_id) between 2 and 128),
    check (char_length(title) between 1 and 120),
    check (invite_url ~ '^https://(t\.me|telegram\.me)/')
);

create table if not exists public.pending_telegram_starts (
    telegram_user_id bigint primary key check (telegram_user_id > 0),
    start_parameter text not null check (char_length(start_parameter) between 1 and 128),
    updated_at timestamptz not null default now()
);

alter table public.required_telegram_channels enable row level security;
alter table public.pending_telegram_starts enable row level security;
revoke all on public.required_telegram_channels from anon, authenticated;
revoke all on public.pending_telegram_starts from anon, authenticated;
grant all on public.required_telegram_channels to service_role;
grant all on public.pending_telegram_starts to service_role;

create or replace function public.save_pending_telegram_start(
    p_telegram_user_id bigint,
    p_start_parameter text
) returns void language plpgsql security definer set search_path = public as $$
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'invalid_telegram_user_id';
    end if;
    if p_start_parameter is null or p_start_parameter = '' or char_length(p_start_parameter) > 128 then
        raise exception 'invalid_start_parameter';
    end if;
    insert into pending_telegram_starts(telegram_user_id, start_parameter, updated_at)
    values (p_telegram_user_id, p_start_parameter, now())
    on conflict (telegram_user_id) do update
    set start_parameter = excluded.start_parameter, updated_at = now();
end;
$$;

create or replace function public.consume_pending_telegram_start(
    p_telegram_user_id bigint
) returns table(start_parameter text) language plpgsql security definer set search_path = public as $$
begin
    return query
    delete from pending_telegram_starts pending
    where pending.telegram_user_id = p_telegram_user_id
    returning pending.start_parameter;
end;
$$;

revoke all on function public.save_pending_telegram_start(bigint,text) from public, anon, authenticated;
revoke all on function public.consume_pending_telegram_start(bigint) from public, anon, authenticated;
grant execute on function public.save_pending_telegram_start(bigint,text) to service_role;
grant execute on function public.consume_pending_telegram_start(bigint) to service_role;
