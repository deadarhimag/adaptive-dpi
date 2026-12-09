"""Verify cleanup of an owned synthetic Linux PID namespace after abrupt parent exit."""
import argparse
from contextlib import ExitStack
import ctypes
import os
from pathlib import Path
import platform
import select
import shutil
import signal
import socket
import subprocess
import sys
import time

if not Path(__file__).with_name("hev_tun.py").is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parent / "source/scripts/test-lab"))
import hev_tun as hev


def constrain_to_parent(parent):
    """For the fresh wrapper only, bind lifetime to the process which started it."""
    PR_SET_PDEATHSIG = 1
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG)")
    if os.getppid() != parent:
        os._exit(1)


def child(mode, fd, unshare, parent_net):
    if mode == "owner":
        parent = os.getpid()
        with subprocess.Popen([unshare, "--pid", "--fork", "--kill-child",
                               "--mount-proc", "--", sys.executable, "-B", __file__,
                               "--internal", "init", "--descriptor", str(fd), "--parent-net", parent_net],
                              pass_fds=(fd,),
                              preexec_fn=lambda: constrain_to_parent(parent)) as wrapper:
            os.close(fd)
            if wrapper.wait(timeout=23):
                raise RuntimeError("namespace wrapper failed")
        return
    if mode == "leaf":
        with ExitStack() as lifetime:
            owned = hev.open_tun(parent_net, lifetime)
            os.fstat(owned)
            os.write(fd, b"leaf\n")
            time.sleep(20)
        return
    if os.getpid() != 1:
        raise RuntimeError("expected separate PID namespace init")
    os.write(fd, b"init\n")
    with subprocess.Popen([sys.executable, "-B", __file__, "--internal", "leaf", "--descriptor", str(fd),
                           "--parent-net", parent_net], pass_fds=(fd,)) as leaf:
        leaf.wait(timeout=23)


def observe(fd, expected, seconds):
    end = time.monotonic() + seconds
    data = b""
    while len(data) < len(expected):
        if not select.select([fd], [], [], max(end - time.monotonic(), 0))[0]:
            raise TimeoutError("owned process did not become ready")
        block = os.read(fd, 100)
        if not block:
            raise RuntimeError("owned process exited before handshake")
        data += block
    if data != expected:
        raise RuntimeError("wrong namespace worker handshake")


def exercise(unshare, parent_net):
    hev.isolated(parent_net)
    reader, writer = os.pipe()
    process = None
    pidfd = None
    outsider = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(20)"])
    try:
        try:
            process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()),
                                        "--internal", "owner", "--descriptor", str(writer), "--unshare", unshare,
                                        "--parent-net", parent_net], pass_fds=(writer,))
        finally:
            os.close(writer)
        pidfd = os.pidfd_open(process.pid)
        observe(reader, b"init\nleaf\n", 8)
        hev.isolated(parent_net, family=socket.AF_INET)
        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        if process.wait(timeout=5) != -signal.SIGKILL:
            raise RuntimeError("wrong termination outcome")
        if not select.select([reader], [], [], 5)[0] or os.read(reader, 100) != b"":
            raise RuntimeError("owned namespace still retains the reference pipe")
        if outsider.poll() is not None:
            raise RuntimeError("unrelated sibling exited during owned cleanup")
        end = time.monotonic() + 5
        while hev.DEVICE in {name for _, name in socket.if_nameindex()} and time.monotonic() < end:
            time.sleep(0.02)
        hev.isolated(parent_net)
        print("PASS owner killed by pidfd; owned TUN and route disappeared; unrelated sibling still running")
        return {"ownedTunObserved": True, "ownerExit": process.returncode, "pipeReleased": True,
                "interfacesAfter": ["lo"], "siblingSurvived": True}
    finally:
        if process is not None and process.poll() is None:
            if pidfd is None:
                process.kill()
            else:
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            process.wait(timeout=5)
        if pidfd is not None:
            os.close(pidfd)
        os.close(reader)
        if outsider.poll() is None:
            outsider.terminate()
        outsider.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--run", action="store_true")
    modes.add_argument("--internal", choices=("observer", "owner", "init", "leaf"), help=argparse.SUPPRESS)
    parser.add_argument("--descriptor", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--unshare", help=argparse.SUPPRESS)
    parser.add_argument("--parent-net", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.internal == "observer":
        exercise(args.unshare, args.parent_net)
        return 0
    if args.internal:
        child(args.internal, args.descriptor, args.unshare, args.parent_net)
        return 0
    unshare = shutil.which("unshare")
    supported = (platform.system() == "Linux" and hasattr(os, "pidfd_open")
                 and hasattr(signal, "pidfd_send_signal") and os.geteuid() != 0 and unshare)
    if args.check:
        print("prerequisites present; isolation untested" if supported else "unavailable on this host")
        return int(not supported)
    if not supported:
        parser.error("requires ordinary Linux user, unshare and pidfd")
    return subprocess.run([unshare, "--user", "--map-root-user", "--net", "--",
                           sys.executable, "-B", __file__, "--internal", "observer",
                           "--unshare", unshare, "--parent-net", hev.ns_identity()],
                          check=False, timeout=40).returncode


if __name__ == "__main__":
    if "--identity" in sys.argv:
        from host_scenario import main as host_main
        raise SystemExit(host_main(Path(__file__)))
    sys.exit(main())
