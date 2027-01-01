"""Проверка общей темы фона и системных панелей при старте Activity."""

from pathlib import Path
import re
import subprocess
import sys


REPO = Path(__file__).resolve().parents[1]
ACTIVITY = "app/src/main/kotlin/org/adaptivedpi/android/MainActivity.kt"


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args], encoding="utf-8").strip()


def check(source):
    startup, _, composition = source.partition("setContent {")
    if not composition:
        return "Не найдено создание Compose-экрана"
    if not re.search(
        r"val initialAppearance = appearanceSettings\.appearance\.value\.value\s+"
        r"val systemDark = \(resources\.configuration\.uiMode and Configuration\.UI_MODE_NIGHT_MASK\) ==\s+"
        r"Configuration\.UI_MODE_NIGHT_YES\s+"
        r"val initialDark = initialAppearance\.mode\.isDark\(systemDark\)\s+"
        r"window\.setBackgroundDrawable\(ColorDrawable\(AdaptiveDpiTheme\.windowBackground\(initialAppearance, systemDark\)\.toArgb\(\)\)\)\s+"
        r"updateSystemBars\(initialDark, enforceNavigationContrast = true\)",
        startup,
    ):
        return "До создания Compose-экрана фон и панели должны учитывать один сохранённый режим темы"
    if not re.search(
        r"val mode = appearance\.value\.mode\s+"
        r"val useDarkTheme = mode\.isDark\(isSystemInDarkTheme\(\)\)\s+"
        r"SideEffect \{ updateSystemBars\(useDarkTheme\) }",
        composition,
    ):
        return "Панели должны обновляться при изменении темы в Compose"
    if not re.search(
        r"fun updateSystemBars\(dark: Boolean, enforceNavigationContrast: Boolean = false\) \{"
        r"\s+val transparent = android\.graphics\.Color\.TRANSPARENT\s+"
        r"val style = if \(dark\) SystemBarStyle\.dark\(transparent\) "
        r"else SystemBarStyle\.light\(transparent, transparent\)\s+"
        r"val navigationStyle = if \(enforceNavigationContrast\) \{\s+"
        r"SystemBarStyle\.auto\(transparent, transparent\) \{ dark }\s+"
        r"} else \{\s+style\s+}\s+"
        r"enableEdgeToEdge\(statusBarStyle = style, navigationBarStyle = navigationStyle\)",
        composition,
    ):
        return "Старт должен сохранять платформенный контраст панели навигации и учитывать тему приложения"
    return None


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    revision = git("rev-parse", "--verify", "--end-of-options", f"{sys.argv[1] if len(sys.argv) > 1 else 'HEAD'}^{{commit}}")
    tree = git("rev-parse", f"{revision}^{{tree}}")
    issue = check(git("show", f"{revision}:{ACTIVITY}"))
    print(f"Git {revision}, tree {tree}")
    print(f"FAIL {issue}" if issue else "PASS старт, обновление темы и политика контраста панели навигации")
    sys.exit(int(issue is not None))
