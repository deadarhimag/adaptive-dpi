"""Retain the supplied archives and manifest in an existing home lab directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile


FILES = {
    "adaptive-dpi-source-540bd2fece35.zip": "6b91dca78796f12fe3feddab8f3b127e7897ba32d907a36f50c9b0bf13be67a4",
    "adaptive-dpi-source-540bd2fece35.manifest.json": "cb0ab1afb570be4903e21e8cd9b74f22422afd17e312f0eb55998ba5a57a9009",
    "adaptive-dpi-lab-kit-540bd2fece35.zip": "a06102bebb260351c59fef82d57117cf65b22193424ae6e4a4bb54401264f204",
    "adaptive-dpi-review-1B-comparative-consolidation-fb3a55e56190.zip": "2350205ccd6171e5c83135dff0ff4961dcfb990dfa21ebef4d526532ac499206",
    "adaptive-dpi-review-1B-repository-consolidation-540bd2fece35.zip": "d1144178a8a94a66bc39eed204fa2a6de72a78a4c7e00cce1007198ad448acb3",
    "adaptive-dpi-independent-repository-consolidation-540bd2fece35.zip": "9d8cdc05958247256aad246a5f3f36fdd8ba5563d7275972011556d46325126c",
    "adaptive-dpi-home-lab-final-comparative-preparation-540bd2fece35.zip": "7052d5bc6f634371220e33cdace95abd31f6e47db174088d79b4d557dc7efdf8",
    "adaptive-dpi-independent-final-comparative-preparation-540bd2fece35.zip": "b75ddfc2f694150fa101590a93729a43461a982d1c16e8f5d48170f41eddbb54",
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_storage(destination):
    if not destination.is_dir() or destination.is_relative_to(Path(tempfile.gettempdir()).resolve()) or any(
            part.casefold() == "appdata" for part in destination.parts):
        raise ValueError("expected an existing durable lab storage directory")


def input_file(source, name):
    canonical = source / name
    if canonical.exists() or not name.startswith("adaptive-dpi-home-lab-final-comparative-preparation-"):
        return canonical
    candidates = [p for p in (canonical.with_name(canonical.stem + "(1)" + canonical.suffix),
                                 canonical.with_name(canonical.stem + " (1)" + canonical.suffix)) if p.is_file()]
    if len(candidates) != 1:
        raise ValueError(f"missing or ambiguous preparation archive: {name}")
    return candidates[0]


def retain(source, destination, *, check_only):
    validate_storage(destination)
    pending = {}
    result = {}
    for name, sha256 in FILES.items():
        incoming = input_file(source, name)
        target = destination / name
        if digest(incoming) != sha256:
            raise ValueError(f"input checksum mismatch: {name}")
        if target.is_symlink() or (target.exists() and (not target.is_file() or digest(target) != sha256)):
            raise ValueError(f"different or protected destination exists: {name}")
        result[name] = {"sha256": sha256, "action": "reuse" if target.exists() else "copy"}
        if not target.exists():
            pending[target] = incoming
    if not check_only:
        for target, incoming in pending.items():
            data = incoming.read_bytes()
            if hashlib.sha256(data).hexdigest() != FILES[target.name]:
                raise ValueError(f"input changed before transfer: {target.name}")
            with tempfile.TemporaryDirectory(prefix="retain-verified-", dir=destination) as folder:
                staged = Path(folder) / target.name
                staged.write_bytes(data)
                try:
                    os.link(staged, target)
                except FileExistsError:
                    if target.is_symlink() or not target.is_file() or digest(target) != FILES[target.name]:
                        raise ValueError(f"destination changed during transfer: {target.name}")
                    result[target.name]["action"] = "reuse"
            if target.is_symlink() or digest(target) != FILES[target.name]:
                raise ValueError(f"retained checksum mismatch: {target.name}")
    return {"checkOnly": check_only, "files": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incoming", required=True, type=Path)
    parser.add_argument("--existing-storage", required=True, type=Path)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(retain(args.incoming.resolve(strict=True), args.existing_storage.resolve(strict=True),
                            check_only=args.check_only), indent=2))


if __name__ == "__main__":
    main()
