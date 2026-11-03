import sys,time,unittest,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,Mock
from cryptography.fernet import Fernet
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from services import match_preview,mail_sync
from services.groq_client import AIError
from routers.applications import save_with_preview

class PreviewTests(unittest.TestCase):
 def setUp(self):
  self.settings=SimpleNamespace(mail_encryption_key=SimpleNamespace(get_secret_value=lambda:Fernet.generate_key().decode()))
  self.key=Fernet.generate_key().decode();self.settings.mail_encryption_key.get_secret_value=lambda:self.key
  self.patch=patch.object(match_preview,'get_settings',return_value=self.settings);self.patch.start();self.addCleanup(self.patch.stop)
  self.resume={'id':'resume','content_hash':'a'*64};self.analysis={'match_score':73,'suggestions':['Truthful suggestion']}
 def test_owner_and_inputs_are_bound_and_token_is_private(self):
  token=match_preview.issue('owner',self.resume,'job',self.analysis)
  self.assertNotIn('Truthful',token)
  self.assertEqual(match_preview.verify(token,'owner','resume','job')['analysis'],self.analysis)
  for args in [('other','resume','job'),('owner','other','job'),('owner','resume','edited')]:
   with self.assertRaises(AIError):match_preview.verify(token,*args)
  with self.assertRaises(AIError):match_preview.verify(token[:-3]+'abc','owner','resume','job')
 def test_expired_token_rejected(self):
  raw={'owner':'owner','resume_id':'resume','jd_hash':'x','analysis':self.analysis}
  token=match_preview.cipher().encrypt_at_time(json.dumps(raw).encode(),int(time.time())-3601).decode()
  with self.assertRaises(AIError):match_preview.verify(token,'owner','resume','job')
 def test_saving_uses_verified_analysis_in_one_rpc_without_ai(self):
  token=match_preview.issue('owner',self.resume,'job',self.analysis);db=Mock()
  save_with_preview(db,'owner',None,{'selected_resume_id':'resume','job_description':'job'},token)
  name,args=db.rpc.call_args.args
  self.assertEqual(name,'save_application_with_recommendation');self.assertEqual(args['p_analysis'],self.analysis)
  self.assertEqual(args['p_expected_hash'],'a'*64)
 def test_foreign_preview_never_reaches_database(self):
  token=match_preview.issue('owner',self.resume,'job',self.analysis);db=Mock()
  with self.assertRaises(AIError):save_with_preview(db,'other',None,{'selected_resume_id':'resume','job_description':'job'},token)
  db.rpc.assert_not_called()

class SyncRetryTests(unittest.TestCase):
 def test_rate_limit_preserves_retry_delay_and_last_successful_page(self):
  calls=[]
  def worker(action,**payload):
   calls.append((action,payload))
   if action=='claim':return {'state':'claimed','run_id':'run','email_address':'fake','ciphertext':'fake'}
   if action=='jobs':return [{'id':'job','status':'found'}]
   return {}
  first={'matches':[],'has_more':True,'next_before_uid':42}
  with patch.object(mail_sync,'worker',side_effect=worker),patch.object(mail_sync,'decrypt_password',return_value='fake'),patch.object(mail_sync,'run_mail_workflow',side_effect=[first,AIError('limited',429,3600)]):
   result=mail_sync.sync_account('owner')
  self.assertEqual(result['status'],'failed')
  record=next(p for a,p in calls if a=='record');self.assertEqual(record['before_uid'],42);self.assertTrue(record['checkpoint_valid'])
  self.assertEqual(calls[-1][1]['retry_after'],3600)
 def test_cooldown_does_not_read_inbox_or_create_more_work(self):
  with patch.object(mail_sync,'worker',return_value={'state':'cooldown','retry_after':600}) as worker,patch.object(mail_sync,'run_mail_workflow') as read:
   self.assertEqual(mail_sync.sync_account('owner')['state'],'cooldown');read.assert_not_called();self.assertEqual(worker.call_count,1)

 def test_short_provider_retry_does_not_restart_background_flood(self):
  calls=[]
  def worker(action,**payload):
   calls.append((action,payload))
   if action=='claim':return {'state':'claimed','run_id':'run','email_address':'fake','ciphertext':'fake'}
   if action=='jobs':return [{'id':'job','status':'found'}]
   return {}
  with patch.object(mail_sync,'worker',side_effect=worker),patch.object(mail_sync,'decrypt_password',return_value='fake'),patch.object(mail_sync,'run_mail_workflow',side_effect=AIError('limited',429,60)):
   mail_sync.sync_account('owner')
  self.assertEqual(calls[-1][1]['retry_after'],900)
