"""Автономные проверки самого комплекта без GitHub, SDK и Android."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import portable
import ci_stats
import transfer


class Check(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
