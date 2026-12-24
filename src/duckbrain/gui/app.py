"""Main Streamlit entrypoint for duckbrain (multipage app).

Navigation is **declarative** (``st.navigation``) rather than the filesystem
``pages/`` convention, and hidden: the pipeline map is how one gets to a page, and
the project bar is the way back. The page scripts live in ``views/``, and the name is load-bearing:
Streamlit auto-registers a directory called ``pages/`` beside the main script
until ``st.navigation`` has run once. When a freshly started server's first
request is a deep link (a tab left open across a session restart), the main
script hasn't run yet, so the user got Streamlit's own sidebar of raw filenames
and a page with none of the app around it. A directory Streamlit doesn't scan
can't do that.

Each page has an explicit ``url_path``. Inferred paths come from the filename
with its numeric prefix stripped, which turned ``3a_Project.py`` into
``/a_Project``. The default page is always served at ``/``, and Streamlit
ignores its ``url_path``, so a link to it is the bare root.

The pages keep their own ``st.set_page_config`` calls. Redundant here, but it is
what lets each page still be run — and AppTest-driven — standalone.
"""

import os
from pathlib import Path

import streamlit as st
from streamlit.navigation.page import StreamlitPage

# Absolute, not relative: Streamlit executes this file as a *script*, so there is
# no parent package and ``from ..config`` raises ImportError. The previous version
# hid exactly that behind a bare ``except Exception``, which is why the sidebar's
# project indicator always read "Config not found" under `streamlit run`.
from duckbrain.config import load_config, project_config_path, recent_projects
from duckbrain.core.bids_metadata import duckbrain_version
from duckbrain.core.updates import update_available
from duckbrain.gui.components import (
    GUIDE_PAGE,
    LAST_ERROR_KEY,
    PAGE_KEY,
    PIPELINE_PAGE,
    SETUP_PAGE,
    STATUS_PAGE,
    enter_project,
)

# resolve(): st.Page validates the path, and __file__ is only relative-safe while
# the cwd happens to be the repo root. An absolute path makes nav independent of
# where the process was launched from — which is not a given under OnDemand.
_PAGES_DIR = Path(__file__).resolve().parent / "views"
# The tab icon is a file, not an emoji: Streamlit draws an emoji favicon as SVG
# <text>, which needs an emoji font, and Talapas compute nodes have none.
_ICON = Path(__file__).resolve().parent / "icon.svg"

# (filename, title). The map is the navigation: there is no bar of pages, and every
# page is opened from the step it does the work of, except four in the project bar:
# the two views of a project, Pipeline and Status, the Guide, and Setup, which is in
# the project menu.
_PAGES = [
    ("0a_Pipeline.py", "Pipeline"),
    ("1_Project_Setup.py", "Setup"),
    ("0_Project_Status.py", "Status"),
    ("2_Data_Ingestion.py", "Ingestion"),
    ("3_BIDS_Conversion.py", "Conversion"),
    ("3a_Project.py", "Project"),
    ("5_QC_Overview.py", "QC Overview"),
    ("5a_QC_Inspect.py", "Inspect a run"),
    ("6_Guide.py", "Guide"),
]

# Stable URL per page (see the module docstring), keyed by filename.
_URL_PATHS = {
    "0a_Pipeline.py": "pipeline",
    "1_Project_Setup.py": "setup",
    "0_Project_Status.py": "status",
    "2_Data_Ingestion.py": "ingestion",
    "3_BIDS_Conversion.py": "conversion",
    "3a_Project.py": "project",
    "5_QC_Overview.py": "qc-overview",
    "5a_QC_Inspect.py": "qc-inspect",
    "6_Guide.py": "guide",
}


def _page(filename: str, title: str, default: bool = False) -> StreamlitPage:
    return st.Page(
        _PAGES_DIR / filename, title=title, url_path=_URL_PATHS[filename], default=default
    )


def active_project() -> str:
    """The project this session is pointed at, session state winning over env."""
    from duckbrain.gui.components import session_project

    return session_project()


def activate_project(project_dir: str) -> None:
    """Make *project_dir* the active project and record it as most-recent.

    Sets both the session key the GUI reads and the env var the config layer
    reads, so a switch is visible to pages that go through either.
    """
    enter_project(project_dir)


def _shorten(path: str, keep: int = 2) -> str:
    """Trailing *keep* path components — enough to tell projects apart in a menu."""
    parts = Path(path).parts
    return path if len(parts) <= keep else ".../" + "/".join(parts[-keep:])


@st.cache_data(ttl=3600, show_spinner=False)
def _newer_release() -> tuple[str, str] | None:
    """Cached ``update_available()`` — one network call an hour, process-wide.

    The check reaches out to GitHub, and it sits in the render path of *every*
    page, so it must not be paid per rerun. An hour is the right coarseness: this
    is a "you have been on this checkout for weeks" notice, not a live feed.
    """
    return update_available()


def _version_note() -> str:
    """The running version, plus a link when a newer release exists.

    ``duckbrain_version()`` and not ``__version__``: it prefers a ``git describe``
    of the checkout, which is what actually runs and what a user needs to quote
    when reporting a bug. Says nothing about being current —
    :mod:`duckbrain.core.updates` cannot distinguish "current" from "could not
    reach GitHub", and a false all-clear is worse than no line at all.
    """
    here = duckbrain_version()
    newer = _newer_release()
    if not newer:
        return f"`{here}`" if here else ""
    tag, url = newer
    return f"`{here}` · [**{tag}** available]({url})" if here else f"[**{tag}** available]({url})"


def _report_popover(active: str) -> None:
    """ "Report a problem": assemble a report, show all of it, offer the file.

    Nothing is sent (``core/bug_report.py`` says why). The report carries paths and log text from
    the lab's tree, so the user reads it here before downloading, and sends the
    file themselves. Built only on the button press, never on render: it reads
    log files, which a 30 s refresh must not pay for.
    """
    from duckbrain.core.bug_report import build_bug_report, report_filename

    with st.popover("Report a problem", icon=":material/bug_report:", width="stretch"):
        st.caption(
            "Builds one text file: duckbrain's version, the last error shown, recent "
            "jobs, the newest log tails and the project's settings. Nothing is sent. "
            "Read it, then send the file to whoever supports duckbrain for you."
        )
        what = st.text_area(
            "What happened, and what did you click just before?",
            key="_report_what",
            height=100,
        )
        if st.button("Assemble report", key="_report_build", width="stretch"):
            config = None
            if active:
                try:
                    config = load_config(project_dir=active)
                except Exception as exc:  # the report still goes out without it
                    what = f"{what}\n\n(project config failed to load: {exc})"
            st.session_state["_report_text"] = build_bug_report(
                config,
                what_happened=what,
                last_error=st.session_state.get(LAST_ERROR_KEY),
                page=st.session_state.get(PAGE_KEY),
            )
        text = st.session_state.get("_report_text")
        if text:
            st.code(text, language="text", height=320)
            st.download_button(
                "Download report",
                data=text,
                file_name=report_filename(),
                mime="text/plain",
                icon=":material/download:",
                on_click="ignore",
                key="_report_download",
                width="stretch",
            )


def _view_toggle(page: str) -> None:
    """Pipeline (what runs, and running it) or Status (every subject, job and warning).

    Neither is lit on any other page, and either one leads back from it.
    """
    pages = {"Pipeline": PIPELINE_PAGE, "Status": STATUS_PAGE}
    here = page if page in pages else None
    chosen = st.segmented_control(
        "View",
        list(pages),
        default=here,
        required=True,
        key=f"_view_{page}",
        label_visibility="collapsed",
    )
    if chosen and chosen != here:
        st.switch_page(pages[chosen])


def _project_bar(page: str = "") -> None:
    """Pipeline or Status, the active project, version, guide, report button + switcher.

    Rendered *before* ``nav.run()`` for two reasons: it appears above whichever
    page is showing, and it settles the active project before the page body reads it.
    """
    active = active_project()
    st.session_state[PAGE_KEY] = page

    others = [p for p in recent_projects() if p != active]
    views, label, version, guide, report, switcher = st.columns(
        [1.9, 3, 1.7, 0.9, 2, 1.25], vertical_alignment="center"
    )
    if _default_page() == "0a_Pipeline.py":
        with views:
            _view_toggle(page)
    guide.page_link(GUIDE_PAGE, label="Guide", icon=":material/menu_book:")
    with label:
        st.caption(f"Project: `{active}`" if active else "No project open — start in **Setup**.")
    with version:
        note = _version_note()
        if note:
            st.caption(note)
    with report:
        _report_popover(active)
    with switcher, st.popover("Projects", width="stretch"):
        st.page_link(SETUP_PAGE, label="Open or create a project", icon=":material/add:")
        if others:
            st.caption("Recent projects")
        for path in others:
            if st.button(_shorten(path), key=f"_recent_{path}", help=path, width="stretch"):
                activate_project(path)
                st.rerun()


def _default_page() -> str:
    """Where a launch lands: the project's pipeline, or Setup where there is none.

    A folder named at launch that is not a project yet lands on Setup too, which
    is where it becomes one. Computed at nav time from the same source the pages
    read.
    """
    active = active_project()
    ready = bool(active) and os.path.exists(project_config_path(active))
    return "0a_Pipeline.py" if ready else "1_Project_Setup.py"


# Keyboard focus that Streamlit leaves invisible (WCAG 2.4.7):
# - a table's toolbar (Show/hide columns, Download, Search, Fullscreen) is in
#   the Tab order but stays at opacity 0 until hovered, so a keyboard user
#   tabs through four buttons they can't see;
# - the main scroll region takes focus (so the keyboard can scroll it) with no
#   indicator at all.
# Both reproduce on stock Streamlit (1.61.1 and 1.65.0). Upstream:
# streamlit/streamlit#17337 (toolbar) and #17338 (main region); drop a rule
# once its issue is fixed in the pinned Streamlit.
_KEYBOARD_FOCUS_CSS = """<style>
[data-testid="stElementToolbar"]:focus-within { opacity: 1; }
[data-testid="stMain"]:focus-visible { outline: 2px solid #c62828; outline-offset: -2px; }
</style>"""


def main() -> None:
    st.set_page_config(
        page_title="duckbrain",
        page_icon=str(_ICON),
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    st.html(_KEYBOARD_FOCUS_CSS)  # style-only, so it takes no space on the page
    default = _default_page()
    nav = st.navigation([_page(f, t, default=(f == default)) for f, t in _PAGES], position="hidden")
    _project_bar(nav.title)
    nav.run()


if __name__ == "__main__":
    main()
