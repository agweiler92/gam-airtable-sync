"""Randomized, persistent GAM on-site placement preview captures (no GAM writes)."""
import argparse,json,random,sqlite3,sys
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlsplit,parse_qsl

VIEWPORT={'width':1440,'height':1100}
SLOTS="""() => {
 if (!window.googletag || !googletag.pubadsReady) return [];
 return googletag.pubads().getSlots().map(s => {
  const r=s.getResponseInformation();
  return {slot:s.getSlotElementId(),line_item_id:r?.lineItemId,creative_id:r?.creativeId};
 });
}"""
IMAGES="""els => els.map(e => {
 const r=e.getBoundingClientRect(), s=getComputedStyle(e);
 return {src:e.currentSrc || e.src,loaded:e.complete && e.naturalWidth>0,
 visible:r.width>10 && r.height>10 && s.visibility!=='hidden' && s.display!=='none'};
})"""

def now_iso():return datetime.now(timezone.utc).isoformat()

def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(value,indent=2)+'\n')
    temporary.replace(path)

def page_host(url):
    return (urlsplit(url).hostname or '').lower().removeprefix('www.')

def same_asset(expected,actual):
    a,b=urlsplit(expected),urlsplit(actual)
    if a.scheme not in ('https','http') or b.scheme not in ('https','http'):return False
    if (a.hostname,a.path)!=(b.hostname,b.path):return False
    # Preserve all identifying query arguments from the GAM asset URL.
    return set(parse_qsl(a.query,keep_blank_values=True)) <= set(parse_qsl(b.query,keep_blank_values=True))

class Selections:
    def __init__(self,path,rng=None):
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path,timeout=30)
        self.db.execute('CREATE TABLE IF NOT EXISTS preview_choices (line_item INTEGER, creative INTEGER, publication TEXT, urls TEXT, selected TEXT, PRIMARY KEY(line_item,creative,publication))')
        self.db.commit();self.rng=rng or random.SystemRandom()
    def candidates(self,line,creative,publication,urls):
        from .plan import normalize_url
        urls=list(dict.fromkeys(normalize_url(u) for u in urls))
        if not urls:raise ValueError('Empty preview URL pool for '+publication)
        # Lock selection creation so two workers do not choose different first pages.
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT urls,selected FROM preview_choices WHERE line_item=? AND creative=? AND publication=?',(line,creative,publication)).fetchone()
            if row:
                old,selected=json.loads(row[0]),row[1]
                order=[u for u in old if u in urls]
                extra=[u for u in urls if u not in order];self.rng.shuffle(extra);order+=extra
                if selected in order:order=[selected]+[u for u in order if u!=selected]
            else:
                order=urls[:];self.rng.shuffle(order);selected=None
            self.db.execute('INSERT OR REPLACE INTO preview_choices VALUES (?,?,?,?,?)',(line,creative,publication,json.dumps(order),selected if selected in urls else None))
            self.db.commit();return order
        except Exception:
            self.db.rollback();raise
    def select(self,line,creative,publication,url):
        with self.db:self.db.execute('UPDATE preview_choices SET selected=? WHERE line_item=? AND creative=? AND publication=?',(url,line,creative,publication))
    def close(self):self.db.close()

class PreviewGAM:
    def __init__(self,config,line,creative):
        from .gam import GAM
        self.gam=GAM(config);self.line=line;self.creative=creative
        item=self.gam.one('LineItemService','getLineItemsByStatement',f'WHERE Id = {line}')
        art=self.gam.one('CreativeService','getCreativesByStatement',f'WHERE Id = {creative}')
        association=self.gam.find('LineItemCreativeAssociationService','getLineItemCreativeAssociationsByStatement',f'WHERE lineItemId = {line} AND creativeId = {creative}')
        if len(association)!=1:raise ValueError('Creative is not uniquely associated with this line item')
        size=art.get('size') or {}
        if min(int(size.get('width',0)),int(size.get('height',0)))<=0:
            raise ValueError('Creative must have a positive display size')
        self.asset_url=(art.get('primaryImageAsset') or {}).get('assetUrl')
        self.order_id=int(item['orderId'])
        self.external_id=item.get('externalId','')
    def preview_url(self,page_url):
        return self.gam.service('LineItemCreativeAssociationService').getPreviewUrl(self.line,self.creative,page_url)

def image_visible_in_slot(locator,asset_url,verifier=None,page=None):
    if not asset_url and verifier is None:return False
    def contains(frame_or_locator):
        for im in frame_or_locator.locator('img').evaluate_all(IMAGES):
            if not im['loaded'] or not im['visible']:continue
            if asset_url and same_asset(asset_url,im['src']):return 'asset_url'
            if verifier is not None and page is not None and verifier.matches(im['src'],page.context.request):return 'image_content'
        return False
    result=contains(locator)
    if result:return result
    stack=[]
    for handle in locator.locator('iframe').element_handles():
        frame=handle.content_frame()
        if frame:stack.append(frame)
    while stack:
        frame=stack.pop()
        try:
            result=contains(frame)
            if result:return result
            stack.extend(frame.child_frames)
        except Exception:continue
    return False

def image_in_ad_frame(page,slots,asset_url,slot_id=None,verifier=None):
    """Find the rendered image even when its outer ad wrapper has zero height."""
    known=[r['slot'] for r in slots if not slot_id or r['slot']==slot_id]
    if not known:return None
    for frame in page.frames:
        if frame==page.main_frame:continue
        try:
            owner=None;ancestor=frame
            while ancestor and ancestor!=page.main_frame:
                element=ancestor.frame_element()
                owner=element.evaluate("""(e,ids) => {
                  for(let p=e;p;p=p.parentElement)if(ids.includes(p.id))return p.id;
                  return null;
                }""",known)
                if owner:break
                ancestor=ancestor.parent_frame
            if not owner:continue
            images=frame.locator('img')
            for index in range(min(images.count(),30)):
                locator=images.nth(index)
                im=locator.evaluate("""e => {
                  const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                  return {src:e.currentSrc||e.src,loaded:e.complete&&e.naturalWidth>0,
                    width:e.naturalWidth,height:e.naturalHeight,
                    visible:r.width>10&&r.height>10&&s.display!=='none'&&s.visibility!=='hidden'};
                }""")
                if not im['loaded'] or not im['visible'] or im['width']<=0 or im['height']<=0:continue
                method=None
                if asset_url and same_asset(asset_url,im['src']):method='creative_image_asset'
                elif verifier is not None and verifier.matches(im['src'],page.context.request):method='creative_image_content'
                if not method:continue
                box=locator.bounding_box()
                if box and box['width']>=10 and box['height']>=10:
                    return {'slot_id':owner,'method':method,'locator':locator,'element_kind':'image'}
        except Exception:continue
    return None


def ad_is_unobscured(page,match):
    box=match['locator'].bounding_box()
    if not box:return False
    return page.evaluate("""({id,box}) => {
      const root=document.getElementById(id);
      if(!root)return false;
      return [[.5,.5],[.3,.3],[.7,.7]].every(([x,y])=>{
        const hit=document.elementFromPoint(box.x+box.width*x,box.y+box.height*y);
        return hit && (hit===root || root.contains(hit));
      });
    }""",{'id':match['slot_id'],'box':box})


def verification_details(page,verifier):
    details={'rendered_asset_responses':len(getattr(verifier,'rendered_bytes',{})),'slots':[]}
    try:details['browser_dimensions']=page.evaluate('({viewport_width:innerWidth,viewport_height:innerHeight,screen_width:screen.width,screen_height:screen.height,outer_width:outerWidth})')
    except Exception:pass
    try:
        for r in page.evaluate(SLOTS):
            locator=page.locator('[id='+json.dumps(r['slot'])+']')
            details['slots'].append({'slot':r['slot'],'line_item_id':r.get('line_item_id'),'creative_id':r.get('creative_id'),'bounds':locator.bounding_box()})
    except Exception:pass
    return details


def verified_slot(page,line,creative,asset_url,slot_id=None,verifier=None):
    try:slots=page.evaluate(SLOTS)
    except Exception:return None
    for info in slots:
        if slot_id and info['slot']!=slot_id:continue
        locator=page.locator('[id='+json.dumps(info['slot'])+']')
        try:
            if locator.count()!=1:continue
            box=locator.bounding_box()
            if not box or box['width']<10 or box['height']<10:continue
            # Require the known uploaded image inside the slot where possible.
            asset=image_visible_in_slot(locator,asset_url,verifier,page)
            ids=str(info.get('line_item_id'))==str(line) and str(info.get('creative_id'))==str(creative)
            if asset:return {'slot_id':info['slot'],'method':'creative_image_content' if asset=='image_content' else 'creative_image_asset','locator':locator}
            # ID-only capture is allowed only if GAM supplies no asset URL.
            if ids and not asset_url and locator.locator('iframe').count():
                return {'slot_id':info['slot'],'method':'gpt_response_ids','locator':locator}
        except Exception:continue
    return image_in_ad_frame(page,slots,asset_url,slot_id,verifier)

def capture_page(browser,preview_url,requested_url,publication,line,creative,asset_url,out,index,headed=False,timezone_id='America/Los_Angeles',verifier=None):
    from .plan import normalize_url
    from .capture_support import dismiss_newsletters,load_full_page,save_page_images
    from .browser_provider import provider_name,open_preview_page,wait_for_browser_check
    normalize_url(preview_url)
    context,page,owned_context=open_preview_page(browser,viewport=VIEWPORT,timezone_id=timezone_id)
    paths=[];actions=[]
    if verifier is not None:
        def remember_image(request):
            from urllib.parse import urlsplit
            if request.resource_type!='image' or urlsplit(request.url).hostname!=verifier.expected_host:return
            try:
                response=request.response()
                if response and response.status==200:verifier.add_rendered_response(request.url,response.body())
            except Exception:pass
        page.on('requestfinished',remember_image)
    result={'publication':publication,'type':'placement_preview','line_item_id':line,'creative_id':creative,
      'requested_url':requested_url,'status':'not_observed','viewport':VIEWPORT.copy(),'attempted_at':now_iso(),
      'capture_version':3,'browser_provider':provider_name(),'overlay_actions':actions}
    try:
        response=page.goto(preview_url,wait_until='domcontentloaded',timeout=45000)
        result['navigation_http_status']=response.status if response else None
        if not wait_for_browser_check(page,response):
            result.update(status='error',reason='Publication page returned HTTP '+str(response.status));return result
        result['page_title']=page.title()[:180]
        if page_host(page.url)!=page_host(requested_url):
            result.update(status='error',reason='Preview redirected to a different publication host');return result
        page.wait_for_timeout(4000)
        load_full_page(page,actions)
        match=None
        for _ in range(10):
            match=verified_slot(page,line,creative,asset_url,verifier=verifier)
            if match:break
            page.wait_for_timeout(1200)
            dismiss_newsletters(page,actions)
        if not match:
            result['verification_details']=verification_details(page,verifier)
            result['reason']='Expected creative image not verified; no screenshot saved';return result
        locator=match['locator'];slot=match['slot_id']
        locator.scroll_into_view_if_needed(timeout=5000);page.wait_for_timeout(900)
        dismiss_newsletters(page,actions);page.wait_for_timeout(250)
        match=verified_slot(page,line,creative,asset_url,slot,verifier)
        if not match:
            result['reason']='Creative changed before capture';return result
        unobscured=ad_is_unobscured(page,match)
        if not unobscured:
            result['reason']='Ad slot remains covered by an overlay; no screenshot saved';return result
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        prefix=f'{index}-{line}-{creative}-{stamp}'
        images,paths=save_page_images(page,locator,out,prefix,actions)
        if not verified_slot(page,line,creative,asset_url,slot,verifier):
            result['reason']='Creative changed during capture';return result
        result.update(status='captured',url=page.url,slot_id=slot,verification=match['method'],
          captured_at=now_iso(),**images)
        paths=[];return result
    except Exception as exc:
        message=str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        import re
        message=re.sub(r'(?:https?|wss?)://[^\s]+','[URL]',message)[:300]
        result.update(status='error',reason=message or 'Browser capture failed',error_type=type(exc).__name__);return result
    finally:
        for path in paths:path.unlink(missing_ok=True)
        if owned_context:context.close()
        else:page.close()

def capture_pools(config,line,creative,workdir,publications=None,plan_only=False,headed=False,gam=None,page_capture=None,browser=None,browser_channel="chrome",force=False):
    pools=config.get('preview_url_pools',{})
    if not pools:raise ValueError('No publication preview URL pools configured')
    selected=list(publications or pools)
    if any(p not in pools for p in selected):raise ValueError('Unknown publication requested')
    line=int(line);creative=int(creative)
    if line<=0 or creative<=0:raise ValueError('GAM IDs must be positive integers')
    workdir=Path(workdir).resolve();out=workdir/'screenshots'/str(line)/str(creative)/'preview'
    out.mkdir(parents=True,exist_ok=True)
    choices=Selections(workdir/'preview-choices.sqlite3')
    orders={p:choices.candidates(line,creative,p,pools[p]) for p in selected}
    if plan_only:
        choices.close()
        return [{'publication':p,'type':'placement_preview','first_page':urls[0],'fallback_pages':urls[1:]} for p,urls in orders.items()]
    prior_file=out/'manifest.json'
    previous=json.loads(prior_file.read_text()) if prior_file.exists() else []
    records={r['publication']:r for r in previous if r.get('line_item_id')==line and r.get('creative_id')==creative and r.get('type')=='placement_preview'}
    engine=None;owned_browser=None
    from .browser_provider import launch_browser,close_browser,provider_name
    remote_owned=browser is None and provider_name()=='browserless'
    try:
        gam=gam or PreviewGAM(config,line,creative)
        if browser is None:
            from playwright.sync_api import sync_playwright
            engine=sync_playwright().start()
            owned_browser=launch_browser(engine,headed=headed,channel=browser_channel);browser=owned_browser
        verifier=None
        if page_capture is None:
            from .capture_support import CreativeImageVerifier,expected_creative_bytes
            data,source=expected_creative_bytes(gam,workdir,browser)
            verifier=CreativeImageVerifier(data,gam.asset_url)
        capture=page_capture or capture_page
        if remote_owned:
            close_browser(owned_browser);owned_browser=None;browser=None
        for index,publication in enumerate(selected):
            prior=records.get(publication)
            if not force and prior and prior.get('status')=='captured' and (page_capture is not None or prior.get('capture_version',0)>=2) and prior.get('requested_url') in orders[publication] and all(Path(prior.get(k,'')).is_file() for k in ('ad_image','page_image')):
                print(publication+': using saved verified preview',flush=True);continue
            attempts=[];result=None
            for page_url in orders[publication]:
                print(publication+': trying '+page_url,flush=True)
                try:
                    preview_url=gam.preview_url(page_url)
                    if remote_owned:
                        owned_browser=launch_browser(engine,headed=headed,channel=browser_channel);browser=owned_browser
                    try:
                        attempt=capture(browser,preview_url,page_url,publication,line,creative,gam.asset_url,out,index,timezone_id=config['timezone'],verifier=verifier)
                    finally:
                        if remote_owned and owned_browser:
                            close_browser(owned_browser);owned_browser=None;browser=None
                except Exception as exc:
                    attempt={'publication':publication,'type':'placement_preview','line_item_id':line,'creative_id':creative,'requested_url':page_url,
                             'status':'error','reason':'Preview URL or browser capture failed','error_type':type(exc).__name__}
                attempts.append({k:attempt[k] for k in ('requested_url','status','reason','error_type') if k in attempt})
                result=attempt
                if attempt['status']=='captured':
                    choices.select(line,creative,publication,page_url);break
            result['attempts']=attempts;records[publication]=result
            # Save each publication before moving on so an interrupted run is resumable.
            write_json(prior_file,list(records.values()))
        return [records[p] for p in selected]
    finally:
        choices.close()
        if owned_browser:close_browser(owned_browser)
        if engine:engine.stop()

def main():
    parser=argparse.ArgumentParser(description='Capture randomized GAM placement previews; no campaign changes or email sending')
    parser.add_argument('--config',default='agent-config.json');parser.add_argument('--workdir',default='agent-data')
    parser.add_argument('--line-item-id',required=True,type=int);parser.add_argument('--creative-id',required=True,type=int)
    parser.add_argument('--publication',action='append');parser.add_argument('--plan-only',action='store_true')
    parser.add_argument('--headed',action='store_true',help='Show the browser for diagnostics')
    parser.add_argument('--browser',choices=['chrome','chromium'],default='chrome')
    parser.add_argument('--force',action='store_true',help='Recapture previously successful previews')
    args=parser.parse_args();config=json.loads(Path(args.config).read_text())
    result=capture_pools(config,args.line_item_id,args.creative_id,args.workdir,args.publication,args.plan_only,args.headed,browser_channel=args.browser,force=args.force)
    print(json.dumps(result,indent=2))
    if not args.plan_only:
        print('Preview manifest: '+str(Path(args.workdir)/'screenshots'/str(args.line_item_id)/str(args.creative_id)/'preview'/'manifest.json'))
        if any(r['status']!='captured' for r in result):sys.exit(1)

if __name__=='__main__':main()
