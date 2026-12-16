"""Optional-session handling across fMRIPrep / NORDIC preprocessing."""

import json
from pathlib import Path

import pytest

from duckbrain.core.fmriprep import (
    build_fmriprep_command,
    session_tracking_args,
    tracks_sessions,
    write_session_filter,
)
from duckbrain.core.nordic import get_bold_runs


def test_write_session_filter_restricts_functional_only(tmp_path):
    # Anatomicals (t1w/t2w) must stay unfiltered so a shared, single-session
    # anatomical is still found when processing a different func session.
    p = write_session_filter(tmp_path / "f.json", "02")
    data = json.loads(p.read_text())
    assert set(data) == {"bold", "sbref", "fmap"}
    assert "t1w" not in data and "t2w" not in data
    assert all(v == {"session": "02"} for v in data.values())


def _base_cmd_kwargs(tmp_path):
    return dict(
        bids_dir=tmp_path / "bids",
        output_dir=tmp_path / "out",
        work_dir=tmp_path / "work",
        subject="001",
        container_path=tmp_path / "fmriprep.sif",
        fs_license=tmp_path / "license.txt",
    )


def test_fmriprep_command_single_session_has_no_filter(tmp_path):
    cmd = build_fmriprep_command(**_base_cmd_kwargs(tmp_path))  # session=None
    assert "--bids-filter-file" not in cmd


def test_fmriprep_command_multi_session_adds_filter(tmp_path):
    cmd = build_fmriprep_command(session="01", **_base_cmd_kwargs(tmp_path))
    assert "--bids-filter-file" in cmd
    filter_path = Path(cmd[cmd.index("--bids-filter-file") + 1])
    assert json.loads(filter_path.read_text())["bold"] == {"session": "01"}


def test_fmriprep_command_turns_session_tracking_off(tmp_path):
    cmd = build_fmriprep_command(
        session="01", fmriprep_version="25.2.5", **_base_cmd_kwargs(tmp_path)
    )
    assert cmd.count("--no-track-sessions") == 1
    old = build_fmriprep_command(
        session="01", fmriprep_version="24.1.1", **_base_cmd_kwargs(tmp_path)
    )
    assert "--no-track-sessions" not in old


@pytest.mark.parametrize(
    ("version", "tracks"),
    [
        ("25.2.5", True),
        ("25.2.0", True),
        ("26.0.0", False),
        ("25.1.4", False),
        ("24.1.1", False),
        ("latest", False),
        ("", False),
    ],
)
def test_tracks_sessions_from_the_pin(version, tracks):
    assert tracks_sessions(version) is tracks


def test_session_tracking_flag_is_not_repeated():
    assert session_tracking_args("25.2.5", "--no-track-sessions") == []
    assert session_tracking_args("25.2.5", "--use-syn-sdc") == ["--no-track-sessions"]


def test_get_bold_runs_no_session_layout(tmp_path):
    func = tmp_path / "sub-001" / "func"
    func.mkdir(parents=True)
    for r in (1, 2):
        (func / f"sub-001_task-x_run-{r}_bold.nii.gz").touch()
    assert len(get_bold_runs(tmp_path, "001", "")) == 2


def test_get_bold_runs_session_layout(tmp_path):
    func = tmp_path / "sub-001" / "ses-01" / "func"
    func.mkdir(parents=True)
    (func / "sub-001_ses-01_task-x_bold.nii.gz").touch()
    assert len(get_bold_runs(tmp_path, "001", "01")) == 1
    # asking for the no-session layout must NOT pick up the ses- files
    assert get_bold_runs(tmp_path, "001", "") == []


# ---- audit 261202 F-41 ------------------------------------------------------


@pytest.mark.parametrize("flags", ["--session-label=01", "--track-sessions=1 --nthreads 4"])
def test_the_equals_spelling_of_a_session_flag_is_refused_too(flags):
    """Matched on the bare token, `--session-label=01` passed the refusal and
    the job died at workflow build after its queue wait."""
    from duckbrain.core.fmriprep import session_tracking_conflict

    assert session_tracking_conflict(flags)


def test_the_output_dir_is_not_bound_again_read_only(tmp_path):
    """--derivatives at the output dir (anat reuse) bound one path rw and ro."""
    kw = _base_cmd_kwargs(tmp_path)
    cmd = build_fmriprep_command(derivatives=kw["output_dir"], **kw)
    assert f"{kw['output_dir']}:{kw['output_dir']}:ro" not in cmd
    assert "--derivatives" in cmd


def test_a_sessionless_run_gets_a_work_dir_of_its_own(tmp_path):
    from duckbrain.core.mriqc import build_mriqc_command

    kw = _base_cmd_kwargs(tmp_path)
    cmd = build_fmriprep_command(**kw)
    assert cmd[cmd.index("-w") + 1] == str(tmp_path / "work" / "sub-001")
    qc = build_mriqc_command(tmp_path / "bids", tmp_path / "q", tmp_path / "w", "m.sif", "001")
    assert qc[qc.index("-w") + 1] == str(tmp_path / "w" / "mriqc_sub-001")


def test_a_dry_run_writes_nothing(tmp_path):
    from duckbrain.core.fmriprep import run_fmriprep

    cmd = run_fmriprep(dry_run=True, session="01", **_base_cmd_kwargs(tmp_path))
    assert "--bids-filter-file" in cmd
    assert not (tmp_path / "work").exists()


def test_the_mriqc_builder_bounds_threads_as_the_template_does(tmp_path):
    from duckbrain.core.mriqc import build_mriqc_command

    qc = build_mriqc_command(tmp_path, tmp_path / "q", tmp_path / "w", "m.sif", "001", nprocs=6)
    assert qc[qc.index("--omp-nthreads") + 1] == "6"


# ---- fMRIPrep 26 --bold-coreg-level under per-session jobs -------------------


@pytest.mark.parametrize("flags", ["--bold-coreg-level subject", "--bold-coreg-level=subject"])
def test_a_subject_level_bold_reference_is_refused_for_a_session_job(flags):
    """It would not crash: each session's job would quietly build a one-session
    "subject" reference, so the refusal is the only place it is ever said."""
    from duckbrain.core.fmriprep import session_tracking_conflict

    assert "--bold-coreg-level session" in session_tracking_conflict(flags, "01")
    # A sessionless study's one job sees every run: subject level means what it says.
    assert session_tracking_conflict(flags, "") == ""


@pytest.mark.parametrize("level", ["session", "run"])
def test_session_and_run_bold_references_pass_for_a_session_job(level):
    from duckbrain.core.fmriprep import session_tracking_conflict

    assert session_tracking_conflict(f"--bold-coreg-level {level}", "01") == ""
