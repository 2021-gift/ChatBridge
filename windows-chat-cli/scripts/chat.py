import os,sys,subprocess,json,shutil
from pathlib import Path
base=Path(__file__).resolve().parent
def error(msg):
 print(json.dumps(dict(ok=False,error=msg)))
 sys.exit(2)
if sys.argv[1:] in (['--help'],['-h']):
 print('chat.py qq|feishu check|list|read|history|latest [title] [--pages 1-10]\nchat.py qq switch TITLE\nchat.py wechat|wxwork|dingtalk check|read')
 sys.exit()
if len(sys.argv)<3:error('Use --help')
app,op,*rest=sys.argv[1:]
if app in ('qq','feishu'):
 if op not in ('list','check','read','history','latest') and not (app=='qq' and op=='switch'):error('Unsupported command')
 if op in ('list','check','latest') and rest:error('Unexpected argument')
 cmd=[sys.executable,base/('qqwin.py' if app=='qq' else 'feishu.py')]
elif app in ('wechat','wxwork','dingtalk'):
 if rest or op not in ('check','read'):error('Only check and read of the currently open chat are available')
 node=os.getenv('QQCLI_NODE') or shutil.which('node')
 if not node:error('Install Node.js or set QQCLI_NODE')
 cmd=[node,base/'visible.mjs',app]
else:error('Unknown app')
sys.exit(subprocess.run(cmd+[op]+rest,env=dict(os.environ,PYTHONUTF8='1')).returncode)
