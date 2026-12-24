"""Configuration loader — layered and project-dir-first.

Layers, deep-merged (later wins):

  1. base.toml       shipped defaults (repo ``config/``, or ``DUCKBRAIN_CONFIG_DIR``)
  2. user config     the person's job-email settings, and nothing else.
                     ``~/.config/duckbrain/config.toml`` (or ``DUCKBRAIN_USER_CONFIG``)
  3. project config  project-specific settings that live INSIDE the project:
                     ``<project_dir>/code/duckbrain.toml``

The **project directory is the anchor**: ``sourcedata/``, ``derivatives/`` and
``code/`` are derived from it automatically, so a user only has to point
duckbrain at one directory. The project is chosen via ``load_config(project_dir=...)``
or the ``DUCKBRAIN_PROJECT_DIR`` environment variable.

**Anything that can change an output is read from the project config.** Two people
on one project otherwise run different pipelines: the version, container or
licence file came from whoever pressed the button. The user config, and a
``local.toml`` beside base.toml, used to supply those. Neither does now. What an
old file still holds is offered for writing into the project
(:func:`unstated_settings`, :func:`pin_settings`), never applied.

Container versions go one step further: with a project open, one it does not
state is empty, not the shipped default, and the stage that needs it is refused.
A default would otherwise change under the project at the next duckbrain update.
A new project starts with them written (:func:`seed_project_config`), from the
defaults or from a preset (:mod:`duckbrain.core.presets`).
"""

from __future__ import annotations

import copy
import getpass
import hashlib
import os
import re
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core.dcm2bids_config import FmapRule, TaskRule
    from .core.series_types import TypeRule

import tomllib

#: The merged configuration mapping — what ``load_config`` returns and what the
#: ``config`` parameter means everywhere in the package.
#:
#: ``Any`` is the honest value type, not a placeholder for a better one. This is
#: four TOML files deep-merged (see the module docstring): a section holds
#: strings, ints, bools, lists and further sections, chosen by the user, and no
#: layer is required to supply any given key. A ``TypedDict`` would have to
#: declare every key optional to stay true, which buys nothing a ``.get()``
#: doesn't already say.
#:
#: It is a name rather than an inline spelling because ``config: Config`` says
#: *which* mapping — 90-odd signatures take one, and a reader landing on
#: ``core/mriqc.py`` has otherwise no way to tell duckbrain's layered config from
#: a sidecar or a job-parameter dict, both of which are also ``dict[str, Any]``.
#: Import it under ``TYPE_CHECKING``: it is transparent to mypy, so it costs a
#: runtime import for nothing.
Config = dict[str, Any]

PROJECT_ENV = "DUCKBRAIN_PROJECT_DIR"
USER_CONFIG_ENV = "DUCKBRAIN_USER_CONFIG"

# Keys under [paths] a project states for itself, because no path can be derived
# for them from the project directory.
TOOL_PATH_KEYS = ("containers_dir", "fs_license", "nordic_toolbox_dir", "work_dir")

# What the user config may set: how one person hears about their own jobs. Its
# other live section, [recent], is read straight from the file, not merged.
_PERSONAL_SLURM_KEYS = ("email", "mail_type")


def _deep_update(base: Config, override: Config) -> Config:
    """Recursively merge *override* into *base* (mutates base)."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_update(base[key], value)
        else:
            base[key] = value
    return base


def _find_config_dir() -> Path:
    """Locate the directory holding the shipped base.toml.

    Search order:
    1. DUCKBRAIN_CONFIG_DIR environment variable
    2. Walk up from this file's location looking for config/base.toml
    """
    env = os.environ.get("DUCKBRAIN_CONFIG_DIR")
    if env:
        p = Path(env)
        if p.is_dir() and (p / "base.toml").exists():
            return p
        raise FileNotFoundError(f"DUCKBRAIN_CONFIG_DIR={env} does not contain base.toml")

    # Walk up from package location
    current = Path(__file__).resolve().parent
    for _ in range(10):
        candidate = current / "config"
        if candidate.is_dir() and (candidate / "base.toml").exists():
            return candidate
        if current.parent == current:
            break
        current = current.parent

    raise FileNotFoundError(
        "Cannot find config/base.toml. Set DUCKBRAIN_CONFIG_DIR or run from the project root."
    )


def user_config_path() -> Path:
    """Path to the user-level config holding shared machine resources."""
    env = os.environ.get(USER_CONFIG_ENV)
    if env:
        return Path(env)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "duckbrain" / "config.toml"


def project_config_path(project_dir: str | Path) -> Path:
    """Path to a project's own config (lives inside the project's code/ dir)."""
    return Path(project_dir) / "code" / "duckbrain.toml"


def resolve_project_dir(project_dir: str | Path | None = None) -> Path | None:
    """Resolve the active project directory from an arg or the environment."""
    if project_dir:
        return Path(project_dir)
    env = os.environ.get(PROJECT_ENV)
    return Path(env) if env else None


def _load_toml(path: str | Path | None) -> Config:
    """Load a TOML file, or return {} if it is missing."""
    if path and Path(path).exists():
        with open(path, "rb") as f:
            return tomllib.load(f)
    return {}


def derive_paths(config: Config, project_dir: str | Path) -> Config:
    """Fill unset [paths] entries from the project directory (mutates config).

    The project directory *is* the BIDS root; sourcedata/derivatives/code sit
    directly under it. Shared resources (containers, licenses) are never derived.
    """
    project_dir = Path(project_dir)
    paths = config.setdefault("paths", {})
    derived = {
        "bids_dir": str(project_dir),
        "sourcedata_dir": str(project_dir / "sourcedata"),
        "derivatives_dir": str(project_dir / "derivatives"),
        # Everything duckbrain itself authors goes here, under one name, so a
        # project shows at a glance which derivatives came from a tool and which
        # from duckbrain. The tool trees — fmriprep/, mriqc/, nordic/ — stay
        # where they are: those are the tools' own derivative datasets, written
        # by the tools, and BIDS expects them at derivatives/<pipeline>/.
        "duckbrain_dir": str(project_dir / "derivatives" / "duckbrain"),
        "code_dir": str(project_dir / "code"),
        # SLURM logs + submitted scripts must live on shared FS (not node-local
        # work_dir=/tmp), or a failed job's log is stranded on the compute node.
        # Kept under code/ (a BIDS-reserved dir) so no .bidsignore entry is needed
        # to stay validator-clean.
        "log_dir": str(project_dir / "code" / "logs"),
    }
    for key, value in derived.items():
        if not paths.get(key):
            paths[key] = value
    return config


def uses_tool(config: Config, tool: str) -> bool:
    """Whether this project runs *tool* (``mriqc`` or ``qsiprep``) at all.

    Opt-out, unlike NORDIC: only a literal ``false`` leaves it out, so a
    malformed value keeps the stage on the board rather than hiding it.
    """
    return config.get(tool, {}).get(f"use_{tool}", True) is not False


def external_bids(config: Config) -> bool:
    """Whether the project declared its BIDS tree was produced outside duckbrain.

    ``[project] external_bids = true`` is the *only* independent statement that a
    project has no DICOM-conversion half — everything else duckbrain could look
    at (an empty sourcedata, no saved dcm2bids configs) is equally true of a
    brand-new project that simply hasn't ingested yet, so inferring from those
    would make "declared external" and "not started" indistinguishable. Set from
    the Project Setup page; read by the surveyor (``ingested`` grades NA rather
    than presenting permanent unfinished work, TODO ``#41.2``) and the Project
    page (participants come from the BIDS tree, not sourcedata DICOMs).
    """
    return bool((config.get("project") or {}).get("external_bids", False))


#: Everything a directory name may not safely carry once it is interpolated into
#: a shell script and a Singularity bind spec (a bind is `src:dst`, so a colon in
#: the name would split it in two).
_SCRATCH_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _scratch_owner() -> str:
    """The login name to qualify node-local scratch with, or ``user``."""
    try:
        return _SCRATCH_UNSAFE.sub("-", getpass.getuser())[:32].strip("-") or "user"
    except Exception:  # no passwd entry and no LOGNAME/USER/USERNAME set
        return "user"


def unit_work_dir(config: Config, step: str, subject: str = "", session: str = "") -> str:
    """Node-local scratch for one (project, step, unit), qualified so it collides with nothing.

    ``work_dir`` is node-local (``/tmp`` by default) and that is the right place
    for fMRIPrep's intermediates — but subject labels restart at ``01`` in every
    study, so a bare ``<work_dir>/sub-010`` is one directory shared by every
    project that has a ``sub-010`` and lands on the same compute node. nipype
    serves a cache hit indistinguishably from a computation, so one run's node
    results can silently stand in for another's, and nothing bounds how often
    two studies collide.

    The qualifier is the **project directory**: hashed, because the full path is
    too long to spell into a directory name, but prefixed with its basename so
    the tree is still recognisable when someone goes looking on the node. The
    login name is in there too — ``/tmp`` is shared between users as well as
    between projects, and whoever creates the tree first owns it, so without it
    the second user gets an unexplained permission error rather than a wrong
    answer.

    Read from ``config[paths][bids_dir]`` and never from a caller's context: the
    ``use_nordic`` fMRIPrep run is handed a *derivative* as its BIDS input, and
    keying on that would give the same unit two caches depending on a toggle.

    Stable per (project, step, unit) and deliberately **not** per attempt: a
    re-run after a walltime kill resumes from the nipype cache the killed
    attempt left behind, which is the only reason the tree is worth keeping.
    """
    paths = config.get("paths", {})
    base = str(paths.get("work_dir") or "/tmp").rstrip("/") or "/tmp"
    unit = f"sub-{subject}" + (f"_ses-{session}" if session else "") if subject else "all"
    return f"{base}/duckbrain-{_scratch_owner()}-{project_key(config)}/{step}_{unit}"


def _canonical_dir(path: str) -> str:
    """*path* with symlinks resolved and trailing slashes dropped; ``""`` stays ``""``.

    One project reached by two spellings must key the same. On Talapas
    ``/projects`` is a symlink to ``/gpfs/projects`` and both are in use (the
    OnDemand form defaults to one, the docs to the other). Hashed as typed, the
    two spellings gave two keys, so two people on one project could not see each
    other's jobs, and the duplicate-launch guard let both launch the same unit.
    """
    if not path:
        return ""
    try:
        return str(Path(path).resolve())
    except (OSError, RuntimeError):
        return os.path.normpath(path)


def project_key(config: Config) -> str:
    """A short, stable name for the project: ``<basename>-<8 hex digits>``.

    The digest is of the project directory (``[paths] bids_dir``) and is what
    separates two projects; the basename is only there so a person can tell
    which project it is. Safe to put in a directory name, a shell word and an
    ``#SBATCH`` line: nothing outside ``[A-Za-z0-9._-]``.

    One definition for every place a project has to recognise its own things
    among other projects': node-local scratch (:func:`unit_work_dir`) and the
    tag on every job it submits (:func:`project_job_comment`).
    """
    project_dir = _canonical_dir(str(config.get("paths", {}).get("bids_dir") or ""))
    slug = _SCRATCH_UNSAFE.sub("-", Path(project_dir).name)[:32].strip("-.") or "project"
    digest = hashlib.blake2b(project_dir.encode("utf-8"), digest_size=4).hexdigest()
    return f"{slug}-{digest}"


#: Prefix of the Slurm job comment that marks a job as one of a project's.
JOB_COMMENT_PREFIX = "duckbrain:"


def project_job_comment(config: Config) -> str:
    """The ``--comment`` every job this project submits carries.

    Job names (``fmriprep_04_01``) are per unit and stage, not per project, so
    two projects with a ``sub-04`` submit identically named jobs. The comment
    is what lets a project pick its own jobs out of a whole Slurm account,
    whoever submitted them. Slurm keeps it in accounting on this cluster
    (``AccountingStoreFlags=job_comment``), so ``sacct`` reads it back after
    the job ends, not only ``squeue`` while it runs.
    """
    return f"{JOB_COMMENT_PREFIX}{project_key(config)}"


def load_config(
    config_dir: str | Path | None = None,
    project_dir: str | Path | None = None,
    project_config: Config | None = None,
) -> Config:
    """Load and deep-merge the configuration layers.

    Parameters
    ----------
    config_dir : path, optional
        Directory containing base.toml. Auto-discovered if None. (First
        positional for backward compatibility.)
    project_dir : path, optional
        The active project directory. Falls back to ``$DUCKBRAIN_PROJECT_DIR``.
        When known, the project config is merged and [paths] are derived from it,
        and a container version it does not state is empty (module docstring).
    project_config : dict, optional
        Used in place of the project's file, to see what a change would do
        before it is saved.

    Returns
    -------
    dict
        Merged configuration dictionary.
    """
    if config_dir is not None:
        config_dir = Path(config_dir)
    else:
        config_dir = _find_config_dir()

    base_path = config_dir / "base.toml"
    if not base_path.exists():
        raise FileNotFoundError(f"base.toml not found in {config_dir}")

    config = _load_toml(base_path)
    slurm = _load_toml(user_config_path()).get("slurm")
    if isinstance(slurm, dict):
        personal = {k: v for k, v in slurm.items() if k in _PERSONAL_SLURM_KEYS}
        _deep_update(config, {"slurm": personal})

    pd = resolve_project_dir(project_dir)
    if pd is not None:
        config["containers"] = dict.fromkeys(config.get("containers", {}), "")
        if project_config is None:
            project_config = _load_toml(project_config_path(pd))
        _deep_update(config, copy.deepcopy(project_config))  # project specifics
        derive_paths(config, pd)

    return config


def retired_settings() -> Config:
    """What this person's files still hold that duckbrain no longer reads.

    Their user config beyond the job-email keys, and a ``local.toml`` beside
    base.toml. ``[new_project]`` held starting values, which were never in force.
    """
    layer = _load_toml(user_config_path())
    try:
        _deep_update(layer, _load_toml(_find_config_dir() / "local.toml"))
    except FileNotFoundError:
        pass
    out = {k: v for k, v in layer.items() if k not in ("recent", "new_project")}
    if isinstance(out.get("slurm"), dict):
        kept = {k: v for k, v in out["slurm"].items() if k not in _PERSONAL_SLURM_KEYS}
        out["slurm"] = kept
        if not kept:
            del out["slurm"]
    return out


def _missing_from(layer: Config, project: Config) -> Config:
    """The settings in *layer* that *project* does not state itself."""
    out: Config = {}
    for key, value in layer.items():
        if isinstance(value, dict):
            stated = project.get(key)
            nested = _missing_from(value, stated if isinstance(stated, dict) else {})
            if nested:
                out[key] = nested
        elif key not in project and value != "":
            out[key] = value
    return out


def unstated_settings(project_dir: str | Path) -> Config:
    """Values to offer a project for settings it does not state itself.

    Two kinds: a container version, without which its stage is refused, and
    anything this person's own files used to supply (:func:`retired_settings`),
    which no longer applies. A version takes the person's old value where there
    is one, since that is what the project last ran for them, and the shipped
    default otherwise. Empty once the project states them all.
    """
    offer: Config = {"containers": _load_toml(_find_config_dir() / "base.toml")["containers"]}
    _deep_update(offer, retired_settings())
    stated = _load_toml(project_config_path(project_dir))
    for tool in ("mriqc", "qsiprep"):
        if not uses_tool(stated, tool):
            offer["containers"].pop(f"{tool}_version", None)
    return _missing_from(offer, stated)


def flat_settings(settings: Config, prefix: str = "") -> dict[str, Any]:
    """Nested sections as ``{"containers.fmriprep_version": ...}``, for display."""
    out: dict[str, Any] = {}
    for key, value in settings.items():
        if isinstance(value, dict):
            out.update(flat_settings(value, f"{prefix}{key}."))
        else:
            out[prefix + key] = value
    return out


def pin_settings(project_dir: str | Path, settings: Config) -> Path:
    """Write *settings* into the project config, never over a value it has."""
    path = project_config_path(project_dir)
    stored = _load_toml(path)
    _deep_update(stored, _missing_from(settings, stored))
    return _dump_toml(path, stored)


def tool_settings(config: Config) -> Config:
    """The tool versions and shared paths *config* resolves to, unset ones left out."""
    paths = config.get("paths", {})
    return {
        "paths": {k: paths[k] for k in TOOL_PATH_KEYS if paths.get(k)},
        "containers": {k: v for k, v in config.get("containers", {}).items() if v},
    }


def seed_project_config(project_dir: str | Path, preset: Config | None = None) -> Path | None:
    """Give a project with no config of its own its starting values.

    They are written out, not looked up at each launch, so the project says what
    it runs and stays that way when a default changes. The shipped defaults,
    then *preset* over them (the settings of a :mod:`duckbrain.core.presets`
    file). ``None`` when the project already has a config.
    """
    path = project_config_path(project_dir)
    if path.exists():
        return None
    start = tool_settings(_load_toml(_find_config_dir() / "base.toml"))
    _deep_update(start, copy.deepcopy(preset or {}))
    return _dump_toml(path, {k: v for k, v in start.items() if v != {}})


def get_slurm_resources(config: Config, step: str) -> dict[str, Any]:
    """Get SLURM resource settings for a pipeline step.

    ``time``/``memory``/``cpus`` take the per-stage override when there is one:
    those are tuned engineering values (fMRIPrep needs 48 h and 48 G; dcm2bids
    needs 3 h and 8 G), and a project-wide "default" should not silently retune
    them.

    ``partition`` is different in kind and used to be wrong (TODO #17.2). It is
    site policy, not tuning — the per-stage values only ever named one of two
    *roles*, normal and long. Naming the partition per stage meant a project or
    user setting ``[slurm] partition`` was outranked by a shipped default and
    reached no job at all, while the Setup page displayed it as if it had. So a
    stage now declares ``long = true`` instead, and the two role names resolve
    from ``[slurm] partition`` / ``partition_long`` — which is what makes both of
    those fields live, and ``partition_long`` read by anything at all. An explicit
    per-stage ``partition`` still wins, so a project can still pin one stage.
    """
    slurm = config.get("slurm", {})
    overrides = slurm.get("overrides", {}).get(step, {})
    role_default = (
        slurm.get("partition_long", "computelong")
        if overrides.get("long")
        else slurm.get("partition", "compute")
    )
    return {
        "partition": overrides.get("partition", role_default),
        "time": overrides.get("time", slurm.get("time", "12:00:00")),
        "memory": overrides.get("memory", slurm.get("memory", "16G")),
        "cpus": overrides.get("cpus", slurm.get("cpus", "4")),
        "email": slurm.get("email", ""),
        "mail_type": slurm.get("mail_type", "END,FAIL"),
        "account": slurm.get("account", ""),
    }


# GB held back from a stage's SLURM allocation when deriving the memory ceiling
# handed to the nipype tool inside it. See :func:`tool_mem_gb`.
MEM_HEADROOM_GB = 8

_MEM_UNIT_MB = {"K": 1 / 1024, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024}


def parse_mem_gb(memory: str | int | float) -> int:
    """A SLURM ``--mem`` value → whole GB, rounded down.

    ``sbatch`` takes a number with an optional ``K``/``M``/``G``/``T`` suffix and
    reads an unsuffixed one as MB, so ``"32768M"`` and ``"32G"`` are the same
    allocation — which is why this parses rather than strips a ``"G"``.
    """
    text = str(memory).strip().upper()
    unit = "M"
    if text and text[-1] in _MEM_UNIT_MB:
        unit, text = text[-1], text[:-1]
    try:
        mb = float(text) * _MEM_UNIT_MB[unit]
    except ValueError:
        raise ValueError(f"Not a SLURM memory value: {memory!r}") from None
    return int(mb // 1024)


def tool_mem_gb(config: Config, step: str, alloc_gb: int | None = None) -> int:
    """Memory ceiling, in GB, to hand the nipype tool running in *step*'s container.

    **The SLURM allocation is authoritative; this is derived from it**, and no
    stage may carry an independently-configured ceiling. The two numbers are not
    the same kind of thing: ``--mem-gb``/``--mem-mb`` is a soft target for
    nipype's scheduler, while ``#SBATCH --mem`` is the cgroup limit that actually
    kills the step. Configure both and they drift with nothing to notice —
    fMRIPrep ran allocated 48 G while told 32768 MB, warning ``Some nodes exceed
    the total amount of memory available (32.77GB)`` with 16 GB it was never told
    about sitting unused.

    The headroom is because nodes overshoot the target: MRIQC's synthstrip (torch
    brain extraction, in the anatomical workflow as well as the functional one)
    does, and with the target equal to the allocation the cgroup OOM-killed the
    step on all 9 divatten_gui_beta subjects, 2026-07-10.

    **It is a constant because it covers one overshooting node, and something
    else has to keep it to one.** A node nipype has under-estimated overshoots
    once per copy of itself, so the buffer would have to scale with concurrency —
    except that this buffer could not have absorbed synthstrip's overshoot at any
    size, because synthstrip is admitted against nipype's default ``mem_gb=0.2``
    and the ceiling derived here is never consulted for it. Concurrency is bounded
    on the flag that the scheduler does honour, ``--omp-nthreads``; see
    ``templates/sbatch/mriqc.sbatch.j2``. Raise this number only for a node that
    genuinely declares its memory and still overshoots.

    *alloc_gb* overrides the configured allocation for callers that let an
    operator raise it per job; they are responsible for putting the same number
    on ``#SBATCH --mem``.
    """
    if alloc_gb is None:
        alloc_gb = parse_mem_gb(get_slurm_resources(config, step)["memory"])
    if alloc_gb <= MEM_HEADROOM_GB:
        raise ValueError(
            f"{step} is allocated {alloc_gb} GB, which leaves nothing once the "
            f"{MEM_HEADROOM_GB} GB overshoot buffer is held back. Allocate more than "
            f"{MEM_HEADROOM_GB} GB in [slurm.overrides.{step}] memory."
        )
    return alloc_gb - MEM_HEADROOM_GB


def _dump_toml(path: str | Path, data: Config) -> Path:
    """Write *data* to a TOML file, keeping the comments of the file it replaces.

    The file ends up holding exactly *data*; what survives is the annotation.
    A project config is shared and hand-annotated: its comments are often the
    only record of why a value is what it is. A writer that re-serialises from a
    dict deletes them on every GUI save, and the save still reports success.
    So the existing file is parsed with its comments and *data* reconciled into
    it (:func:`_reconcile_toml`): changed values are replaced in place, removed
    keys go, and a file whose values did not change is rewritten byte for byte.
    """
    import tomlkit

    from duckbrain.core.fileio import atomic_write_text

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 stated, not left to the locale: under LANG=C, which batch nodes
    # often have, the em dashes in duckbrain's own comments failed to decode.
    doc = tomlkit.parse(path.read_text(encoding="utf-8")) if path.exists() else tomlkit.document()
    _reconcile_toml(doc, data)
    # Replaced in one step, so a reader (or a second save) never meets a
    # half-written config. Through a symlink to the file it names, so that a
    # linked config stays linked.
    atomic_write_text(path.resolve() if path.is_symlink() else path, tomlkit.dumps(doc))
    return path


def _reconcile_toml(target: MutableMapping[str, Any], data: Mapping[str, Any]) -> None:
    """Make the tomlkit container *target* hold exactly *data*, in place.

    Tables recurse, so the comments inside a table survive a change to one of
    its keys. A value that compares equal is left alone, which keeps its
    original spelling (quoting, inline comment). Anything else is assigned
    whole. A comment line standing above a removed key stays behind: tomlkit
    keeps it as a separate item, and an orphaned note is easier to notice and
    delete than a lost one is to recover.
    """
    for key in [k for k in target if k not in data]:
        del target[key]
    for key, value in data.items():
        current = target.get(key)
        if isinstance(value, Mapping) and isinstance(current, MutableMapping):
            _reconcile_toml(current, value)
        elif key in target and _same(_plain(current), value):
            continue
        else:
            target[key] = value


def _same(a: Any, b: Any) -> bool:
    """Equal and of the same type, all the way down.

    ``==`` alone treats ``True`` as ``1`` and ``False`` as ``0``, so turning a
    setting from ``1`` to ``true`` (or back) compared equal and the file kept
    the old type.
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return bool(a == b)


def _plain(item: Any) -> Any:
    """A tomlkit item as plain Python, for comparing against incoming data."""
    unwrap = getattr(item, "unwrap", None)
    return unwrap() if callable(unwrap) else item


def _save_sections(
    path: str | Path,
    data: Config,
    owned: Mapping[str, Sequence[str]] | None = None,
) -> Path:
    """Write the top-level sections of *data*, preserving every other section.

    Read-modify-write at **section** granularity: a section named in *data*
    replaces its stored counterpart wholesale, and a section absent from *data*
    is left untouched. Same contract as :func:`save_project_task_map` and
    :func:`save_project_fmap_map`, generalized — those two were the only savers
    that had it, and their absence here was a data-loss bug (TODO #17.1): the
    Setup page writes four sections, so a plain whole-file dump deleted
    ``[task_mapping]``, ``[fmap_mapping]``, ``[fmriprep]``, ``[nordic]``,
    ``[conversion]``, ``[slurm.overrides.*]`` and any hand-written key, while
    reporting success.

    Section-level *replace* rather than a deep merge, deliberately. A caller
    passing a section owns it entirely, and its widgets drop cleared fields (see
    the Setup page's ``_clean_dict``) — under a deep merge a value the user
    cleared would survive in the file and keep taking effect, which is the same
    class of bug one layer down.

    *owned* is the escape hatch for a section a form owns only **partly**, which
    is where TODO #17.1 was reopened (DB-001): the Setup page writes four of ``[slurm]``'s
    keys, so replacing the section wholesale deleted ``[slurm.overrides.*]`` and
    hand-written ``slurm.memory``/``slurm.cpus`` — all of it live config (see
    :func:`slurm_resources`) — while the page reported success. Naming a section
    in *owned* switches it to **field**-level reconcile: each listed key is set
    from *data* or removed when *data* omits it, and every unlisted key, nested
    table included, survives untouched.

    Two rules that look like edge cases and are not:

    - An owned section absent from *data* entirely is still reconciled, against
      an empty incoming dict. ``_clean_dict`` drops a sub-dict that became
      all-empty, so "the user cleared every SLURM field" arrives as no ``slurm``
      key at all; skipping it would resurrect the cleared values.
    - Writing a key that *owned* does not list raises. Better a loud error now
      than a widget whose value saves once and disappears on the next save —
      which is precisely how this bug stayed invisible.
    """
    stored = _load_toml(path)
    owned = owned or {}

    for section, keys in owned.items():
        incoming = data.get(section, {})
        undeclared = set(incoming) - set(keys)
        if undeclared:
            raise ValueError(
                f"{path}: [{section}] writes {sorted(undeclared)}, which "
                f"{section!r} does not declare as owned. Add the key to the "
                "form's ownership list, or it will be deleted on the next save."
            )
        target = stored.get(section)
        if not isinstance(target, dict):  # absent, or a hand-written scalar
            target = {}
        for key in keys:
            if key in incoming:
                target[key] = incoming[key]
            else:
                target.pop(key, None)
        if target:
            stored[section] = target
        else:
            stored.pop(section, None)

    for section, value in data.items():
        if section not in owned:
            stored[section] = value

    return _dump_toml(path, stored)


def save_user_config(data: Config, owned: Mapping[str, Sequence[str]] | None = None) -> Path:
    """Update the user-level config (job email, recent projects).

    Section-scoped; see :func:`_save_sections`. Preserves ``[recent]``, which the
    Setup page renders but never writes.
    """
    return _save_sections(user_config_path(), data, owned)


def save_project_config(
    project_dir: str | Path,
    data: Config,
    owned: Mapping[str, Sequence[str]] | None = None,
) -> Path:
    """Update a project's own config at ``<project_dir>/code/duckbrain.toml``.

    Section-scoped; see :func:`_save_sections`. Preserves the study's
    ``[task_mapping]`` / ``[fmap_mapping]`` — the bindings ``#13`` exists to
    persist — which a whole-file write silently destroyed.
    """
    return _save_sections(project_config_path(project_dir), data, owned)


# Recently-opened projects live in the USER config, not a project's own: "which
# projects do I work on" is a property of the person at this machine, and a
# project can't sensibly list itself. Capped so the list stays a shortcut rather
# than a history.
_MAX_RECENT_PROJECTS = 8


def _normalized_project(project_dir: str | Path) -> str:
    """Collapse trailing slashes and redundant separators, WITHOUT resolving.

    Deliberately not ``resolve()``: on GPFS the user-facing ``/projects/...`` is a
    symlink to ``/gpfs/projects/...``, and rewriting a path the user chose (and
    that their config records) would be a surprise, not a normalization.
    """
    return str(Path(project_dir))


def recent_projects(existing_only: bool = True) -> list[str]:
    """Recently-opened project directories, most recent first.

    ``existing_only`` drops entries that no longer resolve to a directory, so a
    deleted or unmounted project quietly falls off the list instead of offering a
    dead shortcut. The stored list is left alone — an unmounted filesystem should
    not erase history.
    """
    stored = _load_toml(user_config_path()).get("recent", {})
    if not isinstance(stored, dict):
        return []
    out: list[str] = []
    for entry in stored.get("projects", []) or []:
        if not isinstance(entry, str) or not entry.strip():
            continue
        entry = _normalized_project(entry)
        if entry in out:
            continue
        if existing_only and not Path(entry).is_dir():
            continue
        out.append(entry)
    return out


def remember_project(project_dir: str | Path, limit: int = _MAX_RECENT_PROJECTS) -> Path:
    """Push *project_dir* to the front of the recent-projects list (MRU).

    Read-modify-write so it only touches ``[recent]`` and preserves every other
    shared setting — same contract as :func:`save_project_task_map`.
    """
    entry = _normalized_project(project_dir)
    path = user_config_path()
    data = _load_toml(path)
    section = data.get("recent")
    if not isinstance(section, dict):
        section = {}
    previous = [
        p
        for p in (section.get("projects") or [])
        if isinstance(p, str) and _normalized_project(p) != entry
    ]
    section["projects"] = [entry, *previous][:limit]
    data["recent"] = section
    return _dump_toml(path, data)


def forget_project(project_dir: str | Path) -> Path:
    """Drop *project_dir* from the recent list (for a moved/retired project)."""
    entry = _normalized_project(project_dir)
    path = user_config_path()
    data = _load_toml(path)
    section = data.get("recent")
    if not isinstance(section, dict):
        return path
    section["projects"] = [
        p
        for p in (section.get("projects") or [])
        if isinstance(p, str) and _normalized_project(p) != entry
    ]
    data["recent"] = section
    return _dump_toml(path, data)


def save_project_task_map(project_dir: str | Path, rules: list[TaskRule]) -> Path:
    """Persist project-wide task/run rules into the project config.

    Read-modify-write so it only touches the ``[task_mapping]`` section and
    preserves every other project setting. ``rules`` is a list of
    :class:`~duckbrain.core.dcm2bids_config.TaskRule`; an empty list removes the
    section entirely (reverting to the pure heuristic).
    """
    from .core.dcm2bids_config import task_rules_to_config_section

    path = project_config_path(project_dir)
    data = _load_toml(path)
    if rules:
        data["task_mapping"] = task_rules_to_config_section(rules)
    else:
        data.pop("task_mapping", None)
    return _dump_toml(path, data)


def save_project_expectations(project_dir: str | Path, section: Config) -> Path:
    """Persist the study's declared expectations into the project config.

    Read-modify-write so it only touches ``[expected]`` and preserves every other
    project setting — same contract as :func:`save_project_task_map`. An empty
    mapping **removes the section**, which is how a project opts back out: absent
    means the expectation checks do not run at all, so there has to be a way back
    to absent that does not involve hand-editing TOML.

    *section* is the whole ``[expected]`` table (``participants``, ``session``,
    ``exceptions``), not just one part of it — see
    :mod:`duckbrain.core.expectations` for the shape.
    """
    from .core.expectations import SECTION

    path = project_config_path(project_dir)
    data = _load_toml(path)
    if section:
        data[SECTION] = section
    else:
        data.pop(SECTION, None)
    return _dump_toml(path, data)


def save_project_series_types(project_dir: str | Path, rules: list[TypeRule]) -> Path:
    """Persist project-wide series type declarations into the project config.

    Read-modify-write so it only touches the ``[series_types]`` section and
    preserves every other project setting — same contract as
    :func:`save_project_task_map`. ``rules`` is a list of
    :class:`~duckbrain.core.series_types.TypeRule`; an empty list removes the
    section entirely, which is how a project goes back to classifying purely
    from the DICOM headers and the series names.
    """
    from .core.series_types import type_rules_to_config_section

    path = project_config_path(project_dir)
    data = _load_toml(path)
    if rules:
        data["series_types"] = type_rules_to_config_section(rules)
    else:
        data.pop("series_types", None)
    return _dump_toml(path, data)


def save_project_series_skip(project_dir: str | Path, descriptions: list[str]) -> Path:
    """Persist the project-wide series skip list into the project config.

    Read-modify-write so it only touches the ``[series_skip]`` section and
    preserves every other project setting — same contract as
    :func:`save_project_task_map`. An empty list removes the section entirely,
    which is how a project goes back to converting everything its classifier
    can emit. See :mod:`duckbrain.core.series_skip` for what the section means.
    """
    from .core.series_skip import SECTION, skip_to_config_section

    path = project_config_path(project_dir)
    data = _load_toml(path)
    if descriptions:
        data[SECTION] = skip_to_config_section(descriptions)
    else:
        data.pop(SECTION, None)
    return _dump_toml(path, data)


def save_project_fmap_map(project_dir: str | Path, rules: list[FmapRule]) -> Path:
    """Persist project-wide ``task -> fieldmap group`` bindings into the project config.

    Read-modify-write so it only touches the ``[fmap_mapping]`` section and
    preserves every other project setting — same contract as
    :func:`save_project_task_map`. ``rules`` is a list of
    :class:`~duckbrain.core.dcm2bids_config.FmapRule`; an empty list removes the
    section entirely (reverting to automatic assignment).
    """
    from .core.dcm2bids_config import fmap_rules_to_config_section

    path = project_config_path(project_dir)
    data = _load_toml(path)
    if rules:
        data["fmap_mapping"] = fmap_rules_to_config_section(rules)
    else:
        data.pop("fmap_mapping", None)
    return _dump_toml(path, data)


# Top-level directories duckbrain creates that are NOT BIDS-reserved names
# (BIDS reserves only sourcedata/, derivatives/, code/, phenotype/, stimuli/).
# Listing them in .bidsignore keeps the project-dir == BIDS-root layout
# validator-clean — the standards-alignment that lets us keep the single-dir
# layout instead of Nipoppy's nested bids/ envelope. See the
# nipoppy-status-tracking notes.
#
# ``tmp_dcm2bids/`` is dcm2bids' own working directory, and it is the one that
# actually trips the validator: it holds ``log/sub-XXX_ses-YY_*.log``, whose
# BIDS-looking name makes the validator infer a subject that has no valid data
# (SUBJECT_LABEL_IN_FILENAME_DOESNOT_MATCH_DIRECTORY,
# SESSION_LABEL_..., NO_VALID_DATA_FOUND_FOR_SUBJECT — three of four errors on a
# real dataset). It was missing here while ``work/`` — which dcm2bids never
# writes to — was listed.
#
# ``*_sbref.bval``/``*_sbref.bvec`` are files duckbrain does not ask for and
# cannot decline. BIDS defines ``.bval``/``.bvec`` for the ``_dwi`` suffix only,
# but dcm2niix writes them for a single-volume diffusion *reference* too, and
# dcm2bids' move step whitelists extensions without looking at the datatype — so
# emitting a legal ``dwi/…_sbref.nii.gz`` drags two illegal companions with it and
# the validator reports NOT_INCLUDED. Found by converting real multi-shell data
# (`#19.1`); the plan-time preview cannot see it, because it is dcm2bids' choice.
#
# Ignored rather than deleted, which was the alternative considered. The
# validator's own error text names ``.bidsignore`` as the remedy for files the
# spec does not cover; the content is inert (``0`` and ``0 0 0``, one b0 volume);
# and a delete step would have to exist in both the sbatch template and
# ``run_dcm2bids``, two copies to keep in step. The cost is that a tool globbing
# ``dwi/*.bval`` rather than ``dwi/*_dwi.bval`` would see them — nothing duckbrain
# runs does, and this comment is here for whoever finds one that does.
_BIDSIGNORE_ENTRIES = ("work/", "tmp_dcm2bids/", "*_sbref.bval", "*_sbref.bvec")


def write_bidsignore(project_dir: str | Path) -> Path:
    """Ensure a ``.bidsignore`` at the project root covers duckbrain's non-BIDS dirs.

    Idempotent and non-destructive: preserves any user-added lines and only
    appends the duckbrain entries that are missing.
    """
    path = Path(project_dir) / ".bidsignore"
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    present = {line.strip() for line in existing}
    missing = [e for e in _BIDSIGNORE_ENTRIES if e not in present]
    if not missing:
        return path

    lines = list(existing)
    if not existing:
        lines.append("# Non-BIDS working dirs created by duckbrain (keeps the")
        lines.append("# project-dir==BIDS-root layout validator-clean).")
    lines.extend(missing)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def scaffold_project(project_dir: str | Path) -> Path:
    """Create the standard BIDS-ish project layout (sourcedata/derivatives/code).

    A layout dir the merged config places somewhere other than its default under
    the project is skipped, not created: a study that keeps raw data in a sibling
    tree (outside the shareable BIDS root) otherwise got an empty ``sourcedata/``
    planted in that root on every Open. The configured location itself is not
    created at Open either: ingestion creates it on first import
    (``ingest_session`` makes the target's parents), and until then the pages
    that list sessions find none.

    Returns the project directory. Idempotent.
    """
    project_dir = Path(project_dir)
    paths = load_config(project_dir=project_dir).get("paths", {})
    for sub, key in (
        ("sourcedata", "sourcedata_dir"),
        ("derivatives", "derivatives_dir"),
        ("code", None),
        ("code/logs", None),
    ):
        default = project_dir / sub
        if key and Path(paths.get(key) or default) != default:
            continue
        default.mkdir(parents=True, exist_ok=True)
    write_bidsignore(project_dir)
    return project_dir
