from copy import deepcopy
from hashlib import sha1, sha256
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "test-lab/verify-recovery-inputs.py"
SPEC = importlib.util.spec_from_file_location("verify_recovery_inputs", SCRIPT)
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)


class RecoveryInputsTest(unittest.TestCase):
    def setUp(self):
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.pins = {"schemaVersion": 1, "publisherInputs": {
            "ubuntuInstaller": {"name": "guest.iso", "sha256": sha256(b"guest").hexdigest()},
            "observedWindowsHypervisor": {"name": "host.exe", "sha256": sha256(b"host").hexdigest()},
        }}
        for role, name in (("temurinJdk", "jdk.tar.gz"), ("androidCommandLineTools", "cli.zip"),
                           ("androidPlatform", "platform.zip"), ("androidBuildTools", "tools.zip"),
                           ("androidNdk", "ndk.zip")):
            data = name.encode()
            self.pins["publisherInputs"][role] = {"name": name, "sha256": sha256(data).hexdigest()}
            (self.root / name).write_bytes(data)
        (self.root / "guest.iso").write_bytes(b"guest")
        (self.root / "host.exe").write_bytes(b"host")

    def test_exact_bytes_do_not_claim_installation_or_signature(self):
        report = VERIFIER.verify(self.pins, self.root)
        self.assertTrue(report["passed"])
        self.assertFalse(report["publisherSignatureVerified"])
        self.assertEqual(report["deploymentStatus"], "not_executed")

    def test_guest_archives_exclude_host_media_but_require_all_five_archives(self):
        (self.root / "guest.iso").unlink()
        (self.root / "host.exe").unlink()
        report = VERIFIER.verify(self.pins, self.root, guest_archives=True)
        self.assertEqual(report["scope"], "local_guest_archive_bytes")
        self.assertTrue(report["passed"])
        self.assertEqual(set(report["results"]),
                         {"temurinJdk", "androidCommandLineTools", "androidPlatform", "androidBuildTools", "androidNdk"})
        self.assertFalse(VERIFIER.verify(self.pins, self.root)["passed"])
        (self.root / "ndk.zip").unlink()
        report = VERIFIER.verify(self.pins, self.root, guest_archives=True)
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["androidNdk"]["status"], "missing")

    def test_guest_android_metadata_sha1_must_match_supplied_pin(self):
        pin = self.pins["publisherInputs"]["androidPlatform"]
        pin.update(publishedChecksumType="sha1", publishedChecksum=sha1(b"platform.zip").hexdigest())
        report = VERIFIER.verify(self.pins, self.root, guest_archives=True)
        self.assertTrue(report["passed"])
        self.assertEqual(report["results"]["androidPlatform"]["observedPublisherSha1"], pin["publishedChecksum"])
        pin["publishedChecksum"] = sha1(b"other").hexdigest()
        report = VERIFIER.verify(self.pins, self.root, guest_archives=True)
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["androidPlatform"]["status"], "sha_mismatch")
        self.assertEqual(report["results"]["androidPlatform"]["observedSha256"], pin["sha256"])

    def test_mutation_with_original_size_is_rejected(self):
        (self.root / "guest.iso").write_bytes(b"guext")
        report = VERIFIER.verify(self.pins, self.root)
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["ubuntuInstaller"]["status"], "sha_mismatch")
        self.assertEqual(report["results"]["observedWindowsHypervisor"]["status"], "match")

    def test_missing_and_directory_are_distinct(self):
        (self.root / "guest.iso").unlink()
        (self.root / "host.exe").unlink()
        (self.root / "host.exe").mkdir()
        report = VERIFIER.verify(self.pins, self.root)
        self.assertFalse(report["passed"])
        self.assertEqual(report["results"]["ubuntuInstaller"]["status"], "missing")
        self.assertEqual(report["results"]["observedWindowsHypervisor"]["status"], "not_regular_file")

    def test_unsafe_path_and_missing_pin_fail_closed(self):
        traversal = deepcopy(self.pins)
        traversal["publisherInputs"]["ubuntuInstaller"]["name"] = "../guest.iso"
        with self.assertRaises(ValueError):
            VERIFIER.verify(traversal, self.root)
        del self.pins["publisherInputs"]["ubuntuInstaller"]
        with self.assertRaises(ValueError):
            VERIFIER.verify(self.pins, self.root)

    def test_duplicate_basename_case_fails_closed(self):
        self.pins["publisherInputs"]["androidBuildTools"]["name"] = "PLATFORM.zip"
        with self.assertRaises(ValueError):
            VERIFIER.verify(self.pins, self.root)

    def test_profile_rejects_wrong_types_and_role_extension(self):
        invalid = deepcopy(self.pins)
        invalid["schemaVersion"] = True
        with self.assertRaises(ValueError):
            VERIFIER.verify(invalid, self.root)
        for mutation in (None, {"name": None, "sha256": None},
                         {"name": "guest.exe", "sha256": sha256(b"guest").hexdigest()}):
            with self.subTest(mutation=mutation):
                invalid = deepcopy(self.pins)
                invalid["publisherInputs"]["ubuntuInstaller"] = mutation
                with self.assertRaises(ValueError):
                    VERIFIER.verify(invalid, self.root)

    def test_expected_size_rejected_before_hash_verdict(self):
        self.pins["publisherInputs"]["ubuntuInstaller"]["bytes"] = 6
        report = VERIFIER.verify(self.pins, self.root)
        self.assertEqual(report["results"]["ubuntuInstaller"]["status"], "size_mismatch")
        self.assertFalse(report["passed"])

    def test_replaced_file_even_with_same_bytes_is_rejected(self):
        substitute = self.root / "replacement.iso"
        substitute.write_bytes(b"guest")
        original_open = Path.open

        def open_path(path, *args, **kwargs):
            return original_open(substitute if path.name == "guest.iso" else path, *args, **kwargs)

        with patch.object(Path, "open", open_path):
            report = VERIFIER.verify(self.pins, self.root)
        self.assertEqual(report["results"]["ubuntuInstaller"]["status"], "changed")
        self.assertFalse(report["passed"])

    def test_disappearance_after_hash_is_reported_for_the_role(self):
        lstat = Path.lstat
        observations = 0

        def stat_path(path):
            nonlocal observations
            if path.name == "guest.iso":
                observations += 1
                if observations == 2:
                    raise FileNotFoundError
            return lstat(path)

        with patch.object(Path, "lstat", stat_path):
            report = VERIFIER.verify(self.pins, self.root)
        self.assertEqual(report["results"]["ubuntuInstaller"]["status"], "changed")
        self.assertFalse(report["passed"])
