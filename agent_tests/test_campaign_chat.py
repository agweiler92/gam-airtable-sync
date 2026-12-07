import copy,hashlib,json,os,tempfile,unittest
from datetime import date,datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
from PIL import Image
from gam_agent.campaign_chat import validate_campaign,inspect_asset,line_payload,book_campaign,NeedsInput,default_order_name
from gam_agent.chat_worker import Worker,Site,public_plan
from gam_agent.state import Journal

NOW=datetime(2026,11,20,12,tzinfo=ZoneInfo('America/Los_Angeles'))
CONFIG={'network_code':'1234567','api_version':'v202608','timezone':'America/Los_Angeles','default_trafficker_id':5,'site_inventory':{'Example News':{'ad_unit_ids':['77']}},'preview_url_pools':{'Example News':['https://www.example.org/city']}}
def brief(asset):
 return {'intent':'create','campaign_name':'Winter Arts','advertiser_id':123,'advertiser_name':'Arts Center','create_advertiser':False,'order_id':456,'order_name':'Winter Arts','create_order':False,'activate':True,'questions':[],'excluded_asset_ids':[],
 'line_items':[{'name':'Winter Arts banners','sites':['Example News'],'line_item_type':'STANDARD','impressions':50000,'percentage':None,'cpm':12.50,'currency':'USD','start_date':'2027-12-01','start_time':None,'start_immediately':False,'end_date':'2027-12-14','end_time':None,'creatives':[{'asset_id':asset['id'],'destination_url':'https://example.org/events'}]}]}
def job(asset):return {'id':'job-1','claim':'claim-1','status':'planning','automatic':True,'created_at':'2026-11-20T20:00:00+00:00','messages':[{'role':'user','content':'Book this campaign','at':'2026-11-20T20:00:00+00:00'}],'assets':[{'id':asset['id'],'name':asset['name']}]}
class GAM:
 def __init__(self,fail=False):self.calls=[];self.fail=fail
 def serialize(self,x):return x
 def service(self,n):self.which=n;return self
 def getCurrentNetwork(self):return {'networkCode':'1234567','effectiveRootAdUnitId':'1','currencyCode':'USD'}
 def find(self,s,m,q):
  if s=='CompanyService':return [{'id':123,'name':'Arts Center','type':'ADVERTISER','isActive':True}]
  if s=='OrderService' and 'id = 456' in q:return [{'id':456,'name':'Winter Arts','advertiserId':123,'status':'APPROVED'}]
  return []
 def one(self,s,m,q):return {'id':77,'status':'ACTIVE' if s=='InventoryService' else 'READY'}
 def create_line_item(self,p):self.calls.append(('line',p));return {'id':700}
 def create_creative(self,p):
  self.calls.append(('creative',p))
  if self.fail:raise RuntimeError('simulated lost provider response')
  return {'id':800+len(self.calls)}
 def associate(self,*args):self.calls.append(('associate',args))
 def getPreviewUrl(self,line,creative,page):return page+'?google_preview=test&creativeId='+str(creative)
 def performLineItemAction(self,*args):self.calls.append(('line_action',args))
 def performOrderAction(self,*args):self.calls.append(('order_action',args))
 def createOrders(self,p):self.calls.append(('order',p));return [{'id':999}]
class ChatTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);path=self.root/'banner.png';Image.new('RGB',(728,90),'red').save(path)
  self.asset=inspect_asset(path,'asset-1','banner.png');self.raw=brief(self.asset);self.job=job(self.asset)
  self.journal=Journal(self.root/'journal.sqlite3')
 def tearDown(self):self.journal.db.close();self.temp.cleanup()
 def valid(self):return validate_campaign(self.raw,[self.asset],CONFIG,self.job,NOW)
 def test_general_campaign_has_no_red_oak_defaults_and_keeps_paths(self):
  p=self.valid();self.assertEqual(p['status'],'ready');l=p['line_items'][0];self.assertEqual(l['impressions'],50000);self.assertEqual(l['creatives'][0]['asset']['path'],self.asset['path']);self.assertNotIn('path',public_plan(p)['line_items'][0]['creatives'][0]['asset'])
  payload=line_payload(l,456,'key',['77'],CONFIG);self.assertEqual(payload['costPerUnit']['microAmount'],12500000);self.assertEqual(payload['creativePlaceholders'][0]['size']['width'],728)
 def test_defaults_fill_rate_name_and_shared_url_without_multiplying_goal(self):
  line=self.raw['line_items'][0];line.update(cpm=None,currency=None,name='')
  self.raw['shared_destination_url']='https://example.org/shared'
  line['creatives']=[{'asset_id':self.asset['id'],'destination_url':''}]
  p=self.valid();self.assertEqual(p['status'],'ready');line=p['line_items'][0]
  self.assertEqual((line['cpm'],line['currency'],line['name']),(8,'USD','Example News'))
  self.assertEqual(line['creatives'][0]['destination_url'],'https://example.org/shared')
  self.assertEqual(line['impressions'],50000)
 def test_explicit_zero_rate_name_and_creative_url_override_are_preserved(self):
  self.raw['shared_destination_url']='https://example.org/shared';line=self.raw['line_items'][0];line.update(cpm=0,name='Custom name')
  p=self.valid();self.assertEqual(p['line_items'][0]['cpm'],0);self.assertEqual(p['line_items'][0]['name'],'Custom name')
  self.assertEqual(p['line_items'][0]['creatives'][0]['destination_url'],'https://example.org/events')
 def test_impression_goal_is_shared_across_creatives(self):
  self.raw['line_items'][0]['creatives']*=2;p=self.valid();self.assertEqual(line_payload(p['line_items'][0],456,'k',['77'],CONFIG)['primaryGoal']['units'],50000)
 def test_missing_terms_and_unknown_site_hold_before_writes(self):
  line=self.raw['line_items'][0];line.update(cpm=None,impressions=None,end_date=None,sites=['Unknown']);p=self.valid();self.assertEqual(p['status'],'needs_input');g=GAM()
  with self.assertRaises(NeedsInput):book_campaign(p,CONFIG,self.journal,g)
  self.assertEqual(g.calls,[])
 def test_no_two_week_date_default(self):
  self.raw['line_items'][0]['end_date']=None;self.assertEqual(self.valid()['status'],'needs_input')
 def test_old_start_now_does_not_roll_forward(self):
  self.raw['line_items'][0]['start_immediately']=True;self.job['messages'][0]['at']='2026-11-19T20:00:00+00:00';self.assertEqual(self.valid()['status'],'needs_input')
 def test_sponsorship_requires_cap_and_whole_percentage(self):
  l=self.raw['line_items'][0];l.update(line_item_type='SPONSORSHIP',percentage=50,impressions=None);self.assertEqual(self.valid()['status'],'needs_input');l['impressions']=90000;p=self.valid();self.assertEqual(p['status'],'ready');self.assertEqual(line_payload(p['line_items'][0],456,'k',['77'],CONFIG)['secondaryGoals'][0]['units'],90000)
 def test_duplicate_booking_returns_journal_without_new_writes(self):
  g=GAM();p=self.valid();a=book_campaign(p,CONFIG,self.journal,g);n=len(g.calls);b=book_campaign(p,CONFIG,self.journal,g);self.assertEqual(len(g.calls),n);self.assertEqual(a['line_items'],b['line_items']);self.assertFalse(any(c[0]=='order_action' for c in g.calls));self.assertEqual([c[1][0]['xsi_type'] for c in g.calls if c[0]=='line_action'],['ReserveLineItems','ActivateLineItems'])
 def test_partial_gam_failure_is_held_without_automatic_recreation(self):
  g=GAM(fail=True);p=self.valid()
  with self.assertRaises(RuntimeError):book_campaign(p,CONFIG,self.journal,g)
  n=len(g.calls)
  with self.assertRaises(NeedsInput):book_campaign(p,CONFIG,self.journal,g)
  self.assertEqual(n,len(g.calls));self.assertEqual(self.journal.get('chat:'+p['request_key'])['status'],'needs_reconciliation')
 def test_changed_asset_stops_before_any_gam_write(self):
  p=self.valid();Path(self.asset['path']).write_bytes(b'changed');g=GAM()
  with self.assertRaises(NeedsInput):book_campaign(p,CONFIG,self.journal,g)
  self.assertEqual(g.calls,[])
 def test_unknown_asset_or_external_target_blocked(self):
  self.raw['line_items'][0]['creatives'][0]['asset_id']='invented';self.assertEqual(self.valid()['status'],'needs_input')
  with self.assertRaises(ValueError):Site('https://evil.example','token')
 def test_new_order_is_approved_only_after_its_creatives_exist(self):
  self.raw.update(create_order=True,order_id=None,order_name='Unique new flight');p=self.valid();g=GAM();r=book_campaign(p,CONFIG,self.journal,g)
  self.assertEqual(r['order_id'],999);actions=[c[0] for c in g.calls];self.assertLess(actions.index('associate'),actions.index('order_action'));self.assertFalse(g.calls[actions.index('order_action')][1][0]['skipInventoryCheck'])
 def test_existing_order_name_and_id_must_agree(self):
  self.raw['order_name']='Another flight';g=GAM()
  with self.assertRaises(NeedsInput):book_campaign(self.valid(),CONFIG,self.journal,g)
  self.assertEqual(g.calls,[])
 def test_worker_dry_run_never_books(self):
  p=self.valid();a=self.asset;j=self.job;j['status']='planning';j['id']='job-1'
  class FakeSite:
   def __init__(self):self.patches=[]
   def patch(self,j,status,**kw):self.patches.append((status,kw))
   def call(inner,*args):
    from types import SimpleNamespace
    return SimpleNamespace(content=Path(a['path']).read_bytes())
  site=FakeSite();g=GAM();w=Worker(CONFIG,self.root,site,g,mode='dry-run',extractor=lambda *_:self.raw)
  try:w.process(j)
  finally:w.journal.db.close()
  self.assertEqual(site.patches[-1][0],'draft');self.assertEqual(g.calls,[])
 def test_draft_mode_never_resumes_a_pending_booking(self):
  class FakeSite:
   def __init__(self):self.updates=[]
   def patch(self,j,status,**data):self.updates.append((status,data))
  site=FakeSite();g=GAM();w=Worker(CONFIG,self.root,site,g,mode='dry-run')
  try:
   request=copy.deepcopy(self.job);request['status']='booking'
   with patch('gam_agent.chat_worker.book_campaign') as book:
    w.process(request);book.assert_not_called()
   self.assertEqual(g.calls,[]);self.assertEqual(site.updates[-1][0],'blocked')
  finally:w.journal.db.close()
 def test_worker_live_flow_returns_verified_screenshot_references(self):
  a=self.asset;j=self.job
  class FakeSite:
   def __init__(self):self.patches=[]
   def patch(self,j,status,**kw):self.patches.append((status,kw))
   def call(inner,*args):
    from types import SimpleNamespace
    return SimpleNamespace(content=Path(a['path']).read_bytes())
   def json(inner,*args,**kw):return {'id':'uploaded'}
  def capture(*args,**kw):return [{'publication':'Example News','status':'captured','page_image':a['path'],'ad_image':a['path'],'full_page_image':a['path']}]
  site=FakeSite();g=GAM();w=Worker(CONFIG,self.root,site,g,mode='live',extractor=lambda *_:self.raw,capture=capture)
  try:
   with patch.dict(os.environ,{'CAMPAIGN_PROOF_MODE':'screenshots'}):w.process(j)
  finally:w.journal.db.close()
  self.assertEqual([p[0] for p in site.patches],['booking','capturing','complete']);result=site.patches[-1][1]['results'];self.assertEqual(result['line_items'][0]['id'],700);self.assertTrue(result['screenshots'][0]['page_asset_id'])

 def test_live_booking_returns_preview_links_without_calling_capture(self):
  a=self.asset
  class FakeSite:
   def __init__(self):self.patches=[]
   def patch(self,j,status,**kw):self.patches.append((status,kw))
   def call(self,*args):
    from types import SimpleNamespace
    return SimpleNamespace(content=Path(a['path']).read_bytes())
  site=FakeSite();g=GAM();w=Worker(CONFIG,self.root,site,g,mode='live',extractor=lambda *_:self.raw,capture=lambda *a,**k:self.fail('Screenshot capture must not run'))
  try:
   with patch.dict(os.environ,{'CAMPAIGN_PROOF_MODE':'preview_links'}):w.process(self.job)
  finally:w.journal.db.close()
  self.assertEqual(site.patches[-1][0],'complete');result=site.patches[-1][1]['results']
  self.assertEqual(len(result['preview_links']),1);self.assertTrue(result['preview_coverage']['complete'])
  self.assertNotIn('screenshots',result)

 def test_existing_booking_preview_refresh_never_books_again(self):
  class FakeSite:
   def __init__(self):self.patches=[]
   def patch(self,j,status,**kw):self.patches.append((status,kw))
  site=FakeSite();g=GAM();w=Worker(CONFIG,self.root,site,g,mode='live')
  saved=self.root/'chat-plans'/(self.job['id']+'.json');saved.parent.mkdir();saved.write_text(json.dumps(self.valid()))
  request=copy.deepcopy(self.job);request.update(status='capturing',proof_mode='preview_links',results={'line_items':[{'id':700,'name':'Already booked','sites':['Example News'],'creatives':[{'id':800,'asset_id':self.asset['id'],'name':'Existing ad'}]}]})
  try:
   with patch('gam_agent.chat_worker.book_campaign') as book:
    w.process(request);book.assert_not_called()
  finally:w.journal.db.close()
  self.assertEqual(g.calls,[]);self.assertEqual(site.patches[-1][0],'complete')

if __name__=='__main__':unittest.main()

class GeneralCaptureTests(unittest.TestCase):
 def test_non_spotlight_dimensions_verify_without_accepting_wrong_sizes(self):
  import io
  from gam_agent.capture_support import CreativeImageVerifier
  def png(size):
   out=io.BytesIO();Image.new('RGB',size,'navy').save(out,format='PNG');return out.getvalue()
  class Response:
   status=200
   def __init__(self,data):self.data=data
   def body(self):return self.data
  class Request:
   def __init__(self,data):self.data=data
   def get(self,*a,**kw):return Response(self.data)
  v=CreativeImageVerifier(png((728,90)),'https://ads.example.org/original')
  self.assertTrue(v.matches('https://ads.example.org/preview',Request(png((728,90)))))
  self.assertFalse(v.matches('https://ads.example.org/other',Request(png((300,600)))))
 def test_chat_upload_fallback_requires_matching_gam_ids_marker_and_hash(self):
  from types import SimpleNamespace
  from gam_agent.capture_support import expected_creative_bytes
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);(root/'chat-results').mkdir();(root/'chat-plans').mkdir();asset=root/'original.png';Image.new('RGB',(728,90),'red').save(asset);data=asset.read_bytes()
   key='abc';marker='campaign-chat:'+hashlib.sha256((key+':0').encode()).hexdigest()
   (root/'chat-results'/'job.json').write_text(json.dumps({'line_items':[{'id':11,'creatives':[{'id':22,'asset_id':'asset'}]}]}))
   (root/'chat-plans'/'job.json').write_text(json.dumps({'request_key':key,'line_items':[{'creatives':[{'asset_id':'asset','asset':{'path':str(asset),'sha256':hashlib.sha256(data).hexdigest()}}]}]}))
   gam=SimpleNamespace(asset_url=None,external_id=marker,line=11,creative=22)
   self.assertEqual(expected_creative_bytes(gam,root,None),(data,'original_chat_upload'))
   gam.creative=23
   with self.assertRaises(ValueError):expected_creative_bytes(gam,root,None)

class OrderNamingTests(unittest.TestCase):
 def test_order_name_formats(self):
  for advertiser,start,end,expected in [
   ('Vance Refrigeration','2026-12-01','2027-01-31','VR | December 2026 - January 2027'),
   ('Vance Refrigeration','2027-11-01','2027-12-31','VR | November - December 2027'),
   ('Acme','2027-12-01','2027-12-14','Acme | December 2027'),
   ('Arts & Culture','2027-12-01','2027-12-14','AC | December 2027')]:
   with self.subTest(advertiser=advertiser,start=start):self.assertEqual(default_order_name(advertiser,date.fromisoformat(start),date.fromisoformat(end)),expected)
 def test_numeric_advertiser_id_is_never_used_as_a_name(self):
  self.assertIsNone(default_order_name('12345',date(2027,1,1),date(2027,1,31)))
 def test_multiple_flights_and_explicit_orders(self):
  raw=brief({'id':'a'});request=job({'id':'a','name':'banner.png'})
  raw.update(create_order=True,order_id=None,order_name=None,advertiser_name='Vance Refrigeration')
  raw['line_items'][0].update(start_date='2026-12-01',end_date='2027-01-14')
  raw['line_items'].append(copy.deepcopy(raw['line_items'][0]));raw['line_items'][1].update(start_date='2027-02-01',end_date='2027-02-14')
  self.assertEqual(validate_campaign(raw,[],CONFIG,request,NOW)['order_name'],'VR | December 2026 - February 2027')
  raw['order_name']='Custom order';self.assertEqual(validate_campaign(raw,[],CONFIG,request,NOW)['order_name'],'Custom order')
  raw.update(create_order=False,order_name=None);self.assertIsNone(validate_campaign(raw,[],CONFIG,request,NOW)['order_name'])
 def test_start_now_uses_request_pacific_day(self):
  raw=brief({'id':'a'});request=job({'id':'a','name':'banner.png'})
  request['messages'][0]['at']='2027-02-01T02:00:00Z'
  raw.update(create_order=True,order_id=None,order_name=None,advertiser_name='Vance Refrigeration')
  raw['line_items'][0].update(start_immediately=True,end_date='2027-02-14')
  now=datetime(2027,1,31,18,tzinfo=ZoneInfo('America/Los_Angeles'))
  self.assertEqual(validate_campaign(raw,[],CONFIG,request,now)['order_name'],'VR | January - February 2027')
 def test_id_only_advertiser_name_lookup_precedes_booking(self):
  with tempfile.TemporaryDirectory() as directory:
   root=Path(directory);image=root/'banner.png';Image.new('RGB',(728,90),'red').save(image)
   asset=inspect_asset(image,'a','banner.png');raw=brief(asset);raw.update(create_order=True,order_id=None,order_name=None,advertiser_name=None)
   class FakeSite:
    def __init__(self):self.patches=[]
    def patch(self,j,status,**data):self.patches.append((status,data))
    def call(self,*args):
     from types import SimpleNamespace
     return SimpleNamespace(content=image.read_bytes())
   gam=GAM();site=FakeSite();lookups=[]
   def one(service,method,query):lookups.append((service,query));return {'id':123,'name':'Vance Refrigeration','type':'ADVERTISER'}
   gam.one=one
   worker=Worker(CONFIG,root,site,gam,mode='dry-run',extractor=lambda *_:raw)
   try:worker.process(job(asset))
   finally:worker.journal.db.close()
   self.assertEqual(lookups,[('CompanyService','WHERE id = 123')]);self.assertEqual(gam.calls,[])
   self.assertEqual(site.patches[-1][1]['plan']['order_name'],'VR | December 2027')
