"""Run the kernel-ops fixture in a fresh network namespace and verify its raw PCAP."""
import argparse
from contextlib import contextmanager
import json
import errno
import os
import platform
import re
import select
import shutil
import signal
import socket
import struct
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from kernel_ops_capture import (
    HEADER, MAX_PCAP, RECORD, RST, SNAPLEN, SYN, URG, digest, ports, read_pcap, seed_for, validate_flows,
)

FIXTURE_VERSION = 2
PACKET_OUTGOING = 4
ROOT = Path(__file__).resolve().parent
CAPTURE_SECONDS = 60
GENERATOR = "kernel-ops-host.c"
CAPTURE_CLOCK = "userspace UNIX microseconds"
LIMITS = {"seconds": CAPTURE_SECONDS, "bytes": MAX_PCAP}
OFFLOAD_KEYS = ("rx-checksumming", "tx-checksumming", "generic-segmentation-offload",
                "generic-receive-offload", "tcp-segmentation-offload")
CAPTURE_FILES = ("synthetic.pcap", "report.txt", "capture.json")


def flag(segment, mask):
    return bool(segment["flags"] & mask)


def analyse(lines, packets):
    rows, failures = [], []

    def from_client(port):
        return [p for p in packets if p["src"] == port]

    def to_client(port):
        return [p for p in packets if p["dst"] == port]

    def check(condition, text):
        if not condition:
            failures.append(text)

    for line in lines:
        name, port, *pairs = line.split()
        if not port.isdigit():
            continue
        values = dict(pair.split("=", 1) for pair in pairs)
        port = int(port)
        client = from_client(port)
        # A byte-identical retransmission does not add a new write boundary.
        data = [len(content) for _, content in dict.fromkeys(
            (p["seq"], p["data"]) for p in client if p["data"]
        )]
        syn = next((p for p in client if flag(p, SYN)), None)
        if name == "tcpinfo":
            rows.append(f"TCP_INFO\tрезультат {values['result']}, notsent {values['notsent']}, rtt {values['rtt']} мкс")
            check(values["result"] == "0", "TCP_INFO не прочитан")
        elif name == "split":
            rows.append(f"гарантированный разрез\tсегменты данных клиента {data}, ожидание {values['waited_us']} мкс")
            check(data[:2] == [100, 200], f"разрез не дал сегменты 100 и 200: {data}")
        elif name == "mss":
            server_sizes = sorted({p["payload"] for p in to_client(port) if p["payload"] > 0})
            rows.append(f"TCP_MAXSEG 300 до connect\tMSS в SYN {syn and syn['mss']}; размеры пакетов сервера на lo {server_sizes} (не показательны)")
            check(syn is not None and syn["mss"] == 300, "MSS в SYN не равен 300")
        elif name == "rcvbuf":
            rows.append(f"SO_RCVBUF 2048 до connect\tокно в SYN {syn and syn['window']}")
        elif name == "tfo":
            rows.append(f"TCP_FASTOPEN_CONNECT\tданных в SYN {syn and syn['payload']} байт")
        elif name == "ttl":
            ttls = sorted({p["ttl"] for p in client if p["payload"] > 0})
            rows.append(f"IP_TTL 5\tTTL сегментов данных {ttls}, было {values['previous']}")
            check(5 in ttls, "сегмент с TTL 5 не найден")
        elif name == "oob":
            urgent = [p["payload"] for p in client if flag(p, URG)]
            rows.append(f"MSG_OOB\tсегментов с URG {len(urgent)}, данные {urgent}")
            check(len(urgent) >= 1, "нет сегмента с флагом URG")
        elif name in ("rst_control", "rst_filter"):
            resets = sum(1 for p in to_client(port) if flag(p, RST))
            title = "RST без фильтра (контроль)" if name == "rst_control" else "BPF-фильтр RST"
            rows.append(f"{title}\tRST в пакетах {resets}, клиент: {values['outcome']}, установка {values['attach']}, снятие {values['detach']}")
            check(resets >= 1, f"{title}: RST не отправлен")
            check(values["outcome"] == ("reset" if name == "rst_control" else "silence"), f"{title}: исход {values['outcome']}")
        elif name == "splice":
            rows.append(f"vmsplice + splice\tотправлено {values['sent']}, сервер получил {values['received']}, сегменты {data}")
            check(values["received"] == "S", "splice не доставил байт")
        elif name == "md5":
            rows.append(f"TCP_MD5SIG\tустановка {values['enable']}, снятие {values['disable']}")
    return rows, failures


def load(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected capture metadata object")
    return value


def save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def json_command(*command):
    return json.loads(subprocess.check_output(command, timeout=5))


def ns_id():
    info = Path("/proc/self/ns/net").stat()
    return f"{info.st_dev}:{info.st_ino}"


def isolation(parent_namespace):
    if ns_id() == parent_namespace or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise ValueError("network namespace isolation failed")
    links = json_command("ip", "-j", "addr", "show", "dev", "lo")
    ipv4_routes = json_command("ip", "-j", "-4", "route", "show", "table", "main")
    ipv6_routes = json_command("ip", "-j", "-6", "route", "show", "table", "main")
    addresses = {f"{entry['local']}/{entry['prefixlen']}" for entry in links[0]["addr_info"]}
    if "UP" not in links[0]["flags"] or "LOOPBACK" not in links[0]["flags"] or ipv4_routes or ipv6_routes:
        raise ValueError("loopback down or nonlocal routes in namespace")
    if "127.0.0.1/8" not in addresses or addresses - {"127.0.0.1/8", "::1/128"}:
        raise ValueError("unexpected namespace addresses")
    return {"freshNamespace": True, "interfaces": ["lo"], "mainRoutes": [], "addresses": sorted(addresses),
            "mtu": links[0]["mtu"]}


def capture(binary, seed, path, *, control=None):
    # ETH_P_ALL exposes unexpected protocols to the validator. Keep one copy of each frame on lo.
    started_us = time.time_ns() // 1000
    with path.open("xb") as stream, socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)) as reader:
        save(path.with_name("capture-acquired.json"), {"fd": reader.fileno()})
        reader.bind(("lo", 0))
        stream.write(HEADER)
        with subprocess.Popen([str(binary), f"{seed:x}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + (0 if control == "internal-timeout" else CAPTURE_SECONDS)
            try:
                save(path.with_name("fixture-start.json"), {"pid": process.pid})
                if control in {"external-timeout", "pause"}:
                    time.sleep(20)
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([reader], [], [], 0.2)
                    if not ready:
                        if process.poll() is not None:
                            break
                        continue
                    frame, address = reader.recvfrom(SNAPLEN + 1)
                    if address[0] != "lo" or len(frame) > SNAPLEN:
                        raise ValueError("invalid capture interface or frame size")
                    if address[2] == PACKET_OUTGOING:
                        continue
                    if stream.tell() + RECORD.size + len(frame) > MAX_PCAP:
                        raise ValueError("capture exceeded size budget")
                    seconds, micros = divmod(time.time_ns() // 1000, 1_000_000)
                    stream.write(RECORD.pack(seconds, micros, len(frame), len(frame)))
                    stream.write(frame)
                else:
                    raise ValueError("capture timed out")
            finally:
                if process.poll() is None:
                    process.kill()
                stdout, stderr = process.communicate()
                path.with_name("fixture.log").write_bytes(stdout[:8192] + b"\n--- stderr ---\n" + stderr[:8192])
                save(path.with_name("capture-state.json"), {
                    "fixturePid": process.pid, "fixtureExitCode": process.returncode,
                    "fixtureReaped": process.returncode is not None, "bytes": stream.tell(),
                    "startedUs": started_us, "observedEndUs": time.time_ns() // 1000,
                })
            if process.returncode:
                raise ValueError(f"fixture process exited with code {process.returncode}")
        # Linux SOL_PACKET / PACKET_STATISTICS returns received and dropped frames.
        _, dropped = struct.unpack("=II", reader.getsockopt(263, 6, 8))
    return stdout.decode("ascii"), started_us, time.time_ns() // 1000, dropped


def build_report(metadata, packets):
    lines = metadata["fixtureOutput"]
    expected_ports = ports(metadata["seed"])
    seen = {}
    for line in lines:
        if not re.fullmatch(r"[a-z0-9_]+ (?:[0-9]+ )?(?:[a-z0-9_]+=[a-zA-Z0-9_-]+ ?)+", line):
            raise ValueError("invalid native fixture output")
        name, number, *_ = line.split()
        if name in seen:
            raise ValueError("duplicate native fixture result")
        seen[name] = number
    if set(seen) != set(expected_ports) | {"md5", "mss_set", "rcvbuf_set", "tfo_set"}:
        raise ValueError("incomplete or unexpected native fixture output")
    if any(seen[name] != str(client) for name, (client, _) in expected_ports.items()) or seen["md5"] != "0":
        raise ValueError("native fixture ports do not match capture")
    rows, failures = analyse(lines, packets)
    if failures:
        raise ValueError("kernel operation checks failed: " + "; ".join(failures))
    return "\n".join([f"Ядро хоста {metadata['kernel']}, loopback"] + rows) + "\n"


def verify_metadata(metadata, identity):
    required = {"identity", "schemaVersion", "fixtureVersion", "generator", "captureClock", "limits",
                "seed", "kernel", "network", "dropped", "fixtureExitCode", "startedUs", "endedUs",
                "fixtureOutput"}
    if missing := required - metadata.keys():
        raise ValueError(f"missing capture metadata: {', '.join(sorted(missing))}")
    if (metadata["identity"] != identity or type(metadata["schemaVersion"]) is not int
            or metadata["schemaVersion"] != 1 or type(metadata["fixtureVersion"]) is not int
            or metadata["fixtureVersion"] != FIXTURE_VERSION or type(metadata["seed"]) is not int
            or metadata["seed"] != seed_for(identity["experimentId"])):
        raise ValueError("capture metadata belongs to another experiment or fixture")
    limits = metadata["limits"]
    if (metadata["generator"] != GENERATOR or metadata["captureClock"] != CAPTURE_CLOCK
            or not isinstance(limits, dict) or limits != LIMITS
            or any(type(value) is not int for value in limits.values())):
        raise ValueError("capture generator, clock or limits disagree with fixture")
    kernel = metadata["kernel"]
    if not isinstance(kernel, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}", kernel):
        raise ValueError("invalid kernel release label")
    network = metadata["network"]
    if (not isinstance(network, dict) or network.get("freshNamespace") is not True
            or network.get("interfaces") != ["lo"] or network.get("mainRoutes") != []
            or type(network.get("mtu")) is not int or not 0 < network["mtu"] <= 65536
            or network.get("addresses") not in (["127.0.0.1/8"], ["127.0.0.1/8", "::1/128"])):
        raise ValueError("invalid isolation metadata")
    offload = network.get("offload")
    if (not isinstance(offload, dict) or set(offload) != set(OFFLOAD_KEYS)
            or not all(value in ("on", "off") for value in offload.values())):
        raise ValueError("missing offload metadata")
    if any(type(metadata[key]) is not int or metadata[key] != 0 for key in ("dropped", "fixtureExitCode")):
        raise ValueError("capture drops or fixture process failure")
    start, end = metadata["startedUs"], metadata["endedUs"]
    if type(start) is not int or type(end) is not int or not 0 < start < end:
        raise ValueError("invalid capture timestamps")
    if end - start > (CAPTURE_SECONDS + 1) * 1_000_000:
        raise ValueError("invalid time budget")
    output = metadata["fixtureOutput"]
    if not isinstance(output, list) or not all(isinstance(line, str) for line in output):
        raise ValueError("invalid fixture output metadata")


def verify_capture(directory, identity, metadata):
    verify_metadata(metadata, identity)
    packets = read_pcap(directory / "synthetic.pcap")
    flows = validate_flows(packets, identity["experimentId"], metadata["startedUs"], metadata["endedUs"])
    report = build_report(metadata, packets)
    return flows, report


def verify_publication(directory, identity):
    status = load(directory / "status.json")
    if status.pop("problem", None) is not None or status != {"identity": identity, "outcome": "passed"}:
        raise ValueError("capture status is not successful or belongs to another experiment")
    metadata = load(directory / "capture.json")
    flows, report = verify_capture(directory, identity, metadata)
    if (metadata["flows"] != flows or metadata["pcapSha256"] != digest((directory / "synthetic.pcap").read_bytes())
            or report.encode("utf-8") != (directory / "report.txt").read_bytes()):
        raise ValueError("PCAP, metadata and text report disagree")


def worker(directory, identity, parent_namespace, *, network=None, control=None):
    if platform.system() != "Linux" or not parent_namespace or ns_id() == parent_namespace:
        raise ValueError("capture requires a fresh Linux network namespace")
    if network is None:
        subprocess.run(["ip", "link", "set", "dev", "lo", "up"], check=True, capture_output=True, timeout=5)
        network = isolation(parent_namespace)
    save(directory / "diagnostic-network.json", {"identity": identity, "isolationBefore": network})
    offloads = subprocess.check_output(["ethtool", "-k", "lo"], text=True, timeout=5)
    network["offload"] = dict(re.findall(r"^(" + "|".join(OFFLOAD_KEYS) + r"): (on|off)\b", offloads, re.M))
    binary = directory / "kernel-ops-host"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror", "-O1", "-o", str(binary),
                    str(ROOT / "kernel-ops-host.c")], check=True, capture_output=True, timeout=15)
    seed = seed_for(identity["experimentId"])
    capture_options = {"control": control} if control else {}
    output, start, end, dropped = capture(binary, seed, directory / "synthetic.pcap", **capture_options)
    after = isolation(parent_namespace)
    if after != {key: value for key, value in network.items() if key != "offload"}:
        raise ValueError("network isolation changed during capture")
    save(directory / "diagnostic-network.json", {"identity": identity, "isolationBefore": network,
                                                  "isolationAfter": after})
    metadata = {
        "schemaVersion": 1, "identity": identity, "fixtureVersion": FIXTURE_VERSION, "seed": seed,
        "kernel": platform.release(), "network": network, "startedUs": start, "endedUs": end,
        "fixtureOutput": output.splitlines(), "fixtureExitCode": 0, "dropped": dropped,
        "generator": GENERATOR, "captureClock": CAPTURE_CLOCK, "limits": LIMITS,
    }
    if control == "validation":
        metadata["fixtureOutput"] = [line for line in metadata["fixtureOutput"] if not line.startswith("oob ")]
    save(directory / "validation-input.json", metadata)
    flows, report = verify_capture(directory, identity, metadata)
    metadata["flows"] = flows
    metadata["pcapSha256"] = digest((directory / "synthetic.pcap").read_bytes())
    (directory / "report.txt").write_bytes(report.encode("utf-8"))
    save(directory / "capture.json", metadata)
    # sudo's umask may leave root-owned output unreadable to the caller. The
    # caller owns the enclosing mode-0700 staging directory.
    for name in CAPTURE_FILES:
        (directory / name).chmod(0o644)


def preserve_failed_capture(private, output, identity, error):
    """Retain bounded diagnostics locally, never as a successful capture."""
    rejected = output / "rejected"
    rejected.mkdir(mode=0o700)
    files = {}
    limits = {"synthetic.pcap": MAX_PCAP, "fixture.log": 17000, "capture-state.json": 16384,
              "diagnostic-network.json": 16384, "validation-input.json": 32768, "worker.log": 32768,
              "capture-acquired.json": 1024, "fixture-start.json": 1024, "worker-start.json": 4096}
    for name, limit in limits.items():
        path = private / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_size > limit
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            files[name] = {"retained": False, "reason": "unsafe type or size"}
            continue
        raw = path.read_bytes()
        files[name] = {"size": len(raw), "sha256": digest(raw), "retained": True}
        if name == "synthetic.pcap":
            files[name]["rawLocalOnly"] = True
        (rejected / name).write_bytes(raw)
    save(rejected / "diagnostic.json", {"identity": identity, "outcome": "rejected", "exportRaw": False,
                                       "error": str(error) if type(error) is ValueError else type(error).__name__,
                                       "files": files})


def run_legacy(output, identity):
    output.mkdir()
    try:
        if platform.system() != "Linux":
            raise ValueError("Linux network namespace unavailable")
        with tempfile.TemporaryDirectory(dir=output) as temporary:
            private = Path(temporary)
            isolated = ["--net", "--pid", "--fork", "--kill-child"]
            require_release = "checkpointAttempt" in identity
            if require_release:
                isolated.append("--mount-proc")
            namespace = ([] if os.geteuid() == 0 else ["sudo", "-n"]) + ["unshare", *isolated, "--", "python3"]
            command = namespace + [
                "-B", str(Path(__file__).resolve()), "--worker", str(private), "--parent-namespace", ns_id(),
                "--identity", json.dumps(identity), *(["--owned-worker"] if require_release else []),
            ]
            outcome = "failed"
            try:
                # The namespace init and its fixture are killed when the owned unshare dies.
                result = subprocess.run(command, capture_output=True, text=True, timeout=100)
                log = {"command": command, "exitCode": result.returncode, "stdout": result.stdout[:12000],
                       "stderr": result.stderr[:12000], "processReturned": True}
                save(private / "worker.log", log)
                if result.returncode:
                    message = result.stdout.strip()
                    if message.startswith("capture rejected: ") and len(message) < 1500:
                        raise ValueError(message.removeprefix("capture rejected: "))
                    outcome = "preparation_error"
                    raise ValueError(f"could not start isolated capture worker (exit {result.returncode})")
                if require_release and verify_release(output, identity) != result.returncode:
                    raise ValueError("isolated capture exit differs from the release receipt")
                save(private / "status.json", {"identity": identity, "outcome": "passed"})
                verify_publication(private, identity)
                for name in CAPTURE_FILES:
                    shutil.copyfile(private / name, output / name)
            except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError) as error:
                if isinstance(error, subprocess.TimeoutExpired):
                    log = {"command": command, "error": "TimeoutExpired"}
                    for stream in ("stdout", "stderr"):
                        data = (getattr(error, stream) or "")[:8192]
                        log[stream] = data.decode(errors="replace") if isinstance(data, bytes) else data
                    save(private / "worker.log", log)
                preserve_failed_capture(private, output, identity, error)
                return failure(output, identity, error, outcome=outcome)
        save(output / "status.json", {"identity": identity, "outcome": "passed"})
        if require_release:
            # At this point unshare has returned and the private workspace has closed.
            owner_module().save_owner_cleanup(output, identity, "released", "passed", result.returncode)
        print((output / "report.txt").read_text(encoding="utf-8"), end="")
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError) as error:
        return failure(output, identity, error)


def owner_module():
    # Keep the existing owner and receipt verifier shared with the TUN probes.
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("lab_owner", ROOT / "test-lab/hev_tun.py")
    owner = module_from_spec(spec)
    spec.loader.exec_module(owner)
    return owner


def pid_namespace():
    if os.getpid() != 1 or not os.path.samefile("/proc/self/ns/pid", "/proc/1/ns/pid"):
        raise ValueError("capture requires namespace init and its own mounted proc")
    info = Path("/proc/self/ns/pid").stat()
    return f"{info.st_dev}:{info.st_ino}"


def no_children():
    # waitpid distinguishes an empty child set from a live child and a waitable zombie.
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        pass
    else:
        raise ValueError("capture worker retained a child or an unreaped exit")
    if any(entry.name.isdecimal() and entry.name != "1" for entry in Path("/proc").iterdir()):
        raise ValueError("capture PID namespace still contains a process")


def owned_worker(directory, identity, parent_namespace, *, control=None):
    pid_scope = pid_namespace()
    subprocess.run(["ip", "link", "set", "dev", "lo", "up"], check=True, capture_output=True, timeout=5)
    network = isolation(parent_namespace)
    namespace = ns_id()
    before = len(os.listdir("/proc/self/fd"))
    save(directory / "worker-start.json", {"identity": identity, "pidNamespace": pid_scope,
                                            "networkNamespace": namespace})
    try:
        worker(directory, identity, parent_namespace, network=network.copy(), control=control)
        code, problem = 0, None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        problem = str(error) if type(error) is ValueError else type(error).__name__
        print(f"capture rejected: {problem}", flush=True)
        code = 3
    if pid_namespace() != pid_scope or ns_id() != namespace or isolation(parent_namespace) != network:
        raise ValueError("capture namespace identity or isolation changed")
    no_children()
    acquired_path = directory / "capture-acquired.json"
    acquired = load(acquired_path)["fd"] if acquired_path.is_file() else None
    raw = directory / "synthetic.pcap"
    if acquired is None and raw.is_file() and raw.stat().st_size:
        raise ValueError("capture socket acquisition was not recorded")
    start_path, state_path = (directory / name for name in ("fixture-start.json", "capture-state.json"))
    started = load(start_path)["pid"] if start_path.is_file() else None
    fixture = load(state_path) if state_path.is_file() else None
    after = len(os.listdir("/proc/self/fd"))
    if before != after:
        raise ValueError("capture worker retained descriptors")
    if acquired is not None:
        try:
            os.fstat(acquired)
        except OSError as error:
            if error.errno != errno.EBADF:
                raise
        else:
            raise ValueError("capture socket is still open")
    proof = {"identity": identity, "exitCode": code, "problem": problem, "pidNamespace": pid_scope,
             "networkNamespace": namespace, "parentNetworkNamespace": parent_namespace, "network": network,
             "fdsBefore": before, "fdsAfter": after, "childCount": 0, "captureFd": acquired,
             "captureFdClosed": acquired is not None, "fixtureStartedPid": started, "fixture": fixture}
    release_code(proof, identity)
    receipt = directory.parent / "worker-cleanup.json"
    save(receipt, proof)
    # Hosted CI starts the worker via sudo and collects the proof as the runner user.
    receipt.chmod(0o644)
    return code


def release_code(proof, identity):
    code, fd, fixture = proof["exitCode"], proof["captureFd"], proof["fixture"]
    network = proof["network"]
    started = proof["fixtureStartedPid"]
    namespaces = [proof[name] for name in ("pidNamespace", "networkNamespace", "parentNetworkNamespace")]
    if (proof["identity"] != identity or type(code) is not int or code not in (0, 3)
            or (not isinstance(proof["problem"], str) or not proof["problem"]
                if code == 3 else proof["problem"] is not None)
            or any(not isinstance(value, str) or not re.fullmatch(r"[0-9]+:[0-9]+", value) for value in namespaces)
            or namespaces[1] == namespaces[2]
            or network.get("freshNamespace") is not True or network.get("interfaces") != ["lo"]
            or network.get("mainRoutes") != [] or network.get("addresses") not in
            (["127.0.0.1/8"], ["127.0.0.1/8", "::1/128"])
            or type(proof["fdsBefore"]) is not int or proof["fdsBefore"] < 1
            or type(proof["fdsAfter"]) is not int or proof["fdsAfter"] != proof["fdsBefore"]
            or type(proof["childCount"]) is not int or proof["childCount"] != 0
            or fd is not None and (type(fd) is not int or fd < 0)
            or proof["captureFdClosed"] is not (fd is not None)
            or code == 0 and (fd is None or fixture is None)
            or (started is None) != (fixture is None)):
        raise ValueError("missing, foreign or contradictory capture release")
    if fixture is not None and (fd is None or fixture["fixtureReaped"] is not True
                                or type(started) is not int or started <= 1 or fixture["fixturePid"] != started
                                or type(fixture["fixtureExitCode"]) is not int
                                or code == 0 and fixture["fixtureExitCode"] != 0):
        raise ValueError("capture fixture was not reaped")
    return code


def verify_release(output, identity):
    return release_code(load(output / "worker-cleanup.json"), identity)


def run(output, identity, *, user_namespace=False, control=None):
    if not user_namespace:
        return run_legacy(output, identity)
    owner = owner_module()
    private = None

    def prepare(workspace):
        return [sys.executable, "-B", str(Path(__file__).resolve()), "--worker", str(workspace),
                "--parent-namespace", ns_id(), "--identity", json.dumps(identity), "--owned-worker",
                *(["--lifecycle-control", control] if control else [])]

    @contextmanager
    def retain_failure(workspace):
        nonlocal private
        private = workspace
        try:
            yield
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError, KeyboardInterrupt) as error:
            if (log := output / "isolated-worker.log").is_file():
                with log.open("rb") as stream:
                    (workspace / "worker.log").write_bytes(stream.read(32768))
            preserve_failed_capture(workspace, output, identity, error)
            raise

    def publish():
        save(private / "status.json", {"identity": identity, "outcome": "passed"})
        verify_publication(private, identity)
        for name in CAPTURE_FILES:
            shutil.copyfile(private / name, output / name)

    result = owner.run_owned(output, identity, prepare, lambda: verify_release(output, identity), publish,
                             timeout=12 if control == "external-timeout" else 100,
                             preserve_failure=retain_failure)
    if result == 0:
        print((output / "report.txt").read_text(encoding="utf-8"), end="")
    return result


def failure(output, identity, error, *, outcome="failed"):
    reason = str(error) if type(error) is ValueError else type(error).__name__
    save(output / "status.json", {"identity": identity, "outcome": outcome, "reason": reason})
    print(f"capture rejected: {reason}")
    return 1


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path)
    mode.add_argument("--worker", type=Path)
    mode.add_argument("--verify", type=Path)
    mode.add_argument("--verify-cleanup", type=Path)
    parser.add_argument("--report", type=Path, help="Куда записать таблицу")
    parser.add_argument("--parent-namespace")
    parser.add_argument("--user-namespace", action="store_true",
                        help="run a local capture without sudo using Linux user and network namespaces")
    parser.add_argument("--identity", type=json.loads)
    parser.add_argument("--owned-worker", action="store_true")
    parser.add_argument("--lifecycle-control", choices=("internal-timeout", "validation", "external-timeout", "pause"))
    args = parser.parse_args()
    if args.user_namespace and not args.output:
        parser.error("--user-namespace requires --output")
    if args.owned_worker and not args.worker:
        parser.error("--owned-worker requires --worker")
    if args.lifecycle_control and not (args.owned_worker or args.user_namespace):
        parser.error("lifecycle controls require an owned user namespace")
    identity = args.identity or {"experimentId": uuid.uuid4().hex}
    if not re.fullmatch(r"[a-f0-9]{32}", identity["experimentId"]):
        parser.error("invalid experiment ID")
    if args.worker or args.verify or args.verify_cleanup:
        try:
            if args.worker:
                if not args.parent_namespace:
                    raise ValueError("expected host namespace identity")
                if args.owned_worker:
                    return owned_worker(args.worker, identity, args.parent_namespace, control=args.lifecycle_control)
                worker(args.worker, identity, args.parent_namespace)
            elif args.verify_cleanup:
                owner_module().verify_cleanup(args.verify_cleanup, identity, (),
                    verify_release=lambda: verify_release(args.verify_cleanup, identity))
            else:
                verify_publication(args.verify, identity)
            return 0
        except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError) as error:
            reason = str(error) if type(error) is ValueError else type(error).__name__
            print(f"capture rejected: {reason}")
            return 1
    if args.output:
        if args.user_namespace:
            def cancel(_signum, _frame):
                raise KeyboardInterrupt
            signal.signal(signal.SIGTERM, cancel)
        try:
            return run(args.output.resolve(), identity, user_namespace=args.user_namespace, control=args.lifecycle_control)
        except KeyboardInterrupt:
            if not args.output.is_dir():
                raise
            return failure(args.output.resolve(), identity, KeyboardInterrupt())
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "kernel-ops"
        result = run(path, identity)
        if result == 0 and args.report:
            shutil.copyfile(path / "report.txt", args.report)
        return result


if __name__ == "__main__":
    sys.exit(main())
