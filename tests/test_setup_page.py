"""Interaction tests for the Project Setup page.

The thing under test is feedback on save, not the writing itself (``save_*_config``
is covered by ``test_config.py``). Both save buttons end in ``st.rerun()``, which
restarts the script and discards anything written before it — so the confirmation
has to be a *toast*, which survives a rerun, and an ``st.success`` box here is a
silent regression: the file is written, the user sees nothing, and the button
reads as broken. That was the reported bug (2026-07-22).
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from conftest import REPO_ROOT, TOOL_VERSIONS, page_path
from duckbrain.config import USER_CONFIG_ENV, load_config, remember_project, scaffold_project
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


@pytest.mark.parametrize("label", ["Save project settings", "Save your preferences"])
def test_save_buttons_confirm_with_a_toast(project, label):
    at = _open(project)
    assert not at.exception
    _button(at, label).click().run()
    assert not at.exception
    assert any("Saved" in t.value for t in at.toast), (
        f"{label!r} gave no toast — a success box written before st.rerun() is "
        "discarded, so the save looks like it did nothing."
    )


def test_save_project_settings_persists(project):
    at = _open(project)
    for ti in at.text_input:
        if ti.label == "Project name":
            ti.set_value("toast-check")
    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert (project / "code" / "duckbrain.toml").exists()
    assert load_config(project_dir=str(project))["project"]["name"] == "toast-check"


def test_save_project_settings_keeps_hand_written_slurm_overrides(project):
    """DB-001, end to end through the real button payload.

    The unit test in test_config.py pins `_save_sections`; this pins that the
    page actually declares its ownership. A project with a hand-tuned
    [slurm.overrides.fmriprep] lost it to any Setup save — a rename, a DICOM
    source change — and later submissions silently used different resources.
    """
    from duckbrain.config import _load_toml, project_config_path, save_project_config

    save_project_config(
        str(project),
        {
            "slurm": {
                "account": "hulacon",
                "memory": "64G",
                "overrides": {"fmriprep": {"time": "48:00:00"}},
            }
        },
    )

    at = _open(project)
    for ti in at.text_input:
        if ti.label == "Project name":
            ti.set_value("renamed")
    _button(at, "Save project settings").click().run()
    assert not at.exception

    stored = _load_toml(project_config_path(str(project)))["slurm"]
    assert stored["overrides"]["fmriprep"]["time"] == "48:00:00"
    assert stored["memory"] == "64G"


def test_saving_preferences_keeps_user_level_slurm_keys(project, tmp_path):
    """The preferences button writes only [slurm].email, and the rest is not its
    to delete, whether duckbrain still reads it (`mail_type`) or not (`account`)."""
    from duckbrain.config import _load_toml, save_user_config

    save_user_config({"slurm": {"account": "hulacon", "mail_type": "END,FAIL"}})

    at = _open(project)
    # The email must be non-empty or `_clean_dict` drops [slurm] entirely and the
    # section is never rewritten — the bug would hide behind an accidental no-op.
    for ti in at.text_input:
        if ti.label == "SLURM email":
            ti.set_value("ben@example.edu")
    _button(at, "Save your preferences").click().run()
    assert not at.exception

    stored = _load_toml(tmp_path / "user_config.toml")["slurm"]
    assert stored["account"] == "hulacon"
    assert stored["mail_type"] == "END,FAIL"


def test_user_config_env_is_respected(project, tmp_path):
    """Guard on the fixture itself: a leaky test here would rewrite a real config."""
    real = Path.home() / ".config" / "duckbrain" / "config.toml"
    before = real.read_bytes() if real.exists() else None
    at = _open(project)
    _button(at, "Save your preferences").click().run()
    assert not at.exception
    assert (tmp_path / "user_config.toml").exists()
    assert (real.read_bytes() if real.exists() else None) == before


def test_setup_flags_a_partition_this_cluster_does_not_have(project, monkeypatch):
    """duckbrain shipped `medium` as its default partition and this cluster has
    no such partition. It was invisible while a per-stage default outranked it;
    now that the field reaches jobs, a stale value must be visible before it
    rejects every submission."""
    import duckbrain.gui.views  # noqa: F401  (namespace exists before patching)
    import duckbrain.slurm.monitor as M

    monkeypatch.setattr(M, "known_partitions", lambda: {"compute", "computelong"})
    from duckbrain.config import save_project_config

    save_project_config(str(project), {"slurm": {"partition": "medium"}})

    at = _open(project)
    assert not at.exception
    assert any("Not a partition on this cluster" in e.value for e in at.error), (
        "a partition the cluster does not have must be flagged, not saved quietly"
    )


def test_no_partition_complaint_when_slurm_cannot_be_queried(project, monkeypatch):
    """Off-cluster, sinfo returns nothing — that is 'cannot validate', not
    'no partitions exist'. A false accusation would be worse than no check."""
    import duckbrain.slurm.monitor as M

    monkeypatch.setattr(M, "known_partitions", lambda: set())
    from duckbrain.config import save_project_config

    save_project_config(str(project), {"slurm": {"partition": "anything"}})

    at = _open(project)
    assert not at.exception
    assert not any("Not a partition" in e.value for e in at.error)


# ---- TODO #17.7 / #17.8: the page must describe the project it is on ---------


def test_pickers_follow_a_project_switch(project, tmp_path, monkeypatch):
    """A picker's committed selection is sticky per session; switching projects
    must re-seed it. It didn't, so the DICOM-source field kept showing the
    PREVIOUS project's path — with a green "✓ Selected:" on it — and saving wrote
    that path into the new project."""
    from duckbrain.config import save_project_config, scaffold_project

    other = tmp_path / "other"
    scaffold_project(str(other))
    save_project_config(str(project), {"dcm_source": {"dir": "/dicom/A"}})
    save_project_config(str(other), {"dcm_source": {"dir": "/dicom/B"}})

    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["project_dir"] = str(project)
    at.run()
    assert any(ti.value == "/dicom/A" for ti in at.text_input)

    # Same session, different project — the picker must not hold /dicom/A.
    at.session_state["project_dir"] = str(other)
    at.run()
    assert not at.exception
    assert any(ti.value == "/dicom/B" for ti in at.text_input), (
        "picker still shows the previous project's DICOM source"
    )
    assert not any(ti.value == "/dicom/A" for ti in at.text_input)


def test_tool_fields_show_what_this_projects_jobs_use(project, tmp_path):
    """They showed the user's own value beside a project that pinned another, and
    checked the containers against it: a missing image was reported for a
    directory no job would look in."""
    from duckbrain.config import _load_toml, save_project_config, save_user_config

    containers = tmp_path / "containers"
    containers.mkdir()
    for name, ver in (("dcm2bids", "3.2.0"), ("fmriprep", "23.2.0"), ("mriqc", "24.0.2")):
        (containers / f"{name}-{ver}.sif").write_bytes(b"")
    save_user_config(
        {"containers": {"fmriprep_version": "24.1.1"}, "paths": {"containers_dir": "/nope"}}
    )
    save_project_config(
        str(project),
        {
            "containers": {**TOOL_VERSIONS, "fmriprep_version": "23.2.0"},
            "paths": {"containers_dir": str(containers), "sourcedata_dir": "/elsewhere"},
        },
    )
    before = _load_toml(tmp_path / "user_config.toml")

    at = _open(project)
    assert not at.exception
    assert [ti.value for ti in at.text_input if ti.label == "fMRIPrep version"] == ["23.2.0"]
    assert not any("Container not found" in w.value for w in at.warning)
    assert not any("does not exist" in w.value for w in at.warning)

    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert _load_toml(tmp_path / "user_config.toml") == before
    # A [paths] key the page has no field for is not its to remove.
    assert load_config(project_dir=str(project))["paths"]["sourcedata_dir"] == "/elsewhere"


def test_settings_the_project_does_not_state_are_offered_and_can_be_written(project, tmp_path):
    from duckbrain.config import save_project_config, save_user_config, unstated_settings

    containers = tmp_path / "containers"
    containers.mkdir()
    save_user_config(
        {
            "containers": {"fmriprep_version": "24.1.1", "mriqc_version": "23.1.0"},
            "paths": {"containers_dir": str(containers)},
        }
    )
    save_project_config(str(project), {"containers": {"mriqc_version": "24.0.2"}})
    at = _open(project)
    offer = next(w.value for w in at.warning if "does not state these settings" in w.value)
    assert "`containers.fmriprep_version` = `24.1.1` (from your own config)" in offer
    assert "`containers.dcm2bids_version` = `3.2.0` (duckbrain default)" in offer
    assert "mriqc_version" not in offer
    # Offered is not in force: the field shows what a job would use, which is nothing.
    assert [ti.value for ti in at.text_input if ti.label == "fMRIPrep version"] == [""]

    at.button(key="write_unstated").click().run()
    assert not at.exception
    assert unstated_settings(project) == {}
    assert not any("does not state these settings" in w.value for w in at.warning)
    # What was written is what the page now holds, so the next save keeps it.
    _button(at, "Save project settings").click().run()
    assert not at.exception
    config = load_config(project_dir=str(project))
    stored = config["containers"]
    assert (stored["fmriprep_version"], stored["mriqc_version"]) == ("24.1.1", "24.0.2")
    assert config["paths"]["containers_dir"] == str(containers)


def test_no_containers_directory_is_suggested_or_saved(project):
    """~/containers was, and one save made it everybody's."""
    at = _open(project)
    assert any("No containers directory is set" in w.value for w in at.warning)
    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert not load_config(project_dir=str(project))["paths"]["containers_dir"]


def test_settings_no_longer_read_are_named_beside_the_preferences(project, tmp_path):
    from duckbrain.config import save_user_config

    save_user_config({"slurm": {"email": "a@b.c"}, "recent": {"projects": ["/x"]}})
    assert not any("no longer reads" in c.value for c in _open(project).caption)
    save_user_config({"slurm": {"email": "a@b.c", "account": "lab"}})
    (said,) = [c.value for c in _open(project).caption if "no longer reads" in c.value]
    assert "`slurm.account`" in said and "email" not in said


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
    assert [ti.value for ti in at.text_input if ti.label == "Account / PIRG"] == ["class"]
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


def test_saving_preferences_keeps_the_recent_projects_list(project, tmp_path):
    import os

    from duckbrain.config import USER_CONFIG_ENV, _load_toml, save_user_config

    save_user_config({"recent": {"projects": ["/x", "/y"]}})
    at = _open(project)
    _button(at, "Save your preferences").click().run()
    assert not at.exception

    stored = _load_toml(os.environ[USER_CONFIG_ENV])
    assert stored["recent"]["projects"] == ["/x", "/y"]


# ---- use_nordic ----
#
# The cockpit marks the NORDIC stage n/a, and refuses to offer it, whenever
# use_nordic is off (surveyor.survey_project, pipeline.stage_runnable). That gate
# is right, but the flag it reads had no control anywhere in the GUI — it existed
# only as a default in config/base.toml — so a project could never say it *did*
# use NORDIC, and the stage simply vanished from the board with no way back.


def _toggle(at, label):
    for t in at.toggle:
        if t.label == label:
            return t
    raise AssertionError(f"no toggle labelled {label!r}; have {[t.label for t in at.toggle]}")


_USE_NORDIC = "fMRIPrep reads NORDIC-denoised data"


def test_the_nordic_and_freesurfer_captions_are_plain(project):
    """F24: one plain sentence each for a first-time user; the maintainer's
    detail ("producer", "machine facts", config keys) stays in the help."""
    captions = [c.value for c in _open(project).caption]
    assert any("Leave this off unless your lab has decided to use it" in c for c in captions)
    assert any("Leave it off unless your lab runs FreeSurfer 8" in c for c in captions)
    jargon = ("producer", "consumes", "machine facts", "install_root", "cockpit")
    assert not [c for c in captions if any(j in c for j in jargon)]


def test_use_nordic_can_be_turned_on_and_reads_back_on(project):
    at = _open(project)
    assert not at.exception
    assert _toggle(at, _USE_NORDIC).value is False, "a fresh project should default to off"

    _toggle(at, _USE_NORDIC).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    # The value the cockpit actually reads, through the full config layering.
    assert load_config(project_dir=str(project))["nordic"]["use_nordic"] is True
    # ...and the widget reseeds from it, rather than resetting to the base default.
    assert _toggle(_open(project), _USE_NORDIC).value is True


def test_use_nordic_off_is_written_rather_than_dropped(project):
    """Off is a statement the project config has to be able to make.

    `_clean_dict` strips empty values, and an owned section reconciles field by
    field against what it is handed — so a `use_nordic` omitted when false would
    be *deleted* on save, leaving the project unable to record that the toggle
    was ever considered.
    """
    from duckbrain.config import _load_toml, project_config_path

    at = _open(project)
    _toggle(at, _USE_NORDIC).set_value(True)
    _button(at, "Save project settings").click().run()

    at = _open(project)
    _toggle(at, _USE_NORDIC).set_value(False)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    stored = _load_toml(project_config_path(project))
    assert stored["nordic"]["use_nordic"] is False
    assert load_config(project_dir=str(project))["nordic"]["use_nordic"] is False


def test_saving_setup_keeps_the_rest_of_the_nordic_section(project):
    """This page owns one key of [nordic]; the others are not its to delete.

    Same shape as DB-001, one section over: a form that owns part of a section
    and replaces the whole thing wipes live config while reporting success.
    """
    from duckbrain.config import _load_toml, project_config_path, save_project_config

    save_project_config(
        str(project),
        {"nordic": {"magnitude_only": False, "matlab_module": "matlab/R2023b"}},
    )

    at = _open(project)
    _toggle(at, _USE_NORDIC).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    stored = _load_toml(project_config_path(project))["nordic"]
    assert stored["use_nordic"] is True
    assert stored["magnitude_only"] is False
    assert stored["matlab_module"] == "matlab/R2023b"


def test_use_nordic_toggle_puts_nordic_back_on_the_board(project):
    """The point of the toggle: it reaches the surveyor and un-hides the stage.

    Asserting the round-trip through survey_project rather than the config key,
    because the complaint was never about a config value — it was that NORDIC had
    no run control anywhere on the cockpit.
    """
    from duckbrain.core.surveyor import survey_project

    (project / "sub-01" / "func").mkdir(parents=True, exist_ok=True)

    def _nordic_cells():
        return list(survey_project(load_config(project_dir=str(project)))["nordic"])

    assert _nordic_cells() == ["n/a"], "precondition: NORDIC is off the board"

    at = _open(project)
    _toggle(at, _USE_NORDIC).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    assert _nordic_cells() and "n/a" not in _nordic_cells()


def _text_area(at, label):
    for ta in at.text_area:
        if ta.label == label:
            return ta
    raise AssertionError(f"no text_area labelled {label!r}")


def test_authors_saves_as_a_list_and_reaches_dataset_description(project):
    """BIDS `Authors` is an array, so the split happens once at the widget rather
    than in every reader — and the validator warns NO_AUTHORS without it."""
    import json

    from duckbrain.core.bids_metadata import dataset_extra_fields, write_dataset_description

    at = _open(project)
    _text_area(at, "Authors").set_value("Jane Doe\n\n  John Roe  \nJane Doe\n")
    _button(at, "Save project settings").click().run()
    assert not at.exception

    cfg = load_config(project_dir=str(project))
    # A list, stripped, blanks dropped, duplicates collapsed, order preserved.
    assert cfg["project"]["authors"] == ["Jane Doe", "John Roe"]

    desc_path = write_dataset_description(project, extra_fields=dataset_extra_fields(cfg))
    assert json.loads(desc_path.read_text())["Authors"] == ["Jane Doe", "John Roe"]


def test_clearing_authors_removes_the_key_rather_than_writing_an_empty_list(project):
    """`_clean_dict` drops on `v != ""`, so an empty *list* would survive it and be
    written as `authors = []` — which reads as "this study declares no authors"
    and would blank an existing Authors list in dataset_description.json."""
    from duckbrain.config import save_project_config

    save_project_config(
        str(project),
        {"project": {"authors": ["Jane Doe"]}},
        owned={"project": ("authors",)},
    )
    assert load_config(project_dir=str(project))["project"]["authors"] == ["Jane Doe"]

    at = _open(project)
    _text_area(at, "Authors").set_value("")
    _button(at, "Save project settings").click().run()
    assert not at.exception

    assert "authors" not in load_config(project_dir=str(project)).get("project", {})


def test_a_hand_written_authors_list_seeds_the_widget_readably(project):
    """`_get` stringifies, so seeding through it would show the literal
    ``['Jane Doe']`` in the box and save that string back."""
    from duckbrain.config import save_project_config

    save_project_config(
        str(project),
        {"project": {"authors": ["Jane Doe", "John Roe"]}},
        owned={"project": ("authors",)},
    )

    at = _open(project)
    assert _text_area(at, "Authors").value == "Jane Doe\nJohn Roe"


# ---- #41.1: declaring an existing BIDS dataset --------------------------------

_EXTERNAL = "This project uses an existing BIDS dataset (no DICOM conversion)"


def test_external_bids_saves_and_reads_back(project):
    at = _open(project)
    assert _toggle(at, _EXTERNAL).value is False, "a fresh project defaults to converting"

    _toggle(at, _EXTERNAL).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    from duckbrain.config import external_bids

    assert external_bids(load_config(project_dir=str(project))) is True
    assert _toggle(_open(project), _EXTERNAL).value is True


def test_external_bids_hides_the_dicom_source_picker(project):
    """A user importing BIDS has no DICOM export to point at; the subheader and
    picker asking for one are noise that says the wrong workflow applies."""
    at = _open(project)
    assert any("LCNI DICOM source" in s.value for s in at.subheader)

    _toggle(at, _EXTERNAL).set_value(True)
    at.run()
    assert not at.exception
    assert not any("LCNI DICOM source" in s.value for s in at.subheader)


def test_external_bids_keeps_a_stored_dicom_source(project):
    """Toggling external on is a statement about conversion, not a request to
    forget where the DICOMs were — the hidden field must round-trip, not be
    reconciled away by the owned-section save."""
    from duckbrain.config import _load_toml, project_config_path, save_project_config

    save_project_config(str(project), {"dcm_source": {"dir": "/somewhere/dicoms"}})

    at = _open(project)
    _toggle(at, _EXTERNAL).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert _load_toml(project_config_path(project))["dcm_source"]["dir"] == "/somewhere/dicoms"


# ---- use_external (FreeSurfer) ----
#
# Same gate shape as use_nordic one section up: the surveyor marks the
# freesurfer stage n/a and the cockpit refuses to offer it while use_external
# is off — so the flag needs a control here, or a project can never say it
# wants the external FS8 recon and the stage never appears.

_USE_EXTERNAL_FS = "fMRIPrep imports an external FreeSurfer 8 recon"


def test_use_external_fs_round_trips_on_and_off(project):
    from duckbrain.config import _load_toml, project_config_path

    at = _open(project)
    assert not at.exception
    assert _toggle(at, _USE_EXTERNAL_FS).value is False, "a fresh project defaults to off"

    _toggle(at, _USE_EXTERNAL_FS).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert load_config(project_dir=str(project))["freesurfer"]["use_external"] is True
    assert _toggle(_open(project), _USE_EXTERNAL_FS).value is True

    # Off is a statement, not an absence: it must be written, not dropped —
    # an owned section reconciles field by field, so an omitted false would
    # delete the key on save (use_nordic's test above says why at length).
    at = _open(project)
    _toggle(at, _USE_EXTERNAL_FS).set_value(False)
    _button(at, "Save project settings").click().run()
    assert not at.exception
    assert _load_toml(project_config_path(project))["freesurfer"]["use_external"] is False


def test_saving_setup_keeps_the_rest_of_the_freesurfer_section(project):
    """This page owns one key of [freesurfer]; version/install_root are machine
    facts a project may pin by hand and are not this form's to delete."""
    from duckbrain.config import _load_toml, project_config_path, save_project_config

    save_project_config(str(project), {"freesurfer": {"version": "8.1.0"}})

    at = _open(project)
    _toggle(at, _USE_EXTERNAL_FS).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    stored = _load_toml(project_config_path(project))["freesurfer"]
    assert stored["use_external"] is True
    assert stored["version"] == "8.1.0"


def test_use_external_fs_toggle_puts_the_stage_on_the_board(project):
    """The toggle's point: it reaches the surveyor, the stage stops being n/a,
    and fMRIPrep picks up the second dependency."""
    from duckbrain.core.pipeline import effective_dependencies
    from duckbrain.core.surveyor import survey_project

    (project / "sub-01" / "func").mkdir(parents=True, exist_ok=True)

    def _cells():
        return list(survey_project(load_config(project_dir=str(project)))["freesurfer"])

    assert _cells() == ["n/a"], "precondition: the stage is off the board"

    at = _open(project)
    _toggle(at, _USE_EXTERNAL_FS).set_value(True)
    _button(at, "Save project settings").click().run()
    assert not at.exception

    assert _cells() and "n/a" not in _cells()
    cfg = load_config(project_dir=str(project))
    assert effective_dependencies(cfg, "fmriprep") == ("converted", "freesurfer")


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
    assert any(ti.label == "Project name" for ti in at.text_input)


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


def test_a_container_named_as_singularity_pull_names_it_is_found(project, tmp_path):
    """Every stage resolver accepts name_version.sif; Setup's own list did not."""
    from duckbrain.config import save_project_config

    containers = tmp_path / "containers"
    containers.mkdir()
    for name, ver in (("dcm2bids", "3.2.0"), ("fmriprep", "25.2.5"), ("mriqc", "24.0.2")):
        (containers / f"{name}_{ver}.sif").write_bytes(b"")
    save_project_config(
        str(project),
        {"paths": {"containers_dir": str(containers)}, "containers": TOOL_VERSIONS},
    )
    at = _open(project)
    assert not at.exception
    assert not any("Container not found" in w.value for w in at.warning)


# ---- audit 261202 F-59 ----


def test_saving_into_a_read_only_project_says_why(project):
    at = _open(project)
    code = project / "code"
    code.chmod(0o555)
    try:
        _button(at, "Save project settings").click().run()
    finally:
        code.chmod(0o755)
    assert not at.exception
    assert any("Could not save" in e.value for e in at.error)


def test_setup_asks_for_no_mriqc_container_when_the_project_does_not_use_it(project, tmp_path):
    from duckbrain.config import save_project_config

    containers = tmp_path / "containers"
    containers.mkdir()
    settings = {"paths": {"containers_dir": str(containers)}, "containers": TOOL_VERSIONS}
    save_project_config(str(project), settings)
    assert any("`mriqc`" in w.value for w in _open(project).warning)
    save_project_config(str(project), {"mriqc": {"use_mriqc": False}})
    shown = " ".join(w.value for w in _open(project).warning)
    assert "`fmriprep`" in shown and "`mriqc`" not in shown
