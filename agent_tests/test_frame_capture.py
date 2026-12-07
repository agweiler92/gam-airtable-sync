import io,types,unittest
from PIL import Image
from gam_agent.preview_capture import verified_slot
from gam_agent.capture_support import CreativeImageVerifier

SLOT='div-gpt-ad-oakland'
class ImageLocator:
    def evaluate(self,expression):
        return {'src':'https://tpc.googlesyndication.com/pimgad/1754236078363182661',
          'loaded':True,'visible':True,'width':300,'height':600}
    def bounding_box(self):return {'x':1000,'y':400,'width':300,'height':600}
class Images:
    def count(self):return 1
    def nth(self,i):return ImageLocator()
class Wrapper:
    def count(self):return 1
    def bounding_box(self):return {'x':1000,'y':400,'width':300,'height':0}
class Frame:
    def __init__(self,parent,owner):self.parent_frame=parent;self.owner=owner
    def frame_element(self):return types.SimpleNamespace(evaluate=lambda expr,ids:self.owner if self.owner in ids else None)
    def locator(self,selector):return Images()
class Page:
    def __init__(self,owner=SLOT):
        self.main_frame=object();self.frames=[self.main_frame,Frame(self.main_frame,owner)]
        self.context=types.SimpleNamespace(request=object())
    def evaluate(self,expression):return [{'slot':SLOT,'line_item_id':None,'creative_id':None}]
    def locator(self,selector):return Wrapper()
class Verifier:
    def __init__(self,result):self.result=result
    def matches(self,url,request):return self.result

class FrameCaptureTests(unittest.TestCase):
    def test_zero_height_outer_wrapper_does_not_hide_verified_frame_image(self):
        match=verified_slot(Page(),11111,22222,'https://tpc.googlesyndication.com/pageadimg/imgad?id=abc',verifier=Verifier(True))
        self.assertIsNotNone(match)
        self.assertEqual(match['slot_id'],SLOT)
        self.assertEqual(match['method'],'creative_image_content')
        self.assertEqual(match['element_kind'],'image')
        self.assertEqual(match['locator'].bounding_box()['height'],600)
    def test_wrong_image_in_known_slot_is_rejected(self):
        self.assertIsNone(verified_slot(Page(),1,2,'https://tpc.googlesyndication.com/imgad?id=abc',verifier=Verifier(False)))
    def test_image_outside_known_gpt_slot_is_rejected(self):
        self.assertIsNone(verified_slot(Page(owner=None),1,2,'https://tpc.googlesyndication.com/imgad?id=abc',verifier=Verifier(True)))
    def test_rendered_response_can_verify_without_second_download(self):
        stream=io.BytesIO();Image.new('RGB',(300,600),'navy').save(stream,format='PNG');data=stream.getvalue()
        verifier=CreativeImageVerifier(data,'https://tpc.googlesyndication.com/imgad?id=abc')
        verifier.add_rendered_response('https://tpc.googlesyndication.com/pimgad/123',data)
        class NoNetwork:
            def get(self,*args,**kwargs):raise AssertionError('Rendered image should be reused')
        self.assertTrue(verifier.matches('https://tpc.googlesyndication.com/pimgad/123',NoNetwork()))
    def test_failed_download_does_not_poison_later_rendered_response(self):
        stream=io.BytesIO();Image.new('RGB',(300,600),'navy').save(stream,format='PNG');data=stream.getvalue()
        verifier=CreativeImageVerifier(data,'https://tpc.googlesyndication.com/imgad?id=abc')
        class FailedRequest:
            def get(self,*args,**kwargs):return types.SimpleNamespace(status=403)
        url='https://tpc.googlesyndication.com/pimgad/123'
        self.assertFalse(verifier.matches(url,FailedRequest()))
        verifier.add_rendered_response(url,data)
        self.assertTrue(verifier.matches(url,FailedRequest()))
