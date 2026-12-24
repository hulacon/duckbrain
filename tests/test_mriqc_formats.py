"""MRIQC's two output formats: ``<stem>.json`` (24.x) and ``<stem>+iqms.parquet`` (26.x).

Both are read. One tree holds one of them: the two versions' values are not
comparable, so a launch that would mix them is refused, and files from the
version the project is not configured for never count as finished work.
"""

import json
import subprocess
from types import SimpleNamespace

import pandas as pd
import pytest

from duckbrain.core import mriqc, pipeline, qc, qc_dwi
from duckbrain.core.consistency import check_consistency
from duckbrain.core.surveyor import Status, run_progress, survey_project

V24 = "24.1.0.dev0+gabc.d20240826"


def _config(root, version="26.1.1"):
    return {
        "paths": {
            "bids_dir": str(root),
            "sourcedata_dir": str(root / "sourcedata"),
            "derivatives_dir": str(root / "derivatives"),
            "log_dir": str(root / "logs"),
            "work_dir": str(root / "work"),
            "containers_dir": str(root / "containers"),
        },
        "nordic": {"use_nordic": False},
        "containers": {"mriqc_version": version},
    }


def _write_json(directory, stem, version=V24, **iqms):
    """One 24.x IQM file: everything in the one json."""
    directory.mkdir(parents=True, exist_ok=True)
    record = {**iqms, "bids_meta": {}, "provenance": {"version": version}}
    (directory / f"{stem}.json").write_text(json.dumps(record))


def _write_parquet(directory, stem, version="26.1.1", **iqms):
    """One 26.x IQM file and its sidecar, as ``IQMFileSink`` writes them."""
    directory.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([iqms]).to_parquet(directory / f"{stem}+iqms.parquet", index=False)
    sidecar = {"mriqc_version": version, "bids_meta": {}, "provenance": {}, "columns": []}
    (directory / f"{stem}+iqms.json").write_text(json.dumps(sidecar))


WRITERS = {"24.0.2": _write_json, "26.1.1": _write_parquet}


@pytest.fixture
def project(tmp_path):
    """A converted unit with one T1w and two BOLD runs, and its MRIQC root."""
    for rel in ("anat/sub-01_T1w", "func/sub-01_task-rest_run-1_bold"):
        path = tmp_path / "sub-01" / f"{rel}.nii.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    (tmp_path / "sub-01" / "func" / "sub-01_task-rest_run-2_bold.nii.gz").write_text("x")
    return tmp_path


def _fill(root, write):
    unit = root / "derivatives" / "mriqc" / "sub-01"
    write(unit / "anat", "sub-01_T1w", cnr=3.0)
    for run in (1, 2):
        write(unit / "func", f"sub-01_task-rest_run-{run}_bold", tsnr=40.0 + run)


class TestWhichFilesHoldIqms:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("sub-01_task-rest_bold.json", ("sub-01_task-rest_bold", "json")),
            ("sub-01_task-rest_bold+iqms.parquet", ("sub-01_task-rest_bold", "parquet")),
            ("sub-01_dir-AP_dwi+iqms.parquet", ("sub-01_dir-AP_dwi", "parquet")),
            ("sub-01_task-rest_bold+iqms.json", None),  # the sidecar: no IQMs in it
            ("sub-01_task-rest_timeseries.json", None),
            ("dataset_description.json", None),
            ("sub-01_T1w.html", None),
        ],
    )
    def test_iqm_file(self, name, expected):
        assert mriqc.iqm_file(name) == expected

    @pytest.mark.parametrize(
        ("version", "expected"),
        [
            ("24.0.2", "json"),
            ("26.0.0", "parquet"),
            ("26.1.1", "parquet"),
            ("latest", None),
            ("", None),
        ],
    )
    def test_format_written_by(self, version, expected):
        assert mriqc.format_written_by(version) == expected


class TestCompletion:
    @pytest.mark.parametrize("version", sorted(WRITERS))
    def test_a_finished_unit_is_complete_in_its_own_format(self, project, version):
        _fill(project, WRITERS[version])
        config = _config(project, version)
        assert survey_project(config).loc[0, "mriqc"] == Status.COMPLETE
        assert run_progress(config, "mriqc", "01", "") == (3, 3)

    @pytest.mark.parametrize(("version", "other"), [("26.1.1", "24.0.2"), ("24.0.2", "26.1.1")])
    def test_the_other_versions_files_do_not_count(self, project, version, other):
        _fill(project, WRITERS[other])
        config = _config(project, version)
        assert survey_project(config).loc[0, "mriqc"] == Status.PARTIAL
        assert run_progress(config, "mriqc", "01", "") == (0, 3)

    def test_old_files_do_not_stand_in_for_the_run_that_failed(self, project):
        _fill(project, _write_json)
        unit = project / "derivatives" / "mriqc" / "sub-01"
        _write_parquet(unit / "func", "sub-01_task-rest_run-1_bold", tsnr=41.0)
        config = _config(project)
        assert survey_project(config).loc[0, "mriqc"] == Status.PARTIAL
        assert run_progress(config, "mriqc", "01", "") == (1, 3)

    def test_a_sidecar_alone_is_not_an_output(self, project):
        _fill(project, _write_parquet)
        for path in (project / "derivatives" / "mriqc").rglob("*.parquet"):
            path.unlink()
        assert run_progress(_config(project), "mriqc", "01", "") == (0, 3)

    def test_the_flat_layout_reads_parquet_too(self, project):
        root = project / "derivatives" / "mriqc"
        _write_parquet(root, "sub-01_T1w", cnr=3.0)
        for run in (1, 2):
            _write_parquet(root, f"sub-01_task-rest_run-{run}_bold", tsnr=40.0)
        assert survey_project(_config(project)).loc[0, "mriqc"] == Status.COMPLETE


class TestLaunch:
    @pytest.fixture(autouse=True)
    def _no_slurm(self, monkeypatch):
        def refuse(*a, **k):
            raise AssertionError("nothing may be submitted")

        monkeypatch.setattr(pipeline, "submit_job", refuse)
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))

    @pytest.mark.parametrize(("version", "other"), [("26.1.1", "24.0.2"), ("24.0.2", "26.1.1")])
    def test_refused_when_the_tree_holds_the_other_version(self, project, version, other):
        _fill(project, WRITERS[other])
        with pytest.raises(pipeline.PipelineError, match="results made another way") as exc:
            pipeline.advance_one(_config(project, version), "mriqc", "01", export_only=True)
        assert str(project / "derivatives" / "mriqc") in str(exc.value)

    @pytest.mark.parametrize("version", sorted(WRITERS))
    def test_allowed_beside_its_own_format(self, project, version):
        _fill(project, WRITERS[version])
        assert pipeline.advance_one(_config(project, version), "mriqc", "01", export_only=True)

    def test_allowed_when_there_is_no_tree(self, project):
        assert mriqc.output_format_conflict(_config(project)) == ""

    def test_a_version_that_names_no_release_is_not_judged(self, project):
        _fill(project, _write_json)
        assert mriqc.output_format_conflict(_config(project, "latest")) == ""

    @pytest.mark.parametrize(("version", "set_"), [("26.1.1", True), ("24.0.2", False)])
    def test_only_the_26_image_is_pointed_at_its_own_templates(self, project, version, set_):
        # 24.x bakes TEMPLATEFLOW_HOME in; overriding it would hide its templates.
        path = pipeline.advance_one(_config(project, version), "mriqc", "01", export_only=True)
        with open(path) as f:
            assert ("--env TEMPLATEFLOW_HOME=/home/mriqc/.cache/templateflow" in f.read()) is set_
        cmd = mriqc.build_mriqc_command("/b", "/o", "/w", "/c", mriqc_version=version)
        assert any("TEMPLATEFLOW_HOME" in part for part in cmd) is set_

    def test_the_board_says_why_the_files_do_not_count(self, project):
        _fill(project, _write_json)
        issues = [i for i in check_consistency(_config(project)) if i.check == "mriqc-format"]
        assert len(issues) == 1 and "not counted" in issues[0].message
        assert not [
            i for i in check_consistency(_config(project, "24.0.2")) if i.check == "mriqc-format"
        ]


class TestLoader:
    def test_the_two_formats_load_to_the_same_table(self, tmp_path):
        tables = {}
        for version, write in WRITERS.items():
            root = tmp_path / version
            write(root / "sub-01" / "func", "sub-01_task-rest_bold", tsnr=41.5, size_t=10)
            tables[version] = qc.load_mriqc_metrics(root, "bold")
        for df in tables.values():
            assert df[["sub", "task", "tsnr", "size_t"]].to_dict("records") == [
                {"sub": "01", "task": "rest", "tsnr": 41.5, "size_t": 10}
            ]
        assert tables["24.0.2"].loc[0, "_mriqc_version"] == V24
        assert tables["26.1.1"].loc[0, "_mriqc_version"] == "26.1.1"

    def test_a_mixed_tree_shows_one_version_and_counts_the_rest(self, tmp_path):
        for run in (1, 2):
            _write_json(tmp_path / "sub-01" / "func", f"sub-01_task-rest_run-{run}_bold", tsnr=1.0)
        _write_parquet(tmp_path / "sub-01" / "func", "sub-01_task-rest_run-1_bold", tsnr=2.0)
        with pytest.warns(RuntimeWarning, match="mixes two MRIQC versions"):
            df = qc.load_mriqc_metrics(tmp_path, "bold")
        assert df["tsnr"].tolist() == [2.0]
        assert df.attrs["other_version"] == 2

    def test_an_unreadable_file_is_named(self, tmp_path):
        func = tmp_path / "sub-01" / "func"
        _write_parquet(func, "sub-01_task-rest_run-1_bold", tsnr=2.0)
        (func / "sub-01_task-rest_run-2_bold+iqms.parquet").write_text("truncated")
        with pytest.warns(RuntimeWarning, match="could not be read"):
            df = qc.load_mriqc_metrics(tmp_path, "bold")
        assert len(df) == 1
        assert df.attrs["unreadable"][0].startswith("sub-01_task-rest_run-2_bold+iqms.parquet")

    def test_a_missing_sidecar_costs_only_the_version(self, tmp_path):
        _write_parquet(tmp_path, "sub-01_task-rest_bold", tsnr=2.0)
        (tmp_path / "sub-01_task-rest_bold+iqms.json").unlink()
        df = qc.load_mriqc_metrics(tmp_path, "bold")
        assert df.loc[0, "tsnr"] == 2.0 and df.loc[0, "_mriqc_version"] == ""


class TestDiffusionShells:
    """``snr_cc_shell1_*`` is the b0 again before 26.1.1, the first shell after."""

    SNR = {
        "snr_cc_shell0": 8.0,
        "snr_cc_shell1_worst": 1.0,  # lowest on purpose, so reading it shows
        "snr_cc_shell2_worst": 3.0,
        "snr_cc_shell3_worst": 2.0,
    }

    @pytest.mark.parametrize(
        ("write", "version", "expected"),
        [
            (_write_json, V24, 2.0),
            (_write_parquet, "26.1.0", 2.0),  # parquet, but not yet renumbered
            (_write_parquet, "26.1.1", 1.0),
            (_write_parquet, "", 2.0),
        ],
    )
    def test_the_files_own_version_decides(self, tmp_path, write, version, expected):
        directory = tmp_path / "mriqc" / "sub-01" / "ses-01" / "dwi"
        write(directory, "sub-01_ses-01_dir-AP_dwi", version=version, **self.SNR)
        row = qc_dwi.load_session_metrics(tmp_path / "mriqc", tmp_path / "qsiprep").iloc[0]
        assert row["snr_dwi_min"] == expected
        assert row["snr_b0_min"] == 8.0

    def test_a_mixed_tree_is_reported_through_the_session_table(self, tmp_path):
        directory = tmp_path / "mriqc" / "sub-01" / "ses-01" / "dwi"
        _write_json(directory, "sub-01_ses-01_dir-AP_dwi", **self.SNR)
        _write_parquet(directory, "sub-01_ses-01_dir-PA_dwi", **self.SNR)
        with pytest.warns(RuntimeWarning, match="mixes two"):
            df = qc_dwi.load_session_metrics(tmp_path / "mriqc", tmp_path / "qsiprep")
        assert df.loc[0, "n_mriqc_runs"] == 1
        assert df.attrs["other_version"] == 1
