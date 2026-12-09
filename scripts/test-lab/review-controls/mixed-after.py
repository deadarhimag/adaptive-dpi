"""Local synthetic negative control: identical payloads with no TCP/UDP overlap."""
import sys, pathlib, socket, time, json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from unittest.mock import patch
root=pathlib.Path(sys.argv[1]).resolve()
sys.path[:0]=[str(root/'scripts/tests'),str(root/'scripts')]
from test_hev_tun_contract import hev, request
connect=socket.create_connection
for family in hev.FAMILIES:
    name,_,target,*_=hev.FAMILIES[family]
    with socket.socket() as listener, ExitStack() as lifetime, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(('127.0.0.1',0));listener.listen(hev.SERIES_FLOWS);listener.settimeout(8)
        addr=listener.getsockname()
        timing={'tcp':{},'udp':[]}
        fixture=pool.submit(hev.serve,listener,lifetime,family,probe=False,series=True,timing=timing)
        with connect(addr,timeout=4) as tcp:
            request(tcp,1,target,hev.PORT)
            up,down=hev.native.TCP_PAYLOADS
            hev.native.write_then_close(tcp,up)
            downstream=hev.native.drain_stream(tcp,down)
        def dial(destination,timeout):
            assert destination==(target,hev.PORT)
            s=connect(addr,timeout=timeout)
            request(s,1,target,hev.PORT)
            return s
        start=time.monotonic_ns(); spans=[]
        with patch.object(socket,'create_connection',side_effect=dial):
            client=hev.series_client((target,hev.PORT))
        tcp_finished=time.monotonic_ns()
        with connect(addr,timeout=4) as ctrl,socket.socket(type=socket.SOCK_DGRAM) as udp:
            udp.settimeout(4);udp.connect(('127.0.0.1',request(ctrl,3,'0.0.0.0',0)))
            first_udp=time.monotonic_ns(); replies=[]
            for query,expected in hev.udp_vectors(True):
                sent=time.monotonic_ns()
                udp.send(hev.udp_header(family)+query)
                actual=hev.parse_fixture_packet(udp.recv(65535),family)
                replies.append(hev.native.verify_payload(actual,expected))
                spans.append([sent,time.monotonic_ns()])
        initial,upstream,packets=hev.finish_udp(fixture,())
        hev.verify_series(upstream,client)
        assert [initial,downstream]==hev.direct_control(family,series=True)[name+'-tcp']
        assert [item for pair in zip(packets,replies,strict=True) for item in pair]==hev.direct_control(family,series=True)[name+'-udp']
        assert first_udp>=tcp_finished
        try:
            hev.verify_mixed(upstream,client,hev.mixed_evidence(timing,spans,[start,time.monotonic_ns()]))
        except ValueError as exc:
            assert str(exc) == 'no interleaved useful TCP and UDP progress', exc
            print(name, 'mixed oracle rejected sequential traffic')
        else:
            raise AssertionError('mixed oracle accepted sequential traffic')
        print(json.dumps({'family':name,'tcpFlows':len(client['flows']),'udpDatagrams':len(packets),'allTcpFinishedBeforeFirstUdp':True,'gapNs':first_udp-tcp_finished,'payloadAndTimingOracleAccepted':True,'fullTunExecuted':False}))
