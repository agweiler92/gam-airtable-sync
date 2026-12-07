"""Persistent bridge between the private campaign chat, OpenAI and GAM.

Secrets are runtime environment variables. The chat never receives account keys.
"""
import argparse,copy,fcntl,hashlib,json,os,signal,threading,uuid,ssl,urllib.request,urllib.error
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlsplit
from .campaign_chat import NeedsInput,extract_campaign,inspect_asset,validate_campaign,book_campaign
from .gam import GAM
from .state import Journal
from .preview_capture import capture_pools,write_json
from .preview_links import generate_preview_links

class SiteError(RuntimeError):
    def __init__(self,status):self.status=status;super().__init__('Private campaign site returned HTTP '+str(status))

class Site:
    def __init__(self,url,token):
        u=urlsplit(url)
        if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.chatgpt.site') or u.username or u.password or u.query or u.fragment or u.path not in ('','/'):
            raise ValueError('CAMPAIGN_SITE_URL must be the HTTPS origin of the private campaign Site')
        if not token:raise ValueError('Set CAMPAIGN_SITE_SERVICE_TOKEN as a runtime secret')
        self.base=url.rstrip('/')+'/api/worker';self.token=token
    def call(self,method,path,claim=None,raw=None,**kwargs):
        headers={'OAI-Sites-Authorization':'Bearer '+self.token}
        if claim:headers['x-job-claim']=claim
        if raw is not None:headers['Content-Type']='image/png'
        # Never follow redirects with the service credential.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kw):return None
        class Reply:
            def __init__(self,content):self.content=content
            def json(self):return json.loads(self.content)
        data=raw
        if 'json' in kwargs:headers['Content-Type']='application/json';data=json.dumps(kwargs['json']).encode()
        import certifi
        opener=urllib.request.build_opener(NoRedirect,urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where())))
        try:
            with opener.open(urllib.request.Request(self.base+path,headers=headers,data=data,method=method),timeout=90) as response:
                if not 200<=response.status<300:raise SiteError(response.status)
                return Reply(response.read(11*1024*1024))
        except urllib.error.HTTPError as error:raise SiteError(error.code) from None
    def json(self,method,path,claim=None,**kwargs):return self.call(method,path,claim,**kwargs).json()
    def patch(self,job,status,**data):return self.json('PATCH','/jobs/'+job['id'],job['claim'],json={'status':status,**data})

def public_plan(plan):
    p=copy.deepcopy(plan)
    for line in p.get('line_items',[]):
        for c in line.get('creatives',[]):
            if 'asset' in c:c['asset'].pop('path',None)
    return p

def summary(plan):
    output=['Advertiser: '+str(plan.get('advertiser_name') or plan.get('advertiser_id')),
            ('New order: ' if plan.get('create_order') else 'Existing order: ')+str(plan.get('order_name') or plan.get('order_id'))]
    for line in plan['line_items']:
        goal=str(line.get('impressions'))+' impressions' if line['line_item_type'] in ('STANDARD','PRICE_PRIORITY') else str(line.get('percentage'))+'% share'
        output.append(line['name']+' — '+', '.join(line['sites'])+'; '+goal+'; '+str(line.get('cpm') or 0)+' '+line['currency']+' CPM; '+('start now' if line.get('start_immediately') else line['start'])+' through '+line['end']+'; '+str(len(line['creatives']))+' creative(s).')
    output.append('Launch requested: '+('yes' if plan.get('activate') else 'no — create without activation'))
    return '\n'.join(output)

class Worker:
    def __init__(self,config,root,site,gam=None,mode='dry-run',extractor=extract_campaign,capture=capture_pools):
        self.config=config;self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.site=site;self.gam=gam;self.mode=mode;self.extractor=extractor;self.capture=capture
        self.active=self.root/'chat-active.json';self.journal=Journal(self.root/'chat-journal.sqlite3')
    def forget(self):self.active.unlink(missing_ok=True)
    def step(self):
        if self.active.exists():
            active=json.loads(self.active.read_text())
            try:job=self.site.json('GET','/jobs/'+active['id'],active['claim'])
            except SiteError as error:
                if error.status==409:self.forget();return
                raise
        else:
            claim=self.site.json('POST','/next').get('job')
            if not claim:return
            job=claim;write_json(self.active,{'id':job['id'],'claim':job['claim']})
        if job['status'] not in {'planning','booking','capturing'}:self.forget();return
        try:self.process(job)
        except NeedsInput as error:
            saved=self.root/'chat-plans'/(job['id']+'.json')
            plan=json.loads(saved.read_text()) if saved.exists() else {}
            wrote=self.journal.get('chat:'+plan.get('request_key',''))
            status='blocked' if wrote or job['status']=='capturing' else 'needs_input'
            self.site.patch(job,status,message='Please clarify before I continue:\n'+'\n'.join('• '+q for q in error.questions));self.forget()
        except SiteError:raise
        except Exception as error:
            # No raw provider errors in chat/logs; they can contain request data.
            status='blocked' if job['status'] in ('booking','capturing') else 'error'
            message=('Booking or capture stopped. Check the persistent journal and known GAM IDs before retrying; I will not create duplicate objects.' if status=='blocked' else 'I could not finish preparing this campaign. Check the worker configuration or uploaded files, then reply to retry.')
            self.site.patch(job,status,message=message+' Error category: '+type(error).__name__)
            self.forget()
    def process(self,job):
        if self.mode!='live' and job['status']=='booking':
            self.site.patch(job,'blocked',message='Booking is paused because the worker is in draft mode. Review existing GAM objects before resuming this request.')
            self.forget();return
        plan_path=self.root/'chat-plans'/(job['id']+'.json')
        if job['status']=='planning':
            assets=[]
            for asset in job['assets']:
                path=self.root/'chat-assets'/asset['id'];path.parent.mkdir(parents=True,exist_ok=True)
                if not path.exists():
                    data=self.site.call('GET','/jobs/'+job['id']+'/assets/'+asset['id'],job['claim']).content
                    if len(data)>10*1024*1024:raise NeedsInput(['Creative exceeds 10 MB: '+asset['name']])
                    path.write_bytes(data)
                assets.append(inspect_asset(path,asset['id'],asset['name']))
            version=hashlib.sha256(('cityside-defaults-v3:'+json.dumps(job['messages'],sort_keys=True)).encode()).hexdigest()
            cache=self.root/'chat-extractions'/(job['id']+'-'+version+'.json')
            if cache.exists():extraction=json.loads(cache.read_text())
            else:extraction=self.extractor(job,assets,self.config);write_json(cache,extraction)
            # Numeric advertiser IDs need their real GAM name for automatic order naming.
            # This lookup is read-only and occurs before validation or any booking transition.
            if extraction.get('create_order') and not extraction.get('order_name') and not extraction.get('advertiser_name') and extraction.get('advertiser_id'):
                advertiser_id=extraction['advertiser_id']
                if type(advertiser_id) is not int or advertiser_id<=0:raise NeedsInput(['Provide a valid GAM advertiser ID.'])
                try:advertiser=self.gam.one('CompanyService','getCompaniesByStatement','WHERE id = '+str(advertiser_id))
                except Exception:raise NeedsInput(['I could not read this advertiser’s GAM name. Confirm its name or ID before booking.']) from None
                if not advertiser.get('name') or advertiser.get('type')!='ADVERTISER':raise NeedsInput(['Choose a GAM advertiser with a valid name.'])
                extraction=copy.deepcopy(extraction);extraction['advertiser_name']=advertiser['name']
            plan=validate_campaign(extraction,assets,self.config,job)
            write_json(plan_path,plan)
            if plan['status']!='ready':
                self.site.patch(job,'needs_input',plan=public_plan(plan),message='I need a few details before booking:\n'+'\n'.join('• '+q for q in plan['questions']));self.forget();return
            if self.mode!='live' or not job.get('automatic') or plan['intent']=='draft':
                self.site.patch(job,'draft',plan=public_plan(plan),message='Draft prepared. No GAM changes were made.\n\n'+summary(plan)+'\n\n'+('The worker is in dry-run mode. Configure live mode to book.' if self.mode!='live' else 'Reply “Create and activate this campaign” to proceed.'));self.forget();return
            # A successful durable status update must precede every possible GAM write.
            self.site.patch(job,'booking',plan=public_plan(plan),message='The brief is complete. Booking these settings in Google Ad Manager:\n\n'+summary(plan))
            job['status']='booking'
        else:
            if not plan_path.exists():raise NeedsInput(['The saved booking plan is missing. Reconcile this request in GAM before continuing.'])
            plan=json.loads(plan_path.read_text())
        if job['status']=='booking':
            result=book_campaign(plan,self.config,self.journal,self.gam)
            write_json(self.root/'chat-results'/(job['id']+'.json'),result)
            self.site.patch(job,'capturing',results=result,message='GAM objects created. I am preparing the publication preview links.')
            job['status']='capturing';job['results']=result
        result=job.get('results')
        if not result:result=json.loads((self.root/'chat-results'/(job['id']+'.json')).read_text())
        result=copy.deepcopy(result)
        if job.get('proof_mode',os.getenv('CAMPAIGN_PROOF_MODE','preview_links'))=='preview_links':
            result.update(generate_preview_links(plan,result,self.config,self.root,self.gam))
            result['proof_mode']='preview_links'
            complete=result['preview_coverage']['complete'] and not result['preview_failures']
            statuses='\n'.join(l['name']+': line item '+str(l['id'])+', GAM status '+l.get('delivery_status','UNKNOWN') for l in result['line_items'])
            self.site.patch(job,'complete' if complete else 'partial',results=result,message='Campaign booking complete.\n'+statuses+'\n\n'+str(len(result['preview_links']))+' GAM preview link(s) are attached below.'+(' These cover every creative, uploaded size, and selected publication.' if complete else '\nPreview coverage is incomplete; see the coverage details.')+'\nScreenshots were not requested. These are GAM preview URLs; appearance and normal live delivery have not been verified. Future-dated campaigns begin on their scheduled dates.')
            self.forget();return
        result['screenshots']=[];result['capture_failures']=[]
        for line in result['line_items']:
            sites=list(self.config['preview_url_pools']) if 'run_of_network' in line['sites'] else line['sites']
            for creative in line['creatives']:
                try:
                    captures=self.capture(self.config,line['id'],creative['id'],self.root,publications=sites,headed=True,browser_channel='chrome')
                except Exception as error:
                    result['capture_failures'].append({'line_item_id':line['id'],'creative_id':creative['id'],'reason':type(error).__name__});continue
                if not captures:result['capture_failures'].append({'line_item_id':line['id'],'creative_id':creative['id'],'reason':'No publication previews returned'})
                for item in captures:
                    shot={'publication':item['publication'],'creative_name':creative['name'],'line_item_id':line['id'],'creative_id':creative['id']}
                    if item['status']!='captured':
                        result['capture_failures'].append({**shot,'reason':item.get('reason','Creative not observed')});continue
                    for source,target in [('page_image','page_asset_id'),('ad_image','ad_asset_id'),('full_page_image','full_asset_id')]:
                        path=Path(item[source]);data=path.read_bytes()
                        if len(data)>10*1024*1024:
                            result['capture_failures'].append({**shot,'reason':source+' exceeds the 10 MB download limit'});continue
                        # Deterministic upload IDs make a resumed capture safe to retry.
                        asset_id=str(uuid.uuid5(uuid.NAMESPACE_URL,job['id']+str(line['id'])+str(creative['id'])+item['publication']+source))
                        self.site.json('POST','/jobs/'+job['id']+'/screenshots/'+asset_id,job['claim'],raw=data);shot[target]=asset_id
                    if shot.get('page_asset_id'):result['screenshots'].append(shot)
        partial=bool(result['capture_failures'])
        statuses='\n'.join(l['name']+': line item '+str(l['id'])+', GAM status '+l.get('delivery_status','UNKNOWN') for l in result['line_items'])
        self.site.patch(job,'partial' if partial else 'complete',results=result,message='Campaign booking complete.\n'+statuses+'\n\n'+str(len(result['screenshots']))+' verified placement preview(s) are attached below.'+('\nSome previews could not be verified; details are recorded with this request.' if partial else '')+'\nThese are GAM on-site previews; they confirm appearance, not normal live delivery. Future-dated campaigns begin on their scheduled date.')
        self.forget()

def connection_check(config,root):
    gam=GAM(config);network=gam.serialize(gam.service('NetworkService').getCurrentNetwork())
    if str(network['networkCode'])!=str(config['network_code']):raise ValueError('Unexpected GAM network')
    user=gam.serialize(gam.service('UserService').getCurrentUser())
    units=[];offset=0
    while True:
        page=gam.service('InventoryService').getAdUnitsByStatement({'query':'WHERE status = :status LIMIT 100 OFFSET '+str(offset),'values':[{'key':'status','value':{'xsi_type':'TextValue','value':'ACTIVE'}}]})
        rows=page['results'] if page and page['results'] else []
        units.extend(gam.serialize(row) for row in rows)
        if len(rows)<100:break
        offset+=100
    write_json(Path(root)/'chat-inventory-catalog.json',{'network_code':str(network['networkCode']),'currency':network['currencyCode'],'timezone':network['timeZone'],'current_user_id':user['id'],'ad_units':[{'id':u['id'],'name':u['name'],'parent_id':u.get('parentId'),'sizes':u.get('adUnitSizes')} for u in units]})
    for site,settings in config.get('site_inventory',{}).items():
        for unit_id in settings.get('ad_unit_ids',[]):
            if str(unit_id) not in {str(u['id']) for u in units}:raise ValueError('Inventory mapping is not an active ad unit: '+site)
    return gam

def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--config',default='campaign-chat-config.json');parser.add_argument('--workdir',default=os.getenv('AGENT_WORKDIR','agent-data'));parser.add_argument('--check',action='store_true');parser.add_argument('--once',action='store_true');args=parser.parse_args(argv)
    config=json.loads(os.environ.get('CAMPAIGN_CONFIG_JSON') or Path(args.config).read_text());root=Path(args.workdir);root.mkdir(parents=True,exist_ok=True)
    with (root/'chat-worker.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        gam=connection_check(config,root)
        if args.check:print('GAM read-only connection verified. Inventory catalog: '+str(root/'chat-inventory-catalog.json'));return
        if not os.getenv('OPENAI_API_KEY') or not os.getenv('OPENAI_MODEL'):raise ValueError('Set OPENAI_API_KEY and OPENAI_MODEL')
        site=Site(os.getenv('CAMPAIGN_SITE_URL',''),os.getenv('CAMPAIGN_SITE_SERVICE_TOKEN',''))
        mode=os.getenv('AGENT_MODE','dry-run')
        if mode not in {'dry-run','live'}:raise ValueError('AGENT_MODE must be dry-run or live')
        worker=Worker(config,root,site,gam,mode);stop=threading.Event()
        for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
        print('CAMPAIGN_WORKER_READY '+json.dumps({'mode':mode}),flush=True)
        def heartbeat():
            reported=False
            while not stop.is_set():
                try:
                    site.json('POST','/heartbeat',json={'mode':mode,'network':str(config['network_code']),'sites':list(config.get('site_inventory',{}))})
                    if not reported:
                        print('CAMPAIGN_CHAT_CONNECTED '+json.dumps({'mode':mode}),flush=True);reported=True
                except Exception as error:print('Heartbeat unavailable: '+type(error).__name__,flush=True)
                stop.wait(45)
        thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
        try:
            while not stop.is_set():
                try:worker.step()
                except Exception as error:print('Worker connection interrupted: '+type(error).__name__,flush=True)
                if args.once:break
                stop.wait(15)
        finally:stop.set();worker.journal.db.close()

if __name__=='__main__':main()
