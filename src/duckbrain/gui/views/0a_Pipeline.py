"""Home page: the project's pipeline as a map, and below it the step you clicked.

The map says what runs, in what order, where the data goes and how far along it
is. A step's panel holds everything about that step: running it, its settings,
what it reads and writes, its container and its command. Every panel is laid out
alike: on the left what the step is given, where nothing starts anything; on the
right the only things that do; below both, the way to its subjects one by one.
``gui/pipeline_map.py`` draws, ``gui/run_panel.py`` launches, and
``gui/step_settings.py`` files each setting under its step.
"""

import time
from pathlib import Path
from typing import Any

import streamlit as st
from streamlit.errors import StreamlitAPIException

from duckbrain.config import (
    Config,
    _load_toml,
    flat_settings,
    load_config,
    pin_settings,
    project_config_path,
    retired_settings,
    save_user_config,
    unstated_settings,
    user_config_path,
)
from duckbrain.core import dataset_tree
from duckbrain.core.freesurfer import fastsurfer_container, seg_prior, t1w_source_gaps
from duckbrain.core.gnc import GncError, coefficient_file, gradunwarp_path
from duckbrain.core.pipeline import (
    PipelineError,
    container_command,
    preview_script,
    resolve_container,
    stage_specs,
    start_new_folder,
    survey_live,
    tree_jobs,
)
from duckbrain.core.project_steps import (
    ProjectStep,
    StepError,
    code_records,
    parse_steps,
    problems,
    project_steps,
    slurm_options,
)
from duckbrain.core.qsiprep import QsiprepConfigError, output_resolution
from duckbrain.core.recipe import TREES, Conflict, conflict, recorded, subjects_in, trees
from duckbrain.core.subject_fit import flags_conflict, version_conflict
from duckbrain.core.surveyor import discover_units
from duckbrain.gui.components import (
    SETUP_PAGE,
    STATUS_PAGE,
    enter_project,
    flush_toasts,
    not_ready,
    queue_toast,
    reported_save,
    session_project,
)
from duckbrain.gui.pipeline_map import (
    NOT_STAGES,
    STEPS,
    Folder,
    dicom_source,
    is_on,
    locations,
    passes,
    pipeline_map,
    steps_of,
)
from duckbrain.gui.run_panel import run_panel, sort_units
from duckbrain.gui.step_settings import (
    FIELDS,
    PASSES,
    Key,
    given,
    image_path,
    save_changes,
    settings_form,
    unreadable_resources,
    unreadable_sessions,
    with_changes,
)
from duckbrain.gui.tally import Tally, review_tally, tally
from duckbrain.slurm import monitor

st.set_page_config(page_title="Pipeline — duckbrain", layout="wide")

project = session_project()
if not project or not project_config_path(project).exists():
    not_ready(
        "No project is open yet. Open one or create one in Project Setup.",
        SETUP_PAGE,
        "Go to Project Setup",
    )
if not st.session_state.get("project_dir"):
    enter_project(project)  # named at launch: remember it like any other
config = load_config(project_dir=project)
#: The boxes of this project's map, its own steps included, and what each one launches.
BOXES, SPECS, OWN = steps_of(config), stage_specs(config), project_steps(config)
TREE_NAMES = {folder: tool for folder, (tool, _) in trees(config).items()}

#: What each tool's own project says it is, word for word, and where.
OFFICIAL = {
    "bids": (
        "The Brain Imaging Data Structure (BIDS) is a simple and intuitive way to organize and "
        "describe data.",
        "https://bids-specification.readthedocs.io/en/stable/",
    ),
    "converted": (
        "dcm2bids reorganises NIfTI files using dcm2niix into the Brain Imaging Data Structure "
        "(BIDS).",
        "https://unfmontreal.github.io/Dcm2Bids/latest/",
    ),
    "mriqc": (
        "Automated Quality Control and visual reports for Quality Assessment of structural "
        "(T1w, T2w) and functional MRI of the brain",
        "https://github.com/nipreps/mriqc",
    ),
    "nordic": (
        "Matlab code for performing image reconstruction in MRI and performing the NORDIC "
        "denoising",
        "https://github.com/SteenMoeller/NORDIC_Raw",
    ),
    "gnc": (
        "gradunwarp is a Python/Numpy package used to unwarp the distorted volumes (due to the "
        "gradient field inhomogenities).",
        "https://github.com/Washington-University/gradunwarp",
    ),
    "freesurfer": (
        "An open source neuroimaging toolkit for processing, analyzing, and visualizing human "
        "brain MR images",
        "https://surfer.nmr.mgh.harvard.edu/",
    ),
    "fmriprep": (
        "fMRIPrep is a robust and easy-to-use pipeline for preprocessing of diverse fMRI data.",
        "https://github.com/nipreps/fmriprep",
    ),
    "qsiprep": (
        "QSIPrep configures pipelines for processing diffusion-weighted MRI (dMRI) data.",
        "https://qsiprep.readthedocs.io/en/latest/",
    ),
}

#: What the step does in this pipeline: what it reads, and what reads it. Not advice.
ABOUT = {
    "ingested": "The scanner's own export. duckbrain copies it into your project and never "
    "changes the original.",
    "bids": "Your dataset, at the top of the project folder. Every later step reads from here.",
    "converted": "Reads your copy of the scanner files and writes the BIDS dataset.",
    "mriqc": "Reads the raw scans in the BIDS dataset. No other step waits for it.",
    "nordic": "Runs before fMRIPrep, which then reads the denoised scans.",
    "gnc": "Runs before fMRIPrep, on images the scanner saved without its own correction. "
    "gradunwarp works out the correction and FSL applies it. It needs your scanner's "
    "coefficient file.",
    "yado": "Denoises each T1w scan. FreeSurfer builds its surfaces from the result, and "
    "fMRIPrep still reads the scans in the BIDS dataset.",
    "freesurfer": "Builds each brain's surfaces with FreeSurfer 8's recon-all. fMRIPrep uses "
    "them in place of building its own.",
    "t1w": "Processed copies of your T1w scans, which FreeSurfer builds surfaces from instead of "
    "the scans in the BIDS dataset. duckbrain reads them and does not make them. The folder is "
    "a setting of the FreeSurfer step.",
    "fmriprep": "Reads the BIDS dataset, or the corrected or denoised scans if a step before it "
    "makes them.",
    "qsiprep": "Runs only for sessions with diffusion scans.",
    "review": "You look at each run and record whether to keep it. The measures come from "
    "MRIQC, and the pictures from fMRIPrep and QSIPrep. No job waits for this.",
    "shared": "What several steps use, for everyone who works on this project.",
}

#: Work done on a page of its own: ``step: (page, button, what is there)``.
PAGES = {
    "ingested": (
        "2_Data_Ingestion.py",
        "Import scans",
        "Match each scan folder to a subject, then copy it into the project.",
    ),
    "converted": (
        "3_BIDS_Conversion.py",
        "Check the series",
        "Look at what each series will become before converting it.",
    ),
    "bids": (
        "3a_Project.py",
        "Manage the dataset",
        "See and update participants.tsv and dataset_description.json, check the dataset "
        "against the BIDS standard, and say what every session should contain.",
    ),
    "review": (
        "5a_QC_Inspect.py",
        "Review runs",
        "Go through the runs one at a time and decide which to keep.",
    ),
}


def go_to(page: str, label: str) -> None:
    try:
        st.switch_page(page)
    except StreamlitAPIException:  # outside st.navigation (page tests)
        st.caption(f"Would open: {label}")


# ---- What needs attention ------------------------------------------------


def _private(path: str) -> bool:
    """Read by every job of everyone on the project, and a home folder is private."""
    return bool(path) and Path(path).exists() and Path(path).is_relative_to(Path.home())


@st.cache_data(ttl=600, show_spinner=False)
def _partitions() -> set[str]:
    """Cached, because every click redraws the page and a busy Slurm answers slowly."""
    return monitor.known_partitions()


def find_issues() -> dict[str, list[str]]:
    """What would stop each step in use, or ruin its result, in plain words."""
    out: dict[str, list[str]] = {}

    def add(step: str, message: str) -> None:
        out.setdefault(step, []).append(message)

    paths, slurm = config.get("paths", {}), config.get("slurm", {})
    external = config.get("project", {}).get("external_bids")
    if not external:
        source = dicom_source(config)
        if not source:
            add("ingested", "No DICOM folder chosen yet.")
        elif not Path(source).is_dir():
            add("ingested", f"The DICOM folder `{source}` does not exist.")
    if typed := unreadable_sessions(config):
        add(
            "bids",
            f"`use_sessions = {typed!r}` isn't a value duckbrain recognizes, so **auto** is "
            "being used. Save below to replace it.",
        )

    containers = paths.get("containers_dir")
    if not containers:
        add("shared", "No containers folder is set, so no step that runs a container can launch.")
    elif not Path(containers).is_dir():
        add("shared", f"The containers folder `{containers}` does not exist.")
    bids = Path(paths["bids_dir"])
    # Two levels named, not ``**``: this runs on every click, and a study with no
    # diffusion would have its whole tree walked each time to find none.
    has_diffusion = any(any(bids.glob(p)) for p in ("sub-*/dwi", "sub-*/ses-*/dwi"))
    for stage in ("converted", "mriqc", "fmriprep", "qsiprep"):
        if (external and stage == "converted") or not is_on(config, stage):
            continue
        if stage == "qsiprep" and not has_diffusion:
            continue  # nothing to run on, so it needs nothing
        section, key = STEPS[stage].version or ("", "")
        version = config.get(section, {}).get(key)
        if not version:
            add(stage, "No version chosen, so it cannot run.")
        elif containers and Path(containers).is_dir():
            image = resolve_container(config, stage)
            if image is None or not image.exists():
                add(stage, f"Version {version} is not in the containers folder.")
    if len(passes(config, "fmriprep")) > 1:
        version = config.get("containers", {}).get("fmriprep_version")
        if version and version_conflict(version):
            add(
                "fmriprep",
                "Aligning a subject's sessions together needs fMRIPrep 26 or later, and this "
                f"project uses {version}. Choose a newer version, or turn that off.",
            )
        if clash := flags_conflict(config.get("fmriprep", {}).get("extra_flags", "")):
            add("fmriprep", clash)
        sessions = [ses for _, ses in discover_units(paths)]
        if sessions and not any(sessions):
            add(
                "fmriprep",
                "This dataset has no session folders, so there are no sessions to align "
                "together and fMRIPrep cannot launch. Turn that off.",
            )
    if is_on(config, "qsiprep") and has_diffusion:
        try:
            if output_resolution(config) is None:
                add("qsiprep", "Choose an output voxel size. QSIPrep has no default for it.")
        except QsiprepConfigError as exc:
            add("qsiprep", str(exc))
    if is_on(config, "freesurfer") and seg_prior(config) == "fastsurfer":
        image = fastsurfer_container(config)
        if not config["freesurfer"].get("fastsurfer_version"):
            add("freesurfer", "No FastSurfer version chosen, so it cannot run.")
        elif containers and Path(containers).is_dir() and not image.exists():
            add("freesurfer", f"`{image.name}` is not in the containers folder.")
    if is_on(config, "gnc"):
        try:
            coefficient_file(config)
            gradunwarp_path(config)
        except GncError as exc:
            add("gnc", str(exc))
    toolbox = paths.get("nordic_toolbox_dir")
    if is_on(config, "nordic"):
        if not toolbox or not Path(toolbox).is_dir():
            add("nordic", "The NORDIC toolbox folder is not set, or does not exist.")
        elif _private(toolbox):
            add("nordic", f"`{toolbox}` is in your home directory, which others cannot read.")

    for name in STEPS:
        if is_on(config, name):
            for problem in unreadable_resources(config, name):
                add(name, problem)
    for tree in TREES:
        if is_on(config, tree) and (found := conflict(config, tree)):
            add(tree, found.message())
    for name, own in OWN.items():
        for problem in problems(config, own):
            add(name, problem)
        if off := [d for d in own.after if d in STEPS and not is_on(config, d)]:
            add(name, f"It waits for {STEPS[off[0]].name}, which this project does not run.")
        if found := conflict(config, name):
            add(name, found.message())
    license_file = paths.get("fs_license")
    if license_file and not Path(license_file).exists():
        add("shared", f"The FreeSurfer license `{license_file}` does not exist.")
    for name, path in (("containers folder", containers), ("FreeSurfer license", license_file)):
        if _private(path or ""):
            add(
                "shared",
                f"The {name} is in your home directory, which other people on this project "
                "usually cannot read. Put it in your PIRG's space if you share the project.",
            )
    # Empty means sinfo could not be asked, which is no reason to accuse anyone.
    known = _partitions()
    for name in dict.fromkeys([slurm.get("partition"), slurm.get("partition_long")]):
        if name and known and name not in known:
            add(
                "shared",
                f"`{name}` is not a partition on this cluster, so every job sent to it is "
                f"rejected. Available: {', '.join(f'`{p}`' for p in sorted(known))}.",
            )
    return out


def at_odds(cfg: Config) -> list[Conflict]:
    """The results folders *cfg* would add to that hold results made another way."""
    return [c for t in trees(cfg) if is_on(cfg, t) and (c := conflict(cfg, t))]


def save(changes: dict[Key, object], said: str, then: str) -> None:
    """Save *changes* and show step *then*, or first ask, if results already exist.

    Asked only about a folder the change itself puts at odds with the project. One
    that already was is marked on the map, and saving must be able to fix it.
    """
    new = load_config(project_dir=project, project_config=with_changes(project, changes))
    if any(not (c.tree in TREE_NAMES and conflict(config, c.tree)) for c in at_odds(new)):
        st.session_state["_map_pending"] = {
            "project": project,
            "changes": changes,
            "said": said,
            "then": then,
        }
        st.rerun()
    with reported_save(project_config_path(project)):
        if changes:
            save_changes(project, changes)
        st.session_state["_map_selected"] = then
        queue_toast(said)
        st.rerun()


# ---- One folder holds results made one way -------------------------------


def move_aside(found: list[Conflict], cfg: Config) -> bool:
    """Rename each folder; whether all of them could be. *cfg* is the one they are at
    odds with: a step it has just added is in no other."""
    for c in found:
        try:
            queue_toast(f"The old results are in {start_new_folder(cfg, c.tree).name}/")
        except (PipelineError, OSError) as exc:
            st.error(f"{c.tool}'s results were not moved: {exc}")
            return False
    return True


def explain_new_folder(found: list[Conflict], *, saved: bool = True) -> list[str]:
    """What starting new folders would do. Returns the jobs that prevent it for now."""
    for c in found:
        n = len(subjects_in(c.folder))
        st.markdown(
            f"**{c.tool}:** `{c.folder.name}/` holds results for {n} "
            f"subject{'' if n == 1 else 's'}. {c.summary(saved=saved)}"
        )
    tools = " and ".join(c.tool for c in found)
    st.markdown(
        "One folder holds results made one way, so that subjects can be compared. **A new "
        f"folder** keeps the old results under another name, and {tools} has to be run again "
        "for everyone."
    )
    if any(c.tree == "fmriprep" for c in found):
        st.caption(
            "The FreeSurfer surfaces are inside fMRIPrep's folder. They move with it and are "
            "built again."
        )
    try:
        jobs = [j for c in found for j in tree_jobs(config, c.tree)]
    except PipelineError as exc:
        st.warning(str(exc))
        return ["unknown"]
    if jobs:
        st.warning(
            f"{len(jobs)} job{' is' if len(jobs) == 1 else 's are'} still writing there or "
            "waiting to. A new folder can be started when they are finished or cancelled."
        )
    return jobs


def ask_first(pending: dict[str, Any]) -> None:
    """The change waiting to be saved, and what to do about the results it is at odds with."""
    new = load_config(project_dir=project, project_config=with_changes(project, pending["changes"]))
    found = at_odds(new)
    st.subheader("Not saved yet: you already have results made another way")
    blocked = explain_new_folder(found, saved=False)
    keep, start, _ = st.columns([2, 2, 3])
    if keep.button("Keep things as they are", key="_keep", width="stretch"):
        del st.session_state["_map_pending"]
        st.session_state["_map_attempt"] = st.session_state.get("_map_attempt", 0) + 1
        st.rerun()
    if start.button(
        "Save and start a new folder", key="_start_new", disabled=bool(blocked), width="stretch"
    ):
        # Saved first: if a folder then cannot be moved, launches into it are refused.
        with reported_save(project_config_path(project)):
            save_changes(project, pending["changes"])
            del st.session_state["_map_pending"]
            st.session_state["_map_selected"] = pending["then"]
            queue_toast(pending["said"])
            if move_aside(found, new):
                st.rerun()


# ---- How far along -------------------------------------------------------

#: Seconds a count is shown before it is taken again, and while jobs are active.
_FRESH, _FRESH_LIVE = 300, 60


def _survey() -> dict[str, Any]:
    """Every subject and session, with its jobs.

    Reads every unit's outputs, seconds on a large project, and asks Slurm once.
    """
    matrix, jobs = survey_live(config, with_jobs=True)
    tallies = {stage: tally(matrix, stage, config) for stage in SPECS}
    if is_on(config, "t1w"):
        gaps = t1w_source_gaps(config)
        ready = sum(not why for why in gaps.values())
        tallies["t1w"] = Tally(done=ready, missing=len(gaps) - ready)
    return {
        "at": time.time(),
        "stamp": stamp,
        "tallies": {**tallies, "review": review_tally(config)},
        "matrix": matrix,
        "queued": len(monitor.own_jobs(jobs["active"])),
    }


# The config's timestamp: a setting can change what counts as finished.
stamp = project_config_path(project).stat().st_mtime
# The last count stays up while a new one is taken; a different project's does not
# (switching clears the session state).
counted = st.session_state.get("_map_counted")
stale = True
if counted:
    live = any(t.running or t.queued for t in counted["tallies"].values())
    stale = counted["stamp"] != stamp or time.time() - counted["at"] > (
        _FRESH_LIVE if live else _FRESH
    )

# ---- The page ------------------------------------------------------------

try:
    parse_steps(config)
except StepError as exc:
    st.error(
        f"**This project's own steps can't be read, so nothing can be launched.** {exc} "
        f"Fix it in `{project_config_path(project)}`."
    )
issues = find_issues()
st.title(config.get("project", {}).get("name") or Path(project).name)
line, refresh = st.columns([5, 1], vertical_alignment="center")
if issues:
    line.markdown(
        f"**{len(issues)} {'box needs' if len(issues) == 1 else 'boxes need'} attention.** "
        "Click the ones marked with a red **!**"
    )
else:
    line.markdown("**Ready to run.** Click a step to see or change it.")
if refresh.button(
    "Count again", icon=":material/refresh:", type="tertiary", help="Check what is finished."
):
    stale = True

# Never applied on their own: a version nobody chose for this project, or one from
# the config of whoever has the page open, is what this offer replaced.
offered = unstated_settings(project)
if offered:
    own = flat_settings(retired_settings())
    st.warning(
        "**This project does not state these settings.** A step whose container version is "
        "missing cannot be launched. Check the values offered here before writing them.\n"
        + "\n".join(
            f"- `{k}` = `{v}` ({'from your own config' if k in own else 'duckbrain default'})"
            for k, v in sorted(flat_settings(offered).items())
        )
    )
    if st.button("Write them into this project", key="write_unstated"):
        with reported_save(project_config_path(project)):
            pin_settings(project, offered)
            queue_toast(f"Wrote {len(flat_settings(offered))} setting(s)")
            st.rerun()

selected = st.session_state.get("_map_selected") or next(iter(issues), "fmriprep")
if selected not in BOXES:  # a step taken out of the config since
    selected = "fmriprep"
picked, toggled = pipeline_map(
    config,
    selected,
    {k: " ".join(v) for k, v in issues.items()},
    counted["tallies"] if counted else None,
    {step: given(config, step) for step in FIELDS},
)
if toggled:
    switch = STEPS[toggled].switch
    if switch:
        turn_on = not is_on(config, toggled)
        said = f"{'Added' if turn_on else 'Removed'} {STEPS[toggled].name}"
        changes: dict[Key, object] = {switch: turn_on}
        if toggled == "yado" and turn_on:
            changes["freesurfer", "t1w_dir"] = None  # FreeSurfer reads YADO's instead
        save(changes, said, toggled if turn_on else "fmriprep")
if picked and picked != selected:
    st.session_state.pop("_map_pending", None)  # clicked away from the question
    st.session_state["_map_selected"] = picked
    st.rerun()


def show_folders(title: str, folders: list[Folder]) -> None:
    for folder in folders:
        st.markdown(f"**{title}** · {folder.what} · {folder.summary()}")
        if folder.path:
            st.code(folder.path, language=None, wrap_lines=True)


def failures(stage: str) -> list[tuple[str, str]]:
    return sort_units(counted["matrix"], stage, config).failed if counted else []


def show_progress(stage: str, called: str = "") -> None:
    if not counted:
        st.caption("Counting what is finished…")
        return
    n = counted["tallies"].get(stage)
    if n is None:
        return
    unit = "run" if stage == "review" else "subject"
    if stage in SPECS and SPECS[stage].unit == "session":
        unit = "session" if counted["matrix"]["session"].astype(bool).any() else "subject"
    if not n.total:
        st.caption(f"No {unit} has anything for this step.")
        return
    # Words, not a bar: Streamlit draws bars in the theme's red, which reads as failure.
    st.markdown(
        f"{f'**{called}** · ' if called else ''}{n.total} {unit}{'' if n.total == 1 else 's'}: "
        f"{n.in_full()}"
    )
    if n.failed:
        failed = [f"sub-{s}" + (f" ses-{e}" if e else "") for s, e in failures(stage)]
        more = f" and {len(failed) - 5} more" if len(failed) > 5 else ""
        st.caption(f"Failed: {', '.join(failed[:5])}{more}. The logs are in Status.")


def show_new_spaces() -> None:
    """Allowed partway, unlike the rest: a new space adds files and changes none."""
    had = recorded(config, "fmriprep").spaces
    now = config.get("fmriprep", {}).get("output_spaces", [])
    added = [s for s in now if s not in had]
    if had and added and subjects_in(Path(config["paths"]["derivatives_dir"]) / "fmriprep"):
        st.info(
            f"Subjects finished before {', '.join(f'`{s}`' for s in added)} was added do not "
            "have it. Run them again if you need it for everyone."
        )


def show_command(step: str) -> None:
    """The job as it would be submitted, for a unit the reader picks."""
    if not st.toggle("Show the full command", key=f"_map_command_{step}"):
        return
    stages = passes(config, step)
    stage = stages[0]
    if len(stages) > 1:
        stage = st.radio(
            "Pass", stages, format_func=PASSES.__getitem__, horizontal=True, key="_map_pass"
        )
    units = discover_units(config["paths"])
    if SPECS[stage].unit == "subject":
        units = list(dict.fromkeys((sub, "") for sub, _ in units))
    if not units:
        st.caption("There is no subject to write it for yet.")
        return
    labels = {f"sub-{sub}" + (f" ses-{ses}" if ses else ""): (sub, ses) for sub, ses in units}
    chosen = st.selectbox("For", list(labels), key=f"_map_unit_{stage}", width=280)
    try:
        script = preview_script(config, stage, *labels[chosen])
    except (PipelineError, OSError) as exc:
        st.info(f"It would not launch for {chosen}: {exc}")
        return
    command = container_command(script)
    if command:
        st.code(command, language="bash")
        with st.expander("The whole job script"):
            st.code(script, language="bash")
    else:
        st.code(script, language="bash", height=420)


def show_my_email() -> None:
    """The one setting that is a person's and not the project's."""
    st.divider()
    st.markdown("**Only you**")
    st.caption(f"Your own setting, saved in `{user_config_path()}` and not in the project.")
    mine = str(_load_toml(user_config_path()).get("slurm", {}).get("email", ""))
    email = st.text_input("Email me about my jobs", mine, key="_map_email", width=420).strip()
    projects = str(config.get("slurm", {}).get("email", ""))
    if projects != mine:
        st.caption(f"This project sends its job emails to `{projects}` instead.")
    if st.button("Save my email", key="_save_email"):
        with reported_save(user_config_path()):
            save_user_config({"slurm": {"email": email}} if email else {}, {"slurm": ("email",)})
            queue_toast("Saved your email")
            st.rerun()
    leftover = flat_settings(retired_settings())
    if leftover:
        st.caption(
            "Your own config still holds settings duckbrain no longer reads, because each "
            "project states its own: "
            + ", ".join(f"`{k}`" for k in sorted(leftover))
            + f". You can delete them from `{user_config_path()}`."
        )


def show_actions(selected: str, stages: tuple[str, ...]) -> None:
    """The right-hand panel: how far along, and everything that starts something."""
    for stage in stages:
        called = PASSES[stage].split(",")[0] if len(stages) > 1 else ""
        show_progress("converted" if stage == "bids" else stage, called)
    if selected == "t1w":
        short = [f"sub-{s}" for s, why in t1w_source_gaps(config).items() if why]
        if short:
            more = f" and {len(short) - 5} more" if len(short) > 5 else ""
            st.caption(f"FreeSurfer can't run yet for {', '.join(short[:5])}{more}.")
        return
    if selected in PAGES:
        page, label, about = PAGES[selected]
        st.caption(about)
        if st.button(label, icon=":material/arrow_forward:", key="_go_work", width="stretch"):
            go_to(f"views/{page}", label)
    if selected in SPECS and SPECS[selected].is_slurm and counted:
        if run_panel(config, stages, counted["matrix"], counted["queued"]):
            counted["at"] = 0  # the jobs just sent are not in it
            st.rerun()


def show_details_button(selected: str, stages: tuple[str, ...]) -> None:
    """Always the same thing: this step, one subject (for a review, one run) per row."""
    if not st.button(
        "See run-level details in QC Overview"
        if selected == "review"
        else "See subject-level details in Status",
        icon=":material/arrow_forward:",
        key="_go_details",
        width="stretch",
    ):
        return
    if selected == "review":
        go_to("views/5_QC_Overview.py", "QC Overview")
        return
    # What Status's own filters read. The dataset is where every step's subjects are.
    st.session_state["board_steps"] = [] if selected == "bids" else list(stages)
    st.session_state["board_unfinished"] = False
    go_to(STATUS_PAGE, "Status")


def show_settings(selected: str) -> None:
    step = STEPS[selected]
    where = project_config_path(project).relative_to(project)
    note = f"duckbrain's settings for this project, saved in `{where}` in the project folder."
    if selected == "bids":
        note += (
            " They don't change your dataset. The name and authors reach its "
            "`dataset_description.json` when you update that file, under **Manage the dataset**."
        )
    st.caption(note)
    changes = settings_form(config, selected, st.session_state.get("_map_attempt", 0))
    if changes is not None:
        save(changes, f"Saved {step.name}", selected)
    if step.switch and st.button(f"Remove {step.name}", icon=":material/close:"):
        save({step.switch: False}, f"Removed {step.name}", "fmriprep")


def show_own_step(selected: str) -> None:
    """What the project's config says of its own step, and which versions that is now."""
    step = OWN[selected]
    try:
        code = code_records(config, step)
    except (StepError, OSError):
        code = []  # said above, as what is stopping it
    for i, file in enumerate((step.script, *step.helpers)):
        record = code[i] if code else {}
        if commit := record.get("commit"):
            version = f"commit `{commit[:12]}`"
            if not record["pushed"]:
                version += ", **not pushed yet**: nobody else can find it later"
        else:
            version = f"no version: {step.unversioned}" if step.unversioned else ""
        st.markdown(" · ".join(filter(None, ["**Script**" if i == 0 else "**Helper**", version])))
        st.code(file, language=None, wrap_lines=True)
    st.markdown("**Uses**" + ("" if step.uses else " · nothing stated"))
    if step.uses:
        st.markdown("\n".join(f"- {u.name} · {u.summary()}" for u in step.uses))
    else:
        st.caption(
            "If the script runs any tool, model or container, list it with its version, so "
            "that what made these results can be found later."
        )
    if step.methods:
        st.markdown(f"**Methods** · {step.methods}")
    try:
        options = slurm_options(config, step)
        st.caption("Job: " + ", ".join(f"{k} {v}".strip() for k, v in options.items()))
    except (StepError, OSError):
        pass
    st.caption(f"One of this project's own steps, set up in `{project_config_path(project)}`.")


def show_what_runs(step: ProjectStep) -> None:
    """The versions of a step duckbrain ships, which are not settings."""
    st.markdown("**Runs**")
    st.markdown("\n".join(f"- {u.name} · {u.summary()}" for u in step.uses))
    st.markdown(f"**Methods** · {step.methods}")


def show_files(selected: str) -> None:
    reads, writes = locations(config)[selected]
    if reads:
        show_folders("Reads", reads)
    if writes:
        show_folders("Writes" if reads else "Lives in", writes)
    image = image_path(config, selected)
    if image:
        path, exists = image
        st.markdown("**Container**" if exists else "**Container** · not found")
        st.code(path, language=None, wrap_lines=True)
    if selected not in NOT_STAGES:
        show_command(selected)


def show_listing(text: str) -> None:
    st.code(text, language=None, height=420 if text.count("\n") > 16 else "content")


def show_project_folder() -> None:
    """What is on disk, to hold against what you expect. Asked for: it reads every subject."""
    if not st.toggle("Show what is in the project folder", key="_show_tree"):
        return
    st.caption(
        "Read from disk just now. Numbers are images (`.nii`, `.nii.gz`) in each kind of folder, "
        "over all of a subject's sessions."
    )
    root = Path(config["paths"]["bids_dir"])
    show_listing(dataset_tree.overview(root))
    inside = st.selectbox(
        "List every file in", dataset_tree.folders(root), index=None, placeholder="Choose a folder"
    )
    if inside:
        listing, cut = dataset_tree.tree(root / inside)
        if cut:
            st.caption(f"The first {dataset_tree.LIMIT} entries. The folder holds more.")
        show_listing(listing)


def show_step(selected: str) -> None:
    step, stages = BOXES[selected], passes(config, selected)
    st.subheader(step.name)
    if selected in OFFICIAL:
        words, link = OFFICIAL[selected]
        st.markdown(f"“{words}” [Source]({link})")
    st.write(ABOUT.get(selected, step.blurb))
    odds = conflict(config, selected) if selected in (*TREES, *OWN) else None
    for issue in issues.get(selected, []):
        if not odds or issue != odds.message():
            st.warning(issue)
    if odds:
        with st.container(border=True):
            st.markdown("**These settings don't match the results you have**")
            blocked = explain_new_folder([odds])
            if not odds.mixed:
                st.caption("Or set them back below.")
            if st.button("Start a new folder", key="_start_new", disabled=bool(blocked)):
                if move_aside([odds], config):
                    st.rerun()
    if selected == "fmriprep":
        show_new_spaces()
    if selected == "review" and not is_on(config, "mriqc"):
        st.info("Without MRIQC you review from fMRIPrep's pictures, with fewer measures.")
    if selected == "shared":  # nothing to start, and no subjects
        show_settings(selected)
        show_my_email()
        return
    if selected == "t1w":  # nothing of duckbrain's to set or to start
        show_actions(selected, stages)
        show_files(selected)
        return
    given_to, actions = st.columns([3, 2])
    with given_to.container(border=True, key="_panel_settings"):
        st.markdown("#### Settings and files")
        if selected in OWN and selected not in STEPS:
            show_own_step(selected)
        else:
            show_settings(selected)
        if selected in OWN and selected in STEPS:
            show_what_runs(OWN[selected])
        show_files(selected)
    with actions.container(border=True, key="_panel_actions"):
        st.markdown("#### Actions")
        show_actions(selected, stages)
    if selected == "bids":
        show_project_folder()
    show_details_button(selected, stages)


st.html("<style>.st-key-_panel_actions { background: #f5f6f8; }</style>")
pending = st.session_state.get("_map_pending")
with st.container(border=True):
    if pending and pending["project"] == project:
        ask_first(pending)
    else:
        show_step(selected)

# Last, so the page is up and usable before a count that can take seconds.
if stale:
    try:
        fresh = _survey()
    except Exception as exc:  # the map still works; only the counts are missing
        st.caption(f"Could not count what is finished: {exc}")
    else:
        st.session_state["_map_counted"] = fresh
        st.rerun()

# Here and not at the top: a save changes the config, which makes the count above
# stale, and its rerun would discard a message already raised on this run.
flush_toasts()
