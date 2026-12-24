"""Every project setting, filed under the step of the pipeline map that uses it. SKETCH.

A setting is one :class:`Field`; the form is drawn from the list. What several
steps read (the account, the containers folder) is in ``SHARED`` instead, so no
value has two places to be edited.
"""

from __future__ import annotations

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


def _resources(stage: str) -> list[Field]:
    at = ("slurm", "overrides", stage)
    return [
        Field((*at, "cpus"), "CPUs", "cpus"),
        Field((*at, "memory"), "Memory (GB)", "memory"),
        Field((*at, "time"), "Time limit", help="Hours:minutes:seconds for one job."),
    ]


def _flags(tool: str, name: str) -> Field:
    return Field(
        (tool, "extra_flags"),
        "Extra arguments",
        help=f"Added to the {name} command as written. Leave out what duckbrain already "
        "sets: CPUs, memory, work folder, license and subject.",
    )


FIELDS: dict[str, list[Field]] = {
    "ingested": [Field(("dcm_source", "dir"), "DICOM folder")],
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
    "freesurfer": [
        Field(("freesurfer", "version"), "Version"),
        Field(("freesurfer", "install_root"), "Installed in"),
        Field(("freesurfer", "seg_prior"), "Segmentation from", "choice", "", SEG_PRIORS),
        *_resources("freesurfer"),
    ],
    "fmriprep_fit": _resources("fmriprep_fit"),
    "fmriprep": [
        Field(("containers", "fmriprep_version"), "Version", "version"),
        Field(
            ("fmriprep", "output_spaces"),
            "Output spaces",
            "words",
            "The brain templates and grids to write results in, separated by spaces.",
        ),
        _flags("fmriprep", "fMRIPrep"),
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
SHARED = [
    Field(("slurm", "account"), "Account / PIRG"),
    Field(("paths", "containers_dir"), "Containers folder"),
    Field(("paths", "fs_license"), "FreeSurfer license file"),
    Field(("slurm", "partition"), "Partition"),
    Field(("slurm", "partition_long"), "Partition for long jobs"),
    Field(("paths", "work_dir"), "Scratch folder"),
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


def current(config: Config, field: Field) -> Any:
    """The value in force, in the form its widget shows."""
    if field.key[:2] == ("slurm", "overrides"):
        value = get_slurm_resources(config, field.key[2])[field.key[3]]
        if field.kind == "cpus":
            return int(value)
        return parse_mem_gb(value) if field.kind == "memory" else str(value)
    node: Any = config
    for part in field.key:
        node = node.get(part, {}) if isinstance(node, dict) else {}
    value = None if node == {} else node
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


def save_changes(project: str, changes: Mapping[Key, Any]) -> None:
    """Write only *changes*; every other setting in the project file stays as it is."""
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
    sections = {key[0] for key in changes}
    save_project_config(project, {s: config[s] for s in sections})


def _widget(config: Config, field: Field, key: str) -> Any:
    now = current(config, field)
    note = field.help or None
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


def settings_form(config: Config, project: str, name: str, fields: list[Field]) -> bool:
    """Draw *fields* with one save button. True when something was saved."""
    with st.form(f"_settings_{name}_{project}", border=False):
        shown: dict[Key, Any] = {}
        resources = [f for f in fields if f.key[:2] == ("slurm", "overrides")]
        own = [f for f in fields if f not in resources]
        columns = st.columns(2)
        for i, field in enumerate(own):
            with columns[i % 2]:
                shown[field.key] = _widget(config, field, f"_set_{project}_{name}_{field.key}")
        if resources:
            for column, field in zip(st.columns(3), resources, strict=True):
                with column:
                    shown[field.key] = _widget(config, field, f"_set_{project}_{name}_{field.key}")
        if not st.form_submit_button("Save", type="primary"):
            return False
    changes = {}
    for field in fields:
        value = shown[field.key]
        if value == current(config, field):
            continue
        try:
            changes[field.key] = stored(field, value)
        except ValueError as exc:
            st.error(f"{field.label}: {exc}")
            return False
    if changes:
        save_changes(project, changes)
    return bool(changes)


def image_path(config: Config, stage: str) -> tuple[str, bool] | None:
    """``(path, exists)`` of the image *stage* runs, or ``None`` if it runs none."""
    if stage not in IMAGES or not config.get("paths", {}).get("containers_dir"):
        return None
    image = resolve_container(config, stage)
    return (str(image), image.exists()) if image else None
