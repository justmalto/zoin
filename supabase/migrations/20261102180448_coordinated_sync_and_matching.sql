-- Durable retry admission and transactional match saving. No credential/data deletion.
begin;
alter table public.mail_sync_settings add column retry_not_before timestamptz;
create table zoin_private.mail_ai_cooldown(singleton boolean primary key default true check(singleton),until_at timestamptz not null);
alter table zoin_private.mail_ai_cooldown enable row level security;
revoke all on zoin_private.mail_ai_cooldown from public,anon,authenticated;
create or replace function public.mail_worker(p_key text,p_action text,p_payload jsonb default '{}') returns jsonb
language plpgsql security definer set search_path='' as $$
declare uid uuid:=nullif(p_payload->>'user_id','')::uuid; rid uuid:=nullif(p_payload->>'run_id','')::uuid;
 aid uuid:=nullif(p_payload->>'application_id','')::uuid; result jsonb; settings public.mail_sync_settings; job public.applications;
 item jsonb; k text; changed boolean; previous text; target text; total_changed int:=0; full_run boolean:=false; pause_until timestamptz; delay_seconds int;
begin
 if length(coalesce(p_key,''))<40 or not exists(select 1 from zoin_private.mail_worker_config where key_hash=encode(extensions.digest(p_key,'sha256'),'hex')) then
  raise exception 'Worker access denied' using errcode='42501';
 end if;
 select until_at into pause_until from zoin_private.mail_ai_cooldown where singleton;
 if p_action='connect' then
  select * into settings from public.mail_sync_settings where user_id=uid for update;
  if settings.email_address is distinct from p_payload->>'email_address' then
   update public.applications set mail_before_uid=null,last_mail_synced_at=null,last_mail_attempt_at=null,mail_sync_error=null,confirmation_pending=(status='found') where user_id=uid;
  end if;
  update public.mail_sync_runs set status='failed',finished_at=now(),error_code='connection_changed' where id=(select active_run_id from public.mail_sync_settings where user_id=uid) and status='running';
  insert into zoin_private.mail_credentials values(uid,p_payload->>'ciphertext') on conflict(user_id) do update set ciphertext=excluded.ciphertext;
  insert into public.mail_sync_settings(user_id,email_address) values(uid,p_payload->>'email_address')
  on conflict(user_id) do update set last_synced_at=case when public.mail_sync_settings.email_address is distinct from excluded.email_address then null else public.mail_sync_settings.last_synced_at end,email_address=excluded.email_address,last_error=null,connected_at=now(),active_run_id=null,lease_until=null,active_full_cycle=false,cycle_started_at=null,cycle_include_found=false;
  return '{}';
 elsif p_action='disconnect' then
  delete from zoin_private.mail_credentials where user_id=uid;
  delete from public.mail_sync_settings where user_id=uid;return '{}';
 elsif p_action='settings' then
  update public.mail_sync_settings set interval_days=(p_payload->>'interval_days')::int,enabled=(p_payload->>'enabled')::boolean,
   next_sync_at=now()+make_interval(days=>(p_payload->>'interval_days')::int) where user_id=uid;return '{}';
 elsif p_action='due' then
  select coalesce(jsonb_agg(user_id),'[]') into result from (select s.user_id from public.mail_sync_settings s
   where (pause_until is null or pause_until<=now()) and (s.retry_not_before is null or s.retry_not_before<=now()) and (lease_until is null or lease_until<now()) and ((active_run_id is not null and lease_until<now()) or (enabled and next_sync_at<=now()) or exists(select 1 from public.applications a where a.user_id=s.user_id and a.confirmation_pending and (a.last_mail_attempt_at is null or a.last_mail_attempt_at<now()-interval '15 minutes')))
   order by next_sync_at limit 10) q;return result;
 elsif p_action='claim' then
  select * into settings from public.mail_sync_settings where user_id=uid for update;
  if not found then return jsonb_build_object('state','disconnected');end if;
  pause_until:=greatest(pause_until,settings.retry_not_before);
  if pause_until>now() then return jsonb_build_object('state','cooldown','retry_after',greatest(1,ceil(extract(epoch from pause_until-now()))::int));end if;
  if settings.lease_until>now() then return jsonb_build_object('state','busy');end if;
  -- Recover an interrupted worker, retaining a visible failure rather than an eternal Running row.
  update public.mail_sync_runs set status='failed',finished_at=now(),error_code='worker_interrupted' where id=settings.active_run_id and status='running';
  insert into public.mail_sync_runs(user_id,trigger) values(uid,p_payload->>'trigger') returning id into rid;
  full_run:=aid is null and (p_payload->>'trigger'='manual' or (p_payload->>'trigger'='scheduled' and settings.enabled and (settings.next_sync_at<=now() or settings.cycle_started_at is not null)));
  update public.mail_sync_settings set active_run_id=rid,lease_until=now()+interval '30 minutes',last_attempt_at=now(),active_full_cycle=full_run,
   cycle_started_at=case when full_run then case when p_payload->>'trigger'='manual' then now() else coalesce(cycle_started_at,now()) end else cycle_started_at end,
   cycle_include_found=case when full_run and p_payload->>'trigger'='manual' then true else cycle_include_found end where user_id=uid;
  select jsonb_build_object('state','claimed','run_id',rid,'email_address',settings.email_address,'ciphertext',c.ciphertext) into result from zoin_private.mail_credentials c where c.user_id=uid;return result;
 elsif p_action='jobs' then
  select * into settings from public.mail_sync_settings where user_id=uid;
  select coalesce(jsonb_agg(to_jsonb(q)),'[]') into result from (select a.*,
    (select count(*) from public.applications peer where peer.user_id=a.user_id and peer.submitted_at is not null
     and trim(regexp_replace(lower(peer.company),'[^[:alnum:]_]+',' ','g'))=trim(regexp_replace(lower(a.company),'[^[:alnum:]_]+',' ','g'))
     and peer.submitted_at between a.submitted_at-interval '7 days' and a.submitted_at+interval '7 days') as receipt_company_candidates
   from public.applications a
   where a.user_id=uid and ((aid is not null and a.id=aid and a.status in ('found','applied')) or
    (aid is null and ((a.status='found' and a.confirmation_pending and (p_payload->>'trigger'='manual' or a.last_mail_attempt_at is null or a.last_mail_attempt_at<=now()-interval '15 minutes')) or
     (settings.active_full_cycle and ((a.status='applied' and a.receipt_confirmed_at is not null) or (a.status='found' and settings.cycle_include_found))
      and (a.last_mail_attempt_at is null or a.last_mail_attempt_at<settings.cycle_started_at or a.mail_before_uid is not null)))))
   order by a.last_mail_attempt_at nulls first,a.created_at limit 21) q;return result;
 elsif p_action='record' then
  perform 1 from public.mail_sync_settings where user_id=uid and active_run_id=rid and lease_until>now() for update;
  if not found then raise exception 'Sync lease expired' using errcode='42501';end if;
  select * into job from public.applications where id=aid and user_id=uid for update;
  if not found then raise exception 'Application not found' using errcode='P0002';end if;
  if job.company is distinct from p_payload->>'expected_company' or job.job_title is distinct from p_payload->>'expected_title' or job.job_id is distinct from p_payload->>'expected_job_id' then
   raise exception 'Job changed during sync';
  end if;
  for item in select value from jsonb_array_elements(coalesce(p_payload->'matches','[]')) loop
   k:=item->>'message_key';changed:=false;previous:=job.status;target:=item->>'suggested_status';
   -- Revisit unchanged receipts only when newly verified. Changed receipts stay final.
   if exists(select 1 from public.mail_sync_messages where application_id=aid and message_key=k)
    and not (job.status='found' and target='applied' and coalesce((item->>'receipt_valid')::boolean,false)
     and not exists(select 1 from public.mail_sync_messages seen where seen.application_id=aid and seen.message_key=k and seen.changed)) then continue;end if;
   if job.status='found' and target='applied' and (item->>'receipt_valid')::boolean
    and not ((item->>'message_uid')::bigint=any(job.ignored_receipt_uids))
    and not (coalesce(item->>'message_id','')<>'' and item->>'message_id'=any(job.ignored_receipt_ids)) then
    update public.applications set status='applied',receipt_confirmed_at=now(),receipt_message_uid=(item->>'message_uid')::bigint,
     receipt_message_id=item->>'message_id',receipt_evidence=item->'evidence',applied_at=coalesce(submitted_at,now()) where id=aid returning * into job;changed:=true;
   end if;
   -- Further updates remain reviewable suggestions. Scheduled eligibility is exactly Applied.
   insert into public.mail_sync_messages(user_id,application_id,message_key,category,confidence,suggested_status,changed,sender,subject,interview_details,deadline_text)
   values(uid,aid,k,item->>'category',(item->>'confidence')::float,target,changed,left(item->>'sender',300),left(item->>'subject',500),left(item->>'interview_details',1000),left(item->>'deadline_text',1000))
   on conflict(application_id,message_key) do update set
    changed=public.mail_sync_messages.changed or excluded.changed,
    category=excluded.category,confidence=excluded.confidence,suggested_status=excluded.suggested_status,
    processed_at=case when excluded.changed then now() else public.mail_sync_messages.processed_at end;
   if changed then
    total_changed:=total_changed+1;
    insert into public.application_events(user_id,application_id,from_status,to_status,event_type,source,note,metadata)
    values(uid,aid,previous,job.status,'application_received','email','Application-received email matched during sync',jsonb_build_object('message_key',k,'sync_run_id',rid));
   end if;
  end loop;
  update public.applications set last_mail_attempt_at=now(),mail_sync_error=p_payload->>'error_code',
   last_mail_synced_at=case when p_payload->>'error_code' is null then now() else last_mail_synced_at end,
   mail_before_uid=case when p_payload->>'error_code' is null or coalesce((p_payload->>'checkpoint_valid')::boolean,false) then nullif(p_payload->>'before_uid','')::bigint else mail_before_uid end,
   confirmation_pending=case when p_payload->>'error_code' is null then (status='found' and nullif(p_payload->>'before_uid','') is not null) else confirmation_pending end where id=aid returning * into job;
  update public.mail_sync_runs set checked_jobs=checked_jobs+1,changed_jobs=changed_jobs+total_changed where id=rid and user_id=uid;
  update public.mail_sync_settings set lease_until=now()+interval '30 minutes' where user_id=uid and active_run_id=rid;
  return to_jsonb(job);
 elsif p_action='finish' then
  select * into settings from public.mail_sync_settings where user_id=uid and active_run_id=rid for update;
  if not found then return '{}';end if;
  delay_seconds:=least(604800,greatest(60,coalesce(nullif(p_payload->>'retry_after','')::int,900)));
  if p_payload->>'error_code'='ai_rate_limit' then
   insert into zoin_private.mail_ai_cooldown(singleton,until_at) values(true,now()+make_interval(secs=>delay_seconds))
   on conflict(singleton) do update set until_at=greatest(zoin_private.mail_ai_cooldown.until_at,excluded.until_at);
  end if;
  update public.mail_sync_runs set status=p_payload->>'status',finished_at=now(),error_code=p_payload->>'error_code' where id=rid and user_id=uid;
  update public.mail_sync_settings set active_run_id=null,lease_until=null,active_full_cycle=false,last_error=p_payload->>'error_code',
   retry_not_before=case when p_payload->>'error_code'='ai_rate_limit' then now()+make_interval(secs=>delay_seconds) when p_payload->>'status' in ('partial','failed') then now()+interval '15 minutes' else null end,
   last_synced_at=case when settings.active_full_cycle and p_payload->>'status'='success' then now() else last_synced_at end,
   cycle_started_at=case when settings.active_full_cycle and p_payload->>'status'<>'partial' then null else cycle_started_at end,
   cycle_include_found=case when settings.active_full_cycle and p_payload->>'status'<>'partial' then false else cycle_include_found end,
   next_sync_at=case when not settings.active_full_cycle then next_sync_at when p_payload->>'status'='partial' then now()+interval '15 minutes' else now()+make_interval(days=>interval_days) end where user_id=uid;
  return '{}';
 elsif p_action='cleanup' then
  update public.mail_sync_runs r set status='failed',finished_at=now(),error_code='worker_interrupted' where r.status='running' and r.started_at<now()-interval '30 minutes' and not exists(select 1 from public.mail_sync_settings s where s.active_run_id=r.id and s.lease_until>now());
  delete from public.mail_sync_messages m where not m.changed and m.processed_at<now()-interval '7 days';
  delete from public.mail_sync_runs where changed_jobs=0 and started_at<now()-interval '7 days' and status<>'running';return '{}';
 else raise exception 'Unknown worker operation';end if;
end $$;


-- One transaction: job changes and verified match either both commit or neither does.
create function public.save_application_with_recommendation(p_application_id uuid,p_payload jsonb,p_resume_id uuid,p_expected_jd text,p_expected_hash text,p_analysis jsonb)
returns public.applications language plpgsql security invoker set search_path='' as $$
declare uid uuid:=auth.uid(); job public.applications; changed public.applications;
begin
 if uid is null then raise exception 'Authentication required' using errcode='42501';end if;
 if (p_payload-array['company','job_title','job_description','job_id','application_url','location','job_type','selected_resume_id','cover_letter','submitted_at','initial_status'])<>'{}'::jsonb then
  raise exception 'Invalid job fields' using errcode='22023';end if;
 if p_application_id is null then
  job:=public.create_application(p_payload);
 else
  select * into job from public.applications where id=p_application_id and user_id=uid for update;
  if not found then raise exception 'Job not found' using errcode='P0002';end if;
  changed:=jsonb_populate_record(job,p_payload-'initial_status');
  if changed.selected_resume_id is not null and not exists(select 1 from public.resumes where id=changed.selected_resume_id and user_id=uid) then
   raise exception 'Resume not found' using errcode='P0002';end if;
  update public.applications set company=changed.company,job_title=changed.job_title,job_description=changed.job_description,
   job_id=changed.job_id,application_url=changed.application_url,location=changed.location,job_type=changed.job_type,
   selected_resume_id=changed.selected_resume_id,cover_letter=changed.cover_letter,submitted_at=changed.submitted_at
   where id=p_application_id and user_id=uid returning * into job;
 end if;
 if job.selected_resume_id is distinct from p_resume_id then raise exception 'Selected resume changed' using errcode='40001';end if;
 perform public.store_resume_recommendation(job.id,p_resume_id,p_expected_jd,p_expected_hash,p_analysis);
 return job;
end $$;
revoke all on function public.save_application_with_recommendation(uuid,jsonb,uuid,text,text,jsonb) from public,anon,authenticated;
grant execute on function public.save_application_with_recommendation(uuid,jsonb,uuid,text,text,jsonb) to authenticated;

-- Realtime carries only a revision, never resumes, descriptions, emails or analysis.
create table public.account_updates(user_id uuid primary key references auth.users(id) on delete cascade,revision bigint not null default 1,updated_at timestamptz not null default now());
alter table public.account_updates enable row level security;
revoke all on public.account_updates from public,anon,authenticated;
grant select on public.account_updates to authenticated;
create policy account_updates_owner on public.account_updates for select to authenticated using((select auth.uid())=user_id);
create function zoin_private.notify_account_update() returns trigger language plpgsql security definer set search_path='' as $$
declare owner_id uuid;
begin
 owner_id:=case when TG_OP='DELETE' then OLD.user_id else NEW.user_id end;
 -- A user deletion must not recreate a row referencing a removed account.
 if exists(select 1 from auth.users where id=owner_id) then
  insert into public.account_updates(user_id) values(owner_id) on conflict(user_id) do update set revision=public.account_updates.revision+1,updated_at=now();
 end if;
 return null;
end $$;
revoke all on function zoin_private.notify_account_update() from public,anon,authenticated;
create trigger application_update_notice after insert or update or delete on public.applications for each row execute function zoin_private.notify_account_update();
create trigger resume_update_notice after insert or update or delete on public.resumes for each row execute function zoin_private.notify_account_update();
create trigger recommendation_update_notice after insert or update or delete on public.resume_recommendations for each row execute function zoin_private.notify_account_update();
create trigger sync_run_update_notice after insert or update or delete on public.mail_sync_runs for each row execute function zoin_private.notify_account_update();
create trigger sync_settings_update_notice after insert or update or delete on public.mail_sync_settings for each row execute function zoin_private.notify_account_update();
alter publication supabase_realtime add table public.account_updates;
commit;
