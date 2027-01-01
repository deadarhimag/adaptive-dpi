"""Run supported project checks locally and retain revision-bound evidence."""

import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import platform
from time import monotonic
import re
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import unittest
import uuid
from xml.etree import ElementTree
import zipfile


ROOT = Path(__file__).resolve().parents[1]
CATALOG = Path(__file__).with_name("test-checks.json")
PYTHON_CASES = Path(__file__).with_name("python-test-cases.json")
SOURCE_FIELDS = ("sourceArchiveSha256", "sourceManifestSha256")
SNAPSHOT_GIT_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES"}
HEV_JVM_KIND = "hev-jvm-series"
HEV_JVM_TARGET = "scripts/test-lab/hev-jvm-series.py"
HEV_JVM_ARMS = ("wrapper", "blocking", "nio", "nio", "blocking", "wrapper")
HEV_JVM_CHECKS = {f"CHECK-TEST-LAB-HEV-JVM-{i:02}": arm for i, arm in enumerate(HEV_JVM_ARMS, 1)}
HEV_JVM_INPUTS = "ADPI_RUNNER_HEV_JVM_INPUTS"
QUIC_GO_CACHE_BINDING = "ADPI_RUNNER_QUIC_GO_CACHE_BINDING"
TUN_KINDS = {"hev-tun", "host-probe", HEV_JVM_KIND}
OWNED_KINDS = TUN_KINDS | {"pcap"}
# LAB-REGISTRY-001 acceptance criteria, independent of the selected catalog.
HOST_PROBES = {
    "CHECK-TEST-LAB-TUN-OWNER": ("namespace-cleanup-probe.py", "native"),
    "CHECK-TEST-LAB-LWIP": ("lwip-direct.py", "native"),
    "CHECK-TEST-LAB-QUIC-DIRECT": ("quic-loopback.py", "native"),
    **{f"CHECK-TEST-LAB-QUIC-{name.upper()}": ("quic-tun.py", name)
       for name in ("hev", "go", "rust", "lwip")},
}
HOST_INPUTS = {
    "hev": {"git", "hev", "cc", "make"},
    "go": {"git", "go", "goInputs", "pidfd"},
    "rust": {"git", "cc", "cargo", "rustc", "rustInputs"},
}
RUST_RESEARCH_CHECKS = {"CHECK-TEST-LAB-RUST-TUN", "CHECK-TEST-LAB-STABILITY-RUST", "CHECK-TEST-LAB-QUIC-RUST"}
UNITTEST_OUTCOMES = ("passed", "failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")
BUILD_OUTPUTS = {
    ":app:assembleDebug": "app/build/outputs/apk/debug/app-debug.apk",
    ":app:assembleRelease": "app/build/outputs/apk/release/app-release-unsigned.apk",
    ":app:assembleDebugAndroidTest": "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk",
    ":app:lintDebug": "app/build/reports/lint-results-debug.xml",
    ":app:lintRelease": "app/build/reports/lint-results-release.xml",
}
HEV_INPUTS = (
    ".native/hev/Android.mk", ".native/hev/build.mk",
    ".native/hev/third-part/yaml/Android.mk", ".native/hev/third-part/lwip/Android.mk",
    ".native/hev/third-part/hev-task-system/Android.mk",
    ".native/hev-socks5-tunnel-atomic.c", ".native/hev-tunnel-linux-diagnostic.c",
    *(".native/assets/native-licenses/" + name + ".txt"
      for name in ("hev-socks5-tunnel", "hev-socks5-core", "hev-task-system", "lwip", "yaml")),
)
LINT_SEVERITIES = ("Information", "Warning", "Error", "Fatal", "Ignore")
TERMINAL = {"passed", "failed", "skipped", "not_started", "deferred", "unavailable",
            "authorization_required", "preparation_error", "collection_error", "cancelled"}
RUN_ERRORS = ("runnerError", "revisionError", "inputError", "preparationError", "cleanupError")


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def probe(command, environment, pattern=None, *, status_only=False):
    try:
        process = subprocess.run(command, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if process.returncode:
        return None
    if status_only:
        return True
    if pattern:
        match = re.search(pattern, process.stdout, re.MULTILINE)
        return match.group(0) if match else None
    return next(iter(process.stdout.splitlines()), None)


def wrapper_command(wrapper):
    return [str(wrapper)] if os.name == "nt" else ["sh", str(wrapper)]


def wrapper_version(wrapper, environment, budget):
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(wrapper_command(wrapper) + ["--offline", "--version"], cwd=ROOT, env=environment,
                                   stdout=output, stderr=subprocess.STDOUT, **group)
        try:
            code = process.wait(timeout=budget)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            warning = cancellation_warning(process)
            if isinstance(error, KeyboardInterrupt):
                return {"status": "cancelled-cleanup-unconfirmed" if warning else "cancelled"}
            return {"status": "timeout-cancellation-unconfirmed" if warning else "timeout"}
        except (OSError, subprocess.SubprocessError):
            return {"status": "exit-cleanup-unconfirmed"}
        if process_group_warning(process):
            return {"status": "exit-cleanup-unconfirmed", "exitCode": code}
        output.seek(0)
        # Ready must be established from complete, bounded wrapper output.
        limit = 64 * 1024
        raw = output.read(limit + 1)
        if len(raw) > limit:
            return {"status": "oversized-output", "exitCode": code}
        lines = re.findall(r"^Gradle (\S+)[ \t]*\r?$", raw.decode("utf-8", errors="replace"), re.MULTILINE)
        return {"exitCode": code, "reported": lines}


def gradle_readiness(wrapper, environment, version, *, cached, java17):
    present = wrapper.is_file()
    evidence = {"present": present, "version": None, "ready": False, "configuredVersion": version,
                "distributionCached": cached, "attempts": []}
    for satisfied, reason in ((present, "missing-wrapper"), (cached, "missing-distribution"),
                              (java17, "java-17-unavailable")):
        if not satisfied:
            evidence["precondition"] = reason
            return evidence

    for budget in (12, 30):
        attempt = {"timeoutSeconds": budget}
        began = monotonic()
        try:
            outcome = wrapper_version(wrapper, environment, budget)
        except OSError as error:
            attempt.update(status="launch-error", errno=error.errno)
        else:
            if "status" in outcome:
                attempt.update(outcome)
            else:
                attempt.update(exitCode=outcome["exitCode"], versionMatch=outcome["reported"] == [version])
                attempt["status"] = ("nonzero-exit" if outcome["exitCode"] else
                                     "ready" if attempt["versionMatch"] else "wrong-version-output")
                if attempt["status"] == "ready":
                    evidence.update(ready=True, version=f"Gradle {version}")
        attempt["elapsedMs"] = round((monotonic() - began) * 1000)
        evidence["attempts"].append(attempt)
        if attempt["status"] != "timeout":
            break
    return evidence


def revision():
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT,
                                       encoding="utf-8", stderr=subprocess.PIPE).strip()

    return {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "status": git("status", "--porcelain=v1", "--untracked-files=normal")}


def tool(path, version, *, usable=None):
    present = bool(path)
    return {"present": present, "version": version,
            "ready": present and (bool(version) if usable is None else bool(usable))}


def inventory(environment):
    java_home = environment.get("JAVA_HOME")
    java = str(Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java")) if java_home else shutil.which("java")
    java = java if java and Path(java).is_file() else None
    if java:
        environment["PATH"] = str(Path(java).parent) + os.pathsep + environment.get("PATH", "")
    sdk_home = environment.get("ANDROID_HOME") or environment.get("ANDROID_SDK_ROOT")
    sdk = Path(sdk_home) if sdk_home else None
    if sdk:
        environment.setdefault("ANDROID_HOME", str(sdk))
    emulator = sdk / "emulator" / ("emulator.exe" if os.name == "nt" else "emulator") if sdk else None
    emulator = emulator if emulator and emulator.is_file() else None
    bash_value = environment.get("RECOVERY_TEST_BASH")
    bash = shutil.which(bash_value, path=environment.get("PATH")) if bash_value else (
        shutil.which("bash") if os.name != "nt" else None)
    if bash:
        environment["RECOVERY_TEST_BASH"] = bash
    git = shutil.which("git")
    wrapper = ROOT / ("gradlew.bat" if os.name == "nt" else "gradlew")
    properties = ROOT / "gradle/wrapper/gradle-wrapper.properties"
    wrapper_match = re.search(r"gradle-([\d.]+)-bin\.zip", properties.read_text(encoding="utf-8"))
    java_version = probe([java, "-version"], environment, r"^(openjdk|java) version .*") if java else None
    java17 = bool(java_version and re.search(r'version "17[."]', java_version))
    gradle_home = Path(environment.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    distribution = f"gradle-{wrapper_match[1]}" if wrapper_match else ""
    executable = "gradle.bat" if os.name == "nt" else "gradle"
    cache_path = gradle_home / "wrapper/dists" / f"{distribution}-bin"
    cached = bool(distribution and any(
        (marker.parent / distribution / "bin" / executable).is_file()
        for marker in cache_path.glob(f"*/{distribution}-bin.zip.ok")
    ))
    # A cached distribution avoids a Gradle Wrapper download. It does not prove dependency readiness.
    platforms = sorted(path.name for path in (sdk / "platforms").glob("android-*")
                       if (path / "android.jar").is_file()) if sdk else []
    ndks = sorted(path.name for path in (sdk / "ndk").glob("*") if (path / "source.properties").is_file()) if sdk else []
    versions = tomllib.loads((ROOT / "gradle/libs.versions.toml").read_text(encoding="utf-8"))["versions"]
    compile_platform = f"android-{versions['android-compile']}"
    ndk_match = re.search(r'ndkVersion = "([^"]+)"', (ROOT / "vpn/build.gradle.kts").read_text(encoding="utf-8"))
    expected_ndk = ndk_match[1] if ndk_match else None
    build_tools_match = re.search(r"build-tools;([\d.]+)", (ROOT / ".github/workflows/android-build.yml")
                                  .read_text(encoding="utf-8"))
    expected_build_tools = build_tools_match[1] if build_tools_match else None
    build_tools = sorted(path.name for path in (sdk / "build-tools").glob("*")
                         if (path / "source.properties").is_file()) if sdk else []
    hev_ready = all((ROOT / name).is_file() for name in HEV_INPUTS)
    avds = None
    if emulator:
        # Listing AVDs does not contact adb or launch an emulator.
        avds = probe([str(emulator), "-list-avds"], environment)
    bash_version = probe([bash, "--version"], environment) if bash else None
    bash_usable = bool(bash_version and "GNU bash" in bash_version and probe(
        [bash, "-c", "command -v awk >/dev/null && command -v sed >/dev/null && echo READY"], environment) == "READY")
    openssl = shutil.which(environment.get("DOMAIN_RESEARCH_OPENSSL", "openssl"), path=environment.get("PATH"))
    openssl_version = probe([openssl, "version"], environment, r"^OpenSSL 3\..+") if openssl else None
    system = platform.system()
    linux_tools = {}
    if system == "Linux":
        quic_ready = probe([sys.executable, "-B", "scripts/test-lab/quic-loopback.py", "--check"],
                           environment, status_only=True)
        linux_tools["quic"] = tool(quic_ready, None, usable=quic_ready)
        pidfd_present = hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")
        pidfd_ready = False
        if pidfd_present:
            try:
                os.close(os.pidfd_open(os.getpid()))
                pidfd_ready = True
            except OSError:
                pass
        linux_tools["pidfd"] = tool(pidfd_present, None, usable=pidfd_ready)
        offline_probes = {**environment, "GOTOOLCHAIN": "local", "RUSTUP_AUTO_INSTALL": "0"}
        for name, version_flag in (("cc", "--version"), ("ip", "-Version"), ("ethtool", "--version"),
                                   ("unshare", "--version"), ("make", "--version"), ("go", "version"),
                                   ("cargo", "--version"), ("rustc", "--version")):
            path = shutil.which(name, path=environment.get("PATH"))
            linux_tools[name] = tool(path, probe([path, version_flag], offline_probes) if path else None)
        for candidate in ("go", "rust"):
            result = probe([sys.executable, "-B", "scripts/test-lab/hev_tun.py", "--candidate", candidate,
                            "--check-inputs"], offline_probes)
            inputs_ready = result == "candidate input locations available"
            manifest = environment.get("ADPI_LAB_INPUTS")
            declared = bool(manifest and Path(manifest).is_absolute() and Path(manifest).is_file())
            linux_tools[f"{candidate}Inputs"] = tool(inputs_ready or declared, None, usable=inputs_ready)
    facts = {"os": system, "osVersion": platform.version(), "kernel": platform.release(),
            "privileged": system == "Linux" and os.geteuid() == 0,
            "tunDevice": system == "Linux" and Path("/dev/net/tun").is_char_device(),
            "abi": platform.machine(), "cpuCount": os.cpu_count(),
            "tools": {"python": tool(sys.executable, platform.python_version()),
                      "git": tool(git, probe([git, "--version"], environment) if git else None),
                      "java": tool(java, java_version, usable=java17),
                      "sdk": {**tool(sdk and sdk.is_dir(), ", ".join(platforms) or None,
                                     usable=compile_platform in platforms and expected_ndk in ndks
                                     and expected_build_tools in build_tools),
                              "platforms": platforms, "ndkVersions": ndks, "buildToolsVersions": build_tools,
                              "compilePlatformRequired": compile_platform, "ndkRequired": expected_ndk,
                              "buildToolsRequired": expected_build_tools},
                      "hev": tool((ROOT / ".native/hev").is_dir(), None, usable=hev_ready),
                      "emulator": {**tool(emulator, probe([str(emulator), "-version"], environment,
                                                        r"^.*Android emulator version [\d.]+.*") if emulator else None,
                                          usable=False),
                                   "avdListingHasOutput": bool(avds), "accelerationAndBoot": "not_checked"},
                      "bash": tool(bash, bash_version, usable=bash_usable),
                      "openssl": tool(openssl, openssl_version), **linux_tools}}
    # Run the wrapper last. An unconfirmed exit must go directly to the admission decision.
    facts["tools"]["gradle"] = gradle_readiness(wrapper, environment, wrapper_match[1] if wrapper_match else None,
                                                cached=cached, java17=java17)
    return facts



def select(catalog, identifiers, full):
    by_id = {check["id"]: check for check in catalog}
    if len(by_id) != len(catalog):
        raise ValueError("duplicate check ID in catalog")
    unknown = set(identifiers) - by_id.keys()
    if unknown:
        raise ValueError("unknown check ID: " + ", ".join(sorted(unknown)))
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("duplicate selected check ID")
    return set(by_id) if full else set(identifiers)


def lab_plan(catalog, profile):
    identifiers = catalog["labProfiles"][profile]
    selected = select(catalog["checks"], identifiers, False)
    if not selected or len(selected) != len(identifiers):
        raise ValueError(f"empty or duplicate check in laboratory profile: {profile}")
    plan = [check for check in catalog["checks"] if check["id"] in selected]
    if profile == "host":
        if selected & RUST_RESEARCH_CHECKS:
            raise ValueError(f"research-only checks in LAB-HOST: {sorted(selected & RUST_RESEARCH_CHECKS)}")
        registry = (ROOT / "docs/TEST_PLAN.md").read_text(encoding="utf-8")
        _, marker, registry = registry.partition("### LAB-REGISTRY-001")
        if not marker:
            raise ValueError("required LAB-REGISTRY-001 section missing")
        registry = registry.split("\n## ", 1)[0]
        mandatory = set(re.findall(r"\*\*H\*\* `(CHECK-[A-Z0-9-]+)`", registry))
        if not mandatory or mandatory - selected:
            raise ValueError(f"mandatory LAB-HOST checks missing: {sorted(mandatory - selected)}")
        ids = [row["id"] for row in plan]
        start = ids.index(next(iter(HEV_JVM_CHECKS)))
        if ids[start:start + len(HEV_JVM_CHECKS)] != list(HEV_JVM_CHECKS):
            raise ValueError("LAB-HOST JVM comparison positions are missing, moved or reordered")
        for check in plan:
            verify_host_launch(check)
    return plan


def selected_checks(document, identifiers=(), *, full=False, profile=None, snapshot=False):
    if profile:
        return lab_plan(document, profile)
    catalog = document["checks"]
    selected = select(catalog, identifiers, full)
    if not snapshot and "CHECK-PRIVACY" in selected:
        selected |= select(catalog, ["CHECK-PRIVACY-WORKTREE"], False)
    return [check for check in catalog if check["id"] in selected]


def android_ci_plan(catalog, workflow):
    """Project the explicitly registered workflow checks without loading or running Actions."""
    steps = []
    known = {check["id"]: check for check in catalog}
    monitored_commands = re.compile(
        r"test-diagnostics-on-emulator\.sh|run-gradle-ci\.sh|qualify-hosted-(?:android|(?:session-)?export)\.sh"
        r"|test_runner\.py --portable-host ci|scripts/kernel-ops-pcap\.py"
    )
    host_required = False
    for section in re.split(r"(?m)^      - name: ", workflow)[1:]:
        identities = re.findall(r"(?m)^        id: ([a-z0-9_]+)$", section)
        registrations = re.findall(r"(?m)^        # test-plan: (.+)$", section)
        if not registrations and not monitored_commands.search(section):
            continue
        if len(identities) != 1 or len(registrations) != 1:
            raise ValueError(f"monitored Android CI step needs one ID and one test-plan registration: {section.splitlines()[0]}")
        keys = registrations[0].split()
        if not keys or len(keys) != len(set(keys)) or any(key not in known for key in keys):
            raise ValueError(f"invalid Android CI registry references: {identities[0]}")
        if identities[0] == "host_runner_tests":
            commands = section.partition("\n        run: |\n")[2].strip().splitlines()
            if (keys != ["CHECK-1B-HOST"] or re.search(r"(?m)^        (?:if|shell|continue-on-error):", section)
                    or [line.strip() for line in commands] != [
                        "source .github/scripts/ci-progress.sh",
                        "ci_progress_enable_checks",
                        "ci_progress host start run",
                        "ci_progress_run_host_stage plan python3 -B scripts/test_runner.py --validate-plan",
                        "ci_progress_run_host_stage registered-tests python3 -B scripts/test_runner.py --portable-host ci",
                        "ci_progress host finish-pass run",
                    ]):
                raise ValueError("Host CI step must run the full registered CHECK-1B-HOST suite")
            host_required = True
        steps.append({"id": identities[0], "checks": keys,
                      "local": [key for key in keys if known[key]["kind"] != "deferred"],
                      "executionStatus": "not_started"})
    if not host_required or len({step["id"] for step in steps}) != len(steps):
        raise ValueError("missing or duplicate Android CI plan steps")
    return {"profile": "android-ci", "executionStatus": "not_started", "steps": steps}


def plan_record(catalog, checks, profile):
    normalized = json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {"profile": profile, "selected": [check["id"] for check in checks],
            "catalogSha256": hashlib.sha256(normalized.encode("ascii")).hexdigest()}


def reconcile_checks(expected, outcomes):
    """Compare a registry selection to closed outcomes from one verified attempt."""
    expected_ids = list(expected)
    expected = set(expected_ids)
    if len(expected) != len(expected_ids):
        raise ValueError("duplicate expected check ID")
    counts = Counter(row["id"] for row in outcomes)
    missing = sorted(expected - counts.keys())
    unexpected = sorted(counts.keys() - expected)
    duplicate = sorted(key for key, count in counts.items() if count > 1)
    not_passed = sorted({row["id"] for row in outcomes if row["status"] != "passed"})
    return {"missing": missing, "unexpected": unexpected, "duplicate": duplicate, "notPassed": not_passed,
            "success": bool(expected) and not (missing or unexpected or duplicate or not_passed)}


def verify_host_launch(row):
    """Fixed execution contracts for bounded host workload families."""
    key = row["id"]
    candidate = row.get("candidate")
    required = {"python", "ip", "unshare"}
    series = long = False
    tun = True
    if key in HEV_JVM_CHECKS:
        if (row.get("kind") != HEV_JVM_KIND or row.get("target") != HEV_JVM_TARGET
                or row.get("arm") != HEV_JVM_CHECKS[key] or row.get("systems") != ["Linux"]
                or not row.get("permission") or row.get("requiresTun", True) is not True
                or row.get("requiresProjectGit", False)
                or not {"python", "git", "java", "hev", "ip", "unshare"} <= set(row.get("needs", ()))
                or not (ROOT / HEV_JVM_TARGET).is_file()):
            raise ValueError(f"invalid required LAB-HOST JVM comparison position: {key}")
        return
    if row["kind"] == HEV_JVM_KIND:
        raise ValueError(f"unscheduled LAB-HOST JVM comparison position: {key}")
    if key in HOST_PROBES:
        script, candidate = HOST_PROBES[key]
        kind = "host-probe"
        tun = key != "CHECK-TEST-LAB-QUIC-DIRECT"
        if key == "CHECK-TEST-LAB-TUN-OWNER":
            required.add("pidfd")
        elif key == "CHECK-TEST-LAB-LWIP":
            required |= HOST_INPUTS["hev"]
        else:
            required |= {"quic", "openssl"}
            if tun:
                required |= HOST_INPUTS["hev" if candidate == "lwip" else candidate]
    elif key == "CHECK-TEST-LAB-PCAP":
        script, kind, candidate, tun = "kernel-ops-pcap.py", "pcap", None, False
        required |= {"ethtool", "cc"}
    elif key in {"CHECK-TEST-LAB-HEV", "CHECK-TEST-LAB-GO-TUN", "CHECK-TEST-LAB-RUST-TUN",
                 "CHECK-TEST-LAB-STABILITY", "CHECK-TEST-LAB-STABILITY-GO", "CHECK-TEST-LAB-STABILITY-RUST"}:
        script, kind = "hev_tun.py", "hev-tun"
        suffix = key.removeprefix("CHECK-TEST-LAB-")
        long = suffix.startswith("STABILITY")
        candidate = "go" if "GO" in suffix else "rust" if "RUST" in suffix else "hev"
        required |= HOST_INPUTS[candidate]
        series = True
    else:
        if key == "CHECK-1B-DNS-RESEARCH" and (
                row.get("kind") != "unittest" or row.get("target") != "test_dns_research.py"
                or "python" not in row.get("needs", ()) or "Linux" not in row.get("systems", ())):
            raise ValueError(f"invalid required LAB-HOST workload: {key}")
        return
    target = ("scripts/" if kind == "pcap" else "scripts/test-lab/") + script
    default_candidate = "native" if kind == "host-probe" else "hev" if kind == "hev-tun" else None
    if (row.get("kind") != kind or row.get("target") != target or not (ROOT / target).is_file()
            or row.get("candidate", default_candidate) != candidate or not row.get("permission")
            or row.get("systems") != ["Linux"] or not required <= set(row.get("needs", ()))
            or row.get("requiresTun", kind != "pcap") is not tun
            or row.get("series", False) is not series or row.get("long", False) is not long
            or row.get("requiresProjectGit", False)):
        raise ValueError(f"invalid required LAB-HOST workload or prerequisites: {key}")


def load_source(arguments):
    archive, manifest, commit, tree, archive_sha, manifest_sha = arguments
    spec = spec_from_file_location("source_snapshot", ROOT / "scripts/test-lab/verify-source.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    verified = module.authenticated(Path(archive), Path(manifest), commit, tree, archive_sha, manifest_sha)
    return module.SourceSnapshot(verified, manifest_sha)


def source_revision(source):
    return source.revision(ROOT, generated=True) if source is not None else revision()


def invocation_environment(profile, environment, source=None):
    system = platform.system()
    if profile in {"host", "stability"} and system == "Linux" and os.geteuid() == 0:
        return None, {"os": system, "tools": {}}, "run the host profile as an ordinary user"
    try:
        baseline = source_revision(source)
    except (OSError, ValueError) as error:
        if source is not None:
            return None, {"os": system, "tools": {}}, f"snapshot check failed: {type(error).__name__}"
        if isinstance(error, FileNotFoundError):
            return None, {"os": system, "tools": {}}, "Git executable not found; checkout identity unavailable"
        return None, {"os": system, "tools": {}}, "cannot establish Git checkout identity"
    except subprocess.SubprocessError:
        return None, {"os": system, "tools": {}}, "cannot establish Git checkout identity"
    tools = inventory(environment)
    attempts = tools["tools"].get("gradle", {}).get("attempts", ())
    if any(item["status"].endswith("-unconfirmed") for item in attempts):
        return baseline, tools, "Gradle preflight process cleanup is unconfirmed"
    if any(item["status"] == "cancelled" for item in attempts):
        return baseline, tools, "Gradle preflight was cancelled"
    if source is not None and tools["tools"]["hev"]["ready"]:
        tools["tools"]["hev"]["ready"] = check_snapshot_hev(environment)
    return baseline, tools, None


def check_snapshot_hev(environment):
    return probe([sys.executable, "-B", "scripts/prepare-hev.py", "--check"], environment) is not None


def origin_for(baseline, run_id):
    return {"runId": run_id, "commit": baseline["commit"], "tree": baseline.get("tree"),
            **{key: baseline[key] for key in SOURCE_FIELDS if key in baseline}}


def doctor_check(check, environment, baseline, blocker, *, exclude_git_for_snapshot=True):
    status, reason = eligibility(check, True, environment, baseline, blocker=blocker)
    technical, technical_reason = eligibility(check, True, environment, baseline, blocker=blocker,
                                             check_permissions=False)
    permission = check.get("permission")
    if check["kind"] == HEV_JVM_KIND and technical == "not_started":
        technical, technical_reason = "preparation_error", "validate approved inputs in checkpoint preflight"
    applicable = check_applicable(check, exclude_git_for_snapshot,
                                  bool(baseline and baseline.get("sourceArchiveSha256")))
    return {**check, "status": status, "reason": reason, "applicable": applicable,
            "technicalReady": technical == "not_started", "technicalStatus": technical,
            "technicalReason": technical_reason, "permissionRequired": bool(permission),
            "permissionGranted": False, "scenarioReady": status == technical == "not_started",
            "execution": {"status": "not_started"}}


def eligibility(check, selected, environment, baseline, *, allow_lab_pcap=False, allow_lab_tun=False,
                blocker=None, check_permissions=True):
    if not selected:
        return "skipped", "not selected"
    if blocker:
        return "preparation_error", blocker
    if check_permissions and check.get("permission") and check["kind"] not in OWNED_KINDS:
        return "authorization_required", check["permission"]
    if environment["os"] not in check["systems"]:
        return "unavailable", "requires " + " or ".join(check["systems"])
    if check["kind"] == "pcap":
        if check_permissions and not allow_lab_pcap:
            return "authorization_required", check["permission"]
        if environment.get("privileged"):
            return "preparation_error", "run the parent as an ordinary user"
    if check["kind"] in TUN_KINDS:
        if check_permissions and not allow_lab_tun:
            return "authorization_required", check["permission"]
        if environment.get("privileged"):
            return "preparation_error", "run the parent as an ordinary user"
        if environment.get("abi") != "x86_64":
            return "unavailable", "requires Linux amd64"
        if check.get("requiresTun", True) and not environment.get("tunDevice"):
            return "unavailable", "TUN character device not found"
    if check["kind"] == "deferred":
        return "deferred", check["target"]
    if baseline.get("sourceArchiveSha256") and check.get("requiresProjectGit"):
        return "unavailable", "requires project worktree and Git index"
    needs = check["needs"]
    if baseline.get("sourceArchiveSha256") and check["kind"] in {"jvm", "build"}:
        needs = [name for name in needs if name != "git"]
    absent = [name for name in needs if not environment["tools"][name]["present"]]
    if absent:
        return "unavailable", "tool not found: " + ", ".join(absent)
    unready = [name for name in needs if not environment["tools"][name]["ready"]]
    if unready:
        return "preparation_error", "tool not ready: " + ", ".join(unready)
    if baseline["status"]:
        return "preparation_error", "working tree is dirty; results cannot be attributed to HEAD"
    return "not_started", None


def unittest_sources(check):
    target = check["target"]
    targets = [target] if isinstance(target, str) else target
    if not targets or len(set(targets)) != len(targets):
        raise ValueError("missing or duplicate unittest targets")
    return [name if name.startswith(".github/") else f"scripts/tests/{name}" for name in targets]


def hev_jvm_arguments(snapshot, builds):
    archive, manifest, commit, tree, zip_sha, manifest_sha = snapshot
    hev, hev_sha, jvm, jvm_sha = builds
    if (not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in (zip_sha, manifest_sha, hev_sha, jvm_sha))
            or not all(re.fullmatch(r"[a-f0-9]{40}", value) for value in (commit, tree))):
        raise ValueError("invalid HEV/JVM source or build digest")
    archive, manifest, hev, jvm = (Path(value).resolve(strict=True) for value in (archive, manifest, hev, jvm))
    if not (archive.is_file() and manifest.is_file() and hev.is_dir() and jvm.is_dir()):
        raise ValueError("missing HEV/JVM source or build inputs")
    arguments = ["--snapshot", str(archive), str(manifest), commit, tree, zip_sha, manifest_sha,
                 "--hev-build", str(hev), "--hev-build-sha256", hev_sha,
                 "--jvm-build", str(jvm), "--jvm-build-sha256", jvm_sha]
    return arguments, (archive, manifest, hev, jvm)


def command_for(check, directory, identity=None, *, series_arguments=()):
    target = check["target"]
    python = [sys.executable, "-B"]
    if check["kind"] == "unittest":
        source, *additional = unittest_sources(check)
        return python + ["scripts/test_runner.py", "--unittest-worker", source, str(directory), *additional]
    if check["kind"] == "jvm":
        return python + ["scripts/test_runner.py", "--jvm-worker", str(directory)]
    if check["kind"] == "build":
        wrapper = ROOT / ("gradlew.bat" if os.name == "nt" else "gradlew")
        return wrapper_command(wrapper) + [
            "--offline", "--no-daemon", "--no-configuration-cache", "--no-build-cache",
            "--rerun-tasks", "--continue", "--max-workers=2",
            "-Pkotlin.compiler.execution.strategy=in-process", "--console=plain", *build_tasks(check),
        ]
    if check["kind"] == HEV_JVM_KIND:
        if not series_arguments:
            raise ValueError("missing frozen HEV/JVM comparison inputs")
        return python + [target, "--execute-reviewed", str(directory / "tun"),
                         "--arm", check["arm"], "--identity", json.dumps(identity), *series_arguments]
    if check["kind"] == "pcap":
        return python + ["scripts/kernel-ops-pcap.py", "--user-namespace", "--output", str(directory / "capture"),
                         "--identity", json.dumps(identity)]
    if check["kind"] == "hev-tun":
        return python + [target, "--output", str(directory / "tun"), "--identity", json.dumps(identity),
                         "--candidate", check.get("candidate", "hev"), *(["--series"] if check.get("series") else []),
                         *(["--long"] if check.get("long") else [])]
    if check["kind"] == "host-probe":
        return python + [target, "--output", str(directory / "tun"), "--identity", json.dumps(identity),
                         "--candidate", check.get("candidate", "native")]
    raise ValueError(f"unsupported check kind: {check['kind']}")


def process_group_warning(process):
    if os.name == "nt":
        # The Windows process-group flag does not provide a query for descendant membership.
        return None
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return None
    except OSError as error:
        return f"could not confirm process group cleanup: {type(error).__name__}"
    return "process group remains after leader exit"


def stop_process(process):
    if process.poll() is not None:
        return os.name != "nt" and process_group_warning(process) is None
    if os.name == "nt":
        result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        process.wait(timeout=10)
    return result.returncode == 0 if os.name == "nt" else process_group_warning(process) is None


def cancellation_warning(process):
    try:
        if stop_process(process):
            return None
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        return f"could not confirm cancellation cleanup: {type(error).__name__}"
    return "could not confirm cancellation cleanup"


def execute(command, log, environment, *, timeout=None):
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    with log.open("xb") as output:
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=output,
                                   stderr=subprocess.STDOUT, **group)
        try:
            code = process.wait() if timeout is None else process.wait(timeout=timeout)
        except KeyboardInterrupt:
            warning = cancellation_warning(process)
            return process.returncode, True, warning
        except subprocess.TimeoutExpired:
            warning = cancellation_warning(process)
            return process.returncode, False, warning or "executor timed out"
        except (OSError, subprocess.SubprocessError) as error:
            return process.returncode, False, f"could not confirm process completion: {type(error).__name__}"
        return code, False, process_group_warning(process)


class EvidenceResult(unittest.TextTestResult):
    def __init__(self, stream, descriptions, verbosity):
        super().__init__(stream, descriptions, verbosity)
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def unittest_worker(source, directory, *additional, test_class=None):
    # These are exact catalog paths. unittest discovery ignores script names with hyphens.
    paths = (source, *additional)
    parents = list(dict.fromkeys(str(path.parent) for path in paths))
    sys.path[:0] = parents
    try:
        suite = unittest.TestSuite()
        for number, path in enumerate(paths):
            spec = spec_from_file_location(f"local_check_{number}", path)
            module = module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            loader = unittest.TestLoader()
            if test_class:
                suite.addTests(loader.loadTestsFromName(test_class, module))
            else:
                suite.addTests(loader.loadTestsFromModule(module))
        return run_unittest(suite, directory)
    finally:
        for parent in parents:
            sys.path.remove(parent)


def run_unittest(suite, directory):
    result = unittest.TextTestRunner(resultclass=EvidenceResult, verbosity=2).run(suite)
    def identity(test):
        test = getattr(test, "test_case", test)  # unittest subtest evidence belongs to its parent method.
        return test.id().split(".", 1)[1] if isinstance(test, unittest.TestCase) else test.id()

    results = {
        "ran": result.testsRun, "passed": [case.split(".", 1)[1] for case in result.passed],
        "unexpectedSuccesses": [identity(test) for test in result.unexpectedSuccesses],
    }
    subtests = {}
    for field, entries in (("skipped", result.skipped), ("failures", result.failures), ("errors", result.errors),
                           ("expectedFailures", result.expectedFailures)):
        results[field] = []
        for test, _ in entries:
            if hasattr(test, "test_case"):
                subtests[identity(test)] = field
            else:
                results[field].append(identity(test))
    for case, outcome in subtests.items():
        if not any(case in results[field] for field in UNITTEST_OUTCOMES if field != "passed"):
            results[outcome].append(case)
        if case in results["passed"]:
            results["passed"].remove(case)
    exit_code = 0 if result.wasSuccessful() else 1
    try:
        save(directory / "unittest.json", results)
    except OSError as error:
        print(f"could not save unittest results: {type(error).__name__}", file=sys.stderr)
        return exit_code or 2
    return exit_code


def host_case_codes(cases):
    return {f"H{position:02d}": case for position, case in enumerate(cases, 1)}


def unittest_evidence(path, expected, cases, *, include_host_case=False):
    if not expected or len(cases) != expected or len(set(cases)) != expected:
        raise ValueError("invalid expected Python case catalog")
    raw = read(path)
    fields = UNITTEST_OUTCOMES
    if (not isinstance(raw, dict) or type(raw.get("ran")) is not int or raw["ran"] < 0
            or not all(isinstance(raw.get(field), list) and all(
                isinstance(case, str) and case for case in raw[field]
            ) for field in fields)):
        raise ValueError("invalid unittest evidence")
    outcomes = {field: len(raw[field]) for field in fields}
    observed = Counter(case for field in fields for case in raw[field])
    wanted = set(cases)
    missing = sorted(wanted - observed.keys())
    unexpected = sorted(observed.keys() - wanted)
    duplicate = sorted(case for case, count in observed.items() if count > 1)
    complete = raw["ran"] == expected == sum(outcomes.values()) and not (missing or unexpected or duplicate)
    evidence = {"success": complete and outcomes["passed"] == expected, "complete": complete,
                "expected": expected, "ran": raw["ran"], "outcomes": outcomes, "results": path.name,
                "missing": missing, "unexpected": unexpected, "duplicate": duplicate}
    if include_host_case and complete and expected - outcomes["passed"] == 1:
        failed = raw["errors"] or raw["failures"]
        if failed:
            evidence["hostCase"] = next((code for code, case in host_case_codes(cases).items() if case == failed[0]), None)
    return evidence


def python_cases(check):
    catalog = read(PYTHON_CASES)
    if catalog["schemaVersion"] != 1:
        raise ValueError("unsupported Python case catalog")
    return catalog["suites"][check["id"]]


def registered_host_suite(document):
    check, = selected_checks(document, ["CHECK-1B-HOST"])
    cases = python_cases(check)
    if not cases or len(set(cases)) != len(cases) or len(cases) != check["expectedTests"]:
        raise ValueError("invalid portable host Python case catalog")
    return check, cases


def host_cleanup_warning(warning):
    return bool(warning and (
        warning in {"process group remains after leader exit", "could not confirm cancellation cleanup"}
        or warning.startswith(("could not confirm process group cleanup: ", "could not confirm cancellation cleanup: "))
    ))


def ci_host_failure(code, cancelled, warning, missing, evidence):
    cleanup = host_cleanup_warning(warning)
    if cancelled:
        return "interrupted", cleanup
    test_failure = None
    if code == 1 and evidence and evidence["complete"]:
        if evidence["outcomes"]["errors"]:
            test_failure = "test-error"
        elif evidence["outcomes"]["failures"]:
            test_failure = "test-failure"
    if warning:
        if cleanup and test_failure:
            return test_failure, True
        return ("worker-cleanup" if cleanup else "worker"), False
    if code not in (0, 1, 2):
        return "worker", False
    if missing:
        return "result-missing", False
    if code == 2:
        return "verification", False
    if not evidence["complete"]:
        return "tests-incomplete", False
    if test_failure:
        return test_failure, False
    outcomes = evidence["outcomes"]
    if code == 0 and not any(outcomes[key] for key in ("failures", "errors", "unexpectedSuccesses")):
        return "tests-incomplete", False
    return "verification", False


def emit_ci_host_failure(detail, environment, *, case_code=None, secondary_cleanup=False):
    # Keep the emitter's fixed events on stderr. Suppress shell diagnostics, including source errors.
    program = ('source .github/scripts/ci-progress.sh >/dev/null 2>&1 || exit 1; '
               'export ADPI_CI_PROGRESS_FD=9; ci_progress host detail "$@" 9>&2 2>/dev/null')
    if secondary_cleanup:
        program += "; ci_progress host secondary worker-cleanup 9>&2 2>/dev/null"
    try:
        arguments = [detail, case_code] if case_code else [detail]
        subprocess.run(["bash", "-c", program, "host-progress", *arguments], cwd=ROOT, env=environment,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        pass  # Failure to report must preserve the test runner's result.


def portable_host(document, mode, environment):
    """Run the existing synthetic host suite or its registered quick subset."""
    if mode in {"host", "ci"} and (platform.system() != "Linux" or not shutil.which("bash")):
        raise ValueError("full portable host check requires Linux and Bash")
    check, cases = registered_host_suite(document)
    test_class = check["portableQuickClass"] if mode == "quick" else None
    expected = [case for case in cases if case.partition(".")[0] == test_class] if test_class else cases
    if not expected:
        raise ValueError("invalid portable host Python case catalog")
    source, = unittest_sources(check)
    with tempfile.TemporaryDirectory() as work:
        directory = Path(work)
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                   "--unittest-worker", source, str(directory)]
        if test_class:
            command.extend(("--test-class", test_class))
        # Android CI retains its existing job deadline for the registered host suite.
        limit = {"quick": 60, "host": 300, "ci": None}[mode]
        try:
            code, cancelled, warning = execute(command, directory / "process.log", environment, timeout=limit)
        except OSError:
            if mode == "ci":
                emit_ci_host_failure("worker", environment)
            raise
        result = directory / "unittest.json"
        missing = not result.is_file()
        early_failure = bool(cancelled or warning or missing)
        evidence = None
        inspect_after_warning = mode == "ci" and code == 1 and not (cancelled or missing) and host_cleanup_warning(warning)
        if not early_failure or inspect_after_warning:
            try:
                evidence = unittest_evidence(result, len(expected), expected, include_host_case=mode == "ci")
            except (OSError, ValueError):
                if not early_failure:
                    if mode == "ci":
                        emit_ci_host_failure("verification", environment)
                    raise
        passed = not early_failure and code == 0 and evidence["success"]
        if mode == "ci" and not passed:
            detail, secondary_cleanup = ci_host_failure(code, cancelled, warning, missing, evidence)
            case_code = evidence.get("hostCase") if detail in {"test-error", "test-failure"} else None
            emit_ci_host_failure(detail, environment, case_code=case_code, secondary_cleanup=secondary_cleanup)
        print(test_class or "host", "PASS" if passed else "FAIL", 0 if early_failure else evidence["ran"])
        return 0 if passed else 1


def build_tasks(check):
    target = check["target"]
    tasks = [target] if isinstance(target, str) else target
    if not tasks or any(task not in BUILD_OUTPUTS for task in tasks) or len(tasks) != len(set(tasks)):
        raise ValueError("unknown or duplicate build targets")
    return tasks


def process_cleanup_unconfirmed(row):
    return any(row.get(phase, {}).get("cleanup") == "unconfirmed"
               for phase in ("execution", "collection"))


@contextmanager
def fresh_build_outputs(check, *, can_restore=lambda: True):
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    saved = Path(tempfile.mkdtemp(prefix="local-build-prior-", dir=build))
    moved = {}
    try:
        for task in build_tasks(check):
            path = ROOT / BUILD_OUTPUTS[task]
            if path.exists():
                previous = saved / path.name
                path.rename(previous)
                moved[path] = previous
        yield saved
    finally:
        if can_restore():
            try:
                for path, previous in moved.items():
                    if path.exists():
                        previous.unlink()
                    else:
                        previous.rename(path)
                saved.rmdir()
            except OSError as error:
                # Leave any un-restored copy recoverable if a filesystem operation fails.
                raise OSError(f"build output recovery directory: {saved.name}") from error


def digest_file(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def artifact_reference(sha, suffix):
    return f"artifacts/{sha}{suffix}"


def retain_artifact(source, invocation):
    if source.is_symlink():
        raise ValueError("refusing symbolic link as a primary build artifact")
    directory = invocation / "artifacts"
    directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        copy = Path(temporary) / source.name
        size = shutil.copyfile(source, copy).stat().st_size
        sha = digest_file(copy)
        reference = artifact_reference(sha, source.suffix)
        target = invocation / reference
        if target.exists():
            if target.is_symlink() or target.stat().st_size != size or digest_file(target) != sha:
                raise ValueError("stored artifact hash or size mismatch")
        else:
            copy.rename(target)
    return {"artifact": reference, "bytes": size, "sha256": sha}


def artifact_content(path):
    if path.suffix == ".apk":
        with zipfile.ZipFile(path) as package:
            valid = package.testzip() is None and {"AndroidManifest.xml", "classes.dex"} <= set(package.namelist())
        return {"formatValid": valid, "policyPassed": valid, "validationScope": "ZIP CRC and required entries"}
    return lint_report_content(ElementTree.parse(path).getroot())


def lint_report_content(report):
    issues = list(report)
    if (report.tag != "issues" or report.get("format") != "6" or any(
            issue.tag != "issue" or not issue.get("id") or issue.get("severity") not in LINT_SEVERITIES
            for issue in issues)):
        return {"formatValid": False, "policyPassed": False}
    counts = Counter(issue.get("severity") for issue in issues)
    return {"formatValid": True, "policyPassed": not (counts["Fatal"] or counts["Error"]),
            "issues": len(issues), "severities": dict(sorted(counts.items()))}


def build_task_outcome(output, task):
    marker = re.search(rf"^> Task {re.escape(task)}(?: (FAILED))?[ \r]*$", output, re.MULTILINE)
    return {"completed": marker is not None, "taskSucceeded": bool(marker and not marker[1])}


def build_outcome(results, gradle_success):
    complete = all(item["completed"] and item["formatValid"] for item in results.values())
    policy_passed = complete and all(item["verified"] and item["taskSucceeded"] for item in results.values())
    return {"success": policy_passed and gradle_success, "complete": complete, "gradleSuccess": gradle_success,
            "policyPassed": policy_passed}


def build_evidence(log, check, invocation):
    output = log.read_text(encoding="utf-8", errors="replace")
    gradle_success = bool(re.search(r"^BUILD SUCCESSFUL\b", output, re.MULTILINE))
    results = {}
    for task in build_tasks(check):
        path = ROOT / BUILD_OUTPUTS[task]
        result = results[task] = {**build_task_outcome(output, task),
                                  "source": BUILD_OUTPUTS[task], "formatValid": False, "policyPassed": False}
        try:
            result.update(retain_artifact(path, invocation))
            result.update(artifact_content(invocation / result["artifact"]))
        except (OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as error:
            result["problem"] = type(error).__name__
        result["verified"] = result["formatValid"] and result["policyPassed"]
        result["contradiction"] = bool(gradle_success and result["formatValid"] and not result["policyPassed"])
    return {**build_outcome(results, gradle_success), "artifactBase": "invocation", "tasks": results}


def verify_build_evidence(scenario, source=None):
    row = read(scenario / "result.json")
    invocation = read(scenario.parent / "summary.json")
    recorded = invocation["revision"]
    if (source is None and any(key in recorded for key in SOURCE_FIELDS)
            or source is not None and recorded != source.identity):
        raise ValueError("build record requires the matching authenticated source snapshot")
    expected = origin_for(recorded, invocation["runId"])
    if row["origin"] != expected or row["id"] != scenario.name:
        raise ValueError("build record does not belong to the invocation or scenario")
    if [entry for entry in invocation["checks"] if entry["id"] == row["id"]] != [row]:
        raise ValueError("build record differs from the invocation summary")
    if invocation.get("endRevision") != invocation["revision"]:
        raise ValueError("no matching end revision for build invocation")
    evidence = row["evidence"]
    if evidence.get("artifactBase") != "invocation" or not evidence.get("tasks"):
        raise ValueError("not an invocation-bound build record")
    checks = [check for check in read(CATALOG)["checks"] if check["id"] == row["id"] and check["kind"] == "build"]
    if len(checks) != 1 or set(evidence["tasks"]) != set(build_tasks(checks[0])):
        raise ValueError("build task set differs from the runner catalog")
    output = (scenario / "process.log").read_text(encoding="utf-8", errors="replace")
    gradle_success = bool(re.search(r"^BUILD SUCCESSFUL\b", output, re.MULTILINE))
    replay = {}
    for task, item in evidence["tasks"].items():
        sha = item.get("sha256", "")
        if task not in BUILD_OUTPUTS or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"missing artifact identity: {task}")
        suffix = Path(BUILD_OUTPUTS[task]).suffix
        reference = artifact_reference(sha, suffix)
        path = scenario.parent / reference
        if (item.get("artifact") != reference or path.is_symlink()
                or path.stat().st_size != item["bytes"] or digest_file(path) != sha):
            raise ValueError(f"artifact hash or size mismatch: {task}")
        facts = {**build_task_outcome(output, task), **artifact_content(path)}
        facts.update(verified=facts["formatValid"] and facts["policyPassed"],
                     contradiction=bool(gradle_success and facts["formatValid"] and not facts["policyPassed"]))
        if any(item.get(key) != value for key, value in facts.items()):
            raise ValueError(f"artifact interpretation differs: {task}")
        replay[task] = facts
    outcome = build_outcome(replay, gradle_success)
    if any(evidence.get(key) != value for key, value in outcome.items()):
        raise ValueError("claimed build outcome differs from replay")
    execution = row["execution"]
    return (outcome["success"] and row["status"] == "passed" and execution["status"] == "passed"
            and type(execution["exitCode"]) is int and execution["exitCode"] == 0)


def jvm_worker(directory, collect_only, context=None):
    # Existing CI collector is reused with a local run identity. No CI or PCAP is started.
    sys.path.insert(0, str(ROOT / ".github/scripts"))
    spec = spec_from_file_location("stage1b_ci_evidence", ROOT / ".github/scripts/stage1b-evidence.py")
    evidence = module_from_spec(spec)
    spec.loader.exec_module(evidence)
    run = directory / "gradle"
    if collect_only:
        result = evidence.collect_jvm(run, directory / "primary", evidence.run_identity(run, context=context))
        return 0 if result["success"] else 1
    evidence.prepare(run, context=context)
    return evidence.run_jvm(run, evidence.run_identity(run, context=context), offline=True)


def collect(check, directory):
    log = directory / "process.log"
    if check["kind"] == "unittest":
        return unittest_evidence(directory / "unittest.json", check["expectedTests"], python_cases(check))
    if check["kind"] == "build":
        return build_evidence(log, check, directory.parent)
    validation = read(directory / "primary/jvm/validation.json")
    modules = validation["modules"]
    complete = not validation["metadataErrors"] and set(modules) == {"engine", "vpn"} and all(
        info["results"] == "complete" for info in modules.values())
    return {"success": validation["success"], "complete": complete, "validation": "primary/jvm/validation.json",
            "gradleExitCode": validation["gradleExitCode"],
            "modules": {name: {key: info.get(key) for key in ("execution", "results", "counts")}
                        for name, info in modules.items()}}


def scenario_outcome(check, directory, environment, baseline, run_id, *, attempt=None):
    result = None
    try:
        build = (fresh_build_outputs(check, can_restore=lambda: not process_cleanup_unconfirmed(result or {}))
                 if check["kind"] == "build" else nullcontext())
        with build as saved:
            result = execute_scenario(check, directory, environment, baseline, run_id, attempt=attempt)
            if saved is not None and process_cleanup_unconfirmed(result):
                result["retainedBuildOutputs"] = f"build/{saved.name}"
    except OSError as error:
        problem = f"could not prepare or restore build outputs: {error}"
        if result is None:
            return {"status": "preparation_error", "reason": problem,
                    "execution": {"status": "preparation_error", "exitCode": None, "problem": problem}}
        result["outputCleanupError"] = problem
        if result["status"] == "passed":
            result["status"] = "collection_error"
    return result


def execute_scenario(check, directory, environment, baseline, run_id, *, attempt=None):
    origin = origin_for(baseline, run_id)
    namespace_worker = check["kind"] in OWNED_KINDS
    identity = {**origin, "experimentId": uuid.UUID(int=int(run_id)).hex} if namespace_worker else None
    if attempt is not None:
        identity["checkpointAttempt"] = attempt
    if check["kind"] == HEV_JVM_KIND:
        identity.update(arm=check["arm"], seriesPosition=check["id"])
        command = command_for(check, directory, identity, series_arguments=json.loads(environment[HEV_JVM_INPUTS]))
    else:
        command = command_for(check, directory, identity)
    row = {"command": command, "startedAt": now(), "exitCode": None,
           "log": f"{check['id']}/process.log", "origin": origin}
    if identity:
        key = "captureIdentity" if check["kind"] == "pcap" else "transportIdentity"
        row[key] = identity
    context = {**origin, "attempt": "1"} if all(key in origin for key in SOURCE_FIELDS) else None
    if context and check["kind"] == "jvm":
        row["command"].extend(["--local-snapshot-context", json.dumps(context)])
    execution = row["execution"] = {"status": "preparation_error", "exitCode": None, "problem": None}
    collection = row["collection"] = {"status": "not_started", "exitCode": None, "problem": None}
    try:
        invocation_env = {**environment, "GITHUB_SHA": baseline["commit"], "GITHUB_RUN_ID": run_id,
                          "GITHUB_RUN_ATTEMPT": "1", "GITHUB_ACTIONS": "false", "PYTHONUTF8": "1"}
        row["exitCode"], cancelled, warning = execute(row["command"], directory / "process.log", invocation_env)
    except (OSError, subprocess.SubprocessError) as error:
        execution["problem"] = f"cannot start process: {type(error).__name__}"
    else:
        execution.update(exitCode=row["exitCode"], problem=warning)
        if cancelled:
            execution["status"] = "cancelled"
        elif warning:
            execution["status"] = "failed"
        elif check["kind"] == "jvm" and not (directory / "gradle/jvm-start.json").is_file():
            execution["problem"] = "JVM start record missing; see primary process log"
        elif row["exitCode"] == 0 or (check["kind"] == "unittest" and row["exitCode"] == 2):
            execution["status"] = "passed"
        else:
            execution.update(status="failed", problem="primary process exited unsuccessfully; see process log")
        if warning:
            execution["cleanup"] = "unconfirmed"
        else:
            if check["kind"] == "jvm":
                record_gradle_exit(directory, invocation_env, execution, context)
            collect_scenario(check, directory, invocation_env, row, warning, context)
    if execution["status"] != "passed":
        row["status"] = execution["status"]
    elif collection["status"] == "cancelled":
        row["status"] = "cancelled"
    elif collection["status"] != "complete":
        row["status"] = "collection_error"
    else:
        row["status"] = "passed" if row["evidence"]["success"] else "failed"
    row["finishedAt"] = now()
    return row


def record_gradle_exit(directory, environment, execution, context=None):
    try:
        identity = read(directory / "gradle/identity.json")
        process = read(directory / "gradle/jvm-process.json")
        expected = {"commit": environment["GITHUB_SHA"], "runId": environment["GITHUB_RUN_ID"],
                    "attempt": environment["GITHUB_RUN_ATTEMPT"]}
        if process["identity"] == identity and all(
            identity[key] == value for key, value in (context or expected).items()
        ):
            code = process["exitCode"]
            if type(code) is int:
                execution["gradleExitCode"] = code
    except (ValueError, OSError, TypeError, KeyError):
        # The wrapper outcome is still primary. An absent/unreadable record supplies no Gradle exit code.
        pass


def collect_scenario(check, directory, environment, row, execution_warning, context=None):
    collection = row["collection"]
    interrupted = False
    try:
        if check["kind"] == "jvm" and (directory / "gradle/identity.json").is_file() and not execution_warning:
            command = [sys.executable, "-B", "scripts/test_runner.py", "--jvm-collect", str(directory)]
            if context:
                command.extend(["--local-snapshot-context", json.dumps(context)])
            collection["command"] = command
            code, interrupted, warning = execute(command, directory / "collection.log", environment)
            collection.update(exitCode=code, problem=warning)
            if warning:
                collection.update(cleanup="unconfirmed", status="cancelled" if interrupted else "error")
                return
        if check["kind"] in OWNED_KINDS:
            pcap = check["kind"] == "pcap"
            artifact = "capture" if pcap else "tun"
            identity = row["captureIdentity" if pcap else "transportIdentity"]
            status = read(directory / artifact / "status.json")
            if not isinstance(status, dict) or status.get("outcome") not in ("passed", "failed", "preparation_error"):
                raise ValueError("malformed isolated scenario status")
            if status.get("identity") != identity:
                raise ValueError("isolated scenario status belongs to another experiment")
            if (check["kind"] == HEV_JVM_KIND and row["execution"]["status"] == "passed"
                    and status["outcome"] != "passed"):
                raise ValueError("HEV/JVM status contradicts the process exit")
            row["evidence"] = {"success": False, "complete": False, "statusRecord": f"{artifact}/status.json"}
            if row["execution"]["status"] == "failed":
                if status["outcome"] == "preparation_error":
                    row["execution"].update(status="preparation_error",
                                            problem=f"isolated {artifact} preparation or launch failed")
                elif status["outcome"] == "failed" and isinstance(status.get("problem"), str):
                    row["execution"]["problem"] = status["problem"]
                    if status["problem"] == "WorkerTimeout":
                        budget = status.get("workerTimeoutSeconds")
                        if type(budget) is not int or budget <= 0:
                            raise ValueError("invalid isolated worker timeout budget")
                        row["execution"]["problem"] = f"isolated {artifact} worker command exceeded {budget} s"
            for field in ("workerExit", "cleanupProblem"):
                if field in status:
                    row["evidence"][field] = status[field]
            if row["execution"]["status"] == "passed" and not execution_warning:
                if check["kind"] == HEV_JVM_KIND:
                    command = row["command"].copy()
                    command[3] = "--verify-attempt"
                else:
                    command = [sys.executable, "-B", check["target"], "--verify", str(directory / artifact),
                               "--identity", json.dumps(identity)]
                if not pcap and check["kind"] != HEV_JVM_KIND:
                    command.extend(["--candidate", check.get("candidate",
                                    "hev" if check["kind"] == "hev-tun" else "native")])
                    if check.get("series"):
                        command.append("--series")
                    if check.get("long"):
                        command.append("--long")
                collection["command"] = command
                code, interrupted, warning = execute(command, directory / "collection.log", environment)
                collection.update(exitCode=code, problem=warning)
                if warning:
                    collection.update(cleanup="unconfirmed", status="cancelled" if interrupted else "error")
                    return
                if (code == 0 and not interrupted and check["kind"] == HEV_JVM_KIND
                        and check["id"] == next(reversed(HEV_JVM_CHECKS))):
                    contrast = [sys.executable, "-B", HEV_JVM_TARGET, "--verify-contrasts",
                                *(str(directory.parent / key / "tun") for key in HEV_JVM_CHECKS),
                                *json.loads(environment[HEV_JVM_INPUTS])]
                    code, interrupted, warning = execute(contrast, directory / "contrasts.json", environment)
                    collection.update(contrastCommand=contrast, exitCode=code, problem=warning)
                    if warning:
                        collection.update(cleanup="unconfirmed", status="cancelled" if interrupted else "error")
                        return
                row["evidence"].update(success=code == 0 and not interrupted, complete=code == 0 and not interrupted)
        else:
            if context and check["kind"] == "jvm":
                observed = read(directory / "primary/jvm/validation.json")["identity"]
                if not isinstance(observed, dict) or any(observed.get(key) != value for key, value in context.items()):
                    raise ValueError("JVM collection does not match authenticated source")
            row["evidence"] = collect(check, directory)
        complete = row["evidence"].get("complete", row["evidence"]["success"])
        collection["status"] = "complete" if complete else "incomplete"
        if check["kind"] == "jvm" and collection["exitCode"] not in (0, 1):
            collection.update(status="error", problem="JVM collector did not complete normally")
        if collection["status"] == "incomplete":
            collection["problem"] = row["evidence"].get("problem", "evidence did not meet completeness checks")
    except (ValueError, KeyError, OSError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        problem = f"cannot collect evidence: {type(error).__name__}"
        collection.update(status="missing" if isinstance(error, FileNotFoundError) else "error", problem=problem)
        row.setdefault("evidence", {"success": False, "problem": problem})
    if interrupted:
        collection["status"] = "cancelled"


@contextmanager
def gradle_lock(check, *, can_release=lambda: True):
    if check["kind"] not in {"jvm", "build"}:
        yield
        return
    lock = ROOT / "build/local-test-gradle.lock"
    lock.parent.mkdir(exist_ok=True)
    lock.mkdir()  # Atomic. Own the result paths until collection is complete.
    try:
        yield
    finally:
        if can_release():
            lock.rmdir()


def checkpoint_reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def checkpoint_stat(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def checkpoint_link_target(path, nodes):
    """Resolve relative file aliases without normalizing away intermediate components."""
    seen = set()
    while stat.S_ISLNK(nodes[path][0].st_mode):
        if path in seen:
            raise ValueError("cyclic checkpoint toolchain link")
        seen.add(path)
        target = nodes[path][1]
        if not target or target.startswith("/"):
            raise ValueError("checkpoint toolchain link must be relative")
        parent = path[:-1]
        components = target.split("/")
        for index, name in enumerate(components):
            if name == "..":
                if not parent:
                    raise ValueError("checkpoint toolchain link leaves its root")
                parent = parent[:-1]
            elif name not in ("", "."):
                parent += (name,)
            if parent not in nodes:
                raise ValueError("missing checkpoint toolchain link target")
            if index < len(components) - 1 and not stat.S_ISDIR(nodes[parent][0].st_mode):
                raise ValueError("checkpoint toolchain link traverses a non-directory")
        path = parent
    if not stat.S_ISREG(nodes[path][0].st_mode):
        raise ValueError("checkpoint toolchain link must resolve to a regular file")
    return path


def checkpoint_python_external(root, key, *, multiarch=None, etc=Path("/etc")):
    """Only the versioned system hook and shared-library SONAME chain may leave stdlib."""
    name = root.name
    if not re.fullmatch(r"python3\.\d+", name):
        return None
    if key == ("sitecustomize.py",):
        target = etc / name / "sitecustomize.py"
        return (target,), (str(target),)
    version = name.removeprefix("python")
    if (multiarch and re.fullmatch(r"[a-z0-9_]+-linux-gnu", multiarch)
            and key == (f"config-{version}-{multiarch}", f"lib{name}.so")):
        base = root.parent / multiarch / f"lib{name}.so.1"
        return (base, base.with_name(base.name + ".0")), (
            f"../../{multiarch}/{base.name}",)
    return None


def checkpoint_python_chain(alias, targets, initial, *, metadata):
    records = []
    for path, target in zip((alias, *targets[:-1]), targets, strict=True):
        info = path.lstat()
        if checkpoint_reparse(info) or not stat.S_ISLNK(info.st_mode):
            raise ValueError("unexpected Python runtime link chain")
        text = os.readlink(path)
        # The inventory did not record the SONAME link text. Accept only the exact
        # final name in its own directory, whether written relatively or absolutely.
        allowed = initial if path == alias else (target.name, str(target))
        if text not in allowed or path.parent.resolve(strict=True) != path.parent:
            raise ValueError("unexpected Python runtime link destination")
        records.append((str(path), info.st_mode, checkpoint_stat(info), text))
    terminal = targets[-1]
    info = terminal.lstat()
    if (checkpoint_reparse(info) or not stat.S_ISREG(info.st_mode)
            or terminal.resolve(strict=True) != terminal or alias.resolve(strict=True) != terminal
            or not os.path.samestat(alias.stat(), info)):
        raise ValueError("invalid Python runtime link target")
    return (records, str(terminal), info.st_mode, info.st_size, checkpoint_stat(info),
            None if metadata else digest_file(terminal))


def checkpoint_tree(root, *, metadata=False, toolchain_links=False, python_runtime=False):
    """Fingerprint frozen inputs or retained evidence. Only designated toolchains allow file aliases."""
    nodes, links = {}, []
    internal_links = toolchain_links or python_runtime
    if internal_links:
        if not root.is_absolute() or ".." in root.parts:
            raise ValueError("checkpoint toolchain root must be an ordinary absolute directory")
        for ancestor in (*root.parents, root):
            info = ancestor.lstat()
            if checkpoint_reparse(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError("checkpoint toolchain root must be an ordinary absolute directory")

    def rows(path):
        info = path.lstat()
        relative = path.relative_to(root)
        key = relative.parts
        if checkpoint_reparse(info):
            raise ValueError("checkpoint inputs and evidence must not contain links")
        if stat.S_ISLNK(info.st_mode):
            if not internal_links or path == root:
                raise ValueError("checkpoint inputs and evidence must not contain links")
            if python_runtime:
                spec = checkpoint_python_external(root, key, multiarch=sysconfig.get_config_var("MULTIARCH"))
                if spec is not None:
                    yield relative.as_posix(), checkpoint_python_chain(path, *spec, metadata=metadata)
                    return
            nodes[key] = (info, os.readlink(path))
            links.append(key)
            return
        if internal_links:
            nodes[key] = (info, None)
        if stat.S_ISREG(info.st_mode):
            proof = checkpoint_stat(info) if metadata else digest_file(path)
            yield relative.as_posix(), info.st_mode, info.st_size, proof
        elif stat.S_ISDIR(info.st_mode):
            yield relative.as_posix(), info.st_mode
            if internal_links and path == root:
                yield "toolchain-root", info.st_dev, info.st_ino
            for child in sorted(path.iterdir()):
                yield from rows(child)
        else:
            raise ValueError("checkpoint input is not a regular file or directory")

    digest = hashlib.sha256()
    for row in rows(root):
        digest.update((json.dumps(row, ensure_ascii=True) + "\n").encode())
    for path in links:
        info, text = nodes[path]
        target = checkpoint_link_target(path, nodes)
        if sys.platform == "linux":
            try:
                alias = root.joinpath(*path)
                actual_info = alias.stat()
                actual = alias.resolve(strict=True)
            except RuntimeError as error:
                raise ValueError("Linux cannot resolve checkpoint toolchain link") from error
            if actual != root.joinpath(*target) or not os.path.samestat(actual_info, nodes[target][0]):
                raise ValueError("Linux checkpoint toolchain target disagrees with the verified chain")
        # Its mode, size and content are already covered by the ordinary file's row.
        row = ("link", path, info.st_mode, checkpoint_stat(info), text, target, checkpoint_stat(nodes[target][0]))
        digest.update((json.dumps(row, ensure_ascii=True) + "\n").encode())
    return digest.hexdigest()


def checkpoint_control(path, *, optional=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return
        raise
    if checkpoint_reparse(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError("checkpoint control files must be ordinary files")


@contextmanager
def checkpoint_lock(destination):
    path = destination / "run.lock"
    checkpoint_control(path, optional=True)
    with path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            acquire = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            acquire()
        except OSError as error:
            raise ValueError("another runner holds the checkpoint") from error
        yield


def write_checkpoint_receipt(fd, phase, identity, components):
    # Отдельная квитанция использует уже собранный материал штатного расчёта.
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    names = ("catalog", "selected", "baseline", "stableTools", "hostname",
             "environment", "permissions", "inputTree")
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size or info.st_nlink != 1):
            return
        record = {
            "schemaVersion": 1,
            "identity": identity,
            "phase": phase,
            "components": {name: digest(value) for name, value in zip(names, components, strict=True)},
            "entry": {
                "python": digest(sys.executable),
                "cwd": digest(os.getcwd()),
                "environment": digest(sorted(os.environ.items())),
            },
        }
        with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as receipt:
            json.dump(record, receipt)
            receipt.write("\n")
    except OSError:
        # Неполная квитанция отклоняется отдельно, итог раннера остаётся штатным.
        pass


def checkpoint_identity(catalog, selected, baseline, tools, environment, paths, permissions, *,
                        go_cache_binding=None, receipt=None):
    if not baseline or baseline.get("status"):
        raise ValueError("checkpoint requires verified clean sources")
    required = {need for check in catalog if check["id"] in selected for need in check["needs"]}
    roots = set(paths)
    toolchain_roots = set()
    go_cache_root = None
    if "hev" in required:
        roots.add(ROOT / ".native")
    for tool, names in {
        "java": ("JAVA_HOME",), "sdk": ("ANDROID_HOME",),
        "gradle": ("GRADLE_RO_DEP_CACHE",), "goInputs": ("ADPI_LAB_INPUTS",),
        "rustInputs": ("ADPI_LAB_INPUTS",),
    }.items():
        if tool not in required:
            continue
        for name in names:
            value = environment.get(name)
            if not value:
                raise ValueError(f"checkpoint requires an explicit {name}")
            path = Path(value)
            if not path.is_absolute():
                raise ValueError(f"checkpoint requires absolute {name}")
            roots.add(path)
            if platform.system() == "Linux" and tool in {"java", "sdk"}:
                toolchain_roots.add(path)
            if name == "ADPI_LAB_INPUTS":
                for candidate, key in (("go", "goInputs"), ("rust", "rustInputs")):
                    if key in required:
                        for label, location in read(path)[candidate].items():
                            if label == "cache" and candidate == "rust":
                                # Cargo updates its global cache usage database during offline builds.
                                roots.update(Path(location) / child for child in ("registry", "git"))
                            elif label != "lockSha256":
                                roots.add(Path(location))
                                if candidate == "go" and label == "cache":
                                    go_cache_root = Path(location)
    if "CHECK-1C-PLATFORM" in selected and "gradle" not in required:
        value = environment.get("GRADLE_RO_DEP_CACHE")
        if not value or not Path(value).is_absolute():
            raise ValueError("checkpoint requires an explicit absolute GRADLE_RO_DEP_CACHE")
        roots.add(Path(value))
    if "gradle" in required:
        gradle_home = environment.get("GRADLE_USER_HOME")
        if not gradle_home or not Path(gradle_home).is_absolute():
            raise ValueError("checkpoint requires an explicit absolute GRADLE_USER_HOME")
        home = Path(gradle_home)
        version = tools["tools"]["gradle"]["configuredVersion"]
        distributions = sorted(path.parent / f"gradle-{version}" for path in
                               (home / "wrapper/dists" / f"gradle-{version}-bin")
                               .glob(f"*/gradle-{version}-bin.zip.ok"))
        if len(distributions) != 1:
            raise ValueError("checkpoint requires exactly one prepared Gradle distribution")
        roots.add(distributions[0])
        roots.update(path for path in (home / "gradle.properties", home / "init.gradle",
                                      home / "init.gradle.kts", home / "init.d") if path.exists())
    for name in required & {"git", "bash", "openssl", "cc", "make", "ip", "unshare", "ethtool", "go", "cargo", "rustc"}:
        command = environment.get({"bash": "RECOVERY_TEST_BASH", "openssl": "DOMAIN_RESEARCH_OPENSSL"}.get(name, ""), name)
        executable = shutil.which(command, path=environment.get("PATH"))
        if executable:
            roots.add(Path(executable).resolve())
    if "quic" in required:
        # Keep interpreter dependencies tied to the same frozen offline venv.
        roots.add(Path(sys.prefix))
    roots.add(Path(sys.executable).resolve())
    python_runtime = None
    runtime_locations = ()
    if sys.platform == "linux":
        # A copy-venv still imports the base standard library and extension modules.
        runtime_locations = (Path(sysconfig.get_path("stdlib", vars={"base": sys.base_prefix,
                             "platbase": sys.base_exec_prefix})), Path(sys._base_executable))
        python_runtime, base_executable = (path.resolve(strict=True) for path in runtime_locations)
        roots.update((python_runtime, base_executable))
    if not all(path.is_absolute() for path in roots):
        raise ValueError("checkpoint input paths must be absolute")
    stable_tools = json.loads(json.dumps(tools))
    for attempt in stable_tools["tools"].get("gradle", {}).get("attempts", []):
        attempt.pop("elapsedMs", None)
    if "branch" in baseline and not all(key in baseline for key in SOURCE_FIELDS):
        index = subprocess.check_output(["git", "rev-parse", "--git-path", "index"],
                                        cwd=ROOT, encoding="utf-8").strip()
        roots.add(ROOT / index)
    roots = sorted(roots)
    # Hash content once for portable identity. Walk inexpensive metadata between groups.
    # An explicitly declared single file is cheap enough to rehash at each boundary.
    explicit_files = {path for path in paths if path.is_file()}

    def fingerprint(path, *, metadata=False):
        if path == python_runtime:
            return checkpoint_tree(path, metadata=metadata, python_runtime=True)
        if path in toolchain_roots:
            return checkpoint_tree(path, metadata=metadata, toolchain_links=True)
        return checkpoint_tree(path, metadata=metadata)

    def stamp():
        resolved_runtime = tuple(path.resolve(strict=True) for path in runtime_locations)
        return resolved_runtime, [(fingerprint(path, metadata=True),
                                   fingerprint(path) if path in explicit_files else None) for path in roots]

    before = stamp()
    if runtime_locations and before[0] != (python_runtime, base_executable):
        raise ValueError("Python runtime changed during initial verification")
    material = [(str(path), fingerprint(path)) for path in roots]
    if before != stamp():
        raise ValueError("checkpoint inputs changed during initial verification")
    identity = [catalog, sorted(selected), baseline, stable_tools, platform.node(), sorted(environment.items()),
                permissions, material]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if go_cache_binding is not None and go_cache_root is not None:
        go_cache_binding.update(root=str(go_cache_root.resolve(strict=True)),
                                sha256=dict(material)[str(go_cache_root)], checkpointIdentity=digest)
    if receipt is not None:
        write_checkpoint_receipt(*receipt, digest, identity)
    return digest, lambda: before == stamp()


def checkpoint_owner_gone(receipt):
    boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    pid, tick = receipt["pid"], receipt["startTick"]
    if receipt["boot"] != boot or type(pid) is not int or pid <= 1 or type(tick) is not int or tick <= 0:
        return False
    try:
        fields = (Path("/proc") / str(pid) / "stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return True
    return int(fields[19]) != tick


def owned_cleanup(check, path, baseline, run, token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
        return "unconfirmed"
    binding = {**origin_for(baseline, run["runId"]), "experimentId": run["experimentId"],
               "checkpointAttempt": token}
    if check["kind"] == HEV_JVM_KIND:
        binding.update(arm=check["arm"], seriesPosition=check["id"])
    capsule = path / ("capture" if check["kind"] == "pcap" else "tun")
    try:
        checkpoint_control(capsule / "owner-cleanup.json")
        receipt = read(capsule / "owner-cleanup.json")
        if (receipt["identity"] != binding or receipt["state"] not in ("not_started", "released")
                or not checkpoint_owner_gone(receipt)):
            return "unconfirmed"
        if check["kind"] == HEV_JVM_KIND:
            command = [sys.executable, "-B", HEV_JVM_TARGET, "--verify-cleanup", str(capsule),
                       "--identity", json.dumps(binding)]
        else:
            command = command_for(check, path, binding)
            command[command.index("--output")] = "--verify-cleanup"
            if check["kind"] == "pcap":
                command.remove("--user-namespace")
        check_result = subprocess.run(command, cwd=ROOT, timeout=30, check=False)
        return receipt["state"] if check_result.returncode == 0 else "unconfirmed"
    except (OSError, KeyError, TypeError, IndexError, ValueError, subprocess.SubprocessError):
        return "unconfirmed"


def preserve_cleaned_attempt(destination, state, baseline, catalog):
    active, token = state["active"], state.get("activeOwner")
    check = next((entry for entry in catalog if entry["id"] == active), None)
    if platform.system() != "Linux" or not check or check["kind"] not in OWNED_KINDS:
        raise ValueError("interrupted group has no confirmed cleanup")
    path = destination / active
    if owned_cleanup(check, path, baseline, state["run"], token) == "unconfirmed":
        raise ValueError("interrupted group has no confirmed cleanup")
    archived = f"interrupted-{active}-{token}"
    saved = destination / archived
    if saved.exists():
        raise ValueError("original attempt has already been archived")
    digest = checkpoint_tree(path)
    path.rename(saved)
    state.setdefault("retained", {})[archived] = digest
    state["active"] = None
    state.pop("activeOwner")
    save(destination / "checkpoint.json", state)


def checkpoint_restore(destination, identity, summary, catalog=()):
    for name in ("checkpoint.json", "summary.json"):
        checkpoint_control(destination / name)
        checkpoint_control(destination / f".{name}.tmp", optional=True)
    state = read(destination / "checkpoint.json")
    if state.get("unconfirmedProcessCleanup"):
        raise ValueError("interrupted group has no confirmed runner process cleanup")
    if state.get("invalidInputs") or state["identity"] != identity:
        raise ValueError("checkpoint input identity changed")
    previous = read(destination / "summary.json")
    if (previous["revision"] != summary["revision"] or previous.get("revisionError")
            or previous.get("labPermissions") != summary.get("labPermissions")
            or any(previous.get(key) != value for key, value in state["run"].items())):
        raise ValueError("checkpoint run identity changed")
    artifacts = destination / "artifacts"
    if state["artifacts"] != (checkpoint_tree(artifacts) if os.path.lexists(artifacts) else None):
        raise ValueError("checkpoint artifact store changed")
    by_id = {row["id"]: row for row in summary["checks"]}
    previous_rows = {row["id"]: row for row in previous["checks"]}
    for key, digest in state["completed"].items():
        directory = destination / key
        if key not in by_id or not by_id[key]["selected"] or checkpoint_tree(directory) != digest:
            raise ValueError("checkpoint evidence changed")
        recorded = read(directory / "result.json")
        current = by_id[key]
        if (recorded["id"] != key or recorded.get("selected") is not True
                or recorded.get("status") in {"not_started", "cancelled"}
                or recorded["collection"]["status"] == "cancelled"
                or current["status"] != "not_started"
                or (previous_rows[key]["status"] != "not_started" and previous_rows[key] != recorded)):
            raise ValueError("checkpoint completed group is inconsistent")
        current.update(recorded)
    for key, digest in state.get("retained", {}).items():
        if not re.fullmatch(r"interrupted-CHECK-[A-Z0-9-]+-[a-f0-9]{32}", key) or checkpoint_tree(destination / key) != digest:
            raise ValueError("interrupted attempt evidence changed")
    known = {"summary.json", ".summary.json.tmp", "run.lock", "artifacts", "checkpoint.json",
             ".checkpoint.json.tmp", *state["completed"], *state.get("retained", {})}
    if state["active"] is not None:
        group = state["active"]
        if group not in by_id or not by_id[group]["selected"] or group in state["completed"]:
            raise ValueError("interrupted group has no confirmed cleanup")
        if any(entry.name not in known | {group} for entry in destination.iterdir()):
            raise ValueError("unaccounted checkpoint evidence")
        preserve_cleaned_attempt(destination, state, summary["revision"], catalog)
        known.update(state["retained"])
    if any(entry.name not in known for entry in destination.iterdir()):
        raise ValueError("unaccounted checkpoint evidence")
    if any(row["status"] != "not_started" and key not in state["completed"]
           and (destination / key).exists() for key, row in previous_rows.items()):
        raise ValueError("unaccounted completed group")
    return state


def run(catalog, selected, destination, environment, *, profile=None, allow_lab_pcap=False,
        allow_lab_tun=False, source=None, checkpoint_inputs=(), resume=False, checkpoint_preflight=False,
        receipt_fd=None):
    options = dict(profile=profile, allow_lab_pcap=allow_lab_pcap, allow_lab_tun=allow_lab_tun, source=source)
    if checkpoint_preflight:
        if profile != "host" or not checkpoint_inputs or resume or os.path.lexists(destination):
            raise ValueError("checkpoint preflight requires host, frozen inputs and a new result directory")
        return run_checks(catalog, selected, destination, environment, checkpoint_inputs=checkpoint_inputs,
                          checkpoint_preflight=True, receipt_fd=receipt_fd, **options)
    if not checkpoint_inputs and not resume:
        return run_checks(catalog, selected, destination, environment, **options)
    if not checkpoint_inputs:
        raise ValueError("resume requires the original checkpoint input paths")
    if not resume:
        destination.mkdir(parents=True, exist_ok=False)
    info = destination.lstat()
    if checkpoint_reparse(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("checkpoint destination must be an ordinary directory")
    with checkpoint_lock(destination):
        return run_checks(catalog, selected, destination, environment, checkpoint_inputs=checkpoint_inputs,
                          resume=resume, receipt_fd=receipt_fd, **options)


def snapshot(summary, destination):
    assert all(row["status"] in TERMINAL for row in summary["checks"])
    summary["counts"] = dict(sorted(Counter(row["status"] for row in summary["checks"]).items()))
    summary["reconciliation"], summary["success"] = run_verdict(summary)
    save(destination / "summary.json", summary)


def check_applicable(check, profile, source_snapshot):
    return not (source_snapshot and profile and check.get("requiresProjectGit"))


def run_verdict(summary):
    plan = summary["plan"]
    inapplicable = set(plan["inapplicable"])
    expected = [key for key in plan["selected"] if key not in inapplicable]
    selected = [row for row in summary["checks"] if row["selected"] and row["id"] not in inapplicable]
    coverage = reconcile_checks(expected, selected)
    success = bool(coverage["success"] and summary.get("phase") == "finished" and summary.get("finishedAt")
                   and not summary.get("activeCheck")
                   and summary.get("revision") and summary.get("endRevision") == summary["revision"]
                   and not any(summary.get(key) for key in RUN_ERRORS))
    return coverage, success


def verify_run(summary_path, summary, catalog, checks, profile):
    plan = plan_record(catalog, checks, profile)
    source_snapshot = summary["sourceSnapshot"]
    plan["inapplicable"] = [check["id"] for check in checks if not check_applicable(check, profile, source_snapshot)]
    rows = summary["checks"]
    if (summary.get("schemaVersion") != 3 or summary.get("origin") != "local" or type(source_snapshot) is not bool
            or summary.get("phase") not in {"preparation", "execution", "finished"}
            or bool(summary.get("finishedAt")) != (summary["phase"] == "finished")
            or (summary.get("revision") and bool(summary["revision"].get("sourceArchiveSha256")) != source_snapshot)
            or summary.get("plan") != plan or [row["id"] for row in rows] != [check["id"] for check in catalog]):
        raise ValueError("summary does not match the selected checks and catalog")
    expected_origin = origin_for(summary["revision"], summary["runId"]) if summary["revision"] else None
    selected = set(plan["selected"])
    for row, check in zip(rows, catalog):
        key = check["id"]
        if (row.get("selected") is not (key in selected) or row["status"] not in TERMINAL
                or row.get("applicable") is not check_applicable(check, profile, source_snapshot)
                or (key not in selected and row["status"] != "skipped")):
            raise ValueError("invalid check row in run summary")
        if key in selected and row["status"] == "passed":
            if (row.get("origin") != expected_origin or row.get("exitCode") != 0
                    or row["execution"]["status"] != "passed" or row["execution"].get("exitCode") != 0
                    or row["collection"]["status"] != "complete" or row["evidence"]["success"] is not True
                    or read(summary_path.parent / key / "result.json") != row):
                raise ValueError(f"pass lacks matching executor evidence: {key}")
    coverage, success = run_verdict(summary)
    if summary.get("success") is not success or summary.get("reconciliation") != coverage:
        raise ValueError("saved run verdict contradicts the verified result")
    return {"reconciliation": coverage, "success": success, "phase": summary["phase"],
            "finished": bool(summary.get("finishedAt")),
            "activeCheck": summary.get("activeCheck")}


def run_checks(catalog, selected, destination, environment, *, profile=None, allow_lab_pcap=False,
               allow_lab_tun=False, source=None, checkpoint_inputs=(), resume=False, checkpoint_preflight=False,
               receipt_fd=None):
    environment = {name: value for name, value in environment.items() if name != QUIC_GO_CACHE_BINDING}
    series_selected = [key for key in HEV_JVM_CHECKS if key in selected]
    if series_selected and profile == "host" and (
            source is None or not checkpoint_inputs or HEV_JVM_INPUTS not in environment
            or len(series_selected) != len(HEV_JVM_CHECKS)):
        raise ValueError("HEV/JVM comparison requires the complete authenticated host checkpoint")
    local_id = uuid.uuid4()
    source_snapshot = source is not None
    plan = plan_record(catalog, [check for check in catalog if check["id"] in selected], profile)
    plan["inapplicable"] = [check["id"] for check in catalog
                            if check["id"] in selected and not check_applicable(check, profile, source_snapshot)]
    summary = {"schemaVersion": 3, "origin": "local", "experimentId": local_id.hex, "runId": str(local_id.int),
               "startedAt": now(), "phase": "preparation", "sourceSnapshot": source_snapshot,
               "revision": None, "checks": [], "plan": plan}
    if profile:
        summary["labProfile"] = profile
    if profile or any(check["id"] in selected and check["kind"] in OWNED_KINDS for check in catalog):
        summary["labPermissions"] = {"isolatedPcapWorker": allow_lab_pcap, "isolatedTunWorker": allow_lab_tun}
    if not checkpoint_inputs:
        destination.mkdir(parents=True, exist_ok=False)
    for check in catalog:
        active = check["id"] in selected
        summary["checks"].append({"id": check["id"], "selected": active,
                                  "status": "not_started" if active else "skipped",
                                  "applicable": check_applicable(check, profile, source_snapshot),
                                  "execution": {"status": "not_started", "exitCode": None, "problem": None},
                                  "collection": {"status": "not_started", "exitCode": None, "problem": None}})
    record_preparation = not (resume or checkpoint_preflight)
    if record_preparation:
        snapshot(summary, destination)
    try:
        baseline, tools, blocker = invocation_environment(profile, environment, source)
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        if record_preparation:
            summary.update(runnerError=type(error).__name__, phase="finished", finishedAt=now())
            snapshot(summary, destination)
        raise
    summary.update(revision=baseline, environment=tools)
    for check, row in zip(catalog, summary["checks"]):
        status, reason = eligibility(check, row["selected"], tools, baseline,
                                     allow_lab_pcap=allow_lab_pcap, allow_lab_tun=allow_lab_tun, blocker=blocker)
        if row["selected"] and check["kind"] == HEV_JVM_KIND and profile != "host":
            status, reason = "authorization_required", "requires the complete authenticated host checkpoint"
        row.update(status=status, reason=reason)
        row["execution"]["problem"] = reason
    if blocker:
        if checkpoint_preflight:
            print(json.dumps({"revision": baseline, "environment": tools, "preparationError": blocker,
                              "scenariosStarted": 0}, indent=2))
            return 1
        if resume:
            raise ValueError("existing checkpoint requires the original runnable environment")
        summary.update(preparationError=blocker, endRevision=None, phase="finished", finishedAt=now())
        snapshot(summary, destination)
        print(blocker, file=sys.stderr)
        return 1
    state = None
    go_cache_binding = {} if "CHECK-TEST-LAB-QUIC-GO" in selected else None
    if checkpoint_inputs:
        receipt = None
        if receipt_fd is not None:
            receipt = (receipt_fd, "preflight" if checkpoint_preflight else "qualification")
        identity, inputs_current = checkpoint_identity(
            catalog, selected, baseline, tools, environment, checkpoint_inputs,
            summary.get("labPermissions"), go_cache_binding=go_cache_binding, receipt=receipt,
        )
        if checkpoint_preflight:
            applicable = [row for row in summary["checks"] if row["selected"] and row["applicable"]]
            blocked = {row["id"]: row["reason"] for row in applicable if row["status"] != "not_started"}
            if series_selected and not any(key in blocked for key in series_selected):
                command = [sys.executable, "-B", HEV_JVM_TARGET, "--verify-inputs",
                           *json.loads(environment[HEV_JVM_INPUTS])]
                if subprocess.run(command, cwd=ROOT, env=environment, timeout=60, check=False).returncode:
                    blocked.update((key, "approved HEV/JVM input verification failed") for key in series_selected)
            if not inputs_current() or source_revision(source) != baseline:
                raise ValueError("inputs or source changed during checkpoint preflight")
            print(json.dumps({"identity": identity, "revision": baseline, "applicable": len(applicable),
                              "blocked": blocked, "scenariosStarted": 0}, indent=2))
            return 0 if applicable and not blocked else 1
        if resume:
            state = checkpoint_restore(destination, identity, summary, catalog)
            summary.update(state["run"])
        else:
            state = {"identity": identity, "active": None, "completed": {}, "artifacts": None,
                     "run": {key: summary[key] for key in ("runId", "experimentId", "startedAt")}}
            save(destination / "checkpoint.json", state)
    def verify_inputs():
        if state is None:
            return True
        try:
            if inputs_current():
                return True
        except (OSError, ValueError):
            pass
        summary["inputError"] = "frozen inputs changed during the run"
        state["invalidInputs"] = True
        save(destination / "checkpoint.json", state)
        return False

    summary["phase"] = "execution"
    snapshot(summary, destination)
    results = {row["id"]: row for row in summary["checks"]}
    try:
        for check, row in zip(catalog, summary["checks"]):
            if row["status"] != "not_started":
                continue
            if not verify_inputs():
                break
            if source_revision(source) != baseline:
                summary["revisionError"] = "source changed before scenario execution"
                break
            if check["kind"] == HEV_JVM_KIND:
                preceding = series_selected[:series_selected.index(check["id"])]
                if any(results[key]["status"] != "passed" for key in preceding):
                    reason = "previous HEV/JVM comparison position did not pass"
                    row.update(status="skipped", reason=reason)
                    row["execution"]["problem"] = reason
                    continue
                if check["id"] == next(reversed(HEV_JVM_CHECKS)) and any(
                        checkpoint_tree(destination / key) != state["completed"].get(key) for key in preceding):
                    summary["inputError"] = "previous HEV/JVM comparison evidence changed"
                    state["invalidInputs"] = True
                    save(destination / "checkpoint.json", state)
                    break
            verify_hev = source is not None and "hev" in check["needs"]
            if verify_hev and not check_snapshot_hev(environment):
                problem = "native inputs changed before scenario execution"
                row.update(status="preparation_error", reason=problem)
                row["execution"].update(status="preparation_error", problem=problem)
                snapshot(summary, destination)
                continue
            directory = destination / check["id"]
            owned = check["kind"] in OWNED_KINDS
            attempt = uuid.uuid4().hex if owned else None
            if state is not None:
                state["active"] = check["id"]
                if attempt:
                    state["activeOwner"] = attempt
                save(destination / "checkpoint.json", state)
            directory.mkdir()
            summary["activeCheck"] = check["id"]
            snapshot(summary, destination)
            began = monotonic()
            try:
                with gradle_lock(check, can_release=lambda: not process_cleanup_unconfirmed(row)):
                    owner = {"attempt": attempt} if attempt else {}
                    check_environment = environment
                    if check["id"] == "CHECK-1C-PLATFORM" and (profile or checkpoint_inputs):
                        check_environment = {**environment, "ADPI_FROZEN_KOTLIN_CACHE": "1"}
                    if check["id"] == "CHECK-TEST-LAB-QUIC-GO" and go_cache_binding:
                        check_environment = {**environment, QUIC_GO_CACHE_BINDING: json.dumps(go_cache_binding)}
                    row.update(scenario_outcome(check, directory, check_environment, baseline, summary["runId"], **owner))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                if owned:
                    row.update(status="failed", reason=type(error).__name__)
                    row["execution"].update(status="failed", problem=row["reason"])
                elif isinstance(error, FileExistsError):
                    row.update(status="preparation_error", reason="another local runner holds the Gradle output lock")
                    row["execution"].update(status="preparation_error", problem=row["reason"])
                else:
                    raise
            process_unclean = process_cleanup_unconfirmed(row)
            if process_unclean:
                summary["cleanupError"] = check["id"]
                if state is not None:
                    state["unconfirmedProcessCleanup"] = True
                    save(destination / "checkpoint.json", state)
            if owned:
                cleanup = "unconfirmed" if process_unclean else owned_cleanup(check, directory, baseline, summary, attempt)
                row["cleanup"] = cleanup
                if cleanup == "unconfirmed" or cleanup == "not_started" and row["status"] == "passed":
                    summary["cleanupError"] = check["id"]
            if source is not None:
                problem = None
                try:
                    if source_revision(source) != baseline:
                        raise ValueError("source changed")
                except (OSError, ValueError):
                    problem = summary["revisionError"] = "source changed during scenario"
                if not problem and verify_hev and not check_snapshot_hev(environment):
                    problem = "native inputs changed during scenario"
                if problem:
                    row.update(status="collection_error", reason=problem)
                    row["collection"].update(status="error", problem=problem)
            if not verify_inputs():
                row.update(status="collection_error", originalStatus=row["status"], reason=summary["inputError"])
            row["elapsedMs"] = round((monotonic() - began) * 1000)
            save(directory / "result.json", row)
            summary.pop("activeCheck")
            if (state is not None and not (summary.get("revisionError") or summary.get("inputError") or summary.get("cleanupError"))
                    and row["status"] != "cancelled" and row["collection"]["status"] != "cancelled"):
                state["completed"][check["id"]] = checkpoint_tree(directory)
                artifacts = destination / "artifacts"
                state["artifacts"] = checkpoint_tree(artifacts) if os.path.lexists(artifacts) else None
                state["active"] = None
                state.pop("activeOwner", None)
                save(destination / "checkpoint.json", state)
            snapshot(summary, destination)
            print(f"{check['id']} {row['status']}", flush=True)
            if (summary.get("inputError") or summary.get("revisionError") or summary.get("cleanupError")
                    or row["status"] == "cancelled" or row["collection"]["status"] == "cancelled"):
                break
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        summary["runnerError"] = type(error).__name__
        raise
    finally:
        # Keep even a partial summary if the checkout can no longer be inspected.
        try:
            summary["endRevision"] = source_revision(source)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            summary["revisionError"] = f"cannot read final revision: {type(error).__name__}"
        verify_inputs()
        summary.update(phase="finished", finishedAt=now())
        snapshot(summary, destination)
    return 0 if summary["success"] else 1


def main():
    # Internal entry point inherited by the local child process with the run identity.
    if len(sys.argv) >= 4 and sys.argv[1] == "--unittest-worker":
        if len(sys.argv) == 6 and sys.argv[4] == "--test-class":
            return unittest_worker(ROOT / sys.argv[2], Path(sys.argv[3]), test_class=sys.argv[5])
        return unittest_worker(ROOT / sys.argv[2], Path(sys.argv[3]), *(ROOT / path for path in sys.argv[4:]))
    if len(sys.argv) in (3, 5) and sys.argv[1] in {"--jvm-worker", "--jvm-collect"}:
        context = None
        if len(sys.argv) == 5 and sys.argv[3] == "--local-snapshot-context":
            context = json.loads(sys.argv[4])
        elif len(sys.argv) != 3:
            return 2
        return jvm_worker(Path(sys.argv[2]), collect_only=sys.argv[1] == "--jvm-collect", context=context)
    document = read(CATALOG)
    profiles = sorted(document["labProfiles"])
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--full", action="store_true")
    mode.add_argument("--only", nargs="+", default=[])
    mode.add_argument("--verify-build", type=Path, metavar="SCENARIO_DIRECTORY")
    mode.add_argument("--validate-plan", action="store_true", help="validate registry links and Python case declarations")
    mode.add_argument("--portable-host", choices=("quick", "host", "ci"), help="run the registered synthetic host check")
    mode.add_argument("--qualification-host", action="store_true",
                      help="execute the host profile and retain evidence, including blocked checks")
    inspection = parser.add_mutually_exclusive_group()
    inspection.add_argument("--plan", nargs="?", const="", choices=["", "android-ci", *profiles],
                            help="list a profile or an explicit --only/--full selection without probing")
    inspection.add_argument("--doctor", nargs="?", const="", choices=["", *profiles],
                            help="probe a profile or an explicit --only/--full selection without launching scenarios")
    inspection.add_argument("--verify-run", type=Path, metavar="SUMMARY_JSON",
                            help="reconcile a saved result against --only, --full or --qualification-host")
    parser.add_argument("--allow-lab-tun", action="store_true", help="allow the isolated Linux HEV TUN worker")
    parser.add_argument("--allow-lab-pcap", action="store_true", help="allow the isolated Linux capture worker")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--checkpoint-input", type=Path, action="append", default=[],
                        help="frozen external file or directory to include in a checkpoint")
    parser.add_argument("--checkpoint-preflight", action="store_true",
                        help="compute and recheck the full host checkpoint without starting scenarios")
    parser.add_argument("--resume", action="store_true", help="resume the checkpoint at --output")
    parser.add_argument("--snapshot", nargs=6, metavar=("ZIP", "MANIFEST", "COMMIT", "TREE", "ZIP_SHA256", "MANIFEST_SHA256"))
    parser.add_argument("--hev-jvm-builds", nargs=4, metavar=("HEV_DIR", "HEV_SHA256", "JVM_DIR", "JVM_SHA256"))
    if "--checkpoint-receipt-fd" in sys.argv[1:]:
        parser.add_argument("--checkpoint-receipt-fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    inspecting = args.plan is not None or args.doctor is not None or args.verify_run is not None
    named_profile = args.plan or args.doctor
    explicit_selection = args.only or args.full or args.qualification_host
    if inspecting and (args.list or args.verify_build or args.validate_plan or args.portable_host or
                       bool(named_profile) == bool(explicit_selection)):
        parser.error("inspection requires exactly one profile or explicit selection")
    if not inspecting and not (args.list or args.verify_build or args.validate_plan or args.portable_host or explicit_selection):
        parser.error("select a check, profile or runner operation")
    if inspecting and (args.checkpoint_input or args.checkpoint_preflight or args.resume or args.hev_jvm_builds):
        parser.error("checkpoints require execution or checkpoint preflight")
    if inspecting and (args.allow_lab_tun or args.allow_lab_pcap):
        parser.error("laboratory launch permissions require execution or checkpoint preflight")
    if args.plan == "android-ci":
        try:
            workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
            plan = android_ci_plan(document["checks"], workflow)
            _, cases = registered_host_suite(document)
            plan["hostCaseCodes"] = host_case_codes(cases)
            print(json.dumps(plan, indent=2))
        except (OSError, ValueError, KeyError) as error:
            print(f"cannot prepare Android CI plan: {error}", file=sys.stderr)
            return 1
        return 0
    if args.validate_plan:
        command = [sys.executable, "-B", str(ROOT / "scripts/check_test_plan.py")]
        if args.output:
            command.extend(("--output", str(args.output.resolve())))
        return subprocess.run(command, cwd=ROOT, check=False).returncode
    if args.portable_host:
        try:
            return portable_host(document, args.portable_host, dict(os.environ))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"portable host check failed: {type(error).__name__}", file=sys.stderr)
            return 1
    if args.hev_jvm_builds and not (args.qualification_host and args.snapshot and args.checkpoint_input):
        parser.error("--hev-jvm-builds requires qualification-host, an authenticated snapshot and frozen inputs")
    if (args.resume or args.checkpoint_input) and not (args.only or args.qualification_host):
        parser.error("checkpoints require --only or --qualification-host")
    if args.checkpoint_preflight and (not args.qualification_host or not args.checkpoint_input or args.resume):
        parser.error("--checkpoint-preflight requires --qualification-host and frozen inputs, without --resume")
    if args.resume and not args.checkpoint_input:
        parser.error("--resume requires the original --checkpoint-input paths")
    source = None
    environment = dict(os.environ)
    environment.pop(HEV_JVM_INPUTS, None)
    if args.hev_jvm_builds:
        try:
            arguments, paths = hev_jvm_arguments(args.snapshot, args.hev_jvm_builds)
        except (OSError, ValueError) as error:
            parser.error(f"HEV/JVM comparison inputs: {type(error).__name__}")
        environment[HEV_JVM_INPUTS] = json.dumps(arguments)
        args.checkpoint_input = list(dict.fromkeys([*args.checkpoint_input, *paths]))
    if args.snapshot:
        if args.plan is not None or args.list or args.verify_run is not None:
            parser.error("--snapshot requires execution, --doctor or --verify-build")
        try:
            source = load_source(args.snapshot)
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
            print(f"source authentication failed: {type(error).__name__}", file=sys.stderr)
            return 1
        for name in SNAPSHOT_GIT_ENV:
            environment.pop(name, None)
    if args.allow_lab_tun and not (args.qualification_host or args.only):
        parser.error("--allow-lab-tun requires --qualification-host or an explicit host selection")
    if args.allow_lab_pcap and not (args.qualification_host or
                                    "CHECK-TEST-LAB-PCAP" in args.only):
        parser.error("--allow-lab-pcap requires --qualification-host or --only CHECK-TEST-LAB-PCAP")
    if args.plan is not None or args.doctor is not None:
        profile = named_profile or ("host" if args.qualification_host else None)
        try:
            plan = selected_checks(document, args.only, full=args.full, profile=profile, snapshot=source is not None)
            result = {"plan": plan_record(document["checks"], plan, profile), "profile": profile, "checks": plan,
                      "executionStatus": "not_started"}
            ready = True
            if args.doctor is not None:
                baseline, tools, blocker = invocation_environment(profile, environment, source)
                result.update(revision=baseline, environment=tools)
                result["checks"] = [doctor_check(check, tools, baseline, blocker,
                                                 exclude_git_for_snapshot=bool(profile))
                                    for check in plan]
                applicable = [row for row in result["checks"] if row["applicable"]]
                ready = result["technicalReady"] = bool(applicable) and all(row["technicalReady"] for row in applicable)
                result["scenarioReady"] = bool(applicable) and all(row["scenarioReady"] for row in applicable)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"cannot prepare selected checks: {error}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0 if ready else 1
    if args.verify_build:
        try:
            valid = verify_build_evidence(args.verify_build, source)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
            print(f"build evidence invalid: {error}", file=sys.stderr)
            return 1
        print("build artifact identities verified")
        return 0 if valid else 1
    catalog = document["checks"]
    if args.list:
        print(json.dumps(catalog, indent=2))
        return 0
    profile = "host" if args.qualification_host else None
    try:
        archived = source is not None
        if args.verify_run:
            saved = read(args.verify_run)
            archived = saved.get("sourceSnapshot") is True
        plan = selected_checks(document, args.only, full=args.full, profile=profile, snapshot=archived)
        selected = {check["id"] for check in plan}
        if args.allow_lab_tun and not profile:
            host = {check["id"]: check for check in lab_plan(document, "host")}
            if not args.checkpoint_input or not selected <= host.keys() | RUST_RESEARCH_CHECKS:
                raise ValueError("targeted TUN requires frozen inputs and explicit laboratory groups")
            chosen = [check for check in catalog if check["id"] in selected]
            if not any(check["kind"] in TUN_KINDS for check in chosen):
                raise ValueError("targeted TUN requires a selected TUN check")
            for check in chosen:
                if check["id"] in RUST_RESEARCH_CHECKS:
                    verify_host_launch(check)
    except ValueError as error:
        parser.error(str(error))
    except (OSError, KeyError, TypeError, AttributeError) as error:
        parser.error(f"cannot read run summary: {type(error).__name__}")
    if args.verify_run:
        try:
            result = verify_run(args.verify_run, saved, catalog, plan, profile)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            print(f"run evidence invalid: {error}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2))
        return 0 if result["success"] else 1
    if not args.output:
        parser.error("--output must name a new evidence directory")
    destination = args.output.resolve()
    if source is not None and destination.is_relative_to(ROOT):
        parser.error("snapshot evidence must be outside the source tree")
    if destination.is_relative_to(ROOT) and subprocess.run(
            ["git", "check-ignore", "-q", "--", str(destination)], cwd=ROOT
    ).returncode != 0:
        parser.error("--output inside the checkout must be ignored by Git")
    receipt_fd = getattr(args, "checkpoint_receipt_fd", None)
    if (sys.platform != "linux" or profile != "host" or args.resume
            or receipt_fd is None or receipt_fd < 3):
        receipt_fd = None
    if receipt_fd is not None:
        try:
            os.set_inheritable(receipt_fd, False)
        except (OSError, OverflowError):
            receipt_fd = None
    try:
        return run(catalog, selected, destination, environment, profile=profile,
                   allow_lab_pcap=args.allow_lab_pcap, allow_lab_tun=args.allow_lab_tun, source=source,
                   checkpoint_inputs=tuple(args.checkpoint_input), resume=args.resume,
                   checkpoint_preflight=args.checkpoint_preflight, receipt_fd=receipt_fd)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"runner infrastructure error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
