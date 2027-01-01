import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "transport-jvm" / "run.py"
spec = importlib.util.spec_from_file_location("transport_lab_runner", script)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


def fixture_rows():
    result = []
    for streams, size in ((1, 16384), (4, 1024)):
        for number in range(1, 6):
            first = "blocking-control" if number % 2 else "nio-candidate"
            second = "nio-candidate" if number % 2 else "blocking-control"
            for position, variant in ((1, first), (2, second)):
                result.append({"streams": streams, "bytesPerOperation": size, "round": number, "position": position,
                               "variant": variant, "seed": 86141, "operationsPerStream": 64, "warmupsPerStream": 24,
                               "inputSha256": lab.expected_digest(streams, size), "wallNanos": 2400, "closeNanos": 126,
                               "relayWorkers": 1, "fixtureWorkers": 2*streams, "threadsBefore": 3, "threadsAfter": 3,
                               "heapBefore": 3391, "heapActive": 4400, "heapAfter": 4010,
                               "relayWorkersAfter": 0, "fixtureWorkersAfter": 0,
                               "samplesNanos": [list(range(10, 74)) for _ in range(streams)]})
    return result


class TransportLabEvidenceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    def parse(self, rows, scale=False):
        body = "\n".join("SAMPLE\t"+json.dumps(row) for row in rows)
        (self.path/("scale.stdout" if scale else "measure.stdout")).write_text(body+"\n", encoding="utf-8")
        lab.parse_measurements(self.path, scale=scale)
        return json.loads((self.path/"comparison.json").read_bytes())

    def test_complete_matrix_recomputes_median_p95_and_keeps_raw_rows(self):
        rows = fixture_rows()
        groups = self.parse(rows)
        self.assertEqual(len(groups), 4)
        self.assertEqual(json.loads((self.path/"raw-measurements.json").read_bytes()), rows)
        self.assertTrue(all(row["medianRoundOperationNanos"] == 41.5 for row in groups))
        self.assertTrue(all(row["medianRoundP95Nanos"] == 70 for row in groups))

    def test_wrong_order_duplicate_or_missing_round_cannot_qualify(self):
        rows = fixture_rows()
        variants = [list(reversed(rows)), rows[:-1], [rows[0], rows[0], *rows[2:]]]
        for variant in variants:
            with self.subTest(length=len(variant)), self.assertRaises(ValueError):
                self.parse(variant)

    def test_consistent_but_wrong_inputs_cannot_qualify(self):
        rows = fixture_rows()
        for row in rows:
            row["inputSha256"] = "0"*64
        with self.assertRaisesRegex(ValueError, "input digest"):
            self.parse(rows)

    def test_resource_failure_or_missing_measurement_cannot_qualify(self):
        for key, value in (("wallNanos", -1), ("closeNanos", 0), ("relayWorkers", -1),
                           ("heapActive", -1), ("fixtureWorkersAfter", 1), ("relayWorkersAfter", False)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                rows = fixture_rows()
                rows[-1][key] = value
                self.parse(rows)
        rows = fixture_rows()
        del rows[0]["heapAfter"]
        with self.assertRaises(KeyError):
            self.parse(rows)

    def test_case_roster_refuses_an_equal_count_with_a_substitution(self):
        records = ["CASE\t"+adapter+"\t"+case+"\tpass" for case in sorted(lab.CASES) for adapter in lab.VARIANTS]
        path = self.path/"check.stdout"
        path.write_text("\n".join(records)+"\n", encoding="utf-8")
        lab.check_cases(self.path)
        records[-1] = records[0]
        path.write_text("\n".join(records)+"\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing or duplicated"):
            lab.check_cases(self.path)


    def scaled_fixture(self):
        base = fixture_rows()[0]
        rows = []
        # Two reduced scripted rounds. Expected order is enumerated independently.
        schedule = [(1, False, v) for v in lab.VARIANTS] + [(1, True, v) for v in lab.VARIANTS]
        schedule += [(2, True, v) for v in reversed(lab.VARIANTS)] + [(2, False, v) for v in reversed(lab.VARIANTS)]
        for index, (round_id, observe, variant) in enumerate(schedule):
            rows.append({**base, "variant": variant, "round": round_id, "position": index % 2 + 1,
                         "operationsPerStream": 8, "warmupsPerStream": 2, "observations": observe, "paceMillis": 0,
                         "samplesNanos": [[10, 20, 30, 40, 50, 60, 70, 80]],
                         "processCpuNanos": 500, "relayCpuNanos": None})
        return rows

    def test_scale_separates_observation_controls_and_preserves_cpu_availability(self):
        with patch.object(lab, "SCALE_LOADS", ((1, 16384, 8, 2, False, 0, 2), (1, 16384, 8, 2, True, 0, 2))):
            groups = self.parse(self.scaled_fixture(), scale=True)
        self.assertEqual(len(groups), 4)
        self.assertTrue(all(len(group["rounds"]) == 2 for group in groups))
        sample = groups[0]["rounds"][0]
        self.assertEqual((sample["firstQuarterP95Nanos"], sample["lastQuarterP95Nanos"]), (20, 80))
        self.assertEqual(sample["processCpuNanos"], 500)
        self.assertIsNone(sample["relayCpuNanos"])

    def test_scale_rejects_wrong_observation_mode_and_impossible_counters(self):
        with patch.object(lab, "SCALE_LOADS", ((1, 16384, 8, 2, False, 0, 2), (1, 16384, 8, 2, True, 0, 2))):
            for key, value in (("observations", True), ("paceMillis", 1), ("processCpuNanos", -1),
                               ("relayCpuNanos", False), ("wallNanos", 1)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    rows = self.scaled_fixture()
                    rows[0][key] = value
                    self.parse(rows, scale=True)


    def test_active_frame_identity_and_mutations(self):
        first = lab.operation_frame(1, 2, 0, 20)
        self.assertEqual(first.hex(), "00000001000000020000000000000014b8bfc6cd")
        self.assertEqual(5, len({first, lab.operation_frame(0, 2, 0, 20), lab.operation_frame(1, 3, 0, 20),
                                 lab.operation_frame(1, 2, 1, 20), lab.operation_frame(1, 2, 0, 21)}))

    def test_active_row_rejects_wrong_workload_and_refusals(self):
        profile = ("control", 2, 1, 32, 4, 0, True)
        row = dict(profile="control", connections=2, active=1, size=32, waves=4, paceMs=0, observation=True,
                   variant="blocking-control", round=1, seed=14073, warmupWaves=4, sha256=lab.active_digest(2, 1, 32, 4),
                   waveSizes=[1]*4, fixtureWorkers=16, relayWorkers=6, relayWorkersAfter=0, cancelled=True,
                   sessionRefusals=0, workerRefusals=0, wallNanos=100, closeNanos=10, samplesNanos=[6, 7, 8, 9],
                   heapActive=10, heapBefore=5, heapAfter=8, processCpuNanos=30, relayCpuNanos=None,
                   observerAccepted=4, observerDropped=4, observerConsumed=4)
        result = lab.verify_active_row(row, profile, "blocking-control", 1)
        self.assertEqual(result["payloadBytes"], 256)
        self.assertEqual(result["rttP99Nanos"], 9)
        for key, value in (("sha256", "0"*64), ("samplesNanos", [6, 7, 8]), ("waveSizes", [1]*3+[0]),
                           ("sessionRefusals", 1), ("workerRefusals", 1), ("observerConsumed", 3),
                           ("relayWorkersAfter", 1), ("cancelled", False), ("observerDropped", 0),
                           ("round", True), ("workerRefusals", False), ("waveSizes", [True]*4)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.verify_active_row({**row, key:value}, profile, "blocking-control", 1)

    def test_active_resources_reject_substituted_summary_and_primary_records(self):
        identity = dict(profile="tcp500-mixed", variant="blocking-control", round=1)
        row = dict(**identity, relayWorkers=1002, relayWorkersAfter=0, heapBefore=5, heapActive=10,
                   heapAfter=8, processCpuNanos=30, relayCpuNanos=None, wallNanos=100, closeNanos=10)
        proof = dict(**identity, activeWorkers=list(range(1, 1003)), afterWorkers=[], fixtureLanes=8,
                     processCpuStart=90, processCpuEnd=120, relayCpuStart=None, relayCpuEnd=None,
                     heapUsed=[5, 10, 8], intervals=[100, 10])
        lab.verify_active_resources(row, proof)
        for key, value in (("relayWorkers", 1), ("heapAfter", 9), ("closeNanos", 11), ("processCpuNanos", 31)):
            with self.subTest(summary=key), self.assertRaises(ValueError):
                lab.verify_active_resources({**row, key: value}, proof)
        for key, value in (("round", True), ("variant", "nio-candidate"), ("activeWorkers", [1]*1002),
                           ("heapUsed", [5, 10, False]), ("relayCpuStart", False)):
            with self.subTest(primary=key), self.assertRaises(ValueError):
                lab.verify_active_resources(row, {**proof, key: value})

    def test_timeline_checks_wave_alignment_and_retains_bad_host_rounds(self):
        unit = 1_000_000_000
        base = 100 * unit
        row = {"round": 1, "variant": "direct", "waveSizes": [1, 2], "paceMs": 310,
               "wallNanos": unit, "samplesNanos": [4, 30_000_000, 2]}
        proof = {"idle": {"wallNanos": 5 * unit}, "timeline": {
            "utcStart": base, "utcEnd": base + unit, "before": [1, 2, 3],
            "waves": [[3, 10, 1, 2, 3], [400_000_000, 500_000_000, 2, 5, 6]]}}
        samples = [[base + i * unit, (10 + i) * unit, 100 + i, 1000 + 10 * i, 1]
                   for i in range(-6, 3)]
        trace = lab.timeline.verify_timeline(row, proof)
        verdict = lab.timeline.qualify(row, proof, lab.timeline.host_intervals(samples), trace)
        self.assertTrue(verdict["usable"])
        self.assertEqual(verdict["waves"][1]["atLeast25ms"], 1)
        self.assertEqual(verdict["waves"][1]["jvmCounterDelta"], [1, 3, 3])
        self.assertEqual(verdict["hostActive"]["maxPercent"], 90)
        # Removing intervening points creates a clock/coverage failure, with raw samples retained.
        broken = samples[:2] + samples[6:]
        verdict = lab.timeline.qualify(row, proof, lab.timeline.host_intervals(broken), trace)
        self.assertEqual(verdict["exclusionReasons"], ["host-coverage-gap"])
        reappeared = samples + [[utc, mono + 9 * unit, idle + 9, total + 90, duration]
                               for utc, mono, idle, total, duration in samples]
        verdict = lab.timeline.qualify(row, proof, lab.timeline.host_intervals(reappeared), trace)
        self.assertEqual(verdict["exclusionReasons"], ["host-coverage-gap"])
        shifted = {**proof, "timeline": {**proof["timeline"], "utcEnd": base + 2 * unit}}
        verdict = lab.timeline.qualify(row, shifted, lab.timeline.host_intervals(samples), trace)
        self.assertEqual(verdict["exclusionReasons"], ["jvm-clock-drift"])
        for invalid in ([[3, 10, 1, 2, 3]],
                        [[3, 10, 1, 2, 3], [400_000_000, 400_000_001, 2, 5, 6]],
                        [[3, 10, 1, 2, 3], [400_000_000, 500_000_000, 0, 5, 6]]):
            with self.subTest(waves=invalid), self.assertRaises(ValueError):
                lab.timeline.verify_timeline(row, {"timeline": {**proof["timeline"], "waves": invalid}})

    def test_idle_scale_requires_verified_collection_and_positive_opening(self):
        proof = {"timeline": {"utcStart": 50_000_000_001}, "idle": {"wallNanos": 4},
                 "intervals": [3, 5], "idleScale": {
            "openNanos": 15, "idleUtcStart": 5_000_000_000, "idleUtcEnd": 50_000_000_000,
            "baseline": [20, 10, 1, 2], "afterClose": [40, 15, 2, 3],
            "heapWindow": {"resetEnd": 8, "openStart": 10, "cleanupEnd": 40, "sampleEnd": 45,
                           "reset": [["QQ", True, 12, 13], ["Qg", True, 10, 20]],
                           "final": [["Qg", False, 14, 31], ["QQ", False, 25, 27]]}}}
        result = lab.verify_idle_scale(proof)
        self.assertEqual((result["closedMinusBaselineBytes"], result["sumHeapPoolPeakUpperBound"]), (5, 58))
        sample = proof["idleScale"]
        sample["afterClose"] = [40, 15, 2, 2]
        self.assertIsNone(lab.verify_idle_scale(proof)["closedMinusBaselineBytes"])
        for key, value in (("openNanos", 0), ("heapWindow", [0]),
                           ("afterClose", [40, 15, 3, 2]), ("idleUtcEnd", 51_000_000_000)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.verify_idle_scale({**proof, "idleScale": {**sample, key: value}})
        window = sample["heapWindow"]
        short = {**sample, "heapWindow": {**window, "cleanupEnd": 26}}
        with self.assertRaisesRegex(ValueError, "heap window boundaries"):
            lab.verify_idle_scale({**proof, "idleScale": short})
        for patch in ({"resetEnd": 11}, {"sampleEnd": 25},
                      {"final": [["QQ", False, 0, 0]]},
                      {"final": [["QQ", False, 12, 27], ["Qw", False, 17, 31]]},
                      {"final": [["QQ", False, 12, 27], ["QQ", False, 17, 31]]},
                      {"final": [["QQ", False, 28, 27], ["Qg", False, 17, 31]]},
                      {"final": [["QQ", False, 11, 12], ["Qg", False, 17, 31]]}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                lab.heap_peak_upper_bound({**window, **patch}, sample["openNanos"])
        only_one = {**window, "reset": [window["reset"][0]], "final": [window["final"][1]]}
        self.assertEqual(lab.heap_peak_upper_bound(only_one, 15), 27)
        denied = {**only_one, "reset": [["QQ", False, 12, 13]]}
        self.assertIsNone(lab.heap_peak_upper_bound(denied, 15))
        self.assertIsNone(lab.heap_peak_upper_bound({**only_one, "final": [["QQ", False, None, None]]}, 15))
        old = {key: value for key, value in sample.items() if key != "heapWindow"}
        old["heapPoolPeaks"] = [0]
        with self.assertRaises(ValueError):
            lab.verify_idle_scale({**proof, "idleScale": old})
        self.assertIsNone(lab.verify_idle_scale({**proof, "idleScale": old},
                                                legacy_idle_heap=True)["sumHeapPoolPeakUpperBound"])

    def test_series_rejects_evidence_moved_to_a_different_round_file(self):
        for ceiling, repeats, historical in ((500, 1, False), (500, 2, True), (128, 2, False)):
            with self.assertRaisesRegex(ValueError, "requires two complete resource-backed rounds"):
                lab.validate_active(self.path, ceiling, repeats, focused_500=True, historical=historical)
        (self.path / "active-1.stdout").write_text('ACTIVE\t{"round":2}\n', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "belongs to another round file"):
            lab.validate_active(self.path, 32, 2, series=True)
        (self.path / "active-1.stdout").write_text(
            'ACTIVE\t{"round":1}\nACTIVE_RESOURCES\t{"round":2}\n', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "belongs to another round file"):
            lab.validate_active(self.path, 32, 2, series=True)

    def test_idle_proof_rejects_short_or_inconsistent_resource_window(self):
        proof = dict(processCpuStart=120, relayCpuStart=80, heapUsed=[10, 12, 9],
                     idle=dict(wallNanos=5_000_000_000, processCpuStart=90, relayCpuStart=60,
                               heapAndGc=[11, 12, 13, 0, 1, 1]))
        result = lab.verify_idle(proof)
        self.assertEqual((result["processCpuNanos"], result["relayCpuNanos"]), (30, 20))
        for key, value in (("wallNanos", 4_900_000_000), ("processCpuStart", 130),
                           ("relayCpuStart", True), ("heapAndGc", [11, 12, 13, 3, 2, 3]),
                           ("heapAndGc", [11, 99, 13, 1, 2, 3])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.verify_idle({**proof, "idle": {**proof["idle"], key: value}})

    def test_active_matrix_requires_resources_in_order(self):
        profile = ("control", 32, 1, 32, 4, 0, False)
        rows = [dict(profile="control", connections=32, active=1, size=32, waves=4, paceMs=0, observation=False,
                     variant=variant, round=1, seed=14073, warmupWaves=4, sha256=lab.active_digest(32, 1, 32, 4),
                     waveSizes=[1]*4, fixtureWorkers=16, relayWorkers=1, relayWorkersAfter=0, cancelled=True,
                     sessionRefusals=0, workerRefusals=0, wallNanos=100, closeNanos=10, samplesNanos=[6, 7, 8, 9],
                     heapActive=10, heapBefore=5, heapAfter=8, processCpuNanos=30, relayCpuNanos=None,
                     observerAccepted=0, observerDropped=0, observerConsumed=0) for variant in lab.VARIANTS]
        proofs = [dict(profile="control", variant=variant, round=1, activeWorkers=[1], afterWorkers=[],
                       fixtureLanes=8, processCpuStart=90, processCpuEnd=120, relayCpuStart=None,
                       relayCpuEnd=None, heapUsed=[5, 10, 8], intervals=[100, 10]) for variant in lab.VARIANTS]

        def write_records(primary):
            lines = ["ACTIVE\t" + json.dumps(row) for row in rows]
            lines.extend("ACTIVE_RESOURCES\t" + json.dumps(proof) for proof in primary)
            (self.path / "active-1.stdout").write_text("\n".join(lines), encoding="utf8")

        with patch.object(lab, "ACTIVE_PROFILES", (profile,)):
            write_records(proofs)
            self.assertEqual(len(lab.validate_active(self.path, 32, 1)), 2)
            for invalid in (proofs[:1], proofs[::-1], [proofs[0], proofs[0]], [None, proofs[1]]):
                write_records(invalid)
                with self.assertRaises(ValueError):
                    lab.validate_active(self.path, 32, 1)
            write_records([])
            self.assertEqual(len(lab.validate_active(self.path, 32, 1, historical=True)), 2)

    def test_capacity_rejects_mixed_up_connection_rungs(self):
        for variant in lab.VARIANTS:
            row = dict(variant=variant, connections=32, fixtureWorkers=0, relayWorkers=10,
                       relayWorkersAfter=0, wallNanos=10, closeNanos=1, sha256=lab.capacity_digest(32))
            (self.path / f"capacity-{variant}.stdout").write_text(f"OCCUPIED\t{variant}\t32\t10\nCAPACITY\t"+json.dumps(row)+"\n",
                                                                         encoding="utf8")
        self.assertEqual(2, len(lab.validate_capacity(self.path, 32)))
        with self.assertRaisesRegex(ValueError, "capacity rung"):
            lab.validate_capacity(self.path, 128)


    def test_workload_refuses_forged_occupation_and_duplicate_fields(self):
        for variant in lab.VARIANTS:
            row = dict(variant=variant, connections=32, fixtureWorkers=0, relayWorkers=10,
                       relayWorkersAfter=0, wallNanos=10, closeNanos=1, sha256=lab.capacity_digest(32))
            path = self.path / f"capacity-{variant}.stdout"
            path.write_text(f"OCCUPIED\t{variant}\t32\t11\nCAPACITY\t"+json.dumps(row)+"\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "occupation"):
            lab.validate_capacity(self.path, 32)
        raw = path.read_text(encoding="utf8")
        path.write_text(raw.replace('"closeNanos": 1', '"closeNanos": -1, "closeNanos": 1'), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "duplicate workload field"):
            lab.validate_capacity(self.path, 32)
