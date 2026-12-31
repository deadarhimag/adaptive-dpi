"""Run the native candidate using ordinary loopback sockets."""

from contextlib import redirect_stderr
import importlib.util
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("transport_native", Path(__file__).resolve().parents[1]
                                             / "test-lab/transport-native.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class NativeRelayTests(unittest.TestCase):
    def test_inherited_fd_relay_matches_direct_and_rejects_truncation(self):
        result = native.run_native()
        self.assertEqual(result["native"], result["direct"])
        self.assertTrue(result["oversizedDatagramRejected"])
        print(json.dumps(result, sort_keys=True))

    def test_bounded_udp_association_batch_matches_direct_and_releases_fds(self):
        with tempfile.TemporaryDirectory(prefix="adpi-native-associations-") as temp:
            binary = Path(temp) / "relay"
            native.compile_relay("cc", native.HERE / "native-relay.c", binary)
            baseline = native.process_snapshot(native.os.getpid())
            for family in (native.socket.AF_INET, native.socket.AF_INET6):
                for count in (2, 8):
                    with self.subTest(family=family, count=count):
                        direct = native.udp_associations(family, count)
                        self.assertEqual(native.udp_associations(family, count, binary), direct)
                        self.assertEqual(native.process_snapshot(native.os.getpid())["fds"], baseline["fds"])

    def test_exact_oracle_rejects_second_copy_of_last_datagram_in_real_c_child(self):
        source = (native.HERE / "native-relay.c").read_text(encoding="utf-8")
        anchor = "            --count;"
        self.assertEqual(source.count(anchor), 1)
        mutation = ("            if (count == 1 && received == 1200 &&\n"
                    "                send(peers[1 - index].fd, buffer, (size_t)received, 0) != received)\n"
                    "                return 1;\n")
        with tempfile.TemporaryDirectory(prefix="adpi-udp-negative-") as temp:
            mutant = Path(temp) / "mutant.c"
            binary = Path(temp) / "mutant"
            mutant.write_text(source.replace(anchor, mutation + anchor), encoding="utf-8")
            native.compile_relay("cc", mutant, binary)
            for family in (native.socket.AF_INET, native.socket.AF_INET6):
                with self.subTest(family=family), self.assertRaisesRegex(ValueError, "unexpected UDP datagram"):
                    native.cases(binary, families=(family,))

    def test_eight_pair_tcp_batch_relay_preserves_both_directions_and_releases_fds(self):
        result = native.tcp_series(8, False)
        for family, record in result["families"].items():
            with self.subTest(family=family):
                direct, measured = record["direct"], record["native"]
                self.assertEqual(measured["payloadBytes"], direct["payloadBytes"])
                self.assertEqual(len(measured["connectionsEvidence"]), 8)
                self.assertEqual(len(measured["resources"]["openBeforeTraffic"]["relays"]), 8)
                for metric in ("fds", "threads"):
                    self.assertEqual(measured["resources"]["after"][metric], measured["resources"]["before"][metric])
        print(json.dumps(result, sort_keys=True))


    def test_oversized_sanitizer_mutation_is_not_policy_rejection(self):
        source = (native.HERE / "native-relay.c").read_text(encoding="utf-8")
        anchor = '                fputs("fixture: oversized UDP datagram'
        self.assertEqual(source.count(anchor), 1)
        with tempfile.TemporaryDirectory(prefix="adpi-native-sanitize-") as temp:
            path = Path(temp)
            baseline = path / "baseline"
            native.compile_relay("cc", native.HERE / "native-relay.c", baseline, sanitize=True)
            native.oversized_control(baseline)
            mutant = path / "mutant.c"
            mutant.write_text(source.replace(anchor, "                volatile int n = INT_MAX; n += 1;\n" + anchor),
                              encoding="utf-8")
            binary = path / "mutant"
            native.compile_relay("cc", mutant, binary, sanitize=True)
            with redirect_stderr(StringIO()) as diagnostic:
                with self.assertRaisesRegex(ValueError, "unconfirmed oversized UDP rejection"):
                    native.oversized_control(binary)
            self.assertIn("runtime error: signed integer overflow", diagnostic.getvalue())

    def test_repeated_batches_alternate_order_and_release_resources(self):
        result = native.tcp_series(8, False, rounds=4, observe=lambda row: print(json.dumps(row), flush=True))
        for family, samples in result["families"].items():
            with self.subTest(family=family):
                self.assertEqual([sample["order"] for sample in samples],
                                 [["direct", "native"], ["native", "direct"]] * 2)
                for sample in samples:
                    for mode in sample["order"]:
                        record = sample[mode]
                        self.assertEqual(len(record["connectionsEvidence"]), 8)
                        resources = record["resources"]
                        for metric in ("fds", "threads"):
                            self.assertEqual(resources["after"][metric], resources["before"][metric])
        print(json.dumps(result, sort_keys=True))
