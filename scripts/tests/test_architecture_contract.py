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
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/|'
    r"'(?:\\.|[^'\\])'|`[^`\r\n]+`|\w+|\S"
)
PRODUCTION_CONFIGURATIONS = {
    "implementation", "api", "compileOnly", "runtimeOnly",
    "debugImplementation", "releaseImplementation",
}
TEST_CONFIGURATIONS = {
    "testImplementation", "testCompileOnly", "testRuntimeOnly", "androidTestImplementation",
    "testDebugImplementation", "testReleaseImplementation", "androidTestDebugImplementation",
}


def direct_caller(tokens, openings, newlines, index, end):
    """Только отдельное объявление в блоке dependencies или плоском фрагменте."""
    def starts_statement(pos):
        if pos == 0 or tokens[pos - 1] in {"{", ";"}:
            return True
        return pos in newlines and tokens[pos - 1] not in {".", "=", ",", "+", "-", "else"}

    start = index - 2
    if start < 0 or tokens[index - 1] != "(" or not starts_statement(start):
        return None
    if len(openings) == 2:
        block = openings[0]
        if block < 1 or tokens[block - 1:block + 1] != ["dependencies", "{"]:
            return None
        if not starts_statement(block - 1):
            return None
    elif len(openings) != 1:
        return None

    close = end + 1
    if tokens[close:close + 1] == [","]:
        close += 1
    if tokens[close:close + 1] != [")"]:
        return None
    after = close + 1
    if after < len(tokens) and tokens[after] not in {"}", ";"}:
        if after not in newlines or tokens[after] in {".", "?", "{", "[", "("}:
            return None
    return tokens[start]


def calls(source, name, *, with_caller=False):
    """Выделяет плоские вызовы, по запросу возвращает также имя прямого вызова снаружи."""
    tokens, newlines = [], set()
    previous = 0
    for match in KOTLIN_TOKEN.finditer(source):
        token = match[0]
        if token.startswith("/*") and "/*" in token[2:]:
            raise ValueError("unsupported nested Kotlin comment")
        if not token.startswith(("//", "/*")):
            if "\n" in source[previous:match.start()]:
                newlines.add(len(tokens))
            tokens.append(token)
            previous = match.end()
    openings = []
    for index, token in enumerate(tokens[:-1]):
        if token in {"(", "[", "{"}:
            openings.append(index)
        elif token in {")", "]", "}"} and openings:
            opening = openings.pop()
            # Перенос после условия if не отделяет его от тела ветки.
            if token == ")" and opening > 0 and tokens[opening - 1] == "if":
                newlines.discard(index + 1)
        if token in ("projects", "`projects`") and tokens[index + 1] == ".":
            raise ValueError("unsupported Gradle project accessor")
        if token in (name, f"`{name}`") and tokens[index + 1] == "(":
            args = []
            for end in range(index + 2, len(tokens)):
                part = tokens[end]
                if part == ")":
                    break
                if part == "(":
                    raise ValueError(f"unsupported nested {name} arguments")
                args.append(part)
            else:
                raise ValueError(f"unclosed {name} declaration")
            value = "".join(args)
            if with_caller:
                yield value, direct_caller(tokens, openings, newlines, index, end)
            else:
                yield value


def gradle_edges(root=ROOT):
    """Прямые production-декларации. Наследование и разрешение зависимостей проверяет Gradle."""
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
        for args, caller in calls(text, "project", with_caller=True):
            candidate = re.fullmatch(rf'(?:path=)?{module}(?:,(?:configuration=)?"[\w-]+")?,?', args)
            if not candidate:
                raise ValueError("unsupported project arguments")
            if caller in TEST_CONFIGURATIONS:
                continue
            if caller not in PRODUCTION_CONFIGURATIONS:
                raise ValueError("unsupported project configuration")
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
            sources = {
                "app": 'implementation(project(":vpn")); implementation(project( path = ":designsystem", ))',
                "vpn": 'api(project(\n path /* here */ = ":engine", configuration = "default"\n))',
                "engine": '// implementation(project(":app"))\n/* project(":vpn") */\n'
                          'val literal = """ project(":app") """\n'
                          r'val escaped = "implementation(project(\":app\"))"',
                "designsystem": "",
            }
            for name, source in sources.items():
                (root / name).mkdir()
                (root / name / "build.gradle.kts").write_text(source, encoding="utf8")

            def graph(module, source):
                path = root / module / "build.gradle.kts"
                path.write_text(source, encoding="utf8")
                try:
                    return gradle_edges(root)
                finally:
                    path.write_text(sources[module], encoding="utf8")

            self.assertEqual(list(calls('include(":app")', "include")), ['":app"'])
            self.assertEqual(list(calls(sources["app"], "project")), ['":vpn"', 'path=":designsystem",'])
            production = gradle_edges(root)
            self.assertEqual(production, LAYERS)
            check_production(production)

            test_block = 'dependencies {\n    testImplementation(\n        project(path = ":app")\n    )\n}'
            with self.subTest(block="testImplementation"):
                production = graph("engine", test_block)
                check_production(production)
                self.assertEqual(production, LAYERS)
            with self.subTest(block="implementation"):
                production = graph("engine", test_block.replace("testImplementation", "implementation"))
                self.assertEqual(production["engine"], {"app"})
                with self.assertRaisesRegex(ValueError, "cyclic"):
                    check_production(production)

            with self.subTest(literal="brace"):
                self.assertEqual(graph("engine", "val brace = '{'\n" + test_block), LAYERS)

            for scope in ("testImplementation", "testCompileOnly", "testRuntimeOnly",
                          "androidTestImplementation", "testDebugImplementation",
                          "testReleaseImplementation", "androidTestDebugImplementation"):
                with self.subTest(test_scope=scope):
                    production = graph("engine", f'{scope} /* test */ (\n'
                                       '    project(path /* here */ = ":app", configuration = "default",),\n)')
                    self.assertEqual(production, LAYERS)
                    check_production(production)

            for scope in ("implementation", "api", "compileOnly", "runtimeOnly",
                          "debugImplementation", "releaseImplementation"):
                with self.subTest(production_scope=scope):
                    production = graph("designsystem", f'{scope}(project(":engine"))')
                    self.assertEqual(production["designsystem"], {"engine"})
                    with self.assertRaisesRegex(ValueError, "forbidden production dependency"):
                        check_production(production)

            for module, target, error in (("engine", "app", "cyclic"),
                                          ("designsystem", "engine", "forbidden production dependency")):
                dependency = f'implementation(project(path = ":{target}"))'
                for test_target in (target, "vpn"):
                    test = f'testImplementation(project(":{test_target}"))'
                    for pair in ((test, dependency), (dependency, test)):
                        with self.subTest(module=module, pair=pair):
                            production = graph(module, "\n".join(pair))
                            self.assertEqual(production[module], {target})
                            with self.assertRaisesRegex(ValueError, error):
                                check_production(production)

            unsupported = "unsupported project configuration"
            vpn = 'implementation(project(":vpn"))'
            design = 'implementation(project(":designsystem"))'
            test_only = 'testImplementation(project(":engine"))'
            for branch in (
                f"if (enabled) {vpn}",
                f"if (enabled)\n        {vpn}",
                f"if /* flag */ (\n    ready(check())\n) // branch\n    {vpn}",
                f"if (enabled) {{ {vpn} }} else {{ other() }}",
                f"if (enabled) other() else {vpn}",
                f"if (enabled) other()\n    else /* fallback */\n        {vpn}",
                f"if (enabled) {{ other() }} else {{ {vpn} }}",
                f"if (enabled) other() else if (ready())\n        {vpn}",
                f"{vpn}\n    if (enabled)\n        {test_only}",
            ):
                with self.subTest(conditional=branch):
                    with self.assertRaisesRegex(ValueError, unsupported):
                        graph("app", f"dependencies {{\n    {branch}\n    {design}\n}}")

            block = f"dependencies {{\n    {vpn}\n    {design}\n}}"
            for prefix in ("if (enabled) ", "if (ready()) // branch\n",
                           "if (enabled) other() else\n", "if (enabled) { other() } else "):
                with self.subTest(conditional_block=prefix):
                    with self.assertRaisesRegex(ValueError, unsupported):
                        graph("app", prefix + block)

            for source in (
                block,
                f"dependencies {{ {vpn} // first\n    {test_only}\n    /* next */ {design} }}",
                f"if (enabled) other()\n{block}",
                f"dependencies {{ if (enabled) {{ other() }} else {{ fallback() }}\n    {vpn}\n    {design} }}",
                f"dependencies {{ if (enabled) other() else fallback()\n    {vpn}\n    {design} }}",
            ):
                with self.subTest(standalone=source):
                    self.assertEqual(graph("app", source), LAYERS)

            for source, error in (
                ('implementation(project(path = target))', "unsupported project arguments"),
                ('testImplementation(project(path = target))', "unsupported project arguments"),
                ('testImplementation(project(":$target"))', "unsupported project arguments"),
                ('implementation(project(path = listOf(":app").single()))', "unsupported nested project arguments"),
                ('implementation(projects.app)', "unsupported Gradle project accessor"),
                ('testImplementation(`projects`.app)', "unsupported Gradle project accessor"),
                ('unknown(`project`(":app"))', unsupported),
                ('custom.dependencies { testImplementation(project(":app")) }', unsupported),
                ('dependencies { constraints { testImplementation(project(":app")) } }', unsupported),
                ('val d =\ntestImplementation(project(":app"))', unsupported),
                ('testImplementation(project(":app"))\n.also {}', unsupported),
                ('add("testImplementation", project(":app"))', unsupported),
                ('implementation(wrapper(project(":app")))', unsupported),
                ('implementation(testImplementation(project(":app")))', unsupported),
                ('val dependency = project(":app")', unsupported),
                ('val dependency = testImplementation(project(":app"))', unsupported),
                ('custom.testImplementation(project(":app"))', unsupported),
                ('custom { testImplementation(project(":app")) }', unsupported),
                ('testImplementation(project(":app"), other)', unsupported),
                ('testImplementation(project(":app")).also {}', unsupported),
                ('testImplementation(project(":app")) { exclude(group = "a") }', unsupported),
            ):
                with self.subTest(unsupported=source):
                    with self.assertRaisesRegex(ValueError, error):
                        graph("engine", source)

            for scope in ("unknownConfiguration", "customTestImplementation", "testImplementationExtra"):
                with self.subTest(duplicate=scope):
                    with self.assertRaisesRegex(ValueError, unsupported):
                        graph("app", sources["app"] + f'\n{scope}(project(":vpn"))')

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
