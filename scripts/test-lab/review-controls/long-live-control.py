"""Synthetic loopback only: accelerate both useful protocols, then wait. No timing record edits."""
import inspect,json,socket,sys
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).resolve()/'scripts/test-lab'))
import hev_tun as h
# Modify the test workload only. Keep the validator and its nominal period unchanged.
src=inspect.getsource(h.series_client)
assert src.count('time.sleep(SERIES_PERIOD)')==1
assert src.count('    return {"flows": flows,')==1
src=src.replace('time.sleep(SERIES_PERIOD)','time.sleep(SERIES_PERIOD / 8)').replace('    return {"flows": flows,','    time.sleep(29)  # idle after every TCP exchange has ended\n    return {"flows": flows,')
exec(compile(src,'synthetic-series-client','exec'),h.__dict__)
src=inspect.getsource(h.paced_udp)
assert src.count('time.sleep(SERIES_PERIOD)')==1
src=src.replace('time.sleep(SERIES_PERIOD)','time.sleep(SERIES_PERIOD / 8)')+'    time.sleep(29)  # idle after every UDP exchange has ended\n'
exec(compile(src,'synthetic-paced-udp','exec'),h.__dict__)
try:
 r=h.direct_series(socket.AF_INET,mixed=True,steps=h.LONG_STEPS)
except ValueError as exc:
 print(json.dumps({'accepted':False,'reason':str(exc)}));raise SystemExit(0)
c,e=r['downstream'],r['mixed']; start=c['startedNs']; common=min(f['progressNs'][-1] for f in c['flows'].values())-max(f['progressNs'][0] for f in c['flows'].values()); last=max([f['progressNs'][-1] for f in c['flows'].values()]+[e['clientUdpNs'][-1][-1]])
print(json.dumps({'accepted':True,'wallNs':c['wallNs'],'allUsefulSpanNs':last-start,'commonSpanNs':common,'pauseNs':e['fixtureStallNs'][1]-e['fixtureStallNs'][0],'tcpExchanges':sum(len(f['progressNs']) for f in c['flows'].values()),'udpExchanges':len(e['clientUdpNs'])}))
Path(sys.argv[2]).write_text(json.dumps(r,separators=(',',':')))
