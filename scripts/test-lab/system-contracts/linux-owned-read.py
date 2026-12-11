"""Observe Linux descriptor lifetime using only owned Unix socket pairs."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import socket
import threading
import time

# Watchdog for the test. Elapsed time is never used to infer release.
WINDOW = 3
SYS_READ_X86_64 = 0


@contextmanager
def unix_pair():
    a, b = socket.socketpair(socket.AF_UNIX)
    with a, b:
        yield a, b


def receipt(case, **events):
    print(json.dumps({"case": case, **events}, sort_keys=True), flush=True)


def blocked_in_read(worker, descriptor):
    deadline = time.monotonic() + WINDOW
    while time.monotonic() < deadline and worker.is_alive():
        if worker.native_id is not None:
            try:
                fields = Path(f"/proc/self/task/{worker.native_id}/syscall").read_text().split()
            except FileNotFoundError:
                return False
            if len(fields) >= 2 and fields[0] == str(SYS_READ_X86_64) and int(fields[1], 0) == descriptor:
                return True
        time.sleep(0.002)
    return False


def descriptor_names():
    result = set()
    for path in Path("/proc/self/fd").iterdir():
        try:
            result.add(path.readlink())
        except FileNotFoundError:
            continue
    return result


def read_exact(reader, count):
    data = bytearray()
    while len(data) < count:
        part = reader.recv(count - len(data))
        if not part:
            break
        data.extend(part)
    return bytes(data)


def exchange(mode):
    with unix_pair() as (owned, peer):
        descriptor = owned.fileno()
        identity = Path(f"/proc/self/fd/{descriptor}").readlink()
        assert identity.as_posix().startswith("socket:[")
        replies = []
        worker = threading.Thread(target=lambda: replies.append(os.read(descriptor, 5)), daemon=True)
        worker.start()
        try:
            assert blocked_in_read(worker, descriptor), "No observed entry into read"
            receipt(mode, enteredKernelRead=True)
            if mode == "close_only":
                owned.close()
                assert blocked_in_read(worker, descriptor), "No observed retention after close"
                assert identity not in descriptor_names()
                peer.sendall(b"probe")
                expected = b"probe"
                receipt(mode, numericDescriptorGone=True, kernelReadStillPending=True)
            else:
                owned.shutdown(socket.SHUT_RDWR)
                expected = b""
            worker.join(WINDOW)
            assert not worker.is_alive() and replies == [expected]
            owned.close()
            peer.settimeout(WINDOW)
            assert peer.recv(1) == b""
            assert identity not in descriptor_names()
            receipt(mode, workerJoined=True, returnedBytes=len(expected), exactResult=True,
                    independentPeerEof=True, descriptorGone=True)
        finally:
            peer.close()
            worker.join(WINDOW)
            assert not worker.is_alive(), "Worker was not released"


def duplicate_control():
    with unix_pair() as (owned, peer):
        identity = Path(f"/proc/self/fd/{owned.fileno()}").readlink()
        duplicate = owned.dup()
        try:
            owned.close()
            assert identity in descriptor_names()
            duplicate.sendall(b"probe")
            peer.settimeout(WINDOW)
            assert read_exact(peer, 5) == b"probe"
            receipt("duplicate", prematureReleaseRejected=True, ownedPeerReadExactlyFive=True)
        finally:
            duplicate.close()
        assert identity not in descriptor_names() and peer.recv(1) == b""
        receipt("duplicate", descriptorGone=True, independentPeerEof=True)


if __name__ == "__main__":
    assert platform.system() == "Linux" and platform.machine() == "x86_64"
    receipt("environment", kernel=platform.release(), machine=platform.machine(),
            python=platform.python_version(), socketFamily="AF_UNIX", watchdogSeconds=WINDOW)
    # Pair isolation is checked after both close modes, in the same live process.
    with unix_pair() as (independent, reader):
        reader.settimeout(WINDOW)
        exchange("close_only")
        exchange("shutdown")
        duplicate_control()
        independent.sendall(b"other")
        assert read_exact(reader, 5) == b"other"
        receipt("neighbor", exactFiveBytes=True)
    receipt("complete", status="PASS")
