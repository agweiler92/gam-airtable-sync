import io,json,subprocess,tempfile,unittest,shutil
from pathlib import Path
from PIL import Image,ImageDraw
from gam_agent.capture_support import CreativeImageVerifier,save_page_images,DISMISS_NEWSLETTERS


def picture(color='navy',text='Example Campaign'):
    im=Image.new('RGB',(300,600),color);d=ImageDraw.Draw(im)
    d.rectangle((20,20,280,250),fill='orange');d.text((30,340),text,fill='white')
    return im

def image_bytes(im,fmt='PNG',**kwargs):
    out=io.BytesIO();im.save(out,format=fmt,**kwargs);return out.getvalue()
class Response:
    status=200
    def __init__(self,data):self.data=data
    def body(self):return self.data
class Request:
    def __init__(self,data):self.data=data;self.calls=[]
    def get(self,url,**kwargs):self.calls.append(url);return Response(self.data)

class ContentTests(unittest.TestCase):
    def test_different_google_paths_same_image(self):
        data=image_bytes(picture());v=CreativeImageVerifier(data,'https://tpc.googlesyndication.com/pageadimg/imgad?id=original')
        request=Request(data)
        self.assertTrue(v.matches('https://tpc.googlesyndication.com/pimgad/preview',request))
        self.assertEqual(len(request.calls),1)
        self.assertTrue(v.matches('https://tpc.googlesyndication.com/pimgad/preview',request))
        self.assertEqual(len(request.calls),1)
    def test_animated_gif_matches_equivalent_png_frame(self):
        im=picture();other=picture('darkgreen')
        data=image_bytes(im,'GIF',save_all=True,append_images=[other],duration=300,loop=0)
        v=CreativeImageVerifier(data,'https://tpc.googlesyndication.com/pageadimg/imgad?id=x')
        # Compare decoded bytes of a GIF frame re-encoded under a different format.
        decoded=Image.open(io.BytesIO(data));decoded.seek(1)
        self.assertTrue(v.matches('https://tpc.googlesyndication.com/pimgad/abc',Request(image_bytes(decoded.convert('RGB')))))
    def test_unrelated_same_sized_ad_rejected(self):
        v=CreativeImageVerifier(image_bytes(picture()),'https://tpc.googlesyndication.com/original')
        self.assertFalse(v.matches('https://tpc.googlesyndication.com/other',Request(image_bytes(picture('green','Other advertiser')))))
    def test_identical_hostname_does_not_establish_identity(self):
        v=CreativeImageVerifier(image_bytes(picture()),'https://tpc.googlesyndication.com/imgad?id=1')
        self.assertFalse(v.matches('https://tpc.googlesyndication.com/imgad?id=2',Request(image_bytes(Image.new('RGB',(300,600),'white')))))
    def test_unknown_image_host_not_fetched(self):
        v=CreativeImageVerifier(image_bytes(picture()),'https://tpc.googlesyndication.com/imgad?id=1');request=Request(b'bad')
        self.assertFalse(v.matches('https://unrelated.example.com/x',request));self.assertEqual(request.calls,[])
    def test_bad_image_rejected(self):
        v=CreativeImageVerifier(image_bytes(picture()),'https://tpc.googlesyndication.com/imgad?id=1')
        self.assertFalse(v.matches('https://tpc.googlesyndication.com/other',Request(b'not an image')))

class FrameTests(unittest.TestCase):
    def test_masthead_to_ad_and_full_page_both_saved(self):
        class Page:
            def evaluate(self,x):pass
            def wait_for_timeout(self,x):pass
            def screenshot(self,path,full_page):
                assert full_page
                image=Image.new('RGB',(1440,4000),'white');ImageDraw.Draw(image).rectangle((0,0,1440,100),fill='blue');image.save(path)
        class Locator:
            def screenshot(self,path):picture().save(path)
            def bounding_box(self):return {'x':1000,'y':2000,'width':300,'height':600}
        with tempfile.TemporaryDirectory() as tmp:
            result,paths=save_page_images(Page(),Locator(),Path(tmp),'example')
            with Image.open(result['full_page_image']) as im:self.assertEqual(im.size,(1440,4000))
            with Image.open(result['page_image']) as im:
                self.assertEqual(im.size,(1440,2670));self.assertEqual(im.getpixel((0,0)),(0,0,255))
            with Image.open(result['ad_image']) as im:self.assertEqual(im.size,(300,600))

class OverlayTests(unittest.TestCase):
    def test_only_floating_newsletter_dismissed(self):
        node=shutil.which('node')
        if not node:self.skipTest('Node optional for DOM-policy fixture')
        script=r'''
const assert=require('assert');
const cleanup=eval('('+SCRIPT+')');
function run(position,width=1440,hasAd=false,password=false,withClose=false){
 let clicks=0;
 const body={style:{setProperty(){}},getBoundingClientRect:()=>({width:1440,height:5000}),parentElement:null};
 const root={parentElement:body,dataset:{},innerText:'Get the Daily Briefing newsletter in your inbox',
  style:{position,display:'block',visibility:'visible',overflowY:'auto',setProperty(k,v){this[k]=v;}},
  getBoundingClientRect:()=>({width,height:260,bottom:1100}),
  getAttribute:()=>null,matches:()=>false,
  querySelector(sel){
    if(sel.includes('div-gpt-ad'))return hasAd?{}:null;
    if(sel.includes('password'))return password?{}:null;
    return withClose?{click(){clicks++;root.style.display='none';}}:null;
  },querySelectorAll:()=>[]};
 const field={parentElement:root};
 global.innerWidth=1440;global.innerHeight=1100;
 global.document={body,documentElement:body,querySelectorAll:()=>[field]};
 global.getComputedStyle=e=>e.style||{position:'static',overflowY:'auto'};
 const records=cleanup();return {records,root,clicks};
}
assert.strictEqual(run('static').records.length,0);
assert.strictEqual(run('sticky',300).records.length,0);
assert.strictEqual(run('fixed',1440,true).records.length,0);
assert.strictEqual(run('fixed',1440,false,true).records.length,0);
assert.strictEqual(run('fixed').root.style.visibility,'hidden');
assert.strictEqual(run('fixed',1440,false,false,true).clicks,1);
'''.replace('SCRIPT',json.dumps(DISMISS_NEWSLETTERS))
        result=subprocess.run([node,'-e',script],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
