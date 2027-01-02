"""Exercise CI versionCode in Gradle and the Debug APK verifier without the Android toolchain."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


TESTS = """
tasks.register("checkCiDebugVersionCode") {
    doLast {
        val workflow = "deadarhimag/adaptive-dpi/.github/workflows/android-build.yml@refs/"
        val main = workflow + "heads/main"
        fun rejects(run: String?, ref: String?, label: String) {
            val result = runCatching { ciDebugVersionCode(run, ref) }
            check(result.exceptionOrNull() is GradleException) { "Accepted invalid input: $label" }
        }

        check(ciDebugVersionCode("1", main) == 112) { "first run" }
        check(ciDebugVersionCode("2", main) == 113) { "second run" }
        check(ciDebugVersionCode("1", workflow + "pull/1/merge") == 112) { "same run number and workflow" }
        check(ciDebugVersionCode("1", workflow + "heads/review/1b-migration") == 112)
        check(ciDebugVersionCode("2099999889", main) == 2100000000) { "maximum code" }
        rejects("2099999890", main, "above versionCode limit")
        for (invalid in listOf(null, "", "0", "-1", "+1", "01", " 1", "1.5", "2147483648")) {
            rejects(invalid, main, "run number")
        }
        for (invalid in listOf(null, "", workflow,
                main.replace("android-build.yml", "transport-host.yml"),
                main.replace("/adaptive-dpi/", "/adaptive-dpi-android/"))) {
            rejects("1", invalid, "workflow ref")
        }
        println("CI Debug versionCode cases passed")
    }
}
"""


def check_apk_verifier(project, scratch):
    source = (project / ".github/scripts/verify-debug-apk.sh").read_text(encoding="utf-8")
    delimiter = " > build-info.json <<'PY'\n"
    if source.count(delimiter) != 1:
        raise ValueError("Expected one Debug APK metadata verifier")
    script = source.split(delimiter, 1)[1].split("\nPY\n", 1)[0]
    for name in ("app-debug.apk", "app-debug-androidTest.apk"):
        (scratch / name).write_bytes(b"synthetic APK input")
    test_info = "package: name='org.adaptivedpi.android.test' versionCode='' versionName=''"

    def run(build, code, version="0.1.1", extended_report=""):
        app_info = f"package: name='org.adaptivedpi.android' versionCode='{code}' versionName='{version}'"
        return subprocess.run([sys.executable, "-B", "-c", script, "0" * 40, build, "0" * 64, "",
                               "", extended_report, app_info, test_info], cwd=scratch, capture_output=True)

    for build, code in (("local", 25), ("1.1", 112), ("1.2", 112), ("2.1", 113), ("2099999889.1", 2100000000)):
        result = run(build, code)
        if result.returncode or json.loads(result.stdout)["app"]["versionCode"] != code:
            raise AssertionError(f"APK verifier rejected {build}/{code}")
    for build, code, version in (("1.1", 25, "0.1.1"), ("1.1", 112, "0.1.0"),
                                 ("2099999890.1", 2100000001, "0.1.1"),
                                 ("01.1", 112, "0.1.1"), ("1.0", 112, "0.1.1"), ("1", 112, "0.1.1")):
        if run(build, code, version).returncode != 1:
            raise AssertionError(f"APK verifier accepted invalid metadata for {build}/{code}")
    local = json.loads(run("local", 25).stdout)
    if local["androidTests"] is not None or local["extendedAndroidTests"] is not None:
        raise AssertionError("Local metadata claims Android execution")
    if "extendedAndroidTests" in json.loads(run("1.1", 112).stdout):
        raise AssertionError("CI-numbered metadata supplied an absent report")
    report = {"executed": 8, "failed": 0, "errors": 0, "skipped": 0}
    (scratch / "extended.json").write_text(json.dumps(report), encoding="utf-8")
    for build, code in (("local", 25), ("1.1", 112)):
        if json.loads(run(build, code, extended_report="extended.json").stdout)["extendedAndroidTests"] != report:
            raise AssertionError(f"APK verifier lost the supplied report for {build}")
    print("Debug APK metadata verifier cases passed", flush=True)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: check-ci-debug-version-code.py <installed-gradle-launcher>")

    project = Path(__file__).resolve().parents[1]
    source = (project / "app/build.gradle.kts").read_text(encoding="utf-8")
    declaration = "fun ciDebugVersionCode("
    if source.count(declaration) != 1:
        raise ValueError("Expected one top-level CI versionCode function")
    function = source[source.index(declaration):].split("\n}\n", 1)[0] + "\n}\n"

    with tempfile.TemporaryDirectory(prefix="ci-debug-version-code-") as directory:
        root = Path(directory)
        check_apk_verifier(project, root)
        (root / "settings.gradle.kts").write_text('rootProject.name = "ci-debug-version-code"\n', encoding="utf-8")
        (root / "build.gradle.kts").write_text(function + TESTS, encoding="utf-8")
        return subprocess.call([sys.argv[1], "--offline", "--no-daemon", "--no-configuration-cache",
                                "--console=plain", "checkCiDebugVersionCode"], cwd=root)


if __name__ == "__main__":
    raise SystemExit(main())
