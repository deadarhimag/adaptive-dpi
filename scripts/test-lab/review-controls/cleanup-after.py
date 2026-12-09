"""Synthetic runner-level fault injection, without TUN or privileged actions."""
import pathlib,sys,tempfile,subprocess,json
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(sys.argv[1]).resolve()/'scripts')); import test_runner as r
base={'commit':'a'*40,'tree':'b'*40,'status':''}; env={'os':'Linux','abi':'x86_64','tunDevice':True,'tools':{}}
checks=[{'id':'CHECK-TEST-LAB-STABILITY','kind':'hev-tun','systems':['Linux'],'needs':[],'target':'scripts/test-lab/hev_tun.py','series':True,'long':True}, {'id':'CHECK-SYNTHETIC-NEXT','kind':'unittest','systems':['Linux'],'needs':[]}]
child=None; observed=[]
with tempfile.TemporaryDirectory() as d:
 root=pathlib.Path(d); frozen=root/'frozen'; frozen.write_text('fixed'); output=root/'run'
 def outcome(check,path,*args,**kwargs):
  global child
  if check['kind']=='hev-tun':
   child=subprocess.Popen([sys.executable,'-B','-c','import time; time.sleep(20)'])
   (path/'partial.log').write_text('simulated failed TUN group with no cleanup proof')
   return {'status':'failed','collection':{'status':'missing'}}
  observed.append(child is not None and child.poll() is None)
  (path/'primary.log').write_text('next group entered')
  return {'status':'passed','collection':{'status':'complete'}}
 try:
  with patch.object(r,'invocation_environment',return_value=(base,env,None)),patch.object(r,'source_revision',return_value=base),patch.object(r,'scenario_outcome',side_effect=outcome):
   code=r.run(checks,{c['id'] for c in checks},output,{},allow_lab_tun=True,checkpoint_inputs=(frozen,))
  state=r.read(output/'checkpoint.json'); print(json.dumps({'overallExit':code,'nextGroupEnteredWhileSyntheticOwnerAlive':observed,'active':state['active'],'completed':list(state['completed'])})); assert observed==[] and state['active']==checks[0]['id'] and not state['completed']; assert child.poll() is None; assert (output/checks[0]['id']/'partial.log').is_file()
 finally:
  if child is not None and child.poll() is None: child.terminate(); child.wait(timeout=3)
