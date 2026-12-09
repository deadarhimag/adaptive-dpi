"""Local compilation and new build verifier, no TUN or namespace."""
import sys,tempfile,pathlib,socket,subprocess,json
root=pathlib.Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts/test-lab'))
import hev_tun as h, host_scenario as p
out=pathlib.Path(sys.argv[2]).resolve(); out.mkdir(); module=p.load(p.LWIP)
with tempfile.TemporaryDirectory() as work:
    work=pathlib.Path(work)
    h.builds(out,work); module.build_driver(out,work)
    binaries=h.verify_hev_builds(out); binaries['lwip']=module.verify_build(out)
    for key,ident in binaries.items():
        binary=work/'lwip-direct' if key=='lwip' else work/key/'driver'
        assert h.identity_file(binary)==ident
    print('actual local build verification and staged binary identity',json.dumps(binaries),flush=True)
    for family,(name,*_) in h.FAMILIES.items():
        row=module.exchange(out,family); p.verify_lwip_resources(row,'native'); print(name,'actual direct resource verifier PASS',json.dumps(row['cpuNs']),flush=True)
    subprocess.run([sys.executable,'-B',str(root/'scripts/test-lab/lwip-association-control.py'),str(work/'lwip-direct')],check=True)
