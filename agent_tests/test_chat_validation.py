import unittest
from unittest.mock import patch
from gam_agent.chat_validation import ReadOnlyGAM
from gam_agent.gam import GAM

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
