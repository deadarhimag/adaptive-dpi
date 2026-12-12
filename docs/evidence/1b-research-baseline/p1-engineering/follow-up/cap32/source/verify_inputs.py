"""Replay the accepted Android build-input generator offline in disposable directories."""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PIN = "4d94803bf984d585780a46907b1e481f697613ba"
BUILD = "4475683ab436f1c7cfea4ba7ecbd08cb4e1907a9"
SCRIPT = "scripts/prepare-hev.py"
NATIVE = "hev-socks5-tunnel-atomic.c"
OTHER = "hev-tunnel-linux-diagnostic.c"
HERE = Path(__file__).resolve().parent
OLD = "    if (!max_session_count)\n        return;\n\n    while (session_count >= max_session_count)"
NEW = OLD.replace("!max_session_count", "max_session_count <= 0").replace(">=", ">")
ANCHOR = '    generated_file("hev-socks5-tunnel-atomic.c", text, check=args.check)'
INSERT = ('    # Кандидат B: граница включительна, неположительное значение отключает лимит.\n'
          '    text = replace_at(text,\n'
          '                      "    if (!max_session_count)\\n        return;\\n\\n"\n'
          '                      "    while (session_count >= max_session_count)",\n'
          '                      "    if (max_session_count <= 0)\\n        return;\\n\\n"\n'
          '                      "    while (session_count > max_session_count)")\n')
def digest(data):
    return hashlib.sha256(data).hexdigest()

def git(path, *args):
    return subprocess.check_output(["git", "-c", "safe.directory=" + path.as_posix(), "-C", str(path), *args])

def insist(condition, description):
    if not condition:
        raise ValueError(description)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--vendor", required=True, type=Path)
    parser.add_argument("--emit", action="store_true", help="create the derived patch alongside this script")
    args = parser.parse_args()
    repo = args.repo.resolve()
    original = git(repo, "show", PIN + ":" + SCRIPT)
    insist(original == git(repo, "show", BUILD + ":" + SCRIPT), "generator mismatch")
    old = original.decode()
    insist(old.count(ANCHOR) == 1, "generator anchor")
    new = old.replace(ANCHOR, INSERT + ANCHOR)
    diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                   fromfile="a/" + SCRIPT, tofile="b/" + SCRIPT)).encode()
    patch = HERE / "candidate-B.patch"
    if args.emit:
        patch.write_bytes(diff)
    insist(patch.read_bytes() == diff, "patch identity")
    receipt = {"revision": PIN, "historical_tree": BUILD, "generator_A_sha256": digest(original),
               "patch_sha256": digest(diff), "checks": []}

    def run(root, *opts, expected=0, message=None):
        p = subprocess.run([sys.executable, "-B", str(root / SCRIPT), *opts], cwd=root,
                           capture_output=True, env={**__import__("os").environ, "PYTHONIOENCODING":"utf-8"})
        out = (p.stdout + p.stderr).decode("utf-8", errors="replace").strip()
        if p.returncode != expected or (message and message not in out):
            raise RuntimeError(f"generator exit {p.returncode}: {out}")
        return {"exit": p.returncode, "output": out}

    with tempfile.TemporaryDirectory(prefix="cap-gen-") as tmp:
        root = Path(tmp)
        local = root / ".native"
        shutil.copytree(args.vendor, local / "hev")
        raw = (local / "hev/src/hev-socks5-tunnel.c").read_text(encoding="utf-8").encode()
        insist(digest(raw) == "9d9c81561de51fca0ff44ce4fcda834033d1e5468749fe0685a4a99db2a49f10", "vendor source")
        (root / "scripts").mkdir()
        generator = root / SCRIPT
        generator.write_bytes(original)
        def record(name, *opts, **expected):
            receipt["checks"].append({"name": name, **run(root, *opts, **expected)})
        record("A_prepare", "--offline")
        record("A_verified", "--check")
        source_a = (local / NATIVE).read_bytes()
        other_a = (local / OTHER).read_bytes()
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", str(patch)], cwd=root, check=True)
        insist(generator.read_bytes() == new.encode(), "applied patch")
        failure = "Подготовленный производный файл HEV отсутствует или изменён."
        record("B_rejects_stale_A", "--check", expected=1, message=failure)
        record("B_prepare", "--offline")
        record("B_verified", "--check")
        source_b = (local / NATIVE).read_bytes()
        insist(source_a.count(OLD.encode()) == 1 and source_a.replace(OLD.encode(), NEW.encode()) == source_b, "native delta")
        insist(other_a == (local / OTHER).read_bytes(), "sibling changed")
        receipt.update({"native_A_sha256": digest(source_a), "native_B_sha256": digest(source_b),
                        "sibling_sha256": digest(other_a), "generator_B_sha256": digest(generator.read_bytes())})
        for name, bad in [
            ("B_rejects_old_loop", source_b.replace(b"while (session_count > max_session_count)", b"while (session_count >= max_session_count)")),
            ("B_rejects_old_guard", source_b.replace(b"if (max_session_count <= 0)", b"if (!max_session_count)")),
        ]:
            insist(bad != source_b, "mutant inactive")
            (local / NATIVE).write_bytes(bad)
            record(name, "--check", expected=1, message=failure)
        (local / NATIVE).write_bytes(source_b)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--reverse", str(patch)], cwd=root, check=True)
        insist(generator.read_bytes() == original, "reverse not exact")
        record("A_rejects_B", "--check", expected=1, message=failure)
        record("A_restored", "--offline")
        record("A_restored_check", "--check")
        insist((local / NATIVE).read_bytes() == source_a, "restored input differs")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
