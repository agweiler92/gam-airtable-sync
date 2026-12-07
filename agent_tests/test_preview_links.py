import tempfile,types,unittest
from gam_agent.preview_links import minimum_preview_pairs,generate_preview_links


class PreviewLinkTests(unittest.TestCase):
 def test_four_creatives_three_publications_need_four_links(self):
  candidates=[{'sites':['A','B','C']} for _ in range(4)]
  pairs=minimum_preview_pairs(candidates)
  self.assertEqual(len(pairs),4);self.assertEqual({i for i,_ in pairs},set(range(4)));self.assertEqual({s for _,s in pairs},{'A','B','C'})

 def test_one_creative_three_publications_needs_three_links(self):
  pairs=minimum_preview_pairs([{'sites':['A','B','C']}])
  self.assertEqual(set(pairs),{(0,'A'),(0,'B'),(0,'C')})

 def test_matching_respects_targeting_and_avoids_extra_links(self):
  candidates=[{'sites':['A','B']},{'sites':['A','C']},{'sites':['A']}]
  pairs=minimum_preview_pairs(candidates)
  self.assertEqual(len(pairs),3)
  self.assertEqual({s for _,s in pairs},{'A','B','C'})
  for index,site in pairs:self.assertIn(site,candidates[index]['sites'])

 def test_every_creative_is_kept_when_sizes_repeat(self):
  self.assertEqual(len(minimum_preview_pairs([{'sites':['A']} for _ in range(5)])),5)

 def test_api_links_cover_creatives_sizes_and_publications_without_a_browser(self):
  sizes=[(300,250),(300,600),(970,250),(320,100)]
  assets=[{'asset_id':str(i),'asset':{'width':w,'height':h}} for i,(w,h) in enumerate(sizes)]
  sites=['A','B','C'];plan={'line_items':[{'sites':sites,'creatives':assets}]}
  booked={'line_items':[{'id':11,'sites':sites,'creatives':[{'id':100+i,'asset_id':str(i),'name':'Ad '+str(i)} for i in range(4)]}]}
  config={'preview_url_pools':{s:['https://'+s.lower()+'.example/section'] for s in sites}}
  class GAM:
   def service(self,name):
    assert name=='LineItemCreativeAssociationService';return self
   def getPreviewUrl(self,line,creative,page):return page+'?google_preview=example&creativeId='+str(creative)
  with tempfile.TemporaryDirectory() as tmp:
   result=generate_preview_links(plan,booked,config,tmp,GAM())
  self.assertTrue(result['preview_coverage']['complete']);self.assertEqual(len(result['preview_links']),4)
  self.assertEqual(result['preview_coverage']['sizes_covered'],['300x250','300x600','320x100','970x250'])
  self.assertFalse(any(p['appearance_verified'] for p in result['preview_links']))
  self.assertEqual(result['preview_failures'],[])

 def test_api_failure_does_not_claim_complete_coverage(self):
  plan={'line_items':[{'sites':['A'],'creatives':[{'asset_id':'x','asset':{'width':300,'height':600}}]}]}
  booked={'line_items':[{'id':1,'sites':['A'],'creatives':[{'id':2,'asset_id':'x','name':'Ad'}]}]}
  class GAM:
   def service(self,*a):raise RuntimeError('private provider details')
  with tempfile.TemporaryDirectory() as tmp:r=generate_preview_links(plan,booked,{'preview_url_pools':{'A':['https://a.example/']}},tmp,GAM())
  self.assertFalse(r['preview_coverage']['complete']);self.assertEqual(r['preview_links'],[])
  self.assertNotIn('private provider details',str(r))
