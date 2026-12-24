"""Named starting points for new projects: a lab's or a course's own answers.

Setup asks a new project a dozen things its owner often does not know and the
lab does: the Slurm account, where the containers and the licence file are,
which versions to run, whether to use NORDIC. A preset is a TOML file holding
those answers, written once by whoever does know::

    [preset]
    name = "Example lab"
    description = "Shared containers, fMRIPrep without NORDIC"

    [slurm]
    account = "examplelab"

    [paths]
    containers_dir = "/projects/examplelab/shared/containers"

Everything but ``[preset]`` is **copied** into the new project's
``code/duckbrain.toml`` and is the project's from then on. It is not a config
layer: editing a preset, or deleting it, changes no project that exists. That is
the difference from the per-person defaults it replaced, which were looked up at
every launch.

Presets are ``*.toml`` in ``$DUCKBRAIN_PRESETS_DIR``, or in ``config/presets/``
beside base.toml. ``config/presets/README.md`` is the how-to.

**A mistake in a preset takes it off the list and is shown.** Dropping just the
line that is wrong would start projects without a setting the preset's author
believes they have.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import TOOL_PATH_KEYS, _find_config_dir

if TYPE_CHECKING:
    from ..config import Config

PRESETS_ENV = "DUCKBRAIN_PRESETS_DIR"


class PresetError(ValueError):
    """A preset file cannot be used as written."""


@dataclass(frozen=True)
class Preset:
    """One preset file. ``settings`` is what a new project's config receives."""

    name: str
    description: str
    settings: Config
    path: Path


def presets_dir() -> Path:
    """Where presets are read from. It may not exist."""
    env = os.environ.get(PRESETS_ENV)
    return Path(env) if env else _find_config_dir() / "presets"


def _refuse_unusable(settings: dict[str, Any], sections: set[str]) -> None:
    """Raise for anything a new project could not take from a preset.

    What belongs to one study or one person has no business here, and a
    misspelled section would be copied into every project and read by nothing.
    """
    unknown = sorted(set(settings) - sections)
    if unknown:
        raise PresetError(f"[{unknown[0]}] is not a section a preset may set")
    for section, value in settings.items():
        if not isinstance(value, dict):
            raise PresetError(f"{section} must be a section, not a single value")
    per_study = sorted(set(settings.get("project", {})) & {"name", "authors"})
    if per_study:
        raise PresetError(f"[project] {per_study[0]} belongs to one study")
    paths = sorted(set(settings.get("paths", {})) - set(TOOL_PATH_KEYS))
    if paths:
        raise PresetError(
            f"[paths] {paths[0]} belongs to one project; a preset may set "
            + ", ".join(TOOL_PATH_KEYS)
        )
    if "email" in settings.get("slurm", {}):
        raise PresetError(
            "[slurm] email is one person's; each user sets their own on the Pipeline page"
        )


def read_preset(path: Path) -> Preset:
    """Parse one preset file, or raise :class:`PresetError` saying what is wrong."""
    try:
        with open(path, "rb") as f:
            settings = tomllib.load(f)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PresetError(str(exc)) from exc
    about = settings.pop("preset", {})
    if not isinstance(about, dict):
        raise PresetError("preset must be a section, [preset], not a single value")
    with open(_find_config_dir() / "base.toml", "rb") as f:
        _refuse_unusable(settings, set(tomllib.load(f)))
    return Preset(
        name=str(about.get("name") or path.stem),
        description=str(about.get("description") or ""),
        settings=settings,
        path=path,
    )


def list_presets() -> tuple[list[Preset], list[str]]:
    """The usable presets by name, and one sentence for each file that is not.

    Two files with one name are both left out: a menu showing the name twice
    cannot say which one a project started from.
    """
    try:
        files = sorted(presets_dir().glob("*.toml"))
    except OSError as exc:
        return [], [f"The presets in {presets_dir()} cannot be read: {exc.strerror or exc}."]
    by_name: dict[str, list[Preset]] = {}
    problems = []
    for path in files:
        try:
            preset = read_preset(path)
        except PresetError as exc:
            problems.append(f"The preset {path} is not offered: {exc}.")
        else:
            by_name.setdefault(preset.name, []).append(preset)
    usable = []
    for name, found in sorted(by_name.items()):
        if len(found) == 1:
            usable.extend(found)
        else:
            files_named = ", ".join(str(p.path) for p in found)
            problems.append(f"No preset {name!r} is offered: {files_named} share the name.")
    return usable, problems
