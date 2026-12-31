"""Synthetic HEV/JVM checkpoint controls. All process launches are replaced."""
from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_runner as runner


CHECKS = list(runner.HEV_JVM_CHECKS)
BASE = {"commit": "a" * 40, "tree": "b" * 40, "status": "",
        "sourceArchiveSha256": "c" * 64, "sourceManifestSha256": "d" * 64}
TOOLS = {"os": "Linux", "abi": "x86_64", "privileged": False, "tunDevice": True,
         "tools": {"python": {"present": True, "ready": True}}}


class HevJvmPlanControls(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.output = self.root / "run"
        inputs = self.root / "approved.txt"
        inputs.write_text("approved fixture", encoding="ascii")
        self.inputs = inputs
        self.args = ["--snapshot", "synthetic.zip", "synthetic.json", BASE["commit"], BASE["tree"],
                     BASE["sourceArchiveSha256"], BASE["sourceManifestSha256"],
                     "--hev-build", "synthetic-hev", "--hev-build-sha256", "e"*64,
                     "--jvm-build", "synthetic-jvm", "--jvm-build-sha256", "f"*64]
        self.environment = {runner.HEV_JVM_INPUTS: json.dumps(self.args)}
        self.catalog = [dict(id=key, kind=runner.HEV_JVM_KIND, target=runner.HEV_JVM_TARGET,
                             arm=arm, needs=["python"], systems=["Linux"], permission="fixture")
                        for key, arm in runner.HEV_JVM_CHECKS.items()]
        self.independent = "CHECK-INDEPENDENT"
        self.catalog.append(dict(id=self.independent, kind="unittest", target="fixture.py",
                                 needs=["python"], systems=["Linux"]))
        self.launched = []
        self.failure = None
        self.cleanup = "released"
        self.changed_inputs = False
        self.foreign_receipt = False
        self.contrast_code = 0
        self.change_prior_evidence = False
        self.preflight_command = None
        for name, result in (("invocation_environment", (BASE, TOOLS, None)),
                             ("source_revision", BASE), ("checkpoint_owner_gone", True)):
            stack.enter_context(patch.object(runner, name, return_value=result))
        stack.enter_context(patch.object(runner.platform, "system", return_value="Linux"))
        stack.enter_context(patch.object(runner, "execute", side_effect=self.execute))
        stack.enter_context(patch.object(runner.subprocess, "run", side_effect=self.verify))
        original = runner.scenario_outcome

        def outcome(check, *args, **kwargs):
            if check["id"] == self.independent:
                self.launched.append(self.independent)
                return {"status": "passed", "execution": {"status": "passed"}, "collection": {"status": "complete"}}
            return original(check, *args, **kwargs)

        stack.enter_context(patch.object(runner, "scenario_outcome", side_effect=outcome))

    def verify(self, command, **_):
        if command[3] == "--verify-inputs":
            self.preflight_command = command
            return SimpleNamespace(returncode=0)
        self.assertEqual(command[3], "--verify-cleanup")
        capsule = Path(command[4])
        expected = json.loads(command[command.index("--identity") + 1])
        return SimpleNamespace(returncode=int(runner.read(capsule / "status.json")["identity"] != expected))

    def execute(self, command, log, _):
        log.write_text("synthetic replay\n", encoding="ascii")
        mode = command[3]
        if mode == "--verify-contrasts":
            self.assertEqual([Path(name).parent.name for name in command[4:10]], CHECKS)
            self.assertEqual(command[10:], self.args)
            return self.contrast_code, False, None
        capsule = Path(command[4])
        identity = json.loads(command[command.index("--identity") + 1])
        key = capsule.parent.name
        self.assertEqual((identity["seriesPosition"], identity["arm"]),
                         (key, runner.HEV_JVM_CHECKS[key]))
        if mode == "--verify-attempt":
            self.assertEqual(runner.read(capsule / "status.json")["identity"], identity)
            return 0, False, None
        self.assertEqual(mode, "--execute-reviewed")
        self.assertEqual(command[9:], self.args)
        self.launched.append((key, identity["checkpointAttempt"]))
        capsule.mkdir()
        failure = key == self.failure
        result = ("preparation_error" if self.cleanup == "not_started" else "failed") if failure else "passed"
        runner.save(capsule / "status.json", {"identity": identity, "outcome": result, "problem": None})
        if not failure or self.cleanup != "unconfirmed":
            receipt = dict(identity, checkpointAttempt="0"*32) if failure and self.foreign_receipt else identity
            runner.save(capsule / "owner-cleanup.json", {"identity": receipt, "state": self.cleanup if failure else "released"})
        if self.changed_inputs:
            self.inputs.write_text("foreign fixture", encoding="ascii")
        if self.change_prior_evidence and key == CHECKS[-2]:
            (self.output / CHECKS[0] / "process.log").write_text("foreign receipt", encoding="ascii")
        return int(failure), False, None

    def host(self, *, resume=False, preflight=False):
        return runner.run(self.catalog, {x["id"] for x in self.catalog}, self.output, self.environment,
                          profile="host", allow_lab_tun=True, source=object(), checkpoint_inputs=(self.inputs,),
                          resume=resume, checkpoint_preflight=preflight)

    def test_registered_matrix_is_complete_ordered_and_bound(self):
        doc = runner.read(runner.CATALOG)
        plan = runner.lab_plan(doc, "host")
        self.assertEqual([(x["id"], x["arm"]) for x in plan if x["kind"] == runner.HEV_JVM_KIND],
                         list(runner.HEV_JVM_CHECKS.items()))
        dropped = deepcopy(doc)
        dropped["labProfiles"]["host"].remove(CHECKS[0])
        with self.assertRaisesRegex(ValueError, "missing"):
            runner.lab_plan(dropped, "host")
        wrong = deepcopy(doc)
        next(x for x in wrong["checks"] if x["id"] == CHECKS[0])["arm"] = "nio"
        with self.assertRaisesRegex(ValueError, "invalid"):
            runner.lab_plan(wrong, "host")
        moved = deepcopy(doc)
        rows = moved["checks"]
        a, b = [next(i for i, row in enumerate(rows) if row["id"] == key) for key in CHECKS[:2]]
        rows[a], rows[b] = rows[b], rows[a]
        with self.assertRaisesRegex(ValueError, "reordered"):
            runner.lab_plan(moved, "host")

    def test_targeted_runner_cannot_launch_series_without_host_checkpoint(self):
        self.assertEqual(runner.run_checks(self.catalog, set(CHECKS), self.output, self.environment,
                                           allow_lab_tun=True, source=object()), 1)
        self.assertEqual(self.launched, [])
        self.assertEqual([x["status"] for x in runner.read(self.output / "summary.json")["checks"][:6]],
                         ["authorization_required"] * 6)

    def test_preflight_executes_only_input_validator(self):
        self.assertEqual(self.host(preflight=True), 0)
        self.assertEqual(self.preflight_command[3:], ["--verify-inputs", *self.args])
        self.assertEqual(self.launched, [])
        self.assertFalse(self.output.exists())

    def test_complete_comparison_records_six_distinct_attempts(self):
        self.assertEqual(self.host(), 0)
        self.assertEqual(self.launched[-1], self.independent)
        self.assertEqual([key for key, _ in self.launched[:-1]], CHECKS)
        self.assertEqual(len({token for _, token in self.launched[:-1]}), 6)
        self.assertTrue((self.output / CHECKS[-1] / "contrasts.json").is_file())
        self.assertEqual(self.host(resume=True), 0)
        self.assertEqual(len(self.launched), 7)

    def test_failed_or_foreign_receipts_control_continuation(self):
        self.failure = CHECKS[1]
        for cleanup, foreign in (("not_started", False), ("released", False), ("released", True), ("unconfirmed", False)):
            with self.subTest(cleanup=cleanup, foreign=foreign):
                self.output = self.root / f"{cleanup}-{foreign}"
                self.launched.clear()
                self.cleanup, self.foreign_receipt = cleanup, foreign
                self.assertEqual(self.host(), 1)
                summary = runner.read(self.output / "summary.json")
                phase = summary["checks"][1]
                self.assertEqual(phase["status"], "preparation_error" if cleanup == "not_started" else "failed")
                preserved = runner.read(self.output / "checkpoint.json")
                if foreign or cleanup == "unconfirmed":
                    self.assertEqual(summary["cleanupError"], self.failure)
                    self.assertEqual(preserved["active"], self.failure)
                    self.assertEqual(len(self.launched), 2)
                    with self.assertRaisesRegex(ValueError, "no confirmed cleanup"):
                        self.host(resume=True)
                else:
                    self.assertEqual(self.launched[-1], self.independent)
                    self.assertIn(self.failure, preserved["completed"])
                    self.assertIsNone(preserved["active"])
                    self.assertEqual([x["status"] for x in summary["checks"][2:6]], ["skipped"]*4)
                    self.assertEqual(self.host(resume=True), 1)
                    self.assertEqual(len(self.launched), 3)
                self.assertTrue((self.output / self.failure / "tun/status.json").is_file())

    def test_changed_frozen_input_prevents_continuation_and_resume(self):
        self.changed_inputs = True
        self.assertEqual(self.host(), 1)
        self.assertEqual(len(self.launched), 1)
        self.assertTrue(runner.read(self.output / "checkpoint.json")["invalidInputs"])
        with self.assertRaisesRegex(ValueError, "input identity changed"):
            self.host(resume=True)

    def test_changed_prior_evidence_prevents_comparison_and_resume(self):
        self.change_prior_evidence = True
        self.assertEqual(self.host(), 1)
        self.assertEqual([key for key, _ in self.launched], CHECKS[:-1])
        self.assertEqual(runner.read(self.output / "summary.json")["inputError"],
                         "previous HEV/JVM comparison evidence changed")
        with self.assertRaisesRegex(ValueError, "input identity changed"):
            self.host(resume=True)

    def test_aggregate_negative_result_retains_all_completed_attempts(self):
        self.contrast_code = 1
        self.assertEqual(self.host(), 1)
        summary = runner.read(self.output / "summary.json")
        self.assertEqual(summary["checks"][-2]["status"], "collection_error")
        self.assertEqual(summary["checks"][-2]["cleanup"], "released")
        self.assertEqual(self.launched[-1], self.independent)
        self.assertEqual(set(runner.read(self.output / "checkpoint.json")["completed"]), set(CHECKS) | {self.independent})
