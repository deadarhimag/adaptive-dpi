from copy import deepcopy
import importlib.util
import socket
import io
import json
import os
import sys
import struct
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("hev_tun", SCRIPTS / "test-lab/hev_tun.py")
hev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hev)


def request(stream, command, address, port):
    stream.sendall(b"\x05\x01\x00")
    if hev.exact(stream, 2) != b"\x05\x00":
        raise ValueError("fixture rejected the no-authentication method")
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    atyp = 4 if family == socket.AF_INET6 else 1
    stream.sendall(bytes([5, command, 0, atyp]) + socket.inet_pton(family, address) + port.to_bytes(2, "big"))
    reply = hev.exact(stream, 10)
    if reply[:8] != b"\x05\x00\x00\x01\x7f\x00\x00\x01":
        raise ValueError("unexpected fixture response")
    return int.from_bytes(reply[8:], "big")


def model_elf(path):
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    header = struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0x400078, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    segment = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0, 121, 121, 4096)
    path.write_bytes(ident + header + segment + b"\xc3")
    path.chmod(0o700)
    return hev.identity_file(path)


class HevTunContractTests(unittest.TestCase):
    def test_closed_fixture_matches_direct_on_tcp_and_udp(self):
        with socket.socket() as listener, ExitStack() as fixture, ThreadPoolExecutor(max_workers=1) as pool:
            listener.settimeout(2)
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            future = pool.submit(hev.serve, listener, fixture)
            with socket.create_connection(listener.getsockname(), timeout=2) as tcp:
                request(tcp, 1, hev.TARGET, hev.PORT)
                up, down = hev.native.TCP_PAYLOADS
                hev.native.write_then_close(tcp, up)
                downstream = hev.native.drain_stream(tcp, down)
            with socket.create_connection(listener.getsockname(), timeout=2) as ctrl, \
                    socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.settimeout(2)
                udp.connect(("127.0.0.1", request(ctrl, 3, "0.0.0.0", 0)))
                results = []
                for up, down in hev.HEV_UDP_VECTORS:
                    udp.send(hev.udp_header() + up)
                    results.append(hev.native.verify_payload(hev.parse_fixture_packet(udp.recv(65535)), down))
                udp.send(hev.udp_header() + hev.PROBE_REQUEST)
                self.assertEqual(udp.recv(65535), hev.udp_header())
                self.assertEqual(udp.recv(65535), hev.udp_header() + hev.PROBE_BOUNDARY)
            upstream, received = hev.finish_udp(future, ())
        direct = hev.direct_control()
        self.assertEqual([upstream, downstream], direct["IPv4-tcp"])
        self.assertEqual([item for pair in zip(received, results, strict=True) for item in pair], direct["IPv4-udp"])

    def test_late_udp_and_dns_are_rejected_after_senders_finish(self):
        for family in hev.FAMILIES:
            for side in ("client", "association"):
                for late in (b"expected", b"", hev.DNS_VECTORS[0][1]):
                    with self.subTest(family=family, side=side, late=late), ExitStack() as sockets:
                        client, from_fixture = sockets.enter_context(hev.native.pair(family, "udp"))
                        association, from_candidate = sockets.enter_context(hev.native.pair(family, "udp"))
                        receiver, sender = ((client, from_fixture) if side == "client"
                                            else (association, from_candidate))
                        expected = late if late else b"expected"
                        sender.send(expected)
                        self.assertEqual(receiver.recv(65535), expected)
                        # At the old boundary the queues look clean.
                        hev.native.require_udp_quiet(client, association)

                        def finish_sender():
                            sender.send(late)
                            return (), (association,)

                        with ThreadPoolExecutor(max_workers=1) as pool:
                            served = pool.submit(finish_sender)
                            with self.assertRaisesRegex(ValueError, "unexpected UDP datagram"):
                                hev.finish_udp(served, (client,))

    def test_long_direct_failure_preserves_structured_oracle_evidence(self):
        boundary = {"side": "fixture-receive", "limitNs": 2_000_000_000,
                    "leadingGapNs": 12, "trailingGapNs": 34, "udpCount": 768,
                    "tcpWindowOffsetNs": [100, 40_000_000_100],
                    "firstInternalGap": {"indices": [7, 8], "durationNs": 2_100_000_000}}
        case = HevTunContractTests("test_long_direct_dual_stack_observes_directed_pause_and_recovery")
        log = io.StringIO()
        with (patch.object(hev, "direct_series", side_effect=hev.SustainedUdpCoverageError(boundary)),
              redirect_stderr(log)):
            result = case.run()
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(len(result.errors), len(hev.FAMILIES))
        self.assertFalse(result.wasSuccessful())
        self.assertTrue(all("SustainedUdpCoverageError" in error for _, error in result.errors))
        self.assertEqual([json.loads(line) for line in log.getvalue().splitlines() if line], [
            {"family": values[0], "stage": "direct-series", "problem": "SustainedUdpCoverageError",
             "detail": "insufficient sustained UDP coverage of TCP progress",
             "oracle": {"check": "sustained-udp-coverage", **boundary}}
            for values in hev.FAMILIES.values()
        ])

    def test_direct_completion_timeout_keeps_boundary_and_late_result_separate(self):
        real_client = hev.series_client
        replies_verified = hev.Event()
        release = hev.Event()
        phase = {}

        def hold_result(*args, **kwargs):
            result = real_client(*args, **kwargs)
            replies_verified.set()
            if not release.wait(hev.TIMEOUT):
                raise ValueError("control did not release its fixture client")
            return result

        def expire(future):
            try:
                self.assertTrue(replies_verified.wait(hev.TIMEOUT))
                self.assertFalse(future.done())
                deadline = hev.time.monotonic_ns()
                raise hev.MixedCompletionWaitExpired(deadline, deadline)
            finally:
                release.set()

        with patch.object(hev, "series_client", side_effect=hold_result), \
             patch.object(hev, "wait_for_mixed_client", side_effect=expire), \
             self.assertRaises(hev.MixedCompletionWaitExpired) as failure:
            hev.direct_series(socket.AF_INET, mixed=True, steps=1, progress=phase)
        boundary = phase["beforeWorkerDrain"]
        self.assertEqual(boundary["kind"], "completion-wait")
        self.assertEqual(boundary["boundaryNs"], failure.exception.evidence["observedAtNs"])
        self.assertLessEqual(boundary["boundaryNs"], boundary["snapshotAtNs"])
        self.assertEqual(boundary["fixtureRequestsByBoundary"], {str(flow): 1 for flow in range(hev.SERIES_FLOWS)})
        self.assertEqual(boundary["clientUdpVerifiedBeforeJoin"], len(hev.HEV_UDP_VECTORS))
        self.assertEqual(phase["clientAfterWorkerDrain"]["status"], "completed")
        self.assertEqual(phase["lastCompleted"], "udp-exchanges")
        observed_at = boundary["boundaryNs"]
        late = {"0": {"operation": "completed", "completedExchanges": 1, "startedNs": observed_at + 1}}
        observed = hev.direct_completion_observation(
            failure.exception, late, {"tcp": {"0": [observed_at - 1, observed_at + 1]}}, 3)
        self.assertEqual(observed["fixtureRequestsByBoundary"], {"0": 1})
        self.assertNotIn("0", observed["clientLastKnownByBoundary"])
        self.assertIn("0", observed["clientFlowsWithoutBoundaryObservation"])

    def test_long_direct_dual_stack_observes_directed_pause_and_recovery(self):
        for family in hev.FAMILIES:
            with self.subTest(family=family):
                phase = {}
                try:
                    proof = hev.direct_series(family, mixed=True, steps=hev.LONG_STEPS, progress=phase)
                    client, fixture, timing = proof["downstream"], proof["upstream"], proof["mixed"]
                    hev.verify_mixed(fixture, client, timing, steps=hev.LONG_STEPS)
                except (OSError, EOFError, ValueError) as error:
                    stage = "direct-series"
                    record = {"family": hev.FAMILIES[family][0], "stage": stage,
                              **hev.failure_context(error, phase.get("operation", stage))}
                    if phase:
                        record["fixtureProgress"] = phase
                    # The verbose runner may have written the test name without a newline.
                    print("\n" + json.dumps(record), file=sys.stderr, flush=True)
                    raise
                self.assertEqual(proof["datagrams"], hev.expected_results(series=True, steps=hev.LONG_STEPS)[
                    hev.FAMILIES[family][0] + "-udp"])
                self.assertEqual(proof["reconnect"]["client"]["terminal"], ["reset", "eof"])
                hev.verify_restart(proof["reconnect"]["fixtureRequests"], proof["reconnect"]["client"])
                low, high = timing["fixtureStallNs"]
                print({"family": hev.FAMILIES[family][0], "exchangesPerFlow": hev.LONG_STEPS,
                       "tcpFlows": len(client["flows"]), "udp": len(proof["datagrams"]) // 2,
                       "directedPauseNs": high - low, "seriesWallNs": client["wallNs"],
                       "fixtureCpuNs": proof["fixtureCpuNs"]}, flush=True)
                malformed = dict(timing, fixtureStallNs=[low, low])
                with self.assertRaisesRegex(ValueError, "directed pause"):
                    hev.verify_mixed(fixture, client, malformed, steps=hev.LONG_STEPS)
                compressed = deepcopy(timing)
                delta = (high - low + 300_000_000) // len(compressed["clientUdpNs"])
                for index in range(len(compressed["clientUdpNs"])):
                    tick = low - 150_000_000 + index * delta
                    compressed["clientUdpNs"][index] = [tick, tick + delta // 2]
                    compressed["fixtureUdpNs"][index] = tick + delta // 4
                with self.assertRaises(hev.SustainedUdpCoverageError) as edge:
                    hev.verify_mixed(fixture, client, compressed, steps=hev.LONG_STEPS)
                self.assertGreater(max(edge.exception.evidence["leadingGapNs"],
                                       edge.exception.evidence["trailingGapNs"]), 2_000_000_000)
                # Retain exact counts and both edges while leaving a long gap in the middle.
                hole = deepcopy(timing)
                source = hole["clientUdpNs"]
                center = len(source) // 2
                before, after = source[center - 80][0], source[center - 75][0]
                delta = (after - before) // 80
                for index in range(center - 80, center):
                    tick = before + (index - center + 80) * delta
                    source[index] = [tick, tick + delta // 2]
                    hole["fixtureUdpNs"][index] = tick + delta // 4
                with self.assertRaises(hev.SustainedUdpCoverageError) as rejected:
                    hev.verify_mixed(fixture, client, hole, steps=hev.LONG_STEPS)
                proof = rejected.exception.evidence
                self.assertEqual(proof["side"], "client-completion")
                self.assertEqual(proof["limitNs"], 2_000_000_000)
                gap = proof["firstInternalGap"]
                left, right = gap["indices"]
                self.assertEqual(right, left + 1)
                self.assertGreater(gap["durationNs"], proof["limitNs"])
                for key in ("clientSubmitOffsetsNs", "fixtureReceiveOffsetsNs", "clientCompleteOffsetsNs"):
                    self.assertEqual(len(gap[key]), 2)
                missing = dict(timing, fixtureUdpNs=timing["fixtureUdpNs"][:-1])
                with self.assertRaisesRegex(ValueError, "mixed timestamps"):
                    hev.verify_mixed(fixture, client, missing, steps=hev.LONG_STEPS)

    def test_stability_budget_covers_every_window_and_reaches_the_owner(self):
        from unittest.mock import patch

        self.assertEqual((hev.LONG_STEPS, hev.ROUNDS, len(hev.FAMILIES)), (256, 2, 2))
        self.assertEqual((len(hev.trial_labels(hev.VARIANTS)), len(hev.trial_labels(("go",)))), (8, 4))
        for candidate, expected in (("hev", 776), ("go", 472), ("rust", 472)):
            with self.subTest(candidate=candidate), patch.object(hev, "run_owned") as owner:
                hev.run(Path("synthetic"), {}, candidate, series=True, steps=hev.LONG_STEPS)
                self.assertEqual(owner.call_args.kwargs["timeout"], expected)
                hev.run(Path("synthetic"), {}, candidate, series=True)
                self.assertEqual(owner.call_args.kwargs["timeout"], 240)
        observed = 93.798811535 + 291.631136752
        self.assertLess(420 - observed, 39.255398740)
        self.assertGreater(hev.worker_budget(hev.VARIANTS, hev.LONG_STEPS) - observed, 60)

    def test_tun_prelaunch_proof_distinguishes_launch_boundaries_and_timeouts(self):
        from unittest.mock import Mock, call, patch

        read_text = Path.read_text
        popen_exit = hev.subprocess.Popen.__exit__

        def owner_files(path, *args, **kwargs):
            if path.name == "boot_id":
                return "11111111-2222-3333-4444-555555555555"
            if path.as_posix() == "/proc/self/stat":
                return "123 (synthetic) S " + "1 " * 21
            return read_text(path, *args, **kwargs)

        identity = {"experimentId": "attempt", "checkpointAttempt": "a" * 32}
        for phase in ("build", "preparation_timeout", "setup", "popen", "worker_setup", "worker_exit",
                      "invalid_cleanup", "worker_timeout", "reap_timeout", "cancel"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as temporary:
                out = Path(temporary) / "results"
                timeout = lambda: hev.subprocess.TimeoutExpired("synthetic", 1)
                handle = Mock(stdout=None, stderr=None, stdin=None, _sigint_wait_secs=0)
                handle.__enter__ = Mock(return_value=handle)
                handle.__exit__ = Mock(side_effect=lambda *args: popen_exit(handle, *args))
                expired = phase in ("worker_timeout", "reap_timeout")
                emergency = expired or phase == "cancel"
                worker_code = 2 if phase == "worker_setup" else 3
                responses = ([KeyboardInterrupt() if phase == "cancel" else timeout(),
                              timeout() if phase == "reap_timeout" else -9] if emergency else [worker_code])
                waits = iter(responses)

                def wait(timeout=None):
                    result = next(waits, None)
                    if timeout is None:
                        raise hev.subprocess.TimeoutExpired("unbounded wait in synthetic control", None)
                    if isinstance(result, BaseException):
                        raise result
                    return result

                handle.wait.side_effect = wait

                def start(*args, **kwargs):
                    if phase == "popen":
                        raise OSError("no process")
                    if emergency:
                        (out / "completed-probe.json").write_bytes(b"partial evidence")
                    if phase == "invalid_cleanup":
                        hev.save(out / "worker-cleanup.json", {"identity": identity})
                    return handle

                build_error = {"build": ValueError("fixture compile failed"), "preparation_timeout": timeout()}.get(phase)
                with (patch.object(hev.platform, "system", return_value="Linux"),
                      patch.object(hev.platform, "machine", return_value="x86_64"),
                      patch.object(hev.os, "geteuid", return_value=1000, create=True),
                      patch.object(Path, "read_text", owner_files),
                      patch.object(hev, "builds", side_effect=build_error),
                      patch.object(hev, "ns_identity", side_effect=OSError("cannot read namespace") if phase == "setup" else None,
                                   return_value="synthetic-parent"),
                      patch.object(hev, "verify_worker_cleanup", side_effect=ValueError("synthetic invalid cleanup")),
                      patch.object(hev.subprocess, "Popen", side_effect=start) as launch):
                    if phase == "cancel":
                        with self.assertRaises(KeyboardInterrupt):
                            hev.run(out, identity, "hev")
                    else:
                        self.assertEqual(hev.run(out, identity, "hev"), 1)
                launched = phase in ("worker_setup", "worker_exit", "invalid_cleanup") or emergency
                self.assertEqual(launch.call_count, int(launched or phase == "popen"))
                self.assertEqual(handle.kill.call_count, int(emergency))
                self.assertEqual(handle.wait.call_args_list, ([call(timeout=240)] if launched else [])
                                 + ([call(timeout=hev.TIMEOUT)] if emergency else []))
                receipt = out / "owner-cleanup.json"
                status = hev.load(out / "status.json")
                expected_stage = ("launch" if phase == "popen" else "worker_setup" if phase == "worker_setup"
                                  else "worker" if launched else "preparation")
                self.assertEqual(status["stage"], expected_stage)
                if phase in ("build", "setup", "popen"):
                    self.assertEqual(hev.load(receipt)["state"], "not_started")
                    self.assertEqual(status["outcome"], "preparation_error")
                    hev.verify_cleanup(out, identity, hev.VARIANTS)
                else:
                    self.assertFalse(receipt.exists())
                    self.assertEqual(status["outcome"],
                                     "failed" if emergency or phase in ("worker_exit", "invalid_cleanup")
                                     else "preparation_error")
                if emergency:
                    self.assertEqual(status["problem"], "WorkerTimeout" if expired else "KeyboardInterrupt")
                    self.assertEqual(status.get("workerTimeoutSeconds"), 240 if expired else None)
                    self.assertEqual((out / "completed-probe.json").read_bytes(), b"partial evidence")
                    self.assertFalse((out / "worker-cleanup.json").exists())
                    with self.assertRaises(FileNotFoundError):
                        hev.verify_cleanup(out, identity, hev.VARIANTS)
                if phase == "reap_timeout":
                    self.assertEqual(status["cleanupProblem"], "emergency wait failed: TimeoutExpired")
                if phase == "invalid_cleanup":
                    self.assertEqual((status["workerExit"], status["problem"], status["cleanupProblem"]),
                                     (3, "isolated scenario failed", "synthetic invalid cleanup"))

    def test_tun_cleanup_receipt_is_independent_of_functional_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            identity = {"experimentId": "attempt"}
            variants = ("go",)
            trials = []
            for candidate, family, label in hev.trial_labels(variants):
                trial = hev.binding(identity, candidate, family, label)
                path = output / f"{label}-status.json"
                hev.save(path, {"trial": trial, "stage": "execution", "problem": "ValueError"})
                trials.append({"trial": trial, "interfaces": ["lo"], "outcome": "failed",
                               "tunFdClosed": True, "tunFd": 12, "interfaceCreated": True, "childCount": 0,
                               "fdsBefore": 4, "fdsAfter": 4, "failure": hev.identity_file(path),
                               "routes": None})
            primary = output / "worker-cleanup.json"
            status = output / "status.json"
            receipt = output / "owner-cleanup.json"
            facts = {"identity": identity, "exitCode": 3, "released": trials}
            hev.save(primary, facts)
            hev.save(status, {"identity": identity, "outcome": "failed"})
            proof = {"identity": identity, "outcome": "failed", "state": "released", "workerExit": 3,
                     "workerRecord": hev.identity_file(primary)}
            hev.save(receipt, proof)
            hev.verify_cleanup(output, identity, variants)
            with self.assertRaisesRegex(ValueError, "another execution"):
                hev.verify_cleanup(output, {"experimentId": "other"}, variants)
            with self.assertRaises(FileNotFoundError):
                hev.verify_cleanup(output / "absent", identity, variants)
            trials[-1]["fdsAfter"] += 1
            hev.save(primary, facts)
            with self.assertRaisesRegex(ValueError, "namespace outcome"):
                hev.verify_cleanup(output, identity, variants)
            proof["workerRecord"] = hev.identity_file(primary)
            hev.save(receipt, proof)
            with self.assertRaisesRegex(ValueError, "still owns"):
                hev.verify_cleanup(output, identity, variants)
            with self.assertRaisesRegex(ValueError, "contradictory"):
                hev.save(receipt, dict(proof, state="not_started", workerExit=None, workerRecord=None))
                hev.save(status, {"identity": identity, "outcome": "preparation_error"})
                hev.save(receipt, dict(hev.load(receipt), outcome="preparation_error"))
                hev.verify_cleanup(output, identity, variants)

    def test_partial_tun_release_requires_cleanup_of_each_started_trial(self):
        for fault in ("before", "after-fd", "after-interface", "after-route", "close-error", "unsafe"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temporary, ExitStack() as mock:
                directory = Path(temporary)
                identity = {"experimentId": "attempt", "checkpointAttempt": "a" * 32}
                acquired, closed = [], []
                calls = []

                def close(fd):
                    os.close(fd)
                    closed.append(fd)
                    if len(calls) == 3 and fault == "close-error":
                        raise OSError("injected close error")

                def open_fake(_parent, lifetime, family, *, ownership, **_):
                    calls.append(family)
                    failing = len(calls) == 3
                    if failing and fault == "before":
                        raise ValueError("before acquisition")
                    fd, writer = os.pipe()
                    acquired.append(fd)
                    os.close(writer)
                    lifetime.callback(close, fd)
                    ownership["fd"] = fd
                    if failing and fault == "after-fd":
                        raise OSError("unable to create the interface")
                    ownership["interfaceCreated"] = True
                    if failing:
                        if fault == "unsafe":
                            raise hev.IsolationError("unsafe namespace")
                        if fault != "close-error":
                            raise ValueError("preparation rejected")
                    return fd

                resource = SimpleNamespace(RLIMIT_FSIZE=1, setrlimit=lambda *_: None)
                mock.enter_context(patch.dict(sys.modules, {"resource": resource}))
                for name, value in (("isolated", None), ("ip", b""), ("direct_control", {}), ("trial", ({}, {}))):
                    mock.enter_context(patch.object(hev, name, return_value=value))
                mock.enter_context(patch.object(hev, "open_tun", side_effect=open_fake))
                mock.enter_context(patch.object(hev.os, "getpid", return_value=1))
                mock.enter_context(patch.object(hev.os, "listdir", return_value=[1, 2, 3, 4]))
                mock.enter_context(patch.object(hev.socket, "if_nameindex", return_value=[(1, "lo")]))
                mock.enter_context(patch.object(Path, "iterdir", return_value=iter(())))
                mock.enter_context(redirect_stderr(io.StringIO()))
                if fault in ("close-error", "unsafe"):
                    with self.assertRaises((OSError, hev.IsolationError)):
                        hev.worker(directory, "parent", directory, hev.VARIANTS, identity)
                    self.assertFalse((directory / "worker-cleanup.json").exists())
                else:
                    self.assertEqual(hev.worker(directory, "parent", directory, hev.VARIANTS, identity), 2)
                    self.assertEqual(hev.verify_worker_cleanup(directory, identity, hev.VARIANTS), 2)
                    path = directory / "worker-cleanup.json"
                    facts = hev.load(path)
                    rows = facts["released"]
                    self.assertEqual([row["outcome"] for row in rows], ["passed", "passed", "preparation_error"])
                    self.assertEqual(rows[-1]["tunFdClosed"], fault != "before")
                    self.assertEqual(rows[-1]["interfaceCreated"], fault in ("after-interface", "after-route"))
                    self.assertEqual(len(rows), len(calls))
                    status = directory / "status.json"
                    receipt = directory / "owner-cleanup.json"
                    hev.save(status, {"identity": identity, "outcome": "preparation_error"})
                    hev.save(receipt, {"identity": identity, "outcome": "preparation_error", "state": "released",
                                       "workerExit": 2, "workerRecord": hev.identity_file(path)})
                    hev.verify_cleanup(directory, identity, hev.VARIANTS)
                    hev.save(path, {**facts, "released": rows[:-1]})
                    with self.assertRaisesRegex(ValueError, "incomplete"):
                        hev.verify_worker_cleanup(directory, identity, hev.VARIANTS)
                self.assertEqual(acquired, closed)

    def test_go_driver_cli_and_early_exit_are_distinct_from_live_timeout(self):
        for family in hev.FAMILIES:
            argv, inherited = hev.driver_command("go", Path("driver"), 7, 8, 12345, None, family)
            self.assertEqual(argv, ["driver", "--device", "fd://7", "--proxy", "socks5://127.0.0.1:12345",
                                    "--mtu", "1280", "--loglevel", "warn"])
            self.assertEqual(inherited, (7,))
        child = Mock()
        child.wait.return_value = child.poll.return_value = 2
        with self.assertRaisesRegex(hev.DriverExited, "exit 2"):
            hev.driver_ready(child, wait=True)
        child.poll.return_value = None
        child.wait.side_effect = hev.subprocess.TimeoutExpired("driver", .25)
        self.assertIsNone(hev.driver_ready(child, wait=True))
        with hev.subprocess.Popen([sys.executable, "-c", "raise SystemExit(2)"]) as real:
            real.wait(timeout=5)
            with self.assertRaisesRegex(hev.DriverExited, "exit 2"):
                hev.driver_ready(real)
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            first = hev.subprocess.CompletedProcess(argv, 0, b"pinned version", b"")
            old = hev.subprocess.CompletedProcess(argv, 2, b"", b"unknown shorthand flag: 'm' in -mtu")
            with patch.object(hev.subprocess, "run", side_effect=[first, old]) as command:
                hev.go_cli_control(argv, inherited, output, "go")
            self.assertEqual(command.call_args_list[0].args[0], [*argv, "--version"])
            self.assertIn("-mtu", command.call_args_list[1].args[0])
            self.assertEqual(hev.load(output / "go-cli-legacy.json")["exitCode"], 2)

    def test_rust_diagnostics_separate_protocols_and_record_payload_mismatch(self):
        self.assertEqual(hev.profile_vectors("tcp", False, 16, dns=True), ())
        udp, = hev.profile_vectors("udp", False, 16, dns=True)
        dns, = hev.profile_vectors("dns", False, 16, dns=True)
        self.assertEqual((udp[0], len(udp[1]), dns), (hev.PORT, 1, (hev.DNS_PORT, hev.DNS_VECTORS)))
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "trace.jsonl"
            with self.assertRaises(hev.native.PayloadMismatch) as mismatch:
                hev.native.verify_payload(b"incorrect payload", b"expected payload")
            hev.trace_event(path, "udp-receive", error=mismatch.exception, flow=0, index=2, direction="client")
            data = hev.load(path)
            self.assertEqual(data["payload"]["actual"]["bytes"], 17)
            self.assertEqual(data["payload"]["expected"]["bytes"], 16)
            self.assertNotIn("incorrect payload", path.read_text())

    def test_shared_open_tun_uses_exact_ipv4_and_ipv6_route_setup(self):
        for family in hev.FAMILIES:
            for stage in ("success", "open", "ioctl", "address", "isolation"):
                with self.subTest(family=family, stage=stage), ExitStack() as mock:
                    info = {"fd": None, "interfaceCreated": False}
                    flag = "-6" if family == socket.AF_INET6 else "-4"
                    addr, target, prefix = (("2001:db8::1", "2001:db8::2", 128) if flag == "-6" else
                                            ("192.0.2.1", "192.0.2.2", 32))
                    expected = [
                        ("link", "set", "dev", hev.DEVICE, "addrgenmode", "none"),
                        (flag, "address", "add", f"{addr}/{prefix}", "dev", hev.DEVICE,
                         *(("nodad", "noprefixroute") if flag == "-6" else ())),
                        ("link", "set", "dev", hev.DEVICE, "mtu", str(hev.MTU), "up"),
                        (flag, "route", "add", f"{target}/{prefix}", "dev", hev.DEVICE, "src", addr),
                    ]
                    read, write = os.pipe()
                    os.close(write)
                    if stage == "open":
                        os.close(read)

                    def ip(*args):
                        if stage == "address" and args == expected[1]:
                            raise OSError("address")
                    ioctl = Mock(side_effect=OSError("ioctl") if stage == "ioctl" else None)
                    mock.enter_context(patch.dict(sys.modules, {"fcntl": SimpleNamespace(ioctl=ioctl)}))
                    commands = mock.enter_context(patch.object(hev, "ip", side_effect=ip))
                    isolation = mock.enter_context(patch.object(hev, "isolated",
                        side_effect=[None, ValueError("routes")] if stage == "isolation" else None))
                    mock.enter_context(patch.object(hev.os, "O_CLOEXEC", 0, create=True))
                    mock.enter_context(patch.object(hev.os, "open", return_value=read,
                                                  side_effect=OSError("open") if stage == "open" else None))
                    with nullcontext() if stage == "success" else self.assertRaises((OSError, ValueError)):
                        with ExitStack() as lifetime:
                            self.assertEqual(hev.open_tun("parent", lifetime, family, ownership=info), read)
                            os.fstat(read)
                    with self.assertRaises(OSError):
                        os.fstat(read)
                    count = {"open": 0, "ioctl": 0, "address": 2, "success": 4, "isolation": 4}[stage]
                    self.assertEqual([call.args for call in commands.call_args_list], expected[:count])
                    self.assertEqual(info, {"fd": None if stage == "open" else read,
                                            "interfaceCreated": stage not in ("open", "ioctl")})
                    if count == 4:
                        self.assertEqual(isolation.call_args.kwargs, {"family": family})

    def test_route_diagnostics_keep_failed_command_and_both_address_families(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "routes.json"
            observation = {"trial": {"candidate": "upstream", "family": "IPv6"}}
            failed = ("-6", "route", "add", "2001:db8::2/128", "dev", hev.DEVICE)

            def command(argv, **_):
                status = 1 if tuple(argv[1:]) == failed else 0
                return hev.subprocess.CompletedProcess(argv, status, "[]", "route failed" if status else "")

            with patch.object(hev, "ns_identity", return_value="verified fixture"), \
                 patch.object(hev.subprocess, "run", side_effect=command):
                with self.assertRaises(hev.subprocess.CalledProcessError):
                    hev.route_snapshot(path, observation, "route", command=failed)
                hev.released_tun_snapshot(path)
            stages = hev.load(path)["routeStages"]
            self.assertEqual([row["stage"] for row in stages], ["route", "after-release"])
            self.assertEqual(stages[0]["commands"][0]["stderr"], "route failed")
            commands = [row["command"] for row in stages[0]["commands"]]
            for flag in ("-4", "-6"):
                self.assertIn(["ip", "-j", flag, "route", "show", "table", "all"], commands)
                self.assertIn(["ip", "-j", flag, "address", "show"], commands)
                self.assertIn(["ip", "-j", flag, "rule", "show"], commands)

    def test_sustained_direct_series_requires_all_flows_bytes_and_timings(self):
        for family in hev.FAMILIES:
            with self.subTest(family=family):
                record = hev.direct_series(family)
                upstream, client = record["upstream"], record["downstream"]
                self.assertEqual(len(client["flows"]), 4)
                self.assertTrue(all(len(item["exchangeNs"]) == 16 for item in client["flows"].values()))
                with self.assertRaisesRegex(ValueError, "incorrect sustained TCP evidence"):
                    hev.verify_series({}, client)
                client["flows"]["0"]["sha256"] = client["flows"]["1"]["sha256"]
                with self.assertRaisesRegex(ValueError, "timing or payload"):
                    hev.verify_series(upstream, client)

    def test_mixed_socks_requires_tcp_progress_and_rejects_idle_open_flows(self):
        real_connect = socket.create_connection
        from itertools import product
        for family, idle in product(hev.FAMILIES, (False, True)):
            name, _, target, *_ = hev.FAMILIES[family]
            with self.subTest(family=name, idle=idle), socket.socket() as listener, ExitStack() as lifetime, \
                    ThreadPoolExecutor(max_workers=2) as pool:
                listener.bind(("127.0.0.1", 0))
                listener.listen(hev.SERIES_FLOWS)
                listener.settimeout(4)
                address = listener.getsockname()
                timing = {"tcp": {}, "udp": []}
                fixture = pool.submit(hev.serve, listener, lifetime, family, probe=False, series=True, timing=timing)
                with real_connect(address, timeout=4) as tcp:
                    request(tcp, 1, target, hev.PORT)
                    up, down = hev.native.TCP_PAYLOADS
                    hev.native.write_then_close(tcp, up)
                    hev.native.drain_stream(tcp, down)

                active, release = Event(), Event()

                def dial(destination, timeout):
                    self.assertEqual(destination, (target, hev.PORT))
                    tcp = real_connect(address, timeout=timeout)
                    try:
                        request(tcp, 1, target, hev.PORT)
                    except BaseException:
                        tcp.close()
                        raise
                    return tcp

                def observe():
                    active.set()
                    if not release.wait(4):
                        raise TimeoutError("no mixed UDP observation")

                start = hev.time.monotonic_ns()
                spans = []
                operations = {}
                with patch.object(socket, "create_connection", side_effect=dial):
                    concurrent_tcp = pool.submit(
                        hev.series_client, (target, hev.PORT), observe=observe, operations=operations,
                    )
                    try:
                        self.assertTrue(active.wait(4))
                        with real_connect(address, timeout=4) as ctrl, socket.socket(type=socket.SOCK_DGRAM) as udp:
                            udp.settimeout(4)
                            udp.connect(("127.0.0.1", request(ctrl, 3, "0.0.0.0", 0)))
                            for index, (query, expected) in enumerate(hev.udp_vectors(True) if idle else hev.paced_udp()):
                                sent = hev.time.monotonic_ns()
                                udp.send(hev.udp_header(family) + query)
                                actual = hev.parse_fixture_packet(udp.recv(65535), family)
                                self.assertEqual(actual, expected)
                                spans.append([sent, hev.time.monotonic_ns()])
                                if index == 0:
                                    self.assertFalse(concurrent_tcp.done())
                                    if not idle:
                                        release.set()
                            release.set()
                            try:
                                client = hev.wait_for_mixed_client(concurrent_tcp)
                            except hev.MixedCompletionWaitExpired as error:
                                fixture_counts = {flow: len(samples) for flow, samples in timing["tcp"].copy().items()}
                                error.add_note(
                                    f"TCP operations: {dict(operations)}, fixture counts: {fixture_counts}, "
                                    f"verified UDP replies: {len(spans)}"
                                )
                                raise
                    finally:
                        release.set()
                _, upstream, packets = hev.finish_udp(fixture, ())
                mix = hev.mixed_evidence(timing, spans, [start, hev.time.monotonic_ns()])
                self.assertEqual(len(packets), len(hev.udp_vectors(True)))
                if idle:
                    with self.assertRaisesRegex(ValueError, "no interleaved useful"):
                        hev.verify_mixed(upstream, client, mix)
                else:
                    hev.verify_mixed(upstream, client, mix)
                print(f"{name}: 4 TCP flows, {len(packets)} datagrams, idle={idle}", flush=True)

    def test_mixed_direct_baseline_requires_complete_consistent_timestamps(self):
        for family in hev.FAMILIES:
            with self.subTest(family=family):
                result = hev.direct_series(family, mixed=True)
                server, client, evidence = result["upstream"], result["downstream"], result["mixed"]
                hev.verify_mixed(server, client, evidence)
                name = hev.FAMILIES[family][0]
                self.assertEqual(result["datagrams"], hev.expected_results(series=True)[name + "-udp"])
                incomplete = {**evidence, "fixtureUdpNs": evidence["fixtureUdpNs"][:-1]}
                with self.assertRaisesRegex(ValueError, "incomplete") as rejected:
                    hev.verify_mixed(server, client, incomplete)
                self.assertEqual(rejected.exception.evidence, {
                    "field": "fixtureUdpNs", "observedCount": len(incomplete["fixtureUdpNs"]),
                    "expectedCount": len(evidence["fixtureUdpNs"]), "observedType": "list",
                })
                wrong_flow = {**evidence["fixtureTcpNs"], "0": evidence["fixtureTcpNs"]["0"][::-1]}
                with self.assertRaisesRegex(ValueError, "inconsistent") as rejected:
                    hev.verify_mixed(server, client, {**evidence, "fixtureTcpNs": wrong_flow})
                self.assertEqual(rejected.exception.evidence["field"], "fixtureTcpNs.0")
                self.assertEqual(rejected.exception.evidence["index"], 1)
                markers = [mark + 1 for _, mark in evidence["clientUdpNs"]]
                with self.assertRaisesRegex(ValueError, "contradictory") as rejected:
                    hev.verify_mixed(server, client, {**evidence, "fixtureUdpNs": markers})
                self.assertEqual(rejected.exception.evidence["index"], 0)
                self.assertGreater(rejected.exception.evidence["fixtureNs"], rejected.exception.evidence["completeNs"])


    def test_direct_partial_result_and_timeout_survive_failed_diagnostic_write_and_export(self):
        from evidence_export import export_member, verify_export

        identity = {"experimentId": "synthetic-direct", "checkpointAttempt": "a" * 32}
        completed = {"observation": "first family completed"}
        for fail_diagnostic in (False, True):
            with self.subTest(fail_diagnostic=fail_diagnostic), tempfile.TemporaryDirectory() as work:
                output = Path(work)
                log = io.StringIO()

                def series(family, *, progress, **_):
                    if family == socket.AF_INET:
                        return completed
                    progress.update(operation="udp-exchanges", lastCompleted="tcp-barrier",
                                    progress={"expectedUdpCount": 768, "clientUdpVerified": 7})
                    raise TimeoutError()

                save_json = hev.save

                def save(path, data):
                    if fail_diagnostic and path.name == "direct-series-IPv6-status.json" and data["outcome"] == "failed":
                        raise OSError("synthetic diagnostic write failed")
                    save_json(path, data)

                with (patch.object(hev, "direct_control", return_value={}),
                      patch.object(hev, "direct_series", side_effect=series),
                      patch.object(hev, "save", side_effect=save), redirect_stdout(log), redirect_stderr(log)):
                    if fail_diagnostic:
                        with self.assertRaises(TimeoutError):
                            hev.direct_controls(output, identity, series=True, steps=hev.LONG_STEPS)
                    else:
                        failure = hev.direct_controls(output, identity, series=True, steps=hev.LONG_STEPS)
                        self.assertEqual(failure, output / "direct-series-IPv6-status.json")
                self.assertEqual(hev.load(output / "direct-series.json"), {"IPv4": completed})
                self.assertFalse((output / "worker-cleanup.json").exists())
                record = json.loads(next(line for line in log.getvalue().splitlines() if line.startswith("{")))
                self.assertEqual(record["identity"], identity)
                self.assertEqual(record["operation"], "udp-exchanges")
                self.assertEqual(record["lastCompleted"], "tcp-barrier")
                self.assertEqual(record["problem"], "TimeoutError")
                self.assertEqual(record["detail"], "deadline expired at udp-exchanges")
                self.assertEqual(record["progress"]["clientUdpVerified"], 7)
                self.assertEqual(record.get("diagnosticProblem"), "OSError" if fail_diagnostic else None)
                status = hev.load(output / "direct-series-IPv6-status.json")
                self.assertEqual(status["outcome"], "running" if fail_diagnostic else "failed")
                evidence = {"isolated-worker.log": log.getvalue().encode(),
                            "direct-series.json": (output / "direct-series.json").read_bytes(),
                            "direct-series-IPv6-status.json": (output / "direct-series-IPv6-status.json").read_bytes()}
                rows = [export_member(name, content, (), origin=name, revision="a" * 40)[0]
                        for name, content in evidence.items()]
                for partial in (False, True):
                    archive = output / f"export-{partial}.zip"
                    with zipfile.ZipFile(archive, "w") as zipped:
                        for name, content in evidence.items():
                            if not (partial and name == "isolated-worker.log"):
                                zipped.writestr(name, content)
                        zipped.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": rows}))
                    if partial:
                        with self.assertRaises(ValueError):
                            verify_export(archive)
                    else:
                        verify_export(archive)
                        with zipfile.ZipFile(archive) as zipped:
                            self.assertEqual(zipped.read("isolated-worker.log"), evidence["isolated-worker.log"])

    def test_worker_seals_direct_failure_only_after_resource_release(self):
        baseline = {"fdCount": 4, "threadCount": 1, "childCount": 0}
        cases = ("short", "series", "fds", "thread", "child", "isolation", "cancelled", "lost-status")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work, ExitStack() as mock:
                output = Path(work)
                identity = {"experimentId": case, "checkpointAttempt": "a" * 32}
                family4 = hev.FAMILIES[socket.AF_INET][0]
                use_series = case != "short"

                def short(family, **_):
                    if not use_series:
                        raise TimeoutError()
                    name = hev.FAMILIES[family][0]
                    return {f"{name}-{p}": [] for p in ("tcp", "udp", "dns")}

                def series(family, **_):
                    if family == socket.AF_INET:
                        return {"observed": True}
                    if case == "cancelled":
                        raise KeyboardInterrupt()
                    raise TimeoutError()

                def save(path, data):
                    if case == "lost-status" and data.get("outcome") == "failed":
                        raise OSError("synthetic write failure")
                    real_save(path, data)

                real_save = hev.save
                changes = {"fds": {"fdCount": 5}, "thread": {"threadCount": 2}, "child": {"childCount": 1}}
                after = {**baseline, **changes.get(case, {})}

                def listdir(path):
                    field = {"fd": "fdCount", "task": "threadCount"}[Path(path).name]
                    return list(range((baseline if isolation.call_count < 4 else after)[field]))

                def iterdir(path):
                    if path == Path("/proc"):
                        return iter(Path(str(i + 2)) for i in range(
                            (baseline if isolation.call_count < 4 else after)["childCount"]))
                    return real_iterdir(path)

                real_iterdir = Path.iterdir
                resource = SimpleNamespace(RLIMIT_FSIZE=1, setrlimit=lambda *_: None)
                mock.enter_context(patch.dict(sys.modules, {"resource": resource}))
                mock.enter_context(patch.object(hev.os, "getpid", return_value=1))
                mock.enter_context(patch.object(hev, "ip"))
                isolation = mock.enter_context(patch.object(hev, "isolated", side_effect=[
                    None, None, None, hev.IsolationError("synthetic isolation loss") if case == "isolation" else None]))
                mock.enter_context(patch.object(hev.os, "listdir", side_effect=listdir))
                mock.enter_context(patch.object(Path, "iterdir", iterdir))
                mock.enter_context(patch.object(hev, "direct_control", side_effect=short))
                mock.enter_context(patch.object(hev, "direct_series", side_effect=series))
                mock.enter_context(patch.object(hev, "save", side_effect=save))
                acquire = mock.enter_context(patch.object(hev, "open_tun", side_effect=AssertionError))
                mock.enter_context(redirect_stdout(io.StringIO()))
                mock.enter_context(redirect_stderr(io.StringIO()))

                def run():
                    return hev.worker(output, "parent", output, hev.VARIANTS, identity,
                                      series=use_series, steps=hev.LONG_STEPS if use_series else hev.SERIES_STEPS)

                primary = output / "worker-cleanup.json"
                if case not in {"short", "series"}:
                    with self.assertRaises((ValueError, KeyboardInterrupt, TimeoutError)):
                        run()
                    self.assertFalse(primary.exists())
                else:
                    self.assertEqual(run(), 3)
                    proof = hev.load(primary)
                    self.assertEqual(proof["released"], [])
                    failure = output / proof["directFailure"]["status"]
                    self.assertEqual(hev.load(failure)["problem"], "TimeoutError")
                    if use_series:
                        self.assertEqual(hev.load(output / "direct-series.json"), {family4: {"observed": True}})
                    status = output / "status.json"
                    receipt = output / "owner-cleanup.json"
                    hev.save(status, {"identity": identity, "outcome": "failed"})

                    def check():
                        hev.save(receipt, {"identity": identity, "outcome": "failed", "state": "released",
                                           "workerExit": 3, "workerRecord": hev.identity_file(primary)})
                        hev.verify_cleanup(output, identity, hev.VARIANTS, series=use_series)

                    check()
                    with self.assertRaises(ValueError):
                        hev.verify_cleanup(output, identity, hev.VARIANTS, series=use_series, direct=False)
                    hev.save(primary, {k: v for k, v in proof.items() if k != "directFailure"})
                    with self.assertRaises(ValueError):
                        check()
                    hev.save(primary, proof)
                    facts = hev.load(failure)
                    hev.save(failure, {**facts, "outcome": "passed"})
                    with self.assertRaises(ValueError):
                        check()
                    hev.save(failure, facts)
                    label = hev.trial_labels(hev.VARIANTS)[0][2]
                    hev.save(output / f"{label}-status.json", {"outcome": "running"})
                    with self.assertRaisesRegex(ValueError, "omits an attempted trial"):
                        check()
                    (output / f"{label}-status.json").unlink()
                    failure.unlink()
                    with self.assertRaises(FileNotFoundError):
                        check()
                acquire.assert_not_called()

    def test_direct_tcp_progress_distinguishes_requests_and_completed_flows(self):
        class Stream:
            def __init__(self, blocks, *, shutdown_error=False):
                self.blocks = iter(blocks)
                self.shutdown_error = shutdown_error

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def settimeout(self, _):
                pass

            def recv(self, _):
                return next(self.blocks)

            def sendall(self, _):
                pass

            def shutdown(self, _):
                if self.shutdown_error:
                    raise OSError("synthetic shutdown error")

        # Feed fixture events to the real series server in the outer fixture's thread.
        # The listener and client operations are synthetic and never open sockets.
        def fixture(_listener, *, timing, completed=None, **_):
            options = {"completed": completed} if completed is not None else {}
            corrupt = bytes(len(hev.series_frame(1, 0)))
            streams = [(Stream([b"\x00", b""]), ValueError),
                       (Stream([b"\x01", corrupt]), ValueError),
                       (Stream([b"\x02", hev.series_frame(2, 0), b""], shutdown_error=True), OSError),
                       (Stream([b"\x03", hev.series_frame(3, 0), b""]), None)]
            for stream, error in streams:
                if error is None:
                    hev.series_server(stream, timing=timing, steps=1, **options)
                else:
                    with self.assertRaises(error):
                        hev.series_server(stream, timing=timing, steps=1, **options)
            raise TimeoutError()

        listener = Mock()
        listener.getsockname.return_value = ("synthetic", 0)
        context = Mock()
        context.__enter__ = Mock(return_value=listener)
        context.__exit__ = Mock(return_value=False)
        progress = {}
        with (patch.object(hev.socket, "socket", return_value=context),
              patch.object(hev, "series_accept", side_effect=fixture),
              patch.object(hev, "series_client", side_effect=lambda _, observe, **kw: observe()),
              patch.object(hev, "paced_udp", return_value=()),
              patch.object(hev.native, "pair", return_value=nullcontext((None, None))),
              patch.object(hev.native, "require_udp_quiet")):
            with self.assertRaises(TimeoutError):
                hev.direct_series(socket.AF_INET, mixed=True, steps=1, progress=progress)
        self.assertEqual(progress["progress"]["fixtureTcpFlowsCompleted"], 1)
        self.assertEqual(progress["progress"], {
            "fixtureTcpFlowsRegistered": 4, "fixtureTcpRequestsVerified": {"0": 0, "1": 0, "2": 1, "3": 1},
            "fixtureTcpFlowsCompleted": 1, "fixtureTcpCompletedFlowIds": ["3"],
            "expectedTcpFlows": 4, "expectedTcpRequestsPerFlow": 1,
            "fixtureUdpReceived": 0, "clientUdpVerified": 0, "expectedUdpCount": len(hev.HEV_UDP_VECTORS),
        })
    def test_empty_reply_probe_distinguishes_delivery_from_known_drop(self):
        for forwarded in (True, False):
            with self.subTest(forwarded=forwarded), hev.native.pair(socket.AF_INET, "udp") as (front, back):
                if forwarded:
                    back.send(b"")
                back.send(hev.PROBE_BOUNDARY)
                self.assertEqual(hev.probe_empty_reply(front)["forwarded"], forwarded)
                self.assertEqual(back.recv(65535), hev.PROBE_REQUEST)

    def test_rejects_wrong_target_and_fragmented_datagram(self):
        left, right = socket.socketpair()
        with left, right:
            left.sendall(b"\x05\x01\x00\x05\x01\x00\x01" + socket.inet_aton("192.0.2.3")
                         + hev.PORT.to_bytes(2, "big"))
            with self.assertRaisesRegex(ValueError, "outside the closed fixture"):
                hev.handshake(right, 1, 0)
        fragmented = b"\x00\x00\x01" + hev.udp_header()[3:]
        with self.assertRaisesRegex(ValueError, "unexpected SOCKS UDP header"):
            hev.parse_fixture_packet(fragmented)

    def test_verifier_rechecks_both_trials_and_their_primary_logs(self):
        identity = {"commit": "a" * 40, "experimentId": "b" * 32}
        direct = hev.expected_results()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            hev.save(output / "status.json", {"identity": identity, "outcome": "passed", "problem": None})
            hev.save(output / "direct.json", direct)
            for leaf in hev.PROVENANCE_LOGS:
                (output / leaf).write_bytes(b"build inputs checked")
            prepare = hev.load_script("prepare_hev", hev.ROOT / "scripts/prepare-hev.py")
            pins = {name: {"commit": revision, "tree": hev.HEV_TREES[name],
                           "license": {"sha256": "a" * 64}}
                    for name, revision in prepare.COMPONENTS.values()}
            upstream = output / "hev-inputs.json"
            sources = {"components": pins, "logs": {leaf: hev.identity_file(output / leaf)
                                                    for leaf in hev.PROVENANCE_LOGS}}
            hev.save(upstream, sources)
            binaries = {}
            for label in hev.VARIANTS:
                make = output / f"{label}-make.log"
                link = output / f"{label}-link.log"
                make.write_bytes(b"make")
                link.write_bytes(b"link")
                binaries[label] = model_elf(output / f"{label}-driver")
                hev.save(output / f"{label}-build.json",
                         {"make": hev.identity_file(make), "link": hev.identity_file(link),
                          "binary": binaries[label]})
            for candidate, family, label in hev.trial_labels(hev.VARIANTS):
                driver = output / f"{label}-driver.log"
                driver.write_text("stopObserved=1 externalFdRetained=1 diagnostics=0 maxRssKiB=128\n", encoding="ascii")
                trial = hev.binding(identity, candidate, family, label)
                lifecycle = output / f"{label}-lifecycle.json"
                hev.save(lifecycle, {"trial": trial, "binary": binaries[candidate], "exitCode": 0,
                                     "stop": {"method": "pipe", "bytesWritten": 1}, "externalFdRetained": True,
                                     "runningSample": {"fds": 2, "threads": 2, "rssKiB": 32},
                                     "udpQueuesChecked": 4, "driverLog": hev.identity_file(driver),
                                     "cleanup": {"interfaces": ["lo"], "tunFdClosed": True,
                                                 "fdsBefore": 4, "fdsAfter": 4}})
                family_vectors = {key: value for key, value in direct.items() if key.startswith(trial["family"])}
                hev.save(output / f"{label}.json", {**family_vectors, **hev.driver_facts(driver), "tunRemoved": True,
                          "trial": trial, "lifecycle": hev.identity_file(lifecycle),
                          "driverLog": hev.identity_file(driver),
                          "exitCode": 0, "wallNs": 1, "runningSample": {"fds": 2, "threads": 2, "rssKiB": 32},
                          "zeroLengthUdpReply": {"forwarded": False,
                              "boundary": hev.native.verify_payload(hev.PROBE_BOUNDARY, hev.PROBE_BOUNDARY)}})
            hev.verify_trials(output, identity=identity)
            upstream.unlink()
            with self.assertRaises(FileNotFoundError):
                hev.verify_trials(output, identity=identity)
            hev.save(upstream, sources)
            result_file = output / "adapted-IPv4-2.json"
            result = hev.load(result_file)
            result["IPv4-udp"].append(result["IPv4-udp"][-1])
            hev.save(result_file, result)
            with self.assertRaisesRegex(ValueError, "datagram count"):
                hev.verify_trials(output, identity=identity)
            result["IPv4-udp"].pop()
            hev.save(result_file, result)
            (output / "upstream-link.log").write_bytes(b"altered")
            with self.assertRaisesRegex(ValueError, "differs from logs"):
                hev.verify_trials(output, identity=identity)

    def test_candidate_replay_rejects_text_and_missing_primary_build_records(self):
        pin = hev.load(hev.HERE / "transport-upstream-pins.json")["go"]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            build = output / "candidate-build"
            build.mkdir()
            hev.save(build / "go-source.json", {"commit": pin["revision"], "tree": pin["tree"],
                                                "inputs": pin["inputs"]})
            binary = build / "tun2socks"
            binary.write_bytes(b"not an executable")
            binary.chmod(0o700)

            def write_status():
                facts = hev.identity_file(binary)
                hev.save(build / "status.json", {"candidate": "go", "outcome": "built", "problem": None,
                         "binary": binary.name, "binarySize": facts["size"], "binarySha256": facts["sha256"]})

            write_status()
            with self.assertRaisesRegex(ValueError, "ELF"):
                hev.verify_trials(output, ("go",), identity={})
            model_elf(binary)
            write_status()
            with self.assertRaisesRegex(ValueError, "approved Stop variant"):
                hev.verify_trials(output, ("go",), identity={})
            expected = hev.identity_file(binary)
            with patch.object(hev, "identity_file", return_value=expected) as actual:
                self.assertEqual(hev.executed_binary(123, expected), expected)
                self.assertEqual(actual.call_args.args[0], Path("/proc/123/exe"))
            with patch.object(hev, "identity_file", return_value={**expected, "sha256": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "executed candidate"):
                    hev.executed_binary(123, expected)

    def test_ipv6_target_and_dns_vector_through_closed_socks_fixture(self):
        family = socket.AF_INET6
        with socket.socket() as listener, ExitStack() as fixture, ThreadPoolExecutor(max_workers=1) as pool:
            listener.settimeout(2)
            listener.bind(("127.0.0.1", 0))
            listener.listen(3)
            observations = []
            future = pool.submit(hev.serve, listener, fixture, family, dns=True, probe=False, dns_events=observations)
            with socket.create_connection(listener.getsockname(), timeout=2) as tcp:
                request(tcp, 1, "2001:db8::2", hev.PORT)
                up, down = hev.native.TCP_PAYLOADS
                hev.native.write_then_close(tcp, up)
                reply = hev.native.drain_stream(tcp, down)
            results = {}
            for port, vectors in ((hev.PORT, hev.HEV_UDP_VECTORS), (hev.DNS_PORT, hev.DNS_VECTORS)):
                with socket.create_connection(listener.getsockname(), timeout=2) as ctrl, \
                        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                    udp.settimeout(2)
                    udp.connect(("127.0.0.1", request(ctrl, 3, "0.0.0.0", 0)))
                    results[port] = []
                    for up, down in vectors:
                        udp.send(hev.udp_header(family, port) + up)
                        got = hev.parse_fixture_packet(udp.recv(65535), family, port)
                        results[port].append(hev.native.verify_payload(got, down))
            upstream, datagrams, dns = hev.finish_udp(future, ())
        self.assertEqual([entry["event"] for entry in observations],
                         ["fixture-awaiting-association", "fixture-association-accepted",
                          "fixture-association-ready", "fixture-request-read", "fixture-reply-submitted"])
        self.assertEqual(observations[-1]["size"], len(hev.DNS_VECTORS[0][1]))
        direct = hev.direct_control(family, dns=True)
        self.assertEqual([upstream, reply], direct["IPv6-tcp"])
        for port, protocol, data in ((hev.PORT, "udp", datagrams), (hev.DNS_PORT, "dns", dns)):
            self.assertEqual([item for pair in zip(data, results[port], strict=True) for item in pair],
                             direct[f"IPv6-{protocol}"])

    def test_dns_failure_observations_distinguish_missing_and_wrong_request(self):
        for packet in (None, b"wrong synthetic datagram"):
            with self.subTest(packet_present=packet is not None), socket.socket() as listener, \
                    ExitStack() as fixture, ThreadPoolExecutor(max_workers=1) as pool:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                listener.settimeout(2)
                events = []
                expected, response = hev.DNS_VECTORS[0]
                future = pool.submit(hev.serve, listener, fixture, socket.AF_INET, dns=True,
                                     probe=False, diagnostic="dns", dns_events=events)
                with socket.create_connection(listener.getsockname(), timeout=2) as control, \
                        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                    relay_port = request(control, 3, "0.0.0.0", 0)
                    self.assertGreater(relay_port, 0)
                    if packet is not None:
                        client.sendto(hev.udp_header(socket.AF_INET, hev.DNS_PORT) + packet,
                                      ("127.0.0.1", relay_port))
                        with self.assertRaises(hev.native.PayloadMismatch):
                            future.result(timeout=3)
                names = [entry["event"] for entry in events]
                self.assertEqual(names[:3], ["fixture-awaiting-association", "fixture-association-accepted",
                                            "fixture-association-ready"])
                self.assertNotIn("fixture-reply-submitted", names)
                if packet is not None:
                    self.assertEqual(names[3:], ["fixture-request-read"])
                    self.assertEqual(events[-1]["size"], len(packet))
                    self.assertEqual(events[-1]["sha256"], hev.hashlib.sha256(packet).hexdigest())
                    self.assertNotIn(packet.decode(), json.dumps(events))
                else:
                    # Complete the synthetic fixture thread without weakening its error result.
                    fixture.close()
                    with self.assertRaises(OSError):
                        future.result(timeout=hev.TIMEOUT + 2)
                    self.assertEqual([entry["event"] for entry in events], names)
        self.assertEqual(hev.failure_detail(TimeoutError(), "dns"), "deadline expired at dns")
        with self.assertRaisesRegex(ValueError, "expected UDP datagram") as failure:
            hev.native.receive_datagram(Mock(recv=Mock(side_effect=TimeoutError())), response)
        self.assertEqual(hev.failure_detail(failure.exception, "dns"), "deadline expired at dns")
        events = []
        for _ in range(100):
            hev.dns_observe(events, "test", payload=expected)
        self.assertEqual(len(events), 3 + 4 * len(hev.DNS_VECTORS))

    def test_tcp_drain_timeout_retains_received_prefix_without_claiming_eof(self):
        for size in (0, 130472, len(hev.native.TCP_PAYLOADS[0])):
            with self.subTest(size=size):
                expected = hev.native.TCP_PAYLOADS[0]
                prefix = expected[:size]
                chunks = [prefix[start:start + 32768] for start in range(0, size, 32768)]
                peer = Mock(recv=Mock(side_effect=[*chunks, TimeoutError()]))
                with self.assertRaises(TimeoutError) as failure:
                    hev.native.drain_stream(peer, expected)
                evidence = failure.exception.evidence
                self.assertEqual(evidence["actual"], hev.native.verify_payload(prefix, prefix))
                self.assertEqual(evidence["tcpTerminal"], "unconfirmed")
                self.assertEqual(evidence["waitingFor"], "eof" if size == len(expected) else "payload")
                self.assertEqual(len(evidence["actual"]["sha256"]), 64)

    def test_deferred_rust_fixture_verifies_reply_before_client_half_close(self):
        upstream, downstream = hev.native.TCP_PAYLOADS
        for send_bytes in (upstream, upstream[:-1]):
            with (self.subTest(complete=send_bytes == upstream), tempfile.TemporaryDirectory() as work,
                  ExitStack() as lifetime, ThreadPoolExecutor(max_workers=1) as pool):
                listener = lifetime.enter_context(socket.socket())
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                listener.settimeout(hev.TIMEOUT)
                trace = Path(work) / "trace.jsonl"
                fixture = pool.submit(hev.serve, listener, lifetime, diagnostic="tcp-deferred-eof", trace=trace)
                with socket.create_connection(listener.getsockname(), timeout=hev.TIMEOUT) as client:
                    request(client, 1, hev.FAMILIES[socket.AF_INET][2], hev.PORT)
                    client.sendall(send_bytes)
                    if send_bytes == upstream:
                        response = hev.native.drain_stream(client, downstream, require_eof=False)
                        self.assertEqual(response, hev.native.verify_payload(downstream, downstream))
                        self.assertFalse(fixture.done())
                        client.shutdown(socket.SHUT_WR)
                        hev.native.drain_stream(client, b"")
                        ((observed,), associations) = fixture.result(timeout=hev.TIMEOUT)
                        self.assertEqual(observed, hev.native.verify_payload(upstream, upstream))
                        self.assertEqual(associations, ())
                        events = [json.loads(line) for line in trace.read_text().splitlines()]
                        self.assertEqual([row["tcpTerminal"] for row in events if "tcpTerminal" in row],
                                         ["unconfirmed", "eof"])
                    else:
                        client.shutdown(socket.SHUT_WR)
                        with self.assertRaises(hev.native.PayloadMismatch) as rejected:
                            fixture.result(timeout=hev.TIMEOUT)
                        self.assertEqual(rejected.exception.evidence["actual"]["bytes"], len(send_bytes))
                        self.assertEqual(rejected.exception.evidence["tcpTerminal"], "earlyEOF")

    def test_rust_server_first_requires_exact_data_and_eof_in_both_directions(self):
        expected_request = {"bytes": 130571, "sha256": "42b26946d2d5f7ba5a45c47742df22b27647dfbf3665275da16cde6cfd88ae4e"}
        reply = {"bytes": 97291, "sha256": "f7edccd07aaf4639502a6a220763be0952b40f8317982e1e7367b3d0d79fff96"}
        left, right = socket.socketpair()
        with (left, right, tempfile.TemporaryDirectory() as work,
              ExitStack() as lifetime, ThreadPoolExecutor(max_workers=1) as pool):
            trace = Path(work) / "trace.jsonl"
            for peer in (left, right):
                peer.settimeout(hev.TIMEOUT)
            listener = Mock()
            listener.accept.return_value = (left, None)
            fixture = pool.submit(hev.serve, listener, lifetime, diagnostic="tcp-server-first-eof", trace=trace)
            request(right, 1, hev.FAMILIES[socket.AF_INET][2], hev.PORT)
            self.assertEqual(hev.server_first_tcp(right, fixture=False, trace=trace), reply)
            self.assertEqual(fixture.result(timeout=hev.TIMEOUT), ((expected_request,), ()))
            events = [json.loads(line) for line in trace.read_text().splitlines()]
            confirmed = [row for row in events if row["stage"] == "tcp-read-eof-verified"]
            self.assertEqual([(row["side"], row["payload"], row["tcpTerminal"]) for row in confirmed],
                             [("client", reply, "eof"), ("fixture", expected_request, "eof")])
            self.assertLess(events.index(confirmed[0]), next(i for i, row in enumerate(events)
                                if row["side"] == "client" and row["stage"] == "tcp-send-and-half-close"))

        for fixture in (False, True):
            expected = hev.native.TCP_PAYLOADS[0 if fixture else 1]
            for terminal, tail in (("earlyEOF", [expected[:-1], b""]),
                                   ("mismatch", [bytes([expected[0] ^ 1]) + expected[1:]]),
                                   ("extraData", [expected, b"x"]),
                                   ("unconfirmed", [expected, TimeoutError()])):
                with self.subTest(fixture=fixture, terminal=terminal):
                    stream = Mock()
                    parts = iter(tail)
                    pending = b""

                    def recv(size):
                        nonlocal pending
                        if not pending:
                            pending = next(parts)
                            if isinstance(pending, BaseException):
                                raise pending
                        part, pending = pending[:size], pending[size:]
                        return part

                    stream.recv.side_effect = recv
                    with self.assertRaises((hev.native.PayloadMismatch, TimeoutError)) as error:
                        hev.server_first_tcp(stream, fixture=fixture, trace=None)
                    self.assertEqual(error.exception.evidence["tcpTerminal"], terminal)
                    self.assertEqual(stream.shutdown.call_count, int(fixture))

    def test_series_timeout_exposes_last_flow_operation(self):
        operations = {}
        gate = Event()
        first_frame = Event()
        release = Event()
        with socket.socket() as listener, ThreadPoolExecutor(max_workers=2) as pool:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(4)

            def fixture():
                with listener.accept()[0] as peer:
                    peer.settimeout(4)
                    self.assertEqual(hev.exact(peer, 1), b"\x00")
                    self.assertEqual(hev.exact(peer, len(hev.series_frame(0, 0))), hev.series_frame(0, 0))
                    peer.sendall(hev.series_frame(0, 0, reverse=True))
                    self.assertEqual(hev.exact(peer, len(hev.series_frame(0, 1))), hev.series_frame(0, 1))
                    first_frame.set()
                    self.assertTrue(release.wait(4))

            with patch.object(hev, "SERIES_FLOWS", 1):
                served = pool.submit(fixture)
                client = pool.submit(hev.series_client, listener.getsockname(), observe=gate.set,
                                     steps=2, operations=operations)
                try:
                    self.assertTrue(gate.wait(4))
                    self.assertTrue(first_frame.wait(4))
                    with self.assertRaises(TimeoutError):
                        client.result(timeout=0)
                    self.assertEqual(operations["0"]["operation"], "verify-reply")
                    self.assertEqual(operations["0"]["completedExchanges"], 1)
                finally:
                    release.set()
                served.result(timeout=4)
                with self.assertRaises(ValueError):
                    client.result(timeout=4)

    def test_fixture_future_distinguishes_join_operation_and_independent_timeout(self):
        active = hev.Future()
        self.assertTrue(active.set_running_or_notify_cancel())
        with patch.object(hev, "TIMEOUT", 0), self.assertRaises(hev.FixtureCompletionWaitExpired) as deadline:
            hev.finish_udp(active, ())
        expired = deadline.exception
        self.assertEqual(expired.evidence["timeoutSeconds"], 0)
        self.assertLessEqual(expired.evidence["startedAtNs"], expired.evidence["finishedAtNs"])
        self.assertTrue(active.running())
        self.assertEqual(hev.trial_failure_classification("fixture-future", 0, expired, None),
                         "fixture_completion_wait_timeout")
        active.set_result((["exchange"], ["association"]))
        with patch.object(hev.native, "require_udp_quiet") as quiet:
            self.assertEqual(hev.finish_udp(active, ("client",)), ["exchange"])
            quiet.assert_called_once_with("client", "association")

        fixture_error = TimeoutError("socket operation")
        finished = hev.Future()
        finished.set_exception(fixture_error)
        with self.assertRaises(TimeoutError) as failure:
            hev.finish_udp(finished, ())
        self.assertIs(failure.exception, fixture_error)
        # Completion is already observable even if the callback has yet to record it.
        for stage, exit_code in (("fixture-before-stop", None), ("fixture-future", 0)):
            cause = hev.fixture_failure_at(None, 1, finished, stage, failure.exception)
            self.assertIs(cause, fixture_error)
            self.assertEqual(hev.trial_failure_classification(stage, exit_code, failure.exception, cause),
                             "fixture_operation_timeout")
        for deadline_error in (hev.FixtureCompletionWaitExpired(0, 1), hev.MixedCompletionWaitExpired(0, 1)):
            self.assertIsNone(hev.fixture_failure_at((2, fixture_error), 3, finished, "fixture-future",
                                                     deadline_error))
            self.assertIs(hev.fixture_failure_at((1, fixture_error), 3, finished, "fixture-future",
                                                 deadline_error), fixture_error)
        unrelated = TimeoutError("independent read")
        self.assertIsNone(hev.fixture_failure_at((2, fixture_error), 1, finished, "tcp-read", unrelated))
        self.assertEqual(hev.trial_failure_classification("tcp-read", None, unrelated, None), "transport_timeout")
        self.assertEqual(hev.trial_failure_classification("tcp-read", 1, unrelated, fixture_error), "driver_exit")

    def test_mixed_future_wait_distinguishes_operation_timeout_from_join(self):
        expired = hev.Future()
        underlying = TimeoutError("socket read expired")
        expired.set_exception(underlying)
        with self.assertRaises(TimeoutError) as reported:
            hev.wait_for_mixed_client(expired)
        self.assertIs(reported.exception, underlying)

        active = hev.Future()
        self.assertTrue(active.set_running_or_notify_cancel())
        with patch.object(hev, "TIMEOUT", 0):
            with self.assertRaises(hev.MixedCompletionWaitExpired) as deadline:
                hev.wait_for_mixed_client(active)
        self.assertTrue(active.running())
        self.assertEqual(deadline.exception.evidence["timeoutSeconds"], 0)
        active.set_result({"observed": "completed-after-wait"})
        self.assertEqual(hev.wait_for_mixed_client(active), {"observed": "completed-after-wait"})

        late = hev.Future()

        def wait_until_ready(futures, timeout):
            self.assertEqual(futures, (late,))
            if timeout <= 4:
                return SimpleNamespace(not_done={late})
            late.set_result({"observed": "completed-within-fixture-budget"})
            return SimpleNamespace(not_done=set())

        with patch.object(hev, "wait", side_effect=wait_until_ready):
            with patch.object(hev, "TIMEOUT", 4):
                with self.assertRaises(hev.MixedCompletionWaitExpired):
                    hev.wait_for_mixed_client(late)
            self.assertEqual(hev.wait_for_mixed_client(late), {"observed": "completed-within-fixture-budget"})

    def test_rust_diagnostic_reuse_binds_verified_elf_across_modes(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            output, workspace = root / "out", root / "workspace"
            output.mkdir()
            workspace.mkdir()
            build = root / "existing" / "candidate-build"
            build.mkdir(parents=True)
            driver = build / "tun2proxy-bin"
            model_elf(driver)
            driver.chmod(0o700)
            hev.save(build / "status.json", {"outcome": "synthetic"})
            binary_hash = hev.executable_identity(driver)["sha256"]

            def prepare_only(_output, _identity, prepare, *_args, **_kwargs):
                return prepare(workspace)

            with (patch.object(hev, "verify_candidate_build", return_value=driver) as verify,
                  patch.object(hev, "ns_identity", return_value="parent"),
                  patch.object(hev, "run_owned", side_effect=prepare_only)):
                with self.assertRaisesRegex(ValueError, "unexpected Rust diagnostic binary digest"):
                    hev.run(output, {}, "rust", diagnostic_mode="tcp",
                            rust_diagnostic_build=(build.parent, "0" * 64))
                command = hev.run(output, {}, "rust", diagnostic_mode="tcp-deferred-eof",
                                  rust_diagnostic_build=(build.parent, binary_hash))
            verify.assert_called_with(build.parent, "rust")
            self.assertEqual(command[command.index("--diagnostic") + 1], "tcp-deferred-eof")
            self.assertEqual(hev.executable_identity(workspace / "rust/driver")["sha256"], binary_hash)
            self.assertEqual(hev.load(output / "diagnostic-binary.json")["binary"]["sha256"], binary_hash)

    def test_rust_ab_replay_requires_live_image_exact_bytes_eof_and_same_attempt(self):
        identity = {"checkpointAttempt": "rust-ab-test"}
        image = {"size": 121, "sha256": "1" * 64}
        approval = {"variant": "B", "binary": image, "identity": identity, "buildStatusSha256": "2" * 64}
        payloads = [hev.native.verify_payload(data, data) for data in hev.native.TCP_PAYLOADS]
        cleanup = {"interfaces": ["lo"], "tunFdClosed": True, "fdsBefore": 4, "fdsAfter": 4}
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            hev.save(output / "diagnostic-binary.json", approval)
            released = []
            for candidate, family, label in hev.trial_labels(("rust",)):
                trial = hev.binding(identity, candidate, family, label)
                path = output / f"{label}-lifecycle.json"
                driver = output / f"{label}-driver.log"
                driver.write_bytes(b"fixture log")
                life = {"trial": trial, "binary": image, "executedBinary": image,
                        "stop": {"method": "pipe", "bytesWritten": 1}, "exitCode": 0, "forcedExit": False,
                        "externalFdRetained": True, "cleanup": cleanup, "driverLog": hev.identity_file(driver)}
                hev.save(path, life)
                result = {"trial": trial, "diagnostic": "tcp", "tcp": payloads, "tunRemoved": True,
                          "lifecycle": hev.identity_file(path)}
                result_path = output / f"{label}.json"
                hev.save(result_path, result)
                trace = [{"trial": trial, "stage": "tun-acquired"},
                         {"stage": "tcp-read-and-eof", "side": "fixture", "atNs": 5,
                          "tcpTerminal": "eof", "payload": payloads[0]},
                         {"stage": "tcp-read-and-eof", "side": "client", "atNs": 8,
                          "tcpTerminal": "eof", "payload": payloads[1]}]
                trace_path = output / f"{label}-trace.jsonl"
                trace_path.write_text("\n".join(map(json.dumps, trace)), encoding="utf-8")
                released.append({**cleanup, "outcome": "passed"})
            worker_path = output / "worker-cleanup.json"
            hev.save(worker_path, {"released": released})
            hev.verify_rust_ab_trials(output, identity, approval)
            for problem, mapping in (
                ("image", {path: {**life, "executedBinary": {"size": 121, "sha256": "0"*64}}}),
                ("Stop", {path: {**life, "stop": None}}),
                ("attempt", {result_path: {**result, "trial": {"round": 99}}}),
                ("same-sized wrong bytes", {result_path: {**result, "tcp": [
                    payloads[0], {**payloads[1], "sha256": "0" * 64}]}}),
                ("release", {worker_path: {"released": [*released[:-1], {**released[-1], "fdsAfter": 5}]}}),
                ("variant", {output / "diagnostic-binary.json": {**approval, "variant": "A"}}),
            ):
                with self.subTest(problem=problem):
                    saved = {file: file.read_bytes() for file in {*mapping, result_path}}
                    try:
                        for file, value in mapping.items():
                            hev.save(file, value)
                        if path in mapping:
                            hev.save(result_path, {**result, "lifecycle": hev.identity_file(path)})
                        with self.assertRaises(ValueError):
                            hev.verify_rust_ab_trials(output, identity, approval)
                    finally:
                        for file, data in saved.items():
                            file.write_bytes(data)
            trace_path.write_text("\n".join(map(json.dumps, trace[:-1])), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "EOF"):
                hev.verify_rust_ab_trials(output, identity, approval)

    def test_rust_b_profiles_recheck_originals_attempt_image_and_cleanup(self):
        identity = {"checkpointAttempt": "rust-b-control"}
        with tempfile.TemporaryDirectory() as work, patch.dict(sys.modules, {"hev_tun": hev}):
            root = Path(work).resolve()
            build, output, workspace = (root / name for name in ("build", "evidence", "workspace"))
            for directory in (build, output, workspace):
                directory.mkdir()
            image = model_elf(build / "model")
            host = hev.load_script("host_scenario", hev.HERE / "host_scenario.py")
            load = hev.load_script

            def load_pins(name, path):
                module = load(name, path)
                if name == "transport_upstream":
                    module.RUST_AB["B"] = ("model lock", image["sha256"], image["size"])
                return module

            with patch.object(hev, "verify_candidate_build", return_value=build / "model") as verify, patch.object(
                    hev, "load_script", side_effect=load_pins):
                def cli(module, argv):
                    with patch.object(sys, "argv", argv), redirect_stderr(io.StringIO()):
                        return (hev.main() if module is hev else host.main(hev.HERE / host.TUN_QUIC))

                for profile, steps in (("tun", hev.SERIES_STEPS), ("stability", hev.LONG_STEPS)):
                    with self.subTest(profile=profile):
                        build_scope = ["--rust-b-build", str(build)]
                        flags = ["--candidate", "rust", "--identity", json.dumps(identity), "--series",
                                 *(["--long"] if profile == "stability" else [])]
                        def owner(path, owned_identity, prepare, release, result, *, timeout):
                            self.assertEqual((path, owned_identity), (output, identity))
                            self.assertEqual(timeout, hev.worker_budget(("rust",), steps))
                            command = prepare(workspace)
                            self.assertEqual(json.loads(command[command.index("--rust-ab-image") + 1]), image)
                            return 0
                        with patch.object(hev, "run_owned", side_effect=owner), patch.object(hev, "ns_identity", return_value="net"):
                            self.assertEqual(cli(hev, ["hev_tun.py", "--output", str(output), *flags, *build_scope]), 0)
                        verify.assert_called_with(build, "rust", rust_ab="B", approved_status=hev.RUST_B_STATUS)
                        approval = hev.load(output / hev.RUST_B_EVIDENCE)
                        self.assertEqual(approval["profile"], profile)
                        (workspace / "rust/driver").unlink()
                        (workspace / "rust").rmdir()
                        hev.save(output / "status.json", {"identity": identity, "outcome": "passed", "problem": None})
                        argv = ["hev_tun.py", "--verify", str(output), *flags, *build_scope]
                        def verify_trial(directory, variants, *, identity, series, steps, rust_b):
                            self.assertTrue(series)
                            self.assertEqual(variants, ("rust",))
                            self.assertEqual(rust_b["profile"], profile)
                            self.assertEqual(hev.verify_rust_b_binding(directory, rust_b), image)
                        with patch.object(hev, "verify_cleanup") as cleanup, patch.object(
                                hev, "verify_trials", side_effect=verify_trial) as replay:
                            self.assertEqual(cli(hev, argv), 0)
                            cleanup.assert_called_once_with(output, identity, ("rust",), series=True)
                            self.assertEqual(replay.call_args.kwargs["steps"], steps)
                            for field, value in (("profile", "quic"), ("identity", {"checkpointAttempt": "foreign"}),
                                                 ("binary", {**image, "sha256": "0"*64}),
                                                 ("buildStatusSha256", "0"*64), ("variant", "A")):
                                hev.save(output / hev.RUST_B_EVIDENCE, {**approval, field: value})
                                self.assertEqual(cli(hev, argv), 1, field)
                            hev.save(output / hev.RUST_B_EVIDENCE, approval)
                            with patch.object(hev, "verify_cleanup", side_effect=FileNotFoundError):
                                self.assertEqual(cli(hev, argv), 1)
                            with patch.object(hev, "verify_candidate_build", side_effect=FileNotFoundError):
                                self.assertEqual(cli(hev, argv), 1)

                verify.return_value = build / "changed"
                model_elf(verify.return_value)
                with verify.return_value.open("ab") as stream:
                    stream.write(b"changed after admission")
                with self.assertRaisesRegex(ValueError, "changed during staging"):
                    hev.stage_rust_b(output, workspace, build, identity, "quic")
                verify.return_value = build / "model"
                _, approval = hev.rust_b_approval(build, identity, "quic")
                hev.save(output / hev.RUST_B_EVIDENCE, approval)
                primary = output / "primary.json"
                worker = output / "worker-cleanup.json"
                owner = output / "owner-cleanup.json"
                log = b"stopObserved=1\n"
                for family, *_ in hev.FAMILIES.values():
                    trial = output / f"{family}-rust"
                    trial.mkdir()
                    driver_log = trial / "driver.log"
                    driver_log.write_bytes(log)
                    lifecycle = trial / "driver-lifecycle.json"
                    life = {"trial": trial.name, "family": family, "candidate": "rust", "stage": "stop",
                            "executedBinary": image, "stop": {"method": "pipe", "bytesWritten": 1},
                            "exitCode": 0, "forcedExit": False, "externalFdRetained": True, "descriptorsBefore": 6,
                            "driverLog": hev.identity_file(driver_log)}
                    hev.save(lifecycle, life)
                    row = {"family": family, "candidate": "rust", "executedBinary": image, "streams": 4,
                           "prefixProgressBeforeCompletion": 4, "bytesEachDirection": 16384, "wallNs": 1,
                           "descriptorsBefore": 6, "descriptorsAfter": 6, "relayRequests": 1, "relayResponses": 1}
                    hev.save(trial / "result.json", {**row, "lifecycle": hev.identity_file(lifecycle)})

                def bind_receipts():
                    hev.save(primary, {"identity": identity, "target": host.TUN_QUIC, "candidate": "rust",
                                       "files": host.fingerprints(output, host.TUN_QUIC, "rust")})
                    hev.save(worker, {"identity": identity, "target": host.TUN_QUIC, "candidate": "rust",
                                      "exitCode": 0, "interfaces": ["lo"], "fdsBefore": 5, "fdsAfter": 5,
                                      "childCount": 0, "wallNs": 1, "primary": hev.identity_file(primary)})
                    hev.save(owner, {"identity": identity, "state": "released", "outcome": "passed",
                                     "workerRecord": hev.identity_file(worker), "workerExit": 0})
                bind_receipts()
                argv = ["quic-tun.py", "--verify", str(output), "--candidate", "rust",
                        "--identity", json.dumps(identity), "--rust-b-build", str(build)]
                self.assertEqual(cli(host, argv), 0)
                for field, value in (("executedBinary", None), ("stop", None), ("forcedExit", True),
                                     ("externalFdRetained", False), ("trial", "foreign")):
                    hev.save(lifecycle, {**life, field: value})
                    hev.save(trial / "result.json", {**row, "lifecycle": hev.identity_file(lifecycle)})
                    bind_receipts()
                    self.assertEqual(cli(host, argv), 1, field)
                hev.save(lifecycle, life)
                hev.save(trial / "result.json", {**row, "lifecycle": hev.identity_file(lifecycle)})
                bind_receipts()
                owner.unlink()
                self.assertEqual(cli(host, argv), 1)



    def test_driver_reporting_retains_timeout_after_cleanup_and_log_errors(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work)
            lifecycle = {"problem": "TimeoutError", "stage": "quic-transfer"}
            child = Mock(returncode=None)
            child.poll.return_value = None
            child.wait.side_effect = hev.subprocess.TimeoutExpired("synthetic", hev.TIMEOUT)
            hev.finalize_driver(child, output / "missing.log", output / "lifecycle.json", lifecycle)
            status = hev.load(output / "lifecycle.json")
            self.assertEqual(status["problem"], "TimeoutError")
            self.assertEqual(status["driverCleanupProblem"], "TimeoutExpired")
            self.assertEqual(status["diagnosticProblem"], "FileNotFoundError")
            self.assertIsNone(status["exitCode"])
            child.wait.assert_called_once_with(timeout=hev.TIMEOUT)
            child.kill.assert_called_once()

    def test_quic_progress_distinguishes_handshake_from_incomplete_stream(self):
        quic = hev.load_script("quic_control", hev.HERE / "quic-loopback.py")
        import asyncio
        from contextlib import asynccontextmanager
        from types import ModuleType

        for outcome in ("connect-and-handshake", "wrong-prefix", "partial-eof"):
            with self.subTest(outcome=outcome):
                aioquic = ModuleType("aioquic")
                endpoints = ModuleType("aioquic.asyncio")
                configuration = ModuleType("aioquic.quic.configuration")
                configuration.QuicConfiguration = Mock(return_value=Mock())
                endpoints.serve = unittest.mock.AsyncMock(return_value=Mock())

                @asynccontextmanager
                async def connect(*args, **kwargs):
                    if outcome == "connect-and-handshake":
                        raise TimeoutError()
                    reader = Mock(readexactly=unittest.mock.AsyncMock(return_value=b"wrong prefix"))
                    if outcome == "partial-eof":
                        reader.readexactly.side_effect = asyncio.IncompleteReadError(b"short", 2048)
                    yield Mock(create_stream=unittest.mock.AsyncMock(return_value=(reader, Mock())))

                endpoints.connect = connect
                progress = {}
                with patch.dict(sys.modules, {"aioquic": aioquic, "aioquic.asyncio": endpoints,
                                              "aioquic.quic.configuration": configuration}):
                    expected = {"connect-and-handshake": TimeoutError, "wrong-prefix": ValueError,
                                "partial-eof": asyncio.IncompleteReadError}[outcome]
                    with self.assertRaises(expected):
                        asyncio.run(quic.family_exchange("127.0.0.1", 18080, None, None, progress=progress))
                phase = "connect-and-handshake" if outcome == "connect-and-handshake" else "verify-stream-prefixes"
                self.assertEqual(progress["operation"], phase)
                self.assertEqual(progress["observation"], "incomplete")
                self.assertEqual(progress["lastCompleted"],
                                 "start-loopback-fixture" if phase == "connect-and-handshake"
                                 else "submit-stream-prefixes")

    def test_candidate_invocation_is_fixed_and_preserves_owned_descriptors(self):
        binary = Path("driver")
        for candidate, expected in (("go", (3,)), ("rust", (3, 4))):
            command, inherited = hev.driver_command(candidate, binary, 3, 4, 3210, None, socket.AF_INET6)
            self.assertEqual(inherited, expected)
            self.assertEqual(command[0], str(binary))
            self.assertNotIn("--setup", command)
        self.assertEqual(command[1:], ["3", "4", "3210", "1280", "IPv6"])
        self.assertIn("socks5://127.0.0.1:3210",
                      hev.driver_command("go", binary, 3, 4, 3210, None, socket.AF_INET)[0])

    def test_candidate_readiness_rejects_missing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "checkout/.git").mkdir(parents=True)
            manifest = root / "inputs.json"
            entry = {"checkout": str(root / "checkout"), "cache": str(root / "modules")}
            hev.save(manifest, {"go": entry})
            with patch.dict(hev.os.environ, {"ADPI_LAB_INPUTS": str(manifest)}):
                with self.assertRaisesRegex(ValueError, "dependency cache absent"):
                    hev.candidate_inputs("go")
                (root / "modules").mkdir()
                self.assertEqual(hev.candidate_inputs("go"), entry)

    def test_stop_request_marker_required_even_with_clean_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "driver.log"
            log.write_text("externalFdRetained=1 diagnostics=0 maxRssKiB=128\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "missing resource or TUN ownership"):
                hev.driver_facts(log)


if __name__ == "__main__":
    unittest.main()
