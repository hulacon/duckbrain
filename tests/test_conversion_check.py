"""A wrong image under a BOLD name must not grade complete (GitHub #14).

The Converted grade counted files. An EPI run stopped by hand leaves a partial
last volume, which dcm2niix writes as a separate 3D image numbered 1000 above its
series; that fragment took a ``_bold`` name, the count still matched, and the
board read complete.

Half of these tests hold the other side: what correct conversions look like
(multi-echo, magnitude and phase, Philips numbering, a skipped run, a tree with
no sidecars) must go on grading as it did.
"""

import json
import os
import shutil
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

import duckbrain
from duckbrain.core import conversion_check as cc
from duckbrain.core.surveyor import Status, survey_project

SRC = Path(duckbrain.__file__).resolve().parents[1]


def _config(root, **conversion):
    return {
        "paths": {
            "bids_dir": str(root / "bids"),
            "sourcedata_dir": str(root / "sourcedata"),
            "derivatives_dir": str(root / "derivatives"),
            "log_dir": str(root / "logs"),
        },
        "conversion": conversion,
    }


def _func(root):
    return root / "bids" / "sub-01" / "ses-01" / "func"


def _image(root, stem, shape=(4, 4, 3, 5), series=None, **sidecar):
    """One converted file: a real NIfTI of *shape* and, given a series, its sidecar."""
    path = _func(root) / f"sub-01_ses-01_{stem}.nii.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.Nifti1Image(np.zeros(shape, dtype="int16"), np.eye(4)).to_filename(str(path))
    if series is not None:
        meta = {"SeriesNumber": series, "Manufacturer": "Siemens", **sidecar}
        path.with_name(f"sub-01_ses-01_{stem}.json").write_text(json.dumps(meta))
    return path


def _describe(suffix, entities, **criteria):
    return {
        "id": f"{suffix}-{entities}",
        "datatype": "func",
        "suffix": suffix,
        "custom_entities": entities,
        "criteria": criteria,
    }


def _reviewed(root, *descriptions):
    path = root / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"descriptions": list(descriptions)}))


def _dicoms(root, *folders):
    for folder in folders:
        (root / "sourcedata" / "sub-01" / "ses-01" / "dicom" / folder).mkdir(parents=True)


def _grade(config):
    return survey_project(config).loc[0, "converted"]


def _check(config):
    [unit] = cc.check_project(config, recheck=True)
    assert not unit.error, unit.error
    return unit.state


def _rules(findings):
    return sorted(f.rule for f in findings)


# ---- the case that hit ------------------------------------------------------


def _hand_stopped_run(root):
    """Two runs asked for by description, the second slot taken by run 1's fragment."""
    _image(root, "task-x_run-01_bold", series=5, SeriesDescription="x")
    _image(root, "task-x_run-02_bold", (4, 4, 2), 1005, SeriesDescription="x", RawImage=False)
    _reviewed(
        root,
        _describe("bold", "task-x", SeriesDescription="x"),
        _describe("bold", "task-x", SeriesDescription="x_again"),
    )


def test_a_fragment_in_a_bold_slot_grades_partial_and_is_named(tmp_path):
    _hand_stopped_run(tmp_path)
    config = _config(tmp_path)
    assert _grade(config) == Status.COMPLETE  # the count alone: the bug

    state = _check(config)

    assert _grade(config) == Status.PARTIAL
    assert _rules(state.failures) == ["dimensions", "split-series"]
    assert {n for f in state.failures for n in f.files} == {
        "sub-01_ses-01_task-x_run-02_bold.nii.gz"
    }
    dims, split = state.failures
    assert "3D (4 x 4 x 2)" in dims.message
    assert "fragment of series 5" in split.message


def test_without_a_reviewed_config_the_check_still_decides(tmp_path):
    """An adopted tree grades on presence, which any file satisfies."""
    _image(tmp_path, "task-x_bold", (4, 4, 3))
    config = _config(tmp_path)
    assert _grade(config) == Status.COMPLETE
    _check(config)
    assert _grade(config) == Status.PARTIAL


@pytest.mark.parametrize("volumes,minimum,ok", [(1, 2, False), (2, 2, True), (5, 10, False)])
def test_a_bold_needs_the_configured_number_of_volumes(tmp_path, volumes, minimum, ok):
    _image(tmp_path, "task-x_bold", (4, 4, 3, volumes), 5)
    state = _check(_config(tmp_path, min_bold_volumes=minimum))
    assert (state.status == cc.PASSED) is ok


@pytest.mark.parametrize("bad", [0, "2", True, 2.5])
def test_a_meaningless_minimum_is_refused_and_trusts_no_result(tmp_path, bad):
    _image(tmp_path, "task-x_bold", series=5)
    _check(_config(tmp_path))
    config = _config(tmp_path, min_bold_volumes=bad)
    with pytest.raises(ValueError, match="min_bold_volumes"):
        cc.check_project(config)
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED
    assert _grade(config) == Status.COMPLETE  # and the board still draws


def test_an_unreadable_bold_fails(tmp_path):
    _image(tmp_path, "task-x_bold").write_bytes(b"not an image")
    assert _rules(_check(_config(tmp_path)).failures) == ["dimensions"]


def test_a_check_that_could_not_open_a_file_is_not_a_verdict(tmp_path, monkeypatch):
    _image(tmp_path, "task-x_bold", series=5)

    def denied(*args, **kwargs):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(nib, "load", denied)
    config = _config(tmp_path)
    [unit] = cc.check_project(config)
    assert "Permission denied" in unit.error
    assert unit.state.status == cc.UNCHECKED
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED


# ---- split series: the number is not the proof ------------------------------


def test_a_4d_split_is_caught_by_its_number(tmp_path):
    _image(tmp_path, "task-x_run-1_bold", series=5)
    _image(tmp_path, "task-x_run-2_bold", series=1005)
    assert _rules(_check(_config(tmp_path)).failures) == ["split-series"]


def test_the_parent_series_can_be_known_only_from_the_dicoms(tmp_path):
    """The run itself was never written, so no sidecar carries the parent's number."""
    _image(tmp_path, "task-x_run-2_bold", series=1014)
    _dicoms(tmp_path, "Series_14_x_run2")
    state = _check(_config(tmp_path))
    assert _rules(state.failures) == ["split-series"]


def test_philips_numbering_is_not_a_split(tmp_path):
    """Philips counts 101, 201, ... 1101: its eleventh series always has a
    'parent' 1000 below it."""
    for n in (1, 2):
        _image(
            tmp_path, f"task-x_run-{n}_bold", series=101 + 1000 * (n - 1), Manufacturer="Philips"
        )
    config = _config(tmp_path)
    state = _check(config)
    assert (state.status, state.notes) == (cc.PASSED, ())
    assert _grade(config) == Status.COMPLETE


def test_a_series_the_scanner_really_has_is_not_a_split(tmp_path):
    _image(tmp_path, "task-x_run-1_bold", series=5)
    _image(tmp_path, "task-x_run-2_bold", series=1005)
    _dicoms(tmp_path, "Series_05_x_run1", "Series_1005_x_run2")
    assert _check(_config(tmp_path)).status == cc.PASSED


@pytest.mark.parametrize(
    "sidecar", [dict(series=1005), dict(series=1007, Manufacturer="")], ids=["no-parent", "no-make"]
)
def test_a_high_number_with_no_evidence_is_only_a_note(tmp_path, sidecar):
    if sidecar["series"] == 1007:
        _image(tmp_path, "task-x_run-1_bold", series=7)
    _image(tmp_path, "task-x_run-2_bold", **sidecar)
    state = _check(_config(tmp_path))
    assert state.status == cc.PASSED
    assert _rules(state.notes) == ["split-series"]


# ---- one series, one run ----------------------------------------------------


def test_two_runs_from_one_series_fail(tmp_path):
    _image(tmp_path, "task-x_run-1_bold", series=5)
    _image(tmp_path, "task-x_run-2_bold", series=5)
    [finding] = _check(_config(tmp_path)).failures
    assert finding.rule == "duplicate-series"
    assert len(finding.files) == 2


@pytest.mark.parametrize(
    "stems",
    [
        ("task-x_echo-1_bold", "task-x_echo-2_bold"),
        ("task-x_part-mag_bold", "task-x_part-phase_bold"),
        ("task-x_bold", "task-x_sbref"),
        ("task-x_rec-a_bold", "task-x_rec-b_bold"),
    ],
)
def test_several_files_of_one_acquisition_pass(tmp_path, stems):
    for stem in stems:
        _image(tmp_path, stem, series=5)
    state = _check(_config(tmp_path))
    assert (state.status, state.notes) == (cc.PASSED, ())


def test_an_sbref_copied_to_two_runs_is_a_note(tmp_path):
    for run in (1, 2):
        _image(tmp_path, f"task-x_run-{run}_bold", series=5 + run)
        _image(tmp_path, f"task-x_run-{run}_sbref", (4, 4, 3), 5)
    state = _check(_config(tmp_path))
    assert state.status == cc.PASSED
    assert _rules(state.notes) == ["duplicate-series"]


def test_a_fieldmap_pair_from_one_series_is_not_looked_at(tmp_path):
    _image(tmp_path, "task-x_bold", series=5)
    fmap = _func(tmp_path).parent / "fmap"
    fmap.mkdir()
    for n in (1, 2):
        (fmap / f"sub-01_ses-01_magnitude{n}.json").write_text('{"SeriesNumber": 7}')
        shutil.copy(
            _func(tmp_path) / "sub-01_ses-01_task-x_bold.nii.gz",
            fmap / f"sub-01_ses-01_magnitude{n}.nii.gz",
        )
    assert _check(_config(tmp_path)).status == cc.PASSED


# ---- a run that is not there ------------------------------------------------


def test_a_series_the_config_names_must_have_a_file(tmp_path):
    """The count matches: another file fills the slot."""
    _image(tmp_path, "task-x_run-1_bold", series=5)
    _image(tmp_path, "task-y_bold", series=9)
    _reviewed(
        tmp_path,
        _describe("bold", "task-x_run-1", SeriesNumber=5),
        _describe("bold", "task-x_run-2", SeriesNumber="7"),
    )
    config = _config(tmp_path)
    assert _grade(config) == Status.COMPLETE
    [finding] = _check(config).failures
    assert finding.rule == "missing-series" and "series 7" in finding.message
    assert _grade(config) == Status.PARTIAL


def test_a_run_skipped_on_purpose_is_a_note(tmp_path):
    _image(tmp_path, "task-x_run-1_bold", series=5)
    _reviewed(tmp_path, _describe("bold", "task-x_run-1", SeriesNumber=5))
    _dicoms(tmp_path, "Series_05_bold_x_run1", "Series_07_bold_x_run2", "Series_08_PhysioLog")
    config = _config(tmp_path)
    state = _check(config)
    [note] = state.notes
    assert note.rule == "unconverted-series"
    assert "7 (bold_x_run2)" in note.message and "8 (" not in note.message
    assert _grade(config) == Status.COMPLETE


# ---- SBRef pairing ----------------------------------------------------------


@pytest.mark.parametrize("stem,shape", [("task-x_bold", (4, 4, 3, 5)), ("task-x_sbref", (4, 4, 3))])
def test_a_missing_partner_is_a_note_unless_the_config_asked_for_both(tmp_path, stem, shape):
    _image(tmp_path, stem, shape, 5)
    _image(tmp_path, "task-y_bold", series=7)
    _image(tmp_path, "task-y_sbref", (4, 4, 3), 6)
    assert _rules(_check(_config(tmp_path)).notes) == ["pairing"]
    assert _check(_config(tmp_path)).status == cc.PASSED

    _reviewed(
        tmp_path,
        _describe("bold", "task-x", SeriesDescription="x"),
        _describe("sbref", "task-x", SeriesDescription="x_SBRef"),
    )
    [finding] = _check(_config(tmp_path)).failures
    assert finding.rule == "pairing" and stem in finding.files[0]


def test_a_study_without_sbrefs_is_not_missing_them(tmp_path):
    _image(tmp_path, "task-x_bold", series=5)
    state = _check(_config(tmp_path))
    assert (state.status, state.notes) == (cc.PASSED, ())


def test_a_tree_with_no_sidecars_is_not_failed_for_it(tmp_path):
    _image(tmp_path, "task-x_run-1_bold")
    _image(tmp_path, "task-x_run-2_bold")
    _dicoms(tmp_path, "Series_05_bold_x_run1")
    _reviewed(tmp_path, _describe("bold", "task-x", SeriesNumber=5))
    config = _config(tmp_path)
    state = _check(config)
    assert state.status == cc.PASSED
    assert _rules(state.notes) == ["no-series-number"]
    assert _grade(config) == Status.COMPLETE


# ---- a saved result must not outlive its files ------------------------------


def _touch_later(path):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))


def test_a_pass_does_not_cover_a_file_replaced_since(tmp_path):
    good = _image(tmp_path, "task-x_bold", series=5)
    config = _config(tmp_path)
    _check(config)
    assert cc.unit_state(config, "01", "01").status == cc.PASSED

    _image(tmp_path, "task-x_bold", (4, 4, 3), 5)
    _touch_later(good)
    state = cc.unit_state(config, "01", "01")
    assert (state.status, state.stale) == (cc.UNCHECKED, True)
    assert _grade(config) == Status.COMPLETE  # by count, until checked again
    _check(config)
    assert _grade(config) == Status.PARTIAL


@pytest.mark.parametrize("change", ["sidecar", "added", "removed"])
def test_any_change_to_the_judged_files_makes_a_pass_stale(tmp_path, change):
    _image(tmp_path, "task-x_run-1_bold", series=5)
    second = _image(tmp_path, "task-x_run-2_bold", series=7)
    config = _config(tmp_path)
    _check(config)
    if change == "sidecar":
        _touch_later(_func(tmp_path) / "sub-01_ses-01_task-x_run-1_bold.json")
    elif change == "added":
        _image(tmp_path, "task-x_run-3_bold", series=9)
    else:
        second.unlink()
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED


def test_a_fixed_conversion_is_not_held_to_its_old_failure(tmp_path):
    _hand_stopped_run(tmp_path)
    config = _config(tmp_path)
    _check(config)
    bad = _image(tmp_path, "task-x_run-02_bold", series=7)
    _touch_later(bad)
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED
    assert _grade(config) == Status.COMPLETE


def test_a_failure_survives_changes_that_do_not_touch_its_file(tmp_path):
    """Any new file makes the result stale; the 3D image is still there."""
    _hand_stopped_run(tmp_path)
    config = _config(tmp_path)
    _check(config)
    _image(tmp_path, "task-z_bold", series=11)
    _touch_later(_func(tmp_path) / "sub-01_ses-01_task-x_run-02_bold.json")
    state = cc.unit_state(config, "01", "01")
    assert (state.status, state.stale) == (cc.FAILED, True)
    assert _rules(state.failures) == ["dimensions"]
    assert _grade(config) == Status.PARTIAL


def test_a_new_config_retires_a_verdict_made_from_the_old_one(tmp_path):
    _image(tmp_path, "task-x_bold", series=5)
    _reviewed(tmp_path, _describe("bold", "task-x", SeriesNumber=7))
    config = _config(tmp_path)
    assert _check(config).status == cc.FAILED
    _reviewed(tmp_path, _describe("bold", "task-x", SeriesNumber=5))
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED


def test_changing_the_minimum_retires_the_verdict(tmp_path):
    _image(tmp_path, "task-x_bold", (4, 4, 3, 5), 5)
    _check(_config(tmp_path))
    assert cc.unit_state(_config(tmp_path, min_bold_volumes=9), "01", "01").status == cc.UNCHECKED


@pytest.mark.parametrize("text", ["", "[]", '{"version": 99}', '{"version": 1}'])
def test_an_unusable_result_file_reads_as_unchecked(tmp_path, text):
    _image(tmp_path, "task-x_bold", series=5)
    config = _config(tmp_path)
    path = cc.result_path(cc.results_dir(config), "01", "01")
    path.parent.mkdir(parents=True)
    path.write_text(text)
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED
    assert _grade(config) == Status.COMPLETE


def test_the_board_never_opens_an_image(tmp_path, monkeypatch):
    _hand_stopped_run(tmp_path)
    config = _config(tmp_path)
    _check(config)
    monkeypatch.setattr(nib, "load", lambda *a, **k: pytest.fail("opened an image"))
    assert _grade(config) == Status.PARTIAL
    assert len(cc.project_states(config)) == 1


def test_a_project_pass_checks_only_what_has_no_current_result(tmp_path, monkeypatch):
    _image(tmp_path, "task-x_bold", series=5)
    config = _config(tmp_path)
    cc.check_project(config)
    monkeypatch.setattr(cc, "check_unit", lambda *a, **k: pytest.fail("checked again"))
    [unit] = cc.check_project(config)
    assert unit.state.status == cc.PASSED


# ---- the job ----------------------------------------------------------------


def _run_job(root, converter="exit 0", python=sys.executable):
    """Render the real dcm2bids script and run it, with a stand-in container."""
    from duckbrain.slurm.templates import build_context, render_sbatch

    config = _config(root)
    config |= {"slurm": {}, "containers": {}}
    config["conversion"] = {"bids_validate": False}
    config_json = root / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    ctx = build_context(
        config,
        "dcm2bids",
        subject="01",
        session="01",
        dicom_dir=str(root / "sourcedata" / "sub-01" / "ses-01" / "dicom"),
        config_json=str(config_json),
        config_json_dir=str(config_json.parent),
        container_path="/x.sif",
        force=False,
        min_bold_volumes=2,
        check_results_dir=str(cc.results_dir(config)),
        src_dir=str(SRC),
        python_cmd=python,
    )
    stub = root / "bin" / "singularity"
    stub.parent.mkdir(exist_ok=True)
    stub.write_text(f"#!/bin/sh\n{converter}\n")
    stub.chmod(0o755)
    script = root / "job.sh"
    script.write_text(render_sbatch("dcm2bids", ctx))
    env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
    env["PATH"] = f"{stub.parent}:{env['PATH']}"
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=120, check=False
    )
    return config, done


def test_the_job_fails_and_names_the_file(tmp_path):
    _hand_stopped_run(tmp_path)
    config, done = _run_job(tmp_path)
    assert done.returncode == cc.EXIT_FAILED, done.stdout + done.stderr
    # The board shows the last 4000 characters of a failed job's log.
    assert "sub-01_ses-01_task-x_run-02_bold.nii.gz is 3D" in done.stdout[-4000:]
    assert "Do not process this session" in done.stdout
    assert _grade(config) == Status.PARTIAL


def test_the_job_passes_a_good_conversion(tmp_path):
    _image(tmp_path, "task-x_bold", series=5)
    config, done = _run_job(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert cc.unit_state(config, "01", "01").status == cc.PASSED


def test_a_failed_conversion_keeps_its_own_exit_code(tmp_path):
    _hand_stopped_run(tmp_path)
    _, done = _run_job(tmp_path, converter="exit 7")
    assert done.returncode == 7


def test_a_check_that_cannot_run_says_so_and_checks_nothing(tmp_path):
    _hand_stopped_run(tmp_path)
    config, done = _run_job(tmp_path, python="/no/such/python")
    assert done.returncode == 0
    assert "have NOT been checked" in done.stdout
    assert cc.unit_state(config, "01", "01").status == cc.UNCHECKED


def test_a_failure_that_cannot_be_saved_still_fails_the_job(tmp_path):
    _hand_stopped_run(tmp_path)
    (tmp_path / "logs").write_text("a file where the directory should be")
    _, done = _run_job(tmp_path)
    assert done.returncode == cc.EXIT_FAILED


def test_the_built_job_carries_the_checks_settings(tmp_path):
    """What `advance_one` renders, not a context this file wrote by hand."""
    from duckbrain.core.pipeline import _build_dcm2bids

    config = _config(tmp_path, min_bold_volumes=4)
    config |= {"slurm": {}, "containers": {"dcm2bids_version": "3.2.0"}}
    config["paths"]["containers_dir"] = "/c"
    (tmp_path / "bids").mkdir()
    _reviewed(tmp_path, _describe("bold", "task-x", SeriesNumber=5))
    _, ctx = _build_dcm2bids(config, "01", "01", str(tmp_path / "logs"), {})
    assert ctx["min_bold_volumes"] == 4
    assert ctx["check_results_dir"] == str(tmp_path / "logs" / "conversion_checks")
    assert ctx["src_dir"] == str(SRC)


def test_the_project_verb_exits_on_a_failure(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "bids"
    _hand_stopped_run(tmp_path)
    monkeypatch.setenv("DUCKBRAIN_USER_CONFIG", str(tmp_path / "none.toml"))
    argv = ["project", "--project-dir", str(proj), "--results-dir", str(tmp_path / "out")]
    old = os.umask(0o022)
    try:
        assert cc.main(argv) == cc.EXIT_FAILED
    finally:
        os.umask(old)
    out = capsys.readouterr().out
    assert "sub-01/ses-01: FAILED" in out and "1 unit(s) with BOLD files: 1 failed" in out
    assert (tmp_path / "out" / "sub-01_ses-01.json").is_file()
    # Another member's job has to be able to save here too.
    assert (tmp_path / "out").stat().st_mode & 0o020
    assert not (proj / "code").exists()


# ---- upstream: what duckbrain's own configs match ---------------------------


def test_a_generated_config_cannot_match_a_split_series():
    """dcm2bids 3.2.0 compares with ``fnmatch(str(value), str(pattern))``. Every
    functional entry duckbrain writes names one exact SeriesNumber, so series 5's
    fragment (1005) matches nothing. A SeriesDescription criterion would match both."""
    from duckbrain.core.dcm2bids_config import generate_config
    from duckbrain.core.dicom_inspect import SeriesInfo, classify_series, detect_fieldmaps

    names = ["x_run1_SBRef", "x_run1", "x_run2_SBRef", "x_run2"]
    series = classify_series([SeriesInfo(n, d, Path(), 9) for n, d in enumerate(names, 4)])
    config = generate_config(series, detect_fieldmaps(series), subject="01", session="01")
    func = [d for d in config["descriptions"] if d["datatype"] == "func"]
    assert len(func) == 4
    for d in func:
        pattern = str(d["criteria"]["SeriesNumber"])
        matched = [n for s in series for n in (s.series_number, s.series_number + 1000)]
        assert [n for n in matched if fnmatch(str(n), pattern)] == [int(pattern)]
