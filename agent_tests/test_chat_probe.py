import contextlib,io,json,os,tempfile,types,unittest
from pathlib import Path
from unittest.mock import patch
from gam_agent import chat_probe
from gam_agent.chat_worker import SiteError

class ProbeTests(unittest.TestCase):
 def test_read_only_probe_reports_status_without_secrets_or_job_claims(self):
  with tempfile.TemporaryDirectory() as tmp:
   def connected(config,root):
    Path(root,'chat-inventory-catalog.json').write_text(json.dumps({'network_code':'123','ad_units':[]}))
   class FakeSite:
    def __init__(self,*args):pass
    def json(self,method,path):
     assert method=='GET' and path.startswith('/jobs/00000000')
     raise SiteError(404)
   response=unittest.mock.MagicMock();response.__enter__.return_value.status=200
   output=io.StringIO()
   with patch.dict(os.environ,{'CAMPAIGN_CONFIG_JSON':'{}','AGENT_WORKDIR':tmp,'OPENAI_MODEL':'example-model','OPENAI_API_KEY':'secret-must-not-print','CAMPAIGN_SITE_URL':'https://example.chatgpt.site','CAMPAIGN_SITE_SERVICE_TOKEN':'other-secret'}),patch.dict('sys.modules',{'certifi':types.SimpleNamespace(where=lambda:None)}),patch.object(chat_probe,'connection_check',connected),patch.object(chat_probe,'Site',FakeSite),patch.object(chat_probe.ssl,'create_default_context'),patch.object(chat_probe.urllib.request,'urlopen',return_value=response),patch.object(chat_probe.subprocess,'run',return_value=types.SimpleNamespace(returncode=0)),contextlib.redirect_stdout(output):
    checks=chat_probe.probe()
   self.assertEqual(checks,{'gam':'verified_read_only','openai':'verified','private_chat':'verified','chrome':'installed'});self.assertNotIn('secret-must-not-print',output.getvalue());self.assertNotIn('other-secret',output.getvalue())
