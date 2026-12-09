"""Exercise existing DNS cost test with real socket traffic; optionally delay useful traffic until DNS finishes."""
import sys, pathlib, threading, time, unittest, json, socket
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
root=pathlib.Path(sys.argv[1]).resolve(); sys.path[:0]=[str(root/'scripts/tests'),str(root/'scripts')]
import test_dns_research as t
original_submit=ThreadPoolExecutor.submit; original_resolve=t.dns.resolve
for sequential in (False,True):
    profiles=[]; current=None; lock=threading.Lock()
    def submit(self, fn, /, *args, **kwargs):
        global current
        if getattr(fn,'__name__','')!='direct_series': return original_submit(self,fn,*args,**kwargs)
        n=[8,128,8,128][len(profiles)]; row={'count':n,'dnsDone':[],'gate':threading.Event()}; current=row; profiles.append(row)
        def traffic():
            if sequential and not row['gate'].wait(5): raise RuntimeError('DNS gate timeout')
            proof=fn(*args,**kwargs); row['tcpFirst']=min(f['progressNs'][0] for f in proof['downstream']['flows'].values()); row['tcpLast']=max(f['progressNs'][-1] for f in proof['downstream']['flows'].values()); row['udpFirst']=proof['mixed']['clientUdpNs'][0][0];row['udpLast']=proof['mixed']['clientUdpNs'][-1][1]; row['usefulStart']=proof['mixed']['windowNs'][0]; return proof
        return original_submit(self,traffic)
    def resolve(*args,**kwargs):
        row=current; result=original_resolve(*args,**kwargs)
        with lock:
            row['dnsDone'].append(time.monotonic_ns())
            if len(row['dnsDone'])==row['count']: row['gate'].set()
        return result
    with patch.object(ThreadPoolExecutor,'submit',submit),patch.object(t.dns,'resolve',resolve):
        result=unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite([t.DnsResearchTest('test_compare_local_cost_without_and_with_filtering_under_useful_traffic')]))
    assert result.wasSuccessful()
    for i,row in enumerate(profiles):
        out={'sequentialControl':sequential,'mode':'direct' if i<2 else 'filter','queries':row['count'],'dnsLastMinusUsefulStartNs':max(row['dnsDone'])-row['usefulStart'],'dnsCompletionsDuringBoth':sum(max(row['tcpFirst'],row['udpFirst'])<d<min(row['tcpLast'],row['udpLast']) for d in row['dnsDone']),'existingTestPassed':True}
        if sequential: assert out['dnsLastMinusUsefulStartNs']<0 and out['dnsCompletionsDuringBoth']==0
        print(json.dumps(out),flush=True)
