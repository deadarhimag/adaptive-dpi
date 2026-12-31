"""Check pinned public candidate sources and build from a prepared local cache."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
from time import monotonic_ns
import tomllib


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_observation import publish
from privacy_scan import batch_objects


PINS = json.loads(Path(__file__).with_name("transport-upstream-pins.json").read_bytes())
IPSTACK_SOURCE = f"git+https://github.com/narrowlink/ipstack.git?rev=295a85e#{PINS['ipstack']['revision']}"
RUST_AB_FIXED_REVISION = "ecaa963aecbbe61de29b6743ff9d64f80ed39249"
RUST_AB_FIXED_TREE = "f4d728aa64e5eefda4623394454e33984e694195"
RUST_AB_FIXED_SOURCE = f"git+https://github.com/narrowlink/ipstack.git?rev=ecaa963#{RUST_AB_FIXED_REVISION}"
RUST_AB_FIXED_MANIFEST_SHA = "c41449152669e21979f0daab7215c16549bb645662e4a4d23f258754dedea32c"
RUST_AB = {
    "A": ("4baabc8993d7230dd4a633a4285fa2ec442770eea1c6a7d022544f33d356deff",
          "b40c030de2f2b0773a3ec6fa8ce3cd9db925882ac298ebf7c923743597fce757", 107184264),
    "B": ("62bc68a279edf05f191cafabdba7c5256e13f45193063e835f9cc8629d382625",
          "e873c85d444878c0173c93b5c2b57b813ed6389afe649ebe21157aaa31b71f25", 107416016),
}
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
HEX_SHA = re.compile(r"[0-9a-f]{64}")

GO_STOP_VARIANT = "go-stop-order"
GO_STOP_PATCHES = {
    "go-stop-stages.patch": "a9d7d8c771fb2e072d766724419993cd38f2723d7e5d9157d00ed24d28cea0f6",
    "go-stop-wait-sample.patch": "fae984ed28bf886679eb6eabff16c703e864452d59a26340d89992010e3433c8",
    "go-stop-order.patch": "e61e0ec6d140bd42a4146ac98a1f2015666ade8713b4cd86a80ad07ae79d5c8d",
}
GO_STOP_SOURCES = {
    "main.go": "c767416a000229e50648f027e208adf19bcfe5ab0a3d8b80e71b4e828815747d",
    "engine/engine.go": "62fe034fff7f3a867be6c705020983c22fd421e3f33af96d19165e3bdc034e56",
    "core/device/fdbased/fd_unix.go": "d5fe40614f8af2808f6974aaf030e50688a19323f441b0620531576565b7e170",
}
GO_STOP_RECORD = "go-stop-variant.json"


BUILD_COMMANDS = {
    "go": {
        "toolchain": ["go", "version"],
        "build-packages": ["go", "list", "-mod=readonly", "-deps", "-json", "."],
        "module-verify": ["go", "mod", "verify"],
        "build": ["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-o"],
        "module-verify-after": ["go", "mod", "verify"],
        "binary-modules": ["go", "version", "-m"],
    },
    "rust": {
        "toolchain": ["rustc", "--version"],
        "cargo-version": ["cargo", "--version"],
        "package-graph": ["cargo", "metadata", "--frozen", "--format-version", "1", "--filter-platform",
                          "x86_64-unknown-linux-gnu", "--no-default-features"],
        "build": ["cargo", "build", "--frozen", "--target", "x86_64-unknown-linux-gnu", "--bin",
                  "tun2proxy-bin", "--no-default-features"],
    },
}
OFFLINE_NETWORK = {"namespaceDiffersFromParent": True, "interfaces": ["lo"]}
RUST_CONFIG = ".cargo/config.toml"


BUILD_FILES = {
    "go": ("go-source.json", "go.mod", "go.sum", "LICENSE", "dependency-licenses.json"),
    "rust": ("rust-source.json", "ipstack-source.json", "Cargo.lock", RUST_CONFIG, "registry-sources.json",
             "dependency-licenses.json"),
}


def digest(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def fixed_ipstack_pin(pin):
    return {**pin, "revision": RUST_AB_FIXED_REVISION, "tree": RUST_AB_FIXED_TREE,
            "inputs": {name: {**item, "url": item["url"].replace(pin["revision"], RUST_AB_FIXED_REVISION)}
                       for name, item in pin["inputs"].items()}}


def source_inputs(candidate, source, *, pins=None):
    result = {}
    for name, pin in (PINS[candidate]["inputs"] if pins is None else pins).items():
        file = source / name
        if file.is_symlink() or not file.is_file() or file.stat().st_size != pin["size"] or digest(file) != pin["sha256"]:
            raise ValueError(f"{candidate} pinned input does not match: {name}")
        result[name] = pin
    return result


def stage_checkout(candidate, checkout, stage, output, *, rust_ab_fixed=False):
    pin = PINS[candidate]
    if rust_ab_fixed:
        if candidate != "ipstack":
            raise ValueError("fixed Rust A/B pin applies only to ipstack")
        pin = fixed_ipstack_pin(pin)
    revision = pin["revision"]
    stage.mkdir()
    if checkout.is_symlink() or not (checkout / ".git").exists():
        raise ValueError(f"{candidate} needs a local Git source with the pinned commit")
    git = ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(checkout)]
    tree = subprocess.check_output([*git, "rev-parse", "--verify", f"{revision}^{{tree}}"],
                                   text=True, timeout=15).strip()
    if tree != pin["tree"]:
        raise ValueError("candidate tree differs from the pinned tree")
    rows = subprocess.check_output([*git, "ls-tree", "-rz", "--full-tree", revision], timeout=15).decode()
    files = []
    omitted = []
    for row in filter(None, rows.split("\0")):
        metadata, path = row.split("\t", 1)
        mode, kind, blob = metadata.split()
        if (candidate, path, mode, blob) == (
                "rust", ".dockerignore", "120000", "3e4e48b0b5fe6b468434d6767749b399319f2da2"):
            omitted.append(path)
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("candidate source contains an unsupported file type")
        files.append((path, mode, blob))
    blobs = batch_objects(checkout, (blob for _, _, blob in files))
    for path, mode, blob in files:
        data = blobs[blob]
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != blob:
            raise ValueError("candidate source is inconsistent with its Git blob")
        file = stage / path
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as stream:
            stream.write(data)
        if mode == "100755":
            file.chmod(0o755)
    inputs = source_inputs(candidate, stage, pins=pin["inputs"])
    save(output / f"{candidate}-source.json", {"commit": revision, "tree": tree, "inputs": inputs,
                                                "fileCount": len(files), "omitted": omitted})


def locked_rust_graph(lock, expected_sha, *, ipstack_source=IPSTACK_SOURCE):
    if not expected_sha or not HEX_SHA.fullmatch(expected_sha) or lock.is_symlink() or digest(lock) != expected_sha:
        raise ValueError("Cargo.lock requires a separately approved SHA-256")
    document = tomllib.loads(lock.read_text(encoding="utf-8"))
    packages = document["package"]
    local = []
    ipstack = []
    for package in packages:
        source = package.get("source")
        if source is None:
            local.append(package["name"])
        elif source == ipstack_source and package["name"] == "ipstack":
            ipstack.append(source)
        elif source != REGISTRY or not HEX_SHA.fullmatch(package.get("checksum", "")):
            raise ValueError("unapproved Cargo source or missing registry checksum")
    if local != ["tun2proxy"] or len(ipstack) != 1:
        raise ValueError("Cargo.lock must contain the pinned ipstack and exactly one project package")
    return document


def run(command, cwd, output, label, environment, *, timeout=240, observation=None):
    with (output / f"{label}.stdout").open("xb") as stdout, (output / f"{label}.stderr").open("xb") as stderr:
        save(output / f"{label}.command.json", command)
        observed_packages = observation is not None and label == "build-packages"
        if observed_packages:
            publish(output / "build-packages-announced.json", {
                "announcedNs": monotonic_ns(), "timeoutSeconds": timeout,
            })
        if observation is not None:
            observation.update(timeoutSeconds=timeout, startedNs=monotonic_ns())
        try:
            completed = subprocess.run(command, cwd=cwd, env=environment, stdout=stdout, stderr=stderr,
                                       timeout=timeout, check=True)
        except BaseException as error:
            if observation is not None:
                observation.update(finishedNs=monotonic_ns(), outcome=type(error).__name__,
                                   timedOut=isinstance(error, subprocess.TimeoutExpired),
                                   exitCode=error.returncode if isinstance(error, subprocess.CalledProcessError) else None)
            raise
        else:
            if observation is not None:
                observation.update(finishedNs=monotonic_ns(), outcome="exited",
                                   timedOut=False, exitCode=completed.returncode)
        finally:
            if observed_packages:
                publish(output / "build-packages-terminal.json", observation)
    return (output / f"{label}.stdout").read_text(encoding="utf-8")


def go_sums(sums):
    result = {}
    for line in sums.splitlines():
        name, version, checksum = line.split()
        if (name, version) in result:
            raise ValueError("duplicate Go checksum record")
        result[name, version] = checksum
    return result


def go_modules(modules):
    decoder = json.JSONDecoder()
    while modules.strip():
        module, end = decoder.raw_decode(modules.lstrip())
        modules = modules.lstrip()[end:]
        if not isinstance(module, dict) or "Replace" in module or module.get("Error"):
            raise ValueError("replaced or invalid Go module")
        yield module


def go_build_packages(packages, sums):
    main = PINS["go"]["module"]
    roots, paths, modules = set(), set(), {}
    for package in go_modules(packages):
        name = package["ImportPath"]
        if not isinstance(name, str) or not name or name in paths or package.get("DepsErrors") or package.get("Incomplete"):
            raise ValueError("incomplete or duplicate Go build package")
        paths.add(name)
        if package.get("Standard"):
            if "Module" in package:
                raise ValueError("standard Go package claims a module")
            continue
        module = package["Module"]
        if "Replace" in module or module.get("Error"):
            raise ValueError("replaced or invalid Go build module")
        key = module["Path"]
        if name != key and not name.startswith(key + "/"):
            raise ValueError("Go package does not belong to its recorded module")
        if module.get("Main"):
            if key != main:
                raise ValueError("unexpected Go main module")
            roots.add(name)
            continue
        version = module["Version"]
        if (key in modules and modules[key] != version) or (key, version) not in sums:
            raise ValueError("Go build packages differ from pinned module checksums")
        modules[key] = version
    if main not in roots or modules.get("gvisor.dev/gvisor") != PINS["go"]["gvisorModule"]:
        raise ValueError("Go build packages omit the main package or pinned gVisor")
    return set(modules.items())


def go_graph_checksums(expected, modules, cache):
    for module in go_modules(modules):
        if not module.get("Main"):
            validate_ziphash(expected, cache, module["Path"], module["Version"], required=False)


def validate_ziphash(expected, cache, name, version, *, required):
    if not re.fullmatch(r"[A-Za-z0-9._~/-]+", name) or any(
            item in {"", ".", ".."} for item in name.split("/")) or not re.fullmatch(r"v[A-Za-z0-9.+-]+", version):
        raise ValueError("invalid Go cache coordinate")
    encoded = re.sub(r"[A-Z]", lambda match: "!" + match[0].lower(), name)
    encoded_version = re.sub(r"[A-Z]", lambda match: "!" + match[0].lower(), version)
    recorded = cache / "cache/download" / encoded / "@v" / f"{encoded_version}.ziphash"
    if required:
        archive = recorded.with_suffix(".zip")
        extracted = cache / f"{encoded}@{encoded_version}"
        if (archive.is_symlink() or not archive.is_file() or archive.stat().st_size == 0
                or extracted.is_symlink() or not extracted.is_dir()):
            raise ValueError(f"incomplete cached Go module sources: {name}")
    if not required and not recorded.is_file():
        return
    if (not recorded.is_file() or recorded.is_symlink()
            or recorded.read_text(encoding="ascii").strip() != expected.get((name, version))):
        raise ValueError(f"cached Go module is absent from or differs from pinned go.sum: {name}")


def dependency_notices(root, declared=None):
    """Report top-level notices plus any manifest-declared license file."""
    if not root.is_dir():
        return {}
    root = root.resolve(strict=True)
    found = {path for path in root.iterdir()
             if path.name.casefold().split(".", 1)[0].split("-", 1)[0] in
             {"license", "licence", "notice", "copying", "copyright"}}
    if declared:
        found.add(root / declared)
    result = {}
    for path in sorted(found):
        if not path.resolve().is_relative_to(root) or path.is_symlink():
            raise ValueError("dependency notice escapes its package directory")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = digest(path)
        elif declared and path == root / declared:
            raise ValueError("declared dependency license file is missing")
    return result


def linked_go_modules(expected, build_info, cache=None):
    dependencies, entry_points, main_modules = [], [], []
    for line in build_info.splitlines():
        fields = line.strip().split("\t")
        if fields[0] == "=>":
            raise ValueError("replacement in Go binary module records")
        if fields[0] == "path":
            entry_points.append(fields[1:])
        if fields[0] == "mod":
            main_modules.append(fields[1:])
        if fields[0] != "dep":
            continue
        _, name, version, checksum = fields
        if expected.get((name, version)) != checksum:
            raise ValueError(f"linked Go module differs from pinned go.sum: {name}")
        dependencies.append((name, version))
    main = PINS["go"]["module"]
    # Go version -m prints an empty hash for the main module; strip() removes that trailing tab.
    if entry_points != [[main]] or main_modules != [[main, "(devel)"]]:
        raise ValueError("Go binary does not identify the pinned main module")
    if ("gvisor.dev/gvisor", PINS["go"]["gvisorModule"]) not in dependencies:
        raise ValueError("binary did not link the pinned gVisor module")
    if len(set(dependencies)) != len(dependencies):
        raise ValueError("duplicate linked Go module")
    if cache is not None:
        for name, version in dependencies:
            validate_ziphash(expected, cache, name, version, required=True)
    return dependencies


def go_target_inputs(source, cache, output, environment, *, observation=None):
    """Check inputs used by the target without requiring every module's source zip."""
    source_inputs("go", source)
    sums = go_sums((source / "go.sum").read_text(encoding="ascii"))
    package_observation = {} if observation is not None else None
    try:
        packages = run(BUILD_COMMANDS["go"]["build-packages"], source, output, "build-packages", environment,
                       observation=package_observation)
        source_inputs("go", source)
        modules = go_build_packages(packages, sums)
        for name, version in sorted(modules):
            validate_ziphash(sums, cache, name, version, required=True)
    except BaseException as error:
        if package_observation is not None and package_observation.get("outcome") == "exited":
            publish(output / "build-packages-postprocess.json",
                    {"finishedNs": monotonic_ns(), "outcome": type(error).__name__})
        raise
    if package_observation is not None:
        publish(output / "build-packages-postprocess.json",
                {"finishedNs": monotonic_ns(), "outcome": "completed"})
    verify_go_cache(source, output, environment, "module-verify", observation=observation)
    return sums, modules


def verify_go_cache(source, output, environment, label, *, observation=None):
    verified = run(BUILD_COMMANDS["go"][label], source, output, label, environment, observation=observation)
    source_inputs("go", source)
    if verified.strip() != "all modules verified":
        raise ValueError("missing successful Go module verification")


def go_stop_record():
    pin = PINS["go"]
    return {"variant": GO_STOP_VARIANT, "baseCommit": pin["revision"], "baseTree": pin["tree"],
            "patches": [{"name": name, "sha256": sha} for name, sha in GO_STOP_PATCHES.items()],
            "sourceSha256": GO_STOP_SOURCES}


def apply_go_stop_variant(source, output, environment):
    controls = Path(__file__).with_name("review-controls")
    for name, expected in GO_STOP_PATCHES.items():
        patch = controls / name
        data = patch.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Go Stop patch differs from approved bytes: {name}")
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "-"], cwd=source, input=data,
                       env=environment, timeout=15, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    verify_go_stop_sources(source)
    save(output / GO_STOP_RECORD, go_stop_record())


def verify_go_stop_sources(source):
    if any(digest(source / name) != wanted for name, wanted in GO_STOP_SOURCES.items()):
        raise ValueError("Go Stop derived source differs from the approved variant")


def go_cache_observation(binding, effective_cache):
    if not binding:
        return None
    try:
        frozen = json.loads(binding, object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(frozen, dict) or frozen.keys() != {"root", "sha256", "checkpointIdentity"}
            or not all(isinstance(value, str) for value in frozen.values())):
        return None
    root = Path(frozen["root"])
    if (not root.is_absolute() or "\0" in frozen["root"] or ".." in root.parts or str(root) != frozen["root"]
            or not HEX_SHA.fullmatch(frozen["sha256"]) or not HEX_SHA.fullmatch(frozen["checkpointIdentity"])):
        return None
    matches = effective_cache == frozen["root"]
    observation = {"checkpointIdentity": frozen["checkpointIdentity"], "cacheMatchesFrozen": matches}
    if matches:
        observation["cacheRootSha256"] = frozen["sha256"]
    return observation


def build_go(source, cache, output, environment, *, status):
    environment.update(GOENV="off", GOTOOLCHAIN="local", GOWORK="off", GOPROXY="off", GONOPROXY="none",
                       GOSUMDB="off", GOVCS="*:off", GOMODCACHE=str(cache), GOCACHE=str(source.parent / "cache"),
                       GOOS="linux", GOARCH="amd64", CGO_ENABLED="0")
    version = run(["go", "version"], source, output, "toolchain", environment).split()
    if version != ["go", "version", "go" + PINS["go"]["version"], "linux/amd64"]:
        raise ValueError("expected the pinned Go version")
    observation = go_cache_observation(os.environ.get("ADPI_RUNNER_QUIC_GO_CACHE_BINDING"),
                                       environment["GOMODCACHE"])
    if observation is not None:
        status["moduleVerify"] = observation
    sums, modules = go_target_inputs(source, cache, output, environment, observation=observation)
    binary = source.parent / "tun2socks"
    run([*BUILD_COMMANDS["go"]["build"], str(binary), "."], source, output, "build", environment)
    source_inputs("go", source)
    verify_go_cache(source, output, environment, "module-verify-after")
    info = run(["go", "version", "-m", str(binary)], source, output, "binary-modules", environment)
    linked = linked_go_modules(sums, info, cache)
    if not set(linked).issubset(modules):
        raise ValueError("Go binary links a module absent from the target package list")
    licenses = []
    for name, version in linked:
        path = re.sub(r"[A-Z]", lambda match: "!" + match[0].lower(), f"{name}@{version}")
        licenses.append({"module": name, "version": version, "notices": dependency_notices(cache / path)})
    save(output / "dependency-licenses.json", {"scope": "linked dependencies", "audit": "pending", "packages": licenses})
    return binary


def check_ipstack_sources(graph, audited, *, ipstack_source=IPSTACK_SOURCE):
    packages = [item for item in json.loads(graph)["packages"] if item["name"] == "ipstack"]
    if len(packages) != 1 or packages[0]["source"] != ipstack_source:
        raise ValueError("Cargo metadata did not resolve the pinned ipstack")
    actual = Path(packages[0]["manifest_path"]).parent
    if actual.resolve() != actual:
        raise ValueError("cached ipstack must use an ordinary directory")
    # Cargo checkout bookkeeping is outside the compiled source tree.
    paths = [path for path in actual.rglob("*") if path.relative_to(actual).parts[0] not in {".git", ".cargo-ok"}]
    if any(path.is_symlink() or not (path.is_dir() or path.is_file()) for path in paths):
        raise ValueError("unsupported entry in cached ipstack")
    checked = {path.relative_to(actual): digest(path) for path in paths if path.is_file()}
    pinned = {path.relative_to(audited): digest(path) for path in audited.rglob("*") if path.is_file()}
    if checked != pinned:
        raise ValueError("cached ipstack differs from the independently pinned Git source")


def check_registry_sources(graph, lock, cache, *, ipstack_source=IPSTACK_SOURCE):
    """Match each selected crates.io package to its lock, archive and expanded bytes."""
    checksums = {(row["name"], row["version"]): row["checksum"] for row in lock["package"]
                 if row.get("source") == REGISTRY}
    records = []
    for package in json.loads(graph)["packages"]:
        source = package["source"]
        if source is None or source == ipstack_source:
            continue
        name, version = package["name"], package["version"]
        if source != REGISTRY or not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not re.fullmatch(
                r"[A-Za-z0-9.+-]+", version):
            raise ValueError("unapproved Cargo metadata coordinate")
        stem = f"{name}-{version}"
        expected = checksums.get((name, version))
        candidates = sorted((cache / "registry/cache").glob(f"*/{stem}.crate"))
        if len(candidates) != 1 or candidates[0].is_symlink() or digest(candidates[0]) != expected:
            raise ValueError(f"unverified Cargo registry archive: {name}")
        root = Path(package["manifest_path"]).parent
        if root.resolve() != root or root.name != stem or not root.is_relative_to(cache / "registry/src"):
            raise ValueError("unconfirmed Cargo package directory")
        files = set()
        with tarfile.open(candidates[0], mode="r|gz") as archive:
            for member in archive:
                path = PurePosixPath(member.name)
                if (not path.parts or path.parts[0] != stem or ".." in path.parts or
                        not (member.isdir() or member.isfile())):
                    raise ValueError("unexpected path or entry type in Cargo archive")
                relative = path.relative_to(stem).as_posix()
                if member.isdir():
                    continue
                actual = root / relative
                source_hash = hashlib.sha256()
                with archive.extractfile(member) as content:
                    for block in iter(lambda: content.read(65536), b""):
                        source_hash.update(block)
                if (relative in files or actual.resolve() != actual or not actual.is_file() or
                        source_hash.hexdigest() != digest(actual)):
                    raise ValueError(f"Cargo expanded source differs: {name}")
                files.add(relative)
        paths = {path.relative_to(root).as_posix() for path in root.rglob("*")
                 if path.is_file() or path.is_symlink()}
        if not files or paths - {".cargo-ok"} != files:
            raise ValueError(f"unexpected files in Cargo expanded source: {name}")
        records.append({"package": name, "version": version, "sha256": expected, "files": len(files)})
    return records


def check_cargo_config(source, cache, environment):
    """Enforce the complete configuration search path of the project Cargo commands."""
    pinned = source / RUST_CONFIG
    pin = PINS["rust"]["inputs"][RUST_CONFIG]
    if (pinned.parent.is_symlink() or pinned.is_symlink() or not pinned.is_file()
            or pinned.stat().st_size != pin["size"] or digest(pinned) != pin["sha256"]
            or pinned.resolve() != pinned.absolute()):
        raise ValueError("Cargo configuration differs from the pinned upstream input")

    locations = [(source / ".cargo", ("config",))]
    locations.extend((parent / ".cargo", ("config", "config.toml")) for parent in source.parents)
    locations.append((cache, ("config", "config.toml")))
    for path, names in locations:
        if path.is_symlink() or (path.exists() and (not path.is_dir() or path.resolve() != path.absolute())):
            raise ValueError("unexpected Cargo configuration directory")
        if any((path / name).exists() or (path / name).is_symlink() for name in names):
            raise ValueError("unexpected Cargo configuration override")

    # Our subprocess environments are explicit allowlists. Reject any added configuration variables.
    managed = {"CARGO_HOME": str(cache), "CARGO_TARGET_DIR": str(source.parent / "target"),
               "CARGO_NET_OFFLINE": environment.get("CARGO_NET_OFFLINE"),
               "RUSTUP_AUTO_INSTALL": "0"}
    for key, value in environment.items():
        name = key.upper()
        if name.startswith(("CARGO", "RUST")) and (name not in managed or value != managed[name]
                or name == "CARGO_NET_OFFLINE" and value not in ("true", "false")):
            raise ValueError("unexpected Cargo environment override")


def stage_fixed_rust_manifest(source, output):
    pinned_inputs = source_inputs("rust", source)
    manifest = source / "Cargo.toml"
    original = manifest.read_bytes()
    marker = b'rev = "295a85e"'
    if original.count(marker) != 1:
        raise ValueError("upstream Rust manifest cannot receive the exact A/B revision")
    raw = original.replace(marker, b'rev = "ecaa963"')
    if hashlib.sha256(raw).hexdigest() != RUST_AB_FIXED_MANIFEST_SHA:
        raise ValueError("effective Rust A/B manifest does not match the reviewed bytes")
    manifest.write_bytes(raw)
    (output / "effective-Cargo.toml").write_bytes(raw)
    return {**pinned_inputs, "Cargo.toml": {**pinned_inputs["Cargo.toml"], "sha256": RUST_AB_FIXED_MANIFEST_SHA}}


def build_rust(source, cache, output, environment, ipstack, lock, *, rust_ab_fixed=False):
    ipstack_source = RUST_AB_FIXED_SOURCE if rust_ab_fixed else IPSTACK_SOURCE
    pins = stage_fixed_rust_manifest(source, output) if rust_ab_fixed else None
    check_cargo_config(source, cache, environment)
    environment.update(CARGO_HOME=str(cache), CARGO_TARGET_DIR=str(source.parent / "target"),
                       CARGO_NET_OFFLINE="true")
    version = run(["rustc", "--version"], source, output, "toolchain", environment).split()
    if version[:2] != ["rustc", PINS["rust"]["version"]]:
        raise ValueError("expected the pinned Rust version")
    target = "x86_64-unknown-linux-gnu"
    run(["cargo", "--version"], source, output, "cargo-version", environment)
    graph = run(["cargo", "metadata", "--frozen", "--format-version", "1", "--filter-platform", target,
                 "--no-default-features"], source, output, "package-graph", environment)
    check_ipstack_sources(graph, ipstack, ipstack_source=ipstack_source)
    registry = check_registry_sources(graph, lock, cache, ipstack_source=ipstack_source)
    check_cargo_config(source, cache, environment)
    run(["cargo", "build", "--frozen", "--target", target, "--bin", "tun2proxy-bin", "--no-default-features"],
        source, output, "build", environment)
    check_ipstack_sources(graph, ipstack, ipstack_source=ipstack_source)
    if check_registry_sources(graph, lock, cache, ipstack_source=ipstack_source) != registry:
        raise ValueError("Cargo registry evidence changed during build")
    save(output / "registry-sources.json", registry)
    licenses = [
        {"package": item["name"], "version": item["version"], "source": item["source"],
         "declared": item["license"],
         "notices": dependency_notices(Path(item["manifest_path"]).parent, item["license_file"])}
        for item in json.loads(graph)["packages"]
    ]
    save(output / "dependency-licenses.json", {"scope": "target metadata", "audit": "pending", "packages": licenses})
    check_cargo_config(source, cache, environment)
    source_inputs("rust", source, pins=pins)
    (output / RUST_CONFIG).parent.mkdir()
    shutil.copyfile(source / RUST_CONFIG, output / RUST_CONFIG)
    return source.parent / "target" / target / "debug/tun2proxy-bin"


def build_records(directory, candidate, *, go_stop_variant=False):
    variant_files = (GO_STOP_RECORD,) if go_stop_variant else ()
    names = ("offline-network.json", *BUILD_FILES[candidate], *variant_files, *(f"{label}.{suffix}" for label in BUILD_COMMANDS[candidate]
                                        for suffix in ("command.json", "stdout", "stderr")))
    records = {}
    for name in names:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing primary build evidence: {name}")
        records[name] = {"size": path.stat().st_size, "sha256": digest(path)}
    return records


def unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in offline namespace evidence")
    return result


def verify_build_records(directory, candidate, status, *, require_go_stop=False, rust_ab=None):
    if rust_ab is not None and (candidate != "rust" or rust_ab not in RUST_AB):
        raise ValueError("unexpected A/B build scope")
    ipstack_source = RUST_AB_FIXED_SOURCE if rust_ab == "B" else IPSTACK_SOURCE
    variant = status.get("goVariant")
    if (variant is not None and (candidate != "go" or variant != GO_STOP_VARIANT)
            or require_go_stop and variant != GO_STOP_VARIANT):
        raise ValueError("Go build does not use the approved Stop variant")
    applied = variant == GO_STOP_VARIANT
    if status.get("records") != build_records(directory, candidate, go_stop_variant=applied):
        raise ValueError("primary build evidence differs from recorded hashes")
    if applied and json.loads((directory / GO_STOP_RECORD).read_bytes(), object_pairs_hook=unique_json_object) != go_stop_record():
        raise ValueError("Go Stop build provenance differs from the approved overlay")
    for label, prefix in BUILD_COMMANDS[candidate].items():
        command = json.loads((directory / f"{label}.command.json").read_bytes())
        if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
            raise ValueError("invalid primary build command")
        if candidate == "go" and label in {"build", "binary-modules"}:
            tail = command[len(prefix):]
            expected_length = 2 if label == "build" else 1
            if (command[:len(prefix)] != prefix or len(tail) != expected_length
                    or Path(tail[0]).name != status["binary"] or (label == "build" and tail[1] != ".")):
                raise ValueError("Go build log does not target the retained binary")
        elif command != prefix:
            raise ValueError("primary build command differs from the offline contract")

    def read(name):
        return (directory / name).read_text(encoding="utf-8")

    network = json.loads(read("offline-network.json"), object_pairs_hook=unique_json_object)
    if network != OFFLINE_NETWORK or network["namespaceDiffersFromParent"] is not True:
        raise ValueError("invalid offline namespace evidence")
    licenses = json.loads(read("dependency-licenses.json"))
    if candidate == "go":
        source_inputs("go", directory)
        if read("toolchain.stdout").split() != ["go", "version", "go" + PINS["go"]["version"], "linux/amd64"]:
            raise ValueError("Go build toolchain differs from the pinned version")
        if any(read(f"{label}.stdout").strip() != "all modules verified"
               for label in ("module-verify", "module-verify-after")):
            raise ValueError("missing successful Go module verification")
        sums = go_sums(read("go.sum"))
        modules = go_build_packages(read("build-packages.stdout"), sums)
        linked = linked_go_modules(sums, read("binary-modules.stdout"))
        if not set(linked).issubset(modules):
            raise ValueError("Go binary links a module absent from the target package list")
        inventoried = [(row["module"], row["version"]) for row in licenses["packages"]]
        expected = linked
        scope = "linked dependencies"
    else:
        cfg = directory / RUST_CONFIG
        pin = PINS["rust"]["inputs"][RUST_CONFIG]
        if cfg.parent.is_symlink() or cfg.resolve() != cfg.absolute() or (
                cfg.stat().st_size, digest(cfg)) != (pin["size"], pin["sha256"]):
            raise ValueError("Rust build evidence differs from the pinned Cargo configuration")
        version = PINS["rust"]["version"]
        if (read("toolchain.stdout").split()[:2] != ["rustc", version]
                or read("cargo-version.stdout").split()[:2] != ["cargo", version]):
            raise ValueError("Rust build toolchain differs from the pinned version")
        lock = locked_rust_graph(directory / "Cargo.lock", status.get("lockSha256"), ipstack_source=ipstack_source)
        graph = json.loads(read("package-graph.stdout"), object_pairs_hook=unique_json_object)
        packages = graph["packages"]
        if rust_ab is not None:
            package_ids = {row["id"] for row in packages}
            nodes = graph["resolve"]["nodes"]
            root_ids = [row["id"] for row in packages if row["name"] == "tun2proxy" and row["source"] is None]
            if (len(package_ids) != len(packages) or root_ids != [graph["resolve"]["root"]]
                    or {node["id"] for node in nodes} != package_ids or len(nodes) != len(package_ids)
                    or any(set(node["dependencies"]) != {dep["pkg"] for dep in node["deps"]}
                           or not set(node["dependencies"]).issubset(package_ids) for node in nodes)):
                raise ValueError("Rust A/B resolved graph is incomplete or contradictory")
        inventoried = [(row["package"], row["version"], row["source"]) for row in licenses["packages"]]
        expected = [(row["name"], row["version"], row["source"]) for row in packages]
        locked = {(row["name"], row["version"], row.get("source")): row.get("checksum") for row in lock["package"]}
        if (not set(expected).issubset(locked) or len(set(expected)) != len(expected)
                or [name for name, _, source in expected if source is None] != ["tun2proxy"]
                or [name for name, _, source in expected if source == ipstack_source] != ["ipstack"]):
            raise ValueError("Rust graph differs from Cargo.lock")
        registry = json.loads(read("registry-sources.json"))
        if ({(row["package"], row["version"], REGISTRY): row["sha256"] for row in registry}
                != {key: locked[key] for key in expected if key[2] == REGISTRY}
                or len(registry) != sum(key[2] == REGISTRY for key in expected)
                or any(type(row["files"]) is not int or row["files"] < 1 for row in registry)):
            raise ValueError("Rust registry evidence differs from Cargo.lock and target graph")
        scope = "target metadata"
    if (licenses.get("scope") != scope or licenses.get("audit") != "pending" or inventoried != expected
            or any(not isinstance(row["notices"], dict) or any(
                   not HEX_SHA.fullmatch(value) for value in row["notices"].values())
                   for row in licenses["packages"])):
        raise ValueError("missing or inconsistent dependency license inventory")


def net_identity():
    info = Path("/proc/self/ns/net").stat()
    return f"{info.st_dev}:{info.st_ino}"


def offline_worker(parent_network):
    return (net_identity() != parent_network
            and {name for _, name in socket.if_nameindex()} == {"lo"})


def isolated_build(arguments):
    unshare = shutil.which("unshare")
    if not unshare:
        raise ValueError("offline build requires unshare")
    return subprocess.run([unshare, "--user", "--map-current-user", "--net", "--pid", "--fork", "--kill-child", "--",
                           sys.executable, "-B", __file__, *arguments, "--parent-net", net_identity()],
                          timeout=1180, check=False).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", choices=("go", "rust"))
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--inputs-only", action="store_true")
    actions.add_argument("--build-cache", type=Path)
    parser.add_argument("--ipstack-checkout", type=Path)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--lock-sha256")
    parser.add_argument("--lab-driver", action="store_true")
    parser.add_argument("--go-stop-variant", action="store_true")
    parser.add_argument("--rust-ab-fixed", action="store_true", help="build the separately reviewed ipstack revision B")
    parser.add_argument("--parent-net", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.go_stop_variant and (args.candidate != "go" or not args.build_cache):
        parser.error("--go-stop-variant requires an offline Go build")
    if args.lab_driver and (args.candidate != "rust" or args.inputs_only):
        parser.error("--lab-driver requires an offline Rust build")
    if args.rust_ab_fixed and (not args.lab_driver or not args.build_cache or not args.ipstack_checkout
                                 or not args.lock or args.lock_sha256 != RUST_AB["B"][0]):
        parser.error("--rust-ab-fixed requires an offline Rust lab build with the approved B lock and ipstack checkout")
    if args.build_cache and not args.parent_net:
        if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
            parser.error("offline build requires an ordinary Linux amd64 parent")
        try:
            return isolated_build(sys.argv[1:])
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"offline build: {type(error).__name__}", file=sys.stderr)
            return 1
    candidate = args.candidate
    output = args.output.resolve()
    output.mkdir()
    status = {"candidate": candidate, "outcome": "preparation_error", "problem": None}
    try:
        with tempfile.TemporaryDirectory(prefix="adpi-candidate-") as temporary:
            workspace = Path(temporary)
            source = workspace / "source"
            stage_checkout(candidate, args.checkout.resolve(), source, output)
            if candidate == "rust" and args.ipstack_checkout:
                stage_checkout("ipstack", args.ipstack_checkout.resolve(), workspace / "ipstack", output,
                               rust_ab_fixed=args.rust_ab_fixed)
            if args.inputs_only:
                status["outcome"] = "inputs_verified"
            else:
                if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
                    raise ValueError("offline build requires an ordinary Linux amd64 parent")
                if not offline_worker(args.parent_net):
                    raise ValueError("offline build has no independent loopback-only namespace")
                save(output / "offline-network.json", OFFLINE_NETWORK)
                cache = args.build_cache.resolve(strict=True)
                if not cache.is_dir():
                    raise ValueError("expected an already prepared dependency cache")
                private_home = workspace / "home"
                private_home.mkdir()
                # PATH may contain the operator's already prepared toolchains.
                environment = {"HOME": str(private_home), "PATH": os.environ.get("PATH", os.defpath),
                               "RUSTUP_AUTO_INSTALL": "0",
                               "LANG": "C", "TZ": "UTC"}
                if candidate == "rust":
                    if not args.ipstack_checkout or not args.lock:
                        raise ValueError("Rust build requires the pinned ipstack checkout and audited Cargo.lock")
                    ipstack_source = RUST_AB_FIXED_SOURCE if args.rust_ab_fixed else IPSTACK_SOURCE
                    lock = locked_rust_graph(args.lock, args.lock_sha256, ipstack_source=ipstack_source)
                    shutil.copyfile(args.lock, source / "Cargo.lock")
                    if digest(source / "Cargo.lock") != args.lock_sha256:
                        raise ValueError("Cargo.lock changed while preparing the build")
                    if args.lab_driver:
                        lab_driver = Path(__file__).with_name("tun2proxy-fixture.rs")
                        target = source / "src/bin/main.rs"
                        shutil.copyfile(lab_driver, target)
                        status["labDriverSha256"] = digest(target)
                    binary = build_rust(source, cache, output, environment, workspace / "ipstack", lock,
                                        rust_ab_fixed=args.rust_ab_fixed)
                    locked_rust_graph(source / "Cargo.lock", args.lock_sha256, ipstack_source=ipstack_source)
                    if args.rust_ab_fixed:
                        manifest = output / "effective-Cargo.toml"
                        status["effectiveManifest"] = {"size": manifest.stat().st_size, "sha256": digest(manifest)}
                    shutil.copyfile(source / "Cargo.lock", output / "Cargo.lock")
                    status["lockSha256"] = args.lock_sha256
                else:
                    if args.go_stop_variant:
                        apply_go_stop_variant(source, output, environment)
                    binary = build_go(source, cache, output, environment, status=status)
                    if args.go_stop_variant:
                        verify_go_stop_sources(source)
                        status["goVariant"] = GO_STOP_VARIANT
                    for manifest in PINS["go"]["inputs"]:
                        shutil.copyfile(source / manifest, output / manifest)
                retained = output / binary.name
                shutil.copyfile(binary, retained)
                retained.chmod(0o700)
                status.update(outcome="built", binary=binary.name, binarySha256=digest(output / binary.name),
                              binarySize=binary.stat().st_size,
                              records=build_records(output, candidate, go_stop_variant=args.go_stop_variant))
                verify_build_records(output, candidate, status, require_go_stop=args.go_stop_variant,
                                     rust_ab="B" if args.rust_ab_fixed else None)
    except (OSError, ValueError, KeyError, TypeError, EOFError, tarfile.TarError, subprocess.SubprocessError) as error:
        status["problem"] = str(error) if type(error) is ValueError else type(error).__name__
    save(output / "status.json", status)
    return int(status["problem"] is not None)


if __name__ == "__main__":
    sys.exit(main())
