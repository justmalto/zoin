-- Synthetic users, capability, application writes and schema changes in a rollback-only test.
begin;
insert into auth.users(id,email) values
 ('c1000000-0000-4000-8000-000000000001','coordination-qa-1@example.invalid'),
 ('c1000000-0000-4000-8000-000000000002','coordination-qa-2@example.invalid');
insert into public.resumes(id,user_id,file_name,file_path,mime_type,content_hash,resume_text) values
 ('c1000000-0000-4000-8000-000000000003','c1000000-0000-4000-8000-000000000001','synthetic.txt','c1000000-0000-4000-8000-000000000001/qa.txt','text/plain',repeat('a',64),'Synthetic Python resume for transaction tests.');
select set_config('request.jwt.claim.sub','c1000000-0000-4000-8000-000000000001',true);
set local role authenticated;
do $$
declare job public.applications; before_count int; payload jsonb:='{"company":"QA Co","job_title":"Analyst","job_description":"Synthetic Python job description.","selected_resume_id":"c1000000-0000-4000-8000-000000000003"}';
begin
 job:=public.save_application_with_recommendation(null,payload,'c1000000-0000-4000-8000-000000000003','Synthetic Python job description.',repeat('a',64),'{"match_score":73,"model_name":"test","suggestions":[]}');
 if not exists(select 1 from public.resume_recommendations where application_id=job.id and match_score=73) then raise exception 'QA match was not stored';end if;
 if not exists(select 1 from public.account_updates where user_id=auth.uid() and revision>=2) then raise exception 'QA update revision missing';end if;
 select count(*) into before_count from public.applications;
 begin
  perform public.save_application_with_recommendation(null,payload,'c1000000-0000-4000-8000-000000000003','Synthetic Python job description.',repeat('b',64),'{"match_score":99,"model_name":"test"}');
  raise exception 'QA stale create accepted';
 exception when serialization_failure then null;end;
 if (select count(*) from public.applications)<>before_count then raise exception 'QA partial job create committed';end if;
 begin
  perform public.save_application_with_recommendation(job.id,payload||'{"company":"MUST ROLLBACK"}','c1000000-0000-4000-8000-000000000003','Synthetic Python job description.',repeat('b',64),'{"match_score":99,"model_name":"test"}');
  raise exception 'QA stale edit accepted';
 exception when serialization_failure then null;end;
 if (select company from public.applications where id=job.id)<>'QA Co' then raise exception 'QA partial edit committed';end if;
 perform set_config('request.jwt.claim.sub','c1000000-0000-4000-8000-000000000002',true);
 if exists(select 1 from public.account_updates) then raise exception 'QA cross-owner revision exposed';end if;
 begin
  perform public.save_application_with_recommendation(job.id,'{"company":"foreign"}','c1000000-0000-4000-8000-000000000003','Synthetic Python job description.',repeat('a',64),'{"match_score":99,"model_name":"test"}');
  raise exception 'QA foreign edit accepted';
 exception when no_data_found then null;end;
 begin
  insert into public.account_updates(user_id) values(auth.uid());raise exception 'QA browser notification write allowed';
 exception when insufficient_privilege then null;end;
end $$;
reset role;
update zoin_private.mail_worker_config set key_hash=encode(extensions.digest(repeat('coordination-fixture-',3),'sha256'),'hex');
do $$
declare uid uuid:='c1000000-0000-4000-8000-000000000001'; capability text:=repeat('coordination-fixture-',3); claim jsonb; result jsonb; qa_job_id uuid; payload jsonb;
begin
 select id into qa_job_id from public.applications where user_id=uid;
 perform public.mail_worker(capability,'connect',jsonb_build_object('user_id',uid,'email_address','coordination-qa-1@example.invalid','ciphertext','fixture-only'));
 claim:=public.mail_worker(capability,'claim',jsonb_build_object('user_id',uid,'trigger','job_saved','application_id',qa_job_id));
 if claim->>'state'<>'claimed' then raise exception 'QA claim failed';end if;
 payload:=jsonb_build_object('user_id',uid,'application_id',qa_job_id,'run_id',claim->>'run_id','matches','[]'::jsonb,'before_uid',42,'checkpoint_valid',true,'expected_company','QA Co','expected_title','Analyst','expected_job_id',null,'error_code','ai_rate_limit');
 perform public.mail_worker(capability,'record',payload);
 if (select mail_before_uid from public.applications where id=qa_job_id)<>42 then raise exception 'QA checkpoint was lost';end if;
 perform public.mail_worker(capability,'finish',payload||'{"status":"failed","retry_after":3600,"trigger":"job_saved"}');
 if not exists(select 1 from public.mail_sync_settings where user_id=uid and retry_not_before>=now()+interval '3599 seconds') then raise exception 'QA retry delay lost';end if;
 insert into public.applications(id,user_id,company,job_title,job_description,status) values('c1000000-0000-4000-8000-000000000004',uid,'Other','Engineer','Synthetic Applied cooldown fixture.','applied');
 result:=public.mail_worker(capability,'claim',jsonb_build_object('user_id',uid,'trigger','manual','application_id','c1000000-0000-4000-8000-000000000004'));
 if result->>'state'<>'cooldown' then raise exception 'QA manual claim bypassed cooldown';end if;
 if public.mail_worker(capability,'due','{}') @> to_jsonb(array[uid]) then raise exception 'QA scheduled claim bypassed global cooldown';end if;
 begin
  perform public.mail_worker('wrong-key','due','{}');raise exception 'QA wrong capability accepted';
 exception when insufficient_privilege then null;end;
 update zoin_private.mail_ai_cooldown set until_at=now()-interval '1 second';
 update public.mail_sync_settings set retry_not_before=null where user_id=uid;
 if jsonb_array_length(public.mail_worker(capability,'jobs',jsonb_build_object('user_id',uid,'trigger','scheduled')))<>0 then raise exception 'QA fresh pending job retried early';end if;
 update public.applications set last_mail_attempt_at=now()-interval '16 minutes' where id=qa_job_id;
 if jsonb_array_length(public.mail_worker(capability,'jobs',jsonb_build_object('user_id',uid,'trigger','scheduled')))<>1 then raise exception 'QA due pending job excluded';end if;
 if not exists(select 1 from pg_publication_tables where pubname='supabase_realtime' and tablename='account_updates') then raise exception 'QA publication missing';end if;
end $$;
rollback;
