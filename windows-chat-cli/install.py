import argparse,shutil
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('skills_root',type=Path)
src=Path(__file__).resolve().parent
dst=p.parse_args().skills_root.expanduser().resolve()/src.name
if dst.exists() or src in dst.parents:p.error('Destination exists or overlaps source')
shutil.copytree(src,dst,ignore=shutil.ignore_patterns('__pycache__','*.pyc','gen'))
print(dst)
