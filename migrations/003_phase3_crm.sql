-- Phase 3 CRM. Additive; operational orders are not proof of payment.
create table if not exists public.crm_customers(
 id uuid primary key default gen_random_uuid(),telegram_user_id bigint not null unique check(telegram_user_id>0),
 telegram_username text,display_name text not null default 'Telegram customer',
 lifecycle_status text not null default 'NEW_LEAD' check(lifecycle_status in('NEW_LEAD','ACTIVE_LEAD','FIRST_ORDER','ACTIVE_CUSTOMER','COMPLETED_CUSTOMER','REPEAT_CUSTOMER','INACTIVE_CUSTOMER','DO_NOT_CONTACT')),
 first_interaction_at timestamptz not null default now(),last_interaction_at timestamptz not null default now(),
 submitted_order_count int not null default 0 check(submitted_order_count>=0),completed_order_count int not null default 0 check(completed_order_count>=0),
 last_order_at timestamptz,last_delivery_at timestamptz,last_follow_up_at timestamptz,
 feedback_status text not null default 'NONE' check(feedback_status in('NONE','PENDING','RESPONDED','DECLINED','COMPLAINT_OPEN')),
 acquisition_source text not null default 'TELEGRAM' check(acquisition_source in('TELEGRAM','REFERRAL','CAMPAIGN','UNKNOWN')),
 referral_campaign_id uuid references public.referral_campaigns(id) on delete set null,
 acquisition_content_post_id uuid references public.content_posts(id) on delete set null,referred_by_telegram_user_id bigint,
 admin_notes text,bot_blocked_at timestamptz,created_at timestamptz not null default now(),updated_at timestamptz not null default now()
);
create index if not exists crm_customer_lifecycle_idx on public.crm_customers(lifecycle_status,last_interaction_at desc);
create index if not exists crm_customer_referral_idx on public.crm_customers(referral_campaign_id,created_at desc);
create index if not exists crm_customer_content_post_idx on public.crm_customers(acquisition_content_post_id,created_at desc) where acquisition_content_post_id is not null;

create table if not exists public.crm_orders(
 id uuid primary key default gen_random_uuid(),customer_id uuid not null references public.crm_customers(id) on delete restrict,
 service_category text not null check(char_length(service_category) between 1 and 100),description text not null default '' check(char_length(description)<=2000),
 status text not null default 'SUBMITTED' check(status in('SUBMITTED','RECEIVED_BY_ADMIN','IN_PROGRESS','WAITING_FOR_CUSTOMER','READY_FOR_DELIVERY','DELIVERED','CANCELLED')),
 submitted_at timestamptz not null default now(),delivered_at timestamptz,delivered_by bigint,created_by bigint not null,updated_at timestamptz not null default now(),
 check((status='DELIVERED')=(delivered_at is not null))
);
create index if not exists crm_order_customer_idx on public.crm_orders(customer_id,submitted_at desc);
create index if not exists crm_order_status_idx on public.crm_orders(status,submitted_at desc);
create index if not exists crm_order_service_idx on public.crm_orders(service_category,submitted_at desc);

create table if not exists public.crm_followup_settings(
 follow_up_type text primary key check(follow_up_type in('DELIVERY_CONFIRMATION','SATISFACTION','ACADEMIC_OUTCOME','FEEDBACK_REMINDER','RETENTION')),
 enabled boolean not null default true,delay_seconds int not null check(delay_seconds between 0 and 31536000),
 message_template text not null,updated_at timestamptz not null default now(),updated_by bigint
);
insert into public.crm_followup_settings(follow_up_type,enabled,delay_seconds,message_template) values
('DELIVERY_CONFIRMATION',true,0,'Your order has been marked delivered. Please confirm that you received the files and can open them.'),
('SATISFACTION',true,86400,'How satisfied are you with the service you received?'),
('ACADEMIC_OUTCOME',true,259200,'Have you received a grade or feedback from your instructor? Sharing a result is optional.'),
('FEEDBACK_REMINDER',true,604800,'A gentle reminder: share feedback if you wish. You can dismiss future feedback reminders.'),
('RETENTION',true,2592000,'We are available if you need help with another service. Active referral campaigns are available with /referrals.')
on conflict(follow_up_type) do nothing;
create table if not exists public.crm_followup_controls(
 singleton boolean primary key default true check(singleton),paused boolean not null default false,timezone text not null default 'Africa/Addis_Ababa',
 allowed_start_hour smallint not null default 8 check(allowed_start_hour between 0 and 23),allowed_end_hour smallint not null default 21 check(allowed_end_hour between 0 and 23),
 max_daily_messages int not null default 200 check(max_daily_messages between 1 and 10000),maximum_attempts smallint not null default 5 check(maximum_attempts between 1 and 20),
 updated_at timestamptz not null default now(),updated_by bigint,check(allowed_end_hour<>allowed_start_hour)
);
insert into public.crm_followup_controls(singleton) values(true) on conflict do nothing;

create table if not exists public.crm_followup_jobs(
 id uuid primary key default gen_random_uuid(),customer_id uuid not null references public.crm_customers(id) on delete restrict,
 order_id uuid references public.crm_orders(id) on delete restrict,follow_up_type text not null references public.crm_followup_settings(follow_up_type),
 message_class text not null check(message_class in('TRANSACTIONAL','FEEDBACK','MARKETING')),message_text text not null,scheduled_at timestamptz not null,
 status text not null default 'SCHEDULED' check(status in('SCHEDULED','PROCESSING','SENT','FAILED','SKIPPED','CANCELLED','RECONCILIATION')),
 attempt_count smallint not null default 0 check(attempt_count>=0),next_attempt_at timestamptz,lease_until timestamptz,last_attempt_at timestamptz,
 sent_at timestamptz,telegram_message_id bigint,cancelled_at timestamptz,failure_reason text,idempotency_key text not null unique,
 action_received_at timestamptz,created_at timestamptz not null default now(),updated_at timestamptz not null default now()
);
create index if not exists crm_followup_due_idx on public.crm_followup_jobs(status,scheduled_at,next_attempt_at) where status in('SCHEDULED','PROCESSING');
create index if not exists crm_followup_customer_idx on public.crm_followup_jobs(customer_id,created_at desc);

create table if not exists public.crm_customer_feedback(
 id uuid primary key default gen_random_uuid(),customer_id uuid not null references public.crm_customers(id) on delete restrict,
 order_id uuid not null references public.crm_orders(id) on delete restrict,followup_job_id uuid references public.crm_followup_jobs(id) on delete restrict,
 feedback_type text not null check(feedback_type in('SATISFACTION','DELIVERY_CONFIRMATION','GENERAL')),rating smallint check(rating between 1 and 5),
 response_text text check(response_text is null or char_length(response_text)<=2000),status text not null default 'SUBMITTED' check(status in('SUBMITTED','SKIPPED')),
 created_at timestamptz not null default now(),updated_at timestamptz not null default now(),unique(order_id,feedback_type)
);
create table if not exists public.crm_academic_outcomes(
 id uuid primary key default gen_random_uuid(),customer_id uuid not null references public.crm_customers(id) on delete restrict,
 order_id uuid not null references public.crm_orders(id) on delete restrict,followup_job_id uuid not null unique references public.crm_followup_jobs(id) on delete restrict,
 outcome_status text not null check(outcome_status in('RECEIVED','NOT_YET','DECLINED')),grade_value text check(grade_value is null or char_length(grade_value)<=100),
 grade_format text check(grade_format is null or grade_format in('NUMERIC','PERCENTAGE','LETTER','GPA','OTHER')),
 grade_scale text check(grade_scale is null or char_length(grade_scale)<=100),
 reported_instructor_feedback text check(reported_instructor_feedback is null or char_length(reported_instructor_feedback)<=2000),
 result_received_at timestamptz,created_at timestamptz not null default now(),updated_at timestamptz not null default now(),
 check((grade_value is null)=(grade_format is null))
);
create index if not exists crm_outcome_grade_idx on public.crm_academic_outcomes(grade_format,outcome_status);
create table if not exists public.crm_customer_complaints(
 id uuid primary key default gen_random_uuid(),customer_id uuid not null references public.crm_customers(id) on delete restrict,
 order_id uuid references public.crm_orders(id) on delete restrict,followup_job_id uuid unique references public.crm_followup_jobs(id) on delete restrict,
 description text not null check(char_length(description) between 2 and 2000),status text not null default 'OPEN' check(status in('OPEN','UNDER_REVIEW','RESOLVED','CLOSED')),
 assigned_admin_id bigint,resolution_notes text check(resolution_notes is null or char_length(resolution_notes)<=2000),resolved_at timestamptz,
 created_at timestamptz not null default now(),updated_at timestamptz not null default now()
);
create index if not exists crm_complaint_status_idx on public.crm_customer_complaints(status,created_at desc);
create table if not exists public.crm_contact_preferences(
 customer_id uuid primary key references public.crm_customers(id) on delete restrict,transactional_messages_enabled boolean not null default true,
 marketing_messages_enabled boolean not null default false,feedback_requests_enabled boolean not null default true,updated_at timestamptz not null default now()
);
create table if not exists public.crm_admin_audit_logs(
 id uuid primary key default gen_random_uuid(),admin_telegram_user_id bigint not null,action text not null,entity_type text not null,
 entity_id uuid,details jsonb not null default '{}'::jsonb,created_at timestamptz not null default now()
);

create or replace function public.crm_refresh_customer(p_customer uuid) returns void
language plpgsql security definer set search_path=public,pg_temp as $$
declare n int; d int; last_o timestamptz; last_d timestamptz; active boolean;
begin
 select count(*)::int,count(*) filter(where status='DELIVERED')::int,max(submitted_at),max(delivered_at),bool_or(status not in('DELIVERED','CANCELLED'))
 into n,d,last_o,last_d,active from crm_orders where customer_id=p_customer;
 update crm_customers set submitted_order_count=coalesce(n,0),completed_order_count=coalesce(d,0),last_order_at=last_o,last_delivery_at=last_d,
 lifecycle_status=case when lifecycle_status='DO_NOT_CONTACT' then lifecycle_status when coalesce(d,0)>=2 then 'REPEAT_CUSTOMER'
 when coalesce(d,0)=1 then 'COMPLETED_CUSTOMER' when coalesce(active,false) and coalesce(n,0)=1 then 'FIRST_ORDER'
 when coalesce(active,false) then 'ACTIVE_CUSTOMER' when coalesce(n,0)=0 and last_interaction_at<now()-interval '90 days' then 'INACTIVE_CUSTOMER'
 when coalesce(n,0)=0 then 'ACTIVE_LEAD' else 'ACTIVE_LEAD' end,updated_at=now() where id=p_customer;
end; $$;

create or replace function public.crm_capture_customer(p_telegram_user_id bigint,p_username text,p_display_name text,p_start_parameter text)
returns setof public.crm_customers language plpgsql security definer set search_path=public,pg_temp as $$
declare camp uuid; referrer bigint; source text; post_id uuid;
begin
 if p_telegram_user_id is null or p_telegram_user_id<=0 then raise exception 'invalid Telegram user'; end if;
 if left(coalesce(p_start_parameter,''),5)='post_' then
  begin post_id:=substring(p_start_parameter from 6)::uuid; exception when invalid_text_representation then post_id:=null; end;
  if post_id is not null and not exists(select 1 from content_posts where id=post_id) then post_id:=null; end if;
 end if;
 select a.campaign_id,r.telegram_user_id into camp,referrer from referral_attributions a join referral_participants r on r.id=a.participant_id
 where a.referred_telegram_user_id=p_telegram_user_id and a.attribution_status in('ATTRIBUTED','QUALIFIED') order by a.attributed_at limit 1;
 source:=case when camp is not null then 'REFERRAL' when post_id is not null then 'CAMPAIGN' else 'TELEGRAM' end;
 return query insert into crm_customers(telegram_user_id,telegram_username,display_name,acquisition_source,referral_campaign_id,acquisition_content_post_id,referred_by_telegram_user_id)
 values(p_telegram_user_id,nullif(left(coalesce(p_username,''),64),''),left(coalesce(nullif(p_display_name,''),'Telegram customer'),160),source,camp,post_id,referrer)
 on conflict(telegram_user_id) do update set telegram_username=coalesce(excluded.telegram_username,crm_customers.telegram_username),
 display_name=case when excluded.display_name<>'Telegram customer' then excluded.display_name else crm_customers.display_name end,
 last_interaction_at=now(),updated_at=now(),
 lifecycle_status=case when crm_customers.lifecycle_status='NEW_LEAD' then 'ACTIVE_LEAD'
   when crm_customers.lifecycle_status<>'INACTIVE_CUSTOMER' then crm_customers.lifecycle_status
   when crm_customers.completed_order_count>=2 then 'REPEAT_CUSTOMER' when crm_customers.completed_order_count=1 then 'COMPLETED_CUSTOMER'
   when crm_customers.submitted_order_count>0 then 'ACTIVE_CUSTOMER' else 'ACTIVE_LEAD' end,bot_blocked_at=null,
 referral_campaign_id=coalesce(crm_customers.referral_campaign_id,excluded.referral_campaign_id),
 acquisition_content_post_id=coalesce(crm_customers.acquisition_content_post_id,excluded.acquisition_content_post_id),
 referred_by_telegram_user_id=coalesce(crm_customers.referred_by_telegram_user_id,excluded.referred_by_telegram_user_id) returning *;
 insert into crm_contact_preferences(customer_id) select id from crm_customers where telegram_user_id=p_telegram_user_id on conflict do nothing;
end; $$;
create or replace function public.crm_refresh_inactive_customers() returns integer
language plpgsql security definer set search_path=public,pg_temp as $$
declare n integer;
begin
 update crm_customers c set lifecycle_status='INACTIVE_CUSTOMER',updated_at=now()
 where c.lifecycle_status not in('DO_NOT_CONTACT','INACTIVE_CUSTOMER')
 and coalesce(c.last_order_at,c.last_interaction_at)<now()-interval '90 days'
 and not exists(select 1 from crm_orders o where o.customer_id=c.id and o.status not in('DELIVERED','CANCELLED'));
 get diagnostics n=row_count;return n;
end; $$;
create or replace function public.crm_set_preference(p_telegram_user_id bigint,p_preference text,p_enabled boolean)
returns boolean language plpgsql security definer set search_path=public,pg_temp as $$
declare cid uuid;
begin
 select id into cid from crm_customers where telegram_user_id=p_telegram_user_id;if cid is null then return false;end if;
 insert into crm_contact_preferences(customer_id) values(cid) on conflict do nothing;
 update crm_customers set last_interaction_at=now(),updated_at=now(),
 lifecycle_status=case when lifecycle_status='NEW_LEAD' then 'ACTIVE_LEAD'
   when lifecycle_status='INACTIVE_CUSTOMER' and completed_order_count>=2 then 'REPEAT_CUSTOMER'
   when lifecycle_status='INACTIVE_CUSTOMER' and completed_order_count=1 then 'COMPLETED_CUSTOMER'
   when lifecycle_status='INACTIVE_CUSTOMER' and submitted_order_count>0 then 'ACTIVE_CUSTOMER'
   when lifecycle_status='INACTIVE_CUSTOMER' then 'ACTIVE_LEAD' else lifecycle_status end where id=cid;
 if p_preference='MARKETING' then update crm_contact_preferences set marketing_messages_enabled=p_enabled,updated_at=now() where customer_id=cid;
 elsif p_preference='FEEDBACK' then update crm_contact_preferences set feedback_requests_enabled=p_enabled,updated_at=now() where customer_id=cid;
 else return false;end if;
 if not p_enabled then update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now()
 where customer_id=cid and status='SCHEDULED' and ((p_preference='MARKETING' and message_class='MARKETING') or (p_preference='FEEDBACK' and message_class='FEEDBACK'));end if;
 return true;
end; $$;
create or replace function public.crm_admin_set_exclusion(p_customer uuid,p_excluded boolean,p_admin bigint)
returns boolean language plpgsql security definer set search_path=public,pg_temp as $$
begin
 update crm_customers set lifecycle_status=case when p_excluded then 'DO_NOT_CONTACT'
   when completed_order_count>=2 then 'REPEAT_CUSTOMER' when completed_order_count=1 then 'COMPLETED_CUSTOMER'
   when submitted_order_count>0 then 'ACTIVE_CUSTOMER' else 'ACTIVE_LEAD' end,updated_at=now()
 where id=p_customer;
 if not found then return false;end if;
 if p_excluded then
  update crm_contact_preferences set marketing_messages_enabled=false,feedback_requests_enabled=false,updated_at=now() where customer_id=p_customer;
  update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now()
   where customer_id=p_customer and message_class in('MARKETING','FEEDBACK') and status='SCHEDULED';
 end if;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,entity_id,details)
 values(p_admin,'optional_contact_exclusion_changed','crm_customer',p_customer,jsonb_build_object('excluded',p_excluded));
 return true;
end; $$;
create or replace function public.crm_get_preferences(p_telegram_user_id bigint) returns jsonb
language sql security definer set search_path=public,pg_temp as $$
 select jsonb_build_object('transactional_messages_enabled',coalesce(p.transactional_messages_enabled,true),
 'marketing_messages_enabled',coalesce(p.marketing_messages_enabled,false),'feedback_requests_enabled',coalesce(p.feedback_requests_enabled,true))
 from crm_customers c left join crm_contact_preferences p on p.customer_id=c.id where c.telegram_user_id=p_telegram_user_id
$$;
create or replace function public.crm_validate_followup_action(p_telegram_user_id bigint,p_job uuid,p_types text[])
returns boolean language sql security definer set search_path=public,pg_temp as $$
 select exists(select 1 from crm_customers c join crm_followup_jobs j on j.customer_id=c.id
  where c.telegram_user_id=p_telegram_user_id and j.id=p_job and j.status='SENT' and j.follow_up_type=any(p_types))
$$;

create or replace function public.crm_create_order(p_telegram_user_id bigint,p_service_category text,p_description text,p_admin bigint)
returns setof public.crm_orders language plpgsql security definer set search_path=public,pg_temp as $$
declare cid uuid; x crm_orders;
begin
 select id into cid from crm_customers where telegram_user_id=p_telegram_user_id;if cid is null then raise exception 'customer not found; ask them to start the bot first';end if;
 insert into crm_orders(customer_id,service_category,description,created_by) values(cid,left(trim(p_service_category),100),left(coalesce(p_description,''),2000),p_admin) returning * into x;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,entity_id,details) values(p_admin,'order_created','crm_order',x.id,jsonb_build_object('status',x.status,'service_category',x.service_category));
 update crm_customers set last_interaction_at=now() where id=cid;perform crm_refresh_customer(cid);return next x;
end; $$;
create or replace function public.crm_update_order_status(p_order_id uuid,p_new_status text,p_admin bigint)
returns setof public.crm_orders language plpgsql security definer set search_path=public,pg_temp as $$
declare x crm_orders; old_status text; s crm_followup_settings; due timestamptz; cls text;
begin
 select * into x from crm_orders where id=p_order_id for update;if not found then return;end if;old_status:=x.status;
 if p_new_status not in('RECEIVED_BY_ADMIN','IN_PROGRESS','WAITING_FOR_CUSTOMER','READY_FOR_DELIVERY','DELIVERED','CANCELLED') then raise exception 'invalid status';end if;
 if old_status=p_new_status then return next x;return;end if;
 if (old_status,p_new_status) not in (('SUBMITTED','RECEIVED_BY_ADMIN'),('SUBMITTED','CANCELLED'),('RECEIVED_BY_ADMIN','IN_PROGRESS'),
 ('RECEIVED_BY_ADMIN','WAITING_FOR_CUSTOMER'),('RECEIVED_BY_ADMIN','CANCELLED'),('IN_PROGRESS','WAITING_FOR_CUSTOMER'),('IN_PROGRESS','READY_FOR_DELIVERY'),
 ('IN_PROGRESS','CANCELLED'),('WAITING_FOR_CUSTOMER','IN_PROGRESS'),('WAITING_FOR_CUSTOMER','READY_FOR_DELIVERY'),('WAITING_FOR_CUSTOMER','CANCELLED'),
 ('READY_FOR_DELIVERY','DELIVERED'),('READY_FOR_DELIVERY','IN_PROGRESS'),('READY_FOR_DELIVERY','CANCELLED')) then raise exception 'invalid order status transition';end if;
 update crm_orders set status=p_new_status,delivered_at=case when p_new_status='DELIVERED' then now() else null end,
 delivered_by=case when p_new_status='DELIVERED' then p_admin else null end,updated_at=now() where id=p_order_id returning * into x;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,entity_id,details) values(p_admin,'order_status_changed','crm_order',p_order_id,jsonb_build_object('from',old_status,'to',p_new_status));
 if p_new_status='CANCELLED' then update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now() where order_id=p_order_id and status='SCHEDULED';
 elsif p_new_status='DELIVERED' then
  update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now() where customer_id=x.customer_id and follow_up_type='RETENTION' and status='SCHEDULED';
  for s in select * from crm_followup_settings where enabled loop
   if s.follow_up_type='DELIVERY_CONFIRMATION' then due=now();cls='TRANSACTIONAL';
   elsif s.follow_up_type in('SATISFACTION','ACADEMIC_OUTCOME','FEEDBACK_REMINDER') then due=now()+make_interval(secs=>s.delay_seconds);cls='FEEDBACK';
   else due=now()+make_interval(secs=>s.delay_seconds);cls='MARKETING';end if;
   insert into crm_followup_jobs(customer_id,order_id,follow_up_type,message_class,message_text,scheduled_at,idempotency_key)
   values(x.customer_id,p_order_id,s.follow_up_type,cls,s.message_template,due,p_order_id::text||':'||s.follow_up_type) on conflict(idempotency_key) do nothing;
  end loop;
  update crm_customers set feedback_status='PENDING' where id=x.customer_id;
 end if;
 perform crm_refresh_customer(x.customer_id);return next x;
end; $$;

create or replace function public.crm_claim_followups(p_worker text,p_limit integer default 10)
returns setof jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare x record; ctl crm_followup_controls; sent_count int; batch int;
begin
 select * into ctl from crm_followup_controls where singleton=true;if coalesce(ctl.paused,true) then return;end if;
 select count(*) into sent_count from crm_followup_jobs where status='SENT' and (sent_at at time zone ctl.timezone)::date=(now() at time zone ctl.timezone)::date;
 batch:=least(greatest(1,least(coalesce(p_limit,10),100)),greatest(0,ctl.max_daily_messages-sent_count));if batch<=0 then return;end if;
 -- A worker can die after Telegram accepted a request but before it recorded the response.
 -- An expired lease is therefore ambiguous and must be reconciled, never blindly resent.
 update crm_followup_jobs set status='RECONCILIATION',failure_reason='Worker lease expired; Telegram acceptance is uncertain',updated_at=now()
 where status='PROCESSING' and lease_until<now();
 update crm_followup_jobs set status='SKIPPED',failure_reason='Expired before delivery',updated_at=now()
 where status='SCHEDULED' and scheduled_at<now()-interval '14 days';
 for x in select j.id from crm_followup_jobs j join crm_customers c on c.id=j.customer_id left join crm_contact_preferences p on p.customer_id=c.id
 where j.status='SCHEDULED' and j.scheduled_at<=now() and (j.next_attempt_at is null or j.next_attempt_at<=now())
 and j.attempt_count<ctl.maximum_attempts and c.bot_blocked_at is null
 and ((j.message_class='TRANSACTIONAL' and coalesce(p.transactional_messages_enabled,true)) or (j.message_class='FEEDBACK' and coalesce(p.feedback_requests_enabled,true)) or (j.message_class='MARKETING' and coalesce(p.marketing_messages_enabled,false)))
 and not(j.message_class in('FEEDBACK','MARKETING') and c.lifecycle_status='DO_NOT_CONTACT')
 and not(j.message_class in('FEEDBACK','MARKETING') and exists(select 1 from crm_customer_complaints q where q.customer_id=c.id and q.status in('OPEN','UNDER_REVIEW')))
 and extract(hour from now() at time zone ctl.timezone)>=ctl.allowed_start_hour and extract(hour from now() at time zone ctl.timezone)<ctl.allowed_end_hour
 order by j.scheduled_at for update of j skip locked limit batch loop
  update crm_followup_jobs set status='PROCESSING',attempt_count=attempt_count+1,last_attempt_at=now(),lease_until=now()+interval '2 minutes',updated_at=now() where id=x.id;
  return query select jsonb_build_object('id',j.id,'customer_id',j.customer_id,'telegram_user_id',c.telegram_user_id,'order_id',j.order_id,
  'follow_up_type',j.follow_up_type,'message_class',j.message_class,'message_text',j.message_text,'attempt_count',j.attempt_count,'status',j.status)
  from crm_followup_jobs j join crm_customers c on c.id=j.customer_id where j.id=x.id;
 end loop;
 update crm_followup_jobs j set status='FAILED',failure_reason='Maximum delivery attempts reached',updated_at=now()
 where j.status='SCHEDULED' and j.attempt_count>=ctl.maximum_attempts and j.scheduled_at<=now();
 update crm_followup_jobs j set status='SKIPPED',failure_reason='Customer is ineligible or opted out',updated_at=now()
 from crm_customers c left join crm_contact_preferences p on p.customer_id=c.id where j.customer_id=c.id and j.status='SCHEDULED' and j.scheduled_at<=now()
 and (c.bot_blocked_at is not null or (j.message_class='FEEDBACK' and not coalesce(p.feedback_requests_enabled,true))
 or (j.message_class='TRANSACTIONAL' and not coalesce(p.transactional_messages_enabled,true))
 or (j.message_class='MARKETING' and (not coalesce(p.marketing_messages_enabled,false) or c.lifecycle_status='DO_NOT_CONTACT'))
 or (j.message_class in('FEEDBACK','MARKETING') and exists(select 1 from crm_customer_complaints q where q.customer_id=c.id and q.status in('OPEN','UNDER_REVIEW'))));
end; $$;
create or replace function public.crm_finish_followup(p_job uuid,p_status text,p_reason text default null,p_message_id bigint default null,p_retry_at timestamptz default null)
returns boolean language plpgsql security definer set search_path=public,pg_temp as $$
begin
 if p_status not in('SENT','FAILED','SCHEDULED','RECONCILIATION','SKIPPED') then raise exception 'invalid job result';end if;
 update crm_followup_jobs set status=p_status,sent_at=case when p_status='SENT' then now() else sent_at end,telegram_message_id=coalesce(p_message_id,telegram_message_id),
 failure_reason=left(p_reason,500),next_attempt_at=p_retry_at,lease_until=null,updated_at=now() where id=p_job and status='PROCESSING';
 if not found then return false;end if;
 if p_status='SENT' then update crm_customers set last_follow_up_at=now() where id=(select customer_id from crm_followup_jobs where id=p_job);end if;return true;
end; $$;
create or replace function public.crm_set_bot_blocked(p_telegram_user_id bigint) returns void language plpgsql security definer set search_path=public,pg_temp as $$
begin
 update crm_customers set bot_blocked_at=now() where telegram_user_id=p_telegram_user_id;
 update crm_followup_jobs set status='SKIPPED',failure_reason='Telegram bot access unavailable',updated_at=now()
 where customer_id=(select id from crm_customers where telegram_user_id=p_telegram_user_id) and status='SCHEDULED';
end; $$;

create or replace function public.crm_feedback_action(p_telegram_user_id bigint,p_job uuid,p_action text,p_rating smallint default null,p_text text default null)
returns jsonb language plpgsql security definer set search_path=public,pg_temp as $$
declare c crm_customers;j crm_followup_jobs;o crm_orders; inserted_rows integer;
begin
 select * into c from crm_customers where telegram_user_id=p_telegram_user_id;select * into j from crm_followup_jobs where id=p_job for update;
 if c.id is null or j.id is null or j.customer_id<>c.id or j.status<>'SENT' then raise exception 'feedback request is not available';end if;
 update crm_customers set last_interaction_at=now(),updated_at=now(),lifecycle_status=case when lifecycle_status='INACTIVE_CUSTOMER' and completed_order_count>=2 then 'REPEAT_CUSTOMER' when lifecycle_status='INACTIVE_CUSTOMER' and completed_order_count=1 then 'COMPLETED_CUSTOMER' when lifecycle_status='INACTIVE_CUSTOMER' and submitted_order_count>0 then 'ACTIVE_CUSTOMER' when lifecycle_status in('INACTIVE_CUSTOMER','NEW_LEAD') then 'ACTIVE_LEAD' else lifecycle_status end where id=c.id;
 if j.order_id is not null then select * into o from crm_orders where id=j.order_id;end if;
 if p_action in('RATING_1','RATING_2','RATING_3','RATING_4','RATING_5') then
  if p_rating is null or p_rating not between 1 and 5 or j.follow_up_type not in('SATISFACTION','FEEDBACK_REMINDER') then raise exception 'invalid rating';end if;
  insert into crm_customer_feedback(customer_id,order_id,followup_job_id,feedback_type,rating) values(c.id,o.id,j.id,'SATISFACTION',p_rating) on conflict(order_id,feedback_type) do nothing;
  update crm_customers set feedback_status='RESPONDED' where id=c.id;
  update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now() where order_id=j.order_id and follow_up_type='FEEDBACK_REMINDER' and status='SCHEDULED';
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result','RATING_SAVED');
 elsif p_action='SAVE_FEEDBACK_TEXT' then
  if j.follow_up_type not in('SATISFACTION','FEEDBACK_REMINDER') or coalesce(length(trim(p_text)),0)<2 or length(p_text)>2000 then raise exception 'invalid feedback text';end if;
  update crm_customer_feedback set response_text=trim(p_text),updated_at=now() where customer_id=c.id and order_id=j.order_id and feedback_type='SATISFACTION';
  if not found then raise exception 'submit a rating before adding feedback';end if;
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result','FEEDBACK_SAVED');
 elsif p_action='DELIVERED_OK' then
  if j.follow_up_type<>'DELIVERY_CONFIRMATION' then raise exception 'invalid delivery action';end if;
  insert into crm_customer_feedback(customer_id,order_id,followup_job_id,feedback_type,response_text) values(c.id,o.id,j.id,'DELIVERY_CONFIRMATION','Customer confirmed receipt') on conflict(order_id,feedback_type) do nothing;
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result','DELIVERY_CONFIRMED');
 elsif p_action='SKIP' then
  update crm_customers set feedback_status=case when exists(select 1 from crm_customer_feedback where customer_id=c.id and feedback_type='SATISFACTION') then 'RESPONDED' else 'DECLINED' end where id=c.id;
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result','SKIPPED');
 elsif p_action in('DECLINE_OUTCOME','NOT_YET') then
  if j.follow_up_type<>'ACADEMIC_OUTCOME' then raise exception 'invalid outcome action';end if;
  insert into crm_academic_outcomes(customer_id,order_id,followup_job_id,outcome_status) values(c.id,o.id,j.id,case when p_action='NOT_YET' then 'NOT_YET' else 'DECLINED' end) on conflict(followup_job_id) do nothing;
  if p_action='NOT_YET' then
   insert into crm_followup_jobs(customer_id,order_id,follow_up_type,message_class,message_text,scheduled_at,idempotency_key)
   select c.id,j.order_id,s.follow_up_type,'FEEDBACK',s.message_template,now()+interval '30 days',j.order_id::text||':ACADEMIC_OUTCOME_LATER'
   from crm_followup_settings s where s.follow_up_type='ACADEMIC_OUTCOME' and s.enabled
   on conflict(idempotency_key) do nothing;
  end if;
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result',case when p_action='NOT_YET' then 'NOT_YET' else 'DECLINED' end);
 elsif p_action='REPORT_PROBLEM' then
  if j.follow_up_type not in('DELIVERY_CONFIRMATION','SATISFACTION','FEEDBACK_REMINDER','ACADEMIC_OUTCOME') or coalesce(length(trim(p_text)),0)<2 or length(p_text)>2000 then raise exception 'invalid problem report';end if;
  insert into crm_customer_complaints(customer_id,order_id,followup_job_id,description) values(c.id,o.id,j.id,trim(p_text)) on conflict(followup_job_id) do nothing;
  get diagnostics inserted_rows=row_count;
  update crm_customers set feedback_status='COMPLAINT_OPEN' where id=c.id;
  update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now()
   where customer_id=c.id and message_class in('FEEDBACK','MARKETING') and status='SCHEDULED';
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;
  return jsonb_build_object('result','COMPLAINT_RECORDED','created',inserted_rows>0);
 elsif p_action in('SAVE_NUMERIC','SAVE_PERCENTAGE','SAVE_LETTER','SAVE_GPA','SAVE_OTHER') then
  if j.follow_up_type<>'ACADEMIC_OUTCOME' or coalesce(length(trim(p_text)),0)<1 or length(p_text)>100 then raise exception 'invalid result';end if;
  insert into crm_academic_outcomes(customer_id,order_id,followup_job_id,outcome_status,grade_value,grade_format,result_received_at)
  values(c.id,o.id,j.id,'RECEIVED',trim(p_text),case p_action when 'SAVE_NUMERIC' then 'NUMERIC' when 'SAVE_PERCENTAGE' then 'PERCENTAGE' when 'SAVE_LETTER' then 'LETTER' when 'SAVE_GPA' then 'GPA' else 'OTHER' end,now())
  on conflict(followup_job_id) do nothing;
  update crm_followup_jobs set action_received_at=coalesce(action_received_at,now()),updated_at=now() where id=j.id;return jsonb_build_object('result','OUTCOME_SAVED');
 else raise exception 'invalid feedback action';end if;
end; $$;
create or replace function public.crm_set_academic_feedback(p_telegram_user_id bigint,p_job uuid,p_feedback text)
returns boolean language plpgsql security definer set search_path=public,pg_temp as $$
declare cid uuid;
begin
 select c.id into cid from crm_customers c join crm_followup_jobs j on j.customer_id=c.id where c.telegram_user_id=p_telegram_user_id and j.id=p_job and j.follow_up_type='ACADEMIC_OUTCOME' and j.status='SENT';
 if cid is null or char_length(trim(p_feedback))>2000 then return false;end if;
 update crm_academic_outcomes set reported_instructor_feedback=trim(p_feedback),updated_at=now() where followup_job_id=p_job and customer_id=cid and outcome_status='RECEIVED';return found;
end; $$;
create or replace function public.crm_update_complaint(p_complaint uuid,p_status text,p_admin bigint,p_notes text default null)
returns setof public.crm_customer_complaints language plpgsql security definer set search_path=public,pg_temp as $$
declare x crm_customer_complaints;
begin
 if p_status not in('OPEN','UNDER_REVIEW','RESOLVED','CLOSED') then raise exception 'invalid status';end if;
 update crm_customer_complaints set status=p_status,assigned_admin_id=case when p_status='UNDER_REVIEW' then p_admin else assigned_admin_id end,
 resolution_notes=coalesce(left(p_notes,2000),resolution_notes),resolved_at=case when p_status in('RESOLVED','CLOSED') then coalesce(resolved_at,now()) else null end,updated_at=now()
 where id=p_complaint returning * into x;if not found then return;end if;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,entity_id,details) values(p_admin,'complaint_status_changed','crm_complaint',p_complaint,jsonb_build_object('status',p_status,'has_notes',p_notes is not null));
 if p_status in('RESOLVED','CLOSED') then update crm_customers set feedback_status=case when exists(select 1 from crm_customer_complaints where customer_id=x.customer_id and status in('OPEN','UNDER_REVIEW')) then 'COMPLAINT_OPEN' else 'RESPONDED' end where id=x.customer_id;end if;
 return next x;
end; $$;
create or replace function public.crm_update_followup_setting(p_type text,p_enabled boolean,p_delay_seconds integer,p_admin bigint)
returns setof public.crm_followup_settings language plpgsql security definer set search_path=public,pg_temp as $$
declare x crm_followup_settings;
begin
 if p_delay_seconds not between 0 and 31536000 then raise exception 'invalid delay';end if;
 update crm_followup_settings set enabled=p_enabled,delay_seconds=p_delay_seconds,updated_at=now(),updated_by=p_admin where follow_up_type=p_type returning * into x;
 if not found then return;end if;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,details) values(p_admin,'followup_setting_changed','crm_followup_settings',jsonb_build_object('type',p_type,'enabled',p_enabled,'delay_seconds',p_delay_seconds));return next x;
end; $$;
create or replace function public.crm_pause_followups(p_paused boolean,p_admin bigint) returns boolean language plpgsql security definer set search_path=public,pg_temp as $$
begin
 update crm_followup_controls set paused=p_paused,updated_at=now(),updated_by=p_admin where singleton=true;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,details) values(p_admin,'followups_pause_changed','crm_followup_controls',jsonb_build_object('paused',p_paused));return true;
end; $$;
create or replace function public.crm_cancel_followup(p_job uuid,p_admin bigint) returns boolean
language plpgsql security definer set search_path=public,pg_temp as $$
begin
 update crm_followup_jobs set status='CANCELLED',cancelled_at=now(),updated_at=now()
 where id=p_job and status='SCHEDULED';
 if not found then return false;end if;
 insert into crm_admin_audit_logs(admin_telegram_user_id,action,entity_type,entity_id)
 values(p_admin,'followup_cancelled','crm_followup_job',p_job);return true;
end; $$;

create or replace function public.crm_search_customers(p_query text default null,p_lifecycle text default null,p_order_status text default null,p_service text default null,p_feedback text default null,p_campaign uuid default null,p_page integer default 0,p_page_size integer default 8)
returns table(customer jsonb,total_count bigint) language sql security definer set search_path=public,pg_temp as $$
 with f as(select c.* from crm_customers c where (p_query is null or trim(p_query)='' or c.display_name ilike '%'||left(trim(p_query),100)||'%' or coalesce(c.telegram_username,'') ilike '%'||left(trim(p_query),100)||'%' or c.telegram_user_id::text=trim(p_query))
 and (p_lifecycle is null or c.lifecycle_status=p_lifecycle) and (p_feedback is null or c.feedback_status=p_feedback) and (p_campaign is null or c.referral_campaign_id=p_campaign)
 and (p_order_status is null or exists(select 1 from crm_orders o where o.customer_id=c.id and o.status=p_order_status))
 and (p_service is null or exists(select 1 from crm_orders o where o.customer_id=c.id and o.service_category=p_service))), n as(select count(*) count from f)
 select to_jsonb(f),n.count from f cross join n order by f.last_interaction_at desc offset greatest(0,coalesce(p_page,0))*greatest(1,least(coalesce(p_page_size,8),50)) limit greatest(1,least(coalesce(p_page_size,8),50))
$$;
create or replace function public.crm_analytics(p_from timestamptz,p_to timestamptz) returns jsonb
language sql security definer set search_path=public,pg_temp as $$
 select jsonb_build_object('period',jsonb_build_object('from',p_from,'to',p_to),
 'customers',jsonb_build_object('total',(select count(*) from crm_customers),'new',(select count(*) from crm_customers where created_at>=p_from and created_at<p_to),
 'with_orders',(select count(distinct customer_id) from crm_orders),'repeat',(select count(*) from crm_customers where completed_order_count>=2),
 'by_source',(select coalesce(jsonb_object_agg(acquisition_source,n),'{}'::jsonb) from(select acquisition_source,count(*) n from crm_customers where created_at>=p_from and created_at<p_to group by acquisition_source)s),
 'by_content_post',(select coalesce(jsonb_object_agg(acquisition_content_post_id::text,n),'{}'::jsonb) from(select acquisition_content_post_id,count(*) n from crm_customers where acquisition_content_post_id is not null and created_at>=p_from and created_at<p_to group by acquisition_content_post_id)s)),
 'orders',jsonb_build_object('total',(select count(*) from crm_orders where submitted_at>=p_from and submitted_at<p_to),
 'delivered',(select count(*) from crm_orders where status='DELIVERED' and delivered_at>=p_from and delivered_at<p_to),
 'cancelled',(select count(*) from crm_orders where status='CANCELLED' and updated_at>=p_from and updated_at<p_to),
 'by_status',(select coalesce(jsonb_object_agg(status,n),'{}'::jsonb) from(select status,count(*) n from crm_orders where submitted_at>=p_from and submitted_at<p_to group by status)s),
 'by_service',(select coalesce(jsonb_object_agg(service_category,n),'{}'::jsonb) from(select service_category,count(*) n from crm_orders where submitted_at>=p_from and submitted_at<p_to group by service_category)s),
 'by_acquisition_source',(select coalesce(jsonb_object_agg(acquisition_source,n),'{}'::jsonb) from(select c.acquisition_source,count(*) n from crm_orders o join crm_customers c on c.id=o.customer_id where o.submitted_at>=p_from and o.submitted_at<p_to group by c.acquisition_source)s),
 'by_content_post',(select coalesce(jsonb_object_agg(acquisition_content_post_id::text,n),'{}'::jsonb) from(select c.acquisition_content_post_id,count(*) n from crm_orders o join crm_customers c on c.id=o.customer_id where c.acquisition_content_post_id is not null and o.submitted_at>=p_from and o.submitted_at<p_to group by c.acquisition_content_post_id)s)),
 'satisfaction',jsonb_build_object('responses',(select count(*) from crm_customer_feedback where feedback_type='SATISFACTION' and created_at>=p_from and created_at<p_to),
 'average',(select round(avg(rating)::numeric,2) from crm_customer_feedback where feedback_type='SATISFACTION' and created_at>=p_from and created_at<p_to),
 'distribution',(select coalesce(jsonb_object_agg(rating::text,n),'{}'::jsonb) from(select rating,count(*) n from crm_customer_feedback where feedback_type='SATISFACTION' and rating is not null and created_at>=p_from and created_at<p_to group by rating)s),
 'delivered_orders',(select count(*) from crm_orders where status='DELIVERED' and delivered_at>=p_from and delivered_at<p_to),
 'feedback_rate_percent',(select case when d.n=0 then null else round(100.0*f.n/d.n,2) end from
  (select count(*) n from crm_orders where status='DELIVERED' and delivered_at>=p_from and delivered_at<p_to)d cross join
  (select count(distinct f.order_id) n from crm_customer_feedback f join crm_orders o on o.id=f.order_id where f.feedback_type='SATISFACTION' and o.status='DELIVERED' and o.delivered_at>=p_from and o.delivered_at<p_to and f.created_at<p_to)f),
 'open_complaints',(select count(*) from crm_customer_complaints where status in('OPEN','UNDER_REVIEW')),
 'complaints_in_period',(select count(*) from crm_customer_complaints where created_at>=p_from and created_at<p_to),
 'resolved_complaints_in_period',(select count(*) from crm_customer_complaints where created_at>=p_from and created_at<p_to and resolved_at is not null),
 'average_resolution_hours',(select round(avg(extract(epoch from (resolved_at-created_at))/3600)::numeric,2) from crm_customer_complaints where created_at>=p_from and created_at<p_to and resolved_at is not null)),
 'outcomes',jsonb_build_object('responses',(select count(*) from crm_academic_outcomes where created_at>=p_from and created_at<p_to),
 'by_status',(select coalesce(jsonb_object_agg(outcome_status,n),'{}'::jsonb) from(select outcome_status,count(*) n from crm_academic_outcomes where created_at>=p_from and created_at<p_to group by outcome_status)s),
 'by_format',(select coalesce(jsonb_object_agg(grade_format,n),'{}'::jsonb) from(select grade_format,count(*) n from crm_academic_outcomes where outcome_status='RECEIVED' and grade_format is not null and created_at>=p_from and created_at<p_to group by grade_format)s)),
 'followups',jsonb_build_object('scheduled',(select count(*) from crm_followup_jobs where status='SCHEDULED' and created_at>=p_from and created_at<p_to),
 'sent',(select count(*) from crm_followup_jobs where status='SENT' and sent_at>=p_from and sent_at<p_to),
 'failed',(select count(*) from crm_followup_jobs where status in('FAILED','RECONCILIATION') and updated_at>=p_from and updated_at<p_to),
 'responses_by_type',(select coalesce(jsonb_object_agg(follow_up_type,jsonb_build_object('sent',sent_n,'responded',response_n)),'{}'::jsonb) from
  (select follow_up_type,count(*) filter(where status='SENT' and sent_at>=p_from and sent_at<p_to) sent_n,
   count(*) filter(where status='SENT' and sent_at>=p_from and sent_at<p_to and action_received_at<p_to) response_n
   from crm_followup_jobs group by follow_up_type) x where sent_n>0)),
 'referrals',jsonb_build_object('attributed',(select count(*) from referral_attributions where attributed_at>=p_from and attributed_at<p_to),
 'referred_customers_with_orders',(select count(*) from crm_customers where acquisition_source='REFERRAL' and submitted_order_count>0),
 'referred_customers_with_repeat_deliveries',(select count(*) from crm_customers where acquisition_source='REFERRAL' and completed_order_count>=2),
 'verified_qualified',(select count(*) from referral_attributions where qualification_status='QUALIFIED' and qualified_at>=p_from and qualified_at<p_to),
 'verified_rewards',(select count(*) from referral_rewards where status in('APPROVED','AVAILABLE','RESERVED_FOR_WITHDRAWAL','PAID') and created_at>=p_from and created_at<p_to)))
$$;

do $$ declare t text;begin
 foreach t in array array['crm_customers','crm_orders','crm_followup_settings','crm_followup_controls','crm_followup_jobs','crm_customer_feedback','crm_academic_outcomes','crm_customer_complaints','crm_contact_preferences','crm_admin_audit_logs'] loop
  execute format('alter table public.%I enable row level security',t);
  execute format('revoke all on public.%I from public,anon,authenticated',t);
  execute format('grant select,insert,update,delete on public.%I to service_role',t);
  execute format('drop policy if exists service_role_all on public.%I',t);
  execute format('create policy service_role_all on public.%I for all to service_role using (true) with check (true)',t);
 end loop;
end $$;
revoke all on function public.crm_refresh_customer(uuid) from public,anon,authenticated;
 revoke all on function public.crm_capture_customer(bigint,text,text,text) from public,anon,authenticated;
revoke all on function public.crm_refresh_inactive_customers() from public,anon,authenticated;
revoke all on function public.crm_set_preference(bigint,text,boolean) from public,anon,authenticated;
revoke all on function public.crm_admin_set_exclusion(uuid,boolean,bigint) from public,anon,authenticated;
revoke all on function public.crm_get_preferences(bigint) from public,anon,authenticated;
revoke all on function public.crm_validate_followup_action(bigint,uuid,text[]) from public,anon,authenticated;
revoke all on function public.crm_create_order(bigint,text,text,bigint) from public,anon,authenticated;
revoke all on function public.crm_update_order_status(uuid,text,bigint) from public,anon,authenticated;
revoke all on function public.crm_claim_followups(text,integer) from public,anon,authenticated;
revoke all on function public.crm_finish_followup(uuid,text,text,bigint,timestamptz) from public,anon,authenticated;
revoke all on function public.crm_set_bot_blocked(bigint) from public,anon,authenticated;
revoke all on function public.crm_feedback_action(bigint,uuid,text,smallint,text) from public,anon,authenticated;
revoke all on function public.crm_set_academic_feedback(bigint,uuid,text) from public,anon,authenticated;
revoke all on function public.crm_update_complaint(uuid,text,bigint,text) from public,anon,authenticated;
revoke all on function public.crm_update_followup_setting(text,boolean,integer,bigint) from public,anon,authenticated;
revoke all on function public.crm_pause_followups(boolean,bigint) from public,anon,authenticated;
revoke all on function public.crm_cancel_followup(uuid,bigint) from public,anon,authenticated;
revoke all on function public.crm_search_customers(text,text,text,text,text,uuid,integer,integer) from public,anon,authenticated;
revoke all on function public.crm_analytics(timestamptz,timestamptz) from public,anon,authenticated;
 grant execute on function public.crm_capture_customer(bigint,text,text,text) to service_role;
grant execute on function public.crm_refresh_inactive_customers() to service_role;
grant execute on function public.crm_set_preference(bigint,text,boolean) to service_role;
grant execute on function public.crm_admin_set_exclusion(uuid,boolean,bigint) to service_role;
grant execute on function public.crm_get_preferences(bigint) to service_role;
grant execute on function public.crm_validate_followup_action(bigint,uuid,text[]) to service_role;
grant execute on function public.crm_create_order(bigint,text,text,bigint) to service_role;
grant execute on function public.crm_update_order_status(uuid,text,bigint) to service_role;
grant execute on function public.crm_claim_followups(text,integer) to service_role;
grant execute on function public.crm_finish_followup(uuid,text,text,bigint,timestamptz) to service_role;
grant execute on function public.crm_set_bot_blocked(bigint) to service_role;
grant execute on function public.crm_feedback_action(bigint,uuid,text,smallint,text) to service_role;
grant execute on function public.crm_set_academic_feedback(bigint,uuid,text) to service_role;
grant execute on function public.crm_update_complaint(uuid,text,bigint,text) to service_role;
grant execute on function public.crm_update_followup_setting(text,boolean,integer,bigint) to service_role;
grant execute on function public.crm_pause_followups(boolean,bigint) to service_role;
grant execute on function public.crm_cancel_followup(uuid,bigint) to service_role;
grant execute on function public.crm_search_customers(text,text,text,text,text,uuid,integer,integer) to service_role;
grant execute on function public.crm_analytics(timestamptz,timestamptz) to service_role;
