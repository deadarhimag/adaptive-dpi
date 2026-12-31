"""Compile and check the standalone platform contracts with the existing Kotlin cache."""

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import tempfile
import unittest


def load_lab():
    path = Path(__file__).resolve().parents[1] / "transport-jvm/run.py"
    spec = spec_from_file_location("transport_jvm_tools", path)
    lab = module_from_spec(spec)
    spec.loader.exec_module(lab)
    return lab


class PlatformJvmTest(unittest.TestCase):
    def test_exact_platform_contracts(self):
        expected = {
            "prepared-inputs-are-copied", "settings-and-exceptions", "catalog-and-policy-snapshot",
            "stale-publication-preserves-active", "restore-does-not-reset-watermark-or-policy",
            "snapshot-budget-and-confirmation", "pinned-lease-across-publication", "concurrent-writers-only-one-applies",
            "exact-owner-and-reuse", "cancel-during-preparation", "network-change-retires-old-lease",
            "offer-is-bounded-and-typed", "consumer-stall-and-failure-are-outside-producer",
            "policy-change-invalidates-pending-decisions", "apply-fences-owner-and-keeps-local-refusal-local",
            "catalog-activation-rechecks-trust-and-floor", "rotation-overlap-and-revocation", "trusted-remote-floor-after-local-restore",
        }
        lab = load_lab()
        shared = lab.shared_compiler()
        cache = shared.compiler_cache(frozen=os.environ.get("ADPI_FROZEN_KOTLIN_CACHE") == "1")
        jars = [shared.cached_jar(cache, item) for item in shared.COMPILER_JARS]
        print("Kotlin compiler JAR SHA-256", {path.name: shared.digest(path) for path in jars}, flush=True)
        java = shared.java_binary()
        sources = sorted((lab.ROOT / "scripts/platform-jvm/src").glob("*.kt"))
        self.assertEqual([path.name for path in sources], ["CatalogAdmission.kt", "PlatformScenarios.kt", "PlatformState.kt"])
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            classes = output / "classes"
            def run_with_log(command, name, deadline):
                try:
                    return lab.command(command, output, name, deadline)
                finally:
                    for stream in ("stdout", "stderr"):
                        primary = output / f"{name}.{stream}"
                        if primary.is_file():
                            print(primary.read_text(encoding="utf-8"), end="", flush=True)

            compile_code = run_with_log(
                [java, "-Xmx512m", "-cp", os.pathsep.join(map(str, jars)),
                 "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect", "-jvm-target", "17",
                 "-classpath", os.pathsep.join(map(str, (jars[1], jars[-1]))),
                 "-d", str(classes), *map(str, sources)], "compile", 180)
            self.assertEqual(compile_code, 0)
            java_code = run_with_log(
                [java, "-Xmx128m", "-cp", os.pathsep.join(map(str, (classes, jars[1]))),
                 "research.platform.PlatformScenariosKt"], "platform", 30)
            log = (output / "platform.stdout").read_text(encoding="utf-8")
            self.assertEqual(java_code, 0)
            lines = log.splitlines()
            self.assertEqual(len(lines), len(expected))
            self.assertEqual(set(lines), {f"CASE\t{case}\tpass" for case in expected})


if __name__ == "__main__":
    unittest.main()
