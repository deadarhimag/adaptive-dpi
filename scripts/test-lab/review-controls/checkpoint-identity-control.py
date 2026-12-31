"""Адресные Linux-контроли закрытых квитанций checkpoint."""

from dataclasses import replace
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import test_runner as runner


BASELINE = {"commit": "a" * 40, "tree": "b" * 40, "status": ""}


class CheckpointIdentityControl(unittest.TestCase):
    def test_checkpoint_receipt_preserves_identity_and_reports_component_delta(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
        tools = {"tools": {}}
        earlier_env = {"ADPI_SYNTHETIC": "before-inventory-marker"}
        later_env = {"ADPI_SYNTHETIC": "after-inventory-marker"}
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(runner, "checkpoint_tree", return_value="1" * 64):
            before_path = Path(temporary) / "before.json"
            after_path = Path(temporary) / "after.json"
            inputs = ([], set(), baseline, tools)
            plain, _ = runner.checkpoint_identity(*inputs, earlier_env, (), None)
            with launcher._open_receipt(before_path) as receipt:
                before, _ = runner.checkpoint_identity(*inputs, earlier_env, (), None,
                                                       receipt=(receipt.fileno(), "preflight"))
            with launcher._open_receipt(after_path) as receipt:
                after, _ = runner.checkpoint_identity(*inputs, later_env, (), None,
                                                      receipt=(receipt.fileno(), "qualification"))
            self.assertEqual(plain, before)
            self.assertNotEqual(before, after)
            self.assertEqual(stat.S_IMODE(before_path.stat().st_mode), 0o600)
            self.assertNotIn(earlier_env["ADPI_SYNTHETIC"], before_path.read_text(encoding="utf-8"))
            self.assertNotIn(later_env["ADPI_SYNTHETIC"], after_path.read_text(encoding="utf-8"))
            before_ref = launcher.ReceiptFile(before_path, launcher._signature(before_path.stat()))
            after_ref = launcher.ReceiptFile(after_path, launcher._signature(after_path.stat()))
            earlier = launcher._read_receipt(before_ref, "preflight")
            later = launcher._read_receipt(after_ref, "qualification")
            self.assertEqual(earlier["entry"], later["entry"])
            self.assertEqual([name for name in earlier["components"]
                              if earlier["components"][name] != later["components"][name]], ["environment"])
            with self.assertRaisesRegex(ValueError, "unbound checkpoint receipt"):
                launcher._read_receipt(after_ref, "preflight")
            with self.assertRaises(FileExistsError):
                launcher._open_receipt(before_path)

    def test_checkpoint_launcher_uses_the_same_bridge_and_requires_gate_for_full_run(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        environment = {"ADPI_SYNTHETIC": "frozen"}
        arguments = ["--qualification-host", "--output", "results"]
        gates = ("resources.exit", "lifecycle.exit", "transports.exit", "preflight.exit")
        captured = []

        def intercept(argv, *, cwd, env, pass_fds, stdout, stderr):
            fd, = pass_fds
            captured.append((argv, cwd, env, json.loads(os.pread(fd, 4096, 0))))
            return SimpleNamespace(returncode=1)

        with patch.object(launcher.subprocess, "run", side_effect=intercept):
            preflight_process, preflight_receipt = launcher.launch(
                sys.executable, arguments, work=runner.ROOT, environment=environment)
            full_process, full_receipt = launcher.launch(
                sys.executable, arguments, work=runner.ROOT, environment=environment, gate_results=gates)
            self.assertEqual((preflight_process.returncode, full_process.returncode), (1, 1))
            self.assertIsNone(preflight_receipt)
            self.assertIsNone(full_receipt)
            with self.assertRaisesRegex(ValueError, "four result files"):
                launcher.launch(sys.executable, arguments, work=runner.ROOT,
                                environment=environment, gate_results=gates[:3])

        preflight, qualification = captured
        self.assertEqual(preflight[1:], qualification[1:])
        self.assertEqual(qualification[1:], (runner.ROOT, environment, environment))
        self.assertEqual(preflight[0][:4], ["/bin/sh", "-c", 'exec "$@"', "checkpoint-preflight"])
        self.assertEqual(qualification[0][:7],
                         ["/bin/sh", "scripts/test-lab/home-qualification-gate.sh", *gates, "--"])
        preflight_bridge, qualification_bridge = preflight[0][4:], qualification[0][7:]
        self.assertEqual(preflight_bridge[:5], qualification_bridge[:5])
        self.assertEqual(preflight_bridge[6:], [*qualification_bridge[6:], "--checkpoint-preflight"])

    def test_receipt_open_or_write_failure_does_not_determine_gate_result(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        expected = SimpleNamespace(returncode=1)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            gates = tuple(str(root / gate) for gate in
                          ("resources.exit", "lifecycle.exit", "transports.exit", "preflight.exit"))
            options = dict(work=runner.ROOT, environment={}, gate_results=gates)
            arguments = self._arguments(root / "results")
            self._stock_json(root / "preflight.stdout", {"identity": "1" * 64})
            self._stock(root / "preflight.exit", b"0\n")
            prior = root / "existing.json"
            with launcher._open_receipt(prior) as stream:
                runner.write_checkpoint_receipt(stream.fileno(), "qualification", "1" * 64,
                                                [[], [], {}, {}, "synthetic", [], {}, []])
            previous_bytes = prior.read_bytes()
            public_dir = root / "invalid-parent"
            public_dir.mkdir()
            public_dir.chmod(0o755)
            for path, error in ((prior, None), (public_dir / "receipt.json", None),
                                (root / "no-access.json", PermissionError),
                                (root / "unwritten.json", None)):
                with self.subTest(path=path.name):
                    with patch.object(launcher, "_open_receipt",
                                      wraps=launcher._open_receipt, side_effect=error), \
                            patch.object(launcher.subprocess, "run", return_value=expected) as run:
                        process, reference = launcher.launch(sys.executable, arguments,
                                                             receipt=path, **options)
                    self.assertIs(process, expected)
                    self.assertIsNone(reference)
                    run.assert_called_once()
                    self.assertEqual(run.call_args.args[0][:7],
                                     ["/bin/sh", "scripts/test-lab/home-qualification-gate.sh", *gates, "--"])
                    self.assertEqual(len(run.call_args.kwargs["pass_fds"]), 2 if path.name == "unwritten.json" else 1)
            self.assertEqual(prior.read_bytes(), previous_bytes)
            self.assertFalse((public_dir / "receipt.json").exists())
            self.assertFalse((root / "no-access.json").exists())
            self.assertEqual((root / "unwritten.json").read_bytes(), b"")
            def incomplete_write(*args, pass_fds, **kwargs):
                os.write(pass_fds[1], b'{"partial":true}')
                return expected

            with patch.object(launcher.subprocess, "run", side_effect=incomplete_write):
                process, reference = launcher.launch(sys.executable, arguments,
                                                     receipt=root / "partial.json", **options)
            self.assertIs(process, expected)
            self.assertIsNone(reference)
            with self.assertRaisesRegex(ValueError, "^missing, invalid or unbound checkpoint receipt$"):
                launcher.compare_receipts(None, None)

    def test_receipt_read_rejects_links_and_fifo_before_or_during_open(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        error = "^missing, invalid or unbound checkpoint receipt$"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "real.json"
            with launcher._open_receipt(target) as stream:
                raw = [[], [], {}, {}, "synthetic", [], {}, []]
                runner.write_checkpoint_receipt(stream.fileno(), "preflight", "1" * 64, raw)
            signature = launcher._signature(target.stat())
            self.assertEqual(launcher._read_receipt(launcher.ReceiptFile(target, signature), "preflight")["identity"],
                             "1" * 64)

            alias = root / "alias.json"
            alias.symlink_to(target)
            fifo = root / "fifo.json"
            os.mkfifo(fifo, 0o600)
            owned = root / "owned"
            owned.mkdir(mode=0o700)
            directory_alias = root / "directory-alias"
            directory_alias.symlink_to(owned, target_is_directory=True)
            for path in (alias, fifo, directory_alias / "missing.json"):
                with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, error):
                    launcher._read_receipt(launcher.ReceiptFile(path, signature), "preflight")

            original = target.read_bytes()
            target.write_bytes(original.removesuffix(b"\n"))
            with self.assertRaisesRegex(ValueError, error):
                launcher._read_receipt(launcher.ReceiptFile(target, launcher._signature(target.stat())), "preflight")
            target.write_bytes(original)
            signature = launcher._signature(target.stat())
            real_open = os.open

            def replace_with_fifo(name, flags, *args, **kwargs):
                if name == target.name and kwargs.get("dir_fd") is not None:
                    self.assertTrue(flags & os.O_NONBLOCK)
                    self.assertTrue(flags & os.O_NOFOLLOW)
                    target.unlink()
                    os.mkfifo(target, 0o600)
                return real_open(name, flags, *args, **kwargs)

            with patch.object(launcher.os, "open", side_effect=replace_with_fifo), \
                    self.assertRaisesRegex(ValueError, error):
                launcher._read_receipt(launcher.ReceiptFile(target, signature), "preflight")
    def _stock(self, path, value):
        path.write_bytes(value)
        path.chmod(0o600)
        return path

    def _stock_json(self, path, data):
        return self._stock(path, (json.dumps(data) + "\n").encode())

    def _arguments(self, output):
        return ["--qualification-host", "--output", str(output), "--snapshot",
                "fixture.zip", "fixture-manifest.json", "a" * 40, "b" * 40, "c" * 64, "d" * 64]

    def _pair(self, launcher, root):
        root.mkdir(mode=0o700)
        destination = root / "results"
        arguments = self._arguments(destination)
        identity = "1" * 64
        revision = dict(zip(("commit", "tree", "sourceArchiveSha256", "sourceManifestSha256"),
                            arguments[-4:], strict=True))
        run = {"runId": root.name, "experimentId": root.name, "startedAt": "synthetic"}
        gates = tuple(root / name for name in
                      ("resources.exit", "lifecycle.exit", "transports.exit", "preflight.exit"))

        def complete(argv, *, pass_fds, stdout, **kwargs):
            preflight = "--checkpoint-preflight" in argv
            phase = "preflight" if preflight else "qualification"
            runner.write_checkpoint_receipt(pass_fds[1], phase, identity, [[], [], {}, {}, "synthetic", [], {}, []])
            if preflight:
                stdout.write((json.dumps({"revision": revision, "identity": identity}) + "\n").encode())
                stdout.flush()
            else:
                destination.mkdir(mode=0o700)
                self._stock_json(destination / "checkpoint.json", {"identity": identity, "run": run})
                self._stock_json(destination / "summary.json", {"revision": revision, **run})
            return SimpleNamespace(returncode=0 if preflight else 1)

        options = dict(work=runner.ROOT, environment={})
        with patch.object(launcher.subprocess, "run", side_effect=complete):
            stdout_path = self._stock(root / "preflight.stdout", b"")
            with stdout_path.open("wb") as stdout:
                _, preflight = launcher.launch(sys.executable, arguments, receipt=root / "preflight.json",
                                               stdout=stdout, **options)
            for gate in gates:
                self._stock(gate, b"0\n")
            _, qualification = launcher.launch(sys.executable, arguments, receipt=root / "qualification.json",
                                               gate_results=gates, **options)
            self._stock(root / "qualification.exit", b"1\n")
        return preflight, qualification

    def test_receipt_rejects_duplicate_keys_before_schema_checks(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "preflight.json"
            with launcher._open_receipt(path) as stream:
                runner.write_checkpoint_receipt(stream.fileno(), "preflight", "1" * 64,
                                                [[], [], {}, {}, "synthetic", [], {}, []])
            valid = path.read_bytes()
            for key in ("schemaVersion", "catalog", "cwd"):
                with self.subTest(key=key):
                    marker = ('"' + key + '":').encode()
                    duplicate = valid.replace(marker, marker + b"null, " + marker, 1)
                    self.assertEqual(json.loads(duplicate), json.loads(valid))
                    path.write_bytes(duplicate)
                    ref = launcher.ReceiptFile(path, launcher._signature(path.stat()))
                    with self.assertRaisesRegex(ValueError, "^missing, invalid or unbound checkpoint receipt$"):
                        launcher._read_receipt(ref, "preflight")

    def test_pair_rejects_cross_attempt_phases_with_the_same_identity_and_stock_replacement(self):
        launcher_path = runner.ROOT / "scripts/test-lab/home-checkpoint-launcher.py"
        spec = spec_from_file_location("home_checkpoint_launcher", launcher_path)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        error = "^missing, invalid or unbound checkpoint receipt$"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            preflight, qualification = self._pair(launcher, root / "a")
            other_preflight, other_qualification = self._pair(launcher, root / "b")
            self.assertEqual(preflight.preflight.sha256, other_preflight.preflight.sha256)
            self.assertEqual(qualification.receipt.sha256, other_qualification.receipt.sha256)
            with self.assertRaisesRegex(ValueError, error):
                launcher.compare_receipts(preflight, other_qualification)
            mixed = replace(qualification, receipt=other_qualification.receipt)
            with self.assertRaisesRegex(ValueError, error):
                launcher.compare_receipts(preflight, mixed)
            with self.assertRaisesRegex(ValueError, error):
                launcher.compare_receipts(qualification, preflight)
            pair_file = root / "a" / "checkpoint-identity-pair.json"
            self.assertFalse(pair_file.exists())
            result = launcher.compare_receipts(preflight, qualification)
            self.assertTrue(all(result["components"].values()))
            recorded = json.loads(pair_file.read_bytes())
            self.assertEqual(recorded["preflight"]["receipt"]["sha256"], preflight.receipt.sha256)
            self.assertEqual(recorded["qualification"]["checkpoint"]["sha256"], qualification.checkpoint.sha256)
            self.assertEqual(recorded["qualification"]["run"]["runId"], "a")
            self.assertEqual(result, launcher.compare_receipts(preflight, qualification))
            summary = qualification.summary.file.path
            original = summary.read_bytes()
            summary.write_bytes(original + b"\n")
            with self.assertRaisesRegex(ValueError, error):
                launcher.compare_receipts(preflight, qualification)


if __name__ == "__main__":
    if sys.platform != "linux":
        raise SystemExit("checkpoint identity controls require Linux")
    unittest.main(verbosity=2)
