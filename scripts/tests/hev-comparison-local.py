
"""Local data and replay controls for the new matched comparison arms. No TUN."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import socket
import struct
import sys
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"test-lab"))
import hev_tun as h

c=h.load_script("hev_comparison",h.HERE/"hev-comparison.py")


def must_reject(method, value, what):
    try:
        method(value)
    except ValueError as error:
        return {"control":what,"reason":str(error)}
    raise AssertionError("accepted " + what)


def socks_series(listener, family, flow, first_reply=None):
    name,_,target,_,_,atyp = h.FAMILIES[family]
    with socket.create_connection(listener,timeout=h.TIMEOUT) as stream:
        stream.sendall(b"\x05\x01\x00")
        assert h.exact(stream,2)==b"\x05\x00"
        stream.sendall(bytes((5,1,0,atyp))+socket.inet_pton(family,target)+struct.pack("!H",h.PORT))
        assert h.exact(stream,10)[:2]==b"\x05\x00"
        stream.sendall(bytes([flow]))
        for step in range(h.SERIES_STEPS):
            if step:
                time.sleep(h.SERIES_PERIOD)
            stream.sendall(h.series_frame(flow,step))
            reply=h.exact(stream,len(h.SERIES_PAYLOAD)+2)
            h.native.verify_payload(reply,h.series_frame(flow,step,reverse=True))
            if step == 0 and first_reply is not None:
                first_reply.wait(timeout=h.TIMEOUT)
        stream.shutdown(socket.SHUT_WR)
        assert stream.recv(1)==b""
    return name,flow


def tcp_c(family, image, binary):
    probe=c.Comparison("tcp-c",binary,image)
    probe.begin()
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=8) as pool:
        listener.bind(("127.0.0.1",0))
        listener.listen(4)
        listener.settimeout(h.TIMEOUT)
        clients=[pool.submit(socks_series,listener.getsockname(),family,n) for n in range(4)]
        results=probe.start_series(listener,pool,family,{})
        assert h.finish_series(results)==h.series_expected()
        assert {future.result(timeout=h.TIMEOUT)[1] for future in clients}==set(range(4))
    row=probe.result()
    c.verify_comparison(row,"tcp-c",image)
    return row


def framing():
    from contextlib import ExitStack
    mode=c.Comparison("udp-framed")
    mode.begin()
    with ExitStack() as lifetime:
        framed=mode.framing(lifetime,socket.AF_INET6,h.PORT)
        assert mode.framing(lifetime,socket.AF_INET6,h.DNS_PORT) is None
        for request,reply in h.udp_vectors(True):
            assert framed.transfer(request)==request
            assert framed.transfer(reply,reverse=True)==reply
        for reply in (b"",h.PROBE_BOUNDARY):
            assert framed.transfer(reply,reverse=True)==reply
        framed.finish()
    row=mode.result()
    c.verify_comparison(row,"udp-framed",None)
    return row


def tail_control():
    with h.native.pair(socket.AF_INET,"tcp") as (writer,reader):
        framed=c.Framing((writer,reader),socket.AF_INET,h.PORT)
        writer.sendall(b"x")
        return must_reject(lambda _:framed.finish(),None,"extra framed tail")


def cases(binary):
    image=h.executable_identity(binary)
    real_c={name:tcp_c(family,image,binary) for family,(name,*_) in h.FAMILIES.items()}
    framed=framing()
    assert c.Comparison("direct").framing(None,socket.AF_INET,h.PORT) is None
    approval = c.approved_build(binary.parent, sys.argv[2])
    windows = []
    for n, arm in enumerate(("direct", "tcp-c", "tcp-c", "direct")):
        identity = {"checkpointAttempt": str(n), "arm": arm}
        contract = {"tree": approval["source"]["tree"], "boot": "same", "kernel": "same", "identity": identity,
                    **{k: approval[k] for k in ("inputsSha256", "hev", "native")},
                    "buildSetSha256": approval["sha256"]}
        windows.append({"arm": arm, "identity": identity, "contract": contract,
                        "windows": [{"startNs": 1 + 10*n, "endNs": 5 + 10*n}]})
    c.pair_report(windows, approval)
    cases = [tail_control()]
    for key in ("tree", "inputsSha256", "buildSetSha256"):
        altered = deepcopy(windows)
        for row in altered:
            row["contract"][key] = "0"*len(row["contract"][key])
        cases.append(must_reject(lambda rows: c.pair_report(rows, approval), altered, "shared foreign " + key))
    cases.append(must_reject(lambda sha: c.approved_build(binary.parent, sha), "0"*64, "foreign manifest SHA"))
    cases.append(must_reject(lambda owner: c.verify_owner_environment(owner, windows[0]["contract"]),
                             {"boot": "another-boot"}, "foreign owner boot"))
    cases.append(must_reject(lambda artifacts: c.verify_artifacts(binary.parent, artifacts),
                             {"native-relay": {"size": 1, "sha256": "0"*64}}, "changed build artifact"))
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    with TemporaryDirectory() as folder:
        output = Path(folder)
        h.save(output/"comparison-inputs.json", windows[0]["contract"])
        h.save(output/"worker-cleanup.json", {"released": []})
        with patch.object(h, "verify_worker_cleanup", return_value=0):
            cases.append(must_reject(lambda identity: c.receipt(output, identity),
                                     windows[0]["identity"], "worker did not bind inputs"))
    initial = c.inputs_identity(approval["source"])
    fixture = h.ROOT/"scripts/transport-fixture.py"
    original = fixture.read_bytes()
    try:
        fixture.write_bytes(original + b"\n# inert input binding control\n")
        cases.append(must_reject(c.inputs_identity, approval["source"], "changed imported input"))
    finally:
        fixture.write_bytes(original)
    assert c.inputs_identity(approval["source"]) == initial == approval["inputsSha256"]
    unexpected = h.ROOT/"scripts/test-lab/unapproved.py"
    with unexpected.open("xb") as stream:
        stream.write(b"# inert unapproved source\n")
    try:
        cases.append(must_reject(c.inputs_identity, approval["source"], "unlisted source"))
    finally:
        unexpected.unlink()
    altered = deepcopy(real_c["IPv4"])
    altered["tcpRelays"]["0"]["startupSample"]["threads"] = 1
    c.verify_comparison(altered, "tcp-c", image)
    altered["tcpRelays"]["0"]["samplePhase"] = "active"
    cases.append(must_reject(lambda x: c.verify_comparison(x, "tcp-c", image), altered, "startup passed as active"))
    altered = deepcopy(real_c["IPv4"])
    altered["tcpRelays"]["0"]["active"] = altered["tcpRelays"]["0"]["startupSample"]
    cases.append(must_reject(lambda x: c.verify_comparison(x, "tcp-c", image), altered, "ambiguous active field"))
    for label,apply in (
        ("changed boot",lambda rows:rows[1]["contract"].update(boot="different")),
        ("changed branch order",lambda rows:rows[0].update(arm="tcp-c")),
        ("overlapping windows",lambda rows:rows[1]["windows"][0].update(startNs=4)),
        ("reused attempt",lambda rows:rows[1]["identity"].update(checkpointAttempt="0")),
    ):
        altered=deepcopy(windows)
        apply(altered)
        cases.append(must_reject(lambda rows:c.pair_report(rows, approval),altered,label))
    altered=deepcopy(real_c["IPv4"])
    altered["tcpRelays"]["0"]["executable"]={"sha256":"0"*64,"size":1}
    cases.append(must_reject(lambda x:c.verify_comparison(x,"tcp-c",image),altered,"wrong live C image"))
    altered=deepcopy(real_c["IPv4"])
    altered["tcpRelays"]["1"]["parentSocketsClosed"]=False
    cases.append(must_reject(lambda x:c.verify_comparison(x,"tcp-c",image),altered,"retained C FD"))
    altered=deepcopy(framed)
    altered["framed"]["counts"][0]-=1
    cases.append(must_reject(lambda x:c.verify_comparison(x,"udp-framed",None),altered,"missing framed datagram"))
    altered=deepcopy(framed)
    altered["framed"]["eof"]=False
    cases.append(must_reject(lambda x:c.verify_comparison(x,"udp-framed",None),altered,"missing framed EOF"))
    print(json.dumps({"tcpComponent":real_c,"udpComponent":framed,"negative":cases},indent=2))


class HevComparisonReplayTests(unittest.TestCase):
    def test_pair_requires_approved_inputs_unique_attempts_and_disjoint_windows(self):
        image = {"size": 1, "sha256": "1" * 64}
        approval = {
            "sha256": "2" * 64, "source": {"tree": c.ACCEPTED_TREE},
            "inputsSha256": "3" * 64, "hev": image, "native": image,
        }
        windows = []
        for n, arm in enumerate(("direct", "tcp-c", "tcp-c", "direct")):
            identity = {"checkpointAttempt": str(n), "arm": arm}
            contract = {
                "tree": c.ACCEPTED_TREE, "boot": "one-boot", "kernel": "one-kernel",
                "identity": identity, "buildSetSha256": approval["sha256"],
                **{key: approval[key] for key in ("inputsSha256", "hev", "native")},
            }
            windows.append({"arm": arm, "identity": identity, "contract": contract,
                            "windows": [{"startNs": 1 + 10*n, "endNs": 5 + 10*n}]})
        self.assertEqual(c.pair_report(windows, approval)["attempts"], ["0", "1", "2", "3"])
        for key in ("tree", "buildSetSha256", "inputsSha256"):
            with self.subTest(key=key):
                altered = deepcopy(windows)
                for row in altered:
                    row["contract"][key] = "0" * len(row["contract"][key])
                with self.assertRaisesRegex(ValueError, "approved build-set"):
                    c.pair_report(altered, approval)
        for mutation, error in (
            (lambda rows: rows[0].update(arm="tcp-c"), "AB/BA"),
            (lambda rows: rows[1]["identity"].update(checkpointAttempt="0"), "more than once"),
            (lambda rows: rows[1]["windows"][0].update(startNs=4), "overlap"),
            (lambda rows: rows[1]["contract"].update(boot="another-boot"), "different boot"),
        ):
            with self.subTest(error=error):
                altered = deepcopy(windows)
                mutation(altered)
                with self.assertRaisesRegex(ValueError, error):
                    c.pair_report(altered, approval)

    def test_udp_framing_requires_full_counts_eof_and_no_extra_tail(self):
        count = len(h.udp_vectors(True))
        row = {
            "arm": "udp-framed", "startNs": 1, "endNs": 2,
            "cpuNsThroughExit": {"fixture": 0, "relayChildren": 0}, "tcpRelays": {},
            "framed": {"counts": [count, count + 2], "eof": True, "socketsClosed": True},
        }
        c.verify_comparison(row, "udp-framed", None)
        for key, value in (("counts", [count - 1, count + 2]), ("eof", False), ("socketsClosed", False)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "framing coverage"):
                c.verify_comparison({**row, "framed": {**row["framed"], key: value}}, "udp-framed", None)
        self.assertEqual(tail_control()["control"], "extra framed tail")


class HevJvmPreparationTests(unittest.TestCase):
    def test_jvm_slot_uses_independent_fixture_and_rejects_foreign_receipt(self):
        from contextlib import ExitStack
        from tempfile import TemporaryDirectory
        from threading import Barrier
        from test_hev_tun_contract import request
        jvm = h.load_script("hev_jvm_series", h.HERE / "hev-jvm-series.py")
        # A regular Python child stands in for the classpath during host-side slot testing.
        child = """
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import sys
import time

arm, target, ready, attempt = sys.argv[1:]
def forward(source, destination):
    while chunk := source.recv(8192):
        destination.sendall(chunk)
    destination.shutdown(socket.SHUT_WR)

with socket.socket() as listener, concurrent.futures.ThreadPoolExecutor(8) as pool:
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    listener.settimeout(8)
    path = Path(ready)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(f"{attempt} {arm} {os.getpid()} {listener.getsockname()[1]}")
    temporary.replace(path)
    with __import__("contextlib").ExitStack() as lifetime:
        tasks = []
        for _ in range(4):
            upstream = lifetime.enter_context(listener.accept()[0])
            upstream.settimeout(8)
            downstream = lifetime.enter_context(socket.create_connection(("127.0.0.1", int(target)), 8))
            tasks += [pool.submit(forward, upstream, downstream), pool.submit(forward, downstream, upstream)]
        for task in tasks:
            task.result(8)
print(json.dumps(dict(attempt=attempt, arm=arm, pid=os.getpid(), streams=4, pumpWorkers=8, connectCallNanos=1,
                      wallNanos=2, processCpuNanos=None, pumpCpuNanos=None, relayDrained=True)))
"""
        with TemporaryDirectory() as work:
            output = Path(work) / "python-stand-in"
            python = str(Path(sys.executable).resolve(strict=True))
            experiment = jvm.JvmSeries([python, "-B", "-c", child], "wrapper", output)
            experiment.begin()
            with ExitStack() as lifetime, ThreadPoolExecutor(max_workers=5) as clients:
                listener = jvm.tcp_listener(lifetime)
                address = listener.getsockname()
                served = clients.submit(h.serve, listener, lifetime, dns=True, probe=False, series=True,
                                        comparison=experiment)
                with socket.create_connection(address, timeout=h.TIMEOUT) as first:
                    request(first, 1, h.TARGET, h.PORT)
                    up, down = h.native.TCP_PAYLOADS
                    h.native.write_then_close(first, up)
                    h.native.drain_stream(first, down)
                first_reply = Barrier(h.SERIES_FLOWS + 1)
                series = [clients.submit(socks_series, address, socket.AF_INET, flow, first_reply)
                          for flow in range(h.SERIES_FLOWS)]
                first_reply.wait(timeout=h.TIMEOUT)
                for port, vectors in h.profile_vectors(None, True, h.SERIES_STEPS, dns=True):
                    with socket.create_connection(address, timeout=h.TIMEOUT) as control, socket.socket(
                            socket.AF_INET, socket.SOCK_DGRAM) as datagrams:
                        datagrams.settimeout(h.TIMEOUT)
                        datagrams.connect(("127.0.0.1", request(control, 3, "0.0.0.0", 0)))
                        for up, down in vectors:
                            datagrams.send(h.udp_header(port=port) + up)
                            self.assertEqual(datagrams.recv(65535), h.udp_header(port=port) + down)
                        control.shutdown(socket.SHUT_WR)
                self.assertEqual({task.result(timeout=h.TIMEOUT)[1] for task in series}, set(range(h.SERIES_FLOWS)))
                facts, _ = served.result(timeout=h.TIMEOUT)
            self.assertEqual(facts[1], h.series_expected())
            row = experiment.result()["jvm"]
            jvm.verify_jvm(row, row["attempt"], "wrapper")
            with self.assertRaisesRegex(ValueError, "evidence fields"):
                jvm.verify_jvm({key: value for key, value in row.items() if key != "pid"},
                               row["attempt"], "wrapper")
            with self.assertRaisesRegex(ValueError, "foreign JVM ingress"):
                jvm.read_ready(output / "ready", row["attempt"], "wrapper", row["pid"] + 1)
            for key, value in (("streams", 3), ("relayDrained", False), ("attempt", "foreign"),
                               ("arm", "nio"), ("connectCallNanos", 3)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    jvm.verify_jvm({**row, key: value}, row["attempt"], "wrapper")

    def test_jvm_comparison_requires_same_inputs_and_opposite_order(self):
        jvm = h.load_script("hev_jvm_series", h.HERE / "hev-jvm-series.py")
        pairs = [
            ({"identity": {"arm": arm, "checkpointAttempt": str(n)}, "boot": "same"},
             [{"startNs": 10*n+1, "endNs": 10*n+2}])
            for n, arm in enumerate((*jvm.ARMS, *reversed(jvm.ARMS)))
        ]
        self.assertEqual(jvm.compare_attempts(pairs)["attempts"], list(map(str, range(6))))
        for mutation, error in (
            (lambda runs: runs[0][0]["identity"].update(arm="nio"), "opposing"),
            (lambda runs: runs[1][0].update(boot="foreign"), "different build"),
            (lambda runs: runs[1][0]["identity"].update(checkpointAttempt="0"), "reused"),
            (lambda runs: runs[1][1][0].update(startNs=1), "overlap"),
        ):
            with self.subTest(error=error):
                changed = deepcopy(pairs)
                mutation(changed)
                with self.assertRaisesRegex(ValueError, error):
                    jvm.compare_attempts(changed)


if __name__=="__main__":
    cases(Path(sys.argv[1]).resolve(strict=True))
