"""Authorized Linux-only controls for the existing owned loopback PCAP command."""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack


ROOT = Path(__file__).resolve().parents[3]
CAPTURE = ROOT / "scripts/kernel-ops-pcap.py"
LIMIT = 110


def fields(pid):
    try:
        values = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return None
    return values[0], int(values[19])


def children(pid):
    path = Path("/proc") / str(pid) / "task" / str(pid) / "children"
    try:
        return [int(value) for value in path.read_text().split()]
    except FileNotFoundError:
        return []


def pin(pid, fds):
    state = fields(pid)
    if state is None:
        raise ValueError(f"owned PID vanished before observation: {pid}")
    fd = os.pidfd_open(pid)
    fds.callback(os.close, fd)
    if fields(pid) != state:
        raise ValueError(f"owned PID changed during observation: {pid}")
    return fd, state[1]


def observe(owner, output, fds):
    deadline = time.monotonic() + 10
    while owner.poll() is None and time.monotonic() < deadline:
        launcher = children(owner.pid)
        if len(launcher) == 1 and list(output.glob("*/fixture-start.json")):
            worker = children(launcher[0])
            if len(worker) == 1:
                return {pid: pin(pid, fds) for pid in (launcher[0], worker[0], *children(worker[0]))}
        time.sleep(0.02)
    raise ValueError("the owned capture never reached its fixture acquisition boundary")


def final_processes(observed, *, clock=time.monotonic, sleep=time.sleep, read_state=fields, poller=None):
    rows = []
    for pid, (fd, tick) in observed.items():
        start = clock()
        deadline = start + 3
        poll = (poller or select.poll)()
        poll.register(fd, select.POLLIN)
        exited = any(event & select.POLLIN for _, event in poll.poll(max(0, int((deadline - clock()) * 1000))))
        observations = []

        def observe_state():
            try:
                value = read_state(pid)
                if value is not None and (len(value) != 2 or not isinstance(value[0], str)
                                          or type(value[1]) is not int or value[1] < tick):
                    outcome, state = "contradictory", None
                elif value is not None and value[1] != tick:
                    outcome, state = "pid-reused", None
                else:
                    outcome, state = ("absent", None) if value is None else ("same", value[0])
            except (OSError, ValueError, IndexError, TypeError):
                outcome, state = "unknown", None
            observations.append({"elapsedMs": round((clock() - start) * 1000, 3),
                                 "state": state, "identity": outcome})
            return outcome, state

        outcome, state = observe_state()
        while exited and outcome == "same" and state == "Z" and clock() < deadline:
            sleep(min(0.02, max(0, deadline - clock())))
            if clock() > deadline:
                break
            outcome, state = observe_state()
        rows.append({"pid": pid, "startTick": tick, "pidfdExited": exited, "remainingState": state,
                     "firstRemainingState": observations[0]["state"], "observations": observations, "budgetMs": 3000,
                     "reaped": exited and outcome in {"absent", "pid-reused"} and clock() <= deadline})
    return rows


def case(mode, destination, sibling):
    prefix = [sys.executable, "-B", str(CAPTURE)]
    identity = {"experimentId": uuid.uuid4().hex, "checkpointAttempt": uuid.uuid4().hex}
    context = json.dumps(identity)
    command = [*prefix, "--user-namespace", "--output", str(destination), "--identity", context]
    controls = {"internal": "internal-timeout", "rejected": "validation", "external": "external-timeout",
                "cancel": "pause", "forced": "pause"}
    if mode in controls:
        command += ["--lifecycle-control", controls[mode]]
    environment = {**os.environ, "PATH": str(destination.parent / "empty-path")} if mode == "prelaunch" else None
    with ExitStack() as fds, destination.with_suffix(".log").open("xb") as log:
        with subprocess.Popen(command, env=environment, stdout=log, stderr=subprocess.STDOUT) as owner:
            observed = {}
            try:
                if mode in {"external", "cancel", "forced"}:
                    observed = observe(owner, destination, fds)
                    if mode == "cancel":
                        owner.terminate()
                    elif mode == "forced":
                        launcher_handle = next(iter(observed.values()))[0]
                        signal.pidfd_send_signal(launcher_handle, signal.SIGKILL)
                code = owner.wait(timeout=LIMIT)
            finally:
                if owner.poll() is None:
                    owner.terminate()
                    try:
                        owner.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        owner.kill()
                        owner.wait(timeout=5)
        rows = final_processes(observed)
    proof = destination / "owner-cleanup.json"
    expected = {"prelaunch": "not_started", "normal": "released", "internal": "released", "rejected": "released"}.get(mode)
    actual = json.loads(proof.read_bytes())["state"] if proof.is_file() else None
    verified = subprocess.run([*prefix, "--verify-cleanup", str(destination), "--identity", context],
                              capture_output=True, timeout=30)
    validation = None
    if mode == "normal":
        validation = subprocess.run([*prefix, "--verify", str(destination), "--identity", context],
                                    capture_output=True, timeout=30).returncode
    rejection = destination / "rejected/diagnostic.json"
    rejected = json.loads(rejection.read_bytes()) if rejection.is_file() else None
    recorded = {"case": mode, "identity": identity, "exitCode": code, "receipt": actual,
                "releaseVerification": verified.returncode, "validation": validation,
                "rejectedLocal": rejected is not None, "siblingSurvived": sibling.poll() is None,
                "ownedProcesses": rows}
    destination.with_suffix(".json").write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
    if mode == "normal":
        assert code == validation == 0
    else:
        assert code != 0 and rejected and rejected["exportRaw"] is False
    if mode in controls:
        assert rejected["files"]["synthetic.pcap"]["rawLocalOnly"] is True
        assert not (destination / "synthetic.pcap").exists()
    assert actual == expected and (verified.returncode == 0) == (expected is not None)
    if expected is not None:
        sys.path.insert(0, str(ROOT / "scripts"))
        from test_runner import checkpoint_owner_gone
        assert checkpoint_owner_gone(json.loads(proof.read_bytes()))
    assert recorded["siblingSurvived"]
    assert all(row["reaped"] for row in rows), rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() == 0 or not hasattr(os, "pidfd_open"):
        parser.error("requires ordinary Linux user and pidfd")
    output = args.output.resolve()
    output.mkdir(mode=0o700)
    (output / "empty-path").mkdir()
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                          stdin=subprocess.PIPE) as sibling:
        try:
            for mode in ("prelaunch", "normal", "rejected", "internal", "external", "cancel", "forced"):
                case(mode, output / mode, sibling)
        finally:
            sibling.stdin.close()
            sibling.wait(timeout=10)


if __name__ == "__main__":
    main()
