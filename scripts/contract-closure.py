"""Local 1B probe for the existing Diagnostics owner contracts.

Each run uses one scratch file lock and a synthetic history snapshot. Fault
injections alter the fixture or the persisted bytes, never the tracked model.
"""
import argparse
import errno
import json
import os
from pathlib import Path
import uuid
from unittest.mock import patch

from diagnostic_history_research import Diagnostics, Profile, Resource, Result


PROFILE = Profile(1, "v4", "mode-a")
FIRST = Resource("first.test", "tcp", 443)
SECOND = Resource("second.test", "tcp", 443)


class FileSlot:
    """One executor-owned resource. Diagnostics continues to own logical work."""

    def __init__(self, path):
        self.path = path
        self.descriptor = None

    def acquire(self, *, unlocked=False):
        fd = os.open(self.path, os.O_RDWR)
        try:
            if not unlocked:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            os.close(fd)
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise
        self.descriptor = fd
        return True

    def release(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None

    def start(self, coordinator, *, now, unlocked=False):
        if not self.acquire(unlocked=unlocked):
            return None
        try:
            work = coordinator.dispatch(now=now)
            if work is not None:
                return work
        except BaseException:
            self.release()
            raise
        self.release()
        return None


def coordinator(**kwargs):
    model = Diagnostics(ttl=4, retention=20, limit=3, **kwargs)
    model.select([PROFILE])
    return model


def coordination(directory, fault):
    path = directory / "slot"
    path.write_bytes(b"x")
    owner, contender = FileSlot(path), FileSlot(path)
    model = coordinator(active_limit=1, pending_limit=2, interests_limit=3, interests_per_work=2)
    a = model.admit(FIRST, "connect", "app-a", 2, now=0)
    b = model.admit(FIRST, "connect", "app-b", 9, now=0)
    per_work = model.admit(FIRST, "connect", "app-c", 7, now=0)
    other = model.admit(SECOND, "connect", "app-c", 5, now=0)
    total = model.admit(SECOND, "connect", "app-d", 7, now=0)
    first, second = a.interest.work, other.interest.work
    checks = {
        "budgetInterests": (per_work.status, total.status, model.usage()) ==
                           ("interest-budget", "interest-budget", (2, 0, 3)),
        "joinsWork": b.status == "joined" and b.interest.work is first,
        "maxInterestPriority": model.priority(first) == 9,
    }
    try:
        if fault == "priority":
            with patch.object(model, "priority", side_effect=lambda work: 2 if work is first else 5):
                started = owner.start(model, now=1)
        else:
            started = owner.start(model, now=1, unlocked=fault == "lock")
        checks["dispatchUsesMaximum"] = started is first
        if started is not first:
            return checks
        checks["budgetActive"] = model.dispatch(now=1) is None
        if fault == "cancel-both":
            model.release(a.interest)
            model.release(b.interest)
        else:
            model.release(b.interest)
        checks["individualCancellation"] = model.priority(first) == 2 and model.usage() == (1, 1, 2)
        model.release(a.interest)
        checks["logicalRetired"] = model.usage() == (1, 0, 1)
        extra = model.admit(FIRST, "connect", "app-a", 2, now=2)
        overflow = model.admit(FIRST, "handshake", "app-a", 2, now=2)
        checks["budgetPending"] = overflow.status == "pending-budget"
        if fault == "early-release":
            owner.release()
        checks["physicalLockHeldAfterCancellation"] = not contender.acquire()
        contender.release()
        checks["dispatchBlockedBeforeOwnerRelease"] = contender.start(model, now=2) is None
        contender.release()
        owner.release()
        replacement = contender.start(model, now=3)
        checks["acquiresAfterOwnerRelease"] = replacement is second
        if replacement is not second:
            return checks
        checks["freesCompletedLogicalSlot"] = model.finish(second, Result.SUCCESS, "fixture", now=3)
        contender.release()
        next_first = contender.start(model, now=3)
        checks["newTicketForSameWork"] = next_first is extra.interest.work and next_first is not first
        if next_first is None:
            return checks
        token = next_first if fault == "retag-stale" else first
        checks["rejectsStalePublication"] = (
            not model.finish(token, Result.FAILURE, "fixture", now=3)
            and model.lookup(FIRST, "connect", now=3) == "unknown"
        )
        checks["acceptsCurrentPublication"] = (
            next_first is not None and model.finish(next_first, Result.SUCCESS, "fixture", now=3)
            and model.lookup(FIRST, "connect", now=3) == "success"
        )
        return checks
    finally:
        owner.release()
        contender.release()


def history(directory, fault):
    path = directory / "history.json"
    model = coordinator()

    def record(resource, question, result, stamp, *, individual=False):
        work = model.admit(resource, question, "app-a", 1, now=stamp, individual=individual).interest.work
        if model.dispatch(now=stamp) is not work or not model.finish(work, result, "fixture", now=stamp):
            raise RuntimeError("fixture failed to record fact")

    record(FIRST, "connect", Result.FAILURE, 1)
    record(FIRST, "handshake", Result.FAILURE, 2, individual=True)
    record(SECOND, "handshake", Result.FAILURE, 3)
    record(SECOND, "connect", Result.SUCCESS, 4)
    model.save(path, now=4)
    snapshot = path.read_bytes()
    def facts(data):
        return [(r["resource"]["authority"], r["question"], r["result"], r["app"])
                for r in json.loads(data)["history"]]
    expected = [("first.test", "handshake", "failure", "app-a"),
                ("second.test", "handshake", "failure", None),
                ("second.test", "connect", "success", None)]
    checks = {"durableQuotaEvictsOldest": facts(snapshot) == expected}
    cold = coordinator()
    checks["coldRestoreWholeState"] = cold.restore(path, now=4) and len(cold.history) == 3
    visible = cold.lookup(FIRST, "handshake", now=4, app="app-a")
    checks["isolatedAndHistorical"] = (
        visible == "historical-candidate"
        and cold.lookup(FIRST, "handshake", now=4, app="app-b") == "unknown"
        and cold.lookup(FIRST, "handshake", now=4) == "unknown"
        and cold.reusable(FIRST, {"handshake"}, now=4, app="app-a") == {}
    )
    cold.set_app_version("app-a", 2)
    checks["incompatibleVersionExcluded"] = cold.lookup(FIRST, "handshake", now=4, app="app-a") == "unknown"
    cold.set_resource_revision(SECOND, 2)
    checks["incompatibleResourceExcluded"] = cold.lookup(SECOND, "connect", now=4) == "unknown"
    doc = json.loads(snapshot)
    doc["history"].append(dict(doc["history"][-1], question="handshake", result="success"))
    overflow = directory / "overflow.json"
    overflow.write_text(json.dumps(doc), encoding="utf-8")
    checks["overQuotaRestoreRejected"] = not cold.restore(overflow, now=4) and len(cold.history) == 3
    record(SECOND, "connect", Result.FAILURE, 5)
    def replace_in_fixture(stage, target):
        if fault == "partial-replace":
            with target.open("wb") as stream:
                stream.write(b'{"schema":')
        raise OSError("injected snapshot replacement failure")
    try:
        with patch.object(type(path), "replace", replace_in_fixture):
            model.save(path, now=5)
    except OSError:
        failed = True
    else:
        failed = False
    reopened = coordinator()
    checks["failedWritePreservesLastSnapshot"] = (
        failed and path.read_bytes() == snapshot and reopened.restore(path, now=5)
        and len(reopened.history) == 3
    )
    checks["failedWriteCleansStaging"] = {p.name for p in directory.iterdir()} == {"history.json", "overflow.json"}
    checks["liveCanDivergeAfterWriteFailure"] = (
        model.lookup(SECOND, "connect", now=5) == "conflict"
        and model.reusable(SECOND, {"connect", "handshake"}, now=5) == {"handshake": Result.FAILURE}
        and reopened.reusable(SECOND, {"connect", "handshake"}, now=5) == {}
    )
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    specs = (
        (coordination, "", set()),
        (coordination, "priority", {"dispatchUsesMaximum"}),
        (coordination, "lock", {"physicalLockHeldAfterCancellation", "dispatchBlockedBeforeOwnerRelease"}),
        (coordination, "early-release", {"physicalLockHeldAfterCancellation", "dispatchBlockedBeforeOwnerRelease"}),
        (coordination, "cancel-both", {"individualCancellation"}),
        (coordination, "retag-stale", {"rejectsStalePublication"}),
        (history, "", set()),
        (history, "partial-replace", {"failedWritePreservesLastSnapshot"}),
    )
    rows = []
    for runner, fault, expected in specs:
        folder = options.output.parent / uuid.uuid4().hex
        try:
            folder.mkdir()
            checks = runner(folder, fault)
            failed = {name for name, ok in checks.items() if not ok}
            row = {"probe": runner.__name__, "fault": fault, "checks": checks,
                   "expectedFailures": sorted(expected),
                   "pass": failed == expected if not expected else expected <= failed}
        except Exception as error:
            row = {"probe": runner.__name__, "fault": fault, "exception": type(error).__name__, "pass": False}
        finally:
            if folder.exists():
                try:
                    for member in folder.iterdir():
                        member.unlink()
                    folder.rmdir()
                except OSError:
                    row["cleanupFailed"] = True
                    row["pass"] = False
        rows.append(row)
    ok = all(row["pass"] for row in rows)
    options.output.write_text(json.dumps({"overall": "PASS" if ok else "FAIL", "rows": rows}, indent=2) + "\n",
                              encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
