from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from publication_scan import (
    load_approved_identities, main, metadata_findings, scan_publication_range, verify_handoff_patch,
)
from privacy_scan import git as read_git, profile_patterns

MAIL = "fixture" + chr(64) + "users.noreply.github.com"
MAINTAINER = ("Fixture Maintainer", MAIL)
OTHER = ("Fixture Contributor", "12345+unapproved-example" + chr(64) + "users.noreply.github.com")


class PublicationRangeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q", "-b", "main")
        self.base = self.commit("baseline")

    def git(self, *args, email=None):
        return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=Fixture Maintainer", "-c",
                                        "user.email=" + (email or ("fixture" + chr(64) + "users.noreply.github.com")),
                                        *args], stderr=subprocess.PIPE).decode().strip()

    def commit(self, name, *, email=None):
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-qm", name, email=email)
        return self.git("rev-parse", "HEAD")

    def write(self, relative, data):
        (self.root / relative).write_text(data, encoding="utf-8")

    def scan(self, head, *, base=None, profile=(), identities=((MAINTAINER, MAINTAINER),)):
        return scan_publication_range(self.root, base or self.base, head, profile_patterns(profile), frozenset(identities))

    def scan_full_history(self, head, *, profile=()):
        return scan_publication_range(self.root, None, head, profile_patterns(profile),
                                      frozenset({(MAINTAINER, MAINTAINER)}))

    def test_patch_handoff_checks_accepted_tree_and_exact_bytes(self):
        self.write("shared.kt", 'val marker = "before"\n')
        base = self.commit("agreed input")
        self.write("shared.kt", 'val marker = "\x24{expected}"\n')
        self.write("kept.txt", "agreed addition\n")
        accepted = self.commit("combined and accepted")
        base_tree = self.git("rev-parse", base + "^{tree}")
        accepted_tree = self.git("rev-parse", accepted + "^{tree}")
        patch_file = self.root / ".git" / "handoff.patch"
        good = read_git(self.root, "diff", "--binary", base, accepted)
        patch_file.write_bytes(good)
        self.git("checkout", "--detach", base)
        self.write("shared.kt", 'val marker = "$%{expected}"\n')
        self.write("unexpected.txt", "unapproved insertion\n")
        candidate = self.commit("substituted and incomplete package")

        good_result = verify_handoff_patch(self.root, patch_file, base_tree, accepted_tree,
                                           expected_sha256=sha256(good).hexdigest())
        self.assertTrue(good_result["passed"])
        self.assertEqual(good_result["content"]["actualTree"], accepted_tree)

        patch_file.write_bytes(read_git(self.root, "diff", "--binary", base, candidate))
        bad_result = verify_handoff_patch(self.root, patch_file, base_tree, accepted_tree)
        self.assertFalse(bad_result["passed"])
        self.assertEqual({row["category"] for row in bad_result["content"]["findings"]},
                         {"lost-change", "substituted-change", "unapproved-change"})
        self.assertEqual(bad_result["content"]["actualTree"], self.git("rev-parse", candidate + "^{tree}"))
        pin_mismatch = verify_handoff_patch(self.root, patch_file, base_tree, accepted_tree,
                                            expected_sha256=sha256(good).hexdigest())
        self.assertFalse(pin_mismatch["passed"])
        self.assertEqual(pin_mismatch["reason"], "patch-sha256-mismatch")
        self.assertEqual(self.git("rev-parse", "HEAD"), candidate)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_publication_scan_requires_the_accepted_content_when_pinned(self):
        self.write("shared.txt", "accepted content\n")
        approved = self.commit("accepted content")
        tree = self.git("rev-parse", approved + "^{tree}")
        self.write("shared.txt", "different content\n")
        candidate = self.commit("different clean content")
        approved_identities = frozenset({(MAINTAINER, MAINTAINER)})

        passed = scan_publication_range(self.root, self.base, approved, approved_identities=approved_identities,
                                        accepted_tree=tree)
        rejected = scan_publication_range(self.root, self.base, candidate, approved_identities=approved_identities,
                                          accepted_tree=tree)
        self.assertTrue(passed["passed"])
        self.assertFalse(rejected["passed"])
        self.assertEqual(rejected["findings"], [])
        self.assertEqual([row["category"] for row in rejected["content"]["findings"]], ["substituted-change"])

    def test_full_history_blocks_sensitive_blob_removed_after_root(self):
        marker = "PRIVATE-ROOT-ONLY-CANDIDATE"
        self.git("switch", "--orphan", "new-history")
        self.write("root.txt", marker)
        root = self.commit("root with sensitive blob")
        (self.root / "root.txt").unlink()
        head = self.commit("remove sensitive blob")

        result = self.scan_full_history(head, profile=(marker,))
        self.assertFalse(result["passed"])
        finding, = result["findings"]
        self.assertEqual((finding["file"], finding["category"], finding["commits"], finding["blocking"]),
                         ("root.txt", "local-profile", [root], True))
        self.assertNotIn(marker, json.dumps(result))

    def test_full_history_blocks_unapproved_root_identity(self):
        self.git("switch", "--orphan", "new-history")
        root = self.commit("unapproved root", email=OTHER[1])
        head = self.commit("approved child")

        result = self.scan_full_history(head)
        self.assertFalse(result["passed"])
        self.assertEqual({row["category"] for row in result["findings"]},
                         {"git-author-identity", "git-committer-identity", "git-identity-binding"})
        self.assertTrue(all(row["commits"] == [root] and row["blocking"] for row in result["findings"]))
        self.assertNotIn(OTHER[1], json.dumps(result))

    def test_clean_full_history_checks_both_trees(self):
        self.git("switch", "--orphan", "new-history")
        self.write("root.txt", "synthetic root")
        self.commit("clean root")
        (self.root / "root.txt").unlink()
        self.write("child.txt", "synthetic child")
        head = self.commit("clean child")

        result = self.scan_full_history(head)
        self.assertTrue(result["passed"])
        self.assertEqual((result["base"], result["head"], result["commitCount"], result["pathObjects"]),
                         (None, head, 2, 2))
        self.assertEqual(result["findings"], [])

    def test_cli_requires_exactly_one_history_mode(self):
        head = self.commit("clean child")
        self.write("profile.json", json.dumps(["PRIVATE-CLI-FIXTURE"]))
        self.write("identities.json", json.dumps([{"name": MAINTAINER[0], "email": MAINTAINER[1]}]))
        args = ["publication_scan.py", "--head", head,
                "--private-profile", str(self.root / "profile.json"), "--require-private-profile",
                "--approved-identities", str(self.root / "identities.json"), "--require-approved-identities"]
        base_args = ["--base", self.base]
        full_args = ["--full-history"]

        for modes in ([], base_args + full_args):
            with self.subTest(modes=modes):
                errors = StringIO()
                with patch.object(sys, "argv", args + modes), redirect_stderr(errors):
                    with self.assertRaises(SystemExit) as caught:
                        main()
                self.assertEqual(caught.exception.code, 2)
                for flag in ("--base", "--full-history"):
                    self.assertIn(flag, errors.getvalue())

        for modes, expected in ((base_args, self.base), (full_args, None)):
            with self.subTest(modes=modes):
                output = StringIO()
                with (patch.object(sys, "argv", args + modes),
                      patch("publication_scan.ROOT", self.root), redirect_stdout(output)):
                    self.assertEqual(main(), 0)
                result = json.loads(output.getvalue())
                self.assertEqual((result["base"], result["head"]), (expected, head))

    def identity_categories(self, author, committer, bindings):
        body = (f"author {author[0]} <{author[1]}> 1700000000 +0000\n"
                f"committer {committer[0]} <{committer[1]}> 1700000000 +0000\n\nSynthetic message\n").encode()
        result = metadata_findings(body, (), frozenset(bindings))
        for value in (*author, *committer):
            self.assertNotIn(value, json.dumps(result))
        return {row["category"] for row in result}

    def test_exact_identity_pair_rejects_split_name_and_email(self):
        bindings = ((MAINTAINER, MAINTAINER),)
        self.assertEqual(self.identity_categories(MAINTAINER, MAINTAINER, bindings), set())
        for identity in ((MAINTAINER[0], OTHER[1]), (OTHER[0], MAINTAINER[1])):
            with self.subTest():
                self.assertEqual(self.identity_categories(identity, identity, bindings),
                                 {"git-author-identity", "git-committer-identity", "git-identity-binding"})

    def test_distinct_roles_require_ordered_binding(self):
        separate = ((MAINTAINER, MAINTAINER), (OTHER, OTHER))
        self.assertEqual(self.identity_categories(OTHER, MAINTAINER, separate), {"git-identity-binding"})
        self.assertEqual(self.identity_categories(OTHER, MAINTAINER, ((OTHER, MAINTAINER),)), set())
        self.assertIn("git-identity-binding", self.identity_categories(MAINTAINER, OTHER, ((OTHER, MAINTAINER),)))

    def test_required_approved_identities_fail_closed(self):
        self.assertEqual(load_approved_identities(None), frozenset())
        path = self.root / "identities.json"
        with self.assertRaises(ValueError):
            load_approved_identities(None, required=True)
        with self.assertRaises(FileNotFoundError):
            load_approved_identities(path, required=True)
        for data in ("[]", "false", "{", '["Only Name"]', '[{"name":"a","email":"a"}]',
                     '[{"author":{"name":"Only Name"}}]', '[{"name":"a","name":"b","email":"a"}]'):
            path.write_text(data, encoding="utf-8")
            with self.subTest(), self.assertRaises(ValueError):
                load_approved_identities(path, required=True)
        author = dict(zip(("name", "email"), MAINTAINER))
        other = dict(zip(("name", "email"), OTHER))
        path.write_text(json.dumps([author, {"author": other, "committer": author}]), encoding="utf-8")
        self.assertEqual(load_approved_identities(path, required=True),
                         frozenset({(MAINTAINER, MAINTAINER), (OTHER, MAINTAINER)}))

    def test_clean_reviewed_range_and_exact_identities(self):
        self.write("policy.txt", "synthetic and public")
        head = self.commit("candidate")
        report = self.scan(head)
        self.assertEqual((report["base"], report["head"], report["commitCount"]), (self.base, head, 1))
        self.assertTrue(report["passed"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)

    def test_clean_tip_cannot_hide_a_sensitive_intermediate_blob(self):
        marker = "PRIVATE-REVIEW-CANDIDATE"
        self.write("payload.txt", marker)
        first = self.commit("intermediate")
        (self.root / "payload.txt").unlink()
        head = self.commit("remove")
        result = self.scan(head, profile=(marker,))
        self.assertFalse(result["passed"])
        self.assertEqual(result["findings"][0]["commits"], [first])
        self.assertNotIn(marker, json.dumps(result))

    def test_restored_wrapper_cannot_hide_an_unapproved_intermediate_binary(self):
        file = self.root / "gradle/wrapper/gradle-wrapper.jar"
        file.parent.mkdir(parents=True)
        approved = b"\x00synthetic approved binary"
        file.write_bytes(approved)
        baseline = self.commit("approved wrapper")
        file.write_bytes(approved + b"x")
        substituted = self.commit("replace wrapper")
        file.write_bytes(approved)
        head = self.commit("restore wrapper")
        with patch("privacy_scan.WRAPPER_JAR_SHA256", sha256(approved).hexdigest(), create=True):
            self.assertTrue(self.scan(baseline)["passed"])
            result = self.scan(head, base=baseline)
        self.assertFalse(result["passed"])
        finding, = result["findings"]
        self.assertEqual((finding["file"], finding["category"], finding["commits"]),
                         (file.relative_to(self.root).as_posix(), "untrusted-wrapper-jar", [substituted]))
        self.assertTrue(finding["blocking"])

    def test_base_blob_is_reviewed_and_blocks_if_retained_at_tip(self):
        marker = "PRIVATE-BASE-CONTEXT"
        self.write("baseline.txt", marker)
        base = self.commit("set baseline")
        intermediate = self.commit("preserve")
        self.assertFalse(self.scan(intermediate, base=base, profile=(marker,))["passed"])
        (self.root / "baseline.txt").unlink()
        clean = self.commit("clean")
        result = self.scan(clean, base=base, profile=(marker,))
        self.assertTrue(result["passed"])
        self.assertEqual([(r["origin"], r["blocking"]) for r in result["findings"]], [("base", False)])

    def test_message_and_unapproved_git_identity_are_checked(self):
        email = "private-author" + chr(64) + "invalid.example"
        marker = "PRIVATE-MESSAGE-CANDIDATE"
        head = self.commit(marker, email=email)
        result = self.scan(head, profile=(marker,), identities=())
        categories = {r["category"] for r in result["findings"]}
        self.assertTrue({"local-profile", "git-author-identity", "git-committer-identity", "git-identity-binding"} <= categories)
        self.assertNotIn(email, json.dumps(result))

    def test_merge_covers_non_first_parent_and_wrong_base_is_rejected(self):
        self.git("switch", "-c", "topic")
        marker = "PRIVATE-SECOND-PARENT"
        self.write("side.txt", marker)
        side = self.commit("side")
        (self.root / "side.txt").unlink()
        self.commit("clean side")
        self.git("switch", "main")
        tip = self.commit("first parent")
        self.git("merge", "--no-ff", "-m", "merge", "topic")
        head = self.git("rev-parse", "HEAD")
        result = self.scan(head, base=tip, profile=(marker,))
        self.assertFalse(result["passed"])
        self.assertEqual(result["findings"][0]["commits"], [side])
        with self.assertRaises(ValueError):
            self.scan(tip, base=side, profile=(marker,))
        with self.assertRaises(ValueError):
            self.scan("main")

    def test_private_filename_report_is_opaque(self):
        marker = "PRIVATE-FILENAME-CANDIDATE"
        self.write(marker + ".txt", "safe")
        result = self.scan(self.commit("candidate"), profile=(marker,))
        self.assertFalse(result["passed"])
        self.assertTrue(result["findings"][0]["file"].startswith("path-sha256:"))
        self.assertNotIn(marker, json.dumps(result))

    def test_local_graft_file_cannot_override_parentage(self):
        self.write("policy.txt", "synthetic")
        head = self.commit("candidate")
        (self.root / self.git("rev-parse", "--git-path", "info/grafts")).write_text(head+"\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "grafts"):
            self.scan(head)
