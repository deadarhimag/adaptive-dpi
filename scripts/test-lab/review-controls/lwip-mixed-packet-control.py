"""Independent mixed two TCP + 2/8 UDP packet-fd trial, no TUN."""
import sys,os,socket,subprocess,time,json
from pathlib import Path
from contextlib import ExitStack
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts/test-lab'))
import hev_tun as h
m=h.load_script('assoc',h.HERE/'lwip-association-control.py')
exe=Path(sys.argv[2]).resolve()
def trial(family,count):
 with ExitStack() as stack:
  a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
  for s in (a,b):stack.enter_context(s);s.settimeout(4)
  tcp=stack.enter_context(socket.socket()); udp=stack.enter_context(socket.socket(type=socket.SOCK_DGRAM))
  for s in (tcp,udp):s.bind(('127.0.0.1',0));s.settimeout(4)
  tcp.listen(3); r,w=os.pipe(); stack.callback(os.close,r);stack.callback(os.close,w)
  child=stack.enter_context(subprocess.Popen([str(exe),str(b.fileno()),str(r),str(tcp.getsockname()[1]),str(udp.getsockname()[1]),'4' if family==socket.AF_INET else '6'],pass_fds=(b.fileno(),r),stdout=subprocess.PIPE,stderr=subprocess.STDOUT))
  try:
   wire=m.PacketPeer(a,family); flows=[]
   for i in range(2):
    port=41000+i; seq=m.open_tcp(wire,port,True); peer=stack.enter_context(tcp.accept()[0]);peer.settimeout(4)
    request=(b'request-'+bytes([i]))*17; reply=(b'response-'+bytes([i]))*19
    wire.tcp(port,1001,seq,m.ACK|m.PUSH,request); wire.tcp(port,1001+len(request),seq,m.ACK|1)
    m.receive_exact(peer,request); assert peer.recv(1)==b''
    flows.append((port,seq,1002+len(request),peer,reply))
   begin=time.monotonic_ns(); time.sleep(.55); endpoints={}
   for repeat in range(2):
    for i in range(count):
     port=42000+i; payload=bytes([i,repeat])+b'udp'; wire.udp(port,payload)
     got,endpoint=udp.recvfrom(2048); assert got==payload
     if port in endpoints: assert endpoints[port]==endpoint
     endpoints[port]=endpoint; udp.sendto(payload[::-1],endpoint)
     while True:
      proto,dest,body=wire.receive()
      if proto==17:
       assert dest==port and body[8:]==payload[::-1];break
      assert proto==6 and body[13]==m.ACK and len(body)==(body[12]>>4)*4
   assert len(set(endpoints.values()))==count
   mid=time.monotonic_ns(); assert child.poll() is None
   for port,seq,ack,peer,reply in flows:
    peer.sendall(reply);peer.shutdown(socket.SHUT_WR); got=b''; fin=False
    while not fin:
     n,observed_ack,flags,data=wire.tcp_until(port,lambda flags,data: bool(data) or bool(flags&1))
     assert n==seq and observed_ack==ack and not flags&m.RST
     got+=data; fin=bool(flags&1);seq=(seq+len(data)+int(fin))&0xffffffff;wire.tcp(port,ack,seq,m.ACK)
    assert got==reply
   end=time.monotonic_ns();assert begin<mid<end
   os.write(w,b'q'); receipt=child.communicate(timeout=4)[0].decode().strip();assert child.returncode==0 and receipt.startswith('stopObserved=1 netifRemoved=1 externalFdRetained=1')
   return {'family':family.name,'tcp':2,'actualUdpEndpoints':len(set(endpoints.values())),'udpDatagrams':4*count,'exact':True,'tcpFin':2,'overlap':True,'receipt':receipt}
  finally:
   if child.poll() is None:child.kill();child.communicate(timeout=4)
for family in (socket.AF_INET,socket.AF_INET6):
 for count in (2,8):print(json.dumps(trial(family,count)),flush=True)
