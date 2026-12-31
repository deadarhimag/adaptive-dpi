"""Inspect the actual host plan without running a laboratory check."""
import json,subprocess,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve()
plan=json.loads(subprocess.check_output([sys.executable,'-B','scripts/test_runner.py','--plan','host'],cwd=root))
targets={Path(c['target']).name for c in plan['checks'] if isinstance(c['target'],str)}
print('registered host checks:',len(plan['checks']))
for script in ('lwip-direct.py','quic-tun.py','quic-loopback.py','namespace-cleanup-probe.py'):
 print(script,'selected:',script in targets)
# On e2bf36e none of the registered target scripts dispatch these probes either.
