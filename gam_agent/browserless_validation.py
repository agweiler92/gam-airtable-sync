"""One-shot Browserless preview test; never books or activates GAM objects."""
import copy,json,os,uuid
from pathlib import Path
from .browser_provider import provider_name
from .chat_worker import Site
from .preview_capture import capture_pools,write_json


def run_browserless_test():
    if os.getenv('CAMPAIGN_WORKER_ENABLED','false').lower()=='true':
        raise ValueError('Disable bookings before the screenshot test')
    if provider_name()!='browserless':
        raise ValueError('Select Browserless explicitly before the screenshot test')
    cfg=json.loads(os.environ['CAMPAIGN_CONFIG_JSON']);v=cfg['validation']
    run_id=str(uuid.UUID(v['run_id']));owner=str(uuid.UUID(v['owner']))
    line_id=int(v['line_item_id']);creative_id=int(v['creative_id'])
    root=Path(os.environ['AGENT_WORKDIR'])/'browserless-validation'/run_id
    site=Site(os.environ['CAMPAIGN_SITE_URL'],os.environ['CAMPAIGN_SITE_SERVICE_TOKEN'])
    job=site.json('POST','/validation',json={'id':run_id,'owner':owner})['job']
    results=copy.deepcopy(job.get('results') or {})
    test_id=os.getenv('BROWSERLESS_TEST_ID','initial')
    if results.get('browserless_test_finished') and results.get('browserless_test_id','initial')==test_id and os.getenv('BROWSERLESS_TEST_RETRY','false').lower()!='true':
        print('BROWSERLESS_TEST already finished; explicit retry required',flush=True)
        return
    results.update(validation=True,gam_writes=0,browserless_test_id=test_id,browserless_test_finished=False,browserless_attempts=[])
    results.setdefault('screenshots',[]);results.setdefault('capture_failures',[])
    site.patch(job,'capturing',results=results,message='Testing existing GAM creative previews in Browserless. No campaign will be created or activated.')
    only=os.getenv('BROWSERLESS_TEST_PUBLICATION')
    if only and only not in cfg['preview_url_pools']:raise ValueError('Unknown test publication')
    for publication,pool in cfg['preview_url_pools'].items():
        if only and publication!=only:continue
        # One URL and one fresh browser per publication fits a short trial
        # session. Full URL-pool retries remain available in normal capture.
        test_url=v.get('preview_test_urls',{}).get(publication,pool[0])
        if test_url not in pool:raise ValueError('Test URL must belong to the configured publication pool')
        urls=list(pool) if os.getenv('BROWSERLESS_TEST_ALL_PAGES','false').lower()=='true' else [test_url]
        single=copy.deepcopy(cfg);single['preview_url_pools']={publication:urls}
        try:
            capture=capture_pools(single,line_id,creative_id,root,publications=[publication],force=True)[0]
        except Exception as error:
            capture={'status':'error','reason':'Browserless capture could not complete','error_type':type(error).__name__}
        attempt={k:capture[k] for k in ('status','reason','error_type','verification','navigation_http_status','page_title','verification_details','attempts') if k in capture}
        attempt['publication']=publication
        attempt['browser_mode']=os.getenv('BROWSERLESS_BROWSER_MODE','standard')
        results['browserless_attempts'].append(attempt)
        results['capture_failures']=[f for f in results['capture_failures'] if f['publication']!=publication]
        if capture['status']=='captured':
            shot={'publication':publication,'creative_name':'Existing GAM test creative','line_item_id':line_id,'creative_id':creative_id,'browser_provider':'browserless'}
            for source,target in [('page_image','page_asset_id'),('ad_image','ad_asset_id'),('full_page_image','full_asset_id')]:
                blob=Path(capture[source]).read_bytes()
                if len(blob)>10*1024*1024:
                    results['capture_failures'].append({'publication':publication,'reason':source+' exceeds download limit'})
                    continue
                asset_id=str(uuid.uuid5(uuid.NAMESPACE_URL,run_id+':browserless:'+publication+source))
                site.json('POST','/jobs/'+run_id+'/screenshots/'+asset_id,job['claim'],raw=blob)
                shot[target]=asset_id
            if shot.get('page_asset_id'):
                results['screenshots']=[s for s in results['screenshots'] if s['publication']!=publication]+[shot]
        else:
            results['capture_failures'].append({'publication':publication,'reason':capture.get('reason','Expected creative was not verified')})
        site.patch(job,'capturing',results=copy.deepcopy(results))
        print('BROWSERLESS_TEST '+json.dumps(attempt),flush=True)
    results['browserless_test_finished']=True
    count=sum(s.get('browser_provider')=='browserless' for s in results['screenshots'])
    message='Browserless test finished: '+str(count)+' verified publication previews returned. No GAM campaigns were created, activated or modified.'
    site.patch(job,'partial' if results['capture_failures'] else 'draft',results=results,message=message)
    write_json(root/'result.json',results)
    print('BROWSERLESS_TEST_RESULT '+json.dumps({'screenshots':count,'failures':results['capture_failures'],'gam_writes':0}),flush=True)
