"""The project folder as text, for checking that a dataset holds what you expect.

:func:`overview` names what is at the top and counts each subject's scans.
:func:`tree` lists one folder. Both only read directory listings, and neither
follows a linked folder or looks inside ``sourcedata/``: the scanner files there
run to thousands per scan.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

_SCANS = (".nii", ".nii.gz")
#: Entries :func:`tree` lists before it stops.
LIMIT = 400


def _entries(folder: str | Path) -> list[os.DirEntry[str]] | None:
    """Folders first, then files, by name. ``None`` if it cannot be read."""
    try:
        with os.scandir(folder) as found:
            # `is_dir` follows links, so a linked folder sorts with the folders.
            return sorted(found, key=lambda e: (not e.is_dir(), e.name))
    except OSError:
        return None


def _branch(names: list[str]) -> list[str]:
    return [("└── " if i == len(names) - 1 else "├── ") + n for i, n in enumerate(names)]


def _plural(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _subjects(folder: str | Path) -> int:
    return sum(e.name.startswith("sub-") and e.is_dir() for e in _entries(folder) or [])


def _scans(subject: str | Path) -> str:
    """``2 sessions · anat 1, func 8``: images in each kind of folder, over all sessions."""
    inside = _entries(subject)
    if inside is None:
        return "can't be read"
    sessions = [e for e in inside if e.name.startswith("ses-") and e.is_dir()]
    kinds: Counter[str] = Counter()
    for parent in [e.path for e in sessions] or [str(subject)]:
        for kind in _entries(parent) or []:
            if kind.is_dir():
                files = _entries(kind.path) or []
                kinds[kind.name] += sum(f.name.endswith(_SCANS) for f in files)
    scans = ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) or "no scans"
    return f"{_plural(len(sessions), 'session')} · {scans}" if sessions else scans


def overview(project: str | Path) -> str:
    """The top of the project folder, each subject's scans, and each results folder."""
    top = _entries(project)
    if top is None:
        return f"{project} can't be read"
    lines = []
    for entry in top:
        name = entry.name
        if not entry.is_dir():
            lines.append(name)
        elif entry.is_symlink():
            lines.append(f"{name}/  → {os.readlink(entry.path)}")
        elif name.startswith("sub-"):
            lines.append(f"{name}/  {_scans(entry.path)}")
        elif name == "sourcedata":
            lines.append(f"{name}/  {_plural(_subjects(entry.path), 'subject')}")
        else:
            lines.append(f"{name}/")
    out = [f"{Path(project).name}/"]
    for line, entry in zip(_branch(lines), top, strict=True):
        out.append(line)
        if entry.name == "derivatives" and not entry.is_symlink():
            results = [e for e in _entries(entry.path) or [] if e.is_dir()]
            named = [f"{e.name}/  {_plural(_subjects(e.path), 'subject')}" for e in results]
            stem = "    " if entry is top[-1] else "│   "
            out += [stem + branch for branch in _branch(named)]
    return "\n".join(out)


def folders(project: str | Path) -> list[str]:
    """What :func:`tree` is worth opening on: each subject, then each results folder."""
    subjects = [e.name for e in _entries(project) or [] if e.name.startswith("sub-") and e.is_dir()]
    results = [e.name for e in _entries(Path(project) / "derivatives") or [] if e.is_dir()]
    return [*subjects, *(f"derivatives/{name}" for name in results)]


def tree(folder: str | Path, *, limit: int = LIMIT) -> tuple[str, bool]:
    """``(every folder and file under it, whether it stopped at *limit*)``."""

    def walk(at: str | Path, stem: str) -> Iterator[str]:
        found = _entries(at)
        if found is None:
            yield f"{stem}└── (can't be read)"
            return
        for i, entry in enumerate(found):
            last = i == len(found) - 1
            inside = entry.is_dir() and not entry.is_symlink()
            link = f" → {os.readlink(entry.path)}" if entry.is_symlink() else ""
            slash = "/" if entry.is_dir() else ""
            yield f"{stem}{'└── ' if last else '├── '}{entry.name}{slash}{link}"
            if inside:
                yield from walk(entry.path, stem + ("    " if last else "│   "))

    lines = [f"{Path(folder).name}/"]
    for line in walk(folder, ""):
        if len(lines) > limit:
            return "\n".join(lines), True
        lines.append(line)
    return "\n".join(lines), False
