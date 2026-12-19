from probe import *
import argparse
import feishu_uia
def at(n,path):
 for i in path:n=n.accChild(i).QueryInterface(acc.IAccessible)
 return n
side=(1,)*9+(2,2,1,2)
body=(1,)*6+(2,)+(1,)*10
def entries(root):
 v=at(root,side)
 out={}
 for i in range(1,v.accChildCount+1):
  try:
   t=at(v,(i,1,1,1,1,2,1,1))
   if t.accRole(0)==41 and t.accName(0):out[i]=t.accName(0)
  except Exception:pass
 return out
from comtypes import GUID
def scroll(n,bottom=False):
 from comtypes import IUnknown,COMMETHOD,HRESULT
 class Service(IUnknown):
  _iid_=GUID('{6D5140C1-7436-11CE-8034-00AA006009FA}')
  _methods_=[COMMETHOD([],HRESULT,'QueryService',(['in'],c.POINTER(GUID),'sid'),(['in'],c.POINTER(GUID),'iid'),(['out'],c.POINTER(c.c_void_p),'res'))]
 class IA2(acc.IAccessible):
  _iid_=GUID('{E89F726E-C4F4-4C19-BB19-B647D7FA8478}')
  _methods_=[COMMETHOD([],HRESULT,'slot'+str(i)) for i in range(4)]+[COMMETHOD([],HRESULT,'scrollTo',(['in'],c.c_int,'edge'))]
 ptr=n.QueryInterface(Service).QueryService(c.byref(acc.IAccessible._iid_),c.byref(IA2._iid_))
 c.cast(ptr,c.POINTER(IA2)).scrollTo(3 if bottom else 2)
 time.sleep(1)

def legacy(h):
 root=obj(h)
 items=entries(root)
 if not items:raise ValueError()
 if args.command=='list':return dict(items=items)
 if args.name:
  hits=[i for i,t in items.items() if t==args.name]
  if len(hits)!=1:raise ValueError()
  at(root,side+(hits[0],1,1,1,1)).accDoDefaultAction(0)
  time.sleep(2)
 root=obj(h)
 title=at(root,body+(1,1,2,1,1)).accName(0)
 if title not in items.values() or (args.name and args.name!=title):raise ValueError()
 pane=at(root,body+(2,1,1,1,1,1,1))
 rows=[n.accName(0) for p,n in tree(pane) if n.accRole(0)==41 and n.accName(0)]
 if not rows:raise ValueError()
 added=[]
 if args.command in ('history','latest'):
  for _ in range(args.pages):
   edge=[n for p,n in tree(pane) if n.accRole(0)==41 and n.accName(0)]
   if not edge:raise ValueError()
   scroll(edge[0 if args.command=='history' else -1],args.command=='latest')
   root=obj(h)
   if at(root,body+(1,1,2,1,1)).accName(0)!=title:raise ValueError()
   pane=at(root,body+(2,1,1,1,1,1,1))
   new=[n.accName(0) for p,n in tree(pane) if n.accRole(0)==41 and n.accName(0)]
   if args.command=='latest':rows=new;break
   overlap=[k for k in range(2,min(len(rows),len(new))+1) if new[-k:]==rows[:k]]
   if not overlap or max(overlap)==len(new):break
   extra=new[:-max(overlap)]
   rows=extra+rows
   added.append(len(extra))
 if at(obj(h),body+(1,1,2,1,1)).accName(0)!=title:raise ValueError()
 if args.command=='check':return dict(count=len(items),parts=len(rows),minimized=bool(u.IsIconic(h)))
 return dict(title=title,parts=rows,added=added)

def run():
 result=feishu_uia.run(a,m,u,args)
 if result is not None:return result
 h=windows()['Feishu']
 pid=c.c_ulong()
 u.GetWindowThreadProcessId(h,c.byref(pid))
 before=feishu_uia.state(u,h,pid.value)
 if before=='hidden':raise feishu_uia.FeishuError('sidebar_unavailable')
 result=legacy(h)
 after=feishu_uia.state(u,h,pid.value)
 if after!=before:raise feishu_uia.FeishuError('window_state_changed')
 return dict(source='feishu_msaa',window_before=before,window_after=after,temporarily_restored=False,**result)
if __name__=='__main__':
 p=argparse.ArgumentParser()
 p.add_argument('command',choices=['list','check','read','history','latest'])
 p.add_argument('name',nargs='?')
 p.add_argument('--pages',type=int,choices=range(1,11),default=1)
 args=p.parse_args()
 try:print(json.dumps(dict(ok=True,**run())))
 except feishu_uia.FeishuError as e:print(json.dumps(dict(ok=False,error=str(e))));sys.exit(4)
 except Exception as e:print(json.dumps(dict(ok=False,error=type(e).__name__+' - cannot verify active Feishu chat')));sys.exit(4)

