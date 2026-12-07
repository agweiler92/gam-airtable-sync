import os,subprocess,sys,unittest

class SetupModeTests(unittest.TestCase):
 def test_setup_mode_waits_without_booking_or_exposing_secrets(self):
  env={**os.environ,'CAMPAIGN_WORKER_ENABLED':'false','OPENAI_API_KEY':'test-value-must-not-appear'}
  p=subprocess.Popen([sys.executable,'-m','gam_agent.chat_bootstrap'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
  try:
   try:out,err=p.communicate(timeout=.5)
   except subprocess.TimeoutExpired:p.terminate();out,err=p.communicate(timeout=3)
  finally:
   if p.poll() is None:p.kill();p.wait()
  self.assertEqual(p.returncode,0,err);self.assertIn('Setup pending:',out);self.assertIn('CAMPAIGN_WORKER_ENABLED=true',out);self.assertNotIn('test-value-must-not-appear',out+err)
