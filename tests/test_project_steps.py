"""Steps a project adds itself: read strictly, launched like any other, and recorded.

The rendered job is run with bash here, so what is tested is what a node would do.
"""

import hashlib
import json
import os
import subprocess

import pytest

from duckbrain.core.holds import HoldsError
from duckbrain.core.pipeline import (
    PipelineError,
    advance_one,
    effective_dependencies,
    launch_block,
    preview_script,
    project_holds,
    read_submissions,
    stage_ready,
    survey_live,
)
from duckbrain.core.project_steps import StepError, coverage, fill, parse_steps, recipe
from duckbrain.core.recipe import claim, conflict
from duckbrain.core.surveyor import Status, stage_columns, survey_project, unit_status

SCRIPT = """#!/bin/bash
#SBATCH --job-name=mine --time=00:20:00
#SBATCH -p gpu
#SBATCH --gres gpu:1
#SBATCH --mem=16G
#SBATCH --output=/elsewhere/%j.out

#SBATCH --time=99:00:00
set -e
source "$(dirname "$0")/helper.sh"
for t1 in "$BIDS/sub-$SUBJECT"/ses-*/anat/*_T1w.nii.gz; do
    ses=$(basename "$(dirname "$(dirname "$t1")")")
    out="$BIDS/derivatives/clean/sub-$SUBJECT/$ses/anat"
    mkdir -p "$out"
    echo "$WORD $1" > "$out/$(basename "${t1%_T1w*}")_desc-clean_T1w.nii.gz"
done
"""


def _git(repo, *args):
    who = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True)
    return done.stdout.decode().strip()


def _commit(repo):
    if not (repo / ".git").exists():
        _git(repo, "init", "-q")
        _git(repo, "remote", "add", "origin", "https://key:secret@github.com/lab/code.git")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    return _git(repo, "rev-parse", "HEAD")


def _touch(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def config(tmp_path):
    """Two subjects with two sessions, and a step that cleans each T1w for FreeSurfer."""
    bids = tmp_path / "study"
    for sub in ("01", "02"):
        for ses in ("1", "2"):
            _touch(bids / f"sub-{sub}/ses-{ses}/anat/sub-{sub}_ses-{ses}_T1w.nii.gz")
    code = bids / "code/lab"
    _touch(code / "clean.sbatch", SCRIPT)
    _touch(code / "helper.sh", "WORD=cleaned\n")
    _commit(code)
    tool = tmp_path / "tool"
    _touch(tool / "tool.py")
    commit = _commit(tool)
    _touch(tmp_path / "model.pth", "weights")
    return {
        "project": {"external_bids": True},
        "slurm": {"account": "lab", "partition": "compute", "email": ""},
        "paths": {
            "bids_dir": str(bids),
            "sourcedata_dir": str(bids / "sourcedata"),
            "derivatives_dir": str(bids / "derivatives"),
            "log_dir": str(bids / "code/logs"),
            "work_dir": str(tmp_path / "work"),
        },
        "freesurfer": {"use_external": True, "t1w_dir": "clean"},
        "steps": {
            "clean": {
                "label": "Clean T1w",
                "script": "code/lab/clean.sbatch",
                "helpers": ["code/lab/helper.sh"],
                "unit": "subject",
                "before": "freesurfer",
                "inputs": "sub-{subject}/**/anat/*_T1w.nii.gz",
                "outputs": "clean/sub-{subject}/**/anat/*_desc-clean_T1w.nii.gz",
                "args": ["for-{subject}"],
                "env": {"BIDS": str(bids)},
                "uses": {
                    "tool": {
                        "repo": "https://github.com/lab/code",
                        "commit": commit[:10],
                        "path": str(tool),
                    },
                    "model": {
                        "path": str(tmp_path / "model.pth"),
                        "sha256": hashlib.sha256(b"weights").hexdigest(),
                        "doi": "10.5281/zenodo.0",
                    },
                },
            }
        },
    }


def _changed(config, **step):
    return {**config, "steps": {"clean": {**config["steps"]["clean"], **step}}}


def _run(script, **env):
    """The job as a node would run it, without the login shell's own ``module``."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in ("BASH_ENV", "ENV") and not k.startswith("BASH_FUNC_")
    }
    return subprocess.run(
        ["bash", "-c", script],
        env={**clean, "SLURM_JOB_ID": "77", **env},
        capture_output=True,
        text=True,
    )


# ---- reading the section ----


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"scirpt": "x"}, "sets scirpt"),
        ({"script": ""}, "needs script"),
        ({"unit": "run"}, "must be"),
        ({"before": "fmriprp"}, "names fmriprp"),
        ({"after": ["clean"]}, "names clean"),
        ({"outputs": "clean/all.nii.gz"}, "must contain {subject}"),
        ({"outputs": "sub-{subject}/anat/*_T1w.nii.gz"}, "one folder in derivatives"),
        ({"outputs": "../sub-{subject}/x"}, "inside the project"),
        ({"outputs": "fmriprep/sub-{subject}/x"}, "another step's results folder"),
        ({"outputs": "clean/sub-{subject}/ses-{session}/x"}, "knows only {subject}"),
        ({"uses": {"m": {"path": "/m"}}}, "one exact version"),
        ({"uses": {"m": {"path": "/m", "repo": "r", "commit": "main"}}}, "can move"),
        ({"uses": {"m": {"path": "/m", "sha256": "ab" * 32}}}, "doi or url"),
        ({"uses": {"m": {"path": "m", "sha256": "ab" * 32, "url": "u"}}}, "full path"),
        ({"uses": {"m": {"module": "fsl"}}}, "must name a version"),
        ({"uses": {"m": {"module": "fsl/6", "unversioned": "why"}}}, "one exact version"),
        ({"slurm": {"time": "1\n#SBATCH --x"}}, "one line"),
    ],
)
def test_a_mistake_is_named_and_blocks_every_launch(config, change, said):
    wrong = _changed(config, **change)
    with pytest.raises(StepError, match=said):
        parse_steps(wrong)
    block = launch_block(wrong, "mriqc", "01", "1")
    assert block.kind == "steps" and said in block.reason
    assert not survey_project(wrong).empty, "the board still draws"


@pytest.mark.parametrize("name", ["fmriprep", "t1w", "Clean", "my_step", "x"])
def test_a_name_that_is_taken_or_odd_is_refused(config, name):
    with pytest.raises(StepError):
        parse_steps({**config, "steps": {name: config["steps"]["clean"]}})


def test_a_project_without_steps_is_as_before(config):
    del config["steps"]
    assert parse_steps(config) == []
    assert effective_dependencies(config, "freesurfer") == ("converted",)
    assert "clean" not in stage_columns(config)


def test_the_unit_is_filled_in_with_and_without_sessions():
    pattern = "x/sub-{subject}/ses-{session}/func/sub-{subject}_ses-{session}_bold.nii.gz"
    assert fill(pattern, "01", "2") == "x/sub-01/ses-2/func/sub-01_ses-2_bold.nii.gz"
    assert "ses" not in fill(pattern, "01", "")
    assert (fill("a/sub-{subject}/ses-{session}/x", "01", "")).replace("//", "/") == "a/sub-01/x"


# ---- where it sits ----


def test_what_waits_for_it_waits(config):
    assert effective_dependencies(config, "freesurfer") == ("converted", "clean")
    row = survey_project(config).iloc[0]
    assert (row["clean"], stage_ready(row, "clean", config)) == ("missing", True)
    assert not stage_ready(row, "freesurfer", config)
    assert launch_block(config, "freesurfer", "01", "").kind == "waiting"
    with pytest.raises(PipelineError, match="Clean T1w is not finished for sub-01"):
        advance_one(config, "freesurfer", "01")


def test_before_fmriprep_is_before_both_of_its_passes(config):
    first = _changed(config, before="fmriprep")
    first["fmriprep"] = {"subject_fit": True}
    assert "clean" in effective_dependencies(first, "fmriprep_fit")
    assert "clean" in effective_dependencies(first, "fmriprep")


def test_a_subject_step_waits_for_every_session_but_not_a_held_one(config):
    out = config["paths"]["derivatives_dir"]
    config["steps"] = {
        "one": {"script": "s", "outputs": "one/sub-{subject}/ses-{session}/x"},
        "all": {"script": "s", "after": "one", "unit": "subject", "outputs": "all/sub-{subject}/x"},
    }
    from pathlib import Path

    _touch(Path(out) / "one/sub-01/ses-1/x")
    block = launch_block(config, "all", "01", "")
    assert block.kind == "waiting" and "sub-01 ses-2" in block.reason
    config["holds"] = {"sub-01/ses-2": "aborted"}
    assert launch_block(config, "all", "01", "") is None


def test_a_session_that_never_had_a_scan_keeps_nobody_waiting(config, tmp_path):
    """Here from DICOMs, so what was scanned and not converted yet does."""
    config["project"] = {}
    raw = tmp_path / "study/sourcedata/sub-01"
    for ses in ("1", "2"):
        _touch(raw / f"ses-{ses}/dicom/1.dcm")
        _touch(tmp_path / f"study/sub-01/ses-{ses}/func/sub-01_ses-{ses}_task-a_bold.nii.gz")
    _touch(raw / "ses-3/behavioral/answers.csv")
    _touch(tmp_path / "study/sub-01/ses-3/beh/sub-01_ses-3_task-recall_beh.tsv")
    assert launch_block(config, "clean", "01", "") is None
    _touch(raw / "ses-4/dicom/1.dcm")
    assert "ses-4" in launch_block(config, "clean", "01", "").reason


def test_a_hold_can_name_it(config):
    config["holds"] = {"sub-02": {"stages": ["clean"], "reason": "not yet"}}
    assert launch_block(config, "clean", "02", "").kind == "held"
    assert launch_block(config, "clean", "01", "") is None
    block = launch_block(config, "freesurfer", "02", "")
    assert block.kind == "waiting", "holding the step does not let the next one past it"
    config["holds"] = {"sub-02": {"stages": ["claen"], "reason": "not yet"}}
    with pytest.raises(HoldsError):
        project_holds(config)


# ---- how far along ----


def test_it_is_done_when_every_scan_has_its_output(config, tmp_path):
    step = parse_steps(config)[0]
    out = tmp_path / "study/derivatives/clean/sub-01"
    _touch(out / "ses-1/anat/sub-01_ses-1_desc-clean_T1w.nii.gz")
    _touch(out / "ses-9/anat/sub-01_ses-9_desc-clean_T1w.nii.gz")  # a leftover, not ses-2's
    assert coverage(config, step, "01", "") == (1, 2, True)
    assert unit_status(config, "clean", "01", "1") is Status.PARTIAL
    _touch(out / "ses-2/anat/sub-01_ses-2_desc-clean_T1w.nii.gz")
    assert unit_status(config, "clean", "01", "1") is Status.COMPLETE
    assert unit_status(config, "clean", "02", "1") is Status.MISSING


def test_a_subject_without_such_a_scan_owes_nothing(config):
    none = _changed(config, inputs="sub-{subject}/**/dwi/*_dwi.nii.gz")
    row = survey_project(none).iloc[0]
    assert row["clean"] == "n/a"
    assert stage_ready(row, "freesurfer", none), "nothing to wait for"


# ---- the job ----


def test_the_script_keeps_its_own_slurm_options(config):
    script = preview_script(_changed(config, slurm={"mem": "20G"}), "clean", "01", "2")
    header = [ln for ln in script.splitlines() if ln.startswith("#SBATCH")]
    assert "#SBATCH --job-name=clean_01" in header, "by which duckbrain finds it again"
    assert "#SBATCH --account=lab" in header
    assert {"#SBATCH --partition=gpu", "#SBATCH --gres=gpu:1", "#SBATCH --mem=20G"} <= set(header)
    assert "#SBATCH --time=99:00:00" in header, "as sbatch: the later one wins"
    assert not any("elsewhere" in h or "mine" in h for h in header)


def test_an_array_job_is_refused(config):
    with pytest.raises(PipelineError, match="array"):
        preview_script(_changed(config, slurm={"array": "1-4"}), "clean", "01")


def test_the_job_runs_the_script_and_leaves_its_record(config, tmp_path):
    done = _run(preview_script(config, "clean", "01"))
    assert done.returncode == 0, done.stdout + done.stderr
    out = tmp_path / "study/derivatives/clean"
    made = out / "sub-01/ses-1/anat/sub-01_ses-1_desc-clean_T1w.nii.gz"
    assert made.read_text() == "cleaned for-01\n"
    assert unit_status(config, "clean", "01", "") is Status.COMPLETE
    text = (out / "provenance/sub-01_77.json").read_text()
    record = json.loads(text)
    assert record["job"] == "77" and record["finished"].startswith("20")
    script, helper = record["code"]
    assert script["commit"] == _git(tmp_path / "study/code/lab", "rev-parse", "HEAD")
    assert (script["file"], helper["file"]) == ("clean.sbatch", "helper.sh")
    assert script["repository"] == "https://github.com/lab/code.git" and "secret" not in text
    assert script["pushed"] is False
    assert record["uses"]["model"]["doi"] == "10.5281/zenodo.0"


def test_a_failed_script_leaves_no_record(config, tmp_path):
    lab = tmp_path / "study/code/lab"
    _touch(lab / "clean.sbatch", "#!/bin/bash\nexit 3\n")
    _commit(lab)
    assert _run(preview_script(config, "clean", "01")).returncode == 3
    assert not (tmp_path / "study/derivatives/clean/provenance").exists()


@pytest.mark.parametrize("what", ["script", "helper", "model", "tool commit", "tool edit"])
def test_what_changes_while_the_job_waits_stops_it(config, tmp_path, what):
    script = preview_script(config, "clean", "01")
    lab, tool = tmp_path / "study/code/lab", tmp_path / "tool"
    if what == "script":
        _touch(lab / "clean.sbatch", SCRIPT + "\n")
        _commit(lab)
    elif what == "helper":
        _touch(lab / "helper.sh", "WORD=other\n")
    elif what == "model":
        _touch(tmp_path / "model.pth", "other")
    else:
        _touch(tool / "tool.py", "other")
        if what == "tool commit":
            _commit(tool)
    done = _run(script)
    assert done.returncode == 1 and "Nothing was run." in done.stdout
    assert not (tmp_path / "study/derivatives/clean").exists()


def test_somebody_elses_checkouts_can_be_run(config):
    """git's own switch for pretending the repositories belong to another person."""
    os.environ["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
    try:
        done = _run(preview_script(config, "clean", "01"))
    finally:
        del os.environ["GIT_TEST_ASSUME_DIFFERENT_OWNER"]
    assert done.returncode == 0, done.stdout + done.stderr


# ---- versioned code ----


def test_code_that_could_not_be_found_again_is_refused(config, tmp_path):
    lab = tmp_path / "study/code/lab"

    def refusal():
        with pytest.raises(PipelineError) as exc:
            preview_script(config, "clean", "01")
        return str(exc.value)

    _touch(lab / "helper.sh", "WORD=edited\n")
    assert "helper.sh has edits that are not committed" in refusal()
    _touch(lab / "helper.sh", "WORD=cleaned\n")
    _touch(lab / "new.sh")
    config["steps"]["clean"]["helpers"] = ["code/lab/new.sh"]
    assert "never committed" in refusal()
    _touch(tmp_path / "study/code/loose.sh", "#!/bin/bash\n")
    config["steps"]["clean"] |= {"script": "code/loose.sh", "helpers": []}
    assert "not in a git repository" in refusal()
    config["steps"]["clean"]["unversioned"] = "written by the vendor"
    assert '"unversioned": "written by the vendor"' in preview_script(config, "clean", "01")


def test_a_checkout_at_another_commit_is_refused(config, tmp_path):
    _touch(tmp_path / "tool/tool.py", "newer")
    _commit(tmp_path / "tool")
    with pytest.raises(PipelineError, match="tool is at commit .* the project states"):
        preview_script(config, "clean", "01")


def test_one_folder_holds_results_made_one_way(config, tmp_path):
    claim(config, "clean", None, list)
    _touch(tmp_path / "study/derivatives/clean/sub-01/x")
    assert conflict(config, "clean") is None
    lab = tmp_path / "study/code/lab"
    _touch(lab / "unrelated.txt")
    _commit(lab)
    assert conflict(config, "clean") is None, "the repository moving on changes nothing"
    _touch(lab / "helper.sh", "WORD=other\n")
    _commit(lab)
    found = conflict(config, "clean")
    assert set(found.changed) == {"helper.sh"} and found.tool == "Clean T1w"
    assert launch_block(config, "clean", "02", "").kind == "recipe"
    assert "arguments" in conflict(_changed(config, args=[]), "clean").changed
    assert set(recipe(config, parse_steps(config)[0])) == {
        "script", "helper.sh", "tool", "model", "arguments", "environment",
    }  # fmt: skip


def test_a_launch_is_logged_with_its_commit(config, tmp_path, monkeypatch):
    from duckbrain.core import pipeline

    monkeypatch.setattr(pipeline, "submit_job", lambda *a, **k: "4321")
    monkeypatch.setattr(pipeline, "list_jobs", lambda **k: [])
    monkeypatch.setattr(pipeline, "job_history", lambda **k: [])
    assert advance_one(config, "clean", "01", "1") == "4321"
    row = read_submissions(config).iloc[0]
    head = _git(tmp_path / "study/code/lab", "rev-parse", "HEAD")
    assert (row["stage"], row["subject"], row["session"]) == ("clean", "01", "")
    assert row["code_source"] == f"https://github.com/lab/code.git@{head[:12]}"
    assert (tmp_path / "study/derivatives/clean/.duckbrain-recipe.json").exists()
    assert "clean_job" in survey_live(config).columns
