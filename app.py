import os, secrets, io, time, html, base64, json, threading
from contextvars import ContextVar
from datetime import timedelta
from fastapi.responses import JSONResponse
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.fernet import InvalidToken
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlencode, urlparse
import httpx
from scope_diag import scopes, requested, reason
from dotenv import load_dotenv
from fastapi import Form, FastAPI, Request, UploadFile, File, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import create_engine, text
from openpyxl import load_workbook, Workbook
from cryptography.fernet import Fernet

def date_columns(headers):
    return {i for i, h in enumerate(headers) if str(h).strip().lower().startswith("tanggal")}

def report_date(value, display=False):
    if value is None or value == "":
        return value
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                value = datetime.strptime(str(value), fmt).date()
                break
            except ValueError:
                continue
        else:
            return value
    return value.strftime("%d-%m-%Y") if display else value

load_dotenv()
session_secret=os.getenv('SESSION_SECRET','')
if len(session_secret)<32 or session_secret.startswith(('change-me','ISI_','GANTI_')):
 raise RuntimeError('SESSION_SECRET wajib acak, minimal 32 karakter; lihat RAILWAY.md')
key=HKDF(algorithm=hashes.SHA256(),length=32,salt=None,info=b'it-inventory/oauth-storage/v1').derive(session_secret.encode())
fernet=Fernet(base64.urlsafe_b64encode(key))
app=FastAPI(title="BeaBridge.id")
app.add_middleware(SessionMiddleware,secret_key=session_secret,https_only=os.getenv('HTTPS_ONLY','true').strip().lower()=='true', session_cookie='beabridge_session')
db_url=os.getenv('DATABASE_URL','sqlite:///inventory.db')
if db_url.startswith(('postgres://','postgresql://')):
 db_url='postgresql+psycopg://'+db_url.split('://',1)[1]
if os.getenv('RAILWAY_ENVIRONMENT'):
 for key in ('DATABASE_URL','ADMIN_PASSWORD','SESSION_SECRET'):
  if not os.getenv(key) or os.getenv(key).startswith('change-me'): raise RuntimeError('Missing secure variable: '+key)
 if not db_url.startswith('postgresql+psycopg://'): raise RuntimeError('PostgreSQL required on Railway')
engine=create_engine(db_url,pool_pre_ping=True)
with engine.begin() as c:
 for sql in ['CREATE TABLE IF NOT EXISTS items (code VARCHAR(100) PRIMARY KEY, name TEXT NOT NULL, category VARCHAR(30), unit VARCHAR(30))','CREATE TABLE IF NOT EXISTS movements (ref VARCHAR(200) PRIMARY KEY, day VARCHAR(10), code VARCHAR(100) REFERENCES items(code), qty NUMERIC(24,6), kind VARCHAR(20))','CREATE TABLE IF NOT EXISTS bc (ref VARCHAR(200) PRIMARY KEY, doc_type TEXT, doc_no TEXT, doc_date VARCHAR(10))','CREATE TABLE IF NOT EXISTS settings (k VARCHAR(50) PRIMARY KEY, v TEXT)','CREATE TABLE IF NOT EXISTS accurate_categories (code VARCHAR(100) PRIMARY KEY, label TEXT)', 'CREATE TABLE IF NOT EXISTS audit (event TEXT, stamp VARCHAR(40))']:
  c.execute(text(sql))
with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS movement_cost (ref VARCHAR(200) PRIMARY KEY, value NUMERIC(30,6))'))
 c.execute(text('CREATE TABLE IF NOT EXISTS opname (ref VARCHAR(200) PRIMARY KEY, day VARCHAR(10), code VARCHAR(100), qty NUMERIC(24,6), doc VARCHAR(100))'))
def password_hash(password, salt):
 import hashlib
 return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS app_users (username VARCHAR(80) PRIMARY KEY, salt TEXT NOT NULL, digest TEXT NOT NULL, role VARCHAR(20) NOT NULL)'))
with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS login_sessions (sid VARCHAR(64) PRIMARY KEY, username VARCHAR(80), expires BIGINT)'))
 c.execute(text('CREATE TABLE IF NOT EXISTS disabled_users (username VARCHAR(80) PRIMARY KEY)'))
def canonical_origin(value):
 try:
  u=urlparse(value.strip()); port=u.port
  if u.scheme.lower() not in ('http','https') or not u.hostname or u.username or u.password or u.path not in ('','/') or u.query or u.fragment: return None
  scheme=u.scheme.lower(); host=u.hostname.lower()
  return scheme+'://'+host+(':'+str(port) if port and port != (443 if scheme=='https' else 80) else '')
 except (ValueError,AttributeError): return None
# Explicit public domain: do not derive trust from Host or proxy headers.
OFFICIAL_ORIGIN = 'https://app.beabridge.id'
def allowed_origins():
 allowed = {OFFICIAL_ORIGIN}
 configured = canonical_origin(os.getenv('PUBLIC_ORIGIN',''))
 if configured and (configured.startswith('https://') or (not os.getenv('RAILWAY_ENVIRONMENT') and configured.startswith(('http://localhost','http://127.0.0.1')))):
  allowed.add(configured)
 return allowed

def guard(r:Request):
 origin = r.headers.get('origin')
 if origin is None:
  try:
   ref = urlparse(r.headers.get('referer',''))
   origin = ref.scheme+'://'+ref.netloc
  except ValueError:
   origin = ''
 # Never accept a foreign or opaque Origin, even with a valid session.
 if canonical_origin(origin) not in allowed_origins():
  import logging
  logging.getLogger('uvicorn.error').warning('Origin rejected: path=%s origin_present=%s referer_present=%s', r.url.path, 'origin' in r.headers, 'referer' in r.headers)
  raise HTTPException(403,'Origin tidak sesuai. Pastikan alamat HTTPS resmi dan sertifikat valid, lalu buka ulang halaman login.')
async def auth(r:Request):
 sid=r.session.get('sid',''); role=None; username=None
 with engine.connect() as c:
  row=c.execute(text('SELECT username FROM login_sessions WHERE sid=:s AND expires>:t'),{'s':sid,'t':int(time.time())}).fetchone()
  if row:
   username=row[0]
   if username=='admin': role='admin'
   else: role=c.execute(text('SELECT role FROM app_users WHERE username=:u AND NOT EXISTS (SELECT 1 FROM disabled_users WHERE username=:u)'),{'u':username}).scalar()
 if not role: raise HTTPException(401,'Login diperlukan')
 path=r.url.path
 if path!='/logout':
  if role!='admin' and (path.startswith(('/users','/databases','/oauth','/disconnect','/sync/settings')) or (role=='viewer' and path!='/' and not path.startswith('/report/'))): raise HTTPException(403,'Akses tidak diizinkan')
  if path.startswith('/customs') and role not in ('admin','exim'): raise HTTPException(403,'Akses dokumen BC tidak diizinkan')
  if role=='exim' and path!='/' and not path.startswith(('/report/','/customs')): raise HTTPException(403,'Akses tidak diizinkan')
 r.state.username=username; r.state.role=role
 from ui import identity
 identity.set((username,role))
 return role
@app.get('/login',response_class=HTMLResponse)
def login_page():
 return HTMLResponse(page('Login','<section style="max-width:440px;margin:40px auto"><h2>Selamat datang</h2><form method="post" action="/login"><label>Username<input name="username" autocomplete="username" required></label><label>Password<input name="password" type="password" autocomplete="current-password" required></label><button>Masuk</button></form></section>',login=True),headers={'Cache-Control':'no-store'})
@app.post('/login')
def login(r:Request,username:str=Form(...),password:str=Form(...)):
 guard(r); valid=False
 if len(username)<=80 and len(password)<=256:
  if username=='admin':
   p=os.getenv('ADMIN_PASSWORD',''); valid=bool(p and p!='change-me' and secrets.compare_digest(p.encode(),password.encode()))
  else:
   with engine.connect() as c: row=c.execute(text('SELECT salt,digest FROM app_users WHERE username=:u AND NOT EXISTS (SELECT 1 FROM disabled_users WHERE username=:u)'),{'u':username}).fetchone()
   valid=bool(row and secrets.compare_digest(password_hash(password,row[0]),row[1]))
 if not valid: raise HTTPException(401,'Username atau password salah')
 sid=secrets.token_hex(32)
 with engine.begin() as c:
  c.execute(text('DELETE FROM login_sessions WHERE expires<=:t OR sid=:s'),{'t':int(time.time()),'s':r.session.get('sid','')})
  c.execute(text('INSERT INTO login_sessions VALUES (:s,:u,:t)'),{'s':sid,'u':username,'t':int(time.time())+43200})
 r.session.clear(); r.session['sid']=sid
 return RedirectResponse('/',303)
@app.post('/logout',dependencies=[Depends(auth)])
def logout(r:Request):
 guard(r)
 with engine.begin() as c: c.execute(text('DELETE FROM login_sessions WHERE sid=:s'),{'s':r.session.get('sid','')})
 r.session.clear(); return RedirectResponse('/login',303)
@app.exception_handler(HTTPException)
async def http_error(r:Request,e:HTTPException):
 if e.status_code==401 and r.url.path!='/login': return RedirectResponse('/login',303)
 return HTMLResponse(page('Permintaan belum berhasil','<section><p class="notice">'+html.escape(str(e.detail))+'</p><a class="btn" href="'+('/login' if e.status_code==401 else '/')+'">Kembali</a></section>',login=e.status_code==401),status_code=e.status_code)
def audit(c,event): c.execute(text('INSERT INTO audit VALUES (:e,:t)'),{'e':event,'t':str(time.time())})
def save_token(d):
 import json
 d['expires_at']=time.time()+d['expires_in']; v=fernet.encrypt(json.dumps(d).encode()).decode()
 with engine.begin() as c: c.execute(text("INSERT INTO settings VALUES ('token',:v) ON CONFLICT(k) DO UPDATE SET v=:v"),{'v':v})
def token_request(data):
 r=httpx.post('https://account.accurate.id/oauth/token',data=data,auth=(os.environ['ACCURATE_CLIENT_ID'],os.environ['ACCURATE_CLIENT_SECRET']),timeout=30); r.raise_for_status(); return r.json()
def token_data():
 import json
 with engine.connect() as c: v=c.execute(text("SELECT v FROM settings WHERE k='token'")).scalar()
 if not v: raise HTTPException(409,'Hubungkan Accurate dahulu')
 try: d=json.loads(fernet.decrypt(v.encode()))
 except InvalidToken: raise HTTPException(409,'Token lama tidak dapat dibaca. Hubungkan Accurate kembali melalui halaman utama.')
 if d['expires_at']<time.time()+60:
  new=token_request({'grant_type':'refresh_token','refresh_token':d['refresh_token']}); new.setdefault('refresh_token',d['refresh_token']);
  if 'scope' in d: new.setdefault('scope',d['scope'])
  save_token(new); d=new
 return d
def token(): return token_data()['access_token']
def scope_panel():
 esc=lambda x:html.escape(str(x),quote=True)
 wanted=scopes(requested(os.getenv('ACCURATE_SCOPE','')))
 try: granted=scopes(token_data().get('scope'))
 except Exception: granted=None
 return '<section><h2>Diagnostik izin OAuth</h2><p>Scope diminta: '+esc(' '.join(sorted(wanted)))+'</p><p>Scope diberikan: '+esc(' '.join(sorted(granted)) if granted is not None else 'Belum diketahui; hubungkan ulang')+'</p><ul>'+''.join('<li>'+esc(k)+': '+('Diberikan' if granted is not None and k in granted else 'Belum diberikan' if granted is not None else 'Belum diketahui')+'</li>' for k in sorted(wanted))+'</ul><a class="btn" href="/oauth/start">Otorisasi ulang Accurate</a></section>'
@app.get('/oauth/start',dependencies=[Depends(auth)])
def start(r:Request):
 state=secrets.token_urlsafe(32); r.session['state']=state
 return RedirectResponse('https://account.accurate.id/oauth/authorize?'+urlencode({'client_id':os.environ['ACCURATE_CLIENT_ID'],'redirect_uri':os.environ['ACCURATE_REDIRECT_URI'],'response_type':'code','scope':requested(os.getenv('ACCURATE_SCOPE','')),'state':state}))
@app.get('/oauth/callback',dependencies=[Depends(auth)])
def callback(r:Request,code:str,state:str):
 if not secrets.compare_digest(r.session.pop('state',''),state): raise HTTPException(400,'State salah')
 with engine.begin() as c:
  ensure_idle(c)
  save_token(token_request({'grant_type':'authorization_code','code':code,'redirect_uri':os.environ['ACCURATE_REDIRECT_URI']})); return RedirectResponse('/databases')
def api(url,headers,params=None):
 for attempt in range(4):
  try:
   r=httpx.get(url,headers=headers,params=params,timeout=30); r.raise_for_status(); break
  except (httpx.TransportError,httpx.HTTPStatusError) as e:
   if isinstance(e,httpx.HTTPStatusError) and e.response.status_code not in (429,500,502,503,504): raise
   if attempt==3: raise
   time.sleep(2**attempt)
 d=r.json()
 job=active_job.get(None)
 if job: job_tick(job)
 if not d.get('s'): raise HTTPException(502,'Accurate menolak permintaan')
 return d
def selected_db():
 with engine.connect() as c: return c.execute(text("SELECT v FROM settings WHERE k='db_id' AND EXISTS (SELECT 1 FROM settings WHERE k='token')")).scalar()
def available_dbs():
 return api('https://account.accurate.id/api/db-list.do',{'Authorization':'Bearer '+token()})['d']
@app.get('/databases',response_class=HTMLResponse,dependencies=[Depends(auth)])
def databases():
 current=selected_db(); esc=lambda x:html.escape(str(x),quote=True)
 options=''.join('<option value="'+esc(d['id'])+'"'+(' selected' if str(d['id'])==current else '')+'>'+esc(d.get('alias') or d.get('name') or d['id'])+'</option>' for d in available_dbs())
 return page('Pilih database Accurate','<section><p>Database dikunci setelah data diimpor atau disinkronkan. Gunakan instalasi terpisah untuk perusahaan lain.</p><form method="post" action="/databases/select"><select name="db_id" required>'+options+'</select><button>Simpan pilihan</button></form></section>')
@app.post('/databases/select',dependencies=[Depends(auth)])
async def select_database(r:Request):
 guard(r); form=await r.form(); db_id=str(form.get('db_id',''))
 if db_id not in {str(d['id']) for d in available_dbs()}: raise HTTPException(403,'Database tidak diizinkan')
 with engine.begin() as c:
  ensure_idle(c)
  if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, items, movements, bc IN SHARE ROW EXCLUSIVE MODE'))
  old=c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar() or c.execute(text("SELECT v FROM settings WHERE k='bound_db_id'")).scalar()
  if not c.execute(text("SELECT v FROM settings WHERE k='token'")).scalar(): raise HTTPException(409,'Hubungkan Accurate dahulu')
  if old!=db_id and any(c.execute(text('SELECT COUNT(*) FROM '+t)).scalar() for t in ('items','movements','bc')): raise HTTPException(409,'Data lokal sudah ada. Jangan mencampur perusahaan; gunakan database PostgreSQL baru atau migrasi terverifikasi.')
  c.execute(text("INSERT INTO settings VALUES ('db_id',:v) ON CONFLICT(k) DO UPDATE SET v=:v"),{'v':db_id}); audit(c,'select database '+db_id)
 return RedirectResponse('/',303)
def sync_internal(r:Request):
 db_id=selected_db()
 if not db_id: raise HTTPException(409,'Pilih database Accurate dahulu')
 h={'Authorization':'Bearer '+token()}; d=api('https://account.accurate.id/api/open-db.do',h,{'id':db_id}); host=d['host']; u=urlparse(host)
 if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.accurate.id') or u.username or u.password or u.query or u.fragment: raise HTTPException(502,'Host tidak valid')
 h['X-Session-ID']=d['session']
 from master_sync import master_rows
 def get(path,params): return api(host.rstrip('/')+'/accurate/api/'+path,h,params)
 stats={}
 try: rows=list(master_rows(get,stats))
 except Exception as e: return HTMLResponse(page('Sinkron master gagal','<section><p class="notice">'+html.escape(str(e) if isinstance(e,ValueError) else type(e).__name__)+'</p><p>Periksa scope item_view dan item_category_view serta response detail.</p><a href="/">Kembali</a></section>'),status_code=502)
 with engine.begin() as c:
  if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, items, movements IN SHARE ROW EXCLUSIVE MODE'))
  if c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar()!=db_id: raise HTTPException(409,'Database berubah')
  new_count=0
  for x in rows:
   existing=c.execute(text('SELECT unit FROM items WHERE code=:code'),x).fetchone()
   new_count+=int(existing is None)
   old=existing[0] if existing else None
   if old and x['unit'] and old.casefold()!=x['unit'].casefold() and c.execute(text('SELECT COUNT(*) FROM movements WHERE code=:code'),x).scalar(): raise HTTPException(409,'Satuan berubah untuk '+x['code']+'; rekonsiliasi dahulu')
   c.execute(text('INSERT INTO items(code,name,category,unit) VALUES (:code,:name,:category,:unit) ON CONFLICT(code) DO UPDATE SET name=:name,category=:category,unit=COALESCE(:unit,items.unit)'),x)
   c.execute(text('INSERT INTO accurate_categories(code,label) VALUES (:code,:label) ON CONFLICT(code) DO UPDATE SET label=:label'),x)
  audit(c,'sync items '+str(len(rows)))
 return HTMLResponse(page('Hasil sinkron master','<section><p>Master tersimpan/diperbarui: '+str(len(rows))+'; ID duplikat dilewati: '+str(sum(stats.values()))+'; baru: '+str(new_count)+'; diperbarui: '+str(len(rows)-new_count)+'; satuan belum terbaca: '+str(sum(not x['unit'] for x in rows))+'; kategori BC belum dikenali otomatis: '+str(sum(not x['category'] for x in rows))+'</p></section>'))

CATS=['BB','BP','FG','WIP','ASET','SCRAP']; KINDS=['IN','OUT','PROD','TRANSFER','ADJ','OPEN']
HEADERS={'items':['code','name','category','unit'],'movements':['ref','day','code','qty','kind'],'bc':['ref','doc_type','doc_no','doc_date']}
@app.get('/template/{table}',dependencies=[Depends(auth)])
def template(table:str):
 raise HTTPException(410,'Import Excel dinonaktifkan pada mode uji tanpa dokumen BC')
 return excel(HEADERS[table],[],table)
def excel(headers,rows,name):
 w=Workbook(); s=w.active; s.append(headers)
 dates=date_columns(headers)
 for row in rows:
  s.append([report_date(v) if i in dates else v for i,v in enumerate(row)])
  for cell in s[s.max_row]:
   if isinstance(cell.value,date): cell.number_format="dd-mm-yyyy"
   elif isinstance(cell.value,str): cell.data_type='s'
   elif isinstance(cell.value,(int,float,Decimal)): cell.number_format='#,##0.##'
 b=io.BytesIO(); w.save(b); b.seek(0); return StreamingResponse(b,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':f'attachment; filename={name}.xlsx'})
@app.post('/import/{table}',dependencies=[Depends(auth)])
def upload(r:Request,table:str,file:UploadFile=File(...)):
 guard(r)
 if not selected_db(): raise HTTPException(409,'Pilih database Accurate sebelum import')
 raise HTTPException(410,'Import Excel dinonaktifkan pada mode uji tanpa dokumen BC')
 try:
  raw=file.file.read(5_000_001)
  if len(raw)>5_000_000: raise ValueError('File terlalu besar')
  w=load_workbook(io.BytesIO(raw),read_only=True,data_only=True); rows=iter(w.active.values); cols=HEADERS[table]
  if list(next(rows))!=cols: raise ValueError('Header tidak sesuai template')
  with engine.begin() as c:
   for i,row in enumerate(rows,2):
    if i>100002: raise ValueError('Terlalu banyak baris')
    if all(v is None for v in row): continue
    if len(row)!=len(cols) or any(v is None for v in row): raise ValueError(f'Baris {i} tidak lengkap')
    d=dict(zip(cols,[str(v).strip() for v in row]));
    if table=='items' and d['category'] not in CATS: raise ValueError('Kategori salah')
    if table=='movements':
     d['day']=date.fromisoformat(d['day'][:10]).isoformat(); q=Decimal(d['qty']);
     if not q.is_finite() or q==0 or d['kind'] not in KINDS or (d['kind']=='IN' and q<0) or (d['kind']=='OUT' and q>0): raise ValueError('Mutasi tidak valid')
     if not c.execute(text('SELECT code FROM items WHERE code=:code'),d).scalar(): raise ValueError('Kode barang tidak ditemukan')
     d['qty']=q if engine.dialect.name=='postgresql' else str(q)
    if table=='bc':
     d['doc_date']=date.fromisoformat(d['doc_date'][:10]).isoformat()
     if not c.execute(text('SELECT ref FROM movements WHERE ref=:ref'),d).scalar(): raise ValueError('Referensi mutasi tidak ditemukan')
    c.execute(text(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({','.join(':'+k for k in cols)}) ON CONFLICT({cols[0]}) DO UPDATE SET "+','.join(k+'=:'+k for k in cols[1:])),d)
   audit(c,'import '+table)
 except Exception as e: raise HTTPException(400,'Import gagal pada baris '+str(locals().get('i',1))+': '+(str(e) if isinstance(e,ValueError) else type(e).__name__)) from e
 return RedirectResponse('/',303)
NAMES=['Pemasukan Barang','Pengeluaran Barang','Mutasi Bahan Baku dan Penolong','Mutasi Barang Jadi','Posisi WIP','Mutasi Mesin dan Peralatan','Mutasi Scrap']
# Shared report filter: any non-blank customs field qualifies.
BC_PRESENT = "(NULLIF(TRIM(COALESCE(b.doc_type,'')), '') IS NOT NULL OR NULLIF(TRIM(COALESCE(b.doc_no,'')), '') IS NOT NULL OR NULLIF(TRIM(COALESCE(b.doc_date,'')), '') IS NOT NULL)"

def report(n,start,end):
 if n not in range(1,8) or start>end: raise HTTPException(400,'Filter salah')
 with engine.connect() as c:
  p={'a':start.isoformat(),'b':end.isoformat()}
  if n<=2:
   p['kind']='IN' if n==1 else 'OUT'; sql='SELECT m.day,COALESCE(mm.number,m.ref),m.code,i.name,i.unit,m.qty,b.doc_type,b.doc_no,b.doc_date,mc.value FROM movements m JOIN items i ON i.code=m.code LEFT JOIN bc b ON b.ref=m.ref LEFT JOIN movement_meta mm ON mm.ref=m.ref LEFT JOIN movement_cost mc ON mc.ref=m.ref WHERE m.day BETWEEN :a AND :b AND m.kind=:kind ORDER BY m.day,m.ref'; headers=['Tanggal','Referensi','Kode','Barang','Satuan','Qty bertanda','Jenis BC','Nomor BC','Tanggal BC','Nilai Barang']
  else:
   p['cat']={3:'BB',4:'FG',5:'WIP',6:'ASET',7:'SCRAP'}[n]; sql="SELECT i.code,i.name,i.unit,COALESCE(SUM(CASE WHEN m.day<:a THEN m.qty ELSE 0 END),0),COALESCE(SUM(CASE WHEN m.day BETWEEN :a AND :b AND m.qty>0 AND m.kind<>'ADJ' THEN m.qty ELSE 0 END),0),COALESCE(SUM(CASE WHEN m.day BETWEEN :a AND :b AND m.qty<0 AND m.kind<>'ADJ' THEN -m.qty ELSE 0 END),0),COALESCE(SUM(CASE WHEN m.day BETWEEN :a AND :b AND m.kind='ADJ' THEN m.qty ELSE 0 END),0),COALESCE(SUM(CASE WHEN m.day<=:b THEN m.qty ELSE 0 END),0) FROM items i LEFT JOIN movements m ON m.code=i.code WHERE (i.category=:cat OR (:cat='BB' AND i.category='BP')) GROUP BY i.code,i.name,i.unit ORDER BY i.code"; headers=['Kode','Barang','Satuan','Awal','Masuk','Keluar','Penyesuaian','Akhir']
  if n in (3,4):
   p['label']='bahan baku' if n==3 else 'barang jadi'
   sql=sql.replace("WHERE (i.category=:cat OR (:cat='BB' AND i.category='BP'))", "JOIN accurate_categories ac ON ac.code=i.code WHERE LOWER(TRIM(ac.label))=:label")
  if n<=2:
   sql=sql.replace(' ORDER BY m.day,m.ref', ' AND '+BC_PRESENT+' ORDER BY m.day,m.ref')
  else:
   # Filter individual movements before aggregation, including opening balance.
   sql=sql.replace('LEFT JOIN movements m ON m.code=i.code', 'JOIN movements m ON m.code=i.code JOIN bc b ON b.ref=m.ref')
   sql=sql.replace(' GROUP BY i.code,i.name,i.unit', ' AND m.day<=:b AND '+BC_PRESENT+' GROUP BY i.code,i.name,i.unit')
  rows=c.execute(text(sql),p).fetchall()
  if n>=3:
   headers+=['Hasil Opname','Selisih']
   counts=c.execute(text('SELECT code,day,doc,SUM(qty) FROM opname WHERE day BETWEEN :a AND :b GROUP BY code,day,doc ORDER BY day DESC'),p).fetchall()
   latest={}; ambiguous=set()
   for code,day,doc,qty in counts:
    if code not in latest: latest[code]=(day,doc,qty)
    elif latest[code][0]==day and latest[code][1]!=doc: ambiguous.add(code)
   rows=[tuple(row)+(latest[row[0]][2] if row[0] in latest and row[0] not in ambiguous else None,) for row in rows]
   rows=[row+(Decimal(str(row[-2]))-Decimal(str(row[-1])) if row[-1] is not None else None,) for row in rows]
  return headers,rows
@app.get('/report/{n}',dependencies=[Depends(auth)])
def view(n:int,start:date,end:date,download:bool=False):
 h,rows=report(n,start,end)
 with engine.connect() as c:
  diag=c.execute(text("SELECT kind,COUNT(*) FROM movements WHERE day BETWEEN :a AND :b GROUP BY kind ORDER BY kind"),{'a':start.isoformat(),'b':end.isoformat()}).fetchall()
  total=c.execute(text('SELECT COUNT(*) FROM movements')).scalar()
  unknown=c.execute(text("SELECT COUNT(*) FROM items WHERE category IS NULL OR category=''")).scalar()
 diagnostic='Total mutasi lokal: '+str(total)+'; periode: '+(', '.join(str(k)+': '+str(v) for k,v in diag) or '0 mutasi')+'; barang belum diklasifikasi: '+str(unknown)+'; baris laporan: '+str(len(rows))
 if download:return excel(h,rows,'laporan_'+str(n))
 dates=date_columns(h)
 rows=[tuple(report_date(v,display=True) if i in dates else v for i,v in enumerate(row)) for row in rows]
 esc=lambda x:html.escape(format(x,',.2f').rstrip('0').rstrip('.').translate(str.maketrans(',.','.,')) if isinstance(x,(Decimal,float)) else str(x if x is not None else ''))
 return HTMLResponse(page(NAMES[n-1],'<section><p>Draft — hanya mutasi dengan minimal satu isian Jenis BC, Nomor BC atau Tanggal BC. Saldo laporan 3–7 dihitung dari mutasi ber-BC saja; bukan saldo stok keseluruhan. Nilai barang: cost transaksi jika tersedia. Opname: hasil terakhir dalam periode; kosong jika tidak tersedia atau beberapa dokumen pada tanggal terakhir.</p><p>'+esc(diagnostic)+'</p>'+('<p class="notice">Kategori Accurate: '+('Bahan Baku' if n==3 else 'Barang Jadi')+'. Sumber: histori transaksi lokal hasil sinkronisasi Accurate; saldo awal belum tervalidasi. <a href="/stock-history">Preview histori API 7 hari</a>.</p>' if n in (3,4) else '')+'<a class="btn secondary" href="/#sinkron">Sinkronisasi transaksi</a> '+('<p class="notice">Tidak ada mutasi ber-BC sesuai periode/kategori. Periksa dokumen kepabeanan dan hasil sinkronisasi.</p>' if not rows else '')+'<a href="?start='+str(start)+'&end='+str(end)+'&download=true">Excel</a><table border=1 cellpadding=8><tr>'+''.join('<th>'+esc(x)+'</th>' for x in h)+'</tr>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</table></section>'))
@app.get('/',response_class=HTMLResponse,dependencies=[Depends(auth)])
def home(r:Request):
 with engine.connect() as c:
  counts=[c.execute(text('SELECT COUNT(*) FROM '+t)).scalar() for t in ('items','movements')]
  counts.append(c.execute(text("SELECT COUNT(*) FROM items WHERE category IS NULL OR category=''")).scalar())
  connected=bool(c.execute(text("SELECT v FROM settings WHERE k='token'")).scalar())
 db=selected_db()
 esc=lambda x:html.escape(str(x))
 stats=''.join(f'<article class="metric"><small>{label}</small><strong>{value:,}</strong></article>' for label,value in zip(['Master barang','Baris mutasi lokal','Barang belum diklasifikasi'],counts))
 body='<div class="metrics">'+stats+'</div>'
 if r.state.role in ('admin','operator'):
  body+='<section id="integrasi"><h2>Integrasi Accurate Online</h2><p>Status OAuth: '+('Token tersimpan' if connected else 'Belum terhubung')+' · Database: '+esc(db or 'Belum dipilih')+'</p><div class="actions">'
  if r.state.role=='admin':
   body+='<a class="btn secondary" href="/sync/settings">Pengaturan Sinkronisasi</a> '
   body+='<a class="btn" href="/oauth/start">Hubungkan Accurate</a>'
   if connected: body+='<a class="btn secondary" href="/databases">Pilih database</a><a class="btn secondary" href="/disconnect">Putuskan Data Accurate</a>'
   elif any(counts): body+='<a class="btn secondary" href="/disconnect">Reset data lokal Accurate</a>'
  if db: body+='<form method="post" action="/sync/items"><button>Sinkron master barang</button></form>'
  body+='<a class="btn secondary" href="/sync/jobs">Riwayat sinkronisasi</a></div>'
  if db: body+='<h3>Preview transaksi API (uji baca)</h3><div class="actions">'+''.join(preview_form(k,v) for k,v in MODULES.items())+'</div>'
  body+='</section>'
  if db:
   body+='<section><a class="btn" href="/stock-history">Preview histori stok 7 hari</a></section>'+sync_panel()
   body+='<section><h2>Sinkron Hasil Stok Opname</h2><form method="post" action="/sync/opname"><label>Mulai<input type="date" name="start" required></label><label>Sampai<input type="date" name="end" required></label><button>Sinkron Hasil Opname</button></form></section>'
 if r.state.role=='admin': body+='<section><h2>Hak Akses</h2><a class="btn" href="/users">Kelola pengguna</a></section>'
 if r.state.role in ('admin','exim'): body+='<section><h2>Dokumen Kepabeanan</h2><a class="btn" href="/customs">Kelola Dokumen BC</a></section>'
 body+='<section id="laporan"><h2>7 laporan Bea Cukai</h2><p class="notice">Draft — belum tervalidasi. Laporan menggunakan mutasi lokal. Gunakan sinkronisasi transaksi. Dokumen BC dikelola melalui menu Dokumen Kepabeanan. Saldo awal belum tervalidasi.</p><div class="reports">'+''.join(f'<form class="report" action="/report/{i}"><small>LAPORAN {i:02}</small><h3>{name}</h3><label>Mulai<input type="date" name="start" required></label><label>Sampai<input type="date" name="end" required></label><button>Lihat laporan</button></form>' for i,name in enumerate(NAMES,1))+'</div></section>'
 return page('Dashboard',body)

# Professional interface and read-only transaction preview.
from ui import page
from accurate_read import MODULES, fetch_records, normalize

def preview_form(k,v):
 dates='' if k=='item' else '<label>Mulai<input type="date" name="start" required></label><label>Sampai<input type="date" name="end" required></label>'
 return f'<form method="get" action="/sync/preview/{k}" class="report"><b>{v}</b>{dates}<label>Halaman<input type="number" name="page_no" min="1" value="1" required></label><button class="secondary">Baca data</button></form>'

@app.get('/sync/preview/{module}', dependencies=[Depends(auth)])
def preview(r:Request,module:str,start:str=None,end:str=None,page_no:int=1,download:bool=False):
 import json, logging
 from accurate_read import PreviewError
 if module not in MODULES: raise HTTPException(404)
 esc=lambda v:html.escape(str(v),quote=True)
 stage='OAuth / database'
 def fail(message):
  return HTMLResponse(page(MODULES[module], '<section><h2>Pembacaan belum berhasil</h2><p class="notice">'+esc(message)+'</p><p>Scope yang diperlukan: <code>'+esc(module.replace('-','_')+'_view')+'</code></p><p>Periksa izin di Accurate Developer dan hubungkan ulang OAuth jika scope berubah.</p><a class="btn" href="/#integrasi">Kembali ke integrasi</a></section>'),status_code=502)
 try:
  db_id=selected_db()
  if not db_id: return fail('Pilih database dahulu.')
  td=token_data(); granted=scopes(td.get('scope')); need=module.replace('-','_')+'_view'
  if granted is not None and need not in granted: return fail('Scope belum diberikan oleh Accurate: '+need+'. Otorisasi ulang melalui dashboard.')
  h={'Authorization':'Bearer '+td['access_token']}
  d=api('https://account.accurate.id/api/open-db.do',h,{'id':db_id})
  host=d['host']; u=urlparse(host)
  if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.accurate.id') or u.username or u.password or u.query or u.fragment: return fail('Host Accurate tidak valid.')
  h['X-Session-ID']=d['session']
  def get(path,params):
   nonlocal stage
   stage=path
   response=httpx.get(host.rstrip('/')+'/accurate/api/'+path,headers=h,params=params,timeout=30)
   if response.status_code!=200: raise PreviewError('HTTP '+str(response.status_code)+' pada '+path+' — '+reason(response))
   data=response.json()
   if not isinstance(data,dict): raise PreviewError('Response bukan objek JSON pada '+path)
   if data.get('s') is not True:
    # Do not expose arbitrary upstream messages or credentials.
    raise PreviewError('Accurate menolak '+path+' (s bukan true). Periksa scope, parameter dan izin database.')
   return data
  stage='list/detail'
  records,issues=fetch_records(get,module,start,end,page_no)
  if selected_db()!=db_id: return fail('Database berubah; ulangi pembacaan.')
 except PreviewError as e: return fail(str(e))
 except httpx.HTTPStatusError as e: return fail(stage+': HTTP '+str(e.response.status_code))
 except HTTPException as e: return fail(stage+': '+str(e.detail))
 except Exception as e:
  logging.getLogger('uvicorn.error').warning('Preview %s stage=%s type=%s',module,stage,type(e).__name__)
  return fail(stage+': '+type(e).__name__+'. Periksa log Railway.')
 rows=[]; candidates=[]
 for record in records:
  try:
   mapped=normalize(module,record,issues); rows.extend(mapped)
   if module!='item' and mapped:
    # Only export stable detail IDs; never guess direction or customs classification.
    for line in record.get('detailItem',[]):
     if not isinstance(line,dict) or line.get('id') is None or record.get('id') is None: continue
     single=dict(record,detailItem=[line]); one=normalize(module,single,[])
     if not one: continue
     v=one[0]
     try:
      day=str(v[1]); day=date.fromisoformat(day[:10]).isoformat() if '-' in day[:10] else datetime.strptime(day,'%d/%m/%Y').date().isoformat()
     except ValueError: continue
     ref=f"AOL:{db_id}:{module}:{record['id']}:{line['id']}"
     if len(ref)>200: continue
     candidates.append((ref,day,v[2],None,None,v[4],v[5],v[0]))
  except Exception as e: issues.append('Mapping transaksi '+str(record.get('id','?'))+': '+(str(e) if isinstance(e,PreviewError) else type(e).__name__))
 if download:
  if module=='item': raise HTTPException(400,'Gunakan sinkron master barang')
  w=Workbook(); sheet=w.active; sheet.title='Mutasi'; sheet.append(HEADERS['movements']); info=w.create_sheet('Referensi review'); info.append(['ref','day','code','qty API (belum bertanda)','satuan API','nomor transaksi']);
  for ref,day,code,qty,kind,raw,unit,num in candidates:
   sheet.append([ref,day,code,qty,kind]); info.append([ref,day,code,str(raw),unit,num])
  for ws in w:
   for rr in ws.iter_rows():
    for cell in rr:
     if isinstance(cell.value,str): cell.data_type='s'
  b=io.BytesIO(); w.save(b); b.seek(0); return StreamingResponse(b,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename=review_mutasi.xlsx','Cache-Control':'no-store'})
 headers=['Nomor','Tanggal','Kode','Nama','Qty','Satuan','Gudang','Referensi pekerjaan','Tipe']
 body='<section><p class="notice">Preview saja; tidak mengubah Accurate atau buku mutasi. Detail berhasil: '+str(len(records))+'; kendala: '+str(len(issues))+'</p><a class="btn secondary" href="/#integrasi">Kembali</a>'
 if records and not rows: body+='<p class="notice">Detail tersedia tetapi tidak ada baris barang yang dapat dipetakan. Periksa struktur JSON di bawah; jangan anggap stok nol.</p>'
 if module=='item-adjustment': body+='<p>Qty API ditampilkan apa adanya, belum menentukan arah penyesuaian.</p>'
 if candidates:
  query=urlencode({'start':start or '', 'end':end or '', 'page_no':page_no,'download':'true'})
  body+='<p><a class="btn" href="?'+esc(query)+'">Unduh draft mutasi untuk review</a></p><p>Isi qty bertanda dalam satuan master dan kind pada Excel, lalu import Mutasi persediaan. Hanya baris dengan ID detail stabil disertakan: '+str(len(candidates))+' dari '+str(len(rows))+'. Jangan import ulang transaksi yang sudah dicatat dengan referensi lain.</p>'
 if issues: body+='<ul>'+''.join('<li>'+esc(x)+'</li>' for x in issues)+'</ul>'
 if not records and not issues: body+='<p>Tidak ada transaksi pada halaman/periode ini.</p>'
 if rows: body+='<div class="table-wrap"><table><thead><tr>'+''.join('<th>'+x+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'
 body+='<details><summary>Data detail API (internal admin)</summary><pre>'+esc(json.dumps(records,ensure_ascii=False,indent=2))+'</pre></details></section>'
 return HTMLResponse(page(MODULES[module],body),headers={'Cache-Control':'no-store'})

@app.get('/health')
def health():
 with engine.connect() as c: c.execute(text('SELECT 1'))
 return {'status':'ok'}

from sync_inventory import collect, MODULES as SYNC_MODULES
from bc_mapping import apply_bc

def sync_panel():
 return '<section id="sinkron"><h2>Sinkronisasi transaksi Accurate</h2><p class="notice">Mode draft: penerimaan/pengiriman diasumsikan mutasi eksternal; validasi kepabeanan tetap diperlukan. Penyesuaian belum diposting otomatis. Jangan sinkronkan periode yang sudah diimport manual.</p><form id="batch-sync" method="post" action="/sync/transactions"><label>Mulai<input type="date" name="start" required></label><label>Sampai<input type="date" name="end" required></label><label>Modul<select name="module"><option value="all">Semua transaksi</option>'+''.join('<option value="'+k+'">'+MODULES[k]+'</option>' for k in SYNC_MODULES)+'</select></label><label><input type="checkbox" name="confirm" value="yes" required> Saya sudah memeriksa klasifikasi, satuan, dan tidak ada duplikasi import manual.</label><label><input type="checkbox" name="unfiltered" value="yes"> Diagnostik: baca semua halaman tanpa filter tanggal API (tanggal disaring lokal)</label><button>Sinkronisasi transaksi</button></form><p id="batch-status" role="status"></p><div id="batch-results"></div></section>'

def sync_transactions_internal(r:Request,start:date=Form(...),end:date=Form(...),module:str=Form(...),confirm:str=Form(''),unfiltered:str=Form('')):
 if start>end or confirm!='yes' or module not in (*SYNC_MODULES,'all'): return HTMLResponse(page('Periksa sinkronisasi','<section><p class="notice">Tanggal mulai harus sebelum atau sama dengan tanggal akhir, modul valid dan konfirmasi wajib dicentang.</p><a href="/#sinkron">Kembali</a></section>'),status_code=400)
 db_id=selected_db()
 if not db_id: raise HTTPException(409,'Pilih database dahulu')
 esc=lambda x:html.escape(str(x))
 results=[]
 try:
  h={'Authorization':'Bearer '+token()}; d=api('https://account.accurate.id/api/open-db.do',h,{'id':db_id}); host=d['host']; u=urlparse(host)
  if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.accurate.id') or u.username or u.password or u.query or u.fragment: raise ValueError('Host invalid')
  h['X-Session-ID']=d['session']
  def get(path,params): return api(host.rstrip('/')+'/accurate/api/'+path,h,params)
  for k in SYNC_MODULES if module=='all' else (module,):
   try:
    with engine.connect() as c: masters={x[0]:(x[1],x[2]) for x in c.execute(text('SELECT code,unit,category FROM items'))}
    from master_sync import master_detail
    original=masters.copy(); recovered={}; failed_codes=set()
    def recover(code):
     if code in failed_codes: raise ValueError('Master belum tersedia')
     try: x=master_detail(get,code)
     except Exception:
      failed_codes.add(code); raise
     recovered[code]=x
     return x['unit'],x['category']
    rows,issues,stats=collect(get,k,start,end,db_id,masters,unfiltered=='yes',recover=recover)
    summary=f"Mode: {stats['mode']}; API: {stats['listed']} transaksi, {stats['details']} detail, {stats['outside']} di luar periode"
    summary+=f'; ID duplikat dilewati: {stats.get("duplicates",0)}'
    summary+=f'; Master otomatis: {len(recovered)}; gagal: {len(failed_codes)}'
    if issues and not rows: results.append((MODULES[k],0,summary+'; Tidak disimpan: '+ '; '.join(issues[:30]))); continue
    with engine.begin() as c:
     if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, items, movements, bc IN SHARE ROW EXCLUSIVE MODE'))
     if c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar()!=db_id: raise ValueError('Database berubah')
     current={x[0]:(x[1],x[2]) for x in c.execute(text('SELECT code,unit,category FROM items'))}
     if current!=original: raise ValueError('Master berubah')
     for x in recovered.values():
      c.execute(text('INSERT INTO items(code,name,category,unit) VALUES (:code,:name,:category,:unit)'),x)
      c.execute(text('INSERT INTO accurate_categories(code,label) VALUES (:code,:label) ON CONFLICT(code) DO UPDATE SET label=:label'),x)
     prefix=f'AOL:{db_id}:{k}:'
     existing=c.execute(text('SELECT ref FROM movements WHERE day BETWEEN :a AND :b'),{'a':start.isoformat(),'b':end.isoformat()}).scalars().all()
     if any(not x.startswith(f'AOL:{db_id}:') for x in existing): raise ValueError('Ada mutasi manual pada periode; rekonsiliasi dahulu')
     newrefs={x['ref'] for x in rows}
     if any(x.startswith(prefix) and x not in newrefs and x.rsplit(':',1)[0] not in {r.rsplit(':',1)[0] for r in newrefs} for x in existing): issues.append('Transaksi lama tidak ditemukan; data lama dipertahankan, rekonsiliasi manual diperlukan')
     # A fully normalized transaction is authoritative for its detail IDs.
     from reconciliation import stale_details
     allrefs=c.execute(text('SELECT ref FROM movements WHERE ref LIKE :p'),{'p':prefix+'%'}).scalars().all()
     stale=stale_details(allrefs,newrefs)
     for ref in stale:
      for table in ('movement_cost','movement_meta','movements'):
       c.execute(text('DELETE FROM '+table+' WHERE ref=:r'),{'r':ref})
      audit(c,'detail removed from report '+ref)
     summary+='; detail lama dikeluarkan: '+str(len(stale))
     bc_counts={}
     for row in rows:
      if engine.dialect.name=='postgresql': row['qty']=Decimal(row['qty'])
      c.execute(text('INSERT INTO movements(ref,day,code,qty,kind) VALUES (:ref,:day,:code,:qty,:kind) ON CONFLICT(ref) DO UPDATE SET day=:day,code=:code,qty=:qty,kind=:kind'),row)
      status=apply_bc(c,row,text)
      bc_counts[status]=bc_counts.get(status,0)+1
      c.execute(text('INSERT INTO movement_meta(ref,number,party) VALUES (:ref,:number,:party) ON CONFLICT(ref) DO UPDATE SET number=:number,party=:party'),row)
      if k in ('receive-item','delivery-order'):
       c.execute(text('INSERT INTO movement_cost(ref,value) VALUES (:ref,:value) ON CONFLICT(ref) DO UPDATE SET value=:value'),{'ref':row['ref'],'value':Decimal(row['value']) if row.get('value') is not None and engine.dialect.name=='postgresql' else row.get('value')})
     summary+='; BC: '+', '.join(f'{label}={bc_counts.get(key,0)}' for key,label in [('accurate','Keterangan Accurate'),('accurate_detail','Catatan barang Accurate'),('manual','Manual'),('empty','Belum lengkap'),('invalid','Format salah')])
     audit(c,'sync '+k+' '+str(len(rows)))
    results.append((MODULES[k],len(rows),'Disimpan/diperbarui; '+summary+('; KENDALA: '+'; '.join(issues[:30]) if issues else '') if rows else 'Tidak ada mutasi; '+summary+('; KENDALA: '+'; '.join(issues[:30]) if issues else '')))
   except Exception as e: results.append((MODULES[k],0,'Gagal: '+(str(e) if isinstance(e,ValueError) else type(e).__name__)))
 except Exception as e: results.append(('Koneksi',0,type(e).__name__))
 return HTMLResponse(page('Hasil sinkronisasi','<section><p class="notice">Draft. Periksa semua kendala sebelum menggunakan laporan.</p><table><tr><th>Modul</th><th>Baris</th><th>Status</th></tr>'+''.join('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in x)+'</tr>' for x in results)+'</table><a class="btn" href="/#laporan">Buka laporan</a></section>'),headers={'Cache-Control':'no-store'})

BATCH_SCRIPT = """<script>
(()=>{const f=document.getElementById('batch-sync'); if(!f)return;
f.addEventListener('submit',async e=>{e.preventDefault();if(!f.reportValidity())return;
const data=new FormData(f), a=new Date(data.get('start')+'T00:00:00Z'), b=new Date(data.get('end')+'T00:00:00Z'), day=86400000;
const status=document.getElementById('batch-status'), out=document.getElementById('batch-results'), btn=f.querySelector('button');
if(a>b){status.textContent='Tanggal mulai melebihi tanggal akhir.';return;}
const mods=data.get('module')==='all'?Array.from(f.elements.module.options).map(x=>x.value).filter(x=>x!=='all'):[data.get('module')];
const step=data.get('unfiltered')==='yes'?Math.round((b-a)/day)+1:7;const total=Math.ceil((Math.round((b-a)/day)+1)/step)*mods.length;let done=0, failed=0;btn.disabled=true;out.replaceChildren();
const iso=x=>new Date(x).toISOString().slice(0,10);
try{for(let t=+a;t<=+b;t+=step*day){const end=Math.min(t+(step-1)*day,+b);for(const m of mods){
const label=iso(t)+' – '+iso(end)+' / '+m;status.textContent='Memproses '+(done+1)+'/'+total+' '+label+' — jangan tutup halaman.';
const payload=new FormData();for(const [k,v] of data)payload.set(k,v);payload.set('start',iso(t));payload.set('end',iso(end));payload.set('module',m);
const section=document.createElement('section'), heading=document.createElement('h3');heading.textContent=label;section.append(heading);out.append(section);
try{const res=await fetch(f.action,{method:'POST',body:payload,credentials:'same-origin'});const doc=new DOMParser().parseFromString(await res.text(),'text/html');const table=doc.querySelector('main table');if(!res.ok||!table)throw Error('HTTP '+res.status+' / hasil tidak tersedia');section.append(document.importNode(table,true));if(table.textContent.includes('KENDALA:')||!table.textContent.includes('Disimpan/diperbarui')&&!table.textContent.includes('Tidak ada mutasi;'))failed++;}catch(err){failed++;const p=document.createElement('p');p.textContent='Batch gagal atau status tidak diketahui: '+err.message;section.append(p);}
done++;}}status.textContent='Selesai '+done+'/'+total+' batch; '+failed+' bermasalah. Periksa hasil sebelum membuka laporan.';}finally{btn.disabled=false;}
});})();</script>"""

@app.get('/stock-history',dependencies=[Depends(auth)])
def stock_history(page_no:int=1):
 import json
 if page_no<1: raise HTTPException(400,'Halaman tidak valid')
 db_id=selected_db()
 if not db_id: raise HTTPException(409,'Pilih database dahulu')
 h={'Authorization':'Bearer '+token()}; d=api('https://account.accurate.id/api/open-db.do',h,{'id':db_id}); u=urlparse(d['host'])
 if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.accurate.id') or u.username or u.password or u.query or u.fragment: raise HTTPException(502,'Host tidak valid')
 h['X-Session-ID']=d['session']
 result=api(d['host'].rstrip('/')+'/accurate/api/item/stock-mutation-history.do',h,{'sp.page':page_no,'sp.pageSize':20})
 return HTMLResponse(page('Histori stok Accurate','<section><p>Preview 7 hari terakhir; belum diposting agar tidak menggandakan mutasi.</p><pre>'+html.escape(json.dumps(result,ensure_ascii=False,indent=2))+'</pre><a href="/stock-history?page_no='+str(page_no+1)+'">Halaman berikutnya</a> · <a href="/">Kembali</a></section>'),headers={'Cache-Control':'no-store'})

def sync_opname_internal(r:Request,start:date=Form(...),end:date=Form(...)):
 if start>end: raise HTTPException(400,'Periode salah')
 db_id=selected_db()
 if not db_id: raise HTTPException(409,'Pilih database dahulu')
 try:
  from opname import collect_opname
  h={'Authorization':'Bearer '+token()}; d=api('https://account.accurate.id/api/open-db.do',h,{'id':db_id}); host=d['host']; u=urlparse(host)
  if u.scheme!='https' or not u.hostname or not u.hostname.endswith('.accurate.id') or u.username or u.password or u.query or u.fragment: raise ValueError('Host invalid')
  h['X-Session-ID']=d['session']
  def get(path,params): return api(host.rstrip('/')+'/accurate/api/'+path,h,params)
  with engine.connect() as c: masters=set(c.execute(text('SELECT code FROM items')).scalars())
  rows=collect_opname(get,start,end,masters)
  with engine.begin() as c:
   if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, items, opname IN SHARE ROW EXCLUSIVE MODE'))
   if c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar()!=db_id: raise ValueError('Database berubah')
   c.execute(text('DELETE FROM opname WHERE day BETWEEN :a AND :b'),{'a':start.isoformat(),'b':end.isoformat()})
   for row in rows:
    if engine.dialect.name=='postgresql': row['qty']=Decimal(row['qty'])
    c.execute(text('INSERT INTO opname(ref,day,code,qty,doc) VALUES (:ref,:day,:code,:qty,:doc) ON CONFLICT(ref) DO UPDATE SET day=:day,code=:code,qty=:qty,doc=:doc'),row)
   audit(c,'sync opname '+str(len(rows)))
  return HTMLResponse(page('Hasil sinkron opname','<section><p>Baris tersimpan: '+str(len(rows))+'</p><a href="/#laporan">Buka laporan</a></section>'))
 except Exception as e:
  return HTMLResponse(page('Sinkron opname gagal','<section><p>'+html.escape(str(e) if isinstance(e,ValueError) else type(e).__name__)+'</p><p>Periksa scope stock_opname_result_view dan detail API.</p><a href="/">Kembali</a></section>'),status_code=502)

RESET_TABLES=('sync_job_steps','sync_jobs','bc_source','bc','movement_meta','movement_cost','opname','movements','accurate_categories','items')
@app.get('/disconnect',dependencies=[Depends(auth)])
def disconnect_page(r:Request):
 return HTMLResponse(page('Putuskan Data Accurate','<section><h2>Putuskan koneksi saja</h2><p>Data laporan dan dokumen BC tetap tersimpan.</p><form method="post" action="/disconnect"><button name="mode" value="keep">Putuskan koneksi saja</button></form></section><section><h2>Putuskan koneksi &amp; reset data</h2><p class="notice">Seluruh master, mutasi, opname dan dokumen BC lokal akan dihapus permanen. Backup PostgreSQL terlebih dahulu dan hentikan sinkronisasi. Akun pengguna dan transaksi asli Accurate tidak dihapus. Riwayat audit dipertahankan.</p><form method="post" action="/disconnect"><label>Ketik RESET untuk konfirmasi<input name="confirm" required autocomplete="off" pattern="RESET"></label><button style="background:#a52c35" name="mode" value="reset">Putuskan &amp; reset data</button></form><p><a href="/">Batal</a></p></section>'))
@app.post('/disconnect',dependencies=[Depends(auth)])
def disconnect(r:Request,mode:str=Form('keep'),confirm:str=Form('')):
 guard(r)
 if mode not in ('keep','reset') or (mode=='reset' and confirm!='RESET'): raise HTTPException(400,'Konfirmasi reset tidak sesuai')
 with engine.begin() as c:
  ensure_idle(c)
  if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, items, movements, bc, opname, movement_meta, movement_cost, accurate_categories, bc_source IN SHARE ROW EXCLUSIVE MODE'))
  old=c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar()
  if mode=='keep' and old:
   c.execute(text("INSERT INTO settings VALUES ('bound_db_id',:v) ON CONFLICT(k) DO NOTHING"),{'v':old})
  if mode=='reset':
   for table in RESET_TABLES: c.execute(text('DELETE FROM '+table))
   c.execute(text("DELETE FROM settings WHERE k='bound_db_id'"))
  c.execute(text("DELETE FROM settings WHERE k IN ('token','db_id','auto_sync','auto_nightly')")); audit(c,'disconnect Accurate '+mode+' by '+r.state.username)
 r.session.pop('state',None)
 return RedirectResponse('/',303)
@app.get('/users',dependencies=[Depends(auth)])
def users():
 with engine.connect() as c: rows=c.execute(text('SELECT username,role,CASE WHEN EXISTS (SELECT 1 FROM disabled_users d WHERE d.username=app_users.username) THEN 1 ELSE 0 END FROM app_users ORDER BY username')).fetchall()
 body='<section><p>Admin: akses penuh. Operator: sinkronisasi dan laporan tanpa pengaturan koneksi. Viewer: laporan saja. EXIM: laporan dan dokumen BC. Untuk reset password atau mengubah role, isi username yang sama dan password baru.</p><form method="post" action="/users"><label>Username<input name="username" required maxlength="80"></label><label>Password baru<input name="password" type="password" required minlength="12"></label><label>Hak akses<select name="role"><option value="viewer">Viewer</option><option value="operator">Operator</option><option value="exim">EXIM</option></select></label><button>Simpan pengguna</button></form><table><tr><th>User</th><th>Role</th><th>Status</th><th>Aksi</th></tr>'
 for u,role,disabled in rows:
  e=html.escape(u,quote=True); body+='<tr><td>'+e+'</td><td>'+html.escape(role)+'</td><td>'+('Nonaktif' if disabled else 'Aktif')+'</td><td><form method="post" action="/users/toggle"><input type="hidden" name="username" value="'+e+'"><button>'+('Aktifkan' if disabled else 'Nonaktifkan')+'</button></form><form method="post" action="/users/delete"><input type="hidden" name="username" value="'+e+'"><button>Hapus</button></form></td></tr>'
 return HTMLResponse(page('Manajemen User',body+'</table></section>'))
@app.post('/users',dependencies=[Depends(auth)])
def save_user(r:Request,username:str=Form(...),password:str=Form(...),role:str=Form(...)):
 guard(r)
 import re
 if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',username) or username.lower()=='admin' or not 12<=len(password)<=256 or role not in ('viewer','operator','exim'): raise HTTPException(400,'Data pengguna tidak valid')
 salt=secrets.token_hex(16)
 with engine.begin() as c:
  c.execute(text('INSERT INTO app_users VALUES (:u,:s,:d,:r) ON CONFLICT(username) DO UPDATE SET salt=:s,digest=:d,role=:r'),{'u':username,'s':salt,'d':password_hash(password,salt),'r':role}); audit(c,'save user '+username); c.execute(text('DELETE FROM login_sessions WHERE username=:u'),{'u':username})
 return RedirectResponse('/users',303)
@app.post('/users/delete',dependencies=[Depends(auth)])
def delete_user(r:Request,username:str=Form(...)):
 guard(r)
 with engine.begin() as c: c.execute(text('DELETE FROM app_users WHERE username=:u'),{'u':username}); audit(c,'delete user '+username); c.execute(text('DELETE FROM login_sessions WHERE username=:u'),{'u':username}); c.execute(text('DELETE FROM disabled_users WHERE username=:u'),{'u':username})
 return RedirectResponse('/users',303)

with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS movement_meta (ref VARCHAR(200) PRIMARY KEY, number TEXT, party TEXT)'))
 c.execute(text('CREATE TABLE IF NOT EXISTS customs_audit (stamp TEXT, username TEXT, ref VARCHAR(200), old_data TEXT, new_data TEXT)'))

with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS bc_source (ref VARCHAR(200) PRIMARY KEY, source VARCHAR(20) NOT NULL)'))

@app.get('/customs',response_class=HTMLResponse,dependencies=[Depends(auth)])
def customs(r:Request,start:date=None,end:date=None,q:str='',kind:str='',pending:bool=False,source:str=''):
 esc=lambda x:html.escape(str(x if x is not None else ''),quote=True)
 start=start or date.today().replace(day=1); end=end or date.today()
 if start>end: raise HTTPException(400,'Periode tidak valid')
 db=selected_db()
 with engine.connect() as c:
  rows=c.execute(text("SELECT m.ref,m.day,m.kind,m.code,i.name,i.unit,m.qty,mm.number,mm.party,b.doc_type,b.doc_no,b.doc_date,COALESCE(bs.source,CASE WHEN b.ref IS NOT NULL THEN 'manual' ELSE 'empty' END) FROM movements m JOIN items i ON i.code=m.code LEFT JOIN movement_meta mm ON mm.ref=m.ref LEFT JOIN bc b ON b.ref=m.ref LEFT JOIN bc_source bs ON bs.ref=m.ref WHERE m.day BETWEEN :a AND :b AND m.ref LIKE :prefix ORDER BY m.day,m.ref"),{'a':str(start),'b':str(end),'prefix':f'AOL:{db}:%'}).fetchall()
 rows=[x for x in rows if (not kind or x[2]==kind) and (not q or q.casefold() in ' '.join(str(v or '') for v in x).casefold()) and (not pending or not all(x[9:12])) and (not source or x[12]==source)]
 body=f'<section><form class="actions"><label>Mulai<input type="date" name="start" value="{start}"></label><label>Sampai<input type="date" name="end" value="{end}"></label><label>Cari<input name="q" value="{esc(q)}"></label><label>Jenis transaksi<select name="kind"><option value="">Semua</option><option value="IN" {"selected" if kind=="IN" else ""}>Penerimaan</option><option value="OUT" {"selected" if kind=="OUT" else ""}>Pengiriman</option><option value="PROD" {"selected" if kind=="PROD" else ""}>Produksi</option><option value="ADJ" {"selected" if kind=="ADJ" else ""}>Penyesuaian</option></select></label><label><input type="checkbox" name="pending" value="true" {"checked" if pending else ""}>Belum lengkap</label><label>Sumber BC<select name="source"><option value="" {"selected" if source=="" else ""}>Semua</option><option value="accurate" {"selected" if source=="accurate" else ""}>Keterangan Accurate</option><option value="accurate_detail" {"selected" if source=="accurate_detail" else ""}>Catatan barang Accurate</option><option value="manual" {"selected" if source=="manual" else ""}>Manual</option><option value="empty" {"selected" if source=="empty" else ""}>Belum lengkap</option><option value="invalid" {"selected" if source=="invalid" else ""}>Format salah</option></select></label><button>Cari</button></form></section>'
 body+=f'<section><h2>{len(rows)} baris barang</h2><p>Pilih satu atau beberapa baris, termasuk lintas transaksi. Data yang sudah lengkap tidak ditimpa kecuali diizinkan.</p><form method="post" action="/customs/save"><div class="actions"><label>Jenis BC<input name="doc_type" required maxlength="40" placeholder="BC 2.3"></label><label>Nomor BC<input type="text" name="doc_no" required maxlength="120"></label><label>Tanggal BC<input type="date" name="doc_date" required></label><label><input type="checkbox" name="overwrite" value="yes">Izinkan timpa data BC</label><button>Simpan pilihan</button></div><table><tr><th><input type="checkbox" aria-label="Pilih semua" onchange="document.querySelectorAll(` [name=ref] `.trim()).forEach(x=>x.checked=this.checked)"></th><th>Tanggal transaksi</th><th>Jenis transaksi</th><th>Nomor transaksi</th><th>Supplier / Customer</th><th>Kode</th><th>Barang</th><th>Qty</th><th>Satuan</th><th>Jenis BC</th><th>Nomor BC</th><th>Tanggal BC</th><th>Sumber BC</th></tr>'
 for x in rows:
  ref,day,k,code,name,unit,qty,number,party,dt,dn,dd,src=x
  vals=[day,MODULES.get(ref.split(':')[2],k),number or ref,party,code,name,format(abs(Decimal(str(qty))),',.2f').rstrip('0').rstrip('.'),unit,dt,dn,dd,{"accurate":"Keterangan Accurate","accurate_detail":"Catatan barang Accurate","manual":"Manual","empty":"Belum lengkap","invalid":"Format salah"}.get(src,src)]
  body+='<tr><td><input type="checkbox" name="ref" value="'+esc(ref)+'"></td>'+''.join('<td>'+esc(v)+'</td>' for v in vals)+'</tr>'
 return page('Dokumen Kepabeanan',body+'</table></form></section><section><a href="/customs/audit">Riwayat perubahan</a></section>')

@app.post('/customs/save',dependencies=[Depends(auth)])
async def customs_save(r:Request):
 import json
 guard(r); f=await r.form(); refs=list(dict.fromkeys(f.getlist('ref'))); dt=str(f.get('doc_type','')).strip(); dn=str(f.get('doc_no','')).strip()
 try: dd=date.fromisoformat(str(f.get('doc_date',''))).isoformat()
 except ValueError: raise HTTPException(400,'Tanggal BC tidak valid')
 if not refs or not dt or not dn or len(dt)>40 or len(dn)>120: raise HTTPException(400,'Pilih barang dan lengkapi dokumen BC')
 with engine.begin() as c:
  if engine.dialect.name=='postgresql': c.execute(text('LOCK TABLE settings, movements, bc IN SHARE ROW EXCLUSIVE MODE'))
  db=c.execute(text("SELECT v FROM settings WHERE k='db_id'")).scalar() or c.execute(text("SELECT v FROM settings WHERE k='bound_db_id'")).scalar()
  for ref in refs:
   if not db or not ref.startswith(f'AOL:{db}:') or not c.execute(text("SELECT ref FROM movements WHERE ref=:r"),{'r':ref}).scalar(): raise HTTPException(400,'Referensi transaksi tidak valid')
   old=c.execute(text('SELECT doc_type,doc_no,doc_date FROM bc WHERE ref=:r'),{'r':ref}).fetchone()
   if old and any(old) and f.get('overwrite')!='yes': raise HTTPException(409,'Ada data BC terisi. Tidak ada perubahan disimpan; pilih baris kosong atau izinkan timpa.')
   c.execute(text('INSERT INTO bc VALUES (:r,:t,:n,:d) ON CONFLICT(ref) DO UPDATE SET doc_type=:t,doc_no=:n,doc_date=:d'),{'r':ref,'t':dt,'n':dn,'d':dd})
   c.execute(text("INSERT INTO bc_source(ref,source) VALUES (:r,'manual') ON CONFLICT(ref) DO UPDATE SET source='manual'"),{'r':ref})
   c.execute(text('INSERT INTO customs_audit VALUES (:s,:u,:r,:o,:n)'),{'s':datetime.utcnow().isoformat()+'Z','u':r.state.username,'r':ref,'o':json.dumps(list(old) if old else None),'n':json.dumps([dt,dn,dd])})
 return HTMLResponse(page('Dokumen BC tersimpan',f'<section>{len(refs)} baris diperbarui. <a href="/customs">Kembali</a></section>'))

@app.get('/customs/audit',response_class=HTMLResponse,dependencies=[Depends(auth)])
def customs_audit():
 with engine.connect() as c: rows=c.execute(text('SELECT * FROM customs_audit ORDER BY stamp DESC LIMIT 500')).fetchall()
 return HTMLResponse(page('Riwayat Dokumen BC','<section><table><tr><th>Waktu UTC</th><th>Pengguna</th><th>Referensi</th><th>Sebelum</th><th>Sesudah</th></tr>'+''.join('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in row)+'</tr>' for row in rows)+'</table></section>'))

@app.post('/users/toggle',dependencies=[Depends(auth)])
def toggle_user(r:Request,username:str=Form(...)):
 guard(r)
 with engine.begin() as c:
  if not c.execute(text('SELECT username FROM app_users WHERE username=:u'),{'u':username}).scalar(): raise HTTPException(404,'User tidak ditemukan')
  if c.execute(text('DELETE FROM disabled_users WHERE username=:u'),{'u':username}).rowcount==0: c.execute(text('INSERT INTO disabled_users VALUES (:u)'),{'u':username})
  c.execute(text('DELETE FROM login_sessions WHERE username=:u'),{'u':username}); audit(c,'toggle user '+username)
 return RedirectResponse('/users',303)

# Persistent synchronization journal. One worker per installation, protected by PostgreSQL advisory lock.
active_job=ContextVar('active_job',default=None)
local_lock=threading.Lock()
LOCK_ID=4070404
with engine.begin() as c:
 c.execute(text('CREATE TABLE IF NOT EXISTS sync_jobs (id VARCHAR(40) PRIMARY KEY, db VARCHAR(100), kind VARCHAR(30), args TEXT, status VARCHAR(30), done INTEGER, total INTEGER, calls INTEGER, message TEXT, created BIGINT)'))
 c.execute(text('CREATE TABLE IF NOT EXISTS sync_job_steps (job VARCHAR(40), step INTEGER, message TEXT, PRIMARY KEY(job,step))'))
def ensure_idle(c):
 if engine.dialect.name=='postgresql':
  if not c.execute(text('SELECT pg_try_advisory_xact_lock(:k)'),{'k':LOCK_ID}).scalar(): raise HTTPException(409,'Sinkronisasi sedang berjalan. Tunggu sampai selesai.')
 elif local_lock.locked(): raise HTTPException(409,'Sinkronisasi sedang berjalan.')
def job_tick(job):
 with engine.begin() as c: c.execute(text('UPDATE sync_jobs SET calls=calls+1 WHERE id=:j'),{'j':job})
def job_update(job, status, message):
 with engine.begin() as c: c.execute(text('UPDATE sync_jobs SET status=:s,message=:m WHERE id=:j'),{'s':status,'m':message,'j':job})
def steps(kind,args):
 if kind=='items': yield ('Master barang',sync_internal,{}); return
 a=date.fromisoformat(args['start']); b=date.fromisoformat(args['end'])
 if kind=='opname': yield ('Hasil opname',sync_opname_internal,{'start':a,'end':b}); return
 mods=SYNC_MODULES if args['module']=='all' else (args['module'],)
 while a<=b:
  z=b if args.get('unfiltered')=='yes' else min(b,a+timedelta(days=6))
  for m in mods: yield (f'{a} – {z} / {m}',sync_transactions_internal,dict(start=a,end=z,module=m,confirm='yes',unfiltered=args.get('unfiltered','')))
  if z==b: break
  a=z+timedelta(days=1)
def acquire_job_lock():
 if engine.dialect.name=='postgresql':
  c=engine.connect()
  if c.execute(text('SELECT pg_try_advisory_lock(:k)'),{'k':LOCK_ID}).scalar(): c.commit(); return c
  c.close(); return None
 return True if local_lock.acquire(False) else None
def release_job_lock(lock):
 if lock is True: local_lock.release()
 else:
  try: lock.execute(text('SELECT pg_advisory_unlock(:k)'),{'k':LOCK_ID}); lock.commit()
  finally: lock.close()
def run_job(job,db,kind,args,lock):
 import re
 from html import unescape
 ctx=active_job.set(job)
 try:
  with engine.connect() as c: done=c.execute(text('SELECT done FROM sync_jobs WHERE id=:j'),{'j':job}).scalar()
  warnings=0
  for i,(label,fn,kw) in enumerate(steps(kind,args)):
   if i<done: continue
   if selected_db()!=db: raise ValueError('Database berubah; sinkronisasi dihentikan')
   job_update(job,'running',label)
   response=fn(None,**kw)
   raw=response.body.decode(); main=raw.split('<main>',1)[-1].split('<footer>',1)[0]
   msg=unescape(re.sub('<[^>]+>',' ',main)); msg=' '.join(msg.split())[:12000]
   problem=response.status_code>=400 or (kind=='transactions' and ('Gagal:' in msg or 'KENDALA:' in msg or 'Tidak disimpan:' in msg or 'Koneksi 0' in msg))
   if problem:
    if kind!='transactions': raise ValueError(msg)
    warnings+=1
    msg='KENDALA: '+msg
   with engine.begin() as c:
    c.execute(text('INSERT INTO sync_job_steps VALUES (:j,:i,:m) ON CONFLICT(job,step) DO UPDATE SET message=:m'),{'j':job,'i':i,'m':msg})
    c.execute(text('UPDATE sync_jobs SET done=:n WHERE id=:j'),{'j':job,'n':i+1})
  with engine.connect() as c: prior=c.execute(text('SELECT message FROM sync_job_steps WHERE job=:j'),{'j':job}).scalars().all()
  warnings=max(warnings,sum(any(t in m for t in ('Gagal:','KENDALA:','Tidak disimpan:','Koneksi 0')) for m in prior))
  job_update(job,'warning' if warnings else 'completed',f'Selesai dengan {warnings} batch bermasalah. Periksa hasil; coba ulang untuk rekonsiliasi.' if warnings else 'Sinkronisasi selesai. Periksa hasil dan validasi laporan.')
 except Exception as e:
  job_update(job,'failed',str(e)[:12000] if isinstance(e,ValueError) else type(e).__name__+' — periksa koneksi, izin API dan log Railway.')
 finally:
  active_job.reset(ctx); release_job_lock(lock)
def launch(kind,args,resume=None,automatic=False):
 lock=acquire_job_lock()
 if lock is None: raise HTTPException(409,'Sinkronisasi lain sedang berjalan. Buka riwayat sinkronisasi.')
 try:
  db=selected_db()
  if not db: raise HTTPException(409,'Pilih database Accurate dahulu')
  if automatic and not auto_config()['enabled']: raise HTTPException(409,'Auto sync nonaktif')
  job=resume or secrets.token_hex(16)
  with engine.begin() as c:
   c.execute(text("UPDATE sync_jobs SET status='interrupted',message='Proses terputus; dapat dilanjutkan.' WHERE status='running'"))
   if resume:
    row=c.execute(text('SELECT db,kind,args,status FROM sync_jobs WHERE id=:j'),{'j':job}).fetchone()
    if not row or row[0]!=db or row[3] not in ('failed','interrupted','warning'): raise HTTPException(409,'Pekerjaan tidak dapat dilanjutkan')
    kind,args=row[1],json.loads(row[2]);
    if row[3]=='warning': c.execute(text('UPDATE sync_jobs SET done=0 WHERE id=:j'),{'j':job})
    c.execute(text("UPDATE sync_jobs SET status='running' WHERE id=:j"),{'j':job})
   else:
    total=1 if kind!='transactions' else (1 if args.get('unfiltered')=='yes' else ((date.fromisoformat(args['end'])-date.fromisoformat(args['start'])).days//7+1))*(len(SYNC_MODULES) if args['module']=='all' else 1)
    c.execute(text('INSERT INTO sync_jobs VALUES (:j,:d,:k,:a,:s,0,:t,0,:m,:c)'),dict(j=job,d=db,k=kind,a=json.dumps(args),s='running',t=total,m='Menyiapkan sinkronisasi',c=int(time.time())))
  threading.Thread(target=run_job,args=(job,db,kind,args,lock),daemon=True).start()
 except BaseException:
  release_job_lock(lock); raise
 return RedirectResponse('/sync/jobs/'+job,303)
@app.post('/sync/items',dependencies=[Depends(auth)])
def sync(r:Request):
 guard(r); return launch('items',{})
@app.post('/sync/transactions',dependencies=[Depends(auth)])
def sync_transactions(r:Request,start:date=Form(...),end:date=Form(...),module:str=Form(...),confirm:str=Form(''),unfiltered:str=Form('')):
 guard(r)
 if start>end or confirm!='yes' or module not in (*SYNC_MODULES,'all'): raise HTTPException(400,'Periksa periode, modul dan konfirmasi')
 return launch('transactions',dict(start=start.isoformat(),end=end.isoformat(),module=module,unfiltered=unfiltered))
@app.post('/sync/opname',dependencies=[Depends(auth)])
def sync_opname(r:Request,start:date=Form(...),end:date=Form(...)):
 guard(r)
 if start>end: raise HTTPException(400,'Periode salah')
 return launch('opname',dict(start=start.isoformat(),end=end.isoformat()))
@app.post('/sync/jobs/{job}/resume',dependencies=[Depends(auth)])
def resume_job(r:Request,job:str):
 guard(r); return launch(None,None,job)
@app.get('/sync/jobs',dependencies=[Depends(auth)])
def jobs():
 with engine.connect() as c: rows=c.execute(text('SELECT id,kind,status,done,total FROM sync_jobs ORDER BY created DESC LIMIT 100')).fetchall()
 return HTMLResponse(page('Riwayat sinkronisasi','<section><table><tr><th>Jenis</th><th>Status</th><th>Batch</th></tr>'+''.join(f'<tr><td><a href="/sync/jobs/{x[0]}">{html.escape(x[1])}</a></td><td>{html.escape(x[2])}</td><td>{x[3]}/{x[4]}</td></tr>' for x in rows)+'</table></section>'))
@app.get('/sync/jobs/{job}',dependencies=[Depends(auth)])
def job_page(job:str):
 with engine.connect() as c:
  row=c.execute(text('SELECT kind,status,done,total,calls,message FROM sync_jobs WHERE id=:j'),{'j':job}).fetchone()
  results=c.execute(text('SELECT message FROM sync_job_steps WHERE job=:j ORDER BY step DESC LIMIT 30'),{'j':job}).scalars().all()
 if not row: raise HTTPException(404,'Pekerjaan tidak ditemukan')
 kind,status,done,total,calls,message=row
 if status=='running':
  lock=acquire_job_lock()
  if lock is not None:
   try:
    with engine.begin() as c:
     changed=c.execute(text("UPDATE sync_jobs SET status='interrupted',message='Proses terputus; klik lanjutkan.' WHERE id=:j AND status='running'"),{'j':job}).rowcount
    if changed: status='interrupted'; message='Proses terputus; klik lanjutkan.'
   finally: release_job_lock(lock)
 body=f'<section><h2>{html.escape(kind)} — {html.escape(status)}</h2><progress value="{done}" max="{max(total,1)}" style="width:100%;height:24px"></progress><p>{done}/{total} batch selesai · {calls} respons API berhasil</p><p>{html.escape(message)}</p>'
 if status=='running': body+='<p>Halaman boleh ditutup. Status diperbarui setiap 4 detik.</p><script>setTimeout(()=>location.reload(),4000)</script>'
 if status in ('failed','interrupted','warning'): body+=f'<form method="post" action="/sync/jobs/{job}/resume"><button>Lanjutkan / coba ulang</button></form>'
 body+='<a class="btn secondary" href="/sync/jobs">Riwayat</a> <a class="btn secondary" href="/">Dashboard</a></section><section><h2>Hasil batch terakhir</h2>'+''.join('<p>'+html.escape(x)+'</p>' for x in results)+'</section>'
 return HTMLResponse(page('Status sinkronisasi',body),headers={'Cache-Control':'no-store'})
@app.get('/favicon.ico',include_in_schema=False)
def favicon():
 from fastapi.responses import FileResponse
 return FileResponse(os.path.join(os.path.dirname(__file__),'favicon.png'),media_type='image/png')

# Persistent schedule, using the same exclusive job lock as manual sync.
from zoneinfo import ZoneInfo
import logging
AUTO_DEFAULT={'enabled':False,'interval':15,'days':7}
def auto_config():
 with engine.connect() as c:
  raw=c.execute(text("SELECT v FROM settings WHERE k='auto_sync'")).scalar()
 return dict(AUTO_DEFAULT,**json.loads(raw)) if raw else AUTO_DEFAULT.copy()

@app.get('/sync/settings',dependencies=[Depends(auth)])
def auto_settings(r:Request):
 cfg=auto_config()
 def opts(values,key):
  return ''.join(f'<option value="{v}"'+(' selected' if cfg[key]==v else '')+f'>{v}</option>' for v in values)
 return HTMLResponse(page('Pengaturan Sinkronisasi','<section><form method="post"><label><input type="checkbox" name="enabled" value="yes" '+('checked' if cfg['enabled'] else '')+'>Aktifkan sinkronisasi otomatis</label><label>Interval transaksi (menit)<select name="interval">'+opts((5,15,30,60),'interval')+'</select></label><label>Periksa ulang (hari)<select name="days">'+opts((7,30,90),'days')+'</select></label><p>Master setiap 60 menit, opname setiap 30 menit. Pemeriksaan malam mencakup minimal 7 hari. Jadwal mengikuti WIB dan menunggu pekerjaan aktif selesai. Perubahan di luar periode perlu sinkron manual.</p><button>Simpan</button></form><a href="/sync/jobs">Riwayat sinkronisasi</a></section>'))

@app.post('/sync/settings',dependencies=[Depends(auth)])
def save_auto_settings(r:Request,enabled:str=Form(''),interval:int=Form(15),days:int=Form(7)):
 guard(r)
 if interval not in (5,15,30,60) or days not in (7,30,90): raise HTTPException(400,'Pengaturan tidak valid')
 with engine.begin() as c:
  c.execute(text("INSERT INTO settings VALUES ('auto_sync',:v) ON CONFLICT(k) DO UPDATE SET v=:v"),{'v':json.dumps(dict(enabled=enabled=='yes',interval=interval,days=days))})
  audit(c,'auto sync settings '+r.state.username)
 return RedirectResponse('/sync/settings',303)

def auto_tick():
 cfg=auto_config(); db=selected_db()
 if not cfg['enabled'] or not db: return
 now=datetime.now(ZoneInfo('Asia/Jakarta')); today=now.date(); stamp=int(time.time())
 with engine.connect() as c:
  last={k:c.execute(text('SELECT MAX(created) FROM sync_jobs WHERE db=:d AND kind=:k'),{'d':db,'k':k}).scalar() or 0 for k in ('items','transactions','opname')}
  nightly=c.execute(text("SELECT v FROM settings WHERE k='auto_nightly'")).scalar()
 # Most overdue job first, so a slow module cannot starve the others.
 due=[((stamp-last[k])/seconds,k) for k,seconds in [('items',3600),('opname',1800),('transactions',cfg['interval']*60)] if stamp-last[k]>=seconds]
 night=now.hour>=1 and nightly!=db+':'+str(today) and stamp-last['transactions']>=cfg['interval']*60
 if night: due.append(((stamp-last['transactions'])/(cfg['interval']*60)+0.01,'night'))
 if not due: return
 _,kind=max(due); days=cfg['days']; args={}
 if kind!='items': args=dict(start=str(today-timedelta(days=days-1)),end=str(today))
 if kind in ('transactions','night'): args.update(module='all',unfiltered='')
 try: response=launch('transactions' if kind=='night' else kind,args,automatic=True)
 except HTTPException as e:
  if e.status_code==409: return
  raise
 if kind=='night':
  with engine.begin() as c: c.execute(text("INSERT INTO settings VALUES ('auto_nightly',:v) ON CONFLICT(k) DO UPDATE SET v=:v"),{'v':db+':'+str(today)})

_auto_stop=threading.Event()
def auto_loop():
 while not _auto_stop.wait(30):
  try: auto_tick()
  except Exception: logging.getLogger('beabridge').exception('Auto sync scheduler error')
@app.on_event('startup')
def start_auto_scheduler():
 _auto_stop.clear(); threading.Thread(target=auto_loop,daemon=True).start()
@app.on_event('shutdown')
def stop_auto_scheduler(): _auto_stop.set()
