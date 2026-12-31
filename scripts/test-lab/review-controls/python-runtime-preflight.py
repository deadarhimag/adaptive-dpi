"""Compute and recheck the checkpoint identity of the actual Linux Python runtime."""
import argparse
import json
import os
from pathlib import Path
import sys
import sysconfig

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import test_runner as runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", nargs=6, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or not sys.dont_write_bytecode:
        raise SystemExit("use the actual Linux test interpreter with -B")
    snapshot = runner.load_source(args.snapshot)
    baseline = runner.source_revision(snapshot)
    root = Path(sysconfig.get_path("stdlib", vars={"base": sys.base_prefix,
                         "platbase": sys.base_exec_prefix})).resolve(strict=True)
    architecture = sysconfig.get_config_var("MULTIARCH")
    links = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            spec = runner.checkpoint_python_external(root, path.relative_to(root).parts, multiarch=architecture)
            chain = (path,) if spec is None else (path, *spec[0][:-1])
            links.append({"path": path.relative_to(root).as_posix(), "links": [os.readlink(item) for item in chain],
                          "terminal": str(path.resolve(strict=True))})
    report = {"python": sys.version, "architecture": architecture, "links": links,
              "baseExecutableSha256": runner.digest_file(Path(sys._base_executable).resolve(strict=True))}
    print(json.dumps(report), flush=True)
    identity, current = runner.checkpoint_identity([], set(), baseline, {"tools": {}}, {}, [], None)
    if not current() or baseline != runner.source_revision(snapshot):
        raise SystemExit("checkpoint inputs changed during Python preflight")
    print(json.dumps({"identity": identity, "current": True, "source": baseline}))


if __name__ == "__main__":
    main()
