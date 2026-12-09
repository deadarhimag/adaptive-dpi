"""Actual copied venv interpreter, no pip or network; checkpoint is the project's own contract."""
import sys, subprocess, tempfile, pathlib
source=pathlib.Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as work:
    root=pathlib.Path(work); env=root/'venv'
    subprocess.run([sys.executable,'-B','-m','venv','--without-pip','--copies',str(env)],check=True)
    alias=env/'lib64'
    if alias.is_symlink():
        assert alias.readlink()==pathlib.Path('lib') and (env/'lib').is_dir(); alias.unlink()
    assert not any(p.is_symlink() for p in env.rglob('*'))
    program='''import sys,pathlib
sys.path.insert(0,sys.argv[1]); import test_runner as r
args=([{"id":"QUIC","needs":["quic"]}],{"QUIC"},{"commit":"synthetic","tree":"synthetic","status":""},{"tools":{}},{},(),{})
root=pathlib.Path(sys.prefix); ident, current=r.checkpoint_identity(*args); assert current(); assert ident==r.checkpoint_identity(*args)[0]; print("actual interpreter, repeat identity: PASS")
marker=root/"pyvenv.cfg"; marker.write_bytes(marker.read_bytes()+b"\\n# control\\n"); assert not current(); assert ident!=r.checkpoint_identity(*args)[0]; print("changed content: rejected")
(root/"foreign").symlink_to(marker)
try: r.checkpoint_identity(*args)
except ValueError as exc: print("foreign link: rejected",exc)
else: raise AssertionError("link accepted")
'''
    subprocess.run([str(env/'bin/python'),'-B','-c',program,str(source/'scripts')],check=True)
