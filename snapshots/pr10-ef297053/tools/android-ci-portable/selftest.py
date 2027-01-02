"""Автономные проверки самого комплекта без GitHub, SDK и Android."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import portable
import ci_stats
import transfer


class Check(unittest.TestCase):
    def test_portable_host_commands_each_keep_the_common_runner_exit(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            script = root / "scripts/test_runner.py"
            script.parent.mkdir()
            script.touch()
            catalog = script.with_name("test-checks.json")
            check = {"id": "CHECK-1B-HOST", "kind": "unittest", "portableQuickClass": "ResultValidatorTest"}
            catalog.write_text(json.dumps({"schemaVersion": 1, "checks": [check]}), encoding="utf-8")
            for mode in ("quick", "host"):
                for code in (0, 23):
                    with self.subTest(mode=mode, code=code), patch.object(
                            portable.subprocess, "run", return_value=SimpleNamespace(returncode=code)) as child:
                        self.assertEqual(portable.quick(root, full=mode == "host"), code)
                    child.assert_called_once()
                    self.assertEqual(child.call_args.args[0][-3:], [str(script.resolve()), "--portable-host", mode])
                    self.assertEqual(child.call_args.kwargs, {"cwd": root, "check": False})

    def test_portable_host_refuses_incompatible_registry_before_execution(self):
        with tempfile.TemporaryDirectory() as work, patch.object(portable.subprocess, "run") as child:
            root = Path(work)
            script = root / "scripts/test_runner.py"
            script.parent.mkdir()
            catalog = script.with_name("test-checks.json")
            legacy = root / ".github/scripts/test-vpn-process-recovery-host.py"
            legacy.parent.mkdir(parents=True)
            legacy.touch()
            for mode in (False, True):
                with self.assertRaisesRegex(ValueError, "test_runner.py"):
                    portable.quick(root, full=mode)
            script.touch()
            with self.assertRaisesRegex(ValueError, "test-checks.json"):
                portable.quick(root)
            check = {"id": "CHECK-1B-HOST", "kind": "unittest"}
            cases = (({"schemaVersion": 2, "checks": [check]}, "формат"),
                     ({"schemaVersion": 1, "checks": [check]}, "CHECK-1B-HOST"),
                     ({"schemaVersion": 1, "checks": [check, check]}, "CHECK-1B-HOST"))
            for document, message in cases:
                catalog.write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    portable.quick(root)
            child.assert_not_called()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="перенос CI ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        hidden = contextlib.redirect_stdout(io.StringIO())
        hidden.__enter__()
        self.addCleanup(hidden.__exit__, None, None, None)

    def test_examples(self):
        f = portable.HERE / "examples.json"
        self.assertEqual(ci_stats.stages([f, f]), 6)
        runs = json.loads(f.read_text())
        self.assertEqual(len({r["verified_tree"] for r in runs}), 3)
        for nr in (59, 70, 72):
            pr, push = [r for r in runs if r["associated_pr"] == nr]
            self.assertEqual(pr["verified_tree"], push["verified_tree"])
            self.assertEqual((pr["outcome"], push["outcome"]), ("success", "failure"))

    def test_contradiction(self):
        rows = json.loads((portable.HERE / "examples.json").read_text())[:1]
        f = self.root / "sample"
        portable.write_new(f, rows + [dict(rows[0], event="push")])
        with self.assertRaises(ValueError):
            ci_stats.stages([f])

    def test_roles(self):
        self.assertNotIn("emulator", portable.packages("dev"))
        self.assertNotIn("ndk;28.2.13676358", portable.packages("host"))
        self.assertEqual(portable.packages("both"), portable.packages("dev") + portable.packages("host"))

    def test_dry(self):
        with patch("sys.argv", ["portable", "setup", "--profile", "both"]), \
                patch("subprocess.run", side_effect=AssertionError):
            self.assertEqual(portable.main(), 0)

    def test_not_installed_implicit(self):
        with patch("sys.argv", ["portable", "setup", "--profile", "host", "--apply"]), \
                patch("subprocess.run", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                portable.main()

    def test_absence(self):
        nonexistent = str(self.root / "missing")
        with patch("sys.argv", ["portable", "doctor", "--profile", "host", "--sdk", nonexistent, "--jdk", nonexistent]):
            self.assertEqual(portable.main(), 1)

    def test_detect_new_release(self):
        self.assertEqual(portable.compare({"image": "2", "jdk": "17"}, {"image":"3","jdk":"17"}), ["image"])

    def test_immutable_receipt(self):
        path = self.root / "check.json"
        portable.write_new(path, {"original": 1})
        with self.assertRaises(FileExistsError):
            portable.write_new(path, {"other": 2})
        self.assertEqual(json.loads(path.read_text()), {"original": 1})

    def test_identity_by_step(self):
        steps = [{"name": v + " пример", "number": 45+i, "conclusion": "success"}
                 for i,v in enumerate(ci_stats.STEPS.values())]
        job = dict(status="completed", conclusion="success", steps=steps)
        self.assertEqual(ci_stats.extract(job)["D01"], "success")
        steps.append(steps[0])
        with self.assertRaises(ValueError):
            ci_stats.extract(job)

    def test_separate_junit(self):
        xml = '<testsuite><testcase classname="a" name="first">{}</testcase>{}</testsuite>'
        known = '<testcase classname="a" name="second"><skipped/></testcase>'
        a, b = self.root/"a.xml", self.root/"b.xml"
        a.write_text(xml.format("", known))
        b.write_text(xml.format("<failure>not in summary</failure>", ""))
        result = ci_stats.junit([a, b])
        self.assertEqual(dict(result[("a", "first")]), {"pass": 1, "fail": 1})
        self.assertEqual(dict(result[("a", "second")]), {"skip": 1})
        with self.assertRaises(ValueError):
            ci_stats.junit([a, a])

    def test_reject_ambiguous_xml(self):
        f = self.root/"bad.xml"
        for xml in ["<testsuite/>", '<!DOCTYPE x><testsuite/>',
                    '<testsuite><testcase classname="c" name="t"><error/><skipped/></testcase></testsuite>']:
            f.write_text(xml)
            with self.assertRaises(ValueError):
                ci_stats.junit([f])

    def test_copy_and_restore(self):
        a,b,c = (self.root / name for name in ("in", "copy", "restore"))
        data = bytes(range(256)) * 4102
        a.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()
        self.assertEqual(expected, transfer.transfer(a,b))
        self.assertEqual(expected, transfer.transfer(b,c))
        self.assertEqual(data,c.read_bytes())
        with self.assertRaises(FileExistsError):
            transfer.transfer(a,b)
        c.write_bytes(b"damaged")
        self.assertNotEqual(expected, transfer.sha(c))
        self.assertEqual(expected,transfer.sha(a))

    def test_reject_zero(self):
        a,b = self.root/"a", self.root/"b"
        a.touch()
        with self.assertRaises(ValueError):
            transfer.transfer(a,b)
        self.assertFalse(b.exists())


class ImpactTests(unittest.TestCase):
    settings = 'applicationId = "sample"\ntestInstrumentationRunner = "main"'
    main = '<instrumentation a:name="main" a:targetPackage="sample"/>'
    observer = '<instrumentation a:name="observer" a:targetPackage="sample.test"/>'

    @staticmethod
    def xml(body):
        return ('<manifest package="sample.test" '
                'xmlns:a="http://schemas.android.com/apk/res/android">' + body + '</manifest>')

    def test_plan_is_union_and_retains_native_and_system_checks(self):
        paths = ["engine/src/main/a.kt", "vpn/src/main/hev/bridge.c",
                 "app/src/androidTest/HostedSafProcessTest.kt", "docs/TESTING.md"]
        result = portable.plan(paths)
        self.assertIn(":engine:test", result["L1"])
        self.assertIn("NDK для целевых ABI", result["L2"])
        self.assertIn("проверить экспорт и SAF", result["L3"])
        self.assertEqual(result, portable.plan(reversed(paths)))
        self.assertTrue(result["L4"])

    def test_docs_and_packaged_doc(self):
        self.assertFalse(any(portable.plan([]).values()))
        self.assertFalse(portable.plan(["README.md"])["L2"])
        self.assertTrue(portable.plan(["docs/ANDROID_PHYSICAL_TESTING_RU.md"])["L2"])
        self.assertTrue(portable.plan(["unclassified"])["L3"])
        self.assertIn("tools/android-ci-portable/selftest.py",
                      portable.plan(["tools/android-ci-portable/portable.py"])["L1"])

    def test_exact_trees_and_paths_with_spaces(self):
        with patch.object(portable, "_git", side_effect=[b"a"*40, b"b"*40, b"old path\0new path\0"]) as git:
            trees, paths = portable.changed(".", "a"*40, "b"*40)
            self.assertEqual(paths, ["old path", "new path"])
            self.assertEqual(trees, ["a"*40, "b"*40])
            self.assertIn("--no-renames", git.call_args.args)
        with self.assertRaises(ValueError):
            portable.changed(".", "HEAD", "b"*40)

    def test_implicit_agp_runner_and_two_explicit_registrations(self):
        for source in ("", self.main, self.main + self.observer):
            expected = source or self.main
            self.assertEqual(portable.verify_manifest(self.xml(source), self.xml(expected),
                                                      self.settings), 1 + (self.observer in source))

    def test_missing_duplicate_wrong_and_unexpected_registration(self):
        source = self.xml(self.main + self.observer)
        for other in ("", self.main, self.observer * 2,
                      self.observer.replace("sample.test", "sample"),
                      self.observer + self.observer.replace("observer", "extra")):
            with self.subTest(other=other), self.assertRaises(ValueError):
                portable.verify_manifest(source, self.xml(self.main + other), self.settings)

    def test_invalid_inputs(self):
        for xml, settings in [("<", self.settings), ("<wrong/>", self.settings),
                              (self.xml(self.main), self.settings + "\n" + self.settings),
                              (self.xml(self.main).replace("sample.test", "wrong"), self.settings)]:
            with self.assertRaises(ValueError):
                portable.verify_manifest(self.xml(""), xml, settings)


if __name__ == "__main__":
    unittest.main(verbosity=2)
