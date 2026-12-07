"""Explicit read-only draft and screenshot validation using an existing creative."""
import copy,json,os,uuid
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from .gam import GAM
from .chat_worker import Site,public_plan,summary
from .campaign_chat import inspect_asset,extract_campaign,validate_campaign,line_payload
from .preview_capture import PreviewGAM,capture_pools,write_json
from .capture_support import expected_creative_bytes
from .browser_provider import launch_browser,close_browser

class ReadOnlyGAM(GAM):
    def service(self,name):
        live=super().service(name)
        class ReadOnly:
            def __getattr__(self,method):
                if not method.startswith('get'):raise RuntimeError('Validation prohibits GAM mutations')
                return getattr(live,method)
        return ReadOnly()
    def create_line_item(self,*a,**kw):raise RuntimeError('Validation prohibits GAM mutations')
    def create_creative(self,*a,**kw):raise RuntimeError('Validation prohibits GAM mutations')
    def associate(self,*a,**kw):raise RuntimeError('Validation prohibits GAM mutations')

def run_validation():
    if os.getenv('CAMPAIGN_WORKER_ENABLED','false').lower()=='true':raise ValueError('Disable bookings before validation')
    cfg=json.loads(os.environ['CAMPAIGN_CONFIG_JSON']);v=cfg['validation'];root=Path(os.environ['AGENT_WORKDIR'])
    run_id=str(uuid.UUID(v['run_id']));owner=str(uuid.UUID(v['owner']));line_id=int(v['line_item_id']);creative_id=int(v['creative_id'])
    site=Site(os.environ['CAMPAIGN_SITE_URL'],os.environ['CAMPAIGN_SITE_SERVICE_TOKEN'])
    job=site.json('POST','/validation',json={'id':run_id,'owner':owner})['job']
    if job['status'] in ('draft','partial') and job.get('results',{}).get('validation_finished'):
        print('CAMPAIGN_VALIDATION already finished: '+run_id,flush=True);return
    results={'validation':True,'gam_writes':0,'screenshots':[],'capture_failures':[],'source_line_item_id':line_id,'source_creative_id':creative_id}
    gam=ReadOnlyGAM(cfg);art=gam.one('CreativeService','getCreativesByStatement','WHERE id = '+str(creative_id))
    advertiser=gam.one('CompanyService','getCompaniesByStatement','WHERE id = '+str(art['advertiserId']))
    try:
        print('CAMPAIGN_VALIDATION downloading existing creative',flush=True)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as engine:
            browser=launch_browser(engine,headed=True)
            try:data,_=expected_creative_bytes(PreviewGAM(cfg,line_id,creative_id),root,browser)
            finally:close_browser(browser)
        path=root/'validation-assets'/(run_id+'.image');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
        asset=inspect_asset(path,str(uuid.uuid5(uuid.NAMESPACE_URL,run_id+':creative')),'validation-creative.gif')
        now=datetime.now(ZoneInfo(cfg['timezone']));start=(now.date()+timedelta(days=7)).isoformat();end=(now.date()+timedelta(days=20)).isoformat()
        names=list(cfg['site_inventory'])
        content=('Prepare a draft only. Do not create or activate anything in GAM. Use existing advertiser '+advertiser['name']+' (ID '+str(advertiser['id'])+'). Prepare a NEW order named Automation validation - DRAFT ONLY with one Standard line item named Shared display test. '
                 'Target '+', '.join(names)+'. Use 14000 impressions TOTAL shared across all sites and creatives, at 8 USD CPM. Start '+start+' at 00:00 Pacific and end '+end+' at 23:59:59 Pacific. Use uploaded asset '+asset['id']+' ('+asset['name']+') linking to '+art['destinationUrl']+'. No additional targeting. Leave inactive. These commercial terms are explicit test inputs, not defaults.')
        request={'created_at':now.isoformat(),'automatic':False,'messages':[{'role':'user','content':content,'at':now.isoformat()}]}
        cache=root/'validation-extractions'/(run_id+'.json')
        if cache.exists():extracted=json.loads(cache.read_text())
        else:extracted=extract_campaign(request,[asset],cfg);write_json(cache,extracted)
        plan=validate_campaign(extracted,[asset],cfg,request)
        results['draft_status']=plan['status'];results['draft_questions']=plan['questions']
        if plan['status']=='ready':
            lines=plan['line_items']
            if len(lines)!=1 or lines[0]['impressions']!=14000 or set(lines[0]['sites'])!=set(names) or lines[0]['cpm']!=8:raise ValueError('Extracted draft does not match the explicit test brief')
            units=[]
            for name in names:units+=cfg['site_inventory'][name]['ad_unit_ids']
            payload=line_payload(lines[0],0,'validation-only',units,cfg)
            results['draft_goal']=payload['primaryGoal']['units'];results['targeted_ad_unit_count']=len(payload['targeting']['inventoryTargeting']['targetedAdUnits'])
            message='AI draft passed validation. No GAM objects were created.\n\n'+summary(plan)+'\n\nScreenshots below will use an existing GAM creative; they are separate from this unbooked draft.'
        else:message='The draft requires clarification: '+ '; '.join(plan['questions'])+'. No GAM objects were changed. Screenshot validation will still use the existing creative.'
        site.patch(job,'capturing',plan=public_plan(plan),results=results,message=message)
        print('CAMPAIGN_VALIDATION draft '+plan['status'],flush=True)
        for publication in names:
            captures=capture_pools(cfg,line_id,creative_id,root,publications=[publication],headed=True,browser_channel='chrome')
            for c in captures:
                if c['status']!='captured':
                    results['capture_failures'].append({'publication':publication,'reason':c.get('reason','Not verified')});continue
                shot={'publication':publication,'creative_name':art['name'],'line_item_id':line_id,'creative_id':creative_id}
                for source,target in [('page_image','page_asset_id'),('ad_image','ad_asset_id'),('full_page_image','full_asset_id')]:
                    blob=Path(c[source]).read_bytes()
                    if len(blob)>10*1024*1024:
                        results['capture_failures'].append({'publication':publication,'reason':source+' exceeds download limit'});continue
                    asset_id=str(uuid.uuid5(uuid.NAMESPACE_URL,run_id+publication+source))
                    site.json('POST','/jobs/'+run_id+'/screenshots/'+asset_id,job['claim'],raw=blob);shot[target]=asset_id
                if shot.get('page_asset_id'):results['screenshots'].append(shot)
            site.patch(job,'capturing',results=copy.deepcopy(results))
            print('CAMPAIGN_VALIDATION publication '+publication+' screenshots='+str(sum(s['publication']==publication for s in results['screenshots'])),flush=True)
        results['validation_finished']=True
        site.patch(job,'partial' if results['capture_failures'] else 'draft',results=results,message='Validation finished: '+str(len(results['screenshots']))+' verified publication previews returned. Draft status: '+results['draft_status']+'. No GAM campaigns were created, activated or modified. Screenshots show an existing creative through GAM preview.')
        write_json(root/'validation-results'/(run_id+'.json'),results)
        print('CAMPAIGN_VALIDATION_RESULT '+json.dumps({k:v for k,v in results.items() if k!='screenshots'}),flush=True)
    except Exception as error:
        site.patch(job,'blocked',results=results,message='Validation stopped: '+type(error).__name__+'. No GAM campaign writes were performed.');raise

def network_diagnostics():
    from playwright.sync_api import sync_playwright
    config=json.loads(os.environ['CAMPAIGN_CONFIG_JSON']);v=config['validation']
    if os.getenv('CAMPAIGN_PREVIEW_LINKS_ONLY','false').lower()=='true':
        preview=PreviewGAM(config,int(v['line_item_id']),int(v['creative_id']))
        for publication,pool in config['preview_url_pools'].items():
            print('CAMPAIGN_PREVIEW_LINK '+json.dumps({'publication':publication,'url':preview.preview_url(pool[0])}),flush=True)
        return
    with sync_playwright() as engine:
        browser=launch_browser(engine,headed=True)
        try:
            context=browser.new_context(viewport={'width':1440,'height':1100})
            try:
                try:
                    response=context.request.get('https://api.ipify.org?format=json',timeout=15000)
                    if response.status==200:print('CAMPAIGN_EGRESS '+json.dumps(response.json()),flush=True)
                except Exception as error:print('CAMPAIGN_EGRESS '+type(error).__name__,flush=True)
                preview=PreviewGAM(config,int(v['line_item_id']),int(v['creative_id']))
                for publication,pool in config['preview_url_pools'].items():
                    for kind,url in [('normal',pool[0]),('gam_preview',preview.preview_url(pool[0]))]:
                        page=context.new_page()
                        try:
                            response=page.goto(url,wait_until='domcontentloaded',timeout=30000)
                            if response and response.status==403 and 'checking your browser' in page.title().lower():
                                page.wait_for_timeout(15000)
                            headers=response.headers if response else {}
                            record={'publication':publication,'kind':kind,'status':response.status if response else None,'title':page.title()[:160],'after_browser_check_seconds':15 if response and response.status==403 else 0,'server':headers.get('server'),'cf_mitigated':headers.get('cf-mitigated'),'cf_ray':headers.get('cf-ray'),'x_security':headers.get('x-sucuri-block')}
                            print('CAMPAIGN_NETWORK_CHECK '+json.dumps(record),flush=True)
                        except Exception as error:print('CAMPAIGN_NETWORK_CHECK '+json.dumps({'publication':publication,'kind':kind,'error':type(error).__name__}),flush=True)
                        finally:page.close()
            finally:context.close()
        finally:close_browser(browser)


def export_validation_link():
    from urllib.parse import urlencode
    cfg=json.loads(os.environ['CAMPAIGN_CONFIG_JSON']);v=cfg['validation']
    site=Site(os.environ['CAMPAIGN_SITE_URL'],os.environ['CAMPAIGN_SITE_SERVICE_TOKEN'])
    run_id=str(uuid.UUID(v['run_id']))
    report=site.json('POST','/validation',json={'id':run_id,'owner':str(uuid.UUID(v['owner']))})
    token=report['report_access_token']
    if not isinstance(token,str) or len(token)!=64:raise ValueError('Invalid validation report link')
    url=os.environ['CAMPAIGN_SITE_URL'].rstrip('/')+'/#'+urlencode({'validation':run_id,'access':token})
    print('CAMPAIGN_VALIDATION_REPORT_LINK '+json.dumps({'url':url}),flush=True)


def check_preview_links():
    from .preview_links import generate_preview_links
    cfg=json.loads(os.environ['CAMPAIGN_CONFIG_JSON']);v=cfg['validation']
    site=Site(os.environ['CAMPAIGN_SITE_URL'],os.environ['CAMPAIGN_SITE_SERVICE_TOKEN'])
    job=site.json('POST','/validation',json={'id':str(uuid.UUID(v['run_id'])),'owner':str(uuid.UUID(v['owner']))})['job']
    gam=ReadOnlyGAM(cfg);art=gam.one('CreativeService','getCreativesByStatement','WHERE id = '+str(int(v['creative_id'])))
    sites=list(cfg['preview_url_pools']);asset={'width':int(art['size']['width']),'height':int(art['size']['height'])}
    plan={'line_items':[{'sites':sites,'creatives':[{'asset_id':'existing','asset':asset}]}]}
    booked={'line_items':[{'id':int(v['line_item_id']),'sites':sites,'creatives':[{'id':int(v['creative_id']),'asset_id':'existing','name':art['name']}]}]}
    links=generate_preview_links(plan,booked,cfg,Path(os.environ['AGENT_WORKDIR'])/'preview-link-validation',gam)
    results=copy.deepcopy(job.get('results') or {});results.update(links)
    results['preview_link_test_gam_writes']=0
    site.patch(job,'draft' if links['preview_coverage']['complete'] else 'partial',results=results,message='Preview-link test finished: '+str(len(links['preview_links']))+' native GAM preview URLs returned for an existing creative. No GAM objects were created or changed. New campaign requests return preview links without automatic screenshots.')
    print('CAMPAIGN_PREVIEW_LINK_TEST_RESULT '+json.dumps({'links':len(links['preview_links']),'coverage':links['preview_coverage'],'gam_writes':0}),flush=True)
