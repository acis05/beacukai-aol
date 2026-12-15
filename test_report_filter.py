import os,tempfile,unittest
from datetime import date
from unittest.mock import patch
from sqlalchemy import create_engine,text
os.environ.setdefault('SESSION_SECRET','test-secret-abcdefghijklmnopqrstuvwxyz')
os.environ.setdefault('DATABASE_URL','sqlite:///'+tempfile.mktemp(suffix='.db'))
import app
class ReportFilter(unittest.TestCase):
 def test_all_reports(self):
  e=create_engine('sqlite://')
  with e.begin() as c:
   for sql in ['CREATE TABLE items(code,name,unit,category)','CREATE TABLE movements(ref,day,code,qty,kind)','CREATE TABLE bc(ref,doc_type,doc_no,doc_date)','CREATE TABLE movement_meta(ref,number)','CREATE TABLE movement_cost(ref,value)','CREATE TABLE accurate_categories(code,label)','CREATE TABLE opname(code,day,doc,qty)']: c.execute(text(sql))
   for cat,label in [('BB','Bahan Baku'),('FG','Barang Jadi'),('WIP','WIP'),('ASET','Aset'),('SCRAP','Scrap')]:
    for suffix in ['yes','no']:
     code=cat+suffix
     c.execute(text('INSERT INTO items VALUES (:c,:c,\'PCS\',:cat)'),dict(c=code,cat=cat))
     c.execute(text('INSERT INTO accurate_categories VALUES (:c,:l)'),dict(c=code,l=label))
     for j,qty,kind,day,bc in [(0,10,'IN','2026-01-01',('BC 2.3',None,None)),(1,20,'IN','2026-02-01',(None,'001',None)),(2,-3,'OUT','2026-02-02',(None,None,'2026-02-02')),(3,99,'IN','2026-02-03',(' ',None,'')),(4,50,'IN','2026-02-04',None)]:
      ref=code+str(j); c.execute(text('INSERT INTO movements VALUES (:r,:d,:c,:q,:k)'),dict(r=ref,d=day,c=code,q=qty,k=kind))
      if bc is not None and suffix=='yes': c.execute(text('INSERT INTO bc VALUES (:r,:t,:n,:d)'),dict(r=ref,t=bc[0],n=bc[1],d=bc[2]))
  with patch.object(app,'engine',e):
   a,b=date(2026,2,1),date(2026,2,28)
   for n in (1,2):
    _,rows=app.report(n,a,b); self.assertEqual(len(rows),5); self.assertTrue(all(r[2].endswith('yes') for r in rows))
   for n in range(3,8):
    _,rows=app.report(n,a,b); self.assertEqual(len(rows),2); self.assertTrue(all(tuple(r[3:8])==(10,169,3,0,176) for r in rows))
  e.dispose()
