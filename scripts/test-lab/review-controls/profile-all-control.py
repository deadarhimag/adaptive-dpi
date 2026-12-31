"""Remove each currently registered mandatory host group in a copy of the catalog."""
import sys, copy, re
from pathlib import Path
root=Path(sys.argv[1]).resolve(); sys.path.insert(0,str(root/'scripts'))
import test_runner as runner
catalog=runner.read(runner.CATALOG); plan=runner.lab_plan(catalog,'host')
registry=(root/'docs/TEST_PLAN.md').read_text(encoding='utf-8').split('### LAB-REGISTRY-001',1)[1].split('\n## ',1)[0]
mandatory=set(re.findall(r'\*\*H\*\* `(CHECK-[A-Z0-9-]+)`',registry)); assert mandatory=={x['id'] for x in plan}
for key in sorted(mandatory):
    changed=copy.deepcopy(catalog); changed['labProfiles']['host'].remove(key)
    try: runner.lab_plan(changed,'host')
    except ValueError: print(key,'REJECTED')
    else: raise AssertionError(f'missing mandatory group accepted: {key}')
print('all mandatory group omissions rejected:',len(mandatory))
