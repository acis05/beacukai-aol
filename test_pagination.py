import unittest
from master_sync import pages
from accurate_read import PreviewError

class PaginationTests(unittest.TestCase):
 def test_overlap(self):
  stats={}
  def get(path,p):
   self.assertEqual(p['sp.sort'],'id|asc')
   return {'d':[{'id':x} for x in ([1,2] if p['sp.page']==1 else ['2',3])], 'sp':{'pageCount':2}}
  self.assertEqual([x['id'] for x in pages(get,'item/list.do',stats=stats)],[1,2,3])
  self.assertEqual(stats['item/list.do'],1)
 def test_stuck(self):
  calls=[]
  def get(path,p):
   calls.append(p['sp.page']); return {'d':[{'id':1}], 'sp':{'pageCount':2}}
  with self.assertRaisesRegex(PreviewError,'halaman 2 berulang'):
   list(pages(get,'item/list.do'))
  self.assertEqual(calls,[1,2,2,2])
 def test_empty(self):
  self.assertEqual(list(pages(lambda *a:{'d':[],'sp':{'pageCount':0}},'item/list.do')),[])
