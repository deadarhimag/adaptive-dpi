"""Checks only the current documented production and research boundaries."""
import ast
from collections import deque
from collections.abc import MutableMapping, MutableSequence, MutableSet
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAYERS = {
    "app": {"vpn", "designsystem"},
    "vpn": {"engine"},
    "engine": set(),
    "designsystem": set(),
}
STATE = {
    "Diagnostics": {"jobs", "deadlines", "active", "current", "history", "app_versions", "resource_revisions", "ttl"},
    "Statistics": {"buckets", "last_sequence", "last_hour", "discard_before"},
    "ObservationWindow": {"coverage", "queue", "seen", "reasons"},
}


def cycles(edges):
    seen, active = set(), set()

    def visit(node):
        if node in active:
            raise ValueError("cyclic module dependencies")
        if node not in seen:
            active.add(node)
            for dependency in edges.get(node, ()):
                visit(dependency)
            active.remove(node)
            seen.add(node)

    for module in edges:
        visit(module)


def check_production(edges):
    cycles(edges)
    if edges.keys() != LAYERS.keys():
        raise ValueError("unreviewed production modules")
    for module, imports in edges.items():
        if imports - LAYERS[module]:
            raise ValueError(f"forbidden production dependency from {module}")


KOTLIN_TOKEN = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/|[\w]+|[^\s]'
)


def calls(source, name):
    """Read flat calls needed by the local contract. Reject dynamic argument forms."""
    tokens = []
    for match in KOTLIN_TOKEN.finditer(source):
        token = match[0]
        if token.startswith("/*") and "/*" in token[2:]:
            raise ValueError("unsupported nested Kotlin comment")
        if not token.startswith(("//", "/*")):
            tokens.append(token)
    for index, token in enumerate(tokens[:-1]):
        if token == "projects" and tokens[index + 1] == ".":
            raise ValueError("unsupported Gradle project accessor")
        if token == name and tokens[index + 1] == "(":
            args = []
            for part in tokens[index + 2:]:
                if part == ")":
                    break
                if part == "(":
                    raise ValueError(f"unsupported nested {name} arguments")
                args.append(part)
            else:
                raise ValueError(f"unclosed {name} declaration")
            yield "".join(args)


def gradle_edges(root=ROOT):
    settings = (root / "settings.gradle.kts").read_text(encoding="utf8")
    module = r'":(\w+)"'
    modules = []
    for args in calls(settings, "include"):
        if not re.fullmatch(f"{module}(?:,{module})*,?", args):
            raise ValueError("unsupported include arguments")
        modules.extend(re.findall(module, args))
    edges = {}
    for name in modules:
        text = (root / name / "build.gradle.kts").read_text(encoding="utf8")
        edges[name] = set()
        for args in calls(text, "project"):
            candidate = re.fullmatch(rf'(?:path=)?{module}(?:,(?:configuration=)?"[\w-]+")?,?', args)
            if not candidate:
                raise ValueError("unsupported project arguments")
            edges[name].add(candidate[1])
    return edges


def python_edges():
    files = {path.stem: path for path in (ROOT / "scripts").glob("*_research.py")}
    edges = {}
    for module, path in files.items():
        tree = ast.parse(path.read_bytes())
        targets = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                targets.add(node.module.split(".")[0])
        edges[module] = targets & files.keys()
    return edges


def exposed_state(code):
    violations = set()
    for node in ast.parse(code).body:
        if not isinstance(node, ast.ClassDef) or node.name not in STATE:
            continue
        watched = STATE[node.name]
        for method in node.body:
            if not isinstance(method, ast.FunctionDef):
                continue
            aliases = {}
            for item in ast.walk(method):
                if isinstance(item, (ast.Assign, ast.AnnAssign)):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    value = item.value
                    for target in targets:
                        if isinstance(target, ast.Name):
                            field = self_field(value) or (aliases.get(value.id) if isinstance(value, ast.Name) else None)
                            if field and field.removeprefix("_") in watched:
                                aliases[target.id] = field
                        field = self_field(target)
                        if field and not field.startswith("_") and mutable_literal(value):
                            violations.add((node.name, field))
                if (isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Store)
                        and isinstance(item.value, ast.Name) and item.value.id == "self" and item.attr in watched):
                    violations.add((node.name, item.attr))
                if isinstance(item, ast.Return) and not method.name.startswith("_"):
                    value = item.value
                    field = self_field(value) or (aliases.get(value.id) if isinstance(value, ast.Name) else None)
                    if field and field.removeprefix("_") in watched:
                        violations.add((node.name, field))
    return violations


def self_field(node):
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
        return node.attr
    return None


def mutable_literal(node):
    return (isinstance(node, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))
            or isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in {"dict", "list", "set", "deque", "defaultdict"})


class ArchitectureContractTest(unittest.TestCase):
    def test_gradle_files_cover_named_multiline_and_ignored_comments(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "settings.gradle.kts").write_text(
                'include(\n ":app", /* fixture */ ":engine", ":vpn", ":designsystem",\n)', encoding="utf8")
            for name, source in {
                "app": 'implementation(project(":vpn")); implementation(project( path = ":designsystem", ))',
                "vpn": 'api(project(\n path /* here */ = ":engine", configuration = "default"\n))',
                "engine": '// implementation(project(":app"))\n/* project(":vpn") */\n'
                          'val literal = """ project(":app") """',
                "designsystem": "",
            }.items():
                (root / name).mkdir()
                (root / name / "build.gradle.kts").write_text(source, encoding="utf8")
            check_production(gradle_edges(root))
            forbidden = root / "engine" / "build.gradle.kts"
            forbidden.write_text('implementation(project(path = ":app"))', encoding="utf8")
            self.assertIn("app", gradle_edges(root)["engine"])
            with self.assertRaisesRegex(ValueError, "cyclic"):
                check_production(gradle_edges(root))
            forbidden.write_text('implementation(project(path = target))', encoding="utf8")
            with self.assertRaisesRegex(ValueError, "unsupported project arguments"):
                gradle_edges(root)

    def test_public_live_instances_have_no_mutable_registries(self):
        from diagnostic_history_research import Coverage, Diagnostics, Profile
        from diagnostic_statistics_research import ObservationWindow, Statistics

        diagnostic = Diagnostics(ttl=5, retention=25, limit=2)
        diagnostic.select([Profile(1, "v4", "mode-a")])
        instances = (diagnostic, Statistics(limit=2), ObservationWindow(generation=1, sequence=1, hour=0, capacity=1))
        for item in instances:
            public = {name for name, value in vars(item).items() if not name.startswith("_")
                      and isinstance(value, (MutableMapping, MutableSequence, MutableSet, deque, Coverage))}
            self.assertEqual(public, set())

    def test_simple_alias_and_unlisted_registry_are_detected(self):
        source = """
class Diagnostics:
    def __init__(self):
        self.extra_registry = {}
    def get(self):
        result = self._jobs
        alias = result
        return alias
"""
        self.assertEqual(exposed_state(source), {("Diagnostics", "extra_registry"), ("Diagnostics", "_jobs")})

    def test_actual_build_and_research_dependencies_respect_boundaries(self):
        production = gradle_edges()
        check_production(production)
        self.assertEqual(production, LAYERS)
        research = python_edges()
        cycles(research)
        self.assertEqual(research["diagnostic_statistics_research"], {"diagnostic_history_research"})
        self.assertEqual(research["diagnostic_history_research"], set())
        self.assertTrue(all(not (refs & {"diagnostic_statistics_research", "diagnostic_history_research"})
                            for name, refs in research.items() if name.startswith("catalog_")))

    def test_forbidden_dependency_and_cycle_are_different_negative_controls(self):
        check_production(LAYERS)
        with self.assertRaisesRegex(ValueError, "forbidden"):
            check_production({**LAYERS, "designsystem": {"engine"}})
        with self.assertRaisesRegex(ValueError, "cyclic"):
            check_production({**LAYERS, "engine": {"app"}})
        with self.assertRaisesRegex(ValueError, "cyclic"):
            cycles({"catalog_update_research": {"domain_research"},
                    "domain_research": {"catalog_update_research"}})

    def test_internal_collections_are_not_public_fields_or_returned_directly(self):
        for name in ("diagnostic_history_research.py", "diagnostic_statistics_research.py"):
            self.assertEqual(exposed_state((ROOT / "scripts" / name).read_bytes()), set())
        negative = """
class Diagnostics:
    def __init__(self):
        self.jobs = []
    def pending(self):
        return self._deadlines
"""
        self.assertEqual(exposed_state(negative), {("Diagnostics", "jobs"), ("Diagnostics", "_deadlines")})

    def test_immutable_view_dto_and_test_adapter_are_allowed(self):
        valid = """
from dataclasses import dataclass
@dataclass(frozen=True)
class Snapshot:
    buckets: tuple
class Statistics:
    def __init__(self):
        self._buckets = {}
    def snapshot(self):
        return Snapshot(tuple(self._buckets))
class PlatformAdapter:
    def __init__(self):
        self.jobs = []
"""
        self.assertEqual(exposed_state(valid), set())
