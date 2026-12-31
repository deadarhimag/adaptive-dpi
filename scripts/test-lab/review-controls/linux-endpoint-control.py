"""Independent diagnostic only: observe TCP endpoint before terminal FIN.
No on-disk changes to source, no TUN, only loopback sockets.
"""
import sys, types, socket, tempfile, json
from pathlib import Path
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts/test-lab'))
import host_scenario as p
src=(root/'scripts/test-lab/lwip-direct.py').read_text(encoding='utf-8')
# Cache actual accepted endpoint by socket identity while live, not by expected flow order.
a='clients_tcp, fixtures_tcp, observed_tcp, tcp_flows = [], [], [], []'
b='peer.settimeout(hev.TIMEOUT)\n                    if socks:'
assert src.count(a)==1 and src.count(b)==1 and src.count('client, peer.getpeername())')==2
fixed=src.replace(a,a+'\n            accepted_endpoints = {}').replace(b,'peer.settimeout(hev.TIMEOUT)\n                    accepted_endpoints[peer] = peer.getpeername()\n                    if socks:').replace('client, peer.getpeername())','client, accepted_endpoints[peer])')
mutations=[('collapse','client = clients_udp[sequence % count]','client = clients_udp[0]','UDP flow coverage'),('rotate','client = clients_udp[sequence % count]','client = clients_udp[(sequence + sequence // count) % count]','UDP flow coverage'),('swap','zip(fixtures_tcp, clients_tcp, sizes_tcp, strict=True)','zip(reversed(fixtures_tcp), reversed(clients_tcp), sizes_tcp, strict=True)','TCP flow coverage')]
for family in (socket.AF_INET,socket.AF_INET6):
 for count in (2,8):
  m=types.ModuleType('control'); exec(compile(fixed,'<in-memory endpoint observation>','exec'),m.__dict__)
  with tempfile.TemporaryDirectory() as tmp:
   row=m.exchange(Path(tmp),family,count=count)
  p.verify_lwip_resources(row,'native')
  print(json.dumps({'family':family.name,'count':count,'case':'positive','result':'pass','tcpConnections':row['tcpConnections'],'udpAssociations':row['udpAssociations'],'tcpFlows':row['tcpFlows'],'udpFlows':row['udpFlows'],'cpuNs':row['cpuNs'],'activeFixture':row['activeFixture']}),flush=True)
 for name,before,after,reason in mutations:
  assert fixed.count(before)==1
  m=types.ModuleType('control'); exec(compile(fixed.replace(before,after),'<in-memory mutation>','exec'),m.__dict__)
  try:
   with tempfile.TemporaryDirectory() as tmp: m.exchange(Path(tmp),family,count=8)
  except ValueError as exc:
   assert reason in str(exc),str(exc)
   print(json.dumps({'family':family.name,'case':name,'result':'rejected','reason':str(exc)}),flush=True)
  else: raise AssertionError('unexpected acceptance '+name)
