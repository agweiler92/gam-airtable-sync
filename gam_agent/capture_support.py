"""Reader-prompt dismissal and content verification for hosted image previews."""
import hashlib,io,json
from pathlib import Path
from urllib.parse import urlsplit

# Only dismiss floating newsletter prompts. Inline forms, ads, navigation,
# consent/security dialogs, and paywalls are not matched by this rule.
DISMISS_NEWSLETTERS=r"""() => {
 const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);
   return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';};
 const protectedAd=e=>e.matches('[id^="div-gpt-ad-"]') ||
   !!e.querySelector('[id^="div-gpt-ad-"],iframe[id^="google_ads_iframe"],iframe[src*="googlesyndication"]');
 const records=[];const seen=new Set();
 for(const field of document.querySelectorAll('input[type="email"],input[name*="email" i]')) {
   let chosen=null;
   for(let e=field.parentElement;e && e!==document.body && e!==document.documentElement;e=e.parentElement) {
     const style=getComputedStyle(e);
     const rect=e.getBoundingClientRect();
     const floatingSticky=style.position==='sticky' && rect.width>innerWidth*.65 && rect.bottom>=innerHeight-4;
     if((style.position==='fixed' || floatingSticky || e.getAttribute('role')==='dialog') && visible(e)) {
       chosen=e;break;
     }
   }
   if(!chosen || seen.has(chosen) || protectedAd(chosen)) continue;
   seen.add(chosen);
   const text=chosen.innerText || '';
   if(!/newsletter|daily briefing|morning briefing|(?:get|sent|receive).{0,45}(?:inbox|email)/i.test(text)) continue;
   if(chosen.querySelector('input[type="password"]')) continue;
   let close=chosen.querySelector('button[aria-label*="close" i],button[title*="close" i],button.close,[role="button"][aria-label*="close" i],.newspack-popup-close,.newspack-lightbox-close');
   if(!close)close=[...chosen.querySelectorAll('button,[role="button"]')].find(e=>/^\s*(?:×|✕|✖|x|close|dismiss|no thanks)\s*$/i.test(e.textContent||''));
   if(close){close.click();records.push({action:'close_button',kind:'floating_newsletter'});}
   // Hide a still-visible, confirmed reader prompt in this capture session only.
   if(visible(chosen)) {
     chosen.style.setProperty('visibility','hidden','important');
     chosen.style.setProperty('pointer-events','none','important');
     chosen.dataset.gamCaptureDismissed='newsletter';
     records.push({action:'session_hide',kind:'floating_newsletter'});
     for(const e of [document.documentElement,document.body])
       if(getComputedStyle(e).overflowY==='hidden')e.style.setProperty('overflow-y','auto','important');
   }
 }
 return records;
}"""

def dismiss_newsletters(page,actions):
    try:actions.extend(page.evaluate(DISMISS_NEWSLETTERS) or [])
    except Exception:pass

def load_full_page(page,actions,max_steps=65,max_height=50000):
    dismiss_newsletters(page,actions)
    page.evaluate('window.scrollTo(0,0)');page.wait_for_timeout(500)
    reached=False
    for _ in range(max_steps):
        metrics=page.evaluate('({height:Math.max(document.body.scrollHeight,document.documentElement.scrollHeight),y:window.scrollY,viewport:window.innerHeight})')
        if metrics['height']>max_height:raise ValueError('Page exceeds full-page capture height limit')
        if metrics['y']+metrics['viewport']>=metrics['height']-4:
            page.wait_for_timeout(900)
            later=page.evaluate('Math.max(document.body.scrollHeight,document.documentElement.scrollHeight)')
            if later<=metrics['height']+4:reached=True;break
        page.evaluate('window.scrollBy(0,650)');page.wait_for_timeout(450)
        dismiss_newsletters(page,actions)
    if not reached:raise ValueError('Page did not reach a stable bottom; full-page capture held')
    dismiss_newsletters(page,actions)
    page.evaluate('window.scrollTo(0,0)');page.wait_for_timeout(700)

def image_frames(data):
    from PIL import Image,ImageSequence
    image=Image.open(io.BytesIO(data))
    if image.width*image.height>20_000_000:raise ValueError('Image too large for preview verification')
    frames=[]
    for index,frame in enumerate(ImageSequence.Iterator(image)):
        if index>=60:break
        rgba=frame.convert('RGBA')
        background=Image.new('RGBA',rgba.size,'white');background.alpha_composite(rgba)
        normalized=background.convert('RGB').resize((75,150),Image.Resampling.BILINEAR)
        frames.append(normalized)
    return image.size,frames

class CreativeImageVerifier:
    """Compare bytes/decoded frames; never infer equivalence from Google URL paths."""
    def __init__(self,data,expected_url):
        if not data or len(data)>10*1024*1024:raise ValueError('Missing or oversize expected creative image')
        self.digest=hashlib.sha256(data).hexdigest();self.size,self.frames=image_frames(data)
        self.expected_host=(urlsplit(expected_url).hostname or '').lower();self.cache={};self.rendered_bytes={}
    def add_rendered_response(self,url,data):
        if urlsplit(url).hostname==self.expected_host and 0<len(data)<=10*1024*1024:
            self.rendered_bytes[url]=data
    def matches(self,url,request):
        from PIL import ImageChops,ImageStat
        if url in self.cache:return self.cache[url]
        parsed=urlsplit(url)
        if parsed.scheme not in ('https','http') or parsed.hostname!=self.expected_host:return False
        try:
            data=self.rendered_bytes.get(url)
            if data is None:
                response=request.get(url,timeout=20000)
                if response.status!=200:return False
                data=response.body()
            if len(data)>10*1024*1024:return False
            if hashlib.sha256(data).hexdigest()==self.digest:
                self.cache[url]=True;return True
            size,frames=image_frames(data)
            if size!=self.size:return False
            for observed in frames:
                for expected in self.frames:
                    diff=ImageChops.difference(expected,observed)
                    if sum(ImageStat.Stat(diff).mean)/3>1.2:continue
                    histogram=diff.convert('L').histogram()
                    if sum(histogram[20:])/sum(histogram)<=0.005:
                        self.cache[url]=True;return True
        except Exception:return False
        return False

def expected_creative_bytes(gam,workdir,browser):
    # Prefer the current GAM image. If unavailable, verify the original upload
    # referenced by this line item's deterministic External ID.
    asset_url=gam.asset_url
    if asset_url:
        context=browser.new_context()
        try:
            response=context.request.get(asset_url,timeout=20000)
            if response.status==200:
                data=response.body()
                if len(data)<=10*1024*1024:return data,'current_gam_asset'
        except Exception:pass
        finally:context.close()
    external=getattr(gam,'external_id','') or ''
    if external.startswith('email-agent:'):
        key=external.split(':',1)[1]
        for file in (Path(workdir)/'plans').glob('*.json'):
            try:
                plan=json.loads(file.read_text())
                if plan.get('request_key')!=key:continue
                asset=plan['asset'];data=Path(asset['path']).read_bytes()
                if hashlib.sha256(data).hexdigest()==asset['sha256']:return data,'original_uploaded_asset'
            except (OSError,KeyError,ValueError):continue
    if external.startswith('campaign-chat:'):
        for file in (Path(workdir)/'chat-results').glob('*.json'):
            try:
                result=json.loads(file.read_text())
                plan=json.loads((Path(workdir)/'chat-plans'/file.name).read_text())
                for index,line in enumerate(plan['line_items']):
                    marker='campaign-chat:'+hashlib.sha256((plan['request_key']+':'+str(index)).encode()).hexdigest()
                    if external!=marker:continue
                    booked=next(r for r in result['line_items'] if int(r['id'])==int(gam.line))
                    creative=next(c for c in booked['creatives'] if int(c['id'])==int(gam.creative))
                    selected=next(c for c in line['creatives'] if c['asset_id']==creative['asset_id'])
                    asset=selected['asset'];data=Path(asset['path']).read_bytes()
                    if len(data)<=10*1024*1024 and hashlib.sha256(data).hexdigest()==asset['sha256']:return data,'original_chat_upload'
            except (OSError,KeyError,ValueError,StopIteration):continue
    raise ValueError('Could not load the expected creative image for content verification')

def save_page_images(page,locator,out,prefix,actions=None):
    from PIL import Image
    ad=out/(prefix+'-ad.png');full=out/(prefix+'-full-page.png');framed=out/(prefix+'-page.png')
    paths=[ad,full,framed]
    try:
        # Crop the actual rendered ad, then capture the intact page from the top.
        locator.screenshot(path=str(ad))
        page.evaluate('window.scrollTo(0,0)');page.wait_for_timeout(600)
        if actions is not None:dismiss_newsletters(page,actions)
        target=locator.bounding_box()
        if not target:raise ValueError('Ad bounds unavailable at capture time')
        page.screenshot(path=str(full),full_page=True)
        with Image.open(full) as image:
            # Framing follows the references: masthead through the entire ad.
            bottom=min(image.height,max(1100,int(target['y']+target['height']+70)))
            image.crop((0,0,image.width,bottom)).save(framed)
            dimensions={'width':image.width,'height':image.height,'framed_height':bottom}
        return {'ad_image':str(ad.resolve()),'page_image':str(framed.resolve()),
          'full_page_image':str(full.resolve()),'dimensions':dimensions},paths
    except Exception:
        for path in paths:path.unlink(missing_ok=True)
        raise
