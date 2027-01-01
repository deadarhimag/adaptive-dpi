import json,sys,copy
from pathlib import Path
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts'))
import test_runner as r
base=r.read(r.CATALOG)
print('original',len(r.lab_plan(base,'host')))
for key in list(r.HOST_PROBES)+['CHECK-TEST-LAB-STABILITY','CHECK-TEST-LAB-GO-TUN','CHECK-TEST-LAB-PCAP','CHECK-1B-DNS-RESEARCH']:
 d=copy.deepcopy(base); d['labProfiles']['host'].remove(key)
 try: print('remove',key,'ACCEPTED',len(r.lab_plan(d,'host')))
 except ValueError as e: print('remove',key,'REJECTED',str(e))
for key,field,value in [('CHECK-TEST-LAB-QUIC-GO','needs',['python']),('CHECK-TEST-LAB-TUN-OWNER','requiresTun',False),('CHECK-TEST-LAB-STABILITY','long',False)]:
 d=copy.deepcopy(base); next(c for c in d['checks'] if c['id']==key)[field]=value
 try: print('mutate',key,field,'ACCEPTED',len(r.lab_plan(d,'host')))
 except ValueError as e: print('mutate',key,field,'REJECTED',str(e))
