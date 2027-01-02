"""Real loopback mutation: keep payloads, collapse eight UDP clients to one."""
import json,sys,socket,tempfile,types
from pathlib import Path
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts/test-lab'))
import host_scenario as p
source=(root/'scripts/test-lab/lwip-direct.py').read_text()
assert source.count('client = clients_udp[sequence % count]')==1
source=source.replace('observed_udp = []','observed_udp = []\n            endpoints = set()').replace('packet, endpoint = datagrams.recvfrom(65535)','packet, endpoint = datagrams.recvfrom(65535)\n                endpoints.add(endpoint)').replace('"udpAssociations": count,','"udpAssociations": count, "actualFixtureAssociations": len(endpoints),')
for family in (socket.AF_INET,socket.AF_INET6):
 for mutant in (False,True):
  m=types.ModuleType('coverage'); exec(compile(source.replace('client = clients_udp[sequence % count]','client = clients_udp[0]') if mutant else source,'<local-control>','exec'),m.__dict__)
  with tempfile.TemporaryDirectory() as tmp:
   row=m.exchange(Path(tmp),family,count=8)
  # The same substantive checks as the native comparison regression, plus actual resource validator.
  assert row['tcpConnections']==2 and row['udpAssociations']==8
  assert len(row['tcp'])==4 and len(row['udp'])==48
  assert len({v['sha256'] for v in row['tcp']})==4 and len({v['sha256'] for v in row['udp']})==48
  times=row['progress']; assert times['tcpReceivedNs']<times['udpFinishedNs']<times['tcpFinishedNs']
  assert row['udp']==[p.hev.native.verify_payload(frame,frame) for pair in m.udp_payloads(8) for frame in pair]
  p.verify_lwip_resources(row,'native')
  print(json.dumps({'family':family.name,'mutant':mutant,'reportedAssociations':row['udpAssociations'],'actualFixtureAssociations':row['actualFixtureAssociations'],'payloadRecords':len(row['udp']),'existingNativeChecks':'pass'}),flush=True)
