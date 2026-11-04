begin;
insert into auth.users(id,email) values('c2000000-0000-4000-8000-000000000001','receipt-quota-qa@example.invalid');
insert into public.applications(id,user_id,company,job_title,job_description,status,confirmation_pending) values
 ('c2000000-0000-4000-8000-000000000002','c2000000-0000-4000-8000-000000000001','Cisco','Software Engineer','Synthetic receipt testing job description.','found',true),
 ('c2000000-0000-4000-8000-000000000003','c2000000-0000-4000-8000-000000000001','Other','Engineer','Synthetic receipt testing job description.','applied',false);
update zoin_private.mail_worker_config set key_hash=encode(extensions.digest(repeat('receipt-quota-fixture-',3),'sha256'),'hex');
insert into zoin_private.mail_ai_cooldown(singleton,until_at) values(true,now()+interval '1 hour') on conflict(singleton) do update set until_at=excluded.until_at;
do $$
declare uid uuid:='c2000000-0000-4000-8000-000000000001';cap text:=repeat('receipt-quota-fixture-',3);c jsonb;j jsonb;payload jsonb;
begin
 perform public.mail_worker(cap,'connect',jsonb_build_object('user_id',uid,'email_address','receipt-quota-qa@example.invalid','ciphertext','fixture'));
 update public.mail_sync_settings set retry_not_before=now()+interval '1 hour',last_error='ai_rate_limit' where user_id=uid;
 if not (public.mail_worker(cap,'due','{}') @> to_jsonb(array[uid])) then raise exception 'QA quota blocked receipt-only due';end if;
 c:=public.mail_worker(cap,'claim',jsonb_build_object('user_id',uid,'trigger','manual'));
 if c->>'state'<>'claimed' then raise exception 'QA quota blocked receipt-only claim';end if;
 j:=public.mail_worker(cap,'jobs',jsonb_build_object('user_id',uid,'trigger','manual'));
 if jsonb_array_length(j)<>1 or j->0->>'status'<>'found' or (j->0->>'receipt_company_candidates')::int<>1 then raise exception 'QA receipt-only job filter/context failed';end if;
 payload:=jsonb_build_object('user_id',uid,'run_id',c->>'run_id','application_id','c2000000-0000-4000-8000-000000000002',
 'expected_company','Cisco','expected_title','Software Engineer','expected_job_id',null,'matches',jsonb_build_array(jsonb_build_object('message_key',repeat('e',64),'message_uid',42,'received_at','2026-11-02T17:09:50+00:00','category','confirmation','confidence',1,'suggested_status','applied','receipt_valid',true,'evidence',jsonb_build_array('Thank you for taking the first step towards a career at Cisco by applying!'))));
 perform public.mail_worker(cap,'record',payload);
 if not exists(select 1 from public.applications where id='c2000000-0000-4000-8000-000000000002' and status='applied' and receipt_confirmed_at is not null and applied_at='2026-11-02T17:09:50+00:00'::timestamptz) then raise exception 'QA receipt was not applied';end if;
 perform public.mail_worker(cap,'finish',payload||'{"status":"success","trigger":"manual"}');
 c:=public.mail_worker(cap,'claim',jsonb_build_object('user_id',uid,'trigger','manual','application_id','c2000000-0000-4000-8000-000000000003'));
 if c->>'state'<>'cooldown' then raise exception 'QA Applied tracking bypassed AI cooldown';end if;
end $$;
rollback;
