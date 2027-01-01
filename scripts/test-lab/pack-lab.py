"""Build the portable lab archive from already installed pinned public Git objects."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


portable = module("portable", HERE / "portable-lab.py")
hev = module("prepare_hev", PROJECT / "scripts/prepare-hev.py")
snapshot = module("verify_source", HERE / "verify-source.py")


def pack(args, directory):
    source = json.loads(args.manifest.read_bytes())
    if portable.output(PROJECT, "status", "--porcelain", "--untracked-files=normal").strip():
        raise ValueError("the tracked project must be clean")
    if portable.output(PROJECT, "rev-parse", "HEAD").decode().strip() != source["revision"]:
        raise ValueError("bundle must be built from its source revision")
    actual = snapshot.verify(args.source, source["revision"], source["tree"], source["archive"]["sha256"])
    snapshot.scan_source(args.source, actual, None)
    if actual != source:
        raise ValueError("source manifest differs from the verified archive")
    assets = {"source.zip": args.source, "source.manifest.json": args.manifest}
    for name in ("portable-lab.py", "verify-source.py", "DEPENDENCY-PREPARATION.md",
                 "namespace-cleanup-probe.py", "lwip-ownership.c"):
        assets[name] = HERE / name
    repositories = []

    def add(name, revision, repository, *, hev_path=None, expected_tree=None):
        if not (repository / ".git").exists():
            raise ValueError(f"{name} has no Git cache")
        tree = portable.output(repository, "rev-parse", revision + "^{tree}").decode().strip()
        if expected_tree is not None and tree != expected_tree:
            raise ValueError("unexpected upstream tree")
        objects = sorted(portable.pinned_objects(repository, revision))
        target = directory / (name + ".pack")
        with target.open("xb") as stream:
            portable.git(repository, "pack-objects", "--stdout", stdout=stream,
                         input=("\n".join(objects) + "\n").encode())
        repositories.append({"name": name, "revision": revision, "tree": tree, "hev": hev_path is not None,
                             "hevPath": hev_path})
        assets["packs/" + name + ".pack"] = target

    for relative, (name, revision) in hev.COMPONENTS.items():
        add("hev" if relative == "." else name, revision, args.hev / relative, hev_path=relative)
    pins = json.loads((HERE / "transport-upstream-pins.json").read_bytes())
    for name in ("go", "rust", "ipstack"):
        add(name, pins[name]["revision"], getattr(args, name), expected_tree=pins[name]["tree"])
    manifest = {"schemaVersion": 1, "source": {"revision": source["revision"], "tree": source["tree"],
        "files": len(source["files"]), "archiveSha256": source["archive"]["sha256"],
        "manifestSha256": portable.digest(args.manifest)}, "repositories": repositories,
        "files": [{"name": name, "size": path.stat().st_size, "sha256": portable.digest(path)}
                  for name, path in assets.items()]}
    bundle = directory / "lab-kit.zip"
    with zipfile.ZipFile(bundle, "x", zipfile.ZIP_DEFLATED) as archive:
        for name, path in assets.items():
            archive.write(path, name)
        archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
    sha = portable.digest(bundle)
    portable.verify_and_restore(bundle, sha, None)
    os.link(bundle, args.output)
    return {"size": args.output.stat().st_size, "sha256": sha,
            "members": len(assets) + 1, "repositories": repositories}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hev", type=Path, default=hev.HEV)
    for name in ("source", "manifest", "go", "rust", "ipstack", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name in ("source", "manifest", "hev", "go", "rust", "ipstack", "output"):
        setattr(args, name, getattr(args, name).resolve())
    with tempfile.TemporaryDirectory(prefix="lab-package-", dir=args.output.parent) as workspace:
        print(json.dumps(pack(args, Path(workspace)), indent=2))


if __name__ == "__main__":
    main()
