import sys,ctypes as c,collections,subprocess,json,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'uia-deps'))
import comtypes.client as cc
u=c.windll.user32
u.SetProcessDPIAware()
acc=cc.GetModule('oleacc.dll')
m=cc.GetModule('UIAutomationCore.dll')
a=cc.CreateObject(m.CUIAutomation8,interface=m.IUIAutomation)
def windows():
 out=subprocess.check_output(['powershell','-NoProfile','-Command','Get-Process Weixin,WXWork,DingTalk,Feishu,Lark -ErrorAction SilentlyContinue|Where-Object MainWindowHandle -ne 0|ForEach-Object {"$($_.ProcessName) $($_.MainWindowHandle)"};exit 0'])
 return {line.split()[0]:int(line.split()[1]) for line in out.decode().splitlines()}
def obj(h):
 o=c.POINTER(acc.IAccessible)()
 c.oledll.oleacc.AccessibleObjectFromWindow(h,-4,c.byref(acc.IAccessible._iid_),c.byref(o))
 return o
def tree(n,p=()):
 yield p,n
 if len(p)>35:return
 for i in range(1,min(n.accChildCount,500)+1):
  try:k=n.accChild(i).QueryInterface(acc.IAccessible)
  except Exception:continue
  yield from tree(k,p+(i,))
