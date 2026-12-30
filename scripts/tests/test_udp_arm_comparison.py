
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


LAB = Path(__file__).resolve().parents[1] / "test-lab"
with patch.object(sys, "path", [str(LAB), *sys.path]):
    SPEC = importlib.util.spec_from_file_location("udp_arm_comparison", LAB / "udp-arm-comparison.py")
    udp = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(udp)


def report():
    windows = []
    for family, count, number, arm in udp.planned():
        operations = []
        for step in range(len(udp.vectors(0))):
            for association in range(count):
                request, response = udp.vectors(association)[step]
                operations.append({
                    "association": association, "step": step, "rttNs": 1,
                    "request": udp.hev.native.verify_payload(request, request),
                    "response": udp.hev.native.verify_payload(response, response),
                })
        sockets = count * (4 if arm == "framed" else 2)
        windows.append({
            "family": family, "associations": count, "round": number, "arm": arm,
            "wallNs": len(operations) + 1, "exchangeCpuNs": 5, "operations": operations,
            "socketEndpoints": sockets, "closedEndpoints": sockets, "quiet": True,
            "before": {"cpuNs": 10, "pythonThreads": 1, "process": {"rssKiB": 32, "threads": 1, "fds": 4}},
            "active": {"cpuNs": 20, "pythonThreads": 1, "process": {"rssKiB": 35, "threads": 1, "fds": 4 + sockets}},
            "after": {"cpuNs": 30, "pythonThreads": 1, "process": {"rssKiB": 32, "threads": 1, "fds": 4}},
        })
    return {"schema": 2, "platform": "Linux", "boundary": "loopback-udp-with-optional-framing-hop",
            "windows": windows, "negativeControls": {name: "rejected" for name in udp.CONTROL_NAMES}}


class UdpReplayTests(unittest.TestCase):
    def setUp(self):
        self.report = report()

    def test_accepts_complete_current_and_legacy_linux_evidence(self):
        udp.verify_report(self.report)
        legacy = deepcopy(self.report)
        legacy["schema"] = 1
        del legacy["platform"]
        udp.verify_report(legacy)

    def test_rejects_missing_negative_controls(self):
        missing = deepcopy(self.report)
        del missing["negativeControls"]
        with self.assertRaisesRegex(ValueError, "negative controls"):
            udp.verify_report(missing)
        del self.report["negativeControls"]["extra-empty-datagram"]
        with self.assertRaisesRegex(ValueError, "negative controls"):
            udp.verify_report(self.report)

    def test_rejects_impossible_exchange_cpu(self):
        self.report["windows"][0]["exchangeCpuNs"] = 10**19
        with self.assertRaisesRegex(ValueError, "CPU"):
            udp.verify_report(self.report)

    def test_rejects_missing_linux_samples_in_current_and_legacy_evidence(self):
        for row in self.report["windows"]:
            for name in ("before", "active", "after"):
                row[name]["process"] = None
        with self.assertRaisesRegex(ValueError, "process resource"):
            udp.verify_report(self.report)
        self.report["schema"] = 1
        del self.report["platform"]
        with self.assertRaisesRegex(ValueError, "process resource"):
            udp.verify_report(self.report)

    def test_accepts_non_linux_run_with_explicit_platform(self):
        self.report["platform"] = "Windows"
        for row in self.report["windows"]:
            for name in ("before", "active", "after"):
                row[name]["process"] = None
        udp.verify_report(self.report)


if __name__ == "__main__":
    unittest.main()
