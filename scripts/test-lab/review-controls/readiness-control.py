"""Exercise the real inventory and eligibility with successful dependency-probe outputs.
No dependencies installed, no namespace or TUN opened. Other prerequisites in eligibility are synthetic.
"""
import os,sys,signal,subprocess,json
from pathlib import Path
from unittest.mock import patch
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts'))
import test_runner as runner
# Confirm actual pidfd on a fresh synthetic child, without signalling it.
with subprocess.Popen([sys.executable,'-B','-c','import time; time.sleep(0.1)']) as child:
    fd=os.pidfd_open(child.pid)
    os.fstat(fd); os.close(fd)
    assert child.wait()==0
print('real pidfd_open on owned child: PASS; signal API available:',hasattr(signal,'pidfd_send_signal'))
original=runner.probe
calls=[]
def probe(cmd, env, *args, **kw):
    if '--check-inputs' in cmd:
        calls.append(cmd[cmd.index('--candidate')+1]); return 'candidate input locations available'
    if any('quic-loopback.py' in str(x) for x in cmd):
        calls.append('quic'); return '{"required":"1.3.0","installed":"1.3.0","loopbackRun":false}'
    return original(cmd,env,*args,**kw)
with patch.object(runner,'probe',side_effect=probe):
    data=runner.inventory(dict(os.environ))
keys=('quic','pidfd','goInputs','rustInputs')
print('simulated successful dependency probes:',calls)
for key in keys: print(key,data['tools'][key])
for check in runner.lab_plan(runner.read(runner.CATALOG),'host'):
    if not set(keys)&set(check['needs']): continue
    env={**data,'privileged':False,'abi':'x86_64','tunDevice':True,'tools':{name:{'present':True,'ready':True} for name in check['needs']}}
    env['tools'].update({k:data['tools'][k] for k in keys})
    print(check['id'],runner.eligibility(check,True,env,{'status':''},allow_lab_tun=True))
