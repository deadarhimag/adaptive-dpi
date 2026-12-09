"""Prepare and exercise the finite JVM slot for the HEV short TCP series."""
import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
import re
import shutil
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid

import hev_tun as h

compiler = h.load_script("transport_jvm", h.ROOT / "scripts/transport-jvm/run.py")
shared = compiler.shared_compiler()
comparison = h.load_script("hev_short_comparison", h.HERE / "hev-comparison.py")
ARMS = ("wrapper", "blocking", "nio")
ENV = ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def build_inputs():
    java = Path(shared.java_binary()).resolve(strict=True)
    jars = [shared.cached_jar(shared.compiler_cache(), key) for key in shared.COMPILER_JARS]
    sources = [*sorted(compiler.ENGINE.rglob("*.kt")), *sorted((compiler.STAND / "src").glob("*.kt"))]
    metadata = {
        "javaSha256": shared.digest(java),
        "compilerVersion": shared.KOTLIN_VERSION,
        "jars": {p.name: shared.digest(p) for p in jars},
        "sources": {p.relative_to(h.ROOT).as_posix(): shared.digest(p) for p in sources},
    }
    return java, jars, sources, metadata


def build(output):
    java, jars, sources, before = build_inputs()
    output.mkdir()
    require(compiler.command([java, "-version"], output, "java", 10) == 0, "Java failed")
    version = (output / "java.stderr").read_text(encoding="utf-8").splitlines()[0]
    require(version.startswith(('openjdk version "17.', 'java version "17.')), "Java 17 is required")
    classes = output / "classes"
    classes.mkdir()
    require(compiler.command(
        [java, "-Xmx512m", "-cp", os.pathsep.join(map(str, jars)),
         "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect", "-jvm-target", "17",
         "-classpath", os.pathsep.join(map(str, (jars[1], jars[-1]))), "-d", str(classes), *sources],
        output, "compile", 180) == 0, "compilation failed")
    require(build_inputs()[3] == before, "build input changed")
    h.save(output / "jvm-build.json", {**before, "classes": shared.class_inventory(classes)})


def approved_runtime(directory, checksum):
    record = directory / "jvm-build.json"
    require(h.identity_file(record)["sha256"] == checksum, "JVM build-set digest differs")
    java, jars, _, inputs = build_inputs()
    classes = directory / "classes"
    require(h.load(record) == {**inputs, "classes": shared.class_inventory(classes)}, "JVM runtime inputs differ")
    return [str(java), "-Xms64m", "-Xmx256m", "-cp", os.pathsep.join(map(str, (classes, jars[1]))),
            "research.transport.SeriesIngress"]


def verify_jvm(row, attempt, arm):
    fields = {"attempt", "arm", "pid", "streams", "pumpWorkers", "relayDrained", "connectCallNanos",
              "wallNanos", "processCpuNanos", "pumpCpuNanos"}
    require(isinstance(row, dict) and set(row) == fields, "invalid JVM evidence fields")
    require(row["attempt"] == attempt and row["arm"] == arm
            and type(row["pid"]) is int and row["pid"] > 0, "foreign JVM attempt, arm or process")
    require(row["streams"] == h.SERIES_FLOWS and row["pumpWorkers"] == 2 * h.SERIES_FLOWS
            and row["relayDrained"] is True, "incomplete JVM session or worker release")
    for key in ("connectCallNanos", "wallNanos", "processCpuNanos", "pumpCpuNanos"):
        number = row[key]
        require((number is None and key in ("processCpuNanos", "pumpCpuNanos")) or (type(number) is int and number >= 0),
                "invalid role duration or CPU")
    require(0 < row["connectCallNanos"] <= row["wallNanos"], "invalid JVM opening interval")


def tcp_listener(stack):
    server = stack.enter_context(socket.socket())
    server.bind(("127.0.0.1", 0))
    server.listen(h.SERIES_FLOWS)
    server.settimeout(h.TIMEOUT)
    return server


def forward(source, destination):
    started = time.thread_time_ns()
    while chunk := source.recv(8192):
        destination.sendall(chunk)
    destination.shutdown(socket.SHUT_WR)
    return time.thread_time_ns() - started


def read_ready(path, attempt, arm, pid):
    identity, variant, observed_pid, port = path.read_text(encoding="utf-8").split()
    require((identity, variant, int(observed_pid)) == (attempt, arm, pid)
            and 1 <= int(port) <= 65535, "foreign JVM ingress")
    return int(port)


def ready_port(child, path, attempt, arm):
    limit = time.monotonic() + h.TIMEOUT
    while not path.exists():
        require(child.poll() is None and time.monotonic() < limit, "JVM ingress failed to become ready")
        time.sleep(0.01)
    require(child.poll() is None, "JVM exited before the ingress was checked")
    return read_ready(path, attempt, arm, child.pid)


class JvmSeries:
    """One bounded slot per HEV trial. Only paced TCP flows are redirected."""
    def __init__(self, runtime, arm, folder, parent_attempt=None):
        self.runtime, self.arm, self.folder = runtime, arm, folder
        self.parent_attempt = parent_attempt
        self.row = None
        self.start = None

    def begin(self):
        self.start = time.monotonic_ns()

    def framing(self, lifetime, family, port):
        return None

    def start_series(self, listener, pool, family, timing):
        results = [Future() for _ in range(h.SERIES_FLOWS)]
        accepted = Future()
        pool.submit(self.collect, results, listener, family, timing, accepted)
        # TCP CONNECT and UDP ASSOCIATE use the same HEV listener.
        # Wait until this slot has accepted the four TCP streams before yielding it.
        accepted.result(timeout=h.TIMEOUT)
        return results

    def collect(self, results, listener, family, timing, accepted):
        try:
            rows = self.exchange(listener, family, timing, accepted)
        except Exception as error:
            if not accepted.done():
                accepted.set_exception(error)
            for promise in results:
                promise.set_exception(error)
        else:
            for promise, row in zip(results, rows, strict=True):
                promise.set_result(row)

    def exchange(self, listener, family, timing, accepted=None):
        self.folder.mkdir()
        attempt = self.parent_attempt or uuid.uuid4().hex
        ready = self.folder / "ready"
        env = {key: value for key, value in os.environ.items() if key not in ENV}
        with ExitStack() as lifetime:
            terminal = tcp_listener(lifetime)
            stdout = lifetime.enter_context((self.folder / "jvm.stdout").open("xb"))
            stderr = lifetime.enter_context((self.folder / "jvm.stderr").open("xb"))
            windows = lifetime.enter_context(ThreadPoolExecutor(max_workers=3 * h.SERIES_FLOWS))
            child = subprocess.Popen([*self.runtime, self.arm, str(terminal.getsockname()[1]), str(ready), attempt],
                                     stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, env=env)
            try:
                port = ready_port(child, ready, attempt, self.arm)
                java_image = (h.executed_binary(child.pid, h.executable_identity(Path(self.runtime[0])))
                              if family is not None and sys.platform.startswith("linux") else None)
                setup_start = time.monotonic_ns()
                pipes, observations = [], []
                with ExitStack() as endpoints:
                    for _ in range(h.SERIES_FLOWS):
                        upstream = endpoints.enter_context(listener.accept()[0])
                        upstream.settimeout(h.TIMEOUT)
                        if family is not None:
                            h.handshake(upstream, 1, 0, family)
                        ingress = endpoints.enter_context(socket.create_connection(("127.0.0.1", port), timeout=h.TIMEOUT))
                        pipes.extend((windows.submit(forward, upstream, ingress),
                                      windows.submit(forward, ingress, upstream)))
                        peer = endpoints.enter_context(terminal.accept()[0])
                        observations.append(windows.submit(h.series_server, peer, timing=timing))
                    setup_end = time.monotonic_ns()
                    linux = sys.platform.startswith("linux")
                    sample = h.native.process_snapshot(child.pid) if linux else None
                    if accepted is not None:
                        accepted.set_result(None)
                    rows = [task.result(timeout=h.TIMEOUT) for task in observations]
                    pump_cpu = sum(task.result(timeout=h.TIMEOUT) for task in pipes)
                require(child.wait(timeout=h.TIMEOUT) == 0, "JVM process failed")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=h.TIMEOUT)
        java = json.loads((self.folder / "jvm.stdout").read_bytes())
        verify_jvm(java, attempt, self.arm)
        require(java["pid"] == child.pid, "JVM output does not bind to the child")
        self.row = {"jvm": java, "jvmSetupSample": sample, "samplePhase": "after-accept-before-series-join",
                    "pythonSetupNanos": setup_end - setup_start, "pythonPumpWorkers": 2 * h.SERIES_FLOWS,
                    "terminalWorkers": h.SERIES_FLOWS, "jvmExit": 0, "javaImage": java_image,
                    "pythonPumpCpuNanos": pump_cpu,
                    "primary": {name: h.identity_file(self.folder / name)
                                for name in ("ready", "jvm.stdout", "jvm.stderr")}}
        return rows

    def result(self):
        require(self.row is not None, "JVM series did not finish")
        return {"arm": self.arm, "startNs": self.start, "endNs": time.monotonic_ns(), **self.row}


def local_series(runtime, arm, output):
    probe = JvmSeries(runtime, arm, output)
    with ExitStack() as lifetime:
        listener = tcp_listener(lifetime)
        client = lifetime.enter_context(ThreadPoolExecutor(max_workers=1))
        probe.begin()
        received = client.submit(h.series_client, listener.getsockname())
        rows = probe.exchange(listener, None, {})
        replies = received.result(timeout=h.TIMEOUT)
    require(dict(rows) == h.series_expected(), "fixture request evidence differs")
    require({flow: row["sha256"] for flow, row in replies["flows"].items()}
            == h.series_expected(reverse=True), "client reply evidence differs")
    h.save(output / "local-series.json", {"scope": "loopback-jvm-slot", "fixture": dict(rows),
                                         "client": replies, "roleEvidence": probe.result()})


def source_snapshot(arguments):
    archive, manifest, commit, tree, zip_sha, manifest_sha = arguments
    manifest = Path(manifest).resolve(strict=True)
    records = comparison.snapshot.authenticated(Path(archive), manifest, commit, tree, zip_sha, manifest_sha)
    return comparison.snapshot.SourceSnapshot(records, manifest_sha).revision(h.ROOT, generated=True)


def contract_for(identity, source, hev, jvm_sha):
    return {"identity": identity, "source": source, "jvmSha256": jvm_sha, "hevBuildSha256": hev["sha256"],
            "hevImage": hev["hev"], "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "kernel": os.uname().release}


def run_worker(output, workspace, parent, identity, jvm_build):
    require(os.getpid() == 1, "expected isolated namespace init")
    h.isolated(parent)
    path = output / "comparison-inputs.json"
    contract = h.load(path)
    require(contract["identity"] == identity and identity["arm"] in ARMS, "worker identity differs")
    inputs = h.identity_file(path)
    runtime = approved_runtime(jvm_build, contract["jvmSha256"])
    labels = iter(label for _, _, label in h.trial_labels(comparison.CANDIDATES))
    code = h.worker(output, parent, workspace, comparison.CANDIDATES, identity, series=True,
                    approved_image=contract["hevImage"], comparison_factory=lambda: JvmSeries(
                        runtime, identity["arm"], output / f"{next(labels)}-jvm", identity["checkpointAttempt"]))
    cleanup = output / "worker-cleanup.json"
    if cleanup.is_file():
        approved_runtime(jvm_build, contract["jvmSha256"])
        require(h.identity_file(path) == inputs, "attempt inputs changed")
        h.save(cleanup, {**h.load(cleanup), "comparisonInputs": inputs})
    return code


def verify_run(output, contract, hev, java_sha, *, owner_written=True):
    identity = contract["identity"]
    candidates = comparison.CANDIDATES
    require(h.load(output / "comparison-inputs.json") == contract, "attempt inputs differ")
    if owner_written:
        h.verify_cleanup(output, identity, candidates, verify_release=lambda: comparison.receipt(output, identity),
                         series=True)
        require(h.load(output / "status.json") == {"identity": identity, "outcome": "passed", "problem": None},
                "attempt did not pass")
        comparison.verify_owner_environment(h.load(output / "owner-cleanup.json"), contract)
    comparison.verify_artifacts(output, hev["artifacts"])
    h.verify_trials(output, candidates, identity=identity, series=True)
    rows = []
    for _, _, label in h.trial_labels(candidates):
        row = h.load(output / f"{label}.json")["comparison"]
        life = h.load(output / f"{label}-lifecycle.json")
        require(life.get("executedBinary") == hev["hev"] and life.get("forcedExit") is False,
                "live HEV or Stop result differs")
        verify_jvm(row["jvm"], identity["checkpointAttempt"], identity["arm"])
        jvm = output / f"{label}-jvm"
        require(set(row["primary"]) == {"ready", "jvm.stdout", "jvm.stderr"}, "unexpected JVM artifact name")
        comparison.verify_artifacts(jvm, row["primary"])
        read_ready(jvm / "ready", identity["checkpointAttempt"], identity["arm"], row["jvm"]["pid"])
        sample = row["jvmSetupSample"]
        require(isinstance(sample, dict) and set(sample) == {"rssKiB", "threads", "fds"}
                and all(type(value) is int and value > 0 for value in sample.values())
                and row["samplePhase"] == "after-accept-before-series-join", "invalid JVM process sample")
        require(row["jvm"] == h.load(jvm / "jvm.stdout")
                and row["javaImage"]["sha256"] == java_sha and row["arm"] == identity["arm"]
                and row["jvmExit"] == 0 and row["pythonPumpWorkers"] == 2 * h.SERIES_FLOWS
                and row["terminalWorkers"] == h.SERIES_FLOWS
                and type(row["pythonPumpCpuNanos"]) is int and row["pythonPumpCpuNanos"] >= 0
                and 0 < row["pythonSetupNanos"] <= row["endNs"] - row["startNs"]
                and 0 < row["startNs"] < row["endNs"],
                "incomplete JVM binding, lifecycle or roles")
        rows.append(row)
    require(all(a["endNs"] <= b["startNs"] for a, b in zip(rows, rows[1:])), "within-attempt overlap")
    return rows


def compare_attempts(runs):
    require([contract["identity"]["arm"] for contract, _ in runs] == [*ARMS, *reversed(ARMS)],
            "expected opposing wrapper/blocking/nio orders")
    attempts = [contract["identity"]["checkpointAttempt"] for contract, _ in runs]
    require(len(set(attempts)) == len(attempts), "attempt reused")
    common = {key: value for key, value in runs[0][0].items() if key != "identity"}
    require(all({key: value for key, value in contract.items() if key != "identity"} == common for contract, _ in runs),
            "different build, source, boot or kernel")
    require(all(a[-1]["endNs"] <= b[0]["startNs"] for (_, a), (_, b) in zip(runs, runs[1:])),
            "comparison attempts overlap")
    return {"inputs": common, "attempts": attempts, "orderedRoleEvidence": [windows for _, windows in runs]}


def execute(output, source, hev_directory, hev, jvm_directory, jvm_sha, identity, snapshot_args):
    contract = contract_for(identity, source, hev, jvm_sha)
    java_sha = h.load(jvm_directory / "jvm-build.json")["javaSha256"]

    def prepare(workspace):
        for name in hev["artifacts"]:
            shutil.copyfile(hev_directory / name, output / name)
        comparison.verify_artifacts(output, hev["artifacts"])
        workspace.joinpath("adapted").mkdir()
        h.stage_driver(output / "adapted-driver", workspace / "adapted")
        for variant in h.VARIANTS:
            (output / f"{variant}-driver").chmod(0o700)
        h.save(output / "comparison-inputs.json", contract)
        return [sys.executable, "-B", __file__, "--worker", str(output), "--workspace", str(workspace),
                "--parent", h.ns_identity(), "--identity", json.dumps(identity), "--jvm-build", str(jvm_directory)]

    def verify():
        require(source_snapshot(snapshot_args) == source, "source changed during the attempt")
        approved_runtime(jvm_directory, jvm_sha)
        verify_run(output, contract, hev, java_sha, owner_written=False)

    return h.run_owned(output, identity, prepare, lambda: comparison.receipt(output, identity),
                       verify, timeout=h.worker_budget(comparison.CANDIDATES, h.SERIES_STEPS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--build-only", type=Path)
    modes.add_argument("--local-series", type=Path)
    modes.add_argument("--execute-reviewed", type=Path)
    modes.add_argument("--verify-contrasts", type=Path, nargs=6)
    modes.add_argument("--verify-attempt", type=Path)
    modes.add_argument("--verify-inputs", action="store_true")
    modes.add_argument("--verify-cleanup", type=Path)
    modes.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--workspace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--parent", help=argparse.SUPPRESS)
    parser.add_argument("--identity", type=json.loads, help=argparse.SUPPRESS)
    parser.add_argument("--hev-build", type=Path)
    parser.add_argument("--hev-build-sha256")
    parser.add_argument("--snapshot", nargs=6)
    parser.add_argument("--jvm-build", type=Path)
    parser.add_argument("--jvm-build-sha256")
    parser.add_argument("--arm", choices=ARMS)
    args = parser.parse_args()
    if args.build_only:
        build(args.build_only.resolve())
        return 0
    if args.worker:
        return run_worker(args.worker, args.workspace, args.parent, args.identity, args.jvm_build)
    if args.verify_cleanup:
        folder = args.verify_cleanup.resolve()
        identity = h.load(folder / "status.json")["identity"]
        require(args.identity is None or args.identity == identity, "cleanup attempt differs")
        h.verify_cleanup(folder, identity, comparison.CANDIDATES,
                         verify_release=lambda: comparison.receipt(folder, identity), series=True)
        print("owner cleanup matches the retained attempt")
        return 0
    if args.local_series:
        if not (args.jvm_build and args.jvm_build_sha256 and args.arm):
            parser.error("local series requires an approved JVM build SHA and an arm")
        runtime = approved_runtime(args.jvm_build.resolve(), args.jvm_build_sha256)
        local_series(runtime, args.arm, args.local_series.resolve())
        approved_runtime(args.jvm_build.resolve(), args.jvm_build_sha256)
        return 0
    if not (args.snapshot and args.hev_build and args.hev_build_sha256 and args.jvm_build and args.jvm_build_sha256):
        parser.error("requires exact snapshot and both independently approved build-set digests")
    source = source_snapshot(args.snapshot)
    hev = comparison.approved_build(args.hev_build.resolve(), args.hev_build_sha256)
    jvm = args.jvm_build.resolve()
    approved_runtime(jvm, args.jvm_build_sha256)
    if args.verify_inputs:
        return 0
    if args.execute_reviewed:
        if not args.arm:
            parser.error("an execution requires one arm")
        identity = args.identity
        if identity is None:
            identity = {"experimentId": "hev-jvm-short", "checkpointAttempt": uuid.uuid4().hex, "arm": args.arm}
        else:
            require(identity.get("arm") == args.arm and identity.get("commit") == source["commit"]
                    and identity.get("tree") == source["tree"]
                    and identity.get("sourceArchiveSha256") == source["sourceArchiveSha256"]
                    and identity.get("sourceManifestSha256") == source["sourceManifestSha256"]
                    and re.fullmatch(r"[a-f0-9]{32}", identity.get("checkpointAttempt", ""))
                    and re.fullmatch(r"CHECK-TEST-LAB-HEV-JVM-0[1-6]", identity.get("seriesPosition", "")),
                    "runner attempt differs from approved source or arm")
        return execute(args.execute_reviewed.resolve(), source, args.hev_build.resolve(), hev, jvm,
                       args.jvm_build_sha256, identity, args.snapshot)
    runs = []
    java_sha = h.load(jvm / "jvm-build.json")["javaSha256"]
    for folder in ([args.verify_attempt] if args.verify_attempt else args.verify_contrasts):
        contract = h.load(folder / "comparison-inputs.json")
        require(contract["source"] == source and contract["hevBuildSha256"] == hev["sha256"]
                and contract["hevImage"] == hev["hev"] and contract["jvmSha256"] == args.jvm_build_sha256,
                "replay approval differs")
        require(args.identity is None or contract["identity"] == args.identity, "replay attempt differs")
        runs.append((contract, verify_run(folder, contract, hev, java_sha)))
    print(json.dumps(runs[0][1] if args.verify_attempt else compare_attempts(runs), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
