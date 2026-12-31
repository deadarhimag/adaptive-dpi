"""Verify checkpoint handling of a locally created standard venv, without pip or downloads."""
from pathlib import Path
import sys,tempfile,subprocess,os
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts'))
import test_runner as runner
with tempfile.TemporaryDirectory() as work:
    for copies in (False,True):
        venv=Path(work)/('copies' if copies else 'default')
        subprocess.run([sys.executable,'-B','-m','venv','--without-pip',*(['--copies'] if copies else []),str(venv)],check=True)
        print('venv mode:',venv.name,'symlinks:', sorted(str(p.relative_to(venv)) for p in venv.rglob('*') if p.is_symlink()))
        try: print('checkpoint hash:',runner.checkpoint_tree(venv))
        except ValueError as e: print('checkpoint rejected:',e)
