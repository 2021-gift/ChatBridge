import ctypes as c,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent/'uia-deps'))
import comtypes.client as cc
from comtypes import GUID
u=c.windll.user32
u.SetProcessDPIAware()
import subprocess,json,re,argparse
parser=argparse.ArgumentParser()
parser.add_argument('command',choices=['list','check','read','switch','history','latest'])
parser.add_argument('name',nargs='?')
parser.add_argument('--pages',type=int,default=1,choices=range(1,11))
args=parser.parse_args()
def fail(s):
 print(json.dumps(dict(ok=False,error=s)))
 sys.exit(4)
acc=cc.GetModule('oleacc.dll')
def find_window():
 global h
 ids=set(map(int,subprocess.check_output(['powershell.exe','-NoProfile','-Command','(Get-Process QQ -ErrorAction SilentlyContinue).Id'],creationflags=subprocess.CREATE_NO_WINDOW,timeout=8).split()))
 if not ids:fail('QQ is not running in this desktop session')
 handles=[]
 @c.WINFUNCTYPE(c.c_int,c.c_void_p,c.c_void_p)
 def collect(hwnd,_):
  pid=c.c_ulong()
  u.GetWindowThreadProcessId(hwnd,c.byref(pid))
  if pid.value in ids:
   cls=c.create_unicode_buffer(128)
   u.GetClassNameW(hwnd,cls,128)
   if cls.value=='Chrome_WidgetWin_1':handles.append(hwnd)
  return 1
 u.EnumWindows(collect,0)
 for visible in (True,False):
  for attempt in range(2):
   matches=[]
   for h in handles:
    if bool(u.IsWindowVisible(h))!=visible:continue
    try:
     refresh()
     if at(side).accChildCount:matches.append(h)
    except Exception:continue
   if len(matches)>1:fail('Multiple QQ chat windows with sidebars')
   if matches:
    h=matches[0]
    refresh()
    return
   if handles:time.sleep(.35)
 fail('QQ chat sidebar unavailable. Check login, chat tab and accessibility in the same Windows session')
def state():
 if not u.IsWindowVisible(h):return 'hidden'
 if u.IsIconic(h):return 'minimized'
 return 'foreground' if u.GetForegroundWindow()==h else 'background'
def walk(n,p=()):
 yield p,n
 for i in range(1,n.accChildCount+1):
  try: child=n.accChild(i).QueryInterface(acc.IAccessible)
  except Exception:continue
  yield from walk(child,p+(i,))
base=(1,1,1,1,1,1,2,1,2,5)
def at(p):
 n=obj
 for i in p:n=n.accChild(i).QueryInterface(acc.IAccessible)
 return n
side=base+(1,1,3,1)
chat=base+(2,2,1,3,1,1)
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
def refresh():
 global obj
 obj=c.POINTER(acc.IAccessible)()
 c.oledll.oleacc.AccessibleObjectFromWindow(h,-4,c.byref(acc.IAccessible._iid_),c.byref(obj))
def title():
 try:
  p=base+(2,1,2,1)
  if re.fullmatch(r'[(（]\d+[)）]',at(p+(2,)).accName(0)):
   return at(p+(1,)).accName(0)
 except Exception:pass
def blocks():
 if title()!=target:fail('Group changed')
 result=[]
 for i in range(1,at(chat).accChildCount+1):
  texts=[n.accName(0) for p,n in walk(at(chat+(i,))) if n.accRole(0)==41 and n.accName(0)]
  if texts:result.append(texts)
 if title()!=target:fail('Group changed')
 return result
def run():
 global target
 items={}
 for i in range(1,at(side).accChildCount+1):
  try:
   name=at(side+(i,1,2,1)).accName(0)
   if name:items[i]=name
  except Exception:pass
 if not items:fail('No accessible sidebar')
 if args.command=='list':return dict(current=title(),items=items)
 if args.command=='switch' and not args.name:fail('Use exact group name')
 if args.name and args.name!=title():
  hits=[i for i,t in items.items() if t==args.name]
  if len(hits)!=1:fail('No unique match')
  row=at(side+(hits[0],))
  if row.accDefaultAction(0) not in ('点击','单击','click','Click'):fail('Unexpected action')
  row.accDoDefaultAction(0)
  time.sleep(2)
  refresh()
 target=title()
 if not target or args.name and args.name!=target:fail('Group not confirmed')
 if args.command=='switch':return dict(title=target)
 if args.command=='latest':
  for i in range(15):
   if title()!=target:fail('Group changed')
   scroll(at(chat+(at(chat).accChildCount,)),True)
   _,y,_,height=at(chat).accLocation(0)
   _,top,_,size=at(chat[:-1]).accLocation(0)
   if y+height<=top+size+4:return dict(bottom=True)
  fail('Bottom unconfirmed')
 data=blocks()
 if not data:fail('No text')
 if args.command=='check':return dict(conversations=len(items),blocks=len(data),minimized=bool(u.IsIconic(h)))
 added=[]
 stop=None
 if args.command=='history':
  for _ in range(args.pages):
   scroll(at(chat+(1,)))
   refresh()
   older=blocks()
   matches=[k for k in range(1,min(len(data),len(older))+1) if older[-k:]==data[:k]]
   if not matches:stop='no_overlap';break
   more=older[:-max(matches)]
   if not more:stop='no_new_text';break
   added.append(len(more))
   data=more+data
 return dict(title=target,blocks=data,added=added,stop=stop)
try:
 find_window()
 before=state()
 result=run()
 after=state()
 if args.command in ('check','list','read') and not args.name and after!=before:
  fail('QQ window state changed')
 print(json.dumps(dict(ok=True,window_before=before,window_after=after,temporarily_restored=False,**result)))
except Exception as e:fail(type(e).__name__+' accessibility layout unavailable')

