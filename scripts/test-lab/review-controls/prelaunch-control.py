"""Synthetic build failure before Popen, not a Linux TUN test."""
import sys,tempfile,pathlib,json,unittest.mock as m
sys.path.insert(0,str(pathlib.Path(sys.argv[1]).resolve()/'scripts/test-lab')); import hev_tun as h
with tempfile.TemporaryDirectory() as t:
 p=pathlib.Path(t)/'output'; identity={'experimentId':'synthetic','checkpointAttempt':'a'*32}
 with m.patch.object(h.os,'geteuid',return_value=1000),m.patch.object(h,'builds',side_effect=ValueError('synthetic compile failure before namespace')),m.patch.object(h.subprocess,'Popen') as launch:
  code=h.run(p,identity,'hev'); print(json.dumps({'exit':code,'status':h.load(p/'status.json'),'namespaceLaunchCalls':launch.call_count,'receiptExists':(p/'owner-cleanup.json').exists()})); assert launch.call_count==0
