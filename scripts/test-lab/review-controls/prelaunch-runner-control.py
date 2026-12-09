"""Synthetic prelaunch build failure across real worker/runner boundary, no namespace or TUN."""
import sys,tempfile,pathlib,json
from unittest.mock import patch
root_source=pathlib.Path(sys.argv[1]).resolve(); sys.path[:0]=[str(root_source/'scripts'),str(root_source/'scripts/test-lab')]; import test_runner as r,hev_tun as h
base={'commit':'a'*40,'tree':'b'*40,'status':''}; env={'os':'Linux','abi':'x86_64','tunDevice':True,'tools':{}}
checks=[{'id':'FIRST','kind':'hev-tun','systems':['Linux'],'needs':[],'target':'scripts/test-lab/hev_tun.py'},{'id':'SECOND','kind':'unittest','systems':['Linux'],'needs':[]}]; next_entered=[]
with tempfile.TemporaryDirectory() as t:
 root=pathlib.Path(t); f=root/'frozen'; f.write_text('fixed'); output=root/'run'
 def scenario(check,path,env,base,runid,**kw):
  if check['id']=='FIRST':
   ident={**r.origin_for(base,runid),'experimentId':r.uuid.UUID(int=int(runid)).hex,'checkpointAttempt':kw['attempt']}
   with patch.object(h.os,'geteuid',return_value=1000),patch.object(h,'builds',side_effect=ValueError('synthetic compile failure before namespace')),patch.object(h.subprocess,'Popen') as launch:
    code=h.run(path/'tun',ident,'hev'); assert launch.call_count==0
   return {'status':'failed','collection':{'status':'missing'}}
  next_entered.append(check['id']); return {'status':'passed','collection':{'status':'complete'}}
 with patch.object(r,'invocation_environment',return_value=(base,env,None)),patch.object(r,'source_revision',return_value=base),patch.object(r,'scenario_outcome',side_effect=scenario):
  code=r.run(checks,{c['id'] for c in checks},output,{},allow_lab_tun=True,checkpoint_inputs=(f,))
 state=r.read(output/'checkpoint.json'); summary=r.read(output/'summary.json'); print(json.dumps({'exit':code,'active':state['active'],'nextEntered':next_entered,'cleanup':summary['checks'][0]['cleanup'],'workerStatus':h.load(output/'FIRST/tun/status.json')['outcome']}))
