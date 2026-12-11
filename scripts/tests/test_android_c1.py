"""Отрицательные контроли C-1 без ADB, устройств и физических сетей."""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("android_c1", ROOT / "scripts/test-lab/android-c1.py")
C1 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(C1)
FIXTURE_SPEC = importlib.util.spec_from_file_location("fixture", ROOT / "scripts/transport-fixture.py")
FIXTURE = importlib.util.module_from_spec(FIXTURE_SPEC)
FIXTURE_SPEC.loader.exec_module(FIXTURE)
PROTOCOL = (ROOT / "scripts/tests/fixtures/tcpUdpAndDnsTraverseTunAcrossTwoSessions.instrumentation.txt").read_text(
    encoding="utf-8"
)
PROCESS_HEADER = "ACTIVITY MANAGER RUNNING PROCESSES (dumpsys activity processes)"
PROCESS_TAIL = "\n UID states:\n  UID synthetic"
BASELINE = dict(owner=C1.APP, vpnActive=False, vpnType=-1, directRoute=True, alwaysOn=False, lockdown=False,
                instrumentationActive=False, appSha256=C1.APP_SHA, androidTestSha256=C1.TEST_SHA,
                authorizationSha256="a"*64, stockConsent=True)


def approved():
    return dict(schema=1, profile="C-1", identity=C1.PIN, independentReview=True, physicalRunAuthorized=True,
                isolatedLanConfirmed=True, consentDialogAuthorized=False, runId="d308c2d4cef84382a06c80fe1c070ca7",
                adbSerial="synthetic-device", transportId=7, user=0,
                fixtureAddress=".".join(("192", "168", "50", "2")),
                deviceAddress=".".join(("192", "168", "50", "3")))


class AndroidC1Test(unittest.TestCase):
    def test_exact_authorization_and_installed_only_command(self):
        scope = C1.authorization(approved())
        device = C1.Device(Path("adb.exe"), scope, Path("private"), "a"*64)
        cmd = device.instrument_args()
        self.assertEqual(cmd[1:12], ["-t", "7", "shell", "am", "instrument", "-w", "-r", "--user", "0", "-e", "class"])
        self.assertEqual(cmd[-1], C1.RUNNER)
        self.assertNotIn("install", cmd)
        self.assertEqual(cmd.count("instrument"), 1)

    def test_mismatched_review_scope_pair_and_network_rejected(self):
        for changed in (
            dict(physicalRunAuthorized=1), dict(independentReview=False), dict(isolatedLanConfirmed=False),
            dict(profile="C-2"), dict(identity={**C1.PIN, "androidTest":"b"*64}),
            dict(fixtureAddress="192.0.2.44"), dict(deviceAddress=approved()["fixtureAddress"]),
            dict(transportId=True), dict(user=-1), dict(adbSerial="invalid argument"), dict(consentDialogAuthorized=1),
        ):
            with self.subTest(field=next(iter(changed))), self.assertRaises(ValueError):
                C1.authorization({**approved(), **changed})
        with self.assertRaisesRegex(ValueError, "Повтор поля"):
            C1.decode(b'{"physicalRunAuthorized":false,"physicalRunAuthorized":true}')

    def test_exact_transport_and_direct_route(self):
        serial, fixture, peer = approved()["adbSerial"], approved()["fixtureAddress"], approved()["deviceAddress"]
        C1.transport_row(f"{serial} device product:synthetic transport_id:7", serial, 7)
        for invalid in (
            f"{serial} offline transport_id:7", f"{serial} device transport_id:8",
            f"{serial} device transport_id:7\n{serial} offline transport_id:7",
            f"{serial} device transport_id:7 transport_id:8",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                C1.transport_row(invalid, serial, 7)
        self.assertTrue(C1.direct_route(f"{fixture} dev wlan0 src {peer} uid 2000", fixture, peer))
        self.assertFalse(C1.direct_route(f"{fixture} dev tun0 src {peer}", fixture, peer))
        self.assertFalse(C1.direct_route(f"{fixture} via {peer} dev wlan0 src {peer}", fixture, peer))

    def test_system_snapshots_require_identifiable_current_sections(self):
        def connectivity(transports):
            return (f"Current Networks:\n  NetworkAgentInfo{{[ Transports: {transports}"
                    " Capabilities: INTERNET]}\n\n"
                    "Status for known UIDs:\n"
                    "Historical NetworkAgentInfo{[ Transports: VPN Capabilities: INTERNET]}\n")

        device = C1.Device(Path("adb"), approved(), Path("."), "synthetic")
        for transports, active in (("WIFI", False), ("WIFI|VPN", True)):
            for newline in ("\n", "\r\n"):
                with self.subTest(transports=transports, newline=newline):
                    wire = connectivity(transports).replace("\n", newline).encode()
                    result = C1.subprocess.CompletedProcess([], 0, stdout=wire)
                    with patch.object(C1.subprocess, "run", return_value=result):
                        self.assertEqual(active, C1.active_vpn(device.invoke("shell", "dumpsys", "connectivity")))
        valid = connectivity("WIFI")
        for incomplete in ("Permission Denial", valid.split("Status for known UIDs")[0],
                           valid.replace("Current Networks:", "Current Networks\n:"),
                           valid.replace("Transports: WIFI", "")):
            with self.subTest(incomplete=incomplete), self.assertRaises(ValueError):
                C1.active_vpn(incomplete)
        self.assertFalse(C1.active_instrumentation(PROCESS_HEADER + PROCESS_TAIL))
        self.assertTrue(C1.active_instrumentation(PROCESS_HEADER + "\n Active instrumentation:\n Instrumentation #0" + PROCESS_TAIL))
        for incomplete in ("dumpsys timeout", PROCESS_HEADER, PROCESS_HEADER + PROCESS_TAIL + "\n*** SERVICE DUMP TIMEOUT"):
            with self.subTest(incomplete=incomplete), self.assertRaises(ValueError):
                C1.active_instrumentation(incomplete)

    def test_global_vpn_cannot_substitute_another_profiles_vpn(self):
        def row(user, vpn_type):
            return f"{user}: example.synthetic\n Active package name: example.synthetic\n Active vpn type: {vpn_type}\n"
        report = row(0, 1) + row(10, -1)
        device = C1.Device(Path("adb"), approved(), Path("."), "synthetic")
        for newline in ("\n", "\r\n"):
            wire = report.replace("\n", newline).encode()
            with self.subTest(newline=newline), patch.object(
                    C1.subprocess, "run", return_value=C1.subprocess.CompletedProcess([], 0, stdout=wire)):
                self.assertEqual(C1.vpn_owner(device.invoke("shell", "dumpsys", "vpn_management"),
                                              "0", True, ["0", "10"]), ("example.synthetic", 1))
        for report in (row(0, -1)+row(10, 1), row(0, -1), row(0, 1)+row(10, 1)):
            with self.subTest(report=report), self.assertRaises(ValueError):
                C1.vpn_owner(report, "0", True, ["0", "10"])

    def test_exact_two_sessions_require_complete_ordered_progress(self):
        self.assertEqual(C1.analyze(PROTOCOL, 0)["scenario"], "PASS")
        progress = "INSTRUMENTATION_STATUS: transportProgress="
        for malformed, code in (
            (PROTOCOL.replace(progress+"session1=closed\nINSTRUMENTATION_STATUS_CODE: 2\n", ""), 0),
            (PROTOCOL.replace("session1=TCP:5/5", "session2=TCP:5/5"), 0),
            (PROTOCOL.replace("DNS/UDP:30/46", "DNS/UDP:5/5"), 0),
            (PROTOCOL.replace("INSTRUMENTATION_CODE: -1", ""), 0),
            (PROTOCOL.replace(C1.SUITE, C1.SUITE+"Unknown"), 0),
            (PROTOCOL.replace("INSTRUMENTATION_STATUS_CODE: 0", "INSTRUMENTATION_STATUS_CODE: -4"), 0),
            (PROTOCOL, "DEADLINE"), (PROTOCOL, 1),
        ):
            with self.subTest(code=code):
                self.assertEqual(C1.analyze(malformed, code)["scenario"], "INCOMPLETE")

    def test_documented_terminal_failure_is_preserved(self):
        for status in (-1, -2):
            transcript = PROTOCOL.replace("INSTRUMENTATION_STATUS_CODE: 0", f"INSTRUMENTATION_STATUS_CODE: {status}")
            failure = transcript.replace("OK (1 test)", "FAILURES!!!\nTests run: 1,  Failures: 1")
            with self.subTest(status=status):
                self.assertEqual(C1.analyze(failure, 0)["scenario"], "FAIL")
                self.assertEqual(C1.analyze(transcript, 0)["scenario"], "INCOMPLETE")

        for status in (-3, -4):
            skipped = PROTOCOL.replace("INSTRUMENTATION_STATUS_CODE: 0", f"INSTRUMENTATION_STATUS_CODE: {status}")
            with self.subTest(status=status):
                result = C1.analyze(skipped, 0)
                self.assertEqual((result["scenario"], result["methodStatus"]), ("INCOMPLETE", status))

    def test_before_after_and_restore_independent(self):
        C1.verify_before(BASELINE, BASELINE)
        for changed in (dict(vpnActive=True), dict(instrumentationActive=True), dict(directRoute=False)):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                C1.verify_before(BASELINE, {**BASELINE, **changed})
            self.assertFalse(C1.verify_after({**BASELINE, **changed}))
        with self.assertRaisesRegex(ValueError, "Согласие"):
            C1.verify_before(BASELINE, {**BASELINE, "stockConsent": False})
        self.assertTrue(C1.no_followup(BASELINE, BASELINE))
        self.assertFalse(C1.no_followup(BASELINE, {**BASELINE, "owner": "example.synthetic"}))
        self.assertFalse(C1.no_followup(BASELINE, {**BASELINE, "instrumentationActive": True}))

    def test_manual_stop_receipt_is_bound_to_attempt_and_contains_confirmations(self):
        from hashlib import sha256
        attempt = {"runId": approved()["runId"], "authorizationSha256": BASELINE["authorizationSha256"]}
        raw = json.dumps(attempt).encode()
        receipt = {**attempt, "runSha256": sha256(raw).hexdigest(),
                   "postStopConfirmed": True, "fixturePortsReleased": True}
        self.assertTrue(C1.manual_postcheck_matches(receipt, raw))
        for changed in ({}, {**receipt,"fixturePortsReleased":False}, {**receipt,"postStopConfirmed":1},
                        {**receipt,"runId":"another"}, {**receipt,"runSha256":"a"*64}):
            self.assertFalse(C1.manual_postcheck_matches(changed, raw))

    def test_lost_attempt_marker_cannot_replace_the_recorded_outcome(self):
        self.assertFalse(C1.trial_not_started({"scenario": "INCOMPLETE"}, False))
        self.assertFalse(C1.trial_not_started({"scenario": "PASS"}, False))
        self.assertTrue(C1.trial_not_started({"scenario": "NOT_STARTED"}, True))
        self.assertTrue(C1.trial_not_started({}, False))
        self.assertFalse(C1.trial_not_started({}, True))

    def test_only_one_trial_preserves_primary_success_and_cleanup(self):
        with TemporaryDirectory() as folder:
            out = Path(folder)
            device = Mock(archive=out, scope=approved(), scope_sha="a"*64)
            device.snapshot.return_value = BASELINE
            device.instrument_args.return_value = ["synthetic-adb", "instrument"]
            C1.save(out/"baseline.private.json", BASELINE)
            fixture_process = Mock()
            fixture_process.poll.side_effect = [None, None, 0]
            owner = Mock()
            owner.__enter__ = Mock(return_value=fixture_process)
            owner.__exit__ = Mock(return_value=False)

            def terminal(args, stdout, stderr, timeout):
                stdout.write(PROTOCOL.encode())
                return SimpleNamespace(returncode=0)

            with (patch.object(C1, "fixture_ready"), patch.object(C1, "ports_released", return_value=True),
                  patch.object(C1.subprocess, "Popen", return_value=owner) as popen,
                  patch.object(C1.subprocess, "run", side_effect=terminal) as launch):
                self.assertTrue(C1.run_trial(device))
                with self.assertRaisesRegex(ValueError, "Одноразовый"):
                    C1.run_trial(device)
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(popen.call_count, 1)
            fixture_process.terminate.assert_called_once()
            result = C1.read(out/"run.json")
            self.assertEqual(result["scenario"], "PASS")
            self.assertEqual(result["restoration"], "PENDING_OPERATOR")
            self.assertTrue(result["postStopConfirmed"])

    def test_timeout_remains_incomplete_even_with_positive_cached_markers(self):
        with TemporaryDirectory() as folder:
            out = Path(folder)
            device = Mock(archive=out, scope=approved(), scope_sha="a"*64)
            device.snapshot.side_effect = [BASELINE, BASELINE, {**BASELINE, "instrumentationActive":True}]
            device.instrument_args.return_value = ["synthetic-adb", "instrument"]
            C1.save(out/"baseline.private.json", BASELINE)
            fixture_process = Mock()
            fixture_process.poll.side_effect = [None, None, 0]
            owner = Mock()
            owner.__enter__ = Mock(return_value=fixture_process)
            owner.__exit__ = Mock(return_value=False)

            def timeout(args, stdout, stderr, timeout):
                stdout.write(PROTOCOL.encode())
                raise subprocess.TimeoutExpired(args, timeout)

            with (patch.object(C1, "fixture_ready"), patch.object(C1, "ports_released", return_value=True),
                  patch.object(C1.subprocess, "Popen", return_value=owner),
                  patch.object(C1.subprocess, "run", side_effect=timeout)):
                self.assertFalse(C1.run_trial(device))
            result = C1.read(out/"run.json")
            self.assertEqual((result["scenario"], result["adbExit"]), ("INCOMPLETE", "DEADLINE"))
            self.assertFalse(result["postStopConfirmed"])
            self.assertTrue(result["manualStopRequired"])
            self.assertTrue(result["fixturePortsReleased"])

    def test_failed_fixture_admission_does_not_launch_device(self):
        with TemporaryDirectory() as folder:
            out = Path(folder)
            device = Mock(archive=out, scope=approved(), scope_sha="a"*64)
            device.snapshot.return_value = BASELINE
            C1.save(out/"baseline.private.json", BASELINE)
            with (patch.object(C1, "ports_released", return_value=True),
                  patch.object(C1.subprocess, "Popen", side_effect=OSError),
                  patch.object(C1.subprocess, "run") as launch):
                self.assertFalse(C1.run_trial(device))
            launch.assert_not_called()
            self.assertEqual(C1.read(out/"run.json")["scenario"], "NOT_STARTED")

    def test_fixture_rejects_nonmatching_peer_on_each_base_socket(self):
        @contextmanager
        def inert_owner():
            yield

        args = SimpleNamespace(bind="127.0.0.1", peer="127.0.0.2", https_certificate=None,
                               scope_probes=False, trace_tcp=False, extended=False)
        with patch.object(FIXTURE, "bind_server", side_effect=lambda *unused: inert_owner()):
            with FIXTURE.servers_for(args) as (servers, counter):
                self.assertIsNone(counter)
                self.assertEqual(len(servers), 3)
                for server in servers:
                    self.assertTrue(server.verify_request(None, ("127.0.0.2", 50000)))
                    self.assertFalse(server.verify_request(None, ("127.0.0.3", 50000)))


if __name__ == "__main__":
    unittest.main()
