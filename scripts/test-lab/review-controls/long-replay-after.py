"""Replay a genuine long direct result, then mutate only the UDP timing evidence."""
import copy,importlib.util,json,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve();spec=importlib.util.spec_from_file_location('hev_tun',root/'scripts/test-lab/hev_tun.py');h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
r=json.loads(Path(sys.argv[2]).read_text());h.verify_mixed(r['upstream'],r['downstream'],r['mixed'],steps=h.LONG_STEPS)
e=copy.deepcopy(r['mixed']); lo,hi=e['fixtureStallNs'];n=len(e['clientUdpNs']);start=lo-150_000_000;end=hi+150_000_000;delta=(end-start)//n
for i in range(n):
 a=start+i*delta;e['clientUdpNs'][i]=[a,a+delta//2];e['fixtureUdpNs'][i]=a+delta//4
try:
    h.verify_mixed(r['upstream'],r['downstream'],e,steps=h.LONG_STEPS)
except ValueError as exc:
    assert str(exc) == 'insufficient sustained UDP coverage of TCP progress', exc
else:
    raise AssertionError('compressed UDP was accepted')
print(json.dumps({'compressedUdpAccepted':False,'udpSpanNs':e['clientUdpNs'][-1][-1]-e['clientUdpNs'][0][0],'tcpWallNs':r['downstream']['wallNs'],'udpCount':n}))
