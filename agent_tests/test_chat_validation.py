import json,os,tempfile,types,unittest,uuid
from unittest.mock import patch
from gam_agent.chat_validation import ReadOnlyGAM
from gam_agent.gam import GAM
from gam_agent.browserless_validation import run_browserless_test

class ReadOnlyValidationTests(unittest.TestCase):
 def test_gam_writes_are_blocked(self):
  gam=object.__new__(ReadOnlyGAM)
  for method,args in [('create_line_item',({},)),('create_creative',({},)),('associate',(1,2))]:
   with self.assertRaises(RuntimeError):getattr(gam,method)(*args)
  class Live:
   def getCurrentNetwork(self):return {'networkCode':'test'}
  with patch.object(GAM,'service',return_value=Live()):
   service=gam.service('NetworkService');self.assertEqual(service.getCurrentNetwork(),{'networkCode':'test'})
   with self.assertRaises(RuntimeError):service.createOrders([{}])

 def test_browserless_test_refuses_enabled_bookings(self):
  with patch.dict(os.environ,{'CAMPAIGN_WORKER_ENABLED':'true'}),patch('gam_agent.browserless_validation.Site') as site:
   with self.assertRaisesRegex(ValueError,'Disable bookings'):run_browserless_test()
   site.assert_not_called()

 def test_completed_browserless_test_does_not_consume_another_session(self):
  cfg={'validation':{'run_id':str(uuid.uuid4()),'owner':str(uuid.uuid4()),'line_item_id':1,'creative_id':2}}
  with tempfile.TemporaryDirectory() as tmp:
   env={'CAMPAIGN_WORKER_ENABLED':'false','BROWSER_PROVIDER':'browserless','CAMPAIGN_CONFIG_JSON':json.dumps(cfg),'AGENT_WORKDIR':tmp,'CAMPAIGN_SITE_URL':'https://example.chatgpt.site','CAMPAIGN_SITE_SERVICE_TOKEN':'private-token'}
   with patch.dict(os.environ,env,clear=True),patch('gam_agent.browserless_validation.Site') as site,patch('gam_agent.browserless_validation.capture_pools') as capture:
    site.return_value.json.return_value={'job':{'results':{'browserless_test_finished':True}}}
    run_browserless_test()
    capture.assert_not_called();site.return_value.patch.assert_not_called()

 def test_unverified_creative_never_uploads_a_screenshot(self):
  cfg={'validation':{'run_id':str(uuid.uuid4()),'owner':str(uuid.uuid4()),'line_item_id':1,'creative_id':2},'preview_url_pools':{'Example':['https://publication.example/arts']}}
  with tempfile.TemporaryDirectory() as tmp:
   env={'CAMPAIGN_WORKER_ENABLED':'false','BROWSER_PROVIDER':'browserless','CAMPAIGN_CONFIG_JSON':json.dumps(cfg),'AGENT_WORKDIR':tmp,'CAMPAIGN_SITE_URL':'https://example.chatgpt.site','CAMPAIGN_SITE_SERVICE_TOKEN':'private-token'}
   with patch.dict(os.environ,env,clear=True),patch('gam_agent.browserless_validation.Site') as site,patch('gam_agent.browserless_validation.capture_pools',return_value=[{'status':'not_observed','reason':'Expected creative not verified'}]):
    site.return_value.json.return_value={'job':{'id':cfg['validation']['run_id'],'claim':'test-claim','results':{'draft_status':'ready','screenshots':[]}}}
    run_browserless_test()
    self.assertEqual(site.return_value.json.call_count,1)  # Validation report lookup only, no image uploads.
    last=site.return_value.patch.call_args
    self.assertEqual(last.args[1],'partial')
    self.assertEqual(last.kwargs['results']['draft_status'],'ready')
    self.assertEqual(last.kwargs['results']['screenshots'],[])
    self.assertEqual(last.kwargs['results']['gam_writes'],0)
