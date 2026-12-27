"""The home page: the pipeline map with the clicked step's panel below it.

AppTest cannot click inside the map, so a step is selected the way a click
leaves it: ``_map_selected`` in the session. Dragging a step in or out is checked
in a real browser; what it writes goes through the same function as the
**Remove** button here.
"""

import json
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from conftest import TOOL_VERSIONS, page_path
from duckbrain.config import (
    USER_CONFIG_ENV,
    _load_toml,
    load_config,
    project_config_path,
    save_project_config,
    save_user_config,
    scaffold_project,
    unstated_settings,
)
from duckbrain.core.pipeline import PipelineError, container_command, preview_script
from duckbrain.core.recipe import claim
from duckbrain.slurm import monitor

PAGE = page_path("src/duckbrain/gui/views/0a_Pipeline.py")


@pytest.fixture(autouse=True)
def _no_cluster(monkeypatch):
    st.cache_data.clear()
    monkeypatch.setattr(monitor, "known_partitions", lambda: set())


@pytest.fixture
def project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    save_project_config(str(proj), {"project": {"name": "t"}, "containers": TOOL_VERSIONS})
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(proj))
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))
    return proj


@pytest.fixture
def images(tmp_path, project):
    """A containers folder holding every image, and a license, set on the project."""
    folder = tmp_path / "containers"
    folder.mkdir()
    for key, version in TOOL_VERSIONS.items():
        (folder / f"{key.removesuffix('_version')}-{version}.sif").touch()
    (tmp_path / "license.txt").touch()
    save_project_config(
        str(project),
        {"paths": {"containers_dir": str(folder), "fs_license": str(tmp_path / "license.txt")}},
    )
    return folder


def _open(step):
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["_map_selected"] = step
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _field(at, label):
    for kind in (at.text_input, at.selectbox, at.number_input, at.text_area, at.toggle):
        for widget in kind:
            if widget.label == label:
                return widget
    raise AssertionError(f"no field {label!r}")


def _save(at, step):
    at.button(key=f"_save_{step}").click().run()
    assert not at.exception
    return at


def _warnings(at):
    return " ".join(w.value for w in at.warning)


# ---- saving ----


def test_a_save_confirms_with_a_toast_and_reads_back(project):
    at = _open("bids")
    _field(at, "Project name").set_value("renamed").run()
    assert any("Not saved yet: Project name" in c.value for c in at.caption)
    _save(at, "bids")
    assert any("Saved" in t.value for t in at.toast)
    assert load_config(project_dir=str(project))["project"]["name"] == "renamed"
    assert _field(_open("bids"), "Project name").value == "renamed"


def test_a_save_keeps_hand_written_settings(project):
    """DB-001 through the real button: a rename once erased another stage's tuning."""
    slurm = {"account": "lab", "memory": "64G", "overrides": {"mriqc": {"time": "9:00:00"}}}
    save_project_config(str(project), {"slurm": slurm, "nordic": {"matlab_module": "m/1"}})
    at = _open("fmriprep")
    _field(at, "Memory (GB)").set_value(99)
    _save(at, "fmriprep")
    stored = _load_toml(project_config_path(project))
    assert stored["slurm"]["memory"] == "64G" and stored["nordic"] == {"matlab_module": "m/1"}
    assert stored["slurm"]["overrides"] == {
        "mriqc": {"time": "9:00:00"},
        "fmriprep": {"memory": "99G"},
    }


def test_removing_a_step_writes_off_and_keeps_its_settings(project):
    save_project_config(str(project), {"nordic": {"use_nordic": True, "matlab_module": "m/1"}})
    at = _open("nordic")
    next(b for b in at.button if b.label == "Remove NORDIC").click().run()
    assert not at.exception
    assert _load_toml(project_config_path(project))["nordic"] == {
        "use_nordic": False,
        "matlab_module": "m/1",
    }
    assert at.session_state["_map_selected"] == "fmriprep"


def test_a_read_only_project_says_why_it_could_not_save(project):
    at = _open("bids")
    _field(at, "Project name").set_value("x")
    code = project / "code"
    code.chmod(0o500)
    try:
        at.button(key="_save_bids").click().run()
    finally:
        code.chmod(0o700)
    assert not at.exception
    assert any("Could not save" in e.value for e in at.error)
    assert not any("Saved" in t.value for t in at.toast)


def test_an_output_size_that_is_not_one_is_refused(project):
    at = _open("qsiprep")
    _field(at, "Output voxel size (mm)").set_value("two")
    _save(at, "qsiprep")
    assert any("Output voxel size" in e.value for e in at.error)
    assert "qsiprep" not in _load_toml(project_config_path(project))


# ---- the dataset ----


def test_authors_are_a_list_and_clearing_them_removes_the_key(project):
    """BIDS `Authors` is an array, and an empty one would blank an existing list."""
    at = _open("bids")
    _field(at, "Authors, one per line").set_value("Doe, Jane\n\nJohn Roe\n")
    _save(at, "bids")
    assert load_config(project_dir=str(project))["project"]["authors"] == ["Doe, Jane", "John Roe"]
    at = _open("bids")
    assert _field(at, "Authors, one per line").value == "Doe, Jane\nJohn Roe"
    _field(at, "Authors, one per line").set_value("")
    _save(at, "bids")
    assert "authors" not in _load_toml(project_config_path(project))["project"]


def test_an_existing_bids_dataset_keeps_its_stored_dicom_source(project):
    save_project_config(str(project), {"dcm_source": {"dir": "/somewhere"}})
    at = _open("bids")
    _field(at, "These scans were already in BIDS (nothing to convert)").set_value(True)
    _save(at, "bids")
    stored = _load_toml(project_config_path(project))
    assert stored["project"]["external_bids"] is True
    assert stored["dcm_source"] == {"dir": "/somewhere"}
    assert "DICOM" not in _warnings(_open("ingested")), "nothing to convert, nothing to ask for"


def test_an_older_configs_dicom_source_is_shown(project):
    """Written as group and project before it was one path."""
    old = {"base_dir": "/dcm", "group": "lab", "project": "study"}
    save_project_config(str(project), {"dcm_source": old})
    assert _field(_open("ingested"), "DICOM folder").value == "/dcm/lab/study"


def test_no_dicom_folder_is_never_filled_in(project):
    """The browser's starting folder was once saved as the study's own."""
    at = _open("ingested")
    assert _field(at, "DICOM folder").value == ""
    assert "No DICOM folder chosen" in _warnings(at)
    _save(at, "ingested")
    assert "dcm_source" not in _load_toml(project_config_path(project))


def test_pickers_follow_a_project_switch(project, tmp_path):
    other = tmp_path / "other"
    scaffold_project(str(other))
    save_project_config(str(project), {"dcm_source": {"dir": "/dicom/A"}})
    save_project_config(str(other), {"dcm_source": {"dir": "/dicom/B"}})
    at = _open("ingested")
    assert _field(at, "DICOM folder").value == "/dicom/A"
    at.session_state["project_dir"] = str(other)
    at.run()
    assert _field(at, "DICOM folder").value == "/dicom/B"


# ---- what needs attention ----


def test_a_partition_this_cluster_lacks_is_named(project, monkeypatch):
    save_project_config(str(project), {"slurm": {"partition": "medium"}})
    monkeypatch.setattr(monitor, "known_partitions", lambda: {"compute", "computelong"})
    assert "`medium` is not a partition" in _warnings(_open("shared"))
    # Off-cluster nothing can be asked, which is no reason to accuse anyone.
    monkeypatch.setattr(monitor, "known_partitions", lambda: set())
    st.cache_data.clear()
    assert "not a partition" not in _warnings(_open("shared"))


def test_no_containers_folder_is_suggested_or_saved(project):
    """~/containers was, and one save made it everybody's."""
    at = _open("shared")
    assert "No containers folder is set" in _warnings(at)
    assert _field(at, "Containers folder").value == ""
    _save(at, "shared")
    assert "paths" not in _load_toml(project_config_path(project))


def test_a_shared_file_in_a_home_folder_is_flagged(project, images, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert "in your home directory" in _warnings(_open("shared"))


def test_a_missing_image_is_flagged_on_the_step_that_needs_it(project, images):
    assert "not in the containers folder" not in _warnings(_open("mriqc"))
    (images / f"mriqc-{TOOL_VERSIONS['mriqc_version']}.sif").unlink()
    assert "not in the containers folder" in _warnings(_open("mriqc"))
    assert "not in the containers folder" not in _warnings(_open("fmriprep"))
    save_project_config(str(project), {"mriqc": {"use_mriqc": False}})
    assert "not in the containers folder" not in _warnings(_open("mriqc"))


def test_an_image_named_as_singularity_pull_names_it_is_found(project, images):
    version = TOOL_VERSIONS["fmriprep_version"]
    (images / f"fmriprep-{version}.sif").rename(images / f"fmriprep_{version}.sif")
    at = _open("fmriprep")
    assert "not in the containers folder" not in _warnings(at)
    assert any(c.value.endswith(f"fmriprep_{version}.sif") for c in at.code)


# ---- settings from elsewhere ----


def test_settings_the_project_does_not_state_are_offered_and_can_be_written(project):
    save_user_config({"containers": {"fmriprep_version": "24.1.1", "mriqc_version": "23.1.0"}})
    save_project_config(str(project), {"containers": {"mriqc_version": "24.0.2"}})
    at = _open("fmriprep")
    offer = next(w.value for w in at.warning if "does not state these settings" in w.value)
    assert "`containers.fmriprep_version` = `24.1.1` (from your own config)" in offer
    assert "`containers.dcm2bids_version` = `3.2.0` (duckbrain default)" in offer
    assert "mriqc_version" not in offer
    # Offered is not in force: the field shows what a job would use, which is nothing.
    assert not _field(at, "Version").value

    at.button(key="write_unstated").click().run()
    assert not at.exception
    assert unstated_settings(project) == {}
    # What was written is what the page now holds, so the next save keeps it.
    assert _field(at, "Version").value == "24.1.1"
    _save(at, "fmriprep")
    assert load_config(project_dir=str(project))["containers"]["fmriprep_version"] == "24.1.1"


def test_my_email_is_mine_and_the_rest_of_my_config_survives(project, tmp_path):
    save_user_config({"slurm": {"mail_type": "END"}, "recent": {"projects": ["/x"]}})
    at = _open("shared")
    _field(at, "Email me about my jobs").set_value("a@b.c")
    at.button(key="_save_email").click().run()
    assert not at.exception
    mine = _load_toml(tmp_path / "user_config.toml")
    assert mine["slurm"] == {"mail_type": "END", "email": "a@b.c"}
    assert "/x" in mine["recent"]["projects"]
    assert "email" not in _load_toml(project_config_path(project)).get("slurm", {})


def test_settings_of_mine_no_longer_read_are_named(project):
    save_user_config({"slurm": {"email": "a@b.c", "account": "lab"}})
    (said,) = [c.value for c in _open("shared").caption if "no longer reads" in c.value]
    assert "`slurm.account`" in said and "email" not in said


# ---- how far along ----


def _bold(project, sub):
    func = project / f"sub-{sub}/func"
    func.mkdir(parents=True)
    (func / f"sub-{sub}_task-rest_bold.nii.gz").touch()


def test_progress_counts_finished_units_not_folders(project):
    """An MRIQC folder with nothing in it is a subject started, not one done."""
    for sub in ("01", "02", "03"):
        _bold(project, sub)
    done = project / "derivatives/mriqc/sub-01/func"
    done.mkdir(parents=True)
    (done / "sub-01_task-rest_bold.json").write_text(json.dumps({"fd_mean": 0.1}))
    (project / "derivatives/mriqc/sub-02").mkdir()
    at = _open("mriqc")
    n = at.session_state["_map_counted"]["tallies"]["mriqc"]
    assert (n.done, n.missing, n.partial, n.total) == (1, 2, 1, 3)


# ---- the command ----


def test_the_command_shown_is_the_command_exported(project, images):
    """Shown from the same builder and template as the script a launch submits."""
    from duckbrain.core.pipeline import advance_one

    _bold(project, "01")
    save_project_config(str(project), {"fmriprep": {"extra_flags": "--dummy-scans 2"}})
    config = load_config(project_dir=str(project))
    before = sorted(project.rglob("*"))
    shown = preview_script(config, "mriqc", "01")
    assert sorted(project.rglob("*")) == before, "looking at a command writes nothing"
    assert shown == Path(advance_one(config, "mriqc", "01", export_only=True)).read_text()

    command = container_command(preview_script(config, "fmriprep", "01"))
    assert command.startswith("singularity run") and "--dummy-scans 2" in command
    assert command.endswith("--skip-bids-validation --notrack")


def test_a_sessions_filter_file_is_named_where_a_launch_puts_it(project, images):
    func = project / "sub-01/ses-02/func"
    func.mkdir(parents=True)
    (func / "sub-01_ses-02_task-rest_bold.nii.gz").touch()
    script = preview_script(load_config(project_dir=str(project)), "fmriprep", "01", "02")
    assert f"{project}/code/logs/bids_filter_01_02.json" in script
    assert "duckbrain-preview-" not in script
    assert not list((project / "code/logs").glob("*.json"))


def test_a_command_that_would_be_refused_says_why(project, images):
    _bold(project, "01")
    config = load_config(project_dir=str(project))
    config["holds"] = {"sub-01": "waiting"}
    with pytest.raises(PipelineError, match="waiting"):
        preview_script(config, "mriqc", "01")
    with pytest.raises(PipelineError, match="no command"):
        preview_script(config, "converted", "01")


def test_the_panel_shows_the_command_for_a_chosen_subject(project, images):
    _bold(project, "01")
    at = _open("mriqc")
    at.toggle(key="_map_command_mriqc").set_value(True).run()
    assert not at.exception
    assert any(c.value.startswith("singularity run") for c in at.code)


def test_a_folder_that_is_no_project_yet_points_at_setup(tmp_path, monkeypatch):
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user.toml"))
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(tmp_path / "new"))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("No project is open yet" in i.value for i in at.info)


# ---- fMRIPrep in two passes ----


def test_aligning_sessions_together_is_a_switch_on_fmriprep(project, images):
    for ses in ("01", "02"):
        func = project / f"sub-01/ses-{ses}/func"
        func.mkdir(parents=True)
        (func / f"sub-01_ses-{ses}_task-rest_bold.nii.gz").touch()
    at = _open("fmriprep")
    assert [w.label for w in at.number_input] == ["CPUs", "Memory (GB)"]
    _field(at, "Align all of a subject's sessions together").set_value(True)
    _save(at, "fmriprep")
    assert _load_toml(project_config_path(project))["fmriprep"] == {"subject_fit": True}

    at = _open("fmriprep")
    said = " ".join(m.value for m in at.markdown)
    assert (
        "First pass, one job per subject" in said and "**First pass** · 1 subject: 0 done" in said
    )
    memory = [w for w in at.number_input if w.label == "Memory (GB)"]
    memory[0].set_value(200)
    _save(at, "fmriprep")
    overrides = _load_toml(project_config_path(project))["slurm"]["overrides"]
    assert overrides == {"fmriprep_fit": {"memory": "200G"}}, "the first row is the first pass"


def test_the_first_pass_is_offered_once_per_subject(project, images):
    for ses in ("01", "02"):
        (project / f"sub-01/ses-{ses}/func").mkdir(parents=True)
    save_project_config(str(project), {"fmriprep": {"subject_fit": True}})
    at = _open("fmriprep")
    at.toggle(key="_map_command_fmriprep").set_value(True).run()
    assert not at.exception
    assert at.selectbox(key="_map_unit_fmriprep_fit").options == ["sub-01"]
    at.radio(key="_map_pass").set_value("fmriprep").run()
    assert at.selectbox(key="_map_unit_fmriprep").options == ["sub-01 ses-01", "sub-01 ses-02"]


def test_an_fmriprep_too_old_for_it_is_flagged(project, images):
    save_project_config(
        str(project),
        {"fmriprep": {"subject_fit": True}, "containers": {"fmriprep_version": "25.2.5"}},
    )
    assert "needs fMRIPrep 26 or later" in _warnings(_open("fmriprep"))
    save_project_config(str(project), {"fmriprep": {"subject_fit": False}})
    assert "needs fMRIPrep 26 or later" not in _warnings(_open("fmriprep"))


def test_a_dataset_without_sessions_has_none_to_align(project, images):
    save_project_config(str(project), {"fmriprep": {"subject_fit": True}})
    _bold(project, "01")
    assert "no session folders" in _warnings(_open("fmriprep"))


# ---- a change at odds with results that exist ----


def _with_results(project):
    """One subject finished under the project's own settings."""
    for tree in ("fmriprep", "mriqc"):
        claim(load_config(project_dir=str(project)), tree, None, list)
        (project / f"derivatives/{tree}/sub-01").mkdir()


def _version(at):
    return _field(at, "Version").value


def test_changing_a_version_with_results_asks_and_can_be_dropped(project, images):
    (images / "fmriprep-99.0.0.sif").touch()
    _with_results(project)
    at = _open("fmriprep")
    was = _version(at)
    _field(at, "Version").set_value("99.0.0")
    _save(at, "fmriprep")
    said = " ".join(m.value for m in at.markdown)
    assert "holds results for 1 subject." in said and "would be 99.0.0" in said
    stored = _load_toml(project_config_path(project))["containers"]["fmriprep_version"]
    assert stored == was, "nothing is saved until it is answered"

    at.button(key="_keep").click().run()
    assert not at.exception
    assert _version(at) == was, "the box is back to what is in force"
    assert not any("Not saved yet" in c.value for c in at.caption)
    assert (project / "derivatives/fmriprep/sub-01").is_dir()


def test_saving_it_starts_a_new_folder(project, images):
    (images / "fmriprep-99.0.0.sif").touch()
    _with_results(project)
    at = _open("fmriprep")
    was = _version(at)
    _field(at, "Version").set_value("99.0.0")
    _save(at, "fmriprep")
    at.button(key="_start_new").click().run()
    assert not at.exception
    assert _version(at) == "99.0.0"
    assert any(f"old results are in fmriprep_{was}/" in t.value for t in at.toast)
    assert (project / f"derivatives/fmriprep_{was}/sub-01").is_dir()
    assert not (project / "derivatives/fmriprep").exists()
    assert (project / "derivatives/mriqc/sub-01").is_dir(), "not its folder"
    assert "another way" not in _warnings(at)


def test_a_change_that_leaves_results_comparable_does_not_ask(project, images):
    _with_results(project)
    at = _open("fmriprep")
    _field(at, "Memory (GB)").set_value(99)
    _field(at, "Output spaces").set_value("T1w fsnative fsaverage5")
    _save(at, "fmriprep")
    assert "_map_pending" not in at.session_state
    assert any("`fsaverage5` was added" in i.value for i in at.info)


def test_a_mismatch_made_in_the_file_is_marked_and_can_be_fixed_either_way(project, images):
    (images / "fmriprep-99.0.0.sif").touch()
    _with_results(project)
    was = load_config(project_dir=str(project))["containers"]["fmriprep_version"]
    save_project_config(str(project), {"containers": {"fmriprep_version": "99.0.0"}})
    at = _open("fmriprep")
    assert any("don't match the results" in m.value for m in at.markdown)
    _field(at, "Version").set_value(was)
    _save(at, "fmriprep")
    assert "_map_pending" not in at.session_state, "putting it back needs no question"
    assert not any("don't match the results" in m.value for m in at.markdown)

    save_project_config(str(project), {"containers": {"fmriprep_version": "99.0.0"}})
    _open("fmriprep").button(key="_start_new").click().run()
    assert (project / f"derivatives/fmriprep_{was}/sub-01").is_dir()


# ---- surfaces from processed T1w images ----


def test_processed_t1ws_say_who_still_waits_for_them(project, images):
    for sub in ("01", "02"):
        anat = project / f"sub-{sub}/anat"
        anat.mkdir(parents=True)
        (anat / f"sub-{sub}_T1w.nii.gz").write_text("x")
    copy = project / "derivatives/denoised/sub-01/anat/sub-01_desc-clean_T1w.nii.gz"
    copy.parent.mkdir(parents=True)
    copy.write_text("x")
    save_project_config(str(project), {"freesurfer": {"use_external": True, "t1w_dir": "denoised"}})
    at = _open("t1w")
    said = " ".join(m.value for m in at.markdown)
    assert "2 subjects: 1 done, 1 missing" in said
    assert any("can't run yet for sub-02." in c.value for c in at.caption)
    assert not [b for b in at.button if b.label.startswith("Run")], "duckbrain doesn't make them"
    assert _field(_open("freesurfer"), "Use processed T1w images from").value == "denoised"


def test_the_fastsurfer_version_is_asked_for_when_it_is_used(project, images):
    save_project_config(str(project), {"freesurfer": {"use_external": True}})
    assert "FastSurfer version" not in {t.label for t in _open("freesurfer").text_input}
    save_project_config(
        str(project), {"freesurfer": {"use_external": True, "seg_prior": "fastsurfer"}}
    )
    at = _open("freesurfer")
    assert "No FastSurfer version chosen" in _warnings(at)
    _field(at, "FastSurfer version").set_value("2.6.0").run()
    _save(at, "freesurfer")
    assert "`fastsurfer-cpu-v2.6.0.sif` is not in the containers folder" in _warnings(at)
    (images / "fastsurfer-cpu-v2.6.0.sif").touch()
    assert "FastSurfer" not in _warnings(_open("freesurfer"))


def test_yado_says_what_it_runs_and_is_what_freesurfer_reads(project, images):
    on = {"freesurfer": {"use_external": True}, "yado": {"use_yado": True}}
    save_project_config(str(project), on)
    at = _open("yado")
    assert "YADO is not installed" in _warnings(at)
    said = " ".join(m.value for m in at.markdown)
    assert "github.com/Deep-MI/YADO" in said and "docs/yado.md" in said
    _field(at, "GPU type").set_value("other").run()
    _save(at, "yado")
    assert load_config(project_dir=str(project))["yado"]["gpu"] == "other"
    labels = {t.label for t in _open("freesurfer").text_input}
    assert "Use processed T1w images from" not in labels


# ---- a step of the project's own ----


def _own_step(project, **more):
    (project / "code/s.sh").write_text("#!/bin/bash\n#SBATCH --mem=9G\n")
    step = {
        "label": "Our step",
        "about": "What it does.",
        "script": "code/s.sh",
        "outputs": "ours/sub-{subject}/x",
        "unversioned": "a test",
        **more,
    }
    save_project_config(str(project), {"steps": {"ours": step}})


def test_an_own_step_has_a_panel_like_any_other(project, images):
    (project / "sub-01/anat").mkdir(parents=True)
    (project / "sub-01/anat/sub-01_T1w.nii.gz").write_text("x")
    save_project_config(str(project), {"project": {"external_bids": True}})
    _own_step(project)
    at = _open("ours")
    assert "Our step" in {s.value for s in at.subheader}
    said = " ".join(m.value for m in at.markdown)
    assert "What it does." in said and "no version: a test" in said
    assert any("mem 9G" in c.value for c in at.caption)
    assert at.button(key="_run_ours").label == "Run jobs"
    at.toggle(key="_map_command_ours").set_value(True).run()
    assert not at.exception
    assert any("#SBATCH --job-name=ours_01" in c.value for c in at.code)


def test_what_stops_an_own_step_is_said_on_it(project, images):
    _own_step(project, script="code/gone.sh")
    assert "gone.sh does not exist" in _warnings(_open("ours"))


def test_a_mistake_in_the_steps_is_said_whatever_is_open(project, images):
    _own_step(project, unit="run")
    at = _open("ours")
    assert "nothing can be launched" in at.error[0].value and "unit must be" in at.error[0].value
