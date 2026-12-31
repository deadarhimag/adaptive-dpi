import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import sys
import tempfile
from io import BytesIO
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("transport_upstream", SCRIPTS / "test-lab/transport_upstream.py")
upstream = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(upstream)
from build_observation import read_published


class TransportUpstreamTests(unittest.TestCase):
    def test_toolchain_preflight_rejects_missing_partial_and_same_size_corruption(self):
        path = SCRIPTS / "test-lab/prepare-transport.py"
        spec = importlib.util.spec_from_file_location("prepare_transport", path)
        prepare = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(path.parent), *sys.path]):
            spec.loader.exec_module(prepare)
        archives = {name: ("https://example.test/", 4, hashlib.sha256(b"test").hexdigest())
                    for name in prepare.archives_for("rust")}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "new"
            self.assertFalse(root.exists())
            with patch.dict(prepare.ARCHIVES, archives):
                self.assertEqual(set(prepare.inspect(root, "rust")["archives"].values()), {"missing"})
                self.assertFalse(root.exists())
                downloads = root / "downloads"
                downloads.mkdir(parents=True)
                first, second, _ = archives
                (downloads / first).write_bytes(b"test")
                (downloads / second).write_bytes(b"oops")
                states = prepare.inspect(root, "rust")["archives"]
                self.assertEqual(list(states.values()), ["verified", "damaged", "missing"])
                with self.assertRaisesRegex(ValueError, "damaged pinned archive"):
                    prepare.download(downloads / second)
                self.assertEqual((downloads / second).read_bytes(), b"oops")

    def test_reused_installation_must_match_fresh_pinned_archive(self):
        path = SCRIPTS / "test-lab/prepare-transport.py"
        spec = importlib.util.spec_from_file_location("prepare_transport", path)
        prepare = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(path.parent), *sys.path]):
            spec.loader.exec_module(prepare)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "downloads"
            downloads.mkdir()
            archive = downloads / prepare.archives_for("go")[0]
            contents = {"bin/go": b"synthetic executable", "pkg/fixture.a": b"synthetic library",
                        "src/example.txt": b"auxiliary source"}
            with tarfile.open(archive, "w:gz") as tar:
                for name, data in contents.items():
                    info = tarfile.TarInfo(f"go/{name}")
                    info.size, info.mode = len(data), 0o755 if name.startswith("bin/") else 0o644
                    tar.addfile(info, io.BytesIO(data))
            pin = ("https://example.test/", archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())
            with patch.dict(prepare.ARCHIVES, {archive.name: pin}), (root / "log").open("xb") as evidence:
                prefix = prepare.tools(root, "go", evidence, fetch=False).parent
                receipt = prefix / "toolchain-receipt.json"
                self.assertEqual(prepare.tools(root, "go", evidence, fetch=False).parent, prefix)
                for name in (*contents, receipt.name):
                    with self.subTest(name=name):
                        file = prefix / name
                        original = file.read_bytes()
                        file.write_bytes(b"{}" if name == receipt.name else b"!" * len(original))
                        with self.assertRaisesRegex(ValueError, "differs from"):
                            prepare.tools(root, "go", evidence, fetch=False)
                        file.write_bytes(original)
                missing = prefix / "pkg/fixture.a"
                saved = missing.read_bytes()
                mode = missing.stat().st_mode
                missing.unlink()
                with self.assertRaisesRegex(ValueError, "differs from"):
                    prepare.tools(root, "go", evidence, fetch=False)
                missing.write_bytes(saved)
                missing.chmod(mode)
                self.assertEqual(prepare.tools(root, "go", evidence, fetch=False).parent, prefix)

    def test_candidate_offline_worker_requires_separate_loopback_only_namespace(self):
        with patch.object(upstream, "net_identity", return_value="worker"):
            with patch.object(upstream.socket, "if_nameindex", return_value=[(1, "lo")]):
                self.assertFalse(upstream.offline_worker("worker"))
                self.assertTrue(upstream.offline_worker("parent"))
            with patch.object(upstream.socket, "if_nameindex", return_value=[(1, "lo"), (2, "foreign")]):
                self.assertFalse(upstream.offline_worker("parent"))

    def test_pinned_manifest_rejects_equal_length_substitution(self):
        original = b"manifest A"
        pin = {"size": len(original), "sha256": hashlib.sha256(original).hexdigest()}
        with tempfile.TemporaryDirectory() as directory, patch.dict(upstream.PINS, {"fixture": {"inputs": {"mod": pin}}}):
            root = Path(directory)
            (root / "mod").write_bytes(original)
            self.assertEqual(upstream.source_inputs("fixture", root), {"mod": pin})
            (root / "mod").write_bytes(b"manifest B")
            with self.assertRaisesRegex(ValueError, "pinned input"):
                upstream.source_inputs("fixture", root)

    def test_rust_lock_requires_trusted_digest_full_ipstack_and_registry_checksums(self):
        source = upstream.IPSTACK_SOURCE
        lock = f"""version = 4
[[package]]
name = "tun2proxy"
version = "0.8.7"
[[package]]
name = "ipstack"
version = "0.1.0"
source = "{source}"
[[package]]
name = "some-crate"
version = "1.0.0"
source = "{upstream.REGISTRY}"
checksum = "{'a' * 64}"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Cargo.lock"
            path.write_bytes(lock.encode())
            verified = upstream.digest(path)
            self.assertEqual(len(upstream.locked_rust_graph(path, verified)["package"]), 3)
            for altered in (lock.replace(source, source[:-1]), lock.replace("a" * 64, "a" * 63)):
                path.write_bytes(altered.encode())
                with self.assertRaisesRegex(ValueError, "approved SHA"):
                    upstream.locked_rust_graph(path, verified)
                with self.assertRaisesRegex(ValueError, "unapproved Cargo source or missing registry checksum"):
                    upstream.locked_rust_graph(path, upstream.digest(path))

    def test_go_cache_identity_must_match_pinned_module_sum(self):
        sums = upstream.go_sums("example.org/Foo v1.2.3 h1:valid\n")
        graph = json.dumps({"Path": "example.org/Foo", "Version": "v1.2.3"})
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            ziphash = cache / "cache/download/example.org/!foo/@v/v1.2.3.ziphash"
            ziphash.parent.mkdir(parents=True)
            ziphash.write_text("h1:valid\n", encoding="ascii")
            upstream.go_graph_checksums(sums, graph, cache)
            ziphash.write_text("h1:wrong\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "differs"):
                upstream.go_graph_checksums(sums, graph, cache)
            with self.assertRaisesRegex(ValueError, "replaced"):
                upstream.go_graph_checksums(sums, json.dumps({"Main": True, "Replace": {}}), cache)
            ziphash.unlink()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                upstream.validate_ziphash(sums, cache, "example.org/Foo", "v1.2.3", required=True)
            module = upstream.PINS["go"]["gvisorModule"]
            modules_dir = cache / "cache/download/gvisor.dev/gvisor/@v"
            modules_dir.mkdir(parents=True)
            record = modules_dir / f"{module}.ziphash"
            record.write_text("h1:pinned", encoding="ascii")
            record.with_suffix(".zip").write_bytes(b"synthetic archive")
            (cache / f"gvisor.dev/gvisor@{module}").mkdir(parents=True)
            linked = f"\tdep\tgvisor.dev/gvisor\t{module}\th1:pinned"
            pinned = {("gvisor.dev/gvisor", module): "h1:pinned"}
            main = upstream.PINS["go"]["module"]
            linked = f"path\t{main}\nmod\t{main}\t(devel)\t\n" + linked
            upstream.linked_go_modules(pinned, linked, cache)
            for changed in (linked.replace("h1:pinned", "h1:wrong"), linked.replace(module, "v0.0.0")):
                with self.assertRaisesRegex(ValueError, "differs"):
                    upstream.linked_go_modules(pinned, changed, cache)
            with self.assertRaisesRegex(ValueError, "pinned gVisor"):
                upstream.linked_go_modules({("gvisor.dev/gvisor", "v0.0.0"): "h1:pinned"},
                                           linked.replace(module, "v0.0.0"))
            record.with_suffix(".zip").unlink()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                upstream.linked_go_modules(pinned, linked, cache)

    def test_go_build_replay_requires_unchanged_and_consistent_graph_and_logs(self):
        module = upstream.PINS["go"]["gvisorModule"]
        sums = f"gvisor.dev/gvisor {module} h1:pinned"
        pin = upstream.PINS["go"]
        manifests = {"go.mod": "module " + pin["module"], "go.sum": sums, "LICENSE": "fixture"}
        pins = {name: {"size": len(value), "sha256": hashlib.sha256(value.encode()).hexdigest()}
                for name, value in manifests.items()}
        with tempfile.TemporaryDirectory() as directory, patch.dict(pin, {"inputs": pins}):
            root = Path(directory)

            def write(leaf, text):
                (root / leaf).write_bytes(text.encode("utf-8"))

            for label, command in upstream.BUILD_COMMANDS["go"].items():
                tail = {"build": ["tun2socks", "."], "binary-modules": ["tun2socks"]}.get(label, [])
                upstream.save(root / f"{label}.command.json", command + tail)
                write(f"{label}.stdout", "")
                write(f"{label}.stderr", "")
            upstream.save(root / "go-source.json", {})
            upstream.save(root / "offline-network.json", {"namespaceDiffersFromParent": True, "interfaces": ["lo"]})
            for name, value in manifests.items():
                write(name, value)
            write("toolchain.stdout", f"go version go{pin['version']} linux/amd64")
            for label in ("module-verify", "module-verify-after"):
                write(f"{label}.stdout", "all modules verified")
            main = pin["module"]
            packages = (json.dumps({"ImportPath": main, "Module": {"Main": True, "Path": main}})
                        + json.dumps({"ImportPath": "gvisor.dev/gvisor/pkg/tcpip",
                                      "Module": {"Path": "gvisor.dev/gvisor", "Version": module}}))
            write("build-packages.stdout", packages)
            info = f"path\t{main}\nmod\t{main}\t(devel)\t\ndep\tgvisor.dev/gvisor\t{module}\th1:pinned"
            write("binary-modules.stdout", info)
            inventory = {"scope": "linked dependencies", "audit": "pending", "packages": [
                {"module": "gvisor.dev/gvisor", "version": module, "notices": {}}
            ]}
            upstream.save(root / "dependency-licenses.json", inventory)

            def status():
                return {"binary": "tun2socks", "records": upstream.build_records(root, "go")}

            verified = status()
            upstream.verify_build_records(root, "go", verified)
            with self.assertRaisesRegex(ValueError, "approved Stop variant"):
                upstream.verify_build_records(root, "go", verified, require_go_stop=True)
            record = upstream.go_stop_record()
            upstream.save(root / upstream.GO_STOP_RECORD, record)
            variant = {**verified, "goVariant": upstream.GO_STOP_VARIANT,
                       "records": upstream.build_records(root, "go", go_stop_variant=True)}
            upstream.verify_build_records(root, "go", variant, require_go_stop=True)
            upstream.save(root / upstream.GO_STOP_RECORD, {**record, "patches": record["patches"][:-1]})
            with self.assertRaisesRegex(ValueError, "recorded hashes"):
                upstream.verify_build_records(root, "go", variant, require_go_stop=True)
            resealed = {**variant, "records": upstream.build_records(root, "go", go_stop_variant=True)}
            with self.assertRaisesRegex(ValueError, "approved overlay"):
                upstream.verify_build_records(root, "go", resealed, require_go_stop=True)
            write("build.stderr", "different transcript")
            with self.assertRaisesRegex(ValueError, "recorded hashes"):
                upstream.verify_build_records(root, "go", verified)
            for name, content, message in (
                ("go.mod", manifests["go.mod"] + " replace something", "pinned input"),
                ("go.sum", sums + chr(10) + "example.test/extra v1.0.0 h1:new", "pinned input"),
                ("build-packages.stdout", packages.replace(module, "v0.0.0"), "pinned module checksums"),
                ("build-packages.stdout", packages.replace('"Version":', '"Replace": {}, "Version":'), "replaced"),
                ("binary-modules.stdout", info.replace("h1:pinned", "h1:wrong"), "differs"),
                ("binary-modules.stdout", info.replace(main, main.removesuffix("/v2")), "pinned main"),
                ("build-packages.stdout", packages.replace(main, main.removesuffix("/v2")), "main module"),
                ("build-packages.stdout", packages[packages.index("}{")+1:], "omit"),
                ("offline-network.json", '{"namespaceDiffersFromParent":false,"interfaces":["lo"]}', "namespace"),
                ("module-verify-after.stdout", "", "missing successful"),
            ):
                with self.subTest(name=name):
                    previous = (root / name).read_bytes()
                    write(name, content)
                    with self.assertRaisesRegex(ValueError, message):
                        upstream.verify_build_records(root, "go", status())
                    (root / name).write_bytes(previous)
            upstream.save(root / "dependency-licenses.json", {**inventory, "packages": []})
            with self.assertRaisesRegex(ValueError, "license inventory"):
                upstream.verify_build_records(root, "go", status())

    def test_go_verify_cannot_approve_go_sum_additions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "go.sum"
            path.write_bytes(b"pinned")
            pin = {"size": 6, "sha256": upstream.digest(path)}

            def verify(*_args, **_kwargs):
                path.write_bytes(b"pinned plus new records")
                return "all modules verified"

            with patch.dict(upstream.PINS["go"], {"inputs": {"go.sum": pin}}), \
                    patch.object(upstream, "run", side_effect=verify), self.assertRaisesRegex(ValueError, "go.sum"):
                upstream.verify_go_cache(root, root, {}, "module-verify")

            frozen = {"root": str(root), "sha256": "a" * 64, "checkpointIdentity": "b" * 64}
            valid = json.dumps(frozen)
            invalid_bindings = (
                None, "", "{", "[" * 2048, "null", "[]", "{}",
                json.dumps({**frozen, "extra": True}),
                json.dumps({**frozen, "root": 42}),
                json.dumps({**frozen, "root": "relative"}),
                json.dumps({**frozen, "root": str(root / ".." / "other")}),
                json.dumps({**frozen, "root": str(root) + "\0"}),
                json.dumps({**frozen, "sha256": "x" * 64}),
                json.dumps({**frozen, "checkpointIdentity": "b" * 63}),
                '{"root": "duplicate", ' + valid[1:],
            )
            for binding in invalid_bindings:
                self.assertIsNone(upstream.go_cache_observation(binding, str(root)))
            self.assertEqual(upstream.go_cache_observation(valid, str(root)), {
                "checkpointIdentity": "b" * 64, "cacheMatchesFrozen": True, "cacheRootSha256": "a" * 64,
            })
            self.assertEqual(upstream.go_cache_observation(valid, str(root / "other")), {
                "checkpointIdentity": "b" * 64, "cacheMatchesFrozen": False,
            })

            # Счётчик замеряется вокруг штатного subprocess.run, в том числе при timeout.
            for error in (None, upstream.subprocess.TimeoutExpired(["go", "mod", "verify"], 240),
                          upstream.subprocess.CalledProcessError(1, ["go", "mod", "verify"])):
                with self.subTest(error=type(error).__name__):
                    output = root / type(error).__name__
                    output.mkdir()
                    command = ["go", "mod", "verify"]
                    observation = {}
                    with patch.object(upstream, "monotonic_ns", side_effect=[100, 200]), \
                         patch.object(upstream.subprocess, "run", side_effect=error,
                                      return_value=upstream.subprocess.CompletedProcess(command, 0)) as invoke:
                        if error is None:
                            self.assertEqual(upstream.run(command, root, output, "module-verify", {},
                                                          observation=observation), "")
                        else:
                            with self.assertRaises(type(error)) as raised:
                                upstream.run(command, root, output, "module-verify", {},
                                             observation=observation)
                            self.assertIs(raised.exception, error)
                    self.assertEqual(observation, {
                        "startedNs": 100, "finishedNs": 200, "timeoutSeconds": 240,
                        "outcome": "exited" if error is None else type(error).__name__,
                        "timedOut": isinstance(error, upstream.subprocess.TimeoutExpired),
                        "exitCode": 0 if error is None else getattr(error, "returncode", None),
                    })

                    self.assertEqual(invoke.call_args.args, (command,))
                    self.assertEqual(invoke.call_args.kwargs["timeout"], 240)
                    self.assertTrue(invoke.call_args.kwargs["check"])
                    self.assertEqual(json.loads((output / "module-verify.command.json").read_bytes()), command)
                    self.assertEqual({file.name for file in output.iterdir()}, {
                        "module-verify.command.json", "module-verify.stdout", "module-verify.stderr",
                    })

            output = root / "package-list"
            output.mkdir()
            announced = output / "build-packages-announced.json"
            terminal = output / "build-packages-terminal.json"
            postprocess = output / "build-packages-postprocess.json"
            preparation_error = ValueError("synthetic package parsing failure")

            def completed_packages(command, **_kwargs):
                self.assertEqual(json.loads(announced.read_bytes()), {"announcedNs": 90, "timeoutSeconds": 240})
                self.assertFalse(terminal.exists())
                self.assertFalse(postprocess.exists())
                return upstream.subprocess.CompletedProcess(command, 0)

            with (patch.object(upstream, "source_inputs"), patch.object(upstream, "go_sums", return_value={}),
                  patch.object(upstream, "go_build_packages", side_effect=preparation_error),
                  patch.object(upstream.subprocess, "run", side_effect=completed_packages),
                  patch.object(upstream, "monotonic_ns", side_effect=[90, 100, 200, 300])):
                with self.assertRaises(ValueError) as raised:
                    upstream.go_target_inputs(root, root, output, {}, observation={})
                self.assertIs(raised.exception, preparation_error)

            self.assertEqual(json.loads(terminal.read_bytes()), {
                "startedNs": 100, "finishedNs": 200, "timeoutSeconds": 240,
                "outcome": "exited", "timedOut": False, "exitCode": 0,
            })
            self.assertEqual(json.loads(postprocess.read_bytes()), {"finishedNs": 300, "outcome": "ValueError"})

            failed_publication = root / "failed-publication"
            failed_publication.mkdir()
            fsync_failures = [[OSError("synthetic file sync failure")]]
            if upstream.os.name == "posix":
                fsync_failures.append([None, OSError("synthetic directory sync failure")])
            for failures in fsync_failures:
                with patch.object(upstream.os, "fsync", side_effect=failures):
                    upstream.publish(failed_publication / "receipt.json", {"outcome": "exited"})
                self.assertEqual(list(failed_publication.iterdir()), [])

            if upstream.os.name == "posix":
                receipt = failed_publication / "receipt.json"
                marker = receipt.with_name("receipt.json.published")
                with (patch.object(upstream.os, "fsync", side_effect=[None, OSError("directory sync failure")]),
                      patch.object(Path, "unlink", side_effect=OSError("cleanup unlink failure"))):
                    upstream.publish(receipt, {"outcome": "exited"})
                self.assertEqual(json.loads(receipt.read_bytes()), {"outcome": "exited"})
                self.assertFalse(marker.exists())
                self.assertIsNone(read_published(receipt))

                self.assertEqual(read_published(terminal), json.loads(terminal.read_bytes()))
                marker.write_bytes(b"partial")
                self.assertIsNone(read_published(receipt))
                marker.write_bytes(("0" * 64 + "\n").encode("ascii"))
                self.assertIsNone(read_published(receipt))

    def test_rust_config_allows_only_the_pinned_cargo_search_path(self):
        config_bytes = b'[registries.crates-io]' + bytes([10]) + b'protocol = "sparse"'
        pin = {"size": len(config_bytes), "sha256": hashlib.sha256(config_bytes).hexdigest()}
        with tempfile.TemporaryDirectory() as directory, patch.dict(upstream.PINS["rust"]["inputs"], {
            upstream.RUST_CONFIG: pin
        }):
            workspace = Path(directory).resolve()
            source = workspace / "source"
            cache = workspace / "cache"
            cfg = source / upstream.RUST_CONFIG
            cfg.parent.mkdir(parents=True)
            cache.mkdir()
            cfg.write_bytes(config_bytes)
            upstream.check_cargo_config(source, cache, {})
            for path, data in (
                (cfg, b'[registries.crates-io]' + bytes([10]) + b'protocol = "git"'),
                (cfg.parent / "config", b"[build]"),
                (workspace / ".cargo/config.toml", b"[source.crates-io]"),
                (cache / "config.toml", b"[build]"),
                (cache / "config", b"[build]"),
            ):
                with self.subTest(path=path.name):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "Cargo configuration"):
                        upstream.check_cargo_config(source, cache, {})
                    if path == cfg:
                        cfg.write_bytes(config_bytes)
                    else:
                        path.unlink()
            for name in ("RUSTC_WRAPPER", "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER",
                         "CARGO_BUILD_TARGET", "CARGO_REGISTRIES_CRATES_IO_INDEX",
                         "CARGO_SOURCE_CRATES_IO_REPLACE_WITH", "RUSTFLAGS", "CARGO_HOME"):
                with self.subTest(variable=name), patch.object(upstream, "run") as process:
                    with self.assertRaisesRegex(ValueError, "Cargo environment override"):
                        upstream.build_rust(source, cache, workspace, {name: "fixture"}, workspace, {})
                    process.assert_not_called()
            alternate = workspace / "alternate"
            alternate.write_bytes(config_bytes)
            cfg.unlink()
            cfg.mkdir()
            with self.assertRaisesRegex(ValueError, "pinned upstream input"):
                upstream.check_cargo_config(source, cache, {})
            cfg.rmdir()
            try:
                cfg.symlink_to(alternate)
            except OSError:
                # The default Windows test user may not have symlink permission.
                cfg.write_bytes(config_bytes)
                real_is_symlink = Path.is_symlink
                with patch.object(Path, "is_symlink", lambda path: path == cfg or real_is_symlink(path)):
                    with self.assertRaisesRegex(ValueError, "pinned upstream input"):
                        upstream.check_cargo_config(source, cache, {})
            else:
                with self.assertRaisesRegex(ValueError, "pinned upstream input"):
                    upstream.check_cargo_config(source, cache, {})

    def test_rust_build_replay_requires_registry_inventory_bound_to_lock(self):
        packages = [{"name": "tun2proxy", "version": "0.8.7", "source": None},
                    {"name": "ipstack", "version": "0.1.0", "source": upstream.IPSTACK_SOURCE},
                    {"name": "sample", "version": "1.0.0", "source": upstream.REGISTRY}]
        checksum = "a" * 64
        with tempfile.TemporaryDirectory() as directory:
            invocation = Path(directory).resolve()
            root = invocation / "candidate-build"
            root.mkdir()
            config = b"[build]"
            self.enterContext(patch.dict(upstream.PINS["rust"]["inputs"], {
                upstream.RUST_CONFIG: {"size": len(config), "sha256": hashlib.sha256(config).hexdigest()}
            }))
            path = root / upstream.RUST_CONFIG
            path.parent.mkdir()
            path.write_bytes(config)
            network = root / "offline-network.json"
            upstream.save(network, upstream.OFFLINE_NETWORK)
            def write(leaf, text):
                (root / leaf).write_text(text, encoding="utf-8", newline="\n")

            for label, command in upstream.BUILD_COMMANDS["rust"].items():
                upstream.save(root / f"{label}.command.json", command)
                write(f"{label}.stdout", "")
                write(f"{label}.stderr", "")
            for candidate in ("rust", "ipstack"):
                upstream.save(root / f"{candidate}-source.json", {})
            version = upstream.PINS["rust"]["version"]
            write("toolchain.stdout", f"rustc {version}\n")
            write("cargo-version.stdout", f"cargo {version}\n")
            upstream.save(root / "package-graph.stdout", {"packages": packages})
            lock = ["version = 4"]
            for row in packages:
                lock.extend(["[[package]]", f'name = "{row["name"]}"', f'version = "{row["version"]}"'])
                if row["source"]:
                    lock.append(f'source = "{row["source"]}"')
                if row["source"] == upstream.REGISTRY:
                    lock.append(f'checksum = "{checksum}"')
            write("Cargo.lock", "\n".join(lock) + "\n")
            upstream.save(root / "dependency-licenses.json", {"scope": "target metadata", "audit": "pending", "packages": [
                {"package": row["name"], "version": row["version"], "source": row["source"], "notices": {}}
                for row in packages
            ]})
            crate = {"package": "sample", "version": "1.0.0", "sha256": checksum, "files": 4}
            upstream.save(root / "registry-sources.json", [crate])
            status = {"binary": "tun2proxy-bin", "lockSha256": upstream.digest(root / "Cargo.lock"),
                      "records": upstream.build_records(root, "rust")}
            spec = importlib.util.spec_from_file_location(
                "hev_contract_fixture", SCRIPTS / "tests/test_hev_tun_contract.py")
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            hev = fixture.hev

            for candidate in ("rust", "ipstack"):
                pin = upstream.PINS[candidate]
                # Replay loads project pins from disk; this test separately pins the local config bytes.
                tracked = json.loads((hev.HERE / "transport-upstream-pins.json").read_bytes())[candidate]
                self.assertEqual(pin["revision"], tracked["revision"])
                upstream.save(root / f"{candidate}-source.json", {
                    "commit": tracked["revision"], "tree": tracked["tree"], "inputs": tracked["inputs"]
                })
            binary = root / status["binary"]
            fixture.model_elf(binary)
            facts = hev.identity_file(binary)
            status.update(candidate="rust", outcome="built", problem=None, binarySha256=facts["sha256"],
                          binarySize=facts["size"],
                          labDriverSha256=hev.identity_file(hev.HERE / "tun2proxy-fixture.rs")["sha256"],
                          records=upstream.build_records(root, "rust"))
            (invocation / "candidate-build.log").write_text(json.dumps([
                sys.executable, "-B", "transport_upstream.py", "rust", "--checkout", "rust",
                "--build-cache", "cache", "--output", str(root), "--lab-driver",
                "--lock-sha256", status["lockSha256"]
            ]), encoding="utf-8")
            upstream.save(root / "status.json", status)
            with patch.object(hev, "load_script", return_value=upstream):
                self.assertEqual(hev.verify_candidate_build(invocation, "rust"), binary)
                for proof in (None, {"namespaceDiffersFromParent": False, "interfaces": ["lo", "eth0"]}):
                    if proof is None:
                        network.unlink()
                    else:
                        upstream.save(network, proof)
                        upstream.save(root / "status.json", {**status, "records": upstream.build_records(root, "rust")})
                    with self.assertRaisesRegex(ValueError, "offline-network|offline namespace"):
                        hev.verify_candidate_build(invocation, "rust")
                upstream.save(network, upstream.OFFLINE_NETWORK)
            upstream.verify_build_records(root, "rust", status)
            # Exercise the separate admission with an ELF model and the real build record validator.
            for variant in ("A", "B"):
                source = upstream.RUST_AB_FIXED_SOURCE if variant == "B" else upstream.IPSTACK_SOURCE
                records = [{**row, "id": row["name"]} for row in packages]
                records[1]["source"] = source
                nodes = [{"id": row["id"], "dependencies": [], "deps": []} for row in records]
                nodes[0].update(dependencies=["ipstack", "sample"], deps=[{"pkg": "ipstack"}, {"pkg": "sample"}])
                graph = {"packages": records, "resolve": {"root": "tun2proxy", "nodes": nodes}}
                upstream.save(root / "package-graph.stdout", graph)
                write("Cargo.lock", ("\n".join(lock) + "\n").replace(upstream.IPSTACK_SOURCE, source))
                audit_path = root / "dependency-licenses.json"
                audit = json.loads(audit_path.read_bytes())
                audit["packages"][1]["source"] = source
                upstream.save(audit_path, audit)
                if variant == "B":
                    ipstack = upstream.PINS["ipstack"]
                    effective = root / "effective-Cargo.toml"
                    effective.write_bytes(b"[package]")
                    upstream.save(root / "ipstack-source.json", {
                        "commit": upstream.RUST_AB_FIXED_REVISION, "tree": upstream.RUST_AB_FIXED_TREE,
                        "inputs": {name: {**pin, "url": pin["url"].replace(ipstack["revision"],
                                                                        upstream.RUST_AB_FIXED_REVISION)}
                                   for name, pin in ipstack["inputs"].items()},
                    })
                    status["effectiveManifest"] = hev.identity_file(effective)
                status["lockSha256"] = upstream.digest(root / "Cargo.lock")
                invocation_log = invocation / "candidate-build.log"
                command = json.loads(invocation_log.read_bytes())
                command[command.index("--lock-sha256") + 1] = status["lockSha256"]
                if variant == "B":
                    command.append("--rust-ab-fixed")
                invocation_log.write_text(json.dumps(command), encoding="utf-8")
                status["records"] = upstream.build_records(root, "rust")
                status_file = root / "status.json"
                upstream.save(status_file, status)
                approved = upstream.digest(status_file)
                with (patch.object(hev, "load_script", return_value=upstream),
                      patch.dict(upstream.RUST_AB, {variant: (status["lockSha256"], facts["sha256"], facts["size"])}),
                      patch.object(upstream, "RUST_AB_FIXED_MANIFEST_SHA", upstream.digest(effective)
                                   if variant == "B" else "0" * 64)):
                    verify = lambda **kwargs: hev.verify_candidate_build(invocation, "rust", **kwargs)
                    self.assertEqual(verify(rust_ab=variant, approved_status=approved), binary)
                    with self.assertRaisesRegex(ValueError, "status digest"):
                        verify(rust_ab=variant, approved_status="0" * 64)
                    with self.assertRaises(ValueError):
                        verify(rust_ab="B" if variant == "A" else "A", approved_status=approved)
                    if variant == "B":
                        with self.assertRaisesRegex(ValueError, "source evidence"):
                            verify()
                        effective.write_bytes(b"[changed]")
                        with self.assertRaisesRegex(ValueError, "manifest"):
                            verify(rust_ab=variant, approved_status=approved)
                        effective.write_bytes(b"[package]")
                    registry_path = root / "registry-sources.json"
                    raw_inventory = registry_path.read_bytes()
                    registry_path.unlink()
                    with self.assertRaisesRegex(ValueError, "missing primary"):
                        verify(rust_ab=variant, approved_status=approved)
                    registry_path.write_bytes(raw_inventory)
                    binary_bytes = binary.read_bytes()
                    binary.write_bytes(binary_bytes[:-1] + b"\x00")
                    with self.assertRaisesRegex(ValueError, "binary"):
                        verify(rust_ab=variant, approved_status=approved)
                    binary.write_bytes(binary_bytes)
                    nodes[0]["dependencies"].append("foreign")
                    upstream.save(root / "package-graph.stdout", graph)
                    status["records"] = upstream.build_records(root, "rust")
                    upstream.save(status_file, status)
                    with self.assertRaisesRegex(ValueError, "status digest"):
                        verify(rust_ab=variant, approved_status=approved)
                    with self.assertRaisesRegex(ValueError, "resolved graph"):
                        verify(rust_ab=variant, approved_status=upstream.digest(status_file))
            write("Cargo.lock", "\n".join(lock) + "\n")
            status["lockSha256"] = upstream.digest(root / "Cargo.lock")
            upstream.save(root / "package-graph.stdout", {"packages": packages})
            audit["packages"][1]["source"] = upstream.IPSTACK_SOURCE
            upstream.save(audit_path, audit)
            status["records"] = upstream.build_records(root, "rust")
            network.unlink()
            with self.assertRaisesRegex(ValueError, "missing primary build evidence: offline-network"):
                upstream.verify_build_records(root, "rust", status)
            for facts in ({"namespaceDiffersFromParent": False, "interfaces": ["lo", "eth0"]},
                          {"namespaceDiffersFromParent": True, "interfaces": ["eth0"]},
                          {"namespaceDiffersFromParent": 1, "interfaces": ["lo"]}):
                upstream.save(network, facts)
                with self.assertRaisesRegex(ValueError, "recorded hashes"):
                    upstream.verify_build_records(root, "rust", status)
                with self.assertRaisesRegex(ValueError, "invalid offline namespace"):
                    upstream.verify_build_records(root, "rust", {**status, "records": upstream.build_records(root, "rust")})
            upstream.save(network, upstream.OFFLINE_NETWORK)
            path.write_bytes(b"[source]")
            with self.assertRaisesRegex(ValueError, "pinned Cargo configuration"):
                upstream.verify_build_records(root, "rust", {**status, "records": upstream.build_records(root, "rust")})
            path.write_bytes(config)
            upstream.save(root / "registry-sources.json", [{**crate, "sha256": "b" * 64}])
            with self.assertRaisesRegex(ValueError, "registry evidence differs"):
                upstream.verify_build_records(root, "rust", {**status, "records": upstream.build_records(root, "rust")})
            (root / "dependency-licenses.json").unlink()
            with self.assertRaisesRegex(ValueError, "missing primary build evidence"):
                upstream.verify_build_records(root, "rust", status)

    def test_fixed_rust_producer_stages_only_reviewed_manifest_change(self):
        raw = b'[dependencies]\nipstack = { rev = "295a85e" }\n'
        expected = b'[dependencies]\nipstack = { rev = "ecaa963" }\n'
        digest = lambda data: hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "source"
            stage.mkdir()
            out = root / "output"
            out.mkdir()
            source = stage / "Cargo.toml"
            source.write_bytes(raw)
            pins = {"Cargo.toml": {"size": len(raw), "sha256": digest(raw)}}
            with patch.dict(upstream.PINS["rust"], {"inputs": pins}):
                with self.assertRaisesRegex(ValueError, "reviewed bytes"):
                    upstream.stage_fixed_rust_manifest(stage, out)
                self.assertEqual(source.read_bytes(), raw)
                self.assertFalse((out / "effective-Cargo.toml").exists())
                with patch.object(upstream, "RUST_AB_FIXED_MANIFEST_SHA", digest(expected)):
                    verified = upstream.stage_fixed_rust_manifest(stage, out)
                    self.assertEqual(source.read_bytes(), expected)
                    self.assertEqual((out / "effective-Cargo.toml").read_bytes(), expected)
                    self.assertEqual(upstream.source_inputs("rust", stage, pins=verified), verified)
                    with self.assertRaisesRegex(ValueError, "pinned input"):
                        upstream.stage_fixed_rust_manifest(stage, out)

    def test_dependency_notice_inventory_keeps_missing_and_nested_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "LICENSE-MIT").write_bytes(b"mit fixture")
            (root / "NOTICE").write_bytes(b"notice fixture")
            (root / "extra").mkdir()
            (root / "extra" / "terms.md").write_bytes(b"separate file")
            self.assertEqual(upstream.dependency_notices(root, "extra/terms.md"), {
                "LICENSE-MIT": upstream.digest(root / "LICENSE-MIT"),
                "NOTICE": upstream.digest(root / "NOTICE"),
                "extra/terms.md": upstream.digest(root / "extra" / "terms.md"),
            })
            self.assertEqual(upstream.dependency_notices(root / "not-present"), {})
            with self.assertRaisesRegex(ValueError, "escapes"):
                upstream.dependency_notices(root, "../outside")
            with self.assertRaisesRegex(ValueError, "missing"):
                upstream.dependency_notices(root, "unavailable.txt")

    def test_registry_archive_and_expanded_tree_are_bound_to_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory).resolve()
            stem = "sample-1.0.0"
            archive = cache / "registry/cache/crates" / f"{stem}.crate"
            archive.parent.mkdir(parents=True)
            package = cache / "registry/src/crates" / stem
            package.mkdir(parents=True)
            manifest = package / "Cargo.toml"
            original = b"[package]\n"
            manifest.write_bytes(original)
            with tarfile.open(archive, "w:gz") as crate:
                item = tarfile.TarInfo(f"{stem}/Cargo.toml")
                item.size = len(original)
                crate.addfile(item, BytesIO(original))
            metadata = json.dumps({"packages": [
                {"source": upstream.REGISTRY, "name": "sample", "version": "1.0.0", "manifest_path": str(manifest)}
            ]})
            pin = {"name": "sample", "version": "1.0.0", "source": upstream.REGISTRY, "checksum": upstream.digest(archive)}
            lock = {"package": [pin]}
            self.assertEqual(upstream.check_registry_sources(metadata, lock, cache)[0]["files"], 1)
            manifest.write_bytes(original.replace(b"package", b"changed"))
            with self.assertRaisesRegex(ValueError, "expanded source differs"):
                upstream.check_registry_sources(metadata, lock, cache)
            manifest.write_bytes(original)
            (package / "build.rs").write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "unexpected files"):
                upstream.check_registry_sources(metadata, lock, cache)
            pin["checksum"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "unverified Cargo registry archive"):
                upstream.check_registry_sources(metadata, lock, cache)

    def test_rust_cache_source_must_match_audited_ipstack_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            checked = root / "cache"
            audited = root / "source"
            for candidate in (checked, audited):
                candidate.mkdir()
                (candidate / "Cargo.toml").write_bytes(b"[package]\n")
            graph = json.dumps({"packages": [{"name": "ipstack", "source": upstream.IPSTACK_SOURCE,
                                              "manifest_path": str(checked / "Cargo.toml")}]})
            upstream.check_ipstack_sources(graph, audited)
            extra = checked / "build.rs"
            extra.write_bytes(b"added")
            with self.assertRaisesRegex(ValueError, "differs"):
                upstream.check_ipstack_sources(graph, audited)
            extra.unlink()
            (checked / "Cargo.toml").write_bytes(b"[changed]\n")
            with self.assertRaisesRegex(ValueError, "differs"):
                upstream.check_ipstack_sources(graph, audited)



if __name__ == "__main__":
    unittest.main()
