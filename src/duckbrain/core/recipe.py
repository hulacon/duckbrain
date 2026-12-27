"""One results folder holds results made one way.

fMRIPrep, MRIQC and QSIPrep each write every subject into one folder. Change the
version, or anything else that changes the numbers, halfway through a study, and
the subjects in that folder can no longer be compared. The folder does not say
so either: each run overwrites its ``dataset_description.json``, which then
names the last version for all of them.

So the first launch into an empty folder records its **recipe** there, in
:data:`RECIPE_FILE`, and a launch with a different one is refused. The way out is
a new folder: :func:`set_aside` renames the old one, and everybody is run again.

**The record is in the folder, not in the submission log.** The log is about the
project. Rename a folder and start again, and the log still lists the runs that
filled the old one. A file in the folder goes where the folder goes.

A folder from before this has no record. What can be read about it is read
(:func:`_infer`), what cannot be is not held against it, and its next launch
records the result. A version is taken from the submission log, never from what
the tool reports about itself: a container's tag and that need not agree
(``consistency._check_container_drift``).

CPUs, memory and time are not in a recipe. Neither are output spaces: another
one adds files and changes none.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .fileio import atomic_write_text, locked

if TYPE_CHECKING:
    from ..config import Config

RECIPE_FILE = ".duckbrain-recipe.json"

#: ``{folder under derivatives: (tool, the stages that write into it)}``.
TREES: dict[str, tuple[str, tuple[str, ...]]] = {
    "fmriprep": ("fMRIPrep", ("fmriprep_fit", "fmriprep", "freesurfer")),
    "mriqc": ("MRIQC", ("mriqc",)),
    "qsiprep": ("QSIPrep", ("qsiprep",)),
}

#: What each part of a recipe is called when two differ.
LABELS = {
    "version": "The version",
    "script": "The script",
    "input": "The input",
    "surfaces": "The source of brain surfaces",
    "surface_inputs": "The way surfaces were built",
    "alignment": "The alignment",
    "t1w": "The T1w selection",
    "arguments": "The set of extra arguments",
    "voxel_size": "The output voxel size",
    "grouping": "The distortion grouping",
    "yado": "The version of YADO",
    "yado_method": "The way duckbrain runs YADO",
    "yado_mask": "The source of the brain mask",
    "gpu": "The type of GPU",
}

#: The part of fMRIPrep's recipe a FreeSurfer recon decides.
_SURFACE_KEYS = ("surfaces", "surface_inputs", "t1w")

_OWN_SURFACES = "fMRIPrep's own"
_INPUTS = {
    "raw": "the BIDS dataset",
    "nordic": "NORDIC's output",
    "raw+gnc": "gradunwarp's output",
    "nordic+gnc": "NORDIC's output, then gradunwarp's",
}

#: Arguments that change how a job runs and not what it writes.
_HARMLESS = frozenset(
    "--omp-nthreads --nthreads --nprocs --n-cpus --mem --mem-mb --low-mem --stop-on-first-crash "
    "--notrack --resource-monitor --write-graph --verbose -v -vv -vvv".split()
)


class RecipeError(ValueError):
    """A launch that would put two kinds of result in one folder."""


@dataclass(frozen=True)
class Recorded:
    """What is known about how the results in a folder were made."""

    recipe: dict[str, str] = field(default_factory=dict)
    #: Parts its subjects already disagree on, with every value found.
    mixed: dict[str, tuple[str, ...]] = field(default_factory=dict)
    spaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Conflict:
    """Why *tree* cannot take results made as the config now says."""

    tree: str
    folder: Path
    tool: str
    #: ``{part: (in the folder, in the config)}``.
    changed: dict[str, tuple[str, str]]
    mixed: dict[str, tuple[str, ...]]

    def summary(self, *, saved: bool = True) -> str:
        """What differs, one part per sentence; *saved* is whether the project says it yet."""
        now_is = "is now" if saved else "would be"
        said = [
            f"{_label(k)} differs between subjects ({', '.join(v)})" for k, v in self.mixed.items()
        ]
        said += [
            f"{_label(k)} was {was or 'not set'} and {now_is} {now or 'not set'}"
            for k, (was, now) in self.changed.items()
        ]
        return " ".join(f"{s}." for s in said)

    def message(self) -> str:
        start = "start a new folder on the Pipeline page, which keeps the old one."
        return (
            f"{self.folder} holds results made another way. {self.summary()} One folder holds "
            "results made one way, so that subjects can be compared. "
            + (start.capitalize() if self.mixed else f"Set it back, or {start}")
        )


def trees(config: Config) -> dict[str, tuple[str, tuple[str, ...]]]:
    """:data:`TREES`, and the folder of each step the project adds itself."""
    from .project_steps import project_steps

    own = {s.folder: (s.label, (s.name,)) for s in project_steps(config).values()}
    return {**TREES, **own}


def _label(part: str) -> str:
    """What a part is called. A project step's are its files and what it uses."""
    return LABELS.get(part, part)


def tree_for(stage: str, config: Config | None = None) -> str | None:
    """The shared results folder *stage* writes into, if it has one."""
    known = TREES if config is None else trees(config)
    return next((t for t, (_, stages) in known.items() if stage in stages), None)


def tree_dir(config: Config, tree: str) -> Path:
    return Path(config["paths"]["derivatives_dir"]) / tree


def subjects_in(folder: Path) -> list[str]:
    """Labels of the subjects with anything in *folder*, a file at its top included."""
    try:
        with os.scandir(folder) as entries:
            named = [re.match(r"sub-([A-Za-z0-9]+)", e.name) for e in entries]
    except OSError:
        return []
    return sorted({m[1] for m in named if m})


# ---- the recipe a config asks for ----------------------------------------


def _arguments(flags: str) -> str:
    """*flags* with the harmless ones gone and the order not mattering."""
    groups: list[list[str]] = []
    for token in shlex.split(flags):
        if token.startswith("-") and not re.fullmatch(r"-[\d.]+", token) or not groups:
            groups.append([token])
        else:
            groups[-1].append(token)
    kept = [" ".join(g) for g in groups if g[0].split("=")[0] not in _HARMLESS]
    return " ".join(sorted(kept))


def recipe(config: Config, tree: str, params: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Everything in *config* that changes the numbers *tree*'s tool writes.

    *params* are one launch's own overrides. A part whose setting cannot be read
    is left out: the launch refuses that itself, and says what is wrong with it.
    """
    from .anat import t1w_rec
    from .consistency import configured_arm
    from .freesurfer import expected_recon_inputs, fs_version, use_external_fs
    from .qsiprep import output_resolution, parse_output_resolution
    from .subject_fit import SubjectFitError, subject_fit

    if tree not in TREES:
        from . import project_steps as own

        step = next(s for s in own.parse_steps(config) if s.folder == tree)
        return own.recipe(config, step)
    params = params or {}
    section = config.get(tree, {})

    def surface_inputs() -> str:
        return ", ".join(f"{k} {v}" for k, v in expected_recon_inputs(config).items() if v)

    def voxel_size() -> str:
        asked = params.get("output_resolution")
        size = output_resolution(config) if asked in (None, "") else parse_output_resolution(asked)
        return "" if size is None else f"{size:g} mm"

    parts: dict[str, Callable[[], str]] = {
        "version": lambda: str(config.get("containers", {}).get(f"{tree}_version") or "")
    }
    if tree == "fmriprep":
        parts |= {
            "input": lambda: _INPUTS[configured_arm(config)],
            "surfaces": lambda: (
                f"FreeSurfer {fs_version(config)}" if use_external_fs(config) else _OWN_SURFACES
            ),
            "alignment": lambda: (
                "all of a subject's sessions together"
                if subject_fit(config)
                else "each session on its own"
            ),
        }
        if use_external_fs(config):  # fMRIPrep's own has none of these choices
            parts["surface_inputs"] = surface_inputs
    if tree == "qsiprep":
        parts |= {
            "voxel_size": voxel_size,
            "grouping": lambda: "patched" if section.get("patch_grouping") else "QSIPrep's own",
        }
    if tree in ("fmriprep", "qsiprep"):
        parts |= {
            "t1w": lambda: f"rec-{t1w_rec(config)}" if t1w_rec(config) else "all",
            "arguments": lambda: _arguments(
                str(params.get("extra_flags", section.get("extra_flags", "")) or "")
            ),
        }
    out = {}
    for name, read in parts.items():
        try:
            out[name] = read()
        except (ValueError, KeyError, SubjectFitError):
            continue
    if not out.get("version"):
        out.pop("version", None)
    return out


# ---- the recipe a folder holds -------------------------------------------


def _read_stamp(folder: Path) -> Recorded | None:
    try:
        data = json.loads((folder / RECIPE_FILE).read_text(encoding="utf-8"))
        return Recorded(
            {str(k): str(v) for k, v in data["recipe"].items()},
            spaces=tuple(map(str, data.get("output_spaces", []))),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _wrote_since(unit: Path, when: str) -> bool:
    """Whether anything appeared in *unit* after *when*, by its folders' own times."""
    try:
        started = datetime.fromisoformat(when).timestamp()
    except ValueError:
        return False
    for folder in (unit, *(unit / d for d in ("anat", "func", "dwi"))):
        try:
            if folder.stat().st_mtime >= started:
                return True
        except OSError:
            continue
    return False


def _logged_versions(config: Config, tree: str, folder: Path) -> tuple[str, ...]:
    """Versions of the last run that wrote each unit in *folder*.

    A row counts only if its unit gained something after it: a job that was
    cancelled, or is still waiting, made nothing here.
    """
    from .pipeline import read_submissions

    if tree not in TREES:
        return ()
    rows = read_submissions(config)
    stages = [s for s in TREES[tree][1] if s != "freesurfer"]
    latest: dict[tuple[str, str], str] = {}
    for row in rows[rows["stage"].isin(stages)].to_dict("records"):
        sub, ses, version = str(row["subject"]), str(row["session"]), str(row["tool_version"])
        unit = folder / f"sub-{sub}" / (f"ses-{ses}" if ses else "")
        if version and _wrote_since(unit, str(row["timestamp"])):
            latest[(sub, ses)] = version
    return tuple(sorted(set(latest.values())))


def recon_kinds(config: Config, folder: Path) -> dict[str, list[str]]:
    """``{which FreeSurfer: subjects}`` for the subjects with results in *folder*.

    Read from each recon's build stamp. fMRIPrep's own FreeSurfer is a 7; anything
    from 8 on was built outside it.
    """
    from .freesurfer import build_stamp, stamp_version

    kinds: dict[str, list[str]] = {}
    for sub in subjects_in(folder):
        version = stamp_version(build_stamp(folder / "sourcedata" / "freesurfer" / f"sub-{sub}"))
        if version:
            own = int(version.split(".")[0]) < 8
            kinds.setdefault(_OWN_SURFACES if own else f"FreeSurfer {version}", []).append(sub)
    return kinds


def _infer(config: Config, tree: str, folder: Path) -> Recorded:
    """What the results themselves, and the log, say about an unrecorded folder."""
    found: dict[str, tuple[str, ...]] = {"version": _logged_versions(config, tree, folder)}
    if tree == "fmriprep":
        from .qc_report import fmriprep_input_variant

        arm = fmriprep_input_variant(config)
        found["input"] = (_INPUTS[arm],) if arm in _INPUTS else ()
        found["surfaces"] = tuple(sorted(recon_kinds(config, folder)))
    return Recorded(
        {k: v[0] for k, v in found.items() if len(v) == 1},
        {k: v for k, v in found.items() if len(v) > 1},
    )


#: One entry per folder: the status board asks once per cell, and inferring
#: opens a file per subject.
_inferred: dict[str, tuple[tuple[int, ...], Recorded]] = {}


def recorded(config: Config, tree: str) -> Recorded:
    """How the results in *tree* were made, as far as anything says."""
    from .pipeline import _submission_log_path

    folder = tree_dir(config, tree)
    stamp = _read_stamp(folder)
    if stamp is not None:
        return stamp

    def changed(path: Path) -> int:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    seen = tuple(
        changed(p)
        for p in (
            folder,
            folder / "dataset_description.json",
            folder / "sourcedata" / "freesurfer",
            _submission_log_path(config),
        )
    )
    known = _inferred.get(str(folder))
    if known is None or known[0] != seen:
        known = _inferred[str(folder)] = (seen, _infer(config, tree, folder))
    return known[1]


# ---- the rule ------------------------------------------------------------


def conflict(
    config: Config, stage: str, params: Mapping[str, Any] | None = None
) -> Conflict | None:
    """What stops *stage* from adding to its results folder, or ``None``."""
    tree = tree_for(stage, config)
    if tree is None or not config.get("paths", {}).get("derivatives_dir"):
        return None  # no project, so no folder
    folder = tree_dir(config, tree)
    if not subjects_in(folder):
        return None
    has, wants = recorded(config, tree), recipe(config, tree, params)
    if stage == "freesurfer":
        # A recon ends up inside fMRIPrep's folder, and decides only this much of it.
        wants = {k: v for k, v in wants.items() if k in _SURFACE_KEYS}
    changed = {
        k: (has.recipe[k], now)
        for k, now in wants.items()
        if k in has.recipe and has.recipe[k] != now
    }
    mixed = {k: v for k, v in has.mixed.items() if k in wants}
    if tree == "mriqc" and not changed and not mixed and "version" not in has.recipe:
        changed = _mriqc_format(config, wants.get("version", ""))
    return (
        Conflict(tree, folder, trees(config)[tree][0], changed, mixed) if changed or mixed else None
    )


def _mriqc_format(config: Config, version: str) -> dict[str, tuple[str, str]]:
    """MRIQC changed its file format at 26, which dates results nothing else does."""
    from .mriqc import configured_format, output_format_conflict

    if not output_format_conflict(config):
        return {}
    was = "24.x or older" if configured_format(config) == "parquet" else "26.x or newer"
    return {"version": (was, version)}


def lock_path(config: Config, tree: str) -> Path:
    """Beside the job logs: a lock inside the folder would be renamed with it."""
    from .pipeline import _resolve_log_dir

    return Path(_resolve_log_dir(config)) / f"recipe-{tree}"


def claim(
    config: Config,
    stage: str,
    params: Mapping[str, Any] | None,
    waiting: Callable[[], list[str]],
) -> None:
    """Record *stage*'s recipe in its folder, or raise :class:`RecipeError`.

    Called just before a job is submitted. *waiting* names the project's jobs
    that will write into the folder: with one queued under another recipe, an
    empty folder is already spoken for.
    """
    tree = tree_for(stage, config)
    if tree is None or stage == "freesurfer":
        return
    folder = tree_dir(config, tree)
    folder.mkdir(parents=True, exist_ok=True)
    with locked(lock_path(config, tree)):
        if found := conflict(config, stage, params):
            raise RecipeError(found.message())
        stamp, wants = _read_stamp(folder), recipe(config, tree, params)
        if stamp is not None:
            differs = [k for k, v in wants.items() if stamp.recipe.get(k, v) != v]
            if not differs:
                return
            if jobs := waiting():
                parts = ", ".join(_label(k).removeprefix("The ") for k in differs)
                raise RecipeError(
                    f"{', '.join(jobs)} will write into {folder} with another {parts}. Wait for "
                    "it to finish, or cancel it, first."
                )
        adopted = bool(subjects_in(folder))
        record: dict[str, Any] = {
            "about": "How the results in this folder are made. duckbrain refuses to add any "
            "made another way.",
            "recipe": {**wants, **(recorded(config, tree).recipe if adopted else {})},
            "written": datetime.now().isoformat(timespec="seconds"),
            # The results came first: parts nothing recorded are the settings of the
            # launch that wrote this, not a finding about earlier runs.
            "adopted": adopted,
        }
        if tree == "fmriprep":
            spaces = config.get("fmriprep", {}).get("output_spaces", [])
            record["output_spaces"] = spaces.split() if isinstance(spaces, str) else list(spaces)
        atomic_write_text(folder / RECIPE_FILE, json.dumps(record, indent=2) + "\n")


def set_aside(config: Config, tree: str) -> Path:
    """Rename *tree*'s folder after the version that filled it; return its new path.

    Only the renaming. ``pipeline.start_new_folder`` checks first that no job is
    writing there.
    """
    folder, has = tree_dir(config, tree), recorded(config, tree)
    version = "mixed" if "version" in has.mixed else has.recipe.get("version", "old")
    name = f"{folder.name}_{re.sub(r'[^A-Za-z0-9.]+', '-', version)}"
    target, n = folder.with_name(name), 2
    while target.exists():
        target, n = folder.with_name(f"{name}_{n}"), n + 1
    folder.rename(target)
    return target
