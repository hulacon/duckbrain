"""One results folder holds results made one way (``core/recipe.py``)."""

import json
import os
import time

import pytest

from conftest import TOOL_VERSIONS
from duckbrain.config import load_config, save_project_config, scaffold_project
from duckbrain.core import pipeline
from duckbrain.core.consistency import check_consistency
from duckbrain.core.pipeline import (
    PipelineError,
    advance_one,
    launch_block,
    preview_script,
    read_submissions,
    record_submission,
    run_provenance,
    start_new_folder,
)
from duckbrain.core.recipe import RECIPE_FILE, RecipeError, claim, conflict, recipe, recorded
from duckbrain.core.surveyor import survey_project
from duckbrain.slurm.monitor import JobInfo

NEWER = {**TOOL_VERSIONS, "fmriprep_version": "99.0.0"}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKBRAIN_USER_CONFIG", str(tmp_path / "none.toml"))
    proj, images = tmp_path / "proj", tmp_path / "images"
    scaffold_project(proj)
    images.mkdir()
    for versions in (TOOL_VERSIONS, NEWER):
        for key, version in versions.items():
            (images / f"{key.removesuffix('_version')}-{version}.sif").touch()
    (tmp_path / "license.txt").touch()
    for sub in ("01", "02"):
        func = proj / f"sub-{sub}/func"
        func.mkdir(parents=True)
        (func / f"sub-{sub}_task-rest_bold.nii.gz").touch()
    paths = {"containers_dir": str(images), "fs_license": str(tmp_path / "license.txt")}
    save_project_config(proj, {"containers": TOOL_VERSIONS, "paths": paths})
    monkeypatch.setattr(pipeline, "list_jobs", lambda **k: [])
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: None)
    monkeypatch.setattr(pipeline, "_fsaverage_preflight", lambda *a: None)
    monkeypatch.setattr(pipeline, "submit_job", lambda *a, **k: "1")
    return proj


def _config(project, **sections):
    if sections:
        save_project_config(project, sections)
    return load_config(project_dir=project)


def _finish(project, sub, tree="fmriprep"):
    out = project / f"derivatives/{tree}/sub-{sub}/func"
    out.mkdir(parents=True)
    (out / "result.nii.gz").touch()


def _recon(project, sub, version):
    scripts = project / f"derivatives/fmriprep/sourcedata/freesurfer/sub-{sub}/scripts"
    scripts.mkdir(parents=True)
    (scripts / "build-stamp.txt").write_text(f"freesurfer-linux-ubuntu22_x86_64-{version}-2024\n")


# ---- the rule ----


def test_a_launch_with_another_version_is_refused_everywhere(project):
    advance_one(_config(project), "fmriprep", "01")
    _finish(project, "01")
    config = _config(project, containers=NEWER)
    with pytest.raises(PipelineError, match=r"version was 25\.2\.5 and is now 99\.0\.0") as exc:
        advance_one(config, "fmriprep", "02")
    assert "new folder" in str(exc.value)
    with pytest.raises(PipelineError, match="made another way"):
        advance_one(config, "fmriprep", "02", export_only=True)
    with pytest.raises(PipelineError, match="made another way"):
        preview_script(config, "fmriprep", "02")
    assert launch_block(config, "fmriprep", "02", "").kind == "recipe"
    assert launch_block(config, "mriqc", "02", "") is None, "another tool's folder"
    assert advance_one(_config(project, containers=TOOL_VERSIONS), "fmriprep", "02")


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"nordic": {"use_nordic": True}}, "input"),
        ({"freesurfer": {"use_external": True, "version": "8.2.0"}}, "brain surfaces"),
        ({"fmriprep": {"subject_fit": True}}, "alignment"),
        ({"fmriprep": {"extra_flags": "--dummy-scans 2"}}, "extra arguments"),
        ({"anat": {"t1w_rec": "norm"}}, "T1w"),
    ],
)
def test_what_changes_the_numbers_is_part_of_the_recipe(project, changed, said):
    claim(_config(project), "fmriprep", None, list)
    _finish(project, "01")
    assert said in conflict(_config(project, **changed), "fmriprep").message()


@pytest.mark.parametrize(
    "changed",
    [
        {"slurm": {"overrides": {"fmriprep": {"memory": "99G", "cpus": "2"}}}},
        {"fmriprep": {"output_spaces": ["T1w"]}},
        {"fmriprep": {"extra_flags": "--omp-nthreads 2 --stop-on-first-crash -vv"}},
    ],
)
def test_what_does_not_change_them_is_not(project, changed):
    claim(_config(project), "fmriprep", None, list)
    _finish(project, "01")
    assert conflict(_config(project, **changed), "fmriprep") is None


def test_arguments_are_compared_by_what_they_say_not_their_order(project):
    def said(flags):
        return recipe(_config(project), "fmriprep", {"extra_flags": flags})["arguments"]

    assert said("--dummy-scans 2 --ignore slicetiming") == said(
        "--ignore slicetiming --dummy-scans 2"
    )
    assert said("--dummy-scans 2") != said("--dummy-scans 3")


def test_one_launchs_own_arguments_count(project):
    claim(_config(project), "fmriprep", None, list)
    _finish(project, "01")
    with pytest.raises(PipelineError, match="extra arguments"):
        advance_one(_config(project), "fmriprep", "02", extra_flags="--dummy-scans 2")


def test_a_recon_from_another_freesurfer_is_refused_before_its_hours_are_spent(project):
    claim(_config(project), "fmriprep", None, list)
    _finish(project, "01")
    config = _config(project, freesurfer={"use_external": True, "version": "8.2.0"})
    assert conflict(config, "freesurfer")
    assert conflict(_config(project, containers=NEWER), "freesurfer").changed.keys() == {
        "surfaces"
    }, "fMRIPrep's version is not a recon's concern"


# ---- a folder nothing has been written into yet ----


def test_a_folder_with_no_results_takes_the_new_recipe(project):
    claim(_config(project), "fmriprep", None, list)
    config = _config(project, containers=NEWER)
    assert conflict(config, "fmriprep") is None
    claim(config, "fmriprep", None, list)
    assert recorded(config, "fmriprep").recipe["version"] == "99.0.0"


def test_a_job_still_waiting_has_spoken_for_an_empty_folder(project):
    claim(_config(project), "fmriprep", None, list)
    with pytest.raises(RecipeError, match="fmriprep_01 will write"):
        claim(_config(project, containers=NEWER), "fmriprep", None, lambda: ["fmriprep_01"])


# ---- a folder from before recipes were recorded ----


def test_an_unrecorded_folder_is_judged_by_the_runs_that_wrote_it(project):
    old = _config(project)
    record_submission(old, "fmriprep", "01", "", "1", **run_provenance(old, "fmriprep"))
    _finish(project, "01")
    new = _config(project, containers=NEWER)
    assert conflict(new, "fmriprep").changed == {"version": ("25.2.5", "99.0.0")}
    # Logged and cancelled: it wrote nothing, so it says nothing about the folder.
    past = time.time() - 3600
    for folder in (project / "derivatives/fmriprep/sub-01").rglob("*"):
        os.utime(folder, (past, past))
    os.utime(project / "derivatives/fmriprep/sub-01", (past, past))
    record_submission(new, "fmriprep", "01", "", "2", **run_provenance(new, "fmriprep"))
    assert recorded(new, "fmriprep").recipe.get("version") != "99.0.0"


def test_a_folder_already_mixed_takes_nothing_more(project):
    for sub, versions in (("01", TOOL_VERSIONS), ("02", NEWER)):
        config = _config(project, containers=versions)
        record_submission(config, "fmriprep", sub, "", sub, **run_provenance(config, "fmriprep"))
        _finish(project, sub)
    for versions in (TOOL_VERSIONS, NEWER):
        found = conflict(_config(project, containers=versions), "fmriprep")
        assert found.mixed == {"version": ("25.2.5", "99.0.0")}
        assert "Set it back" not in found.message()


def test_what_cannot_be_read_is_not_held_against_a_folder(project):
    _finish(project, "01")
    config = _config(project)
    assert conflict(config, "fmriprep") is None
    advance_one(config, "fmriprep", "02")
    stamp = json.loads((project / "derivatives/fmriprep" / RECIPE_FILE).read_text())
    assert stamp["adopted"] is True and stamp["recipe"]["version"] == "25.2.5"
    assert conflict(_config(project, containers=NEWER), "fmriprep")


def test_subjects_given_freesurfer_8_partway_are_named(project):
    for sub, version in (("01", "7.3.2"), ("02", "8.2.0")):
        _finish(project, sub)
        _recon(project, sub, version)
    (issue,) = [i for i in check_consistency(_config(project)) if i.check == "mixed-surfaces"]
    assert "FreeSurfer 8.2.0: 02" in issue.message and "fMRIPrep's own: 01" in issue.message


# ---- a new folder ----


def test_a_new_folder_keeps_the_old_one_and_opens_the_way(project):
    old = _config(project)
    advance_one(old, "fmriprep", "01")
    _finish(project, "01")
    new = _config(project, containers=NEWER)
    aside = start_new_folder(new, "fmriprep")
    assert aside.name == "fmriprep_25.2.5"
    assert (aside / "sub-01/func/result.nii.gz").exists() and (aside / RECIPE_FILE).exists()
    # The log still lists the old run; it is not about the new folder.
    advance_one(new, "fmriprep", "01")
    assert len(read_submissions(new)) == 2
    _finish(project, "01")
    assert recorded(new, "fmriprep").recipe["version"] == "99.0.0"
    assert conflict(new, "fmriprep") is None
    assert "fmriprep_25.2.5" in survey_project(new).columns

    assert start_new_folder(_config(project, containers=TOOL_VERSIONS), "fmriprep").name == (
        "fmriprep_99.0.0"
    )


def test_a_name_already_taken_is_not_overwritten(project):
    (project / "derivatives/fmriprep_25.2.5").mkdir(parents=True)
    claim(_config(project), "fmriprep", None, list)
    assert start_new_folder(_config(project), "fmriprep").name == "fmriprep_25.2.5_2"


def test_a_folder_a_job_is_writing_into_does_not_move(project, monkeypatch):
    config = _config(project)
    claim(config, "fmriprep", None, list)
    job = JobInfo("7", "fmriprep_01", "RUNNING", "compute", "1:00", "2:00", "n1", "")
    monkeypatch.setattr(pipeline, "list_jobs", lambda **k: [job])
    with pytest.raises(PipelineError, match="fmriprep_01"):
        start_new_folder(config, "fmriprep")
    assert (project / "derivatives/fmriprep").is_dir()
    claim(config, "mriqc", None, list)
    start_new_folder(config, "mriqc")  # not its job


def test_a_silent_slurm_is_not_an_idle_one(project, monkeypatch):
    from duckbrain.slurm import monitor

    claim(_config(project), "fmriprep", None, list)
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/squeue")
    monkeypatch.setattr(monitor, "known_partitions", lambda: set())
    with pytest.raises(PipelineError, match="did not answer"):
        start_new_folder(_config(project), "fmriprep")
