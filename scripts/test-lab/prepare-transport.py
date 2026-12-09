"""Prepare pinned transport dependencies and verify builds with an isolated network namespace."""

import argparse
import hashlib
import stat
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

import transport_upstream as upstream


ARCHIVES = {
    "go1.27.1.linux-amd64.tar.gz": (
        "https://go.dev/dl/", 70553950, "63d339f0da5ab53635a56f2490a7984dfe12dfcff22ad749f63edaf590168445"),
    "rustc-1.90.0-x86_64-unknown-linux-gnu.tar.xz": (
        "https://static.rust-lang.org/dist/2025-09-18/", 82519204,
        "48c2a42de9e92fcae8c24568f5fe40d5734696a6f80e83cc6d46eef1a78f13c9"),
    "cargo-1.90.0-x86_64-unknown-linux-gnu.tar.xz": (
        "https://static.rust-lang.org/dist/2025-09-18/", 10679724,
        "9853db03d68578a30972e2755c89c66aec035fec641cf8f3a7117c81eec2578d"),
    "rust-std-1.90.0-x86_64-unknown-linux-gnu.tar.xz": (
        "https://static.rust-lang.org/dist/2025-09-18/", 29115852,
        "663f4ab7945b392d5e5294dec1b050a66820a20e86f084ec37eeb0f2f7ff5569"),
}
TOOLS = {"go": ("go",), "rust": ("rustc", "cargo")}
CACHE = {"go": "go-mod", "rust": "cargo"}


def archives_for(candidate):
    return [name for name in ARCHIVES if name.startswith("go") == (candidate == "go")]


def verify_archive(path):
    _, size, digest = ARCHIVES[path.name]
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size or upstream.digest(path) != digest:
        raise ValueError(f"missing or damaged pinned archive: {path.name}")


def download(path):
    if path.exists() or path.is_symlink():
        verify_archive(path)
        return
    origin, expected, _ = ARCHIVES[path.name]
    with tempfile.TemporaryDirectory(prefix="download-", dir=path.parent) as name:
        staged = Path(name) / path.name
        with urllib.request.urlopen(origin + path.name, timeout=30) as response, staged.open("xb") as file:
            from urllib.parse import urlparse
            final = urlparse(response.geturl())
            if final.scheme != "https" or final.hostname not in {"go.dev", "dl.google.com", "static.rust-lang.org"}:
                raise ValueError("toolchain download left approved release hosts")
            for block in iter(lambda: response.read(1024 * 1024), b""):
                file.write(block)
                if file.tell() > expected:
                    raise ValueError("oversized toolchain archive")
        verify_archive(staged)
        os.link(staged, path)


def inspect(root, candidate):
    archive_facts = {}
    for name in archives_for(candidate):
        path = root / "downloads" / name
        try:
            verify_archive(path)
        except (OSError, ValueError):
            archive_facts[name] = "damaged" if path.exists() or path.is_symlink() else "missing"
        else:
            archive_facts[name] = "verified"
    return {"archives": archive_facts,
            "cacheDirectoryPresent": (root / CACHE[candidate]).is_dir(),
            "toolchainDirectoryPresent": (root / "tools" / candidate).is_dir()}


def binary_receipt(prefix, candidate):
    files = {}
    for name in TOOLS[candidate]:
        path = prefix / "bin" / name
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"missing prepared executable: {name}")
        files[name] = upstream.digest(path)
    return files


def installed_tree(prefix):
    fingerprint = hashlib.sha256()
    for path in [prefix, *sorted(prefix.rglob("*"))]:
        relative = path.relative_to(prefix).as_posix()
        if relative == "toolchain-receipt.json":
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            facts = ["link", os.readlink(path)]
        elif stat.S_ISREG(mode):
            facts = ["file", mode & 0o777, upstream.digest(path)]
        elif stat.S_ISDIR(mode):
            facts = ["directory", mode & 0o777]
        else:
            raise ValueError("unsupported installed toolchain file")
        fingerprint.update((json.dumps([relative, facts], ensure_ascii=True) + "\n").encode())
    return fingerprint.hexdigest()


def tools(root, candidate, evidence, *, fetch):
    downloads = root / "downloads"
    if fetch:
        downloads.mkdir(exist_ok=True)
    names = archives_for(candidate)
    for name in names:
        if fetch:
            download(downloads / name)
        else:
            verify_archive(downloads / name)
    tool_dir = root / "tools"
    tool_dir.mkdir(exist_ok=True)
    prefix = tool_dir / candidate
    # Recreate the reference from the pinned archives, not from mutable local receipt data.
    with tempfile.TemporaryDirectory(prefix="extract-", dir=root) as work:
        scratch = Path(work)
        staged = scratch / candidate
        for name in names:
            with tarfile.open(downloads / name) as archive:
                archive.extractall(scratch, filter="data")
            if candidate == "rust":
                package = scratch / name.removesuffix(".tar.xz")
                subprocess.run([str(package / "install.sh"), f"--prefix={staged}", "--disable-ldconfig"],
                               stdout=evidence, stderr=subprocess.STDOUT, check=True, timeout=180)
        if candidate == "rust":
            installer = staged / "lib/rustlib"
            log = installer / "install.log"
            if log.is_file():
                evidence.write(log.read_bytes())
                log.unlink()
            for manifest in installer.glob("manifest-*"):
                original = manifest.read_bytes()
                manifest.write_bytes(original.replace(os.fsencode(str(staged) + "/"),
                                                       os.fsencode(str(prefix) + "/")))
        expected = {"archives": {name: ARCHIVES[name][2] for name in names},
                    "executables": binary_receipt(staged, candidate), "treeSha256": installed_tree(staged)}
        if not prefix.exists():
            upstream.save(staged / "toolchain-receipt.json", expected)
            staged.rename(prefix)
        receipt_path = prefix / "toolchain-receipt.json"
        if prefix.is_symlink() or receipt_path.is_symlink() or not receipt_path.is_file():
            raise ValueError("missing ordinary installed toolchain or receipt")
        receipt = json.loads(receipt_path.read_bytes())
        if receipt != expected or installed_tree(prefix) != expected["treeSha256"]:
            raise ValueError("installed toolchain differs from the verified archives")
    return prefix / "bin"


def prepare(args, output, *, fetch_tools):
    root, candidate = args.root, args.candidate
    home = output / "home"
    home.mkdir()
    if args.offline_cache:
        path = root / "tools/go/bin"
    else:
        with (output / "toolchain.log").open("xb") as log:
            path = tools(root, candidate, log, fetch=fetch_tools)
    env = {"HOME": str(home), "PATH": str(path) + os.pathsep + os.defpath,
           "LANG": "C", "TZ": "UTC", "GOTOOLCHAIN": "local", "RUSTUP_AUTO_INSTALL": "0"}
    cache = root / CACHE[candidate]
    if args.offline_cache and not cache.is_dir():
        raise ValueError("expected the existing Go module cache")
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="prepare-", dir=root) as work:
        source = Path(work) / "source"
        upstream.stage_checkout(candidate, args.checkout, source, output)
        if candidate == "go":
            env.update(GOENV="off", GOWORK="off", GOOS="linux", GOARCH="amd64", CGO_ENABLED="0",
                       GOPROXY="off" if args.offline_cache else "https://proxy.golang.org",
                       GOSUMDB="off" if args.offline_cache else "sum.golang.org",
                       GONOPROXY="none", GOVCS="*:off", GOMODCACHE=str(cache),
                       GOCACHE=str(Path(work) / "build-cache"))
            go = path / "go"
            if go.is_symlink() or not go.is_file():
                raise ValueError("expected the prepared Go executable")
            version = upstream.run(["go", "version"], source, output, "toolchain", env).split()
            if version != ["go", "version", "go" + upstream.PINS["go"]["version"], "linux/amd64"]:
                raise ValueError("expected the pinned Go version")
            upstream.go_target_inputs(source, cache, output, env)
            return "target_cache_verified" if args.offline_cache else "cache_prepared"
        upstream.stage_checkout("ipstack", args.ipstack, Path(work) / "audited-ipstack", output)
        env.update(CARGO_HOME=str(cache), CARGO_NET_OFFLINE="false")
        upstream.check_cargo_config(source, cache, env)
        lock = source / "Cargo.lock"
        if args.lock is None:
            upstream.run(["cargo", "generate-lockfile"], source, output, "generate-lock", env)
            upstream.check_cargo_config(source, cache, env)
            upstream.source_inputs("rust", source)
            digest = upstream.digest(lock)
            graph = upstream.locked_rust_graph(lock, digest)
            shutil.copyfile(lock, output / "Cargo.lock.proposed")
            upstream.save(output / "lock-proposal.json", {"sha256": digest, "size": lock.stat().st_size,
                          "packageCount": len(graph["package"]), "rustCommit": upstream.PINS["rust"]["revision"],
                          "ipstackCommit": upstream.PINS["ipstack"]["revision"], "approved": False})
            return "lock_proposed"
        upstream.locked_rust_graph(args.lock, args.lock_sha256)
        shutil.copyfile(args.lock, lock)
        upstream.run(["cargo", "fetch", "--locked"], source, output, "fetch", env)
        upstream.check_cargo_config(source, cache, env)
        upstream.source_inputs("rust", source)
        upstream.locked_rust_graph(lock, args.lock_sha256)
        return "cache_prepared"


def verify(args, output):
    root, candidate = args.root, args.candidate
    facts = inspect(root, candidate)
    if set(facts["archives"].values()) != {"verified"} or not facts["cacheDirectoryPresent"]:
        raise ValueError("toolchain archives or dependency cache incomplete")
    with (output / "toolchain.log").open("xb") as log:
        path = tools(root, candidate, log, fetch=False)
    command = [sys.executable, "-B", upstream.__file__, candidate,
               "--checkout", str(args.checkout), "--build-cache", str(root / CACHE[candidate]),
               "--output", str(output / "offline-build")]
    if candidate == "rust":
        upstream.locked_rust_graph(args.lock, args.lock_sha256)
        command.extend(["--lock", str(args.lock), "--lock-sha256", args.lock_sha256,
                        "--ipstack-checkout", str(args.ipstack), "--lab-driver"])
    env = {"PATH": str(path) + os.pathsep + os.environ.get("PATH", os.defpath),
           "RUSTUP_AUTO_INSTALL": "0", "GOTOOLCHAIN": "local", "LANG": "C"}
    upstream.run(command, root, output, "offline-verification", env, timeout=1200)
    return "build_verified"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("probe", "archives", "toolchain", "graph", "prepare", "verify"))
    parser.add_argument("candidate", choices=TOOLS)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--ipstack", type=Path)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--lock-sha256")
    parser.add_argument("--offline-cache", action="store_true",
                        help="check the prepared Go cache without fetching or unpacking")
    parser.add_argument("--allow-downloads", action="store_true")
    parser.add_argument("--allow-rust-installer", action="store_true",
                        help="allow executing the pinned Rust install.sh to reconstruct the toolchain reference")
    args = parser.parse_args()
    args.root = args.root.resolve()
    if args.mode == "probe":
        print(json.dumps(inspect(args.root, args.candidate), indent=2))
        return 0
    if args.offline_cache and (args.mode, args.candidate) != ("graph", "go"):
        parser.error("--offline-cache requires graph go")
    if args.allow_downloads != (args.mode in {"archives", "graph", "prepare"} and not args.offline_cache):
        parser.error("archives, prepare and online graph require --allow-downloads; omit it for offline modes")
    runs_installer = args.candidate == "rust" and args.mode in {"toolchain", "graph", "prepare", "verify"}
    if args.allow_rust_installer != runs_installer:
        parser.error("Rust toolchain, graph, prepare and verify require --allow-rust-installer; other paths must omit it")
    if not args.output:
        parser.error("a new --output is required")
    if args.mode in {"graph", "prepare", "verify"} and (
            not args.checkout or (args.candidate == "rust" and not args.ipstack)):
        parser.error("the source checkout and the Rust --ipstack are required")
    if bool(args.lock) != bool(args.lock_sha256) or (args.mode == "verify" and args.candidate == "rust" and not args.lock):
        parser.error("a separately approved Rust lock requires --lock and --lock-sha256")
    if args.mode != "archives" and (
            platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0):
        parser.error("toolchain, graph, prepare and verify require an ordinary Linux amd64 user")
    for field in ("output", "checkout", "ipstack", "lock"):
        path = getattr(args, field)
        if path is not None:
            setattr(args, field, path.resolve())
    if args.root.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("keep dependencies outside the project source tree")
    if args.mode in {"archives", "prepare"}:
        args.root.mkdir(parents=True, exist_ok=True)
    args.output.mkdir()
    try:
        if args.mode == "archives":
            downloads = args.root / "downloads"
            downloads.mkdir(exist_ok=True)
            for name in archives_for(args.candidate):
                download(downloads / name)
            upstream.save(args.output / "archives.json", inspect(args.root, args.candidate))
            result = "archives_verified"
        elif args.mode == "toolchain":
            with (args.output / "toolchain.log").open("xb") as log:
                tools(args.root, args.candidate, log, fetch=False)
            result = "toolchain_prepared"
        elif args.mode == "verify":
            result = verify(args, args.output)
        else:
            result = prepare(args, args.output, fetch_tools=args.mode == "prepare")
    except (OSError, KeyError, TypeError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        upstream.save(args.output / "status.json", {"outcome": "failed", "errorType": type(error).__name__})
        print(str(error) if type(error) is ValueError else type(error).__name__, file=sys.stderr)
        return 1
    upstream.save(args.output / "status.json", {"outcome": result})
    return 0


if __name__ == "__main__":
    sys.exit(main())
