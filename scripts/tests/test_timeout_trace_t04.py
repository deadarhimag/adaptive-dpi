"""Адресные контроли T04. Фикстуры содержат ожидаемые результаты независимо от CLI."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import timeout_trace_t04 as t04

CASES = json.loads((Path(__file__).parent / "fixtures/t04/cases.json").read_text(encoding="utf-8"))
BY_ID = {case["id"]: case["trace"] for case in CASES}


class TimeoutTraceT04Test(unittest.TestCase):
    def test_addressed_cases(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                report = t04.classify(case["trace"])
                self.assertEqual({key: report[key] for key in case["expected"]}, case["expected"])
                self.assertEqual(report["scope"], case["trace"]["scope"])

    def test_event_array_order_has_no_meaning(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                trace = deepcopy(case["trace"])
                trace["events"].reverse()
                self.assertEqual(t04.classify(trace), t04.classify(case["trace"]))

    def test_removing_cross_clock_anchor_removes_attribution(self):
        trace = deepcopy(BY_ID["T04-TCP-01"])
        next(event for event in trace["events"] if event["id"] == "handoff")["after"] = []
        report = t04.classify(trace)
        self.assertEqual((report["status"], report["reason"], report["first"]),
                         ("UNKNOWN", "OBSERVATION_GAP", None))
        self.assertEqual(report["missing_coverage"], ["FIXTURE"])

    def test_distinct_origins_and_rebased_ticks_change_no_conclusions(self):
        trace = deepcopy(BY_ID["T04-TCP-05"])
        for event in trace["events"]:
            if event["clock"] == "host":
                event["tick"] += 200_000
        self.assertEqual(t04.classify(trace), t04.classify(BY_ID["T04-TCP-05"]))

    def test_lost_stop_is_not_a_certified_pre_stop_event(self):
        trace = deepcopy(BY_ID["T04-UDP-07"])
        trace["events"] = [event for event in trace["events"] if event["kind"] != "stop"]
        report = t04.classify(trace)
        self.assertEqual((report["reason"], report["first"], report["unordered_to_stop"]),
                         ("STOP_UNOBSERVED", None, ["relay"]))

    def test_preceding_coverage_is_insufficient(self):
        trace = deepcopy(BY_ID["T04-UDP-07"])
        next(event for event in trace["events"] if event["id"] == "c-hev")["tick"] = 49
        report = t04.classify(trace)
        self.assertEqual((report["reason"], report["missing_coverage"]), ("OBSERVATION_GAP", ["HEV"]))

    def test_protocol_mismatch_is_invalid(self):
        trace = deepcopy(BY_ID["T04-UDP-01"])
        trace["scope"]["protocol"] = "TCP"
        with self.assertRaisesRegex(ValueError, "Таймер вне протокола"):
            t04.classify(trace)

    def test_duplicate_event_is_invalid(self):
        trace = deepcopy(BY_ID["T04-TCP-01"])
        trace["events"].append(trace["events"][0])
        with self.assertRaisesRegex(ValueError, "повторный ID"):
            t04.classify(trace)

    def test_link_must_refer_to_event_in_this_trace(self):
        trace = deepcopy(BY_ID["T04-TCP-01"])
        trace["events"][0]["after"].append("different-run")
        with self.assertRaisesRegex(ValueError, "за пределы следа"):
            t04.classify(trace)

    def test_contradictory_anchor_is_invalid(self):
        trace = deepcopy(BY_ID["T04-TCP-01"])
        next(event for event in trace["events"] if event["id"] == "relay")["after"] = ["hev"]
        with self.assertRaisesRegex(ValueError, "противоречит следу"):
            t04.classify(trace)

    def test_scope_and_events_reject_extra_fields(self):
        for target in ("scope", "event"):
            with self.subTest(target=target):
                trace = deepcopy(BY_ID["T04-TCP-01"])
                obj = trace["scope"] if target == "scope" else trace["events"][0]
                obj["extra"] = "synthetic"
                with self.assertRaisesRegex(ValueError, "Неверные поля"):
                    t04.classify(trace)

    def test_cli_round_trip_and_rejects_tampered_report_or_input(self):
        with tempfile.TemporaryDirectory() as work:
            trace = Path(work) / "trace.json"
            trace.write_text(json.dumps(BY_ID["T04-UDP-04"]), encoding="utf-8")
            cmd = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "timeout_trace_t04.py"), str(trace)]
            result = subprocess.run(cmd, capture_output=True, check=True)
            data = json.loads(result.stdout)
            self.assertEqual(data["trace_sha256"], sha256(trace.read_bytes()).hexdigest())
            claimed = Path(work) / "report.json"
            claimed.write_bytes(result.stdout)
            check = cmd + ["--check-report", str(claimed)]
            self.assertEqual(subprocess.run(check, capture_output=True).returncode, 0)
            trace.write_bytes(trace.read_bytes() + b"\n")
            self.assertEqual(subprocess.run(check, capture_output=True).returncode, 2)
            trace.write_text(json.dumps(BY_ID["T04-UDP-04"]), encoding="utf-8")
            data["after_stop"] = []
            claimed.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(subprocess.run(check, capture_output=True).returncode, 2)
            trace.write_text('{"schema":"t04-trace-v1","schema":"t04-trace-v1","events":[]}', encoding="utf-8")
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
