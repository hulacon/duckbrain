"""Project Setup: open a project, or create one.

Everything else about a project is set on the Pipeline page, under the step that
uses it. This page exists for the moment before there is a pipeline to show: it
makes the folder a duckbrain project and gives it its starting values, from a
preset where the lab has written one.
"""

import os
from pathlib import Path

import streamlit as st
from streamlit.errors import StreamlitAPIException

from duckbrain.config import (
    forget_project,
    project_config_path,
    recent_projects,
    scaffold_project,
    seed_project_config,
)
from duckbrain.core.presets import Preset, list_presets
from duckbrain.gui.components import (
    PIPELINE_PAGE,
    directory_picker,
    enter_project,
    flush_toasts,
    queue_toast,
    session_project,
)

st.set_page_config(page_title="Project Setup — duckbrain", layout="wide")
st.title("Project Setup")

# A save on the previous run confirms itself here; see `components.queue_toast`
# for why it cannot confirm itself next to the save.
flush_toasts()


def _show_pipeline() -> None:
    """Go to the project just opened."""
    try:
        st.switch_page(PIPELINE_PAGE)
    except StreamlitAPIException:  # outside st.navigation: page tests, one-page runs
        st.rerun()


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
                _show_pipeline()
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
            "They are copied into this project, and you can change them on the Pipeline page.",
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
            _show_pipeline()

active_project = st.session_state.get("project_dir")
# A project named at launch (the OnDemand form's "Project directory", or
# DUCKBRAIN_PROJECT_DIR) is already the open project to the project bar. Open it
# the way the button does: scaffold, remember, or report why not. Except where the
# button would ask first what the project starts from.
_is_new = bool(current_project) and not _has_config(current_project)
if not active_project and _is_new and _presets:
    st.info(
        f"`{current_project}` is a new project. Choose what it starts from above, then press "
        "**Open / Create Project**."
    )
    st.stop()
if not active_project and current_project and _open_project(current_project):
    if _is_new:
        _show_pipeline()
    active_project = current_project
if not active_project:
    st.info("Open or create a project above. Its pipeline and settings come next.")
    st.stop()

st.markdown(f"Open now: `{active_project}`")
try:
    st.page_link(PIPELINE_PAGE, label="Go to its pipeline", icon=":material/arrow_forward:")
except Exception:  # outside st.navigation; see `components.not_ready`
    st.caption("Go to its pipeline")
