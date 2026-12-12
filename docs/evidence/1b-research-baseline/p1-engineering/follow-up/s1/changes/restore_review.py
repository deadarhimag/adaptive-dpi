"""Восстановить сборщик из закреплённого Git blob и проверить его автономно."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    repo = Path(sys.argv[1]).resolve()
    package = Path(__file__).resolve().parents[1]
    pins = json.loads((package / "evidence/source.json").read_bytes())
    git = ["git", "-c", "safe.directory=" + repo.as_posix(), "-C", str(repo)]
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        path = pins["path"]
        parser = work / path
        parser.parent.mkdir(parents=True)
        parser.write_bytes(subprocess.check_output(git + ["show", pins["base"] + ":" + path]))
        before = hashlib.sha256(parser.read_bytes()).hexdigest()
        if before != pins["before"]["sha256"]:
            raise ValueError("unexpected source hash")
        patch = package / "changes/qwen-avd.diff"
        if hashlib.sha256(patch.read_bytes()).hexdigest() != pins["patchSha256"]:
            raise ValueError("unexpected patch hash")
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--check", str(patch)], cwd=work, check=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--no-index", str(patch)], cwd=work, check=True)
        after = hashlib.sha256(parser.read_bytes()).hexdigest()
        if after != pins["after"]["sha256"]:
            raise ValueError("unexpected restored hash")
        subprocess.run([sys.executable, "-B", str(package/"changes/test_reader_contract.py"),
                        str(parser)], check=True)
        print(json.dumps({"base":pins["base"],"beforeSha256":before,
                          "afterSha256":after,"testsExit":0}))


if __name__ == "__main__":
    main()
