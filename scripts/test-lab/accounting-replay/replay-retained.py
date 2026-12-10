"""Restore the two collector versions and replay retained evidence offline."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
RESEARCH = ROOT / "source/research"
EVIDENCE = ROOT / "evidence"
ACCEPTED = EVIDENCE / "accepted"
PATCH = ROOT / "changes/accounting-collector.diff"

sys.path.insert(0, str(RESEARCH))
from replay_evidence import identity, ordinary


def load(path):
    return json.loads(path.read_bytes())


def run(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, encoding="utf-8")


def compare(path, accepted):
    rows = load(path)
    if rows != load(ACCEPTED / accepted):
        raise ValueError(f"Evidence differs from accepted receipt: {accepted}")
    return rows


def main(output):
    output.mkdir()
    ordinary_replay = json.loads(json.dumps(ordinary(EVIDENCE / "ordinary-primary")))
    if ordinary_replay != load(ACCEPTED / "ordinary-exact-replay.json"):
        raise ValueError("ORDINARY replay changed")

    original = (ROOT / "source/original/collect_accounting.py").read_bytes()
    corrected = (RESEARCH / "collect_accounting.py").read_bytes()
    provenance = load(ACCEPTED / "source-provenance.json")
    if identity(original) != provenance["researchBase"] or identity(corrected) != provenance["researchChangedCollector"]:
        raise ValueError("Collector identities differ from the accepted receipt")
    python = (sys.executable, "-B")
    git = ("git", "-c", "core.autocrlf=false", "apply")
    with tempfile.TemporaryDirectory(dir=output) as temp:
        sandbox = Path(temp)
        research = sandbox / "research"
        research.mkdir()
        collector = research / "collect_accounting.py"
        collector.write_bytes(original)
        run(research, *git, str(PATCH))
        if collector.read_bytes() != corrected:
            raise ValueError("Forward patch changed the accepted bytes")
        run(research, *git, "--reverse", str(PATCH))
        if collector.read_bytes() != original:
            raise ValueError("Reverse patch changed the historical bytes")
        for source in RESEARCH.glob("*.py"):
            (research / source.name).write_bytes(source.read_bytes())
        controls = sandbox / "controls.json"
        run(research, *python, "test_accounting_boundaries.py", "--json", str(controls))
        after = compare(controls, "oracle-controls-after.json")
        models = sandbox / "models.json"
        run(research, *python, "hypothesis_controls.py", str(models))
        modeled = compare(models, "hypothesis-model-controls.json")
        suite = run(research, *python, "-m", "unittest", "discover", "-s", ".", "-p", "test*accounting*.py")
        if "Ran 51 tests" not in suite.stderr or not suite.stderr.strip().endswith("OK"):
            raise ValueError("Retained regression suite is incomplete")
        collector.write_bytes(original)
        run(research, *python, "test_accounting_boundaries.py", "--json", str(controls))
        before = compare(controls, "oracle-controls-before.json")
    if (len(before), len(after), len(modeled)) != (21, 21, 16):
        raise ValueError("Incomplete controls")
    if any(row["expected"] == row["observed"] for row in before):
        raise ValueError("Old collector did not reproduce every false admission")
    if any(row["expected"] != row["observed"] for row in after + modeled):
        raise ValueError("Corrected collector or model diverged")
    result = dict(original=identity(original), corrected=identity(corrected), diff=identity(PATCH.read_bytes()),
                  forwardExact=True, reverseExact=True, independentWorkspace=True, oldFalseAdmissions=len(before),
                  correctedControlsPassed=len(after), modelControlsPassed=len(modeled), pythonTestsPassed=51,
                  ordinaryReplayExact=True)
    for name, value in (("accounting-restoration", result), ("ordinary-independent-replay", ordinary_replay)):
        (output / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "retained-regressions.log").write_text(suite.stderr, encoding="utf-8")
    print(f"Forward/reverse byte-exact. {len(before)} old red, {len(after)} corrected green, "
          f"{len(modeled)} models, 51 Python. ORDINARY exact.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
