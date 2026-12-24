"""Entrypoint navigation — declarative top nav + the active-project bar.

``gui/app.py`` moved off the filesystem ``pages/`` convention onto
``st.navigation(position="top")`` so the nav sits along the top and leaves the
left side free. These lock in the parts that would fail silently: that every
declared page file actually exists, that the landing page is computed (Status
with a project open, Setup without), and that the project bar (which replaced
the sidebar indicator) renders and can switch.
"""

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from conftest import REPO_ROOT, page_path
from duckbrain.config import remember_project, save_project_config, scaffold_project
from duckbrain.gui.app import (
    _BIDS_PAGES,
    _ICON,
    _KEYBOARD_FOCUS_CSS,
    _PAGES,
    _PAGES_DIR,
    _QC_PAGES,
    _URL_PATHS,
    _shorten,
)

APP = page_path("src/duckbrain/gui/app.py")


@pytest.fixture
def user_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKBRAIN_USER_CONFIG", str(tmp_path / "user.toml"))


@pytest.fixture(autouse=True)
def _no_ambient_project(monkeypatch):
    monkeypatch.delenv("DUCKBRAIN_PROJECT_DIR", raising=False)


def test_every_declared_page_file_exists():
    """A typo'd filename would only surface as a 404 in the browser."""
    missing = [f for f, _ in [*_PAGES, *_BIDS_PAGES, *_QC_PAGES] if not (_PAGES_DIR / f).is_file()]
    assert missing == []


def test_the_bidsification_group_is_ingestion_conversion_project():
    """DICOMs in, a valid managed BIDS tree out — the two pages that do the
    work, then the one that manages what they produce. The deep
    links on Status and Ingestion navigate into the group, so a page falling
    out of it fails at click time on a page nobody tests by hand."""
    assert [f for f, _ in _BIDS_PAGES] == [
        "2_Data_Ingestion.py",
        "3_BIDS_Conversion.py",
        "3a_Project.py",
    ]

    import re

    declared = {f for f, _ in [*_PAGES, *_BIDS_PAGES, *_QC_PAGES]}
    for source_file in ("views/0_Project_Status.py", "views/2_Data_Ingestion.py"):
        source = (Path(__file__).parent.parent / "src/duckbrain/gui" / source_file).read_text()
        targeted = {Path(m).name for m in re.findall(r'"views/([^"]+\.py)"', source)}
        assert targeted <= declared, f"navigated-to but not in the nav: {targeted - declared}"


def test_the_qc_group_is_exactly_overview_and_inspect():
    """Two QC pages since the rework: the cohort worklist and the run inspector.

    The domain taxonomy no longer maps to pages — it structures the inspector's
    sections instead — so what must not drift now is the pair of navigation
    targets the pages hand each other: ``st.switch_page``/``st.page_link`` to an
    unregistered page fails at click time, on a page nobody tests by hand.
    """
    assert [f for f, _ in _QC_PAGES] == ["5_QC_Overview.py", "5a_QC_Inspect.py"]

    import re

    declared = {f for f, _ in _QC_PAGES}
    source = (Path(__file__).parent.parent / "src/duckbrain/gui/qc_panels.py").read_text()
    targeted = {Path(m).name for m in re.findall(r'"views/(5[^"]+\.py)"', source)}
    assert targeted <= declared, f"navigated-to but not in the nav: {targeted - declared}"


def test_the_qc_group_leads_with_the_overview():
    """It is the only QC page that shows the whole cohort, so it is the way in."""
    assert _QC_PAGES[0][0] == "5_QC_Overview.py"


def test_the_pipeline_leads_the_bar():
    # The home page, even when a project-less session lands on Setup instead.
    assert _PAGES[0][0] == "0a_Pipeline.py"


def test_a_projectless_session_lands_on_setup(user_cfg):
    """The default page is computed, not fixed. With nothing open there
    is no cockpit to show, so the landing is the page that can open one."""
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any("Project Setup" in t.value for t in at.title)


def test_a_session_with_a_project_lands_on_its_pipeline(user_cfg, tmp_path, monkeypatch):
    """The other half of the computed default: a returning user with an active
    project wants its pipeline, not a Setup detour."""
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    save_project_config(str(proj), {"project": {"name": "Mine"}})
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(proj))

    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any("Mine" in t.value for t in at.title)


def test_app_runs_and_shows_no_project_prompt(user_cfg):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any(
        "start in **Setup**" in c.value.lower() or "start in **setup**" in c.value.lower()
        for c in at.caption
    )


def test_project_bar_shows_the_active_project(user_cfg, tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(proj))

    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any(str(proj) in c.value for c in at.caption)


def test_switcher_offers_other_recents_and_switches(user_cfg, tmp_path, monkeypatch):
    active, other = tmp_path / "active", tmp_path / "other"
    for p in (active, other):
        scaffold_project(str(p))
    remember_project(str(other))
    remember_project(str(active))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(active))

    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    keys = {b.key for b in at.button if b.key}
    assert f"_recent_{other}" in keys  # the other project is offered
    assert f"_recent_{active}" not in keys  # the active one is not

    at.button(key=f"_recent_{other}").click().run()
    assert not at.exception
    assert at.session_state["project_dir"] == str(other)
    # The switch is this session's, not the process's: another tab served by
    # the same Streamlit process still starts on the launch project.
    assert os.environ["DUCKBRAIN_PROJECT_DIR"] == str(active)


def test_the_bar_shows_which_version_is_running(user_cfg):
    """The checkout is what runs, and it is what a bug report has to quote.

    Distribution is ``git clone`` from a working copy, so "which duckbrain" has no
    answer short of the commit — ``__version__`` names only the last release.
    """
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception

    from duckbrain.core.bids_metadata import duckbrain_version

    assert any(duckbrain_version() in c.value for c in at.caption)


def test_a_newer_release_becomes_a_link_and_silence_stays_silent(monkeypatch):
    """The notice appears only when something newer is *known* to exist.

    ``update_available`` returns ``None`` for "current" and for "could not reach
    GitHub" alike, so the bar must never render an all-clear off it — a user told
    they are up to date by a check that failed is worse off than one told nothing.
    """
    from duckbrain.gui import app

    monkeypatch.setattr(app, "_newer_release", lambda: ("v9.9.0", "https://example.invalid/r"))
    note = app._version_note()
    assert "v9.9.0" in note and "https://example.invalid/r" in note

    monkeypatch.setattr(app, "_newer_release", lambda: None)
    quiet = app._version_note()
    assert "available" not in quiet
    assert "up to date" not in quiet.lower()


def test_shorten_keeps_enough_to_disambiguate():
    assert _shorten("/projects/hulacon/bhutch/divatten") == ".../bhutch/divatten"
    assert _shorten("/short") == "/short"


def test_every_page_has_its_own_explicit_url():
    """Inferred url paths come from the filename with its numeric prefix
    stripped, which served ``3a_Project.py`` at ``/a_Project``."""
    files = [f for f, _ in [*_PAGES, *_BIDS_PAGES, *_QC_PAGES]]
    assert sorted(files) == sorted(_URL_PATHS)
    paths = list(_URL_PATHS.values())
    assert len(set(paths)) == len(paths)
    assert all(p and p == p.lower() and "_" not in p for p in paths)


def test_no_pages_directory_sits_beside_the_main_script():
    """Streamlit auto-registers ``pages/`` next to the main script until
    ``st.navigation`` has run once, so a deep link as a fresh server's first
    request got Streamlit's own sidebar of raw filenames instead of the app."""
    assert not (_PAGES_DIR.parent / "pages").exists()
    assert _PAGES_DIR.name != "pages"


def test_keyboard_focus_css_covers_the_toolbar_and_main_region(user_cfg):
    """F38/F39: Streamlit leaves a table toolbar at opacity 0 while its buttons
    have focus, and the main region with no focus indicator. The style-only
    st.html goes to the event container, so it adds nothing to the layout."""
    assert '[data-testid="stElementToolbar"]:focus-within' in _KEYBOARD_FOCUS_CSS
    assert '[data-testid="stMain"]:focus-visible' in _KEYBOARD_FOCUS_CSS
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception


def test_the_tab_icon_draws_without_a_font():
    """Streamlit renders an emoji favicon as SVG ``<text>``, so on a compute-node
    browser with no emoji font the tab showed an empty box (F17). The icon is a
    path-only SVG, and Streamlit inlines an SVG file only if it starts ``<svg``."""
    svg = _ICON.read_text()
    assert svg.lstrip().startswith("<svg")
    assert "<path" in svg
    assert "<text" not in svg
    # The OnDemand tile icon is rendered from the same file.
    assert (REPO_ROOT / "ondemand" / "icon.png").is_file()


def test_report_a_problem_shows_the_whole_bundle_before_the_download(
    user_cfg, tmp_path, monkeypatch
):
    """One click assembles the report; nothing is sent. The text is
    shown in full above the download, so the user reads what leaves their PIRG."""
    project = tmp_path / "proj"
    scaffold_project(project)
    remember_project(str(project))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(project))
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert not at.get("download_button")  # nothing offered before assembling

    at.text_area(key="_report_what").input("Clicked Run on fMRIPrep, nothing happened")
    at.button(key="_report_build").click().run()
    assert not at.exception
    shown = [c.value for c in at.code if c.value.startswith("duckbrain bug report")]
    assert shown and "Clicked Run on fMRIPrep" in shown[0]
    assert "== Config (effective, merged) ==" in shown[0]
    assert at.get("download_button")


def test_show_error_keeps_the_last_error_for_the_report():
    from duckbrain.gui.components import LAST_ERROR_KEY

    at = AppTest.from_string(
        "from duckbrain.gui.components import show_error\n"
        "try:\n"
        "    raise ValueError('boom')\n"
        "except ValueError as e:\n"
        "    show_error('Launch failed', e)\n"
    ).run()
    err = at.session_state[LAST_ERROR_KEY]
    assert err["message"] == "Launch failed: boom"
    assert "ValueError: boom" in err["trace"]


# ---- audit 261202 F-55 ----


def test_a_switch_in_one_tab_does_not_move_another_tab(user_cfg, tmp_path, monkeypatch):
    """Every tab is served by one Streamlit process, and the switch wrote
    os.environ[DUCKBRAIN_PROJECT_DIR], which every tab's pages loaded from."""
    first, second = tmp_path / "first", tmp_path / "second"
    for p in (first, second):
        scaffold_project(str(p))
    remember_project(str(second))
    remember_project(str(first))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(first))

    tab_a = AppTest.from_file(APP, default_timeout=60).run()
    tab_a.button(key=f"_recent_{second}").click().run()
    assert not tab_a.exception

    tab_b = AppTest.from_file(APP, default_timeout=60).run()
    assert not tab_b.exception
    captions = [c.value for c in tab_b.caption]
    assert any(f"`{first}`" in c for c in captions)
    assert not any(f"`{second}`" in c for c in captions)


def test_a_project_opens_when_the_recents_list_cannot_be_written(user_cfg, tmp_path, monkeypatch):
    """remember_project writes the user config; failing it raised out of
    enter_project and the project never opened."""
    import duckbrain.config as C
    from duckbrain.gui.components import enter_project

    proj = tmp_path / "proj"
    scaffold_project(str(proj))

    def refuse(project_dir, limit=10):
        raise PermissionError(13, "Permission denied", "user_config.toml")

    monkeypatch.setattr(C, "remember_project", refuse)
    enter_project(str(proj))
    import streamlit as st

    assert st.session_state["project_dir"] == str(proj)
