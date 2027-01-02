"""Repeat the exact mixed loopback baseline in a fresh sequential process."""
import importlib.util
import json
from pathlib import Path
import socket
import sys
import threading
import time
import tracemalloc

root = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0, str(root / "scripts"))
path = root / "scripts/test-lab/hev_tun.py"
spec = importlib.util.spec_from_file_location("mixed_module", path)
hev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hev)
initial_threads = threading.active_count()
for session in range(1, 5):
    families = (socket.AF_INET, socket.AF_INET6)
    if session % 2 == 0:
        families = families[::-1]
    for family in families:
        started = time.monotonic_ns()
        cpu = time.process_time_ns()
        tracemalloc.start()
        try:
            proof = hev.direct_series(family, mixed=True)
            after_bytes, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        threads = threading.active_count()
        if threads != initial_threads:
            raise RuntimeError("local fixture retained Python threads")
        name = hev.FAMILIES[family][0]
        if proof["datagrams"] != hev.expected_results(series=True)[f"{name}-udp"]:
            raise RuntimeError("direct mixed data differ from fixed oracle")
        print(json.dumps({"session": session, "family": name, "wallNs": time.monotonic_ns() - started,
                          "processCpuNs": time.process_time_ns() - cpu, "peakPythonBytes": peak,
                          "pythonBytesBeforeResultRelease": after_bytes, "threadsAfter": threads,
                          "primary": proof}), flush=True)
        del proof
