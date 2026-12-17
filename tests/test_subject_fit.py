"""fMRIPrep as one whole-subject fit and per-session writes: what each refuses and passes."""

import json
import os
import re
import subprocess
from types import SimpleNamespace

import nibabel as nb
import numpy as np
import pytest

import duckbrain.core.fmriprep as F
import duckbrain.core.pipeline as P
import duckbrain.core.subject_fit as S
from duckbrain.core.pipeline import PipelineError, advance_one, effective_dependencies
from duckbrain.core.surveyor import run_progress, survey_project

ZOOMS = (1.8, 1.8, 2.0)
T0 = 1_000_000_000  # a fixed clock: images, then the fit, then the sessions


def add_run(bids, ses, name="task-x", zooms=ZOOMS, fieldmap=True, pe="j"):
    root = bids / "sub-01" / f"ses-{ses}"
    (root / "func").mkdir(parents=True, exist_ok=True)
    bold = root / "func" / f"sub-01_ses-{ses}_{name}_bold.nii.gz"
    nb.save(nb.Nifti1Image(np.zeros((2, 2, 2, 2), "f4"), np.diag([*zooms, 1])), bold)
    sidecar = {"PhaseEncodingDirection": pe}
    if fieldmap:
        (root / "fmap").mkdir(exist_ok=True)
        (root / "fmap" / f"sub-01_ses-{ses}_dir-AP_epi.json").write_text(
            json.dumps({"B0FieldIdentifier": f"f{ses}"})
        )
        sidecar["B0FieldSource"] = f"f{ses}"
    bold.with_name(bold.name.replace(".nii.gz", ".json")).write_text(json.dumps(sidecar))
    os.utime(bold, (T0, T0))
    return bold


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Sessions 01-03: 01 at another voxel size and declared, 02 and 03 joined."""
    bids = tmp_path / "bids"
    add_run(bids, "01", zooms=(1.7, 1.7, 1.7))
    add_run(bids, "02", "task-x_run-01")
    add_run(bids, "02", "task-x_run-02")
    add_run(bids, "03")
    license_file = tmp_path / "license.txt"
    license_file.write_text("x")
    monkeypatch.setattr(F, "find_fs_license", lambda c: license_file)
    monkeypatch.setattr(F, "get_container_path", lambda c: "/c/fmriprep.sif")
    monkeypatch.setattr(P, "_fsaverage_preflight", lambda *a: None)
    return {
        "paths": {
            "bids_dir": str(bids),
            "sourcedata_dir": str(tmp_path / "src"),
            "derivatives_dir": str(bids / "derivatives"),
            "log_dir": str(tmp_path / "logs"),
            "work_dir": str(tmp_path / "work"),
        },
        "containers": {"fmriprep_version": "26.0.0"},
        "fmriprep": {
            "subject_fit": True,
            "run_level_sessions": ["sub-01/ses-01"],
            "output_spaces": ["T1w"],
        },
        "slurm": {"memory": "64G", "cpus": "8"},
    }


def tree(config):
    return S._tree(config) / "sub-01"


def put(path, text="x", at=T0 + 100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (at, at))


def fit(config, sessions=("02", "03"), at=T0 + 100):
    """What a finished whole-subject fit leaves."""
    prefixes = []
    for s in sessions:
        for prefix in S._input_bolds(config, "01", s):
            prefixes.append(prefix)
            for part in ("orig_to-run_mode-image_desc-hmc", "run_to-subject_mode-image_desc-coreg"):
                put(tree(config) / f"ses-{s}" / "func" / f"{prefix}_from-{part}_xfm.txt", at=at)
    for f in S.reference_files(config, "01"):
        put(f, at=at)
    put(
        tree(config) / "func" / "sub-01_space-subject_boldref.json",
        json.dumps({"Sources": [f"bids::x/{p}_space-run_boldref.nii.gz" for p in prefixes]}),
        at=at,
    )
    put(tree(config) / "anat" / "sub-01_desc-preproc_T1w.nii.gz", "t1", at=at)
    put(S._tree(config) / "sub-01.html", at=at)
    put(S._tree(config) / "dataset_description.json", "{}", at=at)


def written(config, ses, at=T0 + 200):
    for prefix in S._input_bolds(config, "01", ses):
        func = tree(config) / f"ses-{ses}" / "func"
        put(func / f"{prefix}_space-T1w_desc-preproc_bold.nii.gz", "b", at=at)
        put(func / f"{prefix}_desc-confounds_timeseries.tsv", "c", at=at)


def script(config, stage, ses="", **params):
    with open(advance_one(config, stage, "01", ses, export_only=True, **params)) as f:
        return f.read()


def flags(text):
    """The command's arguments after the image."""
    command = text.split("singularity run", 1)[1].split("\n\nEXIT_CODE", 1)[0]
    return re.sub(r"\\\n", " ", command).split()


def after(args, flag):
    return args[args.index(flag) + 1]


# ---- the two jobs ------------------------------------------------------------


def test_the_fit_estimates_every_joined_session_and_reuses_nothing(project):
    fit(project)
    text = script(project, "fmriprep_fit", "02")
    args = flags(text)
    assert "#SBATCH --job-name=fmriprep_fit_01\n" in text
    assert after(args, "--level") == "minimal"
    assert after(args, "--bold-coreg-level") == "subject"
    assert "--derivatives" not in args and "--no-track-sessions" not in args
    with open(after(args, "--bids-filter-file")) as f:
        assert json.load(f) == {
            "bold": {"session": ["02", "03"]},
            "fmap": {"session": ["02", "03"]},
        }


def test_a_session_is_written_from_the_fit(project):
    fit(project)
    args = flags(script(project, "fmriprep", "02"))
    assert "--level" not in args
    assert after(args, "--bold-coreg-level") == "subject"
    assert after(args, "--derivatives") == str(S._tree(project))
    with open(after(args, "--bids-filter-file")) as f:
        assert json.load(f)["sbref"] == {"session": "02"}


def test_a_run_level_session_reuses_the_anatomy_and_nothing_else(project, tmp_path):
    fit(project)
    put(tree(project) / "ses-01" / "func" / "sub-01_ses-01_task-x_from-run_to-T1w_xfm.txt")
    put(tree(project) / "ses-02" / "anat" / "sub-01_ses-02_x.txt", "a")
    text = script(project, "fmriprep", "01")
    args = flags(text)
    assert after(args, "--bold-coreg-level") == "run"
    assert after(args, "--derivatives") == '"$ANAT_VIEW"'
    block = text[text.index('ANAT_VIEW="$WORK_DIR') : text.index("singularity run")]
    env = {**os.environ, "WORK_DIR": str(tmp_path / "wd"), "OUTPUT_DIR": str(S._tree(project))}
    for _ in range(2):  # a rerun starts from an existing work directory
        subprocess.run(["bash", "-euc", block], env=env, check=True)
    view = tmp_path / "wd" / "anat_view"
    assert sorted(str(p.relative_to(view)) for p in view.rglob("*") if p.is_file()) == [
        "dataset_description.json",
        "sub-01/anat/sub-01_desc-preproc_T1w.nii.gz",
        "sub-01/ses-02/anat/sub-01_ses-02_x.txt",
    ]


def test_without_the_toggle_nothing_changes(project):
    project["fmriprep"]["subject_fit"] = False
    args = flags(script(project, "fmriprep", "02"))
    assert not {"--level", "--bold-coreg-level", "--derivatives"} & set(args)
    with pytest.raises(PipelineError, match="subject_fit is off"):
        script(project, "fmriprep_fit")


# ---- a write that would rebuild the subject's reference -----------------------


def test_a_write_before_the_fit_is_refused(project):
    for ses in ("01", "02"):
        with pytest.raises(PipelineError, match="no finished fMRIPrep fit"):
            script(project, "fmriprep", ses)


def test_a_run_the_fit_does_not_hold_is_refused(project):
    fit(project)
    add_run(S.Path(project["paths"]["bids_dir"]), "02", "task-x_run-03")
    with pytest.raises(PipelineError, match=r"run-03 \(not in the fit\)"):
        script(project, "fmriprep", "02")
    script(project, "fmriprep", "03")  # the other session's runs are all there


@pytest.mark.parametrize("part", ["hmc", "coreg"])
def test_either_missing_transform_is_refused(project, part):
    fit(project)
    next((tree(project) / "ses-03" / "func").glob(f"*desc-{part}_xfm.txt")).unlink()
    with pytest.raises(PipelineError, match="not in the fit"):
        script(project, "fmriprep", "03")


def test_an_image_newer_than_its_fit_is_refused(project):
    fit(project)
    bold = next(iter(S._input_bolds(project, "01", "03").values()))
    os.utime(bold, (T0 + 150, T0 + 150))
    with pytest.raises(PipelineError, match="changed since the fit"):
        script(project, "fmriprep", "03")


def test_a_reference_holding_a_session_since_taken_out_is_refused(project):
    fit(project, ("01", "02", "03"))
    with pytest.raises(PipelineError, match="should not be in it: sub-01_ses-01_task-x"):
        script(project, "fmriprep", "02")


def test_an_unreadable_record_is_refused(project):
    fit(project)
    put(tree(project) / "func" / "sub-01_space-subject_boldref.json", "{}")
    with pytest.raises(PipelineError, match="cannot be read"):
        script(project, "fmriprep", "02")


# ---- which sessions can join --------------------------------------------------


@pytest.mark.parametrize("stage", ["fmriprep_fit", "fmriprep"])
def test_a_session_that_cannot_join_must_be_declared(project, stage):
    fit(project)
    project["fmriprep"]["run_level_sessions"] = []
    with pytest.raises(PipelineError, match=r"ses-01: 1\.7 x 1\.7 x 1\.7 mm"):
        script(project, stage, "02")


def test_a_session_with_no_fieldmap_cannot_join(project):
    add_run(S.Path(project["paths"]["bids_dir"]), "04", fieldmap=False)
    with pytest.raises(PipelineError, match=r"ses-04: .*no fieldmap"):
        script(project, "fmriprep_fit")
    project["fmriprep"]["run_level_sessions"].append("sub-01/ses-04")
    script(project, "fmriprep_fit")


@pytest.mark.parametrize("pe, ok", [("j", True), ("j-", False)])
def test_runs_all_without_fieldmaps_join_when_encoded_alike(tmp_path, project, pe, ok):
    bids = tmp_path / "other"
    add_run(bids, "01", fieldmap=False)
    add_run(bids, "02", fieldmap=False, pe=pe)
    project["paths"]["bids_dir"] = str(bids)
    project["fmriprep"]["run_level_sessions"] = []
    assert (S.join_conflict(project, "01") == "") is ok


def test_intended_for_counts_where_no_field_is_declared(project):
    bids = S.Path(project["paths"]["bids_dir"])
    bold = add_run(bids, "04", fieldmap=False)
    fmap = bids / "sub-01" / "ses-04" / "fmap" / "sub-01_ses-04_dir-AP_epi.json"
    put(fmap, json.dumps({"IntendedFor": [f"bids::sub-01/ses-04/func/{bold.name}"]}))
    assert S.join_conflict(project, "01") == ""


@pytest.mark.parametrize(
    "declared, message",
    [
        (["sub-01/ses-01", "sub-01/ses-03"], r"ses-03, but its runs match"),
        (["sub-01/ses-01", "sub-01/ses-09"], "ses-09, which has no BOLD"),
        (["sub-01/ses-01", "sub-01/ses-02", "sub-01/ses-03"], "lists every BOLD session"),
        (["ses-01"], "write each as sub-01/ses-01"),
        ("sub-01/ses-01", "must be a list"),
    ],
)
def test_a_wrong_list_is_refused(project, declared, message):
    project["fmriprep"]["run_level_sessions"] = declared
    with pytest.raises(PipelineError, match=message):
        script(project, "fmriprep_fit")


def test_another_subjects_entries_are_ignored(project):
    project["fmriprep"]["run_level_sessions"].append("sub-02/ses-09")
    script(project, "fmriprep_fit")


# ---- settings -----------------------------------------------------------------


@pytest.mark.parametrize(
    "flag", ["--level full", "--bold-coreg-level=session", "--derivatives x", "-d x"]
)
@pytest.mark.parametrize("stage", ["fmriprep_fit", "fmriprep"])
def test_flags_duckbrain_sets_are_refused(project, stage, flag):
    fit(project)
    with pytest.raises(PipelineError, match="duckbrain sets the level"):
        script(project, stage, "02", extra_flags=flag)


def test_other_settings_are_refused(project):
    fit(project)
    with pytest.raises(PipelineError, match="Anat-only run would replace it"):
        script(project, "fmriprep", "02", anat_only=True)
    project["containers"]["fmriprep_version"] = "25.2.5"
    with pytest.raises(PipelineError, match="needs fMRIPrep 26.0"):
        script(project, "fmriprep", "02")
    project["fmriprep"]["subject_fit"] = "yes"
    with pytest.raises(PipelineError, match="must be true or false"):
        script(project, "fmriprep", "02")


# ---- one at a time -------------------------------------------------------------


@pytest.mark.parametrize(
    "stage, active, refused",
    [
        ("fmriprep_fit", "fmriprep_01_02", True),
        ("fmriprep_fit", "fmriprep_01", True),
        ("fmriprep_fit", "fmriprep_fit_01", True),
        ("fmriprep_fit", "fmriprep_011_02", False),
        ("fmriprep_fit", "mriqc_01_02", False),
        ("fmriprep", "fmriprep_fit_01", True),
        ("fmriprep", "fmriprep_01_03", False),
        ("fmriprep", "fmriprep_fit_02", False),
    ],
)
def test_a_fit_and_a_write_of_one_subject_never_overlap(
    project, monkeypatch, stage, active, refused
):
    fit(project)
    job = SimpleNamespace(name=active, job_id="7", state="RUNNING", user="")

    def jobs(user=None, account=None, name=None):
        return [job] if name in (None, active) else []

    monkeypatch.setattr(P, "list_jobs", jobs)
    monkeypatch.setattr(P, "belongs_to_project", lambda *a: True)
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    if refused:
        with pytest.raises(PipelineError, match=f"{active} is already running"):
            advance_one(project, stage, "01", "02")
    else:
        assert advance_one(project, stage, "01", "02") == "J"


# ---- the board -----------------------------------------------------------------


def board(config):
    df = survey_project(config).set_index("session")
    return {s: (df.loc[s, "fmriprep_fit"], df.loc[s, "fmriprep"]) for s in df.index}


def test_the_board_follows_the_fit_and_the_writes(project):
    missing = {"01": ("n/a", "missing"), "02": ("missing",) * 2, "03": ("missing",) * 2}
    assert board(project) == missing
    fit(project)
    assert board(project) == {
        "01": ("n/a", "missing"),
        "02": ("complete", "missing"),
        "03": ("complete", "missing"),
    }
    for s in ("01", "02", "03"):
        written(project, s)
    assert {v[1] for v in board(project).values()} == {"complete"}
    # A session added later is not in the fit; the others still are.
    add_run(S.Path(project["paths"]["bids_dir"]), "04")
    assert board(project)["04"] == ("missing", "missing")
    assert board(project)["02"] == ("complete", "complete")
    # After the fit is run again, what was written from the old one is out of date.
    fit(project, ("02", "03", "04"), at=T0 + 300)
    assert {s: v[1] for s, v in board(project).items()} == {
        "01": "partial",
        "02": "partial",
        "03": "partial",
        "04": "missing",
    }


def test_progress_counts_usable_runs(project):
    fit(project)
    assert run_progress(project, "fmriprep_fit", "01", "02") == (2, 2)
    next((tree(project) / "ses-02" / "func").glob("*run-01*coreg_xfm.txt")).unlink()
    assert run_progress(project, "fmriprep_fit", "01", "02") == (1, 2)
    assert board(project)["02"][0] == "partial"


def test_dependencies(project):
    assert effective_dependencies(project, "fmriprep_fit") == ("converted",)
    assert effective_dependencies(project, "fmriprep") == ("converted", "fmriprep_fit")
    project["fmriprep"]["subject_fit"] = False
    assert effective_dependencies(project, "fmriprep") == ("converted",)
    assert set(survey_project(project)["fmriprep_fit"]) == {"n/a"}
