
"""Matched, research-only short HEV comparisons. System execution requires separate review."""
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import hev_tun as h

CANDIDATES = ("adapted",)
ARMS = ("direct", "tcp-c", "udp-framed")
BASE = h.HERE / "preparation"
slot = h.load_script("tcp_c_slot", BASE / "hev-tcp-c-slot.py")
udp = h.load_script("udp_comparison", h.HERE / "udp-arm-comparison.py")
ACCEPTED_TREE = "fb3a55e561907ba6d7a4cee3abc6eb29abc1713e"
ACCEPTED_COMMIT = "540bd2fece35932f17f5e36a31948cafc12e5176"
SOURCE_SHA = "6b91dca78796f12fe3feddab8f3b127e7897ba32d907a36f50c9b0bf13be67a4"
MANIFEST_SHA = "cb0ab1afb570be4903e21e8cd9b74f22422afd17e312f0eb55998ba5a57a9009"
snapshot = h.load_script("verified_snapshot", h.HERE / "verify-source.py")
HEX = re.compile(r"[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Framing:
    def __init__(self, peers, family, port):
        self.peers = peers
        self.header = udp.frame_header(family, port)
        self.counts = [0, 0]
        self.complete = False

    def transfer(self, payload, *, reverse=False):
        result = udp.send_frame(*(self.peers[::-1] if reverse else self.peers), self.header, payload)
        self.counts[reverse] += 1
        return result

    def finish(self):
        for endpoint in self.peers:
            endpoint.shutdown(socket.SHUT_WR)
        require(all(peer.recv(1) == b"" for peer in self.peers), "extra bytes after framed UDP")
        self.complete = True


class Comparison:
    def __init__(self, arm, c_binary=None, c_image=None):
        self.arm = arm
        self.c_binary = c_binary
        self.c_image = c_image
        self.relays = {}
        self.framed = None

    def begin(self):
        self.cpu_start = h.native.cpu_snapshot(True)
        self.started = time.monotonic_ns()

    def framing(self, lifetime, family, port):
        if self.arm == "udp-framed" and port == h.PORT:
            peers = lifetime.enter_context(h.native.pair(socket.AF_INET, "tcp"))
            self.framed = Framing(peers, family, port)
        return self.framed if port == h.PORT else None

    def series_peer(self, stream, family, timing):
        with stream, socket.socket() as terminal, ThreadPoolExecutor(max_workers=1) as pool:
            terminal.bind(("127.0.0.1", 0))
            terminal.listen(1)
            terminal.settimeout(h.TIMEOUT)
            relay = pool.submit(slot.forward, h, stream, family, terminal.getsockname(),
                                self.c_binary, self.c_image, sample=True)
            peer, _ = terminal.accept()
            flow, digest = h.series_server(peer, timing=timing)
            self.relays[flow] = relay.result(timeout=h.TIMEOUT)
        return flow, digest

    def start_series(self, listener, pool, family, timing):
        if self.arm == "tcp-c":
            return [pool.submit(self.series_peer, listener.accept()[0], family, timing)
                    for _ in range(h.SERIES_FLOWS)]
        return h.start_series(listener, pool, family, timing)

    def result(self):
        end = time.monotonic_ns()
        cpu = h.native.cpu_snapshot(True)
        framed = None if self.framed is None else {
            "counts": self.framed.counts, "eof": self.framed.complete,
            "socketsClosed": all(s.fileno() == -1 for s in self.framed.peers)}
        return {"arm":self.arm,"startNs":self.started,"endNs":end,"tcpRelays":self.relays,"framed":framed,
                "cpuNsThroughExit":{k:cpu[k]-self.cpu_start[k] for k in cpu}}


def verify_comparison(row, arm, image):
    require(row["arm"] == arm and type(row["startNs"]) is int and type(row["endNs"]) is int
            and 0 < row["startNs"] < row["endNs"], "foreign arm or invalid window")
    cpu = row["cpuNsThroughExit"]
    require(set(cpu)=={"fixture","relayChildren"} and all(type(n) is int and n >= 0 for n in cpu.values()),
            "invalid role CPU evidence")
    if arm == "tcp-c":
        relays = row["tcpRelays"]
        require(set(relays) == set(h.series_expected()), "missing or foreign C flow")
        require(all(r["executable"] == image and r["exitCode"] == 0 and r["parentSocketsClosed"] is True
                    and "active" not in r and r.get("samplePhase") == "startup-after-exec"
                    and set(r["startupSample"])=={"rssKiB","threads","fds"}
                    and all(type(n) is int and n>0 for n in r["startupSample"].values())
                    and type(r["elapsedNs"]) is int and 0 < r["elapsedNs"] <= row["endNs"]-row["startNs"]
                    for r in relays.values()), "unverified C image, exit or socket release")
    else:
        require(row["tcpRelays"] == {}, "unexpected C relay evidence")
    framed = None
    if arm == "udp-framed":
        count = len(h.udp_vectors(True))
        framed = {"counts":[count, count+2],"eof":True,"socketsClosed":True}
    require(row["framed"] == framed, "invalid framing coverage, EOF or release")


def receipt(output, identity):
    code = h.verify_worker_cleanup(output, identity, CANDIDATES, series=True)
    worker = h.load(output / "worker-cleanup.json")
    require(worker.get("comparisonInputs") == h.identity_file(output / "comparison-inputs.json"),
            "input contract is not bound to worker cleanup")
    for row in worker["released"]:
        if row["outcome"] == "passed":
            label = f"{row['trial']['candidate']}-{row['trial']['family']}-{row['trial']['round']}"
            require(row.get("comparisonResult") == h.identity_file(output / f"{label}.json"),
                    "comparison record changed after worker release")
    return code


def verify_run(output, identity, approval):
    h.verify_cleanup(output, identity, CANDIDATES, verify_release=lambda:receipt(output,identity),series=True)
    require(h.load(output/"status.json") == {"identity":identity,"outcome":"passed","problem":None},
            "comparison run failed")
    owner = h.load(output / "owner-cleanup.json")
    contract = h.load(output / "comparison-inputs.json")
    verify_owner_environment(owner, contract)
    return verify_data(output, identity, approval)


def verify_owner_environment(owner, contract):
    require(owner.get("boot") == contract["boot"], "owner boot does not match the comparison")


def verify_data(output, identity, approval):
    verify_artifacts(output, approval["artifacts"])
    h.verify_trials(output,CANDIDATES,identity=identity,series=True)
    arm = identity["arm"]
    binary = h.verify_hev_builds(output)["adapted"]
    contract = h.load(output / "comparison-inputs.json")
    verify_binding(contract, identity, approval)
    require(binary == approval["hev"], "executed HEV build differs")
    rows = []
    for _, _, label in h.trial_labels(CANDIDATES):
        row = h.load(output / f"{label}.json")["comparison"]
        life = h.load(output / f"{label}-lifecycle.json")
        require(life.get("executedBinary") == binary and life.get("forcedExit") is False,
                "live HEV or Stop result differs")
        verify_comparison(row,arm,contract["native"])
        rows.append(row)
    require(all(a["endNs"] <= b["startNs"] for a,b in zip(rows,rows[1:])), "within-arm windows overlap")
    return {"arm":arm,"identity":identity,"contract":contract,"windows":rows}


def pair_report(rows, approval):
    require(len(rows) == 4, "expected two complete opposite-order pairs")
    target = rows[1]["arm"]
    require(target in ARMS[1:] and [row["arm"] for row in rows] == ["direct", target, target, "direct"],
            "comparison requires AB/BA ordering")
    ids = [row["identity"]["checkpointAttempt"] for row in rows]
    require(len(set(ids)) == 4, "attempt used more than once")
    for row in rows:
        verify_binding(row["contract"], row["identity"], approval)
    boot, kernel = (rows[0]["contract"][key] for key in ("boot", "kernel"))
    require(all((row["contract"]["boot"], row["contract"]["kernel"]) == (boot, kernel) for row in rows),
            "different boot or kernel")
    require(all(a["windows"][-1]["endNs"] <= b["windows"][0]["startNs"] for a, b in zip(rows, rows[1:])),
            "comparison windows overlap")
    return {"readyForAnalysis": True, "contrast": target, "attempts": ids,
            "buildSetSha256": approval["sha256"], "windows": [row["windows"] for row in rows]}


def input_contract(source, manifest, patch, patch_sha):
    require(HEX.fullmatch(patch_sha) and h.identity_file(patch)["sha256"] == patch_sha, "review patch differs")
    authenticated = snapshot.authenticated(source, manifest, ACCEPTED_COMMIT, ACCEPTED_TREE, SOURCE_SHA, MANIFEST_SHA)
    with tempfile.TemporaryDirectory(prefix="comparative-source-") as directory:
        expected = Path(directory) / "source"
        snapshot.SourceSnapshot(authenticated, MANIFEST_SHA).restore(source, expected)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "--", str(patch)], cwd=expected,
                       check=True, timeout=30)
        require(h.identity_file(patch)["sha256"] == patch_sha, "review patch changed during application")
        files = []
        for path in sorted(expected.rglob("*")):
            info = snapshot.plain_entry(path)
            if path.is_file():
                relative = path.relative_to(expected).as_posix()
                mode = f"{info.st_mode & 0o177777:o}" if os.name != "nt" else (
                    next((r["mode"] for r in authenticated["files"] if r["path"] == relative), "100644"))
                files.append({"path": relative, "mode": mode, **h.identity_file(path)})
    return {"revision": ACCEPTED_COMMIT, "tree": ACCEPTED_TREE, "archive": authenticated["archive"],
            "manifestSha256": MANIFEST_SHA, "patchSha256": patch_sha, "files": files}


def inputs_identity(source):
    snapshot.SourceSnapshot(source, source["manifestSha256"]).revision(h.ROOT, generated=True)
    records = {"source": source, "python": h.identity_file(Path(sys.executable).resolve())}
    for tool in ("git", "unshare", "ip", "cc", "make"):
        path = shutil.which(tool)
        require(path is not None, "required tool not available")
        records[tool] = h.identity_file(Path(path).resolve())
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()


def artifact_names():
    return ("hev-inputs.json", *h.PROVENANCE_LOGS,
            *(f"{name}-{suffix}" for name in h.VARIANTS for suffix in ("driver", "build.json", "make.log", "link.log")),
            "native-relay")


def build(output, source):
    pinned_inputs = inputs_identity(source)
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix="comparative-build-", dir=output) as temp:
        h.builds(output, Path(temp))
    h.native.compile_relay("cc", h.HERE / "native-relay.c", output / "native-relay")
    require(inputs_identity(source) == pinned_inputs, "input changed during build")
    h.save(output / "build-set.json", {"artifacts": {name: h.identity_file(output / name) for name in artifact_names()},
                                     "source": source, "inputsSha256": pinned_inputs})


def approved_build(builds, expected_sha):
    require(HEX.fullmatch(expected_sha), "expected independent build-set SHA-256")
    raw = (builds / "build-set.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected_sha, "build-set manifest differs")
    manifest = json.loads(raw)
    source = manifest["source"]
    require((source["revision"], source["tree"], source["archive"]["sha256"], source["manifestSha256"])
            == (ACCEPTED_COMMIT, ACCEPTED_TREE, SOURCE_SHA, MANIFEST_SHA)
            and HEX.fullmatch(source["patchSha256"]) and HEX.fullmatch(manifest["inputsSha256"]),
            "build-set source provenance differs")
    require(set(manifest["artifacts"]) == set(artifact_names()), "build-set artifact inventory differs")
    verify_artifacts(builds, manifest["artifacts"])
    images = h.verify_hev_builds(builds)
    return {"sha256": expected_sha, "source": source, "inputsSha256": manifest["inputsSha256"],
            "artifacts": manifest["artifacts"], "hev": images["adapted"],
            "native": h.executable_identity(builds / "native-relay")}


def verify_artifacts(output, artifacts):
    for name, fingerprint in artifacts.items():
        path = output / name
        require(not path.is_symlink() and h.identity_file(path) == fingerprint, "build artifact changed: " + name)


def verify_binding(contract, identity, approval):
    require(contract["identity"] == identity and identity["arm"] in ARMS
            and contract["tree"] == approval["source"]["tree"] == ACCEPTED_TREE
            and contract["inputsSha256"] == approval["inputsSha256"]
            and contract["buildSetSha256"] == approval["sha256"]
            and contract["hev"] == approval["hev"] and contract["native"] == approval["native"],
            "run does not bind to the independently approved build-set")


def execute(output, builds, arm, approval):
    require(inputs_identity(approval["source"]) == approval["inputsSha256"], "current experiment inputs differ")
    identity = {"arm": arm, "experimentId": "hev-shared-comparison", "checkpointAttempt": uuid.uuid4().hex}
    def prepare(work):
        verify_artifacts(builds, approval["artifacts"])
        for name in approval["artifacts"]:
            shutil.copyfile(builds / name, output / name)
        verify_artifacts(output, approval["artifacts"])
        work.joinpath("adapted").mkdir()
        h.stage_driver(output / "adapted-driver", work / "adapted")
        for name in ("native-relay", *(f"{variant}-driver" for variant in h.VARIANTS)):
            (output / name).chmod(0o700)
        h.save(output / "comparison-inputs.json", {
            "tree": ACCEPTED_TREE, "inputsSha256": approval["inputsSha256"], "buildSetSha256": approval["sha256"],
            "hev": approval["hev"], "native": approval["native"], "identity": identity,
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "kernel": os.uname().release})
        return [sys.executable, "-B", __file__, "--worker", str(output), "--workspace", str(work),
                "--parent", h.ns_identity(), "--identity", json.dumps(identity)]
    return h.run_owned(output, identity, prepare, lambda: receipt(output, identity),
                       lambda: verify_frozen_run(output, identity, approval),
                       timeout=h.worker_budget(CANDIDATES, h.SERIES_STEPS))


def verify_frozen_run(output, identity, approval):
    require(inputs_identity(approval["source"]) == approval["inputsSha256"], "pinned inputs changed during execution")
    verify_data(output, identity, approval)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--show-inputs",action="store_true")
    modes.add_argument("--build-only",type=Path)
    modes.add_argument("--execute-reviewed",type=Path)
    modes.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    modes.add_argument("--verify-pair",type=Path,nargs=4)
    parser.add_argument("--build-set",type=Path)
    parser.add_argument("--arm",choices=ARMS)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--patch", type=Path)
    parser.add_argument("--patch-sha256")
    parser.add_argument("--build-set-sha256")
    parser.add_argument("--workspace",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--parent",help=argparse.SUPPRESS)
    parser.add_argument("--identity",type=json.loads,help=argparse.SUPPRESS)
    a=parser.parse_args()
    if a.show_inputs or a.build_only:
        if not (a.source and a.manifest and a.patch and a.patch_sha256):
            parser.error("requires original source ZIP, manifest, patch and external patch SHA-256")
        source = input_contract(a.source.resolve(), a.manifest.resolve(), a.patch.resolve(), a.patch_sha256)
        if a.show_inputs:
            print(inputs_identity(source))
        else:
            build(a.build_only.resolve(), source)
    elif a.execute_reviewed:
        if not (a.build_set and a.arm and a.build_set_sha256):
            parser.error("execution requires an arm and the reviewed build-set and external SHA-256")
        approval = approved_build(a.build_set.resolve(), a.build_set_sha256)
        return execute(a.execute_reviewed.resolve(), a.build_set.resolve(), a.arm, approval)
    elif a.worker:
        require(a.identity and a.workspace and a.parent, "worker identity missing")
        contract=h.load(a.worker/"comparison-inputs.json")
        require(contract["identity"]==a.identity and a.identity["arm"] in ARMS, "worker binding differs")
        require(os.getpid() == 1, "expected isolated namespace init")
        h.isolated(a.parent)
        input_path = a.worker / "comparison-inputs.json"
        original = h.identity_file(input_path)
        code = h.worker(a.worker, a.parent, a.workspace, CANDIDATES, a.identity, series=True,
                        approved_image=contract["hev"], comparison_factory=lambda:Comparison(
                            a.identity["arm"], a.worker/"native-relay", contract["native"]))
        cleanup = a.worker / "worker-cleanup.json"
        if cleanup.is_file():
            require(h.identity_file(input_path) == original, "comparison inputs changed during worker execution")
            h.save(cleanup, {**h.load(cleanup), "comparisonInputs": original})
        return code
    else:
        if not (a.build_set and a.build_set_sha256):
            parser.error("replay requires the retained approved build-set and independent SHA-256")
        approval = approved_build(a.build_set.resolve(), a.build_set_sha256)
        verified = [verify_run(p, h.load(p/"comparison-inputs.json")["identity"], approval) for p in a.verify_pair]
        print(json.dumps(pair_report(verified, approval), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
