import sys,email,unittest
from pathlib import Path
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from services.imap_client import _extract_body,authenticated_sender_domains
from services.mail_receipts import explicit_receipts
from services.mail_workflow import run_mail_workflow
APP={'status':'found','company':'Cisco','job_title':'Software Engineer','job_id':'linkedin-123',
 'application_url':'https://www.linkedin.com/jobs/view/123','created_at':'2026-11-02T17:10:12+00:00','submitted_at':None,'receipt_company_candidates':1}
TEXT="Thank you for taking&nbsp;the&nbsp;first step towards&nbsp;a&nbsp;career at&nbsp;Cisco&nbsp;by applying! We're keen to learn more about you."

def fixture():
 raw=('From: Cisco <hiring@jobalerts.cisco.com>\r\nSubject: Your Cisco Journey Begins Here\r\nAuthentication-Results: mx.google.com; dkim=pass header.i=@jobalerts.cisco.com; dmarc=pass header.from=jobalerts.cisco.com\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'+TEXT).encode()
 parsed=email.message_from_bytes(raw)
 return {'uid':42,'subject':str(parsed['Subject']),'sender':str(parsed['From']),'body_text':_extract_body(parsed),
 'received_at':'2026-11-02T17:09:50+00:00','authenticated_domains':authenticated_sender_domains(parsed)}

class CiscoReceiptTests(unittest.TestCase):
 def test_entities_decoded_and_signed_template_qualifies_without_inventing_role(self):
  mail=fixture();self.assertNotIn('&nbsp;',mail['body_text'])
  match=explicit_receipts(APP,[mail])[0]
  self.assertIsNone(match['job_title']);self.assertIsNone(match['job_id'])
 def test_new_creation_fallback_requires_authenticated_first_party_domain(self):
  mail=fixture()
  for changes in [{'authenticated_domains':[]},{'authenticated_domains':['sendgrid.info']},
   {'sender':'Cisco <hiring@jobalerts.cisco.com.evil.test>','authenticated_domains':['evil.test']}]:
   self.assertEqual(explicit_receipts(APP,[mail|changes]),[])
 def test_ambiguous_or_old_generic_receipt_is_not_applied(self):
  mail=fixture()
  self.assertEqual(explicit_receipts(APP|{'receipt_company_candidates':2},[mail]),[])
  for date in ['2026-11-01T17:09:50+00:00','2026-11-03T17:30:00+00:00',None]:
   self.assertEqual(explicit_receipts(APP,[mail|{'received_at':date}]),[])
 def test_lookalike_body_authentication_claims_do_not_verify_sender(self):
  parsed=email.message_from_string('Authentication-Results: evil.test; dkim=pass header.i=@jobalerts.cisco.com\n\nmx.google.com; dkim=pass header.i=@jobalerts.cisco.com')
  self.assertEqual(authenticated_sender_domains(parsed),[])
  parsed=email.message_from_string('Authentication-Results: mx.google.com; dkim=fail header.i=@jobalerts.cisco.com\nAuthentication-Results: mx.google.com; dkim=pass header.i=@jobalerts.cisco.com\n\n')
  self.assertEqual(authenticated_sender_domains(parsed),[])
 def test_confirmation_scan_never_calls_ai_even_for_unmatched_mail(self):
  for mail in [fixture(),fixture()|{'body_text':'Cisco invites you to apply for future opportunities.'}]:
   fetch=Mock(return_value={'messages':[mail],'has_more':False,'next_before_uid':None})
   with patch('services.mail_workflow.match_mail_for_job',side_effect=AssertionError('No AI for Found')):
    page=run_mail_workflow(APP,'fake','fake',fetcher=fetch)
   self.assertEqual(len(page['matches']),1 if 'invites' not in mail['body_text'] else 0)

 def test_found_confirmation_finishes_without_older_mail_cursor(self):
  from services import mail_sync
  calls=[]
  def worker(action,**payload):
   calls.append((action,payload))
   if action=='claim':return {'state':'claimed','run_id':'run','email_address':'fake','ciphertext':'fake'}
   if action=='jobs':return [APP|{'id':'job'}]
   return {}
  result={'matches':explicit_receipts(APP,[fixture()]),'has_more':True,'next_before_uid':41}
  with patch.object(mail_sync,'worker',side_effect=worker),patch.object(mail_sync,'decrypt_password',return_value='fake'),patch.object(mail_sync,'run_mail_workflow',return_value=result):
   self.assertEqual(mail_sync.sync_account('owner')['status'],'success')
  record=next(p for a,p in calls if a=='record');self.assertIsNone(record['before_uid'])
