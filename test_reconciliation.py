import unittest
from reconciliation import stale_details
class Reconcile(unittest.TestCase):
 def test_removed_detail(self):
  self.assertEqual(stale_details(['A:1:1','A:1:2','A:2:1'],['A:1:1']),['A:1:2'])
 def test_empty_preserves(self):
  self.assertEqual(stale_details(['A:1:1'],[]),[])
 def test_other_transaction_preserved(self):
  self.assertEqual(stale_details(['A:11:1'],['A:1:1']),[])
