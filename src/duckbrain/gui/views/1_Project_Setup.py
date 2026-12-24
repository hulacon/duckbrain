"""Page 1: Project Setup — project-dir-first configuration.

The project directory is the single anchor: sourcedata/derivatives/code are
derived from it, project-specific settings live inside the project
(<project>/code/duckbrain.toml), tool versions and paths included, and the user
config (~/.config/duckbrain/) holds only a job email and the recent projects.
"""

import os
from pathlib import Path
from typing import Any

import streamlit as st

from duckbrain.config import (
    TOOL_PATH_KEYS,
    _load_toml,
    flat_settings,
    forget_project,
    load_config,
    pin_settings,
    project_config_path,
    recent_projects,
    retired_settings,
    save_project_config,
    save_user_config,
    scaffold_project,
    seed_project_config,
    unstated_settings,
    user_config_path,
    uses_tool,
)
from duckbrain.core.presets import Preset, list_presets
from duckbrain.gui.components import (
    directory_picker,
    enter_project,
    flush_toasts,
    queue_toast,
    reported_save,
    session_project,
)
from duckbrain.slurm.monitor import known_partitions

st.set_page_config(page_title="Project Setup — duckbrain", layout="wide")
st.title("Project Setup")

# A save on the previous run confirms itself here; see `components.queue_toast`
# for why it cannot confirm itself next to the save.
flush_toasts()


def _split_authors(text: str) -> list[str]:
    """One author per line, blanks dropped, order and duplicates-once preserved."""
    seen: list[str] = []
    for line in (text or "").splitlines():
        name = line.strip()
        if name and name not in seen:
            seen.append(name)
    return seen


def _clean_dict(d: dict[str, Any]) -> dict[str, Any]:
    """Drop empty strings and empty sub-dicts so saved TOML stays minimal."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, dict):
            v = _clean_dict(v)
            if v:
                out[k] = v
        elif v != "":
            out[k] = v
    return out


# Which keys each save button OWNS. Everything else in these sections belongs to
# whoever wrote it — a hand-tuned `[slurm.overrides.fmriprep]`, a `slurm.memory`,
# a `dcm_source.base_dir` — and must survive a save from this page. Without this
# the section-level replace in `_save_sections` deleted all of it while the page
# said "Saved" (TODO #17.1, reopened by the 2026-07-22 review as DB-001).
#
# Adding a widget here without adding its key raises on save rather than
# silently dropping the value one save later. That is the whole point; don't
# "fix" such an error by widening the list without checking the widget writes
# what you think it writes.
_PROJECT_OWNED = {
    "project": ("name", "use_sessions", "authors", "external_bids"),
    "dcm_source": ("dir",),
    # One key of [nordic] only. The rest (magnitude_only, matlab_module,
    # excluded_nodes) is shared machine config a project may override by hand.
    "nordic": ("use_nordic",),
    # Same shape: one key of [freesurfer]. version/install_root are machine
    # facts (which FreeSurfer is installed where), not a project's to rewrite.
    "freesurfer": ("use_external",),
    "slurm": ("account", "partition", "partition_long", "time"),
    "paths": TOOL_PATH_KEYS,
    "containers": ("dcm2bids_version", "fmriprep_version", "mriqc_version", "qsiprep_version"),
}

_USER_OWNED = {"slurm": ("email",)}

# ---- Choose the project directory (the anchor for everything) ----
st.header("Project directory")
st.markdown(
    "Point duckbrain at one **project directory** (your BIDS dataset root). "
    "`sourcedata/`, `derivatives/`, and `code/` are created and used under it."
)

current_project = session_project()


def _has_config(path: str) -> bool:
    """Whether *path* is already a duckbrain project. ``os.path``, not ``Path``:
    a folder this person may not read is a no here, not a crash."""
    return os.path.exists(project_config_path(path))


def _open_project(path: str, preset: Preset | None = None) -> bool:
    """Make *path* active for this session and record it as most-recently-used.

    A project with no config yet is given one, starting from *preset*.

    Returns False, after an ``st.error``, when the directory cannot be
    scaffolded. Adopting an existing BIDS tree is the case that hits this: the
    root may belong to another lab member, and the scaffold is the first write
    duckbrain attempts — without the catch, "Open" died in a raw
    ``PermissionError`` as the adopter's first duckbrain experience.
    """
    try:
        scaffold_project(path)  # idempotent: makes sourcedata/derivatives/code
        seed_project_config(path, preset.settings if preset else None)
    except OSError as e:
        # Two different people hit this, and they need different advice. Someone
        # adopting a colleague's dataset should ask its owner; someone who has
        # picked a folder that is not theirs (a PIRG root, `/projects` itself)
        # should pick another one — telling them to ask "its owner" sent a new
        # user after whoever owns `/projects`.
        is_dataset = (Path(path) / "dataset_description.json").exists()
        fix = (
            "If this dataset belongs to someone else, ask its owner to make the "
            "root group-writable, then reopen."
            if is_dataset
            else "Choose or create a folder of your own — for example a new "
            "folder for this study inside your PIRG's directory — and open that instead."
        )
        st.error(
            f"Cannot open `{path}` — duckbrain needs write access to the "
            "project root (it keeps `sourcedata/`, `derivatives/`, `code/logs/` "
            f"and `.bidsignore` there), and creating them failed: {e}. {fix}"
        )
        return False
    enter_project(path)  # also visible to other pages this session, via the env var
    return True


# Re-picking the same directory every session was the main friction with the
# picker, so recent projects are one click. Entries that no longer resolve are
# hidden by recent_projects(), and ✕ drops one for good.
_recents = [p for p in recent_projects() if p != current_project]
if _recents:
    st.caption("Recent projects")
    for _path in _recents:
        _open_col, _drop_col = st.columns([10, 2], vertical_alignment="center")
        with _open_col:
            if st.button(_path, key=f"open_recent_{_path}", width="stretch") and _open_project(
                _path
            ):
                st.rerun()
        with _drop_col:
            # A word, not a glyph: Streamlit gives a button no aria-label and does
            # not expose `help=` to assistive tech, so "✕" was announced as its
            # symbol (WCAG 2.4.6).
            if st.button(
                "Forget",
                key=f"drop_recent_{_path}",
                type="tertiary",
                help="Remove from this list (the folder itself is not touched)",
            ):
                forget_project(_path)
                st.rerun()
    st.divider()

project_dir = directory_picker(
    "Project directory",
    key="project_dir_pick",
    default=current_project or "",
    browse_from="/projects",
    allow_create=True,
    reset_on=current_project,
    help="Browse to (or create) your BIDS project directory. Use the **New** button "
    "to make a new folder for a new project.",
)

# What a new project's settings start as. Asked, with nothing preselected: the
# answer is written into the project, so a default nobody noticed would be the
# versions the whole study runs.
_SHIPPED = "duckbrain's defaults"
_presets, _preset_problems = list_presets()
_preset: Preset | None = None
_undecided = False
if project_dir and not _has_config(project_dir):
    for _problem in _preset_problems:
        st.warning(_problem)
    if _presets:
        _by_name = {p.name: p for p in _presets}
        _start = st.selectbox(
            "Start this project from",
            options=[*_by_name, _SHIPPED],
            index=None,
            placeholder="Choose a starting point",
            key=f"start_from_{project_dir}",
            help="A preset fills in your lab's or course's account, tool versions and paths. "
            "They are copied into this project, and you can change them below afterwards.",
        )
        _undecided = _start is None
        _preset = _by_name.get(_start or "")
        if _preset and _preset.description:
            st.caption(_preset.description)

col_open, col_info = st.columns([1, 2])
with col_open:
    if st.button("Open / Create Project", type="primary", disabled=not project_dir or _undecided):
        if _open_project(project_dir, _preset):
            # Rerun rather than confirm in place: the project bar above this page
            # and the picker's "will be created" caption were drawn before the
            # click, and kept saying "No project open" beside a success box.
            queue_toast(f"Active project: {project_dir}")
            st.rerun()

active_project = st.session_state.get("project_dir")
# A project named at launch (the OnDemand form's "Project directory", or
# DUCKBRAIN_PROJECT_DIR) is already the open project to the project bar and to
# Status, which both read the env var. Setup read session state only, so it told
# the same user "open or create a project" about the project the bar said was
# open. Open it the way the button does: scaffold, remember, or report why not.
# Except where the button would ask first what the project starts from.
if not active_project and current_project and _presets and not _has_config(current_project):
    st.info(
        f"`{current_project}` is a new project. Choose what it starts from above, then press "
        "**Open / Create Project**."
    )
    st.stop()
if not active_project and current_project and _open_project(current_project):
    active_project = current_project
if not active_project:
    st.info("Open or create a project above to configure it.")
    st.stop()

config = load_config(project_dir=active_project)
paths = config.get("paths", {})


def _get(section: str, key: str, default: str = "") -> str:
    return str(config.get(section, {}).get(key, default))


def _get_bool(section: str, key: str) -> bool:
    """A toggle's stored value. Not ``_get``: that stringifies, and ``"False"``
    is truthy, so a toggle seeded through it would read *on* when it is off."""
    return bool(config.get(section, {}).get(key, False))


def _get_list(section: str, key: str) -> list[str]:
    """A list-valued setting. Not ``_get``: that stringifies, so a stored
    ``["Jane Doe"]`` would seed a widget as the literal ``['Jane Doe']``.
    Tolerates a hand-written scalar by treating it as a one-element list."""
    value = config.get(section, {}).get(key, [])
    if isinstance(value, str):
        value = [value]
    return [str(v).strip() for v in value if str(v).strip()]


# "Your preferences" saves to the USER config, so it is seeded from there and not
# from the merged one: a project's own email shown here would be saved as if it
# were the person's.
_user_cfg = _load_toml(user_config_path())


def _get_user(section: str, key: str, default: str = "") -> str:
    return str((_user_cfg.get(section) or {}).get(key, default))


# ---- Derived layout (read-only) ----
st.header("Layout (derived from the project directory)")
st.code(
    f"bids_dir        {paths.get('bids_dir', '')}\n"
    f"sourcedata_dir  {paths.get('sourcedata_dir', '')}\n"
    f"derivatives_dir {paths.get('derivatives_dir', '')}\n"
    f"code_dir        {paths.get('code_dir', '')}\n"
    f"work_dir        {paths.get('work_dir', '')}   (scratch; not under the project)",
    language="text",
)

# ---- Project-specific settings (saved INSIDE the project) ----
st.header("Project settings")
st.caption(
    f"Saves to `{project_config_path(active_project)}`, for everyone who works on this project."
)

# Never applied on their own: a version nobody chose for this project, or one from
# the config of whoever has the page open, is what this offer replaced.
_offered = unstated_settings(active_project)
if _offered:
    _own = flat_settings(retired_settings())
    st.warning(
        "**This project does not state these settings.** A stage whose container version is "
        "missing cannot be launched. Check the values offered here before writing them.\n"
        + "\n".join(
            f"- `{k}` = `{v}` ({'from your own config' if k in _own else 'duckbrain default'})"
            for k, v in sorted(flat_settings(_offered).items())
        )
    )
    if st.button("Write them into this project", key="write_unstated"):
        with reported_save(project_config_path(active_project)):
            path = pin_settings(active_project, _offered)
            queue_toast(f"Wrote {len(flat_settings(_offered))} setting(s) to {path}")
            st.rerun()

project_name = st.text_input("Project name", value=_get("project", "name"))
# A hand-written config may hold the TOML boolean `use_sessions = true` rather
# than the string this selectbox writes; both are legitimate, so normalize before
# looking up the index. Indexing the raw value crashed the whole page.
from duckbrain.core.ingestion import USE_SESSIONS_CHOICES, normalize_use_sessions

_stored_use_sessions = _get("project", "use_sessions", "auto")
_use_sessions_default = normalize_use_sessions(_stored_use_sessions)
use_sessions = st.selectbox(
    "Use BIDS session entity (ses-)",
    options=list(USE_SESSIONS_CHOICES),
    index=USE_SESSIONS_CHOICES.index(_use_sessions_default),
    help="auto = include ses- only when a subject has more than one session",
)
if (
    _stored_use_sessions not in ("", None)
    and _use_sessions_default == "auto"
    and (str(_stored_use_sessions).strip().lower() != "auto")
):
    # Don't silently swallow a value nobody can act on — a typo here decides
    # whether the dataset gets ses- entities at all.
    st.warning(
        f"`use_sessions = {_stored_use_sessions!r}` in the project config isn't a "
        "value duckbrain recognizes, so **auto** is being used. Save below to "
        "replace it."
    )

# One author per line, not comma-separated: comma-splitting guesses wrong on
# "Doe, Jane", and a list is the shape BIDS `Authors` wants anyway, so the split
# happens once here rather than in every reader.
authors_text = st.text_area(
    "Authors",
    value="\n".join(_get_list("project", "authors")),
    help=(
        "One per line. Written to `dataset_description.json` as BIDS `Authors`, "
        "which the validator warns about when absent."
    ),
)

external_bids = st.toggle(
    "This project uses an existing BIDS dataset (no DICOM conversion)",
    value=_get_bool("project", "external_bids"),
    help="On: the data were converted to BIDS outside duckbrain — point the "
    "project directory at that BIDS root and use the preprocessing/QC half. "
    "The Status board marks **Ingested n/a**, `participants.tsv` is rostered "
    "from the BIDS tree, and no dcm2bids container is asked for. Off: duckbrain "
    "ingests and converts DICOMs from the source below.",
)

# Legacy configs used base_dir/group/project; if one is present, seed from it.
_legacy_dcm = _get("dcm_source", "dir") or "/".join(
    p
    for p in (
        _get("dcm_source", "base_dir"),
        _get("dcm_source", "group"),
        _get("dcm_source", "project"),
    )
    if p
)
# The picker needs somewhere to start, but the starting point is not a choice the
# user made: saving it as `dcm_source.dir` pointed Ingestion at the root of every
# LCNI study and defeated build_dcm_source_path's "set dcm_source.dir" error.
_DCM_BROWSE_ROOT = "/projects/lcni/dcm"
if external_bids:
    # No picker to render — but the stored value must round-trip through the
    # save below, not be reconciled away: toggling external on is a statement
    # about conversion, not a request to forget where the DICOMs were.
    dcm_dir = _legacy_dcm or _DCM_BROWSE_ROOT
else:
    st.subheader("LCNI DICOM source")
    dcm_dir = directory_picker(
        "DICOM source directory",
        key="dcm_source_pick",
        default=_legacy_dcm or _DCM_BROWSE_ROOT,
        must_exist=True,
        help="Full path to this study's DICOM export folder (the one containing "
        "the session folders, e.g. .../hulacon/Hutchinson/divatten).",
        reset_on=active_project,
    )

st.subheader("NORDIC")
use_nordic = st.toggle(
    "fMRIPrep reads NORDIC-denoised data",
    value=_get_bool("nordic", "use_nordic"),
    help="Off: fMRIPrep reads the raw BIDS tree, and the Project Status board "
    "marks NORDIC **n/a** — launch it deliberately from Preprocessing → NORDIC. "
    "On: fMRIPrep reads derivatives/nordic/bids_format instead and waits for the "
    "NORDIC stage to finish for each subject. NORDIC can be run either way; this "
    "only decides whether fMRIPrep uses its output.",
)
# The caption is for a first-time user; the maintainer's detail is in the help
# above (usability F24).
st.caption(
    "NORDIC is an optional extra denoising step for fMRI. Leave this off unless "
    "your lab has decided to use it."
)

st.subheader("FreeSurfer")
use_external_fs = st.toggle(
    "fMRIPrep imports an external FreeSurfer 8 recon",
    value=_get_bool("freesurfer", "use_external"),
    help="Off: fMRIPrep reconstructs surfaces itself with the FreeSurfer bundled "
    "in its container (7.3.2 in the 25.2 image), and the Status board marks the "
    "freesurfer stage **n/a**. On: a per-**subject** `freesurfer` stage runs the "
    "system FreeSurfer 8's recon-all first, and fMRIPrep waits for it, imports "
    "the finished recon (`--fs-no-resume`), and refuses to launch until the "
    "recon is complete and version-matched — never silently rebuilding one "
    "with its own older FreeSurfer. The FreeSurfer 8 version and install path "
    "are set per machine (`[freesurfer] version` / `install_root`, default 8.2.0 "
    "from `/packages/freesurfer`), not here.",
)
st.caption(
    "Off lets fMRIPrep build each brain's surfaces itself, which suits most "
    "projects. Leave it off unless your lab runs FreeSurfer 8 separately."
)

st.subheader("SLURM (project)")
st.caption(
    "Every stage runs on **Default partition** except fMRIPrep, the one long "
    "stage, which runs on **Long partition**. Per-stage time/memory/CPU stay "
    "tuned per stage — the time limit here is only the fallback for a stage "
    "without one."
)
c1, c2 = st.columns(2)
with c1:
    slurm_account = st.text_input("Account / PIRG", value=_get("slurm", "account"))
    slurm_partition = st.text_input(
        "Default partition", value=_get("slurm", "partition") or "compute"
    )
with c2:
    slurm_partition_long = st.text_input(
        "Long partition", value=_get("slurm", "partition_long") or "computelong"
    )
    slurm_time = st.text_input("Default time limit", value=_get("slurm", "time") or "12:00:00")

# A partition name is the one SLURM setting duckbrain can't check against itself,
# and a wrong one is only discovered when sbatch rejects the job. It bites for
# real: duckbrain shipped `medium` as its default for months — not a partition
# this cluster has — and the projects set up in that window still carry it.
# Silent while a per-stage default outranked it; now that the field works
# (TODO #17.2), a stale value would reject every job.
_known = known_partitions()
if _known:
    _bad = [p for p in (slurm_partition, slurm_partition_long) if p and p not in _known]
    if _bad:
        st.error(
            "Not a partition on this cluster: "
            + ", ".join(f"`{p}`" for p in _bad)
            + ". sbatch will reject every job submitted with it. Available: "
            + ", ".join(f"`{p}`" for p in sorted(_known))
        )

st.subheader("Tools and paths")
st.caption(
    "Which versions this project runs, and where their files are. Every job uses these, "
    "whoever submits it."
)
_configured_containers = _get("paths", "containers_dir")
containers_dir = directory_picker(
    "Containers directory",
    key="containers_pick",
    default=_configured_containers,
    must_exist=True,
    # Nothing selected until somebody chooses. It used to guess ~/containers,
    # which one save then made everybody's, and nobody else can read.
    browse_from="/projects",
    help="Directory holding the Singularity .sif / .simg images.",
    # The value too: the offer above can write one while the picker is on screen.
    reset_on=(active_project, _configured_containers),
)
c1, c2 = st.columns(2)
with c1:
    fs_license = st.text_input("FreeSurfer license (file)", value=_get("paths", "fs_license"))
    nordic_toolbox_dir = st.text_input(
        "NORDIC toolbox directory", value=_get("paths", "nordic_toolbox_dir")
    )
    work_dir = st.text_input(
        "Scratch directory",
        value=_get("paths", "work_dir"),
        help="Where jobs keep intermediate files. /tmp is the compute node's own disk; a "
        "shared scratch directory lets a rerun on another node resume. Each person and "
        "project gets a folder of their own inside it.",
    )
with c2:
    dcm2bids_ver = st.text_input("dcm2bids version", value=_get("containers", "dcm2bids_version"))
    fmriprep_ver = st.text_input("fMRIPrep version", value=_get("containers", "fmriprep_version"))
    mriqc_ver = st.text_input("MRIQC version", value=_get("containers", "mriqc_version"))
    # A QSIPrep version that looks like a year is the real one: it adopted CalVer
    # at its NiPreps-packaging release.
    qsiprep_ver = st.text_input("QSIPrep version", value=_get("containers", "qsiprep_version"))

issues = []
if not containers_dir:
    issues.append("No containers directory is set, so no stage that runs a container can launch")
elif not Path(containers_dir).is_dir():
    issues.append(f"Containers directory `{containers_dir}` does not exist")
else:
    # An external-BIDS project never converts, so don't warn about the one
    # container it will never launch. fMRIPrep/MRIQC stay checked — they are
    # the half such a project is here for.
    _needed = [("fmriprep", fmriprep_ver)]
    if uses_tool(config, "mriqc"):
        _needed.append(("mriqc", mriqc_ver))
    if not external_bids:
        _needed.insert(0, ("dcm2bids", dcm2bids_ver))
    # QSIPrep only where there is diffusion to run it on — the stage's whole
    # applicability is per-unit data (surveyor._qsiprep_status), so warning about
    # a missing image in a study that has no dwi/ at all would be noise on every
    # BOLD-only project. Same "don't warn about a container this project will
    # never launch" rule the dcm2bids line above follows.
    if uses_tool(config, "qsiprep") and any(
        Path(paths.get("bids_dir") or "/nonexistent").glob("sub-*/**/dwi")
    ):
        _needed.append(("qsiprep", qsiprep_ver))
    # Asked of the resolver each stage launches through, not a second list of
    # names: this one lacked `{name}_{ver}.sif` (singularity pull's default),
    # so it reported missing an image every job would have found.
    from duckbrain.core.pipeline import resolve_container

    _stage_of = {"dcm2bids": "converted"}
    for name, ver in _needed:
        _probe = {
            "paths": {"containers_dir": containers_dir},
            "containers": {f"{name}_version": ver},
        }
        _image = resolve_container(_probe, _stage_of.get(name, name))
        if _image is None or not _image.exists():
            issues.append(f"Container not found: `{name}` ({ver}) in `{containers_dir}`")
if fs_license and not Path(fs_license).exists():
    issues.append(f"FreeSurfer license `{fs_license}` does not exist")
# Read by every job of everyone on the project, and a home directory is private.
for _label, _value in (
    ("Containers directory", containers_dir),
    ("FreeSurfer license", fs_license),
    ("NORDIC toolbox directory", nordic_toolbox_dir),
):
    if _value and Path(_value).exists() and Path(_value).is_relative_to(Path.home()):
        issues.append(
            f"{_label} `{_value}` is in your home directory, which other people on this "
            "project usually cannot read. Put it in your PIRG's space if you share the project."
        )
if issues:
    st.warning("**Attention:**\n" + "\n".join(f"- {i}" for i in issues))

if st.button("Save project settings"):
    _authors = _split_authors(authors_text)
    project_cfg = {
        "project": {
            "name": project_name,
            "use_sessions": use_sessions,
            # `or ""` is load-bearing: _clean_dict drops on `v != ""`, so an empty
            # *list* survives it and _save_sections would then write `authors = []`
            # rather than removing the key — which reads as "declared none" and
            # would blank an existing Authors list in dataset_description.json.
            # Coercing empty to "" lets the existing drop-the-empties rule delete
            # it, without touching _clean_dict, which four other sections share.
            "authors": _authors or "",
            # Written even when false, like use_nordic below: "converts DICOMs"
            # is a statement, not an absence, and an owned section reconciles
            # field by field — omitting the key would delete it on save.
            "external_bids": external_bids,
        },
        # An unchanged browse root is not a DICOM source — see _DCM_BROWSE_ROOT.
        "dcm_source": {"dir": "" if dcm_dir == _DCM_BROWSE_ROOT else dcm_dir},
        # Written even when false. It reads as noise next to _clean_dict's
        # drop-the-empties rule, but "off" here is a statement, not an absence:
        # off is what makes the board show NORDIC as n/a, and a project that
        # can't say so in its own config is the state this toggle exists to
        # escape. Omitting it would also *delete* the key on save — an owned
        # section reconciles field by field against what it is handed.
        "nordic": {"use_nordic": use_nordic},
        # Written even when false, for exactly use_nordic's reasons above.
        "freesurfer": {"use_external": use_external_fs},
        "slurm": {
            "account": slurm_account,
            "partition": slurm_partition,
            "partition_long": slurm_partition_long,
            "time": slurm_time,
        },
        "paths": {
            "containers_dir": containers_dir,
            "fs_license": fs_license,
            "nordic_toolbox_dir": nordic_toolbox_dir,
            "work_dir": work_dir,
        },
        "containers": {
            "dcm2bids_version": dcm2bids_ver,
            "fmriprep_version": fmriprep_ver,
            "mriqc_version": mriqc_ver,
            "qsiprep_version": qsiprep_ver,
        },
    }
    with reported_save(project_config_path(active_project)):
        path = save_project_config(active_project, _clean_dict(project_cfg), owned=_PROJECT_OWNED)
        queue_toast(f"Saved project settings to {path}")
        st.rerun()

# ---- One person's own settings (saved to the USER config) ----
st.divider()
st.header("Your preferences")
st.caption(f"Saves to `{user_config_path()}`. Only about you: no job's result depends on it.")
slurm_email = st.text_input("SLURM email", value=_get_user("slurm", "email"))
if _get("slurm", "email") != _get_user("slurm", "email"):
    st.caption(
        f"This project sends its job emails to `{_get('slurm', 'email')}` instead, whoever "
        "submits them."
    )
if st.button("Save your preferences"):
    with reported_save(user_config_path()):
        path = save_user_config(_clean_dict({"slurm": {"email": slurm_email}}), owned=_USER_OWNED)
        queue_toast(f"Saved your preferences to {path}")
        st.rerun()

_leftover = flat_settings(retired_settings())
if _leftover:
    st.caption(
        "Your own config still holds settings duckbrain no longer reads, because each project "
        "states its own: "
        + ", ".join(f"`{k}`" for k in sorted(_leftover))
        + ". You can delete them from the file."
    )
