"""Synthetic build refusal in a real owner process, no TUN and no privileged operations."""
import sys, pathlib, tempfile, subprocess, json
from unittest.mock import patch
root_source=pathlib.Path(sys.argv[1]).resolve(); sys.path[:0]=[str(root_source/'scripts'),str(root_source/'scripts/test-lab')]; import test_runner as r,hev_tun as h
base={'commit':'a'*40,'tree':'b'*40,'status':''}; env={'os':'Linux','abi':'x86_64','tunDevice':True,'tools':{}}
checks=[{'id':'FIRST','kind':'hev-tun','systems':['Linux'],'needs':[],'target':'scripts/test-lab/hev_tun.py'},{'id':'SECOND','kind':'unittest','systems':['Linux'],'needs':[]}]; next_entered=[]
owner_code='''import sys,json,pathlib; from unittest.mock import patch
sys.path.insert(0,sys.argv[1]); import hev_tun as h
with patch.object(h.os,'geteuid',return_value=1000),patch.object(h,'builds',side_effect=ValueError('synthetic compile failure before namespace')),patch.object(h.subprocess,'Popen') as launch:
 code=h.run(pathlib.Path(sys.argv[2]),json.loads(sys.argv[3]),'hev'); assert launch.call_count==0; sys.exit(code)
'''
with tempfile.TemporaryDirectory() as t:
 root=pathlib.Path(t); f=root/'frozen'; f.write_text('fixed'); output=root/'run'
 def scenario(check,path,env,base,runid,**kw):
  if check['id']=='FIRST':
   ident={**r.origin_for(base,runid),'experimentId':r.uuid.UUID(int=int(runid)).hex,'checkpointAttempt':kw['attempt']}
   run=subprocess.run([sys.executable,'-B','-c',owner_code,str(root_source/'scripts/test-lab'),str(path/'tun'),json.dumps(ident)],check=False,timeout=10); assert run.returncode==1
   return {'status':'failed','collection':{'status':'missing'}}
  next_entered.append(check['id']); return {'status':'passed','collection':{'status':'complete'}}
 with patch.object(r,'invocation_environment',return_value=(base,env,None)),patch.object(r,'source_revision',return_value=base),patch.object(r,'scenario_outcome',side_effect=scenario):
  code=r.run(checks,{c['id'] for c in checks},output,{},allow_lab_tun=True,checkpoint_inputs=(f,))
 state=r.read(output/'checkpoint.json'); summary=r.read(output/'summary.json'); result={'exit':code,'active':state['active'],'nextEntered':next_entered,'cleanup':summary['checks'][0]['cleanup'],'workerStatus':h.load(output/'FIRST/tun/status.json')['outcome']}; print(json.dumps(result)); assert result=={'exit':1,'active':None,'nextEntered':['SECOND'],'cleanup':'not_started','workerStatus':'preparation_error'}
