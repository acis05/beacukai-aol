import os, tempfile, time, unittest
os.environ.setdefault('SESSION_SECRET','test-secret-abcdefghijklmnopqrstuvwxyz')
os.environ.setdefault('DATABASE_URL','sqlite:///'+tempfile.mktemp(suffix='.db'))
import app
from sqlalchemy import text
from fastapi.responses import HTMLResponse
from unittest.mock import patch
class Jobs(unittest.TestCase):
 def test_batches(self):
  args=dict(start='2026-01-01',end='2026-01-15',module='all')
  self.assertEqual(len(list(app.steps('transactions',args))),3*len(app.SYNC_MODULES))
 def test_background(self):
  with app.engine.begin() as c:
   for k,v in [('db_id','123'),('token','test')]: c.execute(text('INSERT INTO settings VALUES (:k,:v) ON CONFLICT(k) DO UPDATE SET v=:v'),dict(k=k,v=v))
  with patch.object(app,'sync_internal',return_value=HTMLResponse('<main>Master OK</main>')):
   response=app.launch('items',{}); job=response.headers['location'].split('/')[-1]
   for _ in range(100):
    with app.engine.connect() as c: row=c.execute(text('SELECT status,done FROM sync_jobs WHERE id=:j'),dict(j=job)).fetchone()
    if row[0]!='running': break
    time.sleep(.02)
   self.assertEqual(tuple(row),('completed',1))
if __name__=='__main__': unittest.main()
