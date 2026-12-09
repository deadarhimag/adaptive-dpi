"""Independent local loopback control; no TUN, privileges or external network.
Usage: python -B long-mixed-control.py <verified-source-root> <new-output-dir>
"""
import copy, importlib.util, json, socket, sys, time
from pathlib import Path
from threading import Event
from unittest.mock import patch
root, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]); out.mkdir()
spec = importlib.util.spec_from_file_location('hev_tun', root/'scripts/test-lab/hev_tun.py')
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
# Wait for the midpoint of the real TCP series, then send all UDP in one burst;
# keep the caller alive until the final TCP exchange, without fabricating events.
mid, done = Event(), Event()
frame = h.series_frame
def observed_frame(flow, step, reverse=False):
    if flow == 0 and step == h.LONG_STEPS//2 and not reverse: mid.set()
    if flow == 0 and step == h.LONG_STEPS-1 and reverse: done.set()
    return frame(flow, step, reverse)
def burst(steps):
    if not mid.wait(h.LONG_WALL_SECONDS): raise RuntimeError('midpoint missing')
    for vector in h.udp_vectors(True, steps):
        yield vector
        time.sleep(0.001)
    if not done.wait(h.LONG_WALL_SECONDS): raise RuntimeError('end missing')
with patch.object(h, 'series_frame', observed_frame), patch.object(h, 'paced_udp', burst):
    r=h.direct_series(socket.AF_INET,mixed=True,steps=h.LONG_STEPS)
h.verify_mixed(r['upstream'],r['downstream'],r['mixed'],steps=h.LONG_STEPS)
(out/'real-burst.json').write_text(json.dumps(r))
e=r['mixed']; print(json.dumps({'verdict':'accepted','tcpWallNs':r['downstream']['wallNs'],'udpCount':len(e['clientUdpNs']),'udpSpanNs':e['clientUdpNs'][-1][-1]-e['clientUdpNs'][0][0],'pauseNs':e['fixtureStallNs'][1]-e['fixtureStallNs'][0]}))
