"""Synthetic negative controls for semantic completeness of host-probe evidence.
The records below are deliberately constructed fixtures, not results of real TUN or QUIC traffic.
"""
import sys, tempfile, subprocess,json
from pathlib import Path
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts/test-lab'))
import host_scenario as p
h=p.hev
identity={'commit':'synthetic-control','checkpointAttempt':'a'*32}
def seal(output,script,candidate):
 h.save(output/'primary.json', {'identity':identity,'target':script,'candidate':candidate,'files':p.fingerprints(output,script,candidate)})
 h.save(output/'worker-cleanup.json',{'identity':identity,'target':script,'candidate':candidate,'exitCode':0,'interfaces':['lo'],'fdsBefore':4,'fdsAfter':4,'childCount':0,'wallNs':100,'primary':h.identity_file(output/'primary.json')})
 h.save(output/'status.json',{'identity':identity,'outcome':'passed','problem':None})
 code=subprocess.run([sys.executable,'-B',str(root/'scripts/test-lab'/script),'--verify',str(output),'--identity',json.dumps(identity),'--candidate',candidate],cwd=root).returncode
 print(script,candidate,'verification exit',code,flush=True)
with tempfile.TemporaryDirectory() as work:
 out=Path(work)/'quic'; out.mkdir()
 for name,*_ in h.FAMILIES.values():
  d=out/f'{name}-go'; d.mkdir(); h.save(d/'result.json',{'family':name,'streams':4,'prefixProgressBeforeCompletion':4,'bytesEachDirection':16384,'wallNs':100,'candidate':'go','descriptorsBefore':4,'descriptorsAfter':4,'relayRequests':10,'relayResponses':10}); (d/'driver.log').write_text('synthetic unrelated text\n')
 print('Go QUIC build evidence exists:',(out/'candidate-build').exists())
 seal(out,p.TUN_QUIC,'go')
 out=Path(work)/'lwip'; out.mkdir(); module=p.load(p.LWIP)
 tcp=[h.native.verify_payload(frame,frame) for frame in module.TCP]; udp=[h.native.verify_payload(frame,frame) for pair in module.UDP if all(pair) for frame in pair]
 for name,*_ in h.FAMILIES.values():
  row={'candidate':'native','tcp':tcp,'udp':udp,'progress':{'tcpReceivedNs':1,'udpFinishedNs':2,'tcpFinishedNs':3},'elapsedNs':22}
  h.save(out/f'{name}-native.json',row)
  for variant in ('lwip',*h.VARIANTS):
   d=out/f'{name}-{variant}'; d.mkdir(); h.save(d/'result.json',{**row,'candidate':variant,'descriptorsBefore':4,'descriptorsAfter':4}); (d/'driver.log').write_text('stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=2\n' if variant=='lwip' else 'stopObserved=1 externalFdRetained=1 diagnostics=1 maxRssKiB=100\n')
 h.save(out/'lwip-binary.json',{})
 print('lwIP comparison: CPU/active samples absent, empty binary record, HEV build evidence absent')
 seal(out,p.LWIP,'native')
