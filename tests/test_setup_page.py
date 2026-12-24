"""Interaction tests for Project Setup: opening a project, and creating one.

Its settings are the Pipeline page's, tested in ``test_pipeline_page.py``.
"""

import pytest
from streamlit.testing.v1 import AppTest

from conftest import REPO_ROOT, TOOL_VERSIONS, page_path
from duckbrain.config import USER_CONFIG_ENV, remember_project, scaffold_project
from duckbrain.core.presets import PRESETS_ENV

PAGE = page_path("src/duckbrain/gui/views/1_Project_Setup.py")


@pytest.fixture
def project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(proj))
    # Never touch the developer's real ~/.config/duckbrain/config.toml.
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))
    return proj


def _open(project):
    """A page instance with *project* already open.

    Seeds session state directly rather than driving the picker widget. (A
    project in the env var alone is opened by the page itself; see
    ``test_a_project_named_at_launch_is_open_in_setup``.)
    """
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["project_dir"] = str(project)
    return at.run()


def _button(at, label):
    for b in at.button:
        if b.label == label:
            return b
    raise AssertionError(f"no button labelled {label!r}; have {[b.label for b in at.button]}")


# ---- TODO #17.7 / #17.8: the page must describe the project it is on ---------


# ---- presets ----


@pytest.fixture
def presets(tmp_path, monkeypatch):
    folder = tmp_path / "presets"
    folder.mkdir()
    monkeypatch.setenv(PRESETS_ENV, str(folder))
    (folder / "course.toml").write_text(
        '[preset]\nname = "Course"\ndescription = "For the class"\n'
        '[slurm]\naccount = "class"\n[containers]\nfmriprep_version = "24.1.1"\n'
    )
    return folder


def test_a_new_project_named_at_launch_asks_what_it_starts_from(presets, tmp_path, monkeypatch):
    """The OnDemand form names the project, and the page opened it on arrival:
    the versions were written before anyone could choose the preset."""
    from duckbrain.config import _load_toml, project_config_path

    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user.toml"))
    root = tmp_path / "study"
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(root))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert not project_config_path(root).exists()
    assert any("Choose what it starts from" in i.value for i in at.info)
    assert _button(at, "Open / Create Project").disabled

    (box,) = [s for s in at.selectbox if s.label == "Start this project from"]
    assert box.value is None and box.options == ["Course", "duckbrain's defaults"]
    box.select("Course").run()
    assert any("For the class" in c.value for c in at.caption)
    _button(at, "Open / Create Project").click().run()
    assert not at.exception

    stored = _load_toml(project_config_path(root))
    assert stored["slurm"] == {"account": "class"}
    assert stored["containers"] == {**TOOL_VERSIONS, "fmriprep_version": "24.1.1"}
    assert "preset" not in stored
    # Its own from here on, and not asked again.
    (presets / "course.toml").write_text('[containers]\nfmriprep_version = "9"\n')
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not any(s.label == "Start this project from" for s in at.selectbox)
    assert _load_toml(project_config_path(root)) == stored


def test_the_defaults_can_be_chosen_over_a_preset(presets, tmp_path, monkeypatch):
    from duckbrain.config import _load_toml, project_config_path

    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user.toml"))
    (presets / "broken.toml").write_text("[slurmm]\n")
    root = tmp_path / "study"
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(root))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert any("broken.toml" in w.value and "slurmm" in w.value for w in at.warning)
    (box,) = [s for s in at.selectbox if s.label == "Start this project from"]
    box.select("duckbrain's defaults").run()
    _button(at, "Open / Create Project").click().run()
    assert not at.exception
    assert "slurm" not in _load_toml(project_config_path(root))


# ---- use_nordic ----
#
# The cockpit marks the NORDIC stage n/a, and refuses to offer it, whenever
# use_nordic is off (surveyor.survey_project, pipeline.stage_runnable). That gate
# is right, but the flag it reads had no control anywhere in the GUI — it existed
# only as a default in config/base.toml — so a project could never say it *did*
# use NORDIC, and the stage simply vanished from the board with no way back.


# ---- #41.1: declaring an existing BIDS dataset --------------------------------


# ---- use_external (FreeSurfer) ----
#
# Same gate shape as use_nordic one section up: the surveyor marks the
# freesurfer stage n/a and the cockpit refuses to offer it while use_external
# is off — so the flag needs a control here, or a project can never say it
# wants the external FS8 recon and the stage never appears.


# ---- Opening a project ------------------------------------------------------


def _no_active_project(tmp_path, monkeypatch):
    """Page state for the *opening* flow: nothing active, recents from a tmp
    user config (the env var would otherwise pre-open a project and hide the
    clicked one from the recents list)."""
    monkeypatch.delenv("DUCKBRAIN_PROJECT_DIR", raising=False)
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))


def test_a_recents_click_opens_the_project(tmp_path, monkeypatch):
    _no_active_project(tmp_path, monkeypatch)
    proj = tmp_path / "proj"
    scaffold_project(proj)
    remember_project(proj)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _button(at, str(proj)).click().run()
    assert not at.exception
    assert at.session_state["project_dir"] == str(proj)


def test_an_unwritable_project_root_reports_instead_of_crashing(tmp_path, monkeypatch):
    """Adopting an existing BIDS tree starts with a scaffold write; on a root
    the operator cannot write, that used to die as a raw PermissionError — the
    first thing a new lab pointing duckbrain at a colleague's dataset would
    see. It must render as an error that names the fix, and must not
    half-activate the project."""
    _no_active_project(tmp_path, monkeypatch)
    locked = tmp_path / "locked_bids"
    locked.mkdir()
    remember_project(locked)
    locked.chmod(0o555)
    try:
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        _button(at, str(locked)).click().run()
        assert not at.exception
        assert any("write access" in e.value for e in at.error)
        assert "project_dir" not in at.session_state
    finally:
        locked.chmod(0o755)


def test_a_project_named_at_launch_is_open_in_setup(project):
    """The OnDemand form's "Project directory" reaches the app as
    DUCKBRAIN_PROJECT_DIR, and the project bar and Status treat it as open.
    Setup used to read session state only, so it showed "Open or create a
    project above" for a project the bar said was open, and hid every
    setting until the user opened it a second time."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert at.session_state["project_dir"] == str(project)
    assert not any("Open or create a project" in i.value for i in at.info)
    assert any("Open now" in m.value for m in at.markdown)


def test_an_unwritable_project_named_at_launch_reports_and_stays_closed(tmp_path, monkeypatch):
    """Opening at launch goes through the same scaffold as the button, so a
    root the user cannot write must give the same named error and must not
    half-activate the project."""
    _no_active_project(tmp_path, monkeypatch)
    locked = tmp_path / "locked_bids"
    locked.mkdir()
    locked.chmod(0o555)
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(locked))
    try:
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        assert not at.exception
        assert any("write access" in e.value for e in at.error)
        assert "project_dir" not in at.session_state
    finally:
        locked.chmod(0o755)


def _project_picker(at):
    for ti in at.text_input:
        if ti.label == "Project directory":
            return ti
    raise AssertionError("no Project directory field")


def test_the_project_picker_starts_empty_with_open_disabled(tmp_path, monkeypatch):
    """It used to seed `/projects` itself, marked "✓ Selected", beside the
    page's only primary button — so a new user's first click tried to make
    `/projects` the project root."""
    _no_active_project(tmp_path, monkeypatch)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert _project_picker(at).value == ""
    assert _button(at, "Open / Create Project").disabled
    assert not any("Selected" in c.value for c in at.caption)


def test_opening_a_new_project_reruns_and_confirms_with_a_toast(tmp_path, monkeypatch):
    """Confirming in place left the page drawn before the click: the project
    bar said "No project open" and the picker "will be created" beside a
    success box saying the opposite."""
    _no_active_project(tmp_path, monkeypatch)
    new = tmp_path / "study"
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _project_picker(at).input(str(new)).run()
    _button(at, "Open / Create Project").click().run()
    assert not at.exception
    assert at.session_state["project_dir"] == str(new)
    assert any("Active project" in t.value for t in at.toast)
    assert not any("will be created" in c.value for c in at.caption)


@pytest.mark.parametrize("is_dataset", [False, True])
def test_an_unwritable_root_gets_advice_that_fits_it(tmp_path, monkeypatch, is_dataset):
    """Ask-the-owner advice is for adopting someone's dataset. For a folder that
    is simply not yours (a PIRG root, `/projects`) it sent a new user after the
    wrong person; they need to pick a folder of their own."""
    _no_active_project(tmp_path, monkeypatch)
    locked = tmp_path / "locked"
    locked.mkdir()
    if is_dataset:
        (locked / "dataset_description.json").write_text("{}")
    remember_project(locked)
    locked.chmod(0o555)
    try:
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        _button(at, str(locked)).click().run()
        msg = " ".join(e.value for e in at.error)
        assert "write access" in msg
        assert ("ask its owner" in msg) is is_dataset
        assert ("folder of your own" in msg) is not is_dataset
    finally:
        locked.chmod(0o755)


def test_opening_a_new_project_writes_what_it_will_run(tmp_path, monkeypatch):
    """Looked up at each launch instead, the versions were whoever pressed the
    button's, and changed when the shipped default did."""
    from duckbrain.config import _load_toml, project_config_path, save_user_config

    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user.toml"))
    save_user_config({"containers": {"fmriprep_version": "24.1.1"}, "slurm": {"email": "a@b.c"}})
    root = tmp_path / "study"
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(root))
    assert not AppTest.from_file(PAGE, default_timeout=60).run().exception

    stored = _load_toml(project_config_path(root))
    shipped = _load_toml(REPO_ROOT / "config" / "base.toml")["containers"]
    assert stored["containers"] == shipped  # and nothing of this person's own
    assert "slurm" not in stored  # an email is one person's

    # Opening it again, by anyone, leaves the file alone.
    save_user_config({"containers": {"fmriprep_version": "99"}})
    before = project_config_path(root).read_bytes()
    AppTest.from_file(PAGE, default_timeout=60).run()
    assert project_config_path(root).read_bytes() == before


def test_forgetting_a_recent_project_is_a_labelled_button(tmp_path, monkeypatch):
    """A glyph-only "✕" was announced as its symbol: Streamlit sets no
    aria-label and does not expose `help=` to assistive tech."""
    _no_active_project(tmp_path, monkeypatch)
    proj = tmp_path / "proj"
    scaffold_project(proj)
    remember_project(proj)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    labels = [b.label for b in at.button]
    assert "Forget" in labels
    assert "✕" not in labels
    _button(at, "Forget").click().run()
    assert not at.exception
    assert str(proj) not in [b.label for b in at.button]


# ---- audit 261202 F-34 ------------------------------------------------------


def _switch_to(at, path):
    at.button(key=f"open_recent_{path}").click().run()
    assert not at.exception
    return at


def test_opening_another_project_leaves_the_last_ones_page_state_behind(project, tmp_path):
    """Page state is keyed by widget, not by project. A QC note, fMRIPrep flags
    or a QSIPrep resolution entered for one project reappeared, and would be
    saved or submitted, in the next one opened in the same session."""
    other = tmp_path / "other"
    scaffold_project(str(other))
    remember_project(str(other))
    at = _open(project)
    at.session_state["fp_extra_flags"] = "--project-A-only"
    at.session_state["reason_sub-01_task-rest_run-1_bold"] = "a note about project A"
    _switch_to(at, str(other))
    assert at.session_state["project_dir"] == str(other)
    assert "fp_extra_flags" not in at.session_state
    assert "reason_sub-01_task-rest_run-1_bold" not in at.session_state


def test_reopening_the_same_project_by_another_path_keeps_page_state(project, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(project)
    remember_project(str(alias))
    at = _open(project)
    at.session_state["fp_extra_flags"] = "--kept"
    _switch_to(at, str(alias))
    assert at.session_state["fp_extra_flags"] == "--kept"


# ---- audit 261202 F-59 ----
