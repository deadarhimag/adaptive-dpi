"""Adapters for the bounded host probes. Launch and receipts belong to hev_tun."""
import argparse
import asyncio
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

import hev_tun as hev


LWIP = "lwip-direct.py"
LWIP_CONTINUOUS = "lwip-continuous"
LWIP_DNS = "lwip-dns"
DIRECT_QUIC = "quic-loopback.py"
TUN_QUIC = "quic-tun.py"
OWNER = "namespace-cleanup-probe.py"


def load(script):
    return hev.load_script(script.removesuffix(".py").replace("-", "_"), hev.HERE / script)


def prepare(script, output, workspace, candidate, *, rust_b_build=None, identity=None):
    approval = None
    if rust_b_build is not None:
        if script != TUN_QUIC or candidate != "rust":
            raise ValueError("Rust B build applies only to the QUIC Rust research workload")
        approval = hev.stage_rust_b(output, workspace, rust_b_build, identity, "quic")
    elif script == LWIP or candidate == "hev":
        hev.builds(output, workspace)
    elif candidate in ("go", "rust"):
        hev.build_candidate(output, workspace, candidate, observe_wait=script == TUN_QUIC and candidate == "go")
    if script == LWIP or candidate == "lwip":
        if candidate == "lwip":
            hev.builds(output, workspace)
        load(LWIP).build_driver(output, workspace)
    if script in (DIRECT_QUIC, TUN_QUIC):
        if not load(DIRECT_QUIC).wheelhouse_ready():
            raise ValueError("the exact QUIC wheelhouse is not installed")
        openssl = os.environ.get("DOMAIN_RESEARCH_OPENSSL", "openssl")
        hev.checked([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                     "-keyout", str(workspace / "test.key"), "-out", str(workspace / "test.crt")],
                    workspace, output / "certificate-build.log", timeout=15)
    return approval


def continuous_inputs(workspace, identity, frozen):
    if not frozen:
        raise hev.IsolationError("continuous profile needs frozen inputs")
    sys.path.insert(0, str(hev.ROOT / "scripts"))
    try:
        from test_runner import checkpoint_identity
    finally:
        sys.path.pop(0)
    # Use the same frozen-root contract as the regular host profile.
    roots = (*frozen, hev.ROOT / "scripts", workspace / "lwip-direct",
             *(workspace / variant / "driver" for variant in hev.VARIANTS))
    check = {"id": LWIP_CONTINUOUS, "needs": ["hev", "cc", "make", "ip", "unshare", "git"]}
    try:
        _, current = checkpoint_identity([check], {LWIP_CONTINUOUS}, identity, {"tools": {}},
                                         dict(os.environ), roots, {"isolatedTunWorker": True})
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise hev.IsolationError("cannot establish continuous input identity") from error
    return current


def execute(script, output, workspace, parent, candidate, identity=None, *, frozen=(), approved_image=None):
    if script == OWNER:
        hev.ip("link", "set", "dev", "lo", "up")
        hev.save(output / "probe.json", load(script).exercise(shutil.which("unshare"), parent))
    elif script == LWIP and candidate == LWIP_DNS:
        hev.ip("link", "set", "dev", "lo", "up")
        module = load(LWIP)
        for family, (name, *_) in hev.FAMILIES.items():
            hev.save(output / f"{name}-native.json", module.dns_control(family))
            directory = output / f"{name}-lwip"
            directory.mkdir()
            hev.save(directory / "result.json", module.dns_exchange(directory, family, workspace, parent))
    elif script == LWIP:
        continuous = candidate == LWIP_CONTINUOUS
        options = {"inputs_current": continuous_inputs(workspace, identity, frozen)} if continuous else {}
        load(LWIP).worker(output, parent, workspace, identity=identity, continuous=continuous, **options)
    else:
        hev.ip("link", "set", "dev", "lo", "up")
        certificate, key = workspace / "test.crt", workspace / "test.key"
        module = load(script)
        if script == DIRECT_QUIC:
            for family, (name, *_) in hev.FAMILIES.items():
                host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
                with socket.socket(family, socket.SOCK_DGRAM) as reserved:
                    reserved.bind((host, 0))
                    port = reserved.getsockname()[1]
                hev.save(output / f"{name}-native.json",
                         asyncio.run(module.family_exchange(host, port, certificate, key)))
        else:
            for family, (name, *_) in hev.FAMILIES.items():
                for variant in variants(candidate):
                    run = output / f"{name}-{variant}"
                    run.mkdir()
                    try:
                        options = {"approved_image": approved_image} if approved_image is not None else {}
                        module.exercise(run, workspace, parent, variant, family, certificate, key, **options)
                    except (OSError, EOFError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                        path = run / "driver-lifecycle.json"
                        try:
                            facts = hev.load(path)
                        except (OSError, ValueError):
                            facts = {"stage": "trial", "observation": "lifecycle unavailable"}
                        hev.save(output / "probe-failure.json", {
                            "identity": identity, "target": script, "candidate": variant, "trial": run.name,
                            "stage": facts["stage"], "problem": type(error).__name__,
                            "detail": hev.failure_detail(error, facts["stage"]),
                            "lifecycle": path.relative_to(output).as_posix() if path.is_file() else None,
                        })
                        raise


def variants(candidate):
    return hev.VARIANTS if candidate == "hev" else (candidate,)


def evidence_files(script, candidate):
    names = [name for name, *_ in hev.FAMILIES.values()]
    if script == OWNER:
        return ["probe.json"]
    if script == DIRECT_QUIC:
        return [f"{name}-native.json" for name in names]
    if script == LWIP and candidate == LWIP_DNS:
        return ["lwip-binary.json", *(f"{name}-native.json" for name in names),
                *(f"{name}-lwip/{leaf}" for name in names
                  for leaf in ("result.json", "routes.json", "driver.log", "driver-lifecycle.json"))]
    if script == LWIP and candidate == LWIP_CONTINUOUS:
        return ["lwip-binary.json", *(f"{name}-{variant}/result.json"
                                      for name in names for variant in ("native", "lwip", *hev.VARIANTS)),
                *(f"{name}-{variant}/driver.log" for name in names for variant in ("lwip", *hev.VARIANTS))]
    if script == LWIP:
        module = load(LWIP)
        return ["lwip-binary.json", "association-limits.json", *(
            module.profile_name(name, count, "native") + ".json" for name in names for count in module.UDP_COUNTS),
            *(f"{module.profile_name(name, count, variant)}/{leaf}"
              for name in names for count in module.UDP_COUNTS for variant in ("lwip", *hev.VARIANTS)
              for leaf in ("result.json", "driver.log"))]
    files = [f"{name}-{variant}/{leaf}"
             for name in names for variant in variants(candidate) for leaf in ("result.json", "driver.log")]
    if script == TUN_QUIC and candidate == "lwip":
        files.append("lwip-binary.json")
    return files


def fingerprints(output, script, candidate):
    return {path: hev.identity_file(output / path) for path in evidence_files(script, candidate)}


def continuous_observations(output):
    return {f"{family}-{variant}/{leaf}": hev.identity_file(path)
            for family, *_ in hev.FAMILIES.values()
            for variant in ("native", "lwip", *hev.VARIANTS)
            for leaf in ("result.json", "failure.json", "release.json")
            if (path := output / f"{family}-{variant}" / leaf).is_file()}


def worker(output, script, workspace, parent, candidate, identity, *, frozen=(), approved_image=None):
    # PID 1 is the only process permitted to attest this scope. Check resources even on functional failure.
    if os.getpid() != 1:
        raise ValueError("expected namespace init")
    hev.isolated(parent)
    before = len(os.listdir("/proc/self/fd"))
    started = time.monotonic_ns()
    exit_code = 3
    try:
        if candidate == LWIP_CONTINUOUS:
            execute(script, output, workspace, parent, candidate, identity, frozen=frozen)
        elif approved_image is not None:
            execute(script, output, workspace, parent, candidate, identity, approved_image=approved_image)
        else:
            execute(script, output, workspace, parent, candidate, identity)
        hev.save(output / "primary.json", {"identity": identity, "target": script, "candidate": candidate,
                                           "files": fingerprints(output, script, candidate)})
        exit_code = 0
    except Exception as error:
        print(f"probe failure: {type(error).__name__}: {error}", file=sys.stderr)
        if candidate == LWIP_CONTINUOUS and isinstance(error, hev.IsolationError):
            return 3
    hev.isolated(parent)
    after = len(os.listdir("/proc/self/fd"))
    # The intentionally killed owner can orphan an exited descendant to this namespace init.
    end = time.monotonic() + 5
    while True:
        try:
            os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if time.monotonic() >= end:
            break
        time.sleep(0.02)
    children = [path for path in Path("/proc").iterdir() if path.name.isdecimal() and path.name != "1"]
    if before != after or children:
        raise ValueError("namespace still owns process or descriptor resources")
    receipt = {"identity": identity, "target": script, "candidate": candidate,
               "exitCode": exit_code, "interfaces": ["lo"], "fdsBefore": before, "fdsAfter": after,
               "childCount": len(children), "wallNs": time.monotonic_ns() - started,
               "primary": hev.identity_file(output / "primary.json") if exit_code == 0 else None}
    if candidate == LWIP_CONTINUOUS:
        receipt["observations"] = continuous_observations(output)
    hev.save(output / "worker-cleanup.json", receipt)
    return exit_code


def verify_release(output, script, candidate, identity):
    facts = hev.load(output / "worker-cleanup.json")
    if (facts["identity"] != identity or facts["target"] != script or facts["candidate"] != candidate
            or type(facts["exitCode"]) is not int or facts["exitCode"] not in (0, 3)
            or facts["interfaces"] != ["lo"] or type(facts["fdsBefore"]) is not int or facts["fdsBefore"] < 1
            or facts["fdsAfter"] != facts["fdsBefore"] or type(facts["childCount"]) is not int
            or facts["childCount"] != 0 or type(facts["wallNs"]) is not int or facts["wallNs"] <= 0):
        raise ValueError("missing, foreign or contradictory probe release")
    if candidate == LWIP_CONTINUOUS and facts.get("observations") != continuous_observations(output):
        raise ValueError("continuous window observations changed after cleanup")
    return facts["exitCode"]


def verify_result(output, script, candidate, identity, *, rust_b=None):
    if rust_b is not None and (script != TUN_QUIC or candidate != "rust"):
        raise ValueError("unexpected Rust B QUIC scope")
    if verify_release(output, script, candidate, identity) != 0:
        raise ValueError("worker did not complete successfully")
    facts = hev.load(output / "worker-cleanup.json")
    if (facts["primary"] != hev.identity_file(output / "primary.json")
            or hev.load(output / "primary.json") != {"identity": identity, "target": script, "candidate": candidate,
                                                     "files": fingerprints(output, script, candidate)}):
        raise ValueError("payload evidence is missing, foreign or changed")
    if script == OWNER:
        if hev.load(output / "probe.json") != {"ownedTunObserved": True, "ownerExit": -9,  # SIGKILL in the recorded Linux worker ABI
                "pipeReleased": True, "interfacesAfter": ["lo"], "siblingSurvived": True}:
            raise ValueError("owned TUN or independent sibling not accounted for")
        return
    binaries = {}
    if script == LWIP or candidate == "hev":
        binaries.update(hev.verify_hev_builds(output))
    if script == LWIP or candidate == "lwip":
        if candidate == "lwip":
            hev.verify_upstream(output)
        binaries["lwip"] = load(LWIP).verify_build(output)
    if rust_b is not None:
        binaries["rust"] = hev.verify_rust_b_binding(output, rust_b)
    elif candidate in ("go", "rust"):
        binaries[candidate] = hev.executable_identity(hev.verify_candidate_build(output, candidate))
    if script == LWIP and candidate == LWIP_DNS:
        module = load(LWIP)
        for name, *_ in hev.FAMILIES.values():
            module.verify_dns_trial(output / f"{name}-lwip", name, hev.load(output / f"{name}-native.json"),
                                    binaries["lwip"])
        return
    if script == LWIP and candidate == LWIP_CONTINUOUS:
        module = load(LWIP)
        for family, *_ in hev.FAMILIES.values():
            for variant in ("native", "lwip", *hev.VARIANTS):
                directory = output / f"{family}-{variant}"
                row = hev.load(directory / "result.json")
                module.verify_continuous(row)
                if (directory / "failure.json").exists() or (directory / "release.json").exists():
                    raise ValueError("continuous comparison contains a failed window")
                if (row["candidate"] != variant or row["executedBinary"] != binaries.get(variant)
                        or type(row["fdsBefore"]) is not int or row["fdsBefore"] < 1
                        or row["fdsAfter"] != row["fdsBefore"]):
                    raise ValueError("unmatched continuous trial or resource observation")
                if variant == "lwip":
                    module.check_stop(directory / "driver.log", 2)
                elif variant in hev.VARIANTS:
                    hev.driver_facts(directory / "driver.log")
        return
    if script == LWIP:
        verify_association_limits(hev.load(output / "association-limits.json"))
    for name, *_ in hev.FAMILIES.values():
        native = output / f"{name}-native.json"
        if script == LWIP:
            module = load(LWIP)
            for count in module.UDP_COUNTS:
                path = output / (module.profile_name(name, count, "native") + ".json")
                verify_lwip(output, name, count, hev.load(path), binaries)
        elif script == DIRECT_QUIC:
            verify_quic(hev.load(native), name, candidate)
        else:
            for variant in variants(candidate):
                directory = output / f"{name}-{variant}"
                result = hev.load(directory / "result.json")
                verify_quic(result, name, variant, binaries[variant])
                if rust_b is not None:
                    verify_rust_b_lifecycle(directory, name, result, binaries[variant])
                if variant in hev.VARIANTS:
                    hev.driver_facts(directory / "driver.log")
                elif variant == "lwip":
                    load(LWIP).check_stop(directory / "driver.log", 0)
                elif variant == "rust" and b"stopObserved=1" not in (directory / "driver.log").read_bytes().splitlines():
                    raise ValueError("missing Rust cancellation acknowledgement")


def verify_association_limits(results):
    expected = {"tcpPeak": 2, "tcpOverflowRejected": True, "tcpResetReleased": True,
                "tcpReplacementAndNeighbor": True, "udpPeakOwned": 8, "udpOwnedAfterIdle": 1,
                "overflowRejected": True, "neighborPreserved": True, "capacityReused": True}
    if set(results) != {"IPv4", "IPv6"}:
        raise ValueError("missing association limit family")
    for name, family in (("IPv4", 4), ("IPv6", 6)):
        row = dict(results[name])
        cleanup = row.pop("cleanup")
        if (row != {**expected, "family": family} or not re.fullmatch(
                r"stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=[0-9]+", cleanup)):
            raise ValueError("association limit or cleanup proof contradicted")


def verify_lwip(output, name, count, native, binaries):
    module = load(LWIP)
    tcp = [hev.native.verify_payload(frame, frame) for direction in zip(*module.tcp_payloads()) for frame in direction]
    udp = [hev.native.verify_payload(frame, frame) for pair in module.udp_payloads(count) for frame in pair]
    for variant in ("native", "lwip", *hev.VARIANTS):
        directory = output / module.profile_name(name, count, variant)
        row = native if variant == "native" else hev.load(directory / "result.json")
        progress = row["progress"]
        module.verify_flow_coverage(row, count)
        if (row["candidate"] != variant or row["tcp"] != tcp or row["udp"] != udp
                or not progress["tcpReceivedNs"] < progress["udpFinishedNs"] < progress["tcpFinishedNs"]
                or type(row["elapsedNs"]) is not int or row["elapsedNs"] <= 0):
            raise ValueError("invalid common TCP/UDP payload or progress")
        verify_lwip_resources(row, variant)
        if row["executedBinary"] != binaries.get(variant):
            raise ValueError("trial used a different binary than the recorded build")
        if variant != "native":
            if type(row["descriptorsBefore"]) is not int or row["descriptorsBefore"] < 1 or (
                    row["descriptorsAfter"] != row["descriptorsBefore"]):
                raise ValueError("trial retained descriptors")
            if variant == "lwip":
                module.check_stop(directory / "driver.log", 2)
            else:
                hev.driver_facts(directory / "driver.log")


def verify_lwip_resources(row, variant):
    keys = {"fixture", "relayChildren"}
    before, after, actual = (row[key] for key in ("cpuBeforeNs", "cpuAfterNs", "cpuNs"))
    if any(set(sample) != keys or any(type(value) is not int or value < 0 for value in sample.values())
           for sample in (before, after, actual)):
        raise ValueError("missing comparable CPU evidence")
    if actual != {key: after[key] - before[key] for key in keys} or (
            variant == "native" and actual["relayChildren"] != 0):
        raise ValueError("contradictory CPU measurements")
    for sample in (row["activeFixture"], row["activeCandidate"]):
        if sample is None and variant == "native" and row["activeFixture"] is not None:
            continue
        if not isinstance(sample, dict) or set(sample) != {"rssKiB", "threads", "fds"} or any(
                type(value) is not int or value < 1 for value in sample.values()):
            raise ValueError("missing active resource measurements")
    if variant == "native" and row["activeCandidate"] is not None:
        raise ValueError("a direct control cannot have a transport child")


def verify_quic(row, family, candidate, binary=None):
    if (row["family"] != family or row["streams"] != 4 or row["prefixProgressBeforeCompletion"] != 4
            or row["bytesEachDirection"] != 16384 or type(row["wallNs"]) is not int or row["wallNs"] <= 0):
        raise ValueError("incomplete QUIC workload")
    if candidate == "native":
        return
    if (row["candidate"] != candidate or row["executedBinary"] != binary or not binary
            or type(row["descriptorsBefore"]) is not int or row["descriptorsBefore"] < 1
            or row["descriptorsBefore"] != row["descriptorsAfter"]):
        raise ValueError("wrong QUIC trial or retained descriptor")
    datagrams = [row["relayRequests"], row["relayResponses"]]
    if candidate == "lwip":
        if datagrams != [None, None]:
            raise ValueError("unexpected SOCKS observations for direct QUIC")
    elif any(type(value) is not int or value < 1 for value in datagrams):
        raise ValueError("missing bidirectional relay observations")


def verify_rust_b_lifecycle(directory, family, row, binary):
    path = directory / "driver-lifecycle.json"
    life = hev.load(path)
    if (row.get("lifecycle") != hev.identity_file(path)
            or (life.get("trial"), life.get("family"), life.get("candidate")) != (directory.name, family, "rust")
            or life.get("stage") != "stop" or life.get("executedBinary") != binary
            or life.get("stop") != {"method": "pipe", "bytesWritten": 1}
            or type(life.get("exitCode")) is not int or life["exitCode"] != 0
            or life.get("forcedExit") is not False or life.get("externalFdRetained") is not True
            or life.get("descriptorsBefore") != row.get("descriptorsBefore")
            or any(key in life for key in ("problem", "diagnosticProblem", "driverCleanupProblem"))
            or life.get("driverLog") != hev.identity_file(directory / "driver.log")):
        raise ValueError("missing or contradictory Rust B QUIC lifecycle evidence")


def main(path):
    script = path.name
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for flag in ("output", "host-worker", "verify", "verify-cleanup"):
        mode.add_argument("--" + flag, type=Path)
    parser.add_argument("--workspace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--parent-net", help=argparse.SUPPRESS)
    parser.add_argument("--identity", type=json.loads, required=True)
    parser.add_argument("--candidate", default="native", choices=("native", "hev", "go", "rust", "lwip", LWIP_CONTINUOUS, LWIP_DNS))
    parser.add_argument("--checkpoint-input", type=Path, action="append", default=[])
    parser.add_argument("--rust-b-build", type=Path, help="retained approved B build for separate QUIC research")
    parser.add_argument("--rust-ab-image", type=json.loads, help=argparse.SUPPRESS)
    args = parser.parse_args()
    candidate, identity = args.candidate, args.identity
    if args.rust_b_build and not (script == TUN_QUIC and candidate == "rust" and (args.output or args.verify)):
        parser.error("--rust-b-build requires the Rust QUIC research workload")
    if args.rust_ab_image is not None and not (script == TUN_QUIC and candidate == "rust" and args.host_worker):
        parser.error("--rust-ab-image is an internal Rust QUIC worker argument")
    if (script not in (LWIP, OWNER, DIRECT_QUIC, TUN_QUIC)
            or (candidate in (LWIP_CONTINUOUS, LWIP_DNS) and script != LWIP)
            or (candidate not in ("native", LWIP_CONTINUOUS, LWIP_DNS)) != (script == TUN_QUIC)):
        parser.error("unexpected host probe or candidate")
    if candidate == LWIP_DNS and (not isinstance(identity, dict) or not identity.get("checkpointAttempt")):
        parser.error("lwip-dns requires a checkpoint attempt for the owner cleanup receipt")
    frozen = tuple(path.absolute() for path in args.checkpoint_input)
    if (frozen and candidate != LWIP_CONTINUOUS
            or candidate == LWIP_CONTINUOUS and (args.output or args.host_worker) and not frozen):
        parser.error("continuous execution requires explicit frozen inputs")
    if args.host_worker:
        return worker(args.host_worker, script, args.workspace, args.parent_net, candidate, identity,
                      frozen=frozen, approved_image=args.rust_ab_image)

    output = (args.output or args.verify or args.verify_cleanup).resolve()

    def release():
        return verify_release(output, script, candidate, identity)

    if args.verify or args.verify_cleanup:
        try:
            if args.verify_cleanup:
                hev.verify_cleanup(output, identity, (), verify_release=release)
            else:
                if hev.load(output / "status.json") != {"identity": identity, "outcome": "passed", "problem": None}:
                    raise ValueError("functional status does not match the requested run")
                approval = None
                if args.rust_b_build:
                    _, approval = hev.rust_b_approval(args.rust_b_build, identity, "quic")
                if args.rust_b_build or candidate == LWIP_DNS:
                    hev.verify_cleanup(output, identity, (), verify_release=release)
                verify_result(output, script, candidate, identity, rust_b=approval)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            print(f"probe evidence rejected: {type(error).__name__}: {error}", file=sys.stderr)
            return 1
        return 0

    approval = None

    def command(workspace):
        nonlocal approval
        approval = prepare(script, output, workspace, candidate, rust_b_build=args.rust_b_build, identity=identity)
        return [sys.executable, "-B", str(path.resolve()), "--host-worker", str(output),
                "--workspace", str(workspace), "--parent-net", hev.ns_identity(),
                "--candidate", candidate, "--identity", json.dumps(identity),
                *(item for path in frozen for item in ("--checkpoint-input", str(path))),
                *(["--rust-ab-image", json.dumps(approval["binary"])] if approval else [])]

    if candidate == LWIP_CONTINUOUS:
        # Two families, four matched variants, an exchange window and two socket deadlines each.
        timeout = len(hev.FAMILIES) * (2 + len(hev.VARIANTS)) * (hev.LONG_WALL_SECONDS + 2 * hev.TIMEOUT) + 2 * hev.TIMEOUT
    else:
        timeout = 45 if script in (OWNER, DIRECT_QUIC) else 120
    return hev.run_owned(output, identity, command, release,
                         lambda: verify_result(output, script, candidate, identity, rust_b=approval), timeout=timeout)
