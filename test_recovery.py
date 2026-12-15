import unittest
from datetime import date
from sync_inventory import collect
from master_sync import master_detail
from bc_mapping import parse_bc
class Recovery(unittest.TestCase):
 def test_recover_and_skip(self):
  calls=[]
  def get(path,params):
   calls.append((path,params))
   if path.endswith('list.do'): return {'d':[{'id':1,'transDate':'01/12/2026'},{'id':2,'transDate':'01/11/2026'},{'id':3,'transDate':'01/12/2026'}],'sp':{'pageCount':1}}
   if path=='item/detail.do': return {'d':{'no':'001','name':'Barang','unit1Name':'PCS','itemCategoryName':'Bahan Baku'}}
   if params['id']==3: raise RuntimeError('API')
   return {'d':{'id':1,'number':'RI1','transDate':'01/12/2026','detailItem':[{'id':10,'itemNo':'001','quantity':2,'itemUnitName':'PCS'}]}}
  def recover(code):
   x=master_detail(get,code); return x['unit'],x['category']
  rows,issues,stats=collect(get,'receive-item',date(2026,12,1),date(2026,12,1),'123',{},recover=recover)
  self.assertEqual(len(rows),1); self.assertEqual(rows[0]['code'],'001'); self.assertEqual(stats['outside'],1); self.assertEqual(len(issues),1)
  self.assertFalse(any(p.get('id')==2 for _,p in calls))
 def test_delivery_base_unit(self):
  def get(path,params):
   if path.endswith("list.do"): return {"d":[{"id":1}],"sp":{"pageCount":1}}
   return {"d":{"id":1,"number":"DO1","transDate":"01/12/2026","description":" | 0001 | ","detailItem":[{"id":10,"itemNo":"001","quantity":2,"quantityDefault":24,"itemUnitName":"BOX","item":{"unit1":{"name":"PCS"}}}]}}
  rows,issues,_=collect(get,"delivery-order",date(2026,12,1),date(2026,12,1),"123",{"001":("PCS","FG")})
  self.assertEqual(issues,[]); self.assertEqual(rows[0]["qty"],"-24"); self.assertEqual(rows[0]["kind"],"OUT")
 def test_notes(self): self.assertEqual(parse_bc('Pembelian biasa')[1],'empty')
 def test_wrong_master(self):
  with self.assertRaises(ValueError): master_detail(lambda *a:{'d':{'no':'other'}},'001')
