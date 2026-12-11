"""Positive and negative controls for evidence collection and publication."""

from contextlib import redirect_stdout
import copy
import io
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import stage1b_junit as junit


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
import kernel_ops_capture as wire


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pcap = load_script("pcap_fixture", HERE.parents[1] / "scripts/kernel-ops-pcap.py")
fixture = load_script("android_transport_fixture", HERE.parents[1] / "scripts/transport-fixture.py")
evidence = load_script("evidence_runner", HERE / "stage1b-evidence.py")
IDENTITY = {"commit": "a" * 40, "tree": "b" * 40, "runId": "12", "attempt": "1",
            "experimentId": "4bacde09012345670fedcba098765432"}


def xml(cases, tests=None):
    suite = ET.Element("testsuite", name="Fixture", tests=str(len(cases) if tests is None else tests),
                       failures=str(sum(state == "failure" for _, state in cases)),
                       errors=str(sum(state == "error" for _, state in cases)),
                       skipped=str(sum(state == "skipped" for _, state in cases)))
    for name, state in cases:
        case = ET.SubElement(suite, "testcase", classname="Fixture", name=name)
        if state:
            ET.SubElement(case, state)
    return ET.tostring(suite)


class JvmEvidence(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.file = self.directory / "TEST-Fixture.xml"
        self.expected = {("Fixture", "one"), ("Fixture", "two[0: arg]"), ("Fixture", "two[1: arg]")}
        self.cases = [(name, None) for _, name in sorted(self.expected)]
        self.file.write_bytes(xml(self.cases))
        self.task = junit.TASKS["engine"]
        event = {"identity": IDENTITY, "task": self.task, "gradle": "8.13"}
        self.events = {"start": event.copy(), "finish": {**event, "outcome": "passed"}}

    def verify(self, **overrides):
        collection = {"identity": IDENTITY, "task": self.task, "files": junit.inventory(self.directory), **overrides}
        return junit.validate("engine", self.expected, self.directory, IDENTITY, collection, self.events)

    def test_success_and_parameterized_identities(self):
        self.assertTrue(self.verify()["success"])
        self.assertEqual(3, self.verify()["counts"]["passed"])

    def test_source_catalog_preserves_independent_identities(self):
        module_source = {
            "engine": self.directory / "engine/src/test/kotlin/Fixture.kt",
            "vpn": self.directory / "vpn/src/testDebug/kotlin/Fixture.kt",
        }
        catalog = {"schemaVersion": 1, "modules": {key: {"sample.Fixture": ["one"]}
                                                   for key in module_source}}
        prefix = "package sample\nimport org.junit.Test\nclass Fixture {\n"
        test = "    @Test(timeout = 1_000) fun one() {}\n"
        trivia = '    // @Test fun ghost() {}\n    val ignored = "@Test fun ghost() {}"\n'
        for path in module_source.values():
            path.parent.mkdir(parents=True)
            path.write_text(prefix + test + trivia + "}", encoding="utf-8")
        self.assertTrue(junit.source_catalog(self.directory, catalog)["success"])
        for name, contents, expected in (
                ("missing", "", {"missing": [("sample.Fixture", "one")]}),
                ("substituted", test.replace("one", "other"),
                 {"missing": [("sample.Fixture", "one")], "unexpected": [("sample.Fixture", "other")]}),
                ("duplicate", test * 2, {"duplicate": [("sample.Fixture", "one")]}),
                ("extra", test + test.replace("one", "extra"), {"unexpected": [("sample.Fixture", "extra")]}),
                ("nested", "    class Other {\n" + test + "    }\n",
                 {"unsupportedSources": ["vpn/src/testDebug/kotlin/Fixture.kt"]}),
                ("unsupported-signature", test.replace("one()", "one(input: Int)"),
                 {"unsupportedSources": ["vpn/src/testDebug/kotlin/Fixture.kt"]}),
                ("ignored", "    @org.junit.Ignore\n" + test,
                 {"unsupportedSources": ["vpn/src/testDebug/kotlin/Fixture.kt"]}),
                ("renamed-at-jvm", '    @JvmName("other")\n' + test,
                 {"unsupportedSources": ["vpn/src/testDebug/kotlin/Fixture.kt"]}),
                ("other-junit-engine", test + "    @org.junit.jupiter.api.Test fun extra() {}\n",
                 {"unsupportedSources": ["vpn/src/testDebug/kotlin/Fixture.kt"]})):
            with self.subTest(name=name):
                module_source["vpn"].write_text(prefix + contents + trivia + "}", encoding="utf-8")
                report = junit.source_catalog(self.directory, catalog)
                self.assertFalse(report["success"])
                self.assertTrue(report["modules"]["engine"]["success"])
                for key, value in expected.items():
                    self.assertEqual(value, report["modules"]["vpn"][key])
        wrapped = prefix.replace("class Fixture", "object Container {\nclass Fixture")
        module_source["vpn"].write_text(wrapped + test + "\n}}", encoding="utf-8")
        report = junit.source_catalog(self.directory, catalog)
        self.assertEqual(["vpn/src/testDebug/kotlin/Fixture.kt"], report["modules"]["vpn"]["unsupportedSources"])

    def test_absent_xml(self):
        self.file.unlink()
        result = self.verify()
        self.assertEqual("missing", result["results"])
        self.assertEqual(3, result["counts"]["missing"])

    def test_empty_xml(self):
        self.file.write_bytes(b"")
        self.assertFalse(self.verify()["success"])

    def test_malformed_xml(self):
        self.file.write_bytes(b"<testsuite><testcase></testsuite>")
        self.assertTrue(self.verify()["malformed"])

    def test_truncated_xml(self):
        self.file.write_bytes(self.file.read_bytes()[:-5])
        self.assertTrue(self.verify()["malformed"])

    def test_duplicate_result(self):
        (self.directory / "TEST-Fixture-copy.xml").write_bytes(self.file.read_bytes())
        result = self.verify()
        self.assertEqual(3, result["counts"]["duplicate"])
        self.assertEqual(["Fixture"], result["duplicateSuites"])
        self.assertFalse(result["success"])

    def test_missing_method(self):
        self.file.write_bytes(xml(self.cases[:-1]))
        self.assertEqual(1, self.verify()["counts"]["missing"])

    def test_substitution_preserves_count_but_fails(self):
        self.file.write_bytes(xml(self.cases[:-1] + [("unrelated", None)]))
        result = self.verify()
        self.assertEqual((3, 1, 1), tuple(result["counts"][key] for key in ("passed", "missing", "unexpected")))
        self.assertFalse(result["success"])

    def test_failed_error_and_skipped_are_separate(self):
        for marker, count in [("failure", "failures"), ("error", "errors"), ("skipped", "skipped")]:
            with self.subTest(marker=marker):
                self.file.write_bytes(xml(self.cases[:-1] + [(self.cases[-1][0], marker)]))
                result = self.verify()
                self.assertEqual("complete", result["results"])
                self.assertEqual(1, result["counts"][count])
                self.assertFalse(result["success"])

    def test_failed_gradle_with_complete_xml(self):
        self.events["finish"]["outcome"] = "failed"
        self.assertEqual("failed", self.verify()["execution"])
        self.assertFalse(self.verify()["success"])

    def test_testsuite_testcase_count_mismatch(self):
        self.file.write_bytes(xml(self.cases, tests=10))
        self.assertTrue(self.verify()["malformed"])

    def test_sha_mismatch(self):
        self.events["finish"]["identity"] = {**IDENTITY, "commit": "c" * 40}
        self.assertIn("different run", self.verify()["executionDetail"])
        self.assertFalse(self.verify()["success"])

    def test_adjacent_attempt_or_experiment(self):
        for field, value in (("attempt", "2"), ("runId", "13"), ("experimentId", "e" * 32)):
            with self.subTest(field=field):
                self.assertFalse(self.verify(identity={**IDENTITY, field: value})["success"])

    def test_inventory_change(self):
        self.assertTrue(self.verify(files={})["metadataErrors"])

    def test_not_started_and_interrupted(self):
        self.events.pop("finish")
        self.assertEqual("interrupted", self.verify()["execution"])
        self.events.pop("start")
        self.assertEqual("not_started", self.verify()["execution"])
        self.assertFalse(self.verify()["success"])

    def test_gradle_cache_up_to_date_and_no_source(self):
        for reason in ("FROM-CACHE", "UP-TO-DATE", "NO-SOURCE", "SKIPPED"):
            with self.subTest(reason=reason):
                self.events["finish"].update(outcome="skipped", skipReason=reason)
                self.assertEqual(reason, self.verify()["executionDetail"])
                self.assertFalse(self.verify()["success"])

    def test_absent_process_does_not_collect_preexisting_xml(self):
        private = self.directory / "run"
        public = self.directory / "public"
        with mock.patch.object(junit, "RESULTS", {"engine": self.directory, "vpn": self.directory}):
            result = evidence.collect_jvm(private, public, IDENTITY)
        self.assertFalse(result["success"])
        self.assertEqual([], list(public.rglob("TEST-*.xml")))


def frame(src, dst, seq, ack, flags, payload=b"", mss=False, address=wire.LOOPBACK):
    options = b"\x02\x04\x01\x2c" if mss else b""
    tcp = struct.pack("!HHIIBBHHH", src, dst, seq, ack, (5 + bool(options)) << 4, flags, 2048, 0, 0)
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp + options + payload), 0, 0, 5, 6, 0,
                     wire.LOOPBACK, address)
    return b"\0" * 12 + b"\x08\x00" + ip + tcp + options + payload


def test_flows(experiment):
    seed = wire.seed_for(experiment)
    for name, (client, server) in wire.ports(seed).items():
        yield name, frame(client, server, 100, 0, wire.SYN, mss=True)
        yield name, frame(server, client, 200, 101, wire.SYN | wire.ACK)
        yield name, frame(client, server, 101, 201, wire.ACK)
        client_seq, server_seq = 101, 201
        for src, dst, seq, ack, writes in (
            (client, server, client_seq, server_seq, wire.SCENARIOS[name][0]),
            (server, client, server_seq, client_seq, wire.SCENARIOS[name][1]),
        ):
            for size, value in writes:
                yield name, frame(src, dst, seq, ack, wire.ACK | (wire.URG if value == "U" else 0),
                                  wire.payload(seed, ((size, value),), name))
                seq += size
            if src == client:
                client_seq = seq
            else:
                server_seq = seq
        if name.startswith("rst_"):
            yield name, frame(server, client, server_seq, client_seq, wire.RST | wire.ACK)
        else:
            yield name, frame(client, server, client_seq, server_seq, wire.FIN | wire.ACK)
            yield name, frame(server, client, server_seq, client_seq + 1, wire.FIN | wire.ACK)


class PcapEvidence(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "pcap"
        self.directory.mkdir()
        seed = wire.seed_for(IDENTITY["experimentId"])
        values = {"tcpinfo": "result=0 notsent=0 rtt=12", "split": "waited_us=5",
                  "mss": "requested=300", "rcvbuf": "requested=2048", "tfo": "bytes=50",
                  "ttl": "previous=64", "oob": "sent=1", "rst_control": "attach=0 outcome=reset detach=0",
                  "rst_filter": "attach=0 outcome=silence detach=0", "splice": "sent=1 received=S"}
        self.metadata = {
            "schemaVersion": 1, "fixtureVersion": pcap.FIXTURE_VERSION, "identity": IDENTITY,
            "generator": "kernel-ops-host.c", "captureClock": "userspace UNIX microseconds",
            "limits": {"seconds": 60, "bytes": wire.MAX_PCAP},
            "seed": seed, "kernel": "synthetic", "startedUs": 1_000_000, "endedUs": 2_000_000,
            "fixtureExitCode": 0, "dropped": 0, "network": {
                "freshNamespace": True, "interfaces": ["lo"], "mainRoutes": [], "addresses": ["127.0.0.1/8"],
                "mtu": 65536, "offload": dict.fromkeys(("rx-checksumming", "tx-checksumming", "generic-segmentation-offload",
                                                      "generic-receive-offload", "tcp-segmentation-offload"), "off"),
            },
            "fixtureOutput": [f"{name} {client} {values[name]}" for name, (client, _) in wire.ports(seed).items()]
            + ["md5 0 enable=0 disable=0", "mss_set result=0", "rcvbuf_set result=0", "tfo_set result=0"],
        }
        self.frames = list(test_flows(IDENTITY["experimentId"]))
        self.path = self.directory / "synthetic.pcap"
        self.write(self.frames)

    def write(self, frames):
        self.path.write_bytes(wire.HEADER + b"".join(
            wire.RECORD.pack(1, index, len(packet), len(packet)) + packet
            for index, (_, packet) in enumerate(frames)
        ))

    def verify(self):
        return pcap.verify_capture(self.directory, IDENTITY, self.metadata)

    def mark_passed(self):
        flows, report = self.verify()
        self.metadata.update(flows=flows, pcapSha256=wire.digest(self.path.read_bytes()))
        pcap.save(self.directory / "capture.json", self.metadata)
        pcap.save(self.directory / "status.json", {"identity": IDENTITY, "outcome": "passed"})
        (self.directory / "report.txt").write_bytes(report.encode())

    def test_success_and_report_matches_capture(self):
        self.mark_passed()
        pcap.verify_publication(self.directory, IDENTITY)
        self.assertEqual(10, len(self.metadata["flows"]))

    def test_oob_requires_fin_and_exact_urgent_payload_without_reset(self):
        self.verify()
        for mutation in ("reset", "urgent byte", "missing fin"):
            with self.subTest(mutation=mutation):
                changed = []
                for name, packet in self.frames:
                    if name == "oob":
                        flags = packet[47]
                        if mutation == "reset" and flags & wire.FIN:
                            packet = packet[:47] + bytes([wire.RST | wire.ACK]) + packet[48:]
                        if mutation == "urgent byte" and flags & wire.URG:
                            packet = packet[:-1] + b"X"
                        if mutation == "missing fin" and flags & wire.FIN:
                            continue
                    changed.append((name, packet))
                self.write(changed)
                with self.assertRaisesRegex(ValueError, "oob:|synthetic payload"):
                    self.verify()

    def test_missing_capture(self):
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "capture missing"):
            self.verify()

    def test_corrupt_and_truncated_capture(self):
        data = self.path.read_bytes()
        self.path.write_bytes(b"0000" + data[4:])
        with self.assertRaisesRegex(ValueError, "global header"):
            self.verify()
        self.path.write_bytes(data[:-1])
        with self.assertRaisesRegex(ValueError, "truncated"):
            self.verify()

    def test_missing_expected_flow_or_close(self):
        self.write([(name, packet) for name, packet in self.frames if name != "split"])
        with self.assertRaisesRegex(ValueError, "split: missing TCP"):
            self.verify()
        self.write(self.frames[:-1])
        with self.assertRaisesRegex(ValueError, "splice: missing TCP close"):
            self.verify()

    def test_foreign_flow(self):
        self.write(self.frames + [("foreign", frame(21000, 22000, 0, 0, wire.SYN))])
        with self.assertRaisesRegex(ValueError, "foreign TCP"):
            self.verify()

    def test_disallowed_address(self):
        self.write(self.frames + [("foreign", frame(21000, 22000, 0, 0, wire.SYN, address=b"\x7f\0\0\x02"))])
        with self.assertRaisesRegex(ValueError, "disallowed IPv4"):
            self.verify()

    def test_other_run_metadata_and_same_ports_different_payload(self):
        original = copy.deepcopy(self.metadata)
        self.metadata["identity"] = {**IDENTITY, "attempt": "2"}
        with self.assertRaisesRegex(ValueError, "another experiment"):
            self.verify()
        self.metadata = original
        new_seed = self.metadata["seed"] + 1000
        different = f"{new_seed:016x}" + IDENTITY["experimentId"][16:]
        self.write(list(test_flows(different)))
        with self.assertRaisesRegex(ValueError, "invalid synthetic payload"):
            self.verify()

    def test_isolation_failed(self):
        self.metadata["network"]["freshNamespace"] = False
        with self.assertRaisesRegex(ValueError, "isolation metadata"):
            self.verify()
        with mock.patch.object(pcap.platform, "system", return_value="Linux"), mock.patch.object(
            pcap, "ns_id", return_value="same"
        ), mock.patch.object(pcap, "capture") as capture:
            with self.assertRaisesRegex(ValueError, "fresh Linux network namespace"):
                pcap.worker(self.directory, IDENTITY, "same")
            capture.assert_not_called()

    def test_capture_size_limit(self):
        self.path.write_bytes(b"\0" * (wire.MAX_PCAP + 1))
        with self.assertRaisesRegex(ValueError, "size budget"):
            self.verify()

    def test_failed_process_or_packet_drops(self):
        for key in ("fixtureExitCode", "dropped"):
            with self.subTest(key=key):
                original = self.metadata[key]
                self.metadata[key] = 1
                with self.assertRaisesRegex(ValueError, "drops or fixture process failure"):
                    self.verify()
                self.metadata[key] = original

    def test_report_corruption_blocks_publication(self):
        self.mark_passed()
        (self.directory / "report.txt").write_text("tampered", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "disagree"):
            pcap.verify_publication(self.directory, IDENTITY)
        upload = self.root / "publish"
        upload.mkdir()
        outcome = evidence.collect_pcap(self.root, upload, IDENTITY)
        self.assertEqual("failed", outcome["outcome"])
        self.assertEqual(["status.json"], sorted(path.name for path in (upload / "pcap").iterdir()))

    def test_missing_namespace_produces_safe_failure_report(self):
        output = self.root / "refusal"
        with mock.patch.object(pcap.platform, "system", return_value="Windows"), mock.patch.object(
            pcap.subprocess, "run"
        ) as launch:
            self.assertEqual(1, pcap.run(output, IDENTITY))
            launch.assert_not_called()
        self.assertEqual(["status.json"], sorted(path.name for path in output.iterdir()))
        self.assertEqual("failed", json.loads((output / "status.json").read_text())["outcome"])


class CaptureReview(unittest.TestCase):
    def setUp(self):
        self.fixture = PcapEvidence("test_success_and_report_matches_capture")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ports = wire.ports(self.fixture.metadata["seed"])

    def test_reused_port_pair_and_second_handshake(self):
        client, server = self.ports["tcpinfo"]
        second_syn = ("tcpinfo", frame(client, server, 300, 0, wire.SYN))
        second_handshake = [
            second_syn, ("tcpinfo", frame(server, client, 400, 301, wire.SYN | wire.ACK)),
            ("tcpinfo", frame(client, server, 301, 401, wire.ACK)),
        ]
        empty_close = [
            ("tcpinfo", frame(client, server, 301, 401, wire.FIN | wire.ACK)),
            ("tcpinfo", frame(server, client, 401, 302, wire.FIN | wire.ACK)),
        ]
        for extra in ([second_syn], second_handshake, second_handshake + empty_close):
            with self.subTest(packets=len(extra)):
                self.fixture.write(self.fixture.frames + extra)
                with self.assertRaises(ValueError):
                    self.fixture.verify()

    def test_foreign_ack_fin_rst_on_expected_ports(self):
        for name, flags in (("tcpinfo", wire.ACK), ("tcpinfo", wire.FIN | wire.ACK),
                            ("rst_filter", wire.RST | wire.ACK)):
            client, server = self.ports[name]
            for seq, ack in ((900, 101), (201, 901)):
                with self.subTest(flags=flags, seq=seq, ack=ack):
                    packet = frame(server, client, seq, ack, flags)
                    self.fixture.write(self.fixture.frames + [(name, packet)])
                    with self.assertRaises(ValueError):
                        self.fixture.verify()
            if flags & (wire.FIN | wire.RST):
                with self.subTest(replacement=flags):
                    packets = [(flow, data) for flow, data in self.fixture.frames
                               if not (flow == name and wire.parse_frame(data)["src"] == server
                                       and wire.parse_frame(data)["flags"] & (wire.FIN | wire.RST))]
                    self.fixture.write(packets + [(name, frame(server, client, 900, 101, flags))])
                    with self.assertRaises(ValueError):
                        self.fixture.verify()

    def test_retransmissions_and_wrapping_sequence_numbers(self):
        packets = []
        for name, data in self.fixture.frames:
            packet = wire.parse_frame(data)
            if name == "split":
                # Move both ISNs near the sequence space boundary without changing payload.
                data = bytearray(data)
                seq = (packet["seq"] - (105 if packet["src"] == self.ports[name][0] else 205)) & 0xFFFFFFFF
                ack = (packet["ack"] - (205 if packet["src"] == self.ports[name][0] else 105)) & 0xFFFFFFFF
                struct.pack_into("!II", data, 38, seq, ack if packet["flags"] & wire.ACK else 0)
            packets.append((name, data))
            if name == "split" and (packet["flags"] & wire.SYN or packet["data"]):
                packets.append((name, data))
        self.fixture.write(packets)
        self.fixture.verify()
        # The filtered client can send FIN after the first reset. The peer's
        # response is then a bare reset with the SEQ acknowledged by the FIN.
        client, server = self.ports["rst_filter"]
        self.fixture.write(packets + [
            ("rst_filter", frame(client, server, 101, 201, wire.FIN | wire.ACK)),
            ("rst_filter", frame(server, client, 201, 0, wire.RST)),
        ])
        self.fixture.verify()

    def test_required_capture_contract(self):
        for key, invalid in (
            ("generator", "other.c"), ("captureClock", "monotonic"),
            ("limits", {"seconds": 61, "bytes": wire.MAX_PCAP}),
            ("limits", {"seconds": 60, "bytes": wire.MAX_PCAP + 1}),
            ("fixtureVersion", True), ("seed", float(self.fixture.metadata["seed"])),
            ("kernel", ""), ("network", {**self.fixture.metadata["network"], "mtu": True}),
            ("startedUs", True), ("endedUs", 999_999),
            ("dropped", False), ("fixtureExitCode", False),
        ):
            current = self.fixture.metadata[key]
            try:
                with self.subTest(field=key, dynamic=invalid):
                    self.fixture.metadata[key] = invalid
                    with self.assertRaises(ValueError):
                        self.fixture.verify()
                with self.subTest(missing=key):
                    self.fixture.metadata.pop(key)
                    with self.assertRaises(ValueError):
                        self.fixture.verify()
            finally:
                self.fixture.metadata[key] = current


class CollectionReview(unittest.TestCase):
    def setUp(self):
        self.fixture = PcapEvidence("test_success_and_report_matches_capture")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.mark_passed()
        self.run = self.fixture.root
        self.public = self.run / "publish"
        proof = {
            "identity": IDENTITY, "exitCode": 0, "problem": None,
            "pidNamespace": "1:2", "networkNamespace": "1:3", "parentNetworkNamespace": "1:4",
            "network": {"freshNamespace": True, "interfaces": ["lo"], "mainRoutes": [],
                        "addresses": ["127.0.0.1/8"]},
            "fdsBefore": 4, "fdsAfter": 4, "childCount": 0, "captureFd": 7, "captureFdClosed": True,
            "fixtureStartedPid": 2, "fixture": {"fixtureReaped": True, "fixturePid": 2, "fixtureExitCode": 0},
        }
        directory = self.run / "pcap"
        evidence.save(directory / "worker-cleanup.json", proof)
        evidence.save(directory / "owner-cleanup.json", {
            "identity": IDENTITY, "state": "released", "outcome": "passed", "workerExit": 0,
            "workerRecord": pcap.owner_module().identity_file(directory / "worker-cleanup.json"),
        })
        evidence.save(self.run / "start.json", {"schemaVersion": 1, "identity": IDENTITY, "environment": {}})
        evidence.save(self.run / "jvm-start.json", {"identity": IDENTITY})
        evidence.save(self.run / "jvm-process.json", {"identity": IDENTITY, "exitCode": 0})
        (self.run / "jvm-gradle.log").write_text("synthetic Gradle process\n", encoding="utf-8")
        self.outputs = {}
        self.catalog = self.run / "catalog.json"
        evidence.save(self.catalog, {"schemaVersion": 1, "modules": {
            "engine": {"Fixture": ["one"]}, "vpn": {"Fixture": ["one"]},
        }})
        for module, task in junit.TASKS.items():
            self.outputs[module] = self.run / module
            self.outputs[module].mkdir()
            (self.outputs[module] / "TEST-Fixture.xml").write_bytes(xml([("one", None)]))
            event = {"identity": IDENTITY, "task": task, "gradle": "8.13"}
            evidence.save(self.run / "task-events" / f"{module}-start.json", event)
            evidence.save(self.run / "task-events" / f"{module}-finish.json", {**event, "outcome": "passed"})

    def finalize(self):
        with mock.patch.object(junit, "RESULTS", self.outputs), mock.patch.object(evidence, "CATALOG", self.catalog):
            return evidence.finalize(self.run, IDENTITY, "success", "success", None)

    def test_pcap_oserror_keeps_both_jvm_modules(self):
        with mock.patch.object(evidence, "collect_pcap", side_effect=OSError("fixture PCAP")):
            self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "jvm/vpn/TEST-Fixture.xml").is_file())
        self.assertTrue((self.public / "jvm/engine/TEST-Fixture.xml").is_file())

    def test_unreadable_xml_keeps_other_files_and_pcap(self):
        engine = self.outputs["engine"] / "TEST-Unreadable.xml"
        engine.write_bytes(b"denied")
        copy_file = evidence.shutil.copyfile

        def deny(source, target):
            if source == engine:
                raise PermissionError("injected read denial")
            return copy_file(source, target)

        with mock.patch.object(evidence.shutil, "copyfile", side_effect=deny):
            self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())
        self.assertTrue((self.public / "jvm/engine/TEST-Fixture.xml").is_file())
        self.assertTrue((self.public / "jvm/vpn/TEST-Fixture.xml").is_file())
        result = evidence.read(self.public / "jvm/validation.json")["modules"]["engine"]
        self.assertIn(engine.name, str(result["metadataErrors"]))

    def test_module_collection_error_keeps_peer_and_pcap(self):
        validate = junit.validate

        def fail_engine(module, *args):
            if module == "engine":
                raise OSError("injected module error")
            return validate(module, *args)

        with mock.patch.object(junit, "validate", side_effect=fail_engine):
            self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())
        self.assertTrue((self.public / "jvm/vpn/TEST-Fixture.xml").is_file())

    def test_manifest_write_failure_keeps_publishable_material(self):
        write = evidence.save

        def fail_manifest(path, value):
            if path.name == "manifest.json":
                raise OSError("injected manifest error")
            return write(path, value)

        with mock.patch.object(evidence, "save", side_effect=fail_manifest):
            self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())
        status = evidence.read(self.public / "collection-status.json")
        self.assertEqual("failed", status["manifest"])

    def test_corrupt_metadata_keeps_independent_collections(self):
        (self.run / "start.json").write_bytes(b"{")
        self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())
        self.assertTrue((self.public / "jvm/vpn/TEST-Fixture.xml").is_file())

    def test_interrupted_jvm_and_missing_module_keep_existing_artifacts(self):
        (self.run / "jvm-process.json").unlink()
        (self.run / "task-events/engine-finish.json").unlink()
        self.outputs["vpn"] = self.run / "absent"
        self.assertEqual(1, self.finalize())
        modules = evidence.read(self.public / "jvm/validation.json")["modules"]
        self.assertEqual(("interrupted", "missing"), (modules["engine"]["execution"], modules["vpn"]["results"]))
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())

    def test_pcap_copy_error_does_not_publish_incomplete_capture(self):
        copy_file = evidence.shutil.copyfile

        def fail_report(source, target):
            if source == self.run / "pcap/report.txt":
                raise OSError("injected copy error")
            return copy_file(source, target)

        with mock.patch.object(evidence.shutil, "copyfile", side_effect=fail_report):
            self.assertEqual(1, self.finalize())
        self.assertTrue((self.public / "jvm/engine/TEST-Fixture.xml").is_file())
        self.assertEqual(["status.json"], sorted(path.name for path in (self.public / "pcap").iterdir()))

    def test_complete_collection_hashes_status_and_raw_material(self):
        self.assertEqual(0, self.finalize())
        manifest = evidence.read(self.public / "manifest.json")
        files = {item["path"]: item["sha256"] for item in manifest["artifacts"]}
        self.assertEqual(files, {path.relative_to(self.public).as_posix(): wire.digest(path.read_bytes())
                                 for path in self.public.rglob("*") if path.is_file() and path.name != "manifest.json"})

    def test_missing_release_receipt_gates_publication(self):
        (self.run / "pcap/owner-cleanup.json").unlink()
        self.assertEqual(1, self.finalize())
        self.assertFalse((self.public / "pcap/synthetic.pcap").exists())
        self.assertTrue((self.public / "jvm/vpn/TEST-Fixture.xml").is_file())

    def test_foreign_or_unreleased_worker_gates_publication(self):
        source = self.run / "pcap"
        original = evidence.read(source / "worker-cleanup.json")
        for changed in (
            {**original, "identity": {**IDENTITY, "experimentId": "f" * 32}},
            {**original, "captureFdClosed": False},
            {**original, "childCount": 1},
        ):
            with self.subTest(changed=changed):
                evidence.save(source / "worker-cleanup.json", changed)
                owner = evidence.read(source / "owner-cleanup.json")
                owner["workerRecord"] = pcap.owner_module().identity_file(source / "worker-cleanup.json")
                evidence.save(source / "owner-cleanup.json", owner)
                with tempfile.TemporaryDirectory() as destination:
                    result = evidence.collect_pcap(self.run, Path(destination), IDENTITY)
                    self.assertEqual("failed", result["outcome"])
                    self.assertFalse((Path(destination) / "pcap/synthetic.pcap").exists())

    def test_broken_identity_record_can_be_recovered_without_green_status(self):
        (self.run / "identity.json").write_bytes(b"{")
        arguments = ["stage1b-evidence.py", "finalize", str(self.run),
                     "--jvm-step", "success", "--pcap-step", "success"]
        context = {field: value for field, value in IDENTITY.items() if field != "experimentId"}
        with mock.patch.object(sys, "argv", arguments), mock.patch.object(
            evidence, "checkout_identity", return_value=context
        ), mock.patch.object(junit, "RESULTS", self.outputs), mock.patch.object(evidence, "CATALOG", self.catalog):
            self.assertEqual(1, evidence.main())
        status = evidence.read(self.public / "collection-status.json")
        self.assertIn("identity record", status["problems"][0])
        self.assertTrue((self.public / "jvm/engine/TEST-Fixture.xml").is_file())
        self.assertTrue((self.public / "pcap/synthetic.pcap").is_file())


class WorkerReview(unittest.TestCase):
    def test_verified_worker_outputs_are_readable_from_private_staging(self):
        fixture = PcapEvidence("test_success_and_report_matches_capture")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        metadata = fixture.metadata
        offload = metadata["network"]["offload"]
        isolated = {key: value for key, value in metadata["network"].items() if key != "offload"}
        read_offload = "\n".join(f"{key}: {value}" for key, value in offload.items())
        capture_result = "\n".join(metadata["fixtureOutput"]), metadata["startedUs"], metadata["endedUs"], 0
        with mock.patch.object(pcap.platform, "system", return_value="Linux"), mock.patch.object(
            pcap.platform, "release", return_value="synthetic"
        ), mock.patch.object(pcap, "ns_id", return_value="different"), mock.patch.object(
            pcap, "isolation", side_effect=lambda _: isolated.copy()
        ), mock.patch.object(pcap, "capture", return_value=capture_result), mock.patch.object(
            pcap.subprocess, "run"
        ) as commands, mock.patch.object(pcap.subprocess, "check_output", return_value=read_offload), mock.patch.object(
            Path, "chmod", autospec=True
        ) as permissions:
            pcap.worker(fixture.directory, IDENTITY, "parent")
        self.assertEqual(["ip", "cc"], [call.args[0][0] for call in commands.call_args_list])
        self.assertEqual([mock.call(fixture.directory / name, 0o644) for name in pcap.CAPTURE_FILES],
                         permissions.call_args_list)

    def test_parent_uses_only_unshare_and_cleans_private_failed_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "pcap"
            worker_dirs = []

            def reject(command, **kwargs):
                self.assertEqual(["sudo", "-n", "unshare", "--net", "--pid", "--fork", "--kill-child", "--",
                                  "python3", "-B"], command[:10])
                private = Path(command[command.index("--worker") + 1])
                worker_dirs.append(private)
                (private / "synthetic.pcap").write_bytes(b"unverified")
                return subprocess.CompletedProcess(command, 1, "", "denied")

            with mock.patch.object(pcap.platform, "system", return_value="Linux"), mock.patch.object(
                pcap.os, "geteuid", return_value=1000, create=True
            ), mock.patch.object(pcap, "ns_id", return_value="parent"), mock.patch.object(
                pcap.subprocess, "run", side_effect=reject
            ):
                self.assertEqual(1, pcap.run(output, IDENTITY))
            self.assertEqual(["rejected", "status.json"], sorted(path.name for path in output.iterdir()))
            self.assertFalse((output / "synthetic.pcap").exists())
            self.assertEqual((output / "rejected/synthetic.pcap").read_bytes(), b"unverified")
            self.assertFalse(worker_dirs[0].exists())


class AndroidCiContract(unittest.TestCase):
    def setUp(self):
        from importlib.util import module_from_spec, spec_from_file_location

        def load(name):
            spec = spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        self.baseline = load("verify-android-test-results")
        self.scope = load("verify-extended-transport-results")
        self.dex = load("verify-test-apk-dex")

    def instrument(self, methods, *, skipped=False, final=True):
        lines = []
        for i, method in enumerate(methods, 1):
            for code in (1, -3 if skipped else 0):
                lines.extend(f"INSTRUMENTATION_STATUS: {key}={value}" for key, value in {
                    "class": self.scope.APPLICATION_SCOPE_SUITE, "id": "AndroidJUnitRunner",
                    "current": i, "numtests": len(methods), "test": method,
                }.items())
                lines.append(f"INSTRUMENTATION_STATUS_CODE: {code}")
        lines.extend(["INSTRUMENTATION_RESULT: stream=", "OK (2 tests)"])
        if final:
            lines.append("INSTRUMENTATION_CODE: -1")
        return "\n".join(lines)

    def test_exact_baseline_and_disjoint_scope_filter(self):
        selector = self.baseline.selected_methods()
        self.assertEqual(len(selector), 45)
        self.assertEqual(len(set(selector)), 45)
        self.assertTrue(all("#" in method for method in selector))
        extra = self.scope.scope_filter().split(",")
        self.assertEqual(len(extra), 2)
        self.assertFalse(set(selector) & set(extra))
        self.assertEqual(self.baseline.CLASSES[self.scope.APPLICATION_SCOPE_SUITE],
                         ("separatePackageUsesTcpUdpDnsAndHttpsAcrossTwoVpnSessions",))

    def test_scope_accepts_exact_completed_methods(self):
        expected = self.scope.APPLICATION_SCOPE_TESTS
        completed, elapsed = self.scope.read_protocol(self.instrument(sorted(expected)),
                                                       self.scope.APPLICATION_SCOPE_SUITE, expected)
        with tempfile.TemporaryDirectory() as folder:
            xml = Path(folder) / "scope.xml"
            self.scope.write_junit(xml, completed, elapsed, self.scope.APPLICATION_SCOPE_SUITE)
            self.assertEqual(2, self.scope.verify_junit(xml, self.scope.APPLICATION_SCOPE_SUITE, expected)["executed"])

    def test_scope_rejects_missing_extra_initialization_or_incomplete_runner(self):
        expected = self.scope.APPLICATION_SCOPE_TESTS
        methods = sorted(expected)
        for text in (self.instrument(methods[:1]), self.instrument(methods + ["surplus"]),
                     self.instrument([methods[0], "initializationError"]),
                     self.instrument(methods, final=False),
                     self.instrument(methods) + "\nINSTRUMENTATION_ABORTED: process died"):
            with self.subTest(text=text[-70:]), self.assertRaises(ValueError):
                self.scope.read_protocol(text, self.scope.APPLICATION_SCOPE_SUITE, expected)

    def test_scope_rejects_assumption_skip_instead_of_success(self):
        expected = self.scope.APPLICATION_SCOPE_TESTS
        completed, elapsed = self.scope.read_protocol(self.instrument(sorted(expected), skipped=True),
                                                       self.scope.APPLICATION_SCOPE_SUITE, expected)
        with tempfile.TemporaryDirectory() as folder:
            xml = Path(folder) / "scope.xml"
            self.scope.write_junit(xml, completed, elapsed, self.scope.APPLICATION_SCOPE_SUITE)
            with self.assertRaises(ValueError):
                self.scope.verify_junit(xml, self.scope.APPLICATION_SCOPE_SUITE, expected)

    def test_scope_rejects_success_summary_after_one_method_fails(self):
        expected = self.scope.APPLICATION_SCOPE_TESTS
        first, second = sorted(expected)
        prefix, _, result = self.instrument((first, second)).rpartition("INSTRUMENTATION_STATUS_CODE: 0")
        mixed = prefix + "INSTRUMENTATION_STATUS_CODE: -2" + result
        failure = mixed.replace("OK (2 tests)", "FAILURES!!!\nTests run: 2,  Failures: 1")
        completed, _ = self.scope.read_protocol(failure, self.scope.APPLICATION_SCOPE_SUITE, expected)
        self.assertEqual(completed, {first: 0, second: -2})
        with self.assertRaises(ValueError):
            self.scope.read_protocol(mixed, self.scope.APPLICATION_SCOPE_SUITE, expected)

    def test_scope_requires_both_exact_trace_exchanges(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.log"

            def fixture(attempts, length=2048):
                return "".join("TCP_EVENT " + json.dumps({"attempt": a, "connection": a + 1,
                    "event": event, "fixture": "echo", "error": None, "payloadReceived": length,
                    "sent": length}) + "\n" for a in attempts for event in ("handler-start", "first-read", "finish"))

            path.write_text(fixture([0, 1]), encoding="utf-8")
            self.scope.verify_scope_fixture(path)
            for data in ("ready\n", fixture([0]), fixture([0, 1], 2047), fixture([0, 1, 2])):
                with self.subTest(data=data[:30]), self.assertRaises(ValueError):
                    path.write_text(data, encoding="utf-8")
                    self.scope.verify_scope_fixture(path)

    def test_uid_attribution_requires_positive_witnesses_and_no_excluded_exchanges(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "uid-attribution.log"
            valid = "I/AppTransportTest: UID_SCOPE counts=5,2,1,7,0,0,0,0\n"
            path.write_text(valid, encoding="utf-8")
            self.assertEqual(self.scope.verify_scope_uid(path), [5, 2, 1, 7, 0, 0, 0, 0])
            invalid = {
                "missed capture": "", "multiple captures": valid * 2,
                "missing included witness": valid.replace("5,2,1,7", "5,0,1,7"),
                "unexpected excluded exchange": valid.replace("7,0", "7,1"),
                "capture overflow": valid.replace("5,2", "65536,2"),
                "truncated capture": valid[:-3],
            }
            for label, receipt in invalid.items():
                with self.subTest(label=label), self.assertRaises(ValueError):
                    path.write_text(receipt, encoding="utf-8")
                    self.scope.verify_scope_uid(path)

    def test_scope_connection_identifiers_are_positive_integers_and_unique(self):
        events = [
            {"attempt": attempt, "connection": 19 + 8 * attempt, "event": event, "fixture": "echo",
             "error": None, "payloadReceived": length, "sent": length}
            for attempt in (0, 1)
            for event, length in (("handler-start", 0), ("first-read", 512), ("finish", 2048))
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.log"

            def write(records):
                path.write_text("".join(f"TCP_EVENT {json.dumps(record)}\n" for record in records),
                                encoding="utf-8")

            write(events)
            self.scope.verify_scope_fixture(path)

            invalid = {
                "shared": [dict(record, connection=19) for record in events],
                "changed-mid-flow": events[:1] + [dict(events[1], connection=20)] + events[2:],
            }
            for label, value in (("null", None), ("string", "19"), ("float", 19.0), ("boolean", True),
                                 ("array", [19]), ("object", {"id": 19}), ("zero", 0), ("negative", -19)):
                invalid[label] = [dict(record, connection=value) if record["attempt"] == 0 else record
                                  for record in events]
            missing = dict(events[1])
            del missing["connection"]
            invalid["missing"] = events[:1] + [missing] + events[2:]
            for label, records in invalid.items():
                with self.subTest(case=label), self.assertRaises(ValueError):
                    write(records)
                    self.scope.verify_scope_fixture(path)

    def test_dex_checker_reads_actual_dump_format(self):
        from zipfile import ZipFile

        class Dump:
            def __init__(self, descriptor):
                self.stdout = iter((
                    "Class #0 annotations:\n", "Class #0            -\n",
                    "  Class descriptor  : 'LSynthetic;'\n", "  Direct methods    -\n",
                    "  Virtual methods   -\n", "    #0              : (in LSynthetic;)\n",
                    "      name          : 'fromJUnit'\n", f"      type          : '{descriptor}'\n",
                    "      access        : 0x0001 (PUBLIC FINAL)\n",
                ))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def wait(self):
                return 0

        with tempfile.TemporaryDirectory() as folder:
            apk = Path(folder) / "synthetic.apk"
            with ZipFile(apk, "w") as archive:
                archive.writestr("classes.dex", b"fixture not passed to Android")
            methods = {"LSynthetic;": {"fromJUnit"}}
            with mock.patch.object(self.dex.subprocess, "Popen", return_value=Dump("()V")):
                self.dex.inspect(apk, "synthetic", disassemble=True, test_methods=methods)
            with mock.patch.object(self.dex.subprocess, "Popen", return_value=Dump("()Landroid/os/Bundle;")):
                with self.assertRaises(ValueError):
                    self.dex.inspect(apk, "synthetic", disassemble=True, test_methods=methods)

    def test_dex_public_void_instance_methods_required(self):
        key = ("LSynthetic;", "fromJUnit")
        expected = {key[0]: {key[1]}}
        self.dex.verify_test_signatures(expected, {key: [("()V", "0x0001 (PUBLIC)")]})
        for signatures in ([], [("()Landroid/os/Bundle;", "0x0001 (PUBLIC)")],
                           [("()V", "0x0009 (PUBLIC STATIC)")], [("()V", "0x0002 (PRIVATE)")],
                           [("()V", "0x0001 (PUBLIC)")] * 2):
            with self.subTest(signatures=signatures), self.assertRaises(ValueError):
                self.dex.verify_test_signatures(expected, {key: signatures})


def options(**changes):
    return types.SimpleNamespace(**{
        "bind": "127.0.0.1",
        "scope_probes": False,
        "trace_tcp": False,
        "extended": False,
        "https_certificate": None,
        "https_key": None,
        **changes,
    })


class AndroidTransportFixture(unittest.TestCase):
    def test_conflict_after_first_socket_never_announces_ready_and_closes_owned_socket(self):
        with socketserver.UDPServer(("127.0.0.1", 0), fixture.UdpEcho) as foreign:
            original = fixture.bind_server
            owned = []

            def bind(factory, address, port, *args):
                if not owned:
                    server = original(factory, address, 0, *args)
                    owned.append(server)
                    return server
                return original(factory, address, foreign.server_address[1], *args)

            log = io.StringIO()
            with mock.patch.object(fixture, "bind_server", side_effect=bind), redirect_stdout(log):
                with self.assertRaises(OSError):
                    fixture.serve_fixture(options(), threading.Event())
            self.assertEqual(owned[0].socket.fileno(), -1)
            self.assertGreaterEqual(foreign.socket.fileno(), 0)
            self.assertIn("BIND_CONFLICT ", log.getvalue())
            self.assertNotIn("\nready\n", log.getvalue())
            self.assertIn("FIXTURE_RELEASE failed-start-or-io", log.getvalue())

    def test_counter_uses_kernel_port_even_with_old_slot_occupied(self):
        original = fixture.bind_server
        requested = []

        def bind(factory, address, port, *args):
            requested.append(port)
            return original(factory, address, 0, *args)

        with socket.socket() as foreign, mock.patch.object(fixture, "bind_server", side_effect=bind):
            try:
                foreign.bind(("127.0.0.1", 39057))
            except OSError:
                self.skipTest("historical test port already occupied")
            foreign.listen()
            with fixture.servers_for(options(extended=True)) as (servers, counter_port):
                counter = servers[-1]
                self.assertEqual(requested, [39052, 39052, 39053, 39055, 0])
                self.assertNotIn(counter_port, {0, 39056, 39057})
                self.assertIs(counter.long_tcp, servers[-2])
                self.assertEqual(counter.server_address[1], counter_port)
            self.assertTrue(all(server.socket.fileno() == -1 for server in servers))
            self.assertGreaterEqual(foreign.fileno(), 0)

    def test_shutdown_receipt_follows_listener_close(self):
        original = fixture.bind_server
        owned = []

        def bind(factory, address, port, *args):
            server = original(factory, address, 0, *args)
            owned.append(server)
            return server

        stopped = threading.Event()

        class Receipt(io.StringIO):
            def write(self, text):
                result = super().write(text)
                if text == "ready":
                    stopped.set()
                return result

        for initially_stopped in (False, True):
            with self.subTest(initially_stopped=initially_stopped):
                if initially_stopped:
                    stopped.set()
                log = Receipt()
                with mock.patch.object(fixture, "bind_server", side_effect=bind), redirect_stdout(log):
                    fixture.serve_fixture(options(), stopped)
                lines = ["FIXTURE_RELEASE closed"]
                if not initially_stopped:
                    lines.insert(0, "ready")
                self.assertEqual(log.getvalue().splitlines(), lines)
                self.assertTrue(all(server.socket.fileno() == -1 for server in owned))


if __name__ == "__main__":
    unittest.main()
