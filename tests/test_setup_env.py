"""scripts/setup_env.sh names runtime packages that pyproject.toml declares.

The script's smoke test imports the runtime set by name, and its pip-shadowing
guard greps for the same names. Neither reads ``pyproject.toml``, so a dependency
swap there leaves the script importing a package the env no longer installs: the
tomli-w → tomlkit migration did exactly that, and every fresh build then failed
with ``ModuleNotFoundError`` before recording ``.conda-prefix``. Nothing in CI
runs the script (it needs conda and the shared prefix), so this is the check.
"""

import re

import tomlkit

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "setup_env.sh"


def _declared_runtime() -> set[str]:
    project = tomlkit.parse((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    names = set()
    for spec in project["project"]["dependencies"]:
        names.add(re.split(r"[<>=!~\[; ]", str(spec), maxsplit=1)[0].lower().replace("_", "-"))
    return names


def _smoke_imports() -> list[str]:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"^import streamlit, (.+)$", text, flags=re.MULTILINE)
    assert match, "setup_env.sh's smoke test no longer has its runtime import line"
    return ["streamlit", *(m.strip() for m in match.group(1).split(","))]


def test_every_smoke_import_is_a_declared_runtime_dependency():
    declared = _declared_runtime()
    imported = _smoke_imports()
    assert len(imported) >= 5, imported  # not vacuous
    undeclared = [m for m in imported if m.replace("_", "-") not in declared]
    assert not undeclared, f"setup_env.sh imports undeclared packages: {undeclared}"


def test_shadow_guard_names_only_declared_packages_or_numpy():
    # numpy is transitive (pandas/nibabel) and conda-owned, so the guard names it
    # without pyproject declaring it.
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"grep -iE '\^\(([^)]+)\)\$'", text)
    assert match, "setup_env.sh's pip-shadowing guard no longer greps a package list"
    guarded = match.group(1).split("|")
    declared = _declared_runtime() | {"numpy"}
    undeclared = [m for m in guarded if m.lower() not in declared]
    assert not undeclared, f"shadow guard names undeclared packages: {undeclared}"
