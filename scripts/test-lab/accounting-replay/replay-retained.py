"""Replay the accepted collector or check the current collector offline."""
import argparse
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


def current(output):
    """Apply the additional correction in a fresh directory, preserving accepted sources."""
    accepted = load(ACCEPTED / "source-provenance.json")["researchChangedCollector"]
    source_collector = RESEARCH / "collect_accounting.py"
    if identity(source_collector.read_bytes()) != accepted:
        raise ValueError("Current correction requires the accepted collector bytes")
    patch = ROOT / "changes/accounting-boundary-order.diff"
    output.mkdir()
    with tempfile.TemporaryDirectory(dir=output) as temp:
        research = Path(temp)
        for source in RESEARCH.glob("*.py"):
            (research / source.name).write_bytes(source.read_bytes())
        name = "test_boundary_order.py"
        (research / name).write_bytes((ROOT / "changes" / name).read_bytes())
        run(research, "git", "-c", "core.autocrlf=false", "apply", "--no-index", str(patch))
        python = (sys.executable, "-B")
        boundary = run(research, *python, "-m", "unittest", "-v", "test_boundary_order")
        suite = run(research, *python, "-m", "unittest", "discover", "-s", ".", "-p", "test*accounting*.py")
        ordinary_replay = run(research, *python, "-c",
            "import json, sys; from pathlib import Path; from replay_evidence import ordinary; "
            "print(json.dumps(ordinary(Path(sys.argv[1]))))", str(EVIDENCE / "ordinary-primary"))
        if ("Ran 5 tests" not in boundary.stderr or "Ran 51 tests" not in suite.stderr
                or json.loads(ordinary_replay.stdout) != load(ACCEPTED / "ordinary-exact-replay.json")):
            raise ValueError("Current regression or ORDINARY replay differs")
        collector = research / source_collector.name
        corrected = collector.read_bytes()
        result = dict(acceptedCollector=accepted, correctedCollector=identity(corrected),
                      patch=identity(patch.read_bytes()), boundaryTestsPassed=5, relatedTestsPassed=51,
                      ordinaryReplayExact=True, c1Replayed=False)
        prepared = output / "collector"
        prepared.mkdir()
        for source in research.glob("*.py"):
            (prepared / source.name).write_bytes(source.read_bytes())
    (output / "current-accounting.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (output / "current-regressions.log").write_text(boundary.stderr + suite.stderr, encoding="utf-8")
    print("Current collector: 5 boundary tests and 51 related tests, ORDINARY exact.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--current", action="store_true", help="apply the additional correction and run local regressions")
    args = parser.parse_args()
    (current if args.current else main)(args.output.resolve())
