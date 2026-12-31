"""Общий гостевой вход для preflight и полного checkpoint."""

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess


# Закрываем дескриптор окружения до execve. Сам словарь не попадает в argv.
_REEXEC = """import json, os, sys
with os.fdopen(int(sys.argv[1]), "rb") as stream:
    environment = json.load(stream)
os.execve(sys.argv[2], sys.argv[2:], environment)
"""

COMPONENTS = (
    "catalog", "selected", "baseline", "stableTools", "hostname",
    "environment", "permissions", "inputTree",
)
ENTRY_COMPONENTS = ("python", "cwd", "environment")
_INVALID_RECEIPT = "missing, invalid or unbound checkpoint receipt"
_RECEIPT_LIMIT = 4096
_DIAGNOSTIC_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError, OverflowError)


@dataclass(frozen=True)
class ReceiptFile:
    path: Path
    signature: tuple[int, int, int, int, int]


@dataclass(frozen=True)
class FilePin:
    file: ReceiptFile
    sha256: str


@dataclass(frozen=True)
class Attempt:
    directory: Path
    directory_id: tuple[int, int]
    output: Path
    snapshot: tuple[str, str, str, str]
    arguments_sha256: str


@dataclass(frozen=True)
class PhaseEvidence:
    attempt: Attempt
    phase: str
    receipt: FilePin
    preflight: FilePin
    preflight_exit: FilePin | None
    checkpoint: FilePin | None
    summary: FilePin | None
    returncode: int


@contextmanager
def _receipt_directory(path):
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise ValueError(_INVALID_RECEIPT)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError(_INVALID_RECEIPT)
        yield directory
    finally:
        os.close(directory)


def _open_receipt(path):
    with _receipt_directory(path) as directory:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        return os.fdopen(fd, "wb")


def _signature(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _private_file(info, limit):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
            and info.st_size > 0 and (limit is None or info.st_size <= limit))


def _is_digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _unique_json_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(_INVALID_RECEIPT)
        result[key] = value
    return result


def _json_object(contents):
    value = json.loads(contents, object_pairs_hook=_unique_json_object)
    if not isinstance(value, dict):
        raise ValueError(_INVALID_RECEIPT)
    return value


def _read_private(path, *, signature=None, limit=None):
    with _receipt_directory(path) as directory:
        name = path.name
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        current = _signature(info)
        if not _private_file(info, limit) or (signature is not None and current != signature):
            raise ValueError(_INVALID_RECEIPT)
        # При подмене между stat и open FIFO не задержит открытие.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not _private_file(info, limit) or _signature(info) != current:
                raise ValueError(_INVALID_RECEIPT)
            contents = stream.read(info.st_size + 1)
            if len(contents) != info.st_size or _signature(os.fstat(fd)) != current:
                raise ValueError(_INVALID_RECEIPT)
    pin = FilePin(ReceiptFile(path, current), hashlib.sha256(contents).hexdigest())
    return pin, contents


def _read_pinned(pin, *, limit=None):
    current, contents = _read_private(pin.file.path, signature=pin.file.signature, limit=limit)
    if current != pin:
        raise ValueError(_INVALID_RECEIPT)
    return contents


def _receipt_record(contents, phase):
    if not contents.endswith(b"\n"):
        raise ValueError(_INVALID_RECEIPT)
    record = _json_object(contents)
    if set(record) != {"schemaVersion", "identity", "phase", "components", "entry"}:
        raise ValueError(_INVALID_RECEIPT)
    if type(record["schemaVersion"]) is not int or record["schemaVersion"] != 1:
        raise ValueError(_INVALID_RECEIPT)
    if not _is_digest(record["identity"]) or record["phase"] != phase:
        raise ValueError(_INVALID_RECEIPT)
    for section, names in (("components", COMPONENTS), ("entry", ENTRY_COMPONENTS)):
        values = record[section]
        if not isinstance(values, dict) or set(values) != set(names) or not all(map(_is_digest, values.values())):
            raise ValueError(_INVALID_RECEIPT)
    return record


def _read_receipt(receipt, phase):
    try:
        if not isinstance(receipt, ReceiptFile):
            raise ValueError
        _, contents = _read_private(receipt.path, signature=receipt.signature, limit=_RECEIPT_LIMIT)
        return _receipt_record(contents, phase)
    except _DIAGNOSTIC_ERRORS:
        raise ValueError(_INVALID_RECEIPT) from None


def _prepare_attempt(receipt, arguments, gate_results, stdout):
    if arguments.count("--snapshot") != 1 or arguments.count("--output") != 1:
        raise ValueError(_INVALID_RECEIPT)
    snapshot_at = arguments.index("--snapshot") + 1
    snapshot = tuple(arguments[snapshot_at + 2:snapshot_at + 6])
    if len(snapshot) != 4 or any(
        len(value) != size or any(char not in "0123456789abcdef" for char in value)
        for value, size in zip(snapshot, (40, 40, 64, 64), strict=True)
    ):
        raise ValueError(_INVALID_RECEIPT)
    output = Path(arguments[arguments.index("--output") + 1])
    if not output.is_absolute() or ".." in output.parts or os.path.lexists(output):
        raise ValueError(_INVALID_RECEIPT)
    with _receipt_directory(receipt) as directory:
        info = os.fstat(directory)
    attempt = Attempt(receipt.parent, (info.st_dev, info.st_ino), output, snapshot,
                      hashlib.sha256(json.dumps(arguments).encode()).hexdigest())
    if gate_results is None:
        if os.fstat(stdout.fileno()).st_size != 0:
            raise ValueError(_INVALID_RECEIPT)
        return attempt, None, None
    if Path(gate_results[3]) != attempt.directory / "preflight.exit":
        raise ValueError(_INVALID_RECEIPT)
    preflight, _ = _read_private(attempt.directory / "preflight.stdout")
    preflight_exit, _ = _read_private(Path(gate_results[3]))
    return attempt, preflight, preflight_exit


def _capture_phase(path, fd, phase, process, attempt, preflight, preflight_exit, stdout):
    pin, contents = _read_private(path, signature=_signature(os.fstat(fd)), limit=_RECEIPT_LIMIT)
    _receipt_record(contents, phase)
    if phase == "preflight":
        preflight, _ = _read_private(attempt.directory / "preflight.stdout",
                                     signature=_signature(os.fstat(stdout.fileno())))
        return PhaseEvidence(attempt, phase, pin, preflight, None, None, None, process.returncode)
    checkpoint, _ = _read_private(attempt.output / "checkpoint.json")
    summary, _ = _read_private(attempt.output / "summary.json")
    return PhaseEvidence(attempt, phase, pin, preflight, preflight_exit,
                         checkpoint, summary, process.returncode)


def launch(python, runner_arguments, *, work, environment, gate_results=None,
           receipt=None, stdout=None, stderr=None):
    """Возвращает штатный результат и данные диагностической фазы либо None."""
    python = str(python)
    if not Path(python).is_absolute():
        raise ValueError("checkpoint requires an absolute Python path")
    if any(arg.split("=", 1)[0] in {"--checkpoint-preflight", "--checkpoint-receipt-fd"}
           for arg in runner_arguments):
        raise ValueError("checkpoint launcher owns the preflight and receipt options")
    environment = dict(environment)
    runner = [python, "-B", "scripts/test_runner.py", *runner_arguments]
    if gate_results is None:
        phase = "preflight"
        prefix = ["/bin/sh", "-c", 'exec "$@"', "checkpoint-preflight"]
        runner.append("--checkpoint-preflight")
    else:
        phase = "qualification"
        if len(gate_results) != 4:
            raise ValueError("checkpoint gate requires four result files")
        prefix = ["/bin/sh", "scripts/test-lab/home-qualification-gate.sh",
                  *map(str, gate_results), "--"]

    # Один и тот же словарь поступает на вход Python после любой shell-ветки.
    env_fd = os.memfd_create("checkpoint-launch-env", os.MFD_CLOEXEC)
    with os.fdopen(env_fd, "w+b") as context:
        os.fchmod(env_fd, 0o600)
        context.write(json.dumps(environment).encode())
        context.seek(0)
        evidence = None
        if receipt is not None:
            with suppress(*_DIAGNOSTIC_ERRORS):
                receipt = Path(receipt)
                attempt, preflight, preflight_exit = _prepare_attempt(receipt, runner_arguments, gate_results, stdout)
                evidence = _open_receipt(receipt)
        try:
            fds = [env_fd]
            if evidence is not None:
                runner.extend(("--checkpoint-receipt-fd", str(evidence.fileno())))
                fds.append(evidence.fileno())
            bridge = [python, "-I", "-B", "-c", _REEXEC, str(env_fd)]
            process = subprocess.run([*prefix, *bridge, *runner], cwd=work, env=environment,
                                     pass_fds=fds, stdout=stdout, stderr=stderr)
            if evidence is not None:
                with suppress(*_DIAGNOSTIC_ERRORS):
                    reference = _capture_phase(receipt, evidence.fileno(), phase, process,
                                               attempt, preflight, preflight_exit, stdout)
                    return process, reference
            return process, None
        finally:
            if evidence is not None:
                with suppress(OSError):
                    evidence.close()


def _snapshot_matches(revision, snapshot):
    keys = ("commit", "tree", "sourceArchiveSha256", "sourceManifestSha256")
    return tuple(revision[key] for key in keys) == snapshot


def _write_pair(attempt, preflight, qualification, preflight_exit, qualification_exit, run):
    def proof(pin):
        return {"path": str(pin.file.path), "signature": pin.file.signature, "sha256": pin.sha256}

    record = {
        "schemaVersion": 1,
        "attempt": {"directory": str(attempt.directory), "directoryId": attempt.directory_id,
                    "output": str(attempt.output), "snapshot": attempt.snapshot,
                    "argumentsSha256": attempt.arguments_sha256},
        "preflight": {"receipt": proof(preflight.receipt), "stdout": proof(preflight.preflight),
                      "exit": proof(preflight_exit), "returncode": preflight.returncode},
        "qualification": {"receipt": proof(qualification.receipt), "checkpoint": proof(qualification.checkpoint),
                          "summary": proof(qualification.summary), "exit": proof(qualification_exit),
                          "returncode": qualification.returncode, "run": run},
    }
    path = attempt.directory / "checkpoint-identity-pair.json"
    payload = (json.dumps(record, sort_keys=True) + "\n").encode()
    try:
        with _open_receipt(path) as stream:
            stream.write(payload)
    except FileExistsError:
        _, previous = _read_private(path, limit=len(payload))
        if previous != payload:
            raise ValueError(_INVALID_RECEIPT) from None


def compare_receipts(preflight, qualification):
    """Фиксирует закрытую пару, наружу отдаёт только сравнение компонентов."""
    try:
        if (not isinstance(preflight, PhaseEvidence) or not isinstance(qualification, PhaseEvidence)
                or preflight.phase != "preflight" or qualification.phase != "qualification"
                or preflight.attempt != qualification.attempt
                or preflight.preflight != qualification.preflight):
            raise ValueError
        attempt = preflight.attempt
        if (preflight.receipt.file.path.parent != attempt.directory
                or qualification.receipt.file.path.parent != attempt.directory
                or preflight.receipt.file == qualification.receipt.file
                or preflight.preflight.file.path != attempt.directory / "preflight.stdout"
                or qualification.preflight_exit.file.path != attempt.directory / "preflight.exit"
                or qualification.checkpoint.file.path != attempt.output / "checkpoint.json"
                or qualification.summary.file.path != attempt.output / "summary.json"):
            raise ValueError
        with _receipt_directory(preflight.receipt.file.path) as directory:
            info = os.fstat(directory)
            if (info.st_dev, info.st_ino) != attempt.directory_id:
                raise ValueError
        before = _receipt_record(_read_pinned(preflight.receipt, limit=_RECEIPT_LIMIT), "preflight")
        after = _receipt_record(_read_pinned(qualification.receipt, limit=_RECEIPT_LIMIT), "qualification")
        stock_preflight = _json_object(_read_pinned(preflight.preflight))
        checkpoint = _json_object(_read_pinned(qualification.checkpoint))
        summary = _json_object(_read_pinned(qualification.summary))
        run = checkpoint["run"]
        run_keys = ("runId", "experimentId", "startedAt")
        if (before["identity"] != stock_preflight["identity"] or after["identity"] != checkpoint["identity"]
                or not _snapshot_matches(stock_preflight["revision"], attempt.snapshot)
                or not _snapshot_matches(summary["revision"], attempt.snapshot)
                or set(run) != set(run_keys)
                or not all(isinstance(run[key], str) and run[key] and summary[key] == run[key] for key in run_keys)):
            raise ValueError
        preflight_exit = qualification.preflight_exit
        qualification_exit, qualification_status = _read_private(attempt.directory / "qualification.exit")
        if (_read_pinned(preflight_exit).strip() != str(preflight.returncode).encode()
                or qualification_status.strip() != str(qualification.returncode).encode()):
            raise ValueError
        components = {name: before["components"][name] == after["components"][name] for name in COMPONENTS}
        if all(components.values()) != (before["identity"] == after["identity"]):
            raise ValueError
        _write_pair(attempt, preflight, qualification, preflight_exit, qualification_exit, run)
    except _DIAGNOSTIC_ERRORS:
        raise ValueError(_INVALID_RECEIPT) from None
    return {
        "entry": {name: before["entry"][name] == after["entry"][name] for name in ENTRY_COMPONENTS},
        "components": components,
    }
