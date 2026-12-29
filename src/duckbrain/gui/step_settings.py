"""Every project setting, filed under the step of the pipeline map that uses it.

A setting is one :class:`Field`; the form is drawn from the list. What several
steps read (the account, the containers folder) is in ``SHARED`` instead, so no
value has two places to be edited.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import streamlit as st

from duckbrain.config import (
    _load_toml,
    get_slurm_resources,
    parse_mem_gb,
    project_config_path,
    save_project_config,
)
from duckbrain.core.dicom_inspect import ND_POLICIES
from duckbrain.core.freesurfer import SEG_PRIORS
from duckbrain.core.ingestion import USE_SESSIONS_CHOICES, normalize_use_sessions
from duckbrain.core.pipeline import resolve_container
from duckbrain.core.qsiprep import parse_output_resolution
from duckbrain.core.yado import VOXEL_MM
from duckbrain.gui.components import directory_picker
from duckbrain.gui.pipeline_map import dicom_source

if TYPE_CHECKING:
    from duckbrain.config import Config

#: A setting's place in the project config: ``("slurm", "overrides", "mriqc", "cpus")``.
Key = tuple[str, ...]


@dataclass(frozen=True)
class Field:
    key: Key
    label: str
    kind: str = "text"
    help: str = ""
    choices: tuple[str, ...] = ()
    #: Turns what was typed into what is stored, or raises ``ValueError``.
    parse: Callable[[str], Any] | None = None
    #: Where a ``folder`` picker opens when nothing is chosen yet.
    browse_from: str = ""
    #: Shown only while this setting is on, or has the value ``when_is``.
    when: Key = ()
    when_is: str = ""
    #: Not shown while this setting is on.
    unless: Key = ()


def _resources(stage: str, when: Key = ()) -> list[Field]:
    at = ("slurm", "overrides", stage)
    return [
        Field((*at, "cpus"), "CPUs", "cpus", when=when),
        Field((*at, "memory"), "Memory (GB)", "memory", when=when),
        Field((*at, "time"), "Time limit", help="Hours:minutes:seconds for one job.", when=when),
    ]


def _flags(tool: str, name: str) -> Field:
    return Field(
        (tool, "extra_flags"),
        "Extra arguments",
        help=f"Added to the {name} command as written. Leave out what duckbrain already "
        "sets: CPUs, memory, work folder, license and subject.",
    )


#: What to call the two jobs of an fMRIPrep that aligns a subject's sessions together.
PASSES = {
    "fmriprep_fit": "First pass, one job per subject",
    "fmriprep": "Second pass, one job per session",
}

FIELDS: dict[str, list[Field]] = {
    "ingested": [
        Field(
            ("dcm_source", "dir"),
            "DICOM folder",
            "folder",
            "This study's export folder: the one holding the session folders.",
            browse_from="/projects/lcni/dcm",
        )
    ],
    "converted": [
        Field(("containers", "dcm2bids_version"), "Version", "version"),
        Field(
            ("conversion", "nd_duplicates"),
            "When the scanner saved a series twice, keep",
            "choice",
            "Siemens can save each series with and without its own distortion correction.",
            ND_POLICIES,
        ),
        Field(
            ("conversion", "require_reviewed_config"),
            "Convert only sessions somebody has reviewed",
            "toggle",
        ),
        *_resources("dcm2bids"),
    ],
    "bids": [
        Field(("project", "name"), "Project name"),
        Field(
            ("project", "use_sessions"),
            "Session folders (ses-)",
            "sessions",
            "auto adds them only when somebody was scanned more than once.",
            tuple(USE_SESSIONS_CHOICES),
        ),
        Field(("project", "authors"), "Authors, one per line", "lines"),
        Field(
            ("project", "external_bids"),
            "These scans were already in BIDS (nothing to convert)",
            "toggle",
        ),
    ],
    "mriqc": [Field(("containers", "mriqc_version"), "Version", "version"), *_resources("mriqc")],
    "nordic": [
        Field(("paths", "nordic_toolbox_dir"), "NORDIC toolbox folder"),
        Field(("nordic", "matlab_module"), "MATLAB module"),
        *_resources("nordic"),
    ],
    "gnc": [
        Field(("gnc", "coefficients"), "Coefficient file", help="From your MR physicist."),
        Field(("gnc", "unwarped_dir"), "Folder for corrected scans", help="Large; use scratch."),
        Field(("gnc", "gradunwarp"), "gradient_unwarp.py"),
        *_resources("gnc"),
    ],
    "yado": [
        Field(
            ("yado", "dir"),
            "YADO folder",
            help="It holds repo/, weights/ and dagobah.sif. Empty means yado/ in the "
            "containers folder.",
        ),
        Field(
            ("yado", "gpu"),
            "GPU type",
            help="One type for every subject, by its Slurm name: another can change some "
            "voxels slightly. Empty takes whichever is free.",
        ),
        *_resources("yado"),
    ],
    "freesurfer": [
        Field(("freesurfer", "version"), "Version"),
        Field(("freesurfer", "install_root"), "Installed in"),
        Field(
            ("freesurfer", "seg_prior"),
            "Segmentation from",
            "choice",
            "What the surfaces start from. synthseg is FreeSurfer 8's own. With fastsurfer, "
            "FastSurfer's replaces it partway through the job.",
            SEG_PRIORS,
        ),
        Field(
            ("freesurfer", "fastsurfer_version"),
            "FastSurfer version",
            help="Its image goes in the containers folder.",
            when=("freesurfer", "seg_prior"),
            when_is="fastsurfer",
        ),
        Field(
            ("freesurfer", "t1w_dir"),
            "Use processed T1w images from",
            help="Empty builds surfaces from the T1w scans in your BIDS dataset. To use "
            "processed copies instead, such as denoised ones, name their folder: one inside "
            "derivatives/, or a full path. Every scan needs its copy there.",
            unless=("yado", "use_yado"),
        ),
        *_resources("freesurfer"),
    ],
    "fmriprep": [
        Field(("containers", "fmriprep_version"), "Version", "version"),
        Field(
            ("fmriprep", "output_spaces"),
            "Output spaces",
            "words",
            "The brain templates and grids to write results in, separated by spaces.",
        ),
        _flags("fmriprep", "fMRIPrep"),
        Field(
            ("fmriprep", "subject_fit"),
            "Align all of a subject's sessions together",
            "toggle",
            "For people scanned several times. fMRIPrep then runs in two passes: one job per "
            "subject works out a single alignment from every session, and one job per session "
            "writes the data from it. Needs fMRIPrep 26 or later. Run the first pass again "
            "after adding a session.",
        ),
        *_resources("fmriprep_fit", when=("fmriprep", "subject_fit")),
        *_resources("fmriprep"),
    ],
    "qsiprep": [
        Field(("containers", "qsiprep_version"), "Version", "version"),
        Field(
            ("qsiprep", "output_resolution"),
            "Output voxel size (mm)",
            help="Everything is resampled to this once. It is a choice for your study, so "
            "there is no default.",
            parse=parse_output_resolution,
        ),
        _flags("qsiprep", "QSIPrep"),
        *_resources("qsiprep"),
    ],
    "review": [
        Field(
            ("qc", "fd_threshold"),
            "Count a volume as motion above (mm)",
            "number",
            "Movement from one volume to the next.",
        ),
        Field(
            ("qc", "iqr_multiplier"),
            "Flag a run beyond (× IQR)",
            "number",
            "How far from the study's middle half a measure must be to be flagged.",
        ),
    ],
}

#: Read by several steps, so they belong to none.
FIELDS["shared"] = [
    Field(
        ("paths", "containers_dir"),
        "Containers folder",
        "folder",
        "Holds the image (.sif or .simg) of each tool.",
        browse_from="/projects",
    ),
    Field(
        ("slurm", "account"),
        "Account / PIRG",
        help="What jobs are charged to. Empty uses each person's own default account.",
    ),
    Field(("paths", "fs_license"), "FreeSurfer license file"),
    Field(("slurm", "partition"), "Partition"),
    Field(("slurm", "partition_long"), "Partition for long jobs", help="fMRIPrep, for one."),
    Field(
        ("paths", "work_dir"),
        "Scratch folder",
        help="Where jobs keep intermediate files. /tmp is the compute node's own disk; a shared "
        "scratch folder lets a rerun on another node pick up where it stopped.",
    ),
]

#: Steps that run a container image, and the image's name.
IMAGES = {"converted": "dcm2bids", "mriqc": "mriqc", "fmriprep": "fmriprep", "qsiprep": "qsiprep"}


def versions_found(config: Config, tool: str) -> list[str]:
    """Versions of *tool* with an image in the containers folder, newest first."""
    folder = config.get("paths", {}).get("containers_dir")
    if not folder:
        return []
    named = re.compile(rf"{tool}[-_](\d.*)\.(?:sif|simg)")
    try:
        found = {m[1] for p in Path(folder).iterdir() if (m := named.fullmatch(p.name))}
    except OSError:
        return []

    def order(version: str) -> tuple[list[int], bool]:
        numbers = re.match(r"[\d.]+", version)
        parts = numbers[0].strip(".").split(".") if numbers else []
        return [int(n) for n in parts], version.replace(".", "").isdigit()  # 26.0.0 over its rc

    return sorted(found, key=order, reverse=True)


def _in_force(config: Config, key: Key) -> Any:
    node: Any = config
    for part in key:
        node = node.get(part, {}) if isinstance(node, dict) else {}
    return None if node == {} else node


def _applies(config: Config, field: Field) -> bool:
    if field.unless and _in_force(config, field.unless):
        return False
    if not field.when:
        return True
    value = _in_force(config, field.when)
    return str(value) == field.when_is if field.when_is else bool(value)


def unreadable_sessions(config: Config) -> str:
    """A ``use_sessions`` nobody can act on, or ``""``.

    It decides whether the dataset gets ``ses-`` folders, so a typo that quietly
    means ``auto`` has to be said, and a save has to replace it.
    """
    raw = _in_force(config, ("project", "use_sessions"))
    known = raw in (None, "") or str(raw).strip().lower() in USE_SESSIONS_CHOICES
    return "" if known else str(raw)


def current(config: Config, field: Field) -> Any:
    """The value in force, in the form its widget shows."""
    if field.key[:2] == ("slurm", "overrides"):
        value = get_slurm_resources(config, field.key[2])[field.key[3]]
        if field.kind not in ("cpus", "memory"):
            return str(value)
        # One nobody can read, or under 1, leaves its box empty: a number box raises
        # on a value below its minimum. ``unreadable_resources`` says so.
        try:
            number = int(value) if field.kind == "cpus" else parse_mem_gb(value)
        except (TypeError, ValueError):
            return None
        return number if number >= 1 else None
    value = _in_force(config, field.key)
    if field.key == ("dcm_source", "dir"):
        return dicom_source(config)
    if field.kind == "toggle":
        return bool(value)
    if field.kind == "number":
        return float(value or 0)
    if field.kind == "sessions":
        return normalize_use_sessions(value)
    if field.kind in ("lines", "words"):
        items = [value] if isinstance(value, str) else value or []
        return ("\n" if field.kind == "lines" else " ").join(map(str, items))
    return "" if value is None else str(value)


def unreadable_resources(config: Config, name: str) -> list[str]:
    """Step *name*'s CPU and memory settings that are not usable numbers, in plain words."""
    return [
        f"The {'CPU' if f.kind == 'cpus' else 'memory'} setting "
        f"`{get_slurm_resources(config, f.key[2])[f.key[3]]}` can't be used. "
        "Type a whole number, 1 or more, under Settings and save."
        for f in FIELDS.get(name, [])
        if f.kind in ("cpus", "memory") and _applies(config, f) and current(config, f) is None
    ]


def memory_field(stage: str) -> Field | None:
    """The memory setting *stage*'s jobs read. A project's own step has none here."""
    job = "dcm2bids" if stage == "converted" else stage
    every = (f for fields in FIELDS.values() for f in fields)
    return next((f for f in every if f.kind == "memory" and f.key[2] == job), None)


def with_memory(config: Config, stage: str, gb: int) -> Config:
    """A copy of *config* whose *stage* jobs get *gb*. Nothing is saved."""
    field = memory_field(stage)
    if field is None:
        raise ValueError(f"{stage} has no memory setting.")
    out = copy.deepcopy(config)
    node: Any = out
    for part in field.key[:-1]:
        node = node.setdefault(part, {})
    node[field.key[-1]] = stored(field, gb)
    return out


def stored(field: Field, shown: Any) -> Any:
    """What *shown* is written as. ``None`` takes the setting out of the project."""
    if field.kind == "cpus":
        return str(shown)
    if field.kind == "memory":
        return f"{shown}G"
    if field.kind == "lines":
        return list(dict.fromkeys(x.strip() for x in shown.splitlines() if x.strip())) or None
    if field.kind == "words":
        return shown.split() or None
    if isinstance(shown, str):
        shown = shown.strip()
        if not shown:
            return None
        return field.parse(shown) if field.parse else shown
    return shown


def with_changes(project: str, changes: Mapping[Key, Any]) -> Config:
    """The project's own config as it would be stored after *changes*."""
    config = _load_toml(project_config_path(project))
    for key, value in changes.items():
        node = config
        for part in key[:-1]:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        if value is None:
            node.pop(key[-1], None)
        else:
            node[key[-1]] = value
    return config


def save_changes(project: str, changes: Mapping[Key, Any]) -> None:
    """Write only *changes*; every other setting in the project file stays as it is."""
    config = with_changes(project, changes)
    sections = {key[0] for key in changes}
    save_project_config(project, {s: config[s] for s in sections})


def _widget(config: Config, field: Field, key: str) -> Any:
    now = current(config, field)
    note = field.help or None
    if field.kind == "folder":
        return directory_picker(
            field.label,
            key=key,
            default=now,
            must_exist=True,
            browse_from=field.browse_from,
            help=note,
            reset_on=now,
        )
    # The value is part of the key, so a box always starts from what is in force. A
    # keyed widget otherwise keeps what it held when the setting changes elsewhere
    # on the page, and the next Save would put the old value back.
    key = f"{key}={now}"
    if field.kind == "version":
        tool = field.key[-1].removesuffix("_version")
        found = versions_found(config, tool)
        if found:
            options = found if now in found or not now else [now, *found]
            return st.selectbox(
                field.label,
                options,
                index=options.index(now) if now else None,
                format_func=lambda v: v if v in found else f"{v} (no image found)",
                help="The versions in the containers folder.",
                key=key,
            )
    if field.kind in ("choice", "sessions"):
        options = list(field.choices)
        index = options.index(now) if now in options else None
        return st.selectbox(field.label, options, index=index, help=note, key=key)
    if field.kind == "toggle":
        return st.toggle(field.label, now, help=note, key=key)
    if field.kind in ("cpus", "memory"):
        return st.number_input(field.label, min_value=1, value=now, help=note, key=key)
    if field.kind == "number":
        return st.number_input(field.label, min_value=0.0, value=now, help=note, key=key)
    if field.kind == "lines":
        return st.text_area(field.label, now, height=100, help=note, key=key)
    return st.text_input(field.label, now, help=note, key=key)


def settings_form(config: Config, name: str, attempt: int = 0) -> dict[Key, Any] | None:
    """Draw step *name*'s settings with one save button.

    Returns what to change when the button is pressed (maybe nothing), else
    ``None``. A new *attempt* starts every box from the stored value again.

    Not an ``st.form``: the folder pickers hold buttons, which a form refuses, and
    without one the page can say that a change is not saved yet.
    """
    fields = [f for f in FIELDS[name] if _applies(config, f)]
    shown: dict[Key, Any] = {}

    def draw(field: Field) -> None:
        shown[field.key] = _widget(
            config, field, f"_set_{name}{attempt or ''}_{'_'.join(field.key)}"
        )

    resources = [f for f in fields if f.key[:2] == ("slurm", "overrides")]
    for field in (f for f in fields if f.kind == "folder"):
        draw(field)
    columns = st.columns(2)
    for i, field in enumerate(f for f in fields if f not in resources and f.kind != "folder"):
        with columns[i % 2]:
            draw(field)
    stages = list(dict.fromkeys(f.key[2] for f in resources))
    for stage in stages:
        if len(stages) > 1:
            st.markdown(f"**{PASSES[stage]}**")
        of_stage = [f for f in resources if f.key[2] == stage]
        for column, field in zip(st.columns(3), of_stage, strict=True):
            with column:
                draw(field)

    changed = [f for f in fields if shown[f.key] != current(config, f)]
    if name == "bids" and unreadable_sessions(config):
        changed += [f for f in fields if f.kind == "sessions" and f not in changed]
    button, note = st.columns([1, 3], vertical_alignment="center")
    if changed:
        note.caption("Not saved yet: " + ", ".join(f.label for f in changed))
    # Never disabled: leaving a text box and pressing the button are one action to
    # the person, and a button that was disabled when they pressed ignores it.
    # Not a red button: on this page red starts something.
    if not button.button("Save settings", key=f"_save_{name}", width="stretch"):
        return None
    changes = {}
    for field in changed:
        try:
            changes[field.key] = stored(field, shown[field.key])
        except ValueError as exc:
            st.error(f"{field.label}: {exc}")
            return None
    return changes


def image_path(config: Config, stage: str) -> tuple[str, bool] | None:
    """``(path, exists)`` of the image *stage* runs, or ``None`` if it runs none."""
    if stage not in IMAGES or not config.get("paths", {}).get("containers_dir"):
        return None
    image = resolve_container(config, stage)
    return (str(image), image.exists()) if image else None


def given(config: Config, name: str) -> tuple[str, str]:
    """What step *name* is given: the part worth a line on the map, and all of it."""

    def shown(*key: str) -> str:
        found = next(f for f in FIELDS[name] if f.key == key)
        value = current(config, found)
        if value is None:  # a value nobody can read; the step's panel says so
            return ""
        if found.kind == "toggle":
            return "yes" if value else ""
        return " ".join(str(value).split())

    said = []
    for found in FIELDS[name]:
        if _applies(config, found) and (value := shown(*found.key)):
            said.append(f"{found.label}: {value}")
    line = ""
    if name == "converted" and shown("conversion", "require_reviewed_config"):
        line = "reviewed only"
    elif name == "mriqc":
        at = ("slurm", "overrides", "mriqc")
        line = f"{shown(*at, 'cpus')} CPUs, {shown(*at, 'memory')} GB"
    elif name == "nordic":
        line = shown("nordic", "matlab_module")
    elif name == "gnc":
        line = Path(shown("gnc", "coefficients")).name
    elif name == "yado":
        line = f"{VOXEL_MM:g} mm model"
    elif name == "freesurfer":
        line = shown("freesurfer", "seg_prior")
    elif name == "fmriprep":
        n = len(shown("fmriprep", "output_spaces").split())
        spaces = f"{n} output space{'' if n == 1 else 's'}" if n else ""  # names don't fit
        line = shown("fmriprep", "extra_flags") or spaces
    elif name == "qsiprep":
        size = shown("qsiprep", "output_resolution")
        line = " ".join(filter(None, [size and f"{size} mm", shown("qsiprep", "extra_flags")]))
    elif name == "review":
        line = f"motion > {shown('qc', 'fd_threshold')} mm"
    elif name == "shared":
        line = shown("slurm", "account") or shown("slurm", "partition")
    return line, "\n".join(said)
