"""Independent replay: compress all useful traffic, preserve 600ms pause and wall budget."""
import sys,json,copy
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).resolve()/'scripts/test-lab'))
import hev_tun as h
r=json.loads(Path(sys.argv[2]).read_text());h.verify_mixed(r['upstream'],r['downstream'],r['mixed'],steps=h.LONG_STEPS)
c=copy.deepcopy(r['downstream']); e=copy.deepcopy(r['mixed']); lo,hi=e['fixtureStallNs']; start=c['startedNs']; factor=8
def compress(t):
 if t<=lo: return start+(t-start)//factor
 if t<=hi: return start+(lo-start)//factor+(t-lo)
 return start+(lo-start)//factor+(hi-lo)+(t-hi)//factor
for f in c['flows'].values():
 old=f['progressNs']; f['exchangeNs']=[compress(d)-compress(d-s) for d,s in zip(old,f['exchangeNs'])]; f['progressNs']=[compress(t) for t in old]
e['fixtureTcpNs']={k:[compress(t) for t in v] for k,v in e['fixtureTcpNs'].items()}; e['fixtureUdpNs']=[compress(t) for t in e['fixtureUdpNs']];e['clientUdpNs']=[[compress(a),compress(b)] for a,b in e['clientUdpNs']]; e['fixtureStallNs']=[compress(lo),compress(hi)]
try:
 h.verify_mixed(r['upstream'],c,e,steps=h.LONG_STEPS)
 accepted=True; reason=None
except ValueError as exc:
 accepted=False;reason=str(exc)
print(json.dumps({'accepted':accepted,'reason':reason,'wallNs':c['wallNs'],'allUsefulSpanNs':max([f['progressNs'][-1] for f in c['flows'].values()]+[e['clientUdpNs'][-1][-1]])-start,'commonSpanNs':min(f['progressNs'][-1] for f in c['flows'].values())-max(f['progressNs'][0] for f in c['flows'].values()),'pauseNs':e['fixtureStallNs'][1]-e['fixtureStallNs'][0]}))
