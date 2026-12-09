"""Synthetic packet-FD experiment: no TUN, namespaces, raw network sockets, or external traffic.
Usage: python -B lwip-packet-control.py <Linux lwip-direct executable>.
The driver sees ordinary IP packets over an AF_UNIX datagram pair, while its ordinary
TCP/UDP sockets reach only independent loopback fixtures. This is not a TUN result.
"""
import socket, struct, sys, os, subprocess, threading, time, hashlib, json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

def checksum(data):
    if len(data)%2: data+=b'\0'
    total=sum(struct.unpack('!%dH'%(len(data)//2),data))
    while total>>16: total=(total&65535)+(total>>16)
    return (~total)&65535

def experiment(family, executable):
    is6=family==6; af=socket.AF_INET6 if is6 else socket.AF_INET
    src=socket.inet_pton(af,'2001:db8::1' if is6 else '192.0.2.1'); dst=socket.inet_pton(af,'2001:db8::2' if is6 else '192.0.2.2')
    def pseudo(a,b,proto,length):
        return a+b+(struct.pack('!I3xB',length,proto) if is6 else struct.pack('!BBH',0,proto,length))
    def ip_packet(proto,payload):
        if is6: return struct.pack('!IHBB16s16s',6<<28,len(payload),proto,64,src,dst)+payload
        head=struct.pack('!BBHHHBBH4s4s',0x45,0,20+len(payload),1,0x4000,64,proto,0,src,dst)
        return head[:10]+struct.pack('!H',checksum(head))+head[12:]+payload
    def tcp_packet(seq,ack,flags,data=b''):
        raw=struct.pack('!HHIIBBHHH',42001,18080,seq,ack,5<<4,flags,65535,0,0)+data
        raw=raw[:16]+struct.pack('!H',checksum(pseudo(src,dst,6,len(raw))+raw))+raw[18:]
        return ip_packet(6,raw)
    def udp_packet(data):
        raw=struct.pack('!HHHH',42002,18080,len(data)+8,0)+data
        raw=raw[:6]+struct.pack('!H',checksum(pseudo(src,dst,17,len(raw))+raw) or 65535)+raw[8:]
        return ip_packet(17,raw)
    def decode(raw):
        if is6:
            assert raw[0]>>4==6; size,proto=struct.unpack_from('!HB',raw,4); a,b=raw[8:24],raw[24:40]; payload=raw[40:]; assert size==len(payload)
        else:
            assert raw[0]>>4==4; off=(raw[0]&15)*4; assert checksum(raw[:off])==0; proto=raw[9]; a,b=raw[12:16],raw[16:20]; payload=raw[off:]; assert int.from_bytes(raw[2:4],'big')==len(raw)
        assert (a,b)==(dst,src),(a.hex(),b.hex()); assert checksum(pseudo(a,b,proto,len(payload))+payload)==0
        if proto==17:
            assert struct.unpack_from('!HHH',payload)==(18080,42002,len(payload)); return proto,payload[8:]
        assert proto==6; sport,dport,seq,ack,offset,flags=struct.unpack_from('!HHIIBB',payload); assert (sport,dport)==(18080,42001)
        return proto,(seq,ack,flags,payload[(offset>>4)*4:])
    tcp_req=b'packet-fd-test TCP request'*7; tcp_reply=b'packet-fd-test TCP reply'*11
    udp_req=b'packet-fd-test UDP request'; udp_reply=b'packet-fd-test UDP reply'
    with socket.socket() as listener,socket.socket(type=socket.SOCK_DGRAM) as datagram,ThreadPoolExecutor(2) as pool:
        listener.bind(('127.0.0.1',0)); listener.listen(); listener.settimeout(4)
        datagram.bind(('127.0.0.1',0)); datagram.settimeout(4)
        tcp_received=threading.Event(); udp_done=threading.Event()
        def fixture_tcp():
            with listener.accept()[0] as s:
                s.settimeout(4); request=b''
                while True:
                    part=s.recv(4096)
                    if not part:break
                    request+=part
                assert request==tcp_req; tcp_received.set(); assert udp_done.wait(4); s.sendall(tcp_reply); s.shutdown(socket.SHUT_WR)
            return len(request)
        def fixture_udp():
            request,addr=datagram.recvfrom(2048); assert request==udp_req; datagram.sendto(udp_reply,addr); udp_done.set(); return len(request)
        ft=pool.submit(fixture_tcp); fu=pool.submit(fixture_udp)
        a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM); a.settimeout(3); reader,writer=os.pipe(); child=None
        try:
            child=subprocess.Popen([str(executable),str(b.fileno()),str(reader),str(listener.getsockname()[1]),str(datagram.getsockname()[1]),str(family)],pass_fds=(b.fileno(),reader),stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            os.close(reader);reader=None; b.close(); seq=10000
            def send(seq,ack,flags,data=b''): a.send(tcp_packet(seq,ack,flags,data))
            def recv(): return decode(a.recv(4096))
            send(seq,0,2); proto,val=recv(); assert proto==6 and val[2]&0x12==0x12 and val[1]==seq+1,val; peer=(val[0]+1)&0xffffffff; seq+=1; send(seq,peer,0x10)
            send(seq,peer,0x18,tcp_req);seq+=len(tcp_req);send(seq,peer,0x11);seq+=1
            assert tcp_received.wait(4); time.sleep(.55); a.send(udp_packet(udp_req))
            data=b''; fin=False; udp_ok=False; deadline=time.monotonic()+4
            while not (fin and udp_ok):
                assert time.monotonic()<deadline
                proto,val=recv()
                if proto==17: assert val==udp_reply; udp_ok=True; continue
                n,ack,flags,body=val; assert not flags&4,(family,val); assert ack<=seq
                if body or flags&1:
                    assert n==peer,(n,peer); data+=body; peer=(peer+len(body)+int(bool(flags&1)))&0xffffffff; send(seq,peer,0x10)
                if flags&1: fin=True
            assert data==tcp_reply; assert ft.result(1)==len(tcp_req) and fu.result(1)==len(udp_req)
            os.write(writer,b'q'); out=child.communicate(timeout=4)[0].decode(); assert child.returncode==0,out
            assert 'stopObserved=1 netifRemoved=1 externalFdRetained=1' in out,out
            return {'family':family,'tcpRequestBytes':len(tcp_req),'tcpResponseBytes':len(data),'udpRequestBytes':len(udp_req),'udpResponseBytes':len(udp_reply),'exactPayloads':True,'tcpFin':fin,'udpWhileTcpHeld':True,'driver':out.strip()}
        finally:
            udp_done.set()
            if child and child.poll() is None: child.kill(); child.communicate(timeout=4)
            if reader is not None: os.close(reader)
            os.close(writer);a.close();b.close()

if __name__=='__main__':
    executable=Path(sys.argv[1]).resolve()
    for family in (4,6): print(json.dumps(experiment(family,executable)),flush=True)
