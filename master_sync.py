from accurate_read import name, obj, PreviewError
import re
ALIASES={'bb':'BB','bahan baku':'BB','raw material':'BB','bp':'BP','bahan penolong':'BP','fg':'FG','barang jadi':'FG','finished goods':'FG','wip':'WIP','barang dalam proses':'WIP','aset':'ASET','mesin dan peralatan':'ASET','scrap':'SCRAP','barang sisa produksi':'SCRAP'}
def category_code(label): return ALIASES.get(' '.join(label.casefold().split()))
from pagination import Pagination
def pages(get,path,params=None,stats=None):
 pager=Pagination(get,path); p=1
 while True:
  entries,count=pager.read(p,params or {})
  if stats is not None: stats[path]=pager.duplicates
  yield from entries
  if p>=count: break
  p+=1

def master_detail(get,code):
 r=get("item/detail.do",{"no":code})["d"]
 if not isinstance(r,dict) or str(r.get("no"))!=code or not r.get("name"): raise PreviewError("Detail master tidak cocok: "+code)
 label=name(r.get("itemCategoryName") or r.get("itemCategory"))
 cid=r.get("itemCategoryId") or obj(r.get("itemCategory")).get("id")
 if not label and cid is not None:
  label=name(get("item-category/detail.do",{"id":cid})["d"])
 unit=name(r.get("unit1Name") or r.get("unit1"))
 if not unit: raise PreviewError("Satuan master kosong: "+code)
 return dict(code=code,name=r["name"],unit=unit,category=category_code(label),label=label)

def master_rows(get,stats=None):
 categories={str(x['id']):name(x) for x in pages(get,'item-category/list.do',stats=stats)}
 for entry in pages(get,'item/list.do',{'fields':'id,no,name'},stats=stats):
  r=get('item/detail.do',{'id':entry['id']})['d']
  if not isinstance(r,dict) or str(r.get('id'))!=str(entry['id']): raise PreviewError('Detail master tidak valid')
  label=name(r.get('itemCategoryName') or r.get('itemCategory')) or categories.get(str(r.get('itemCategoryId') or obj(r.get('itemCategory')).get('id')),'')
  unit=name(r.get('unit1Name') or r.get('unit1'))
  yield dict(code=str(r['no']),name=r['name'],unit=unit or None,category=category_code(label),label=label)
