"""Проверка литералов цвета и размера в Kotlin-коде :app для ROADMAP 2.4g."""

import re
import sys
from pathlib import Path


APP_MAIN = Path(__file__).resolve().parents[1] / "app" / "src" / "main"
FORBIDDEN = re.compile(
    r"\bColor\s*\("
    r"|(?<![\w.])(?:0[xX][\da-fA-F_]+|0[bB][01_]+"
    r"|\d[\d_]*(?:\.[\d_]+)?(?:[eE][+-]?[\d_]+)?)[fFlL]?\s*\.\s*dp\b"
)


def main():
    violations = []
    for path in sorted(APP_MAIN.rglob("*.kt")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for match in FORBIDDEN.finditer(source):
            line_index = source.count("\n", 0, match.start())
            violations.append(f"{path.relative_to(APP_MAIN)}:{line_index + 1}: {lines[line_index].strip()}")

    if violations:
        print("\n".join(violations), file=sys.stderr)
        print("Use design system colors and dimensions in :app.", file=sys.stderr)
        return 1

    print("2.4g: no Color(...) calls or numeric dp literals in :app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
