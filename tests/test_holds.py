"""Project holds and the reviewed-config rule: one answer for board and launcher."""

import json

import pandas as pd
import pytest

import duckbrain.core.pipeline as P
from conftest import TOOL_VERSIONS
from duckbrain.config import USER_CONFIG_ENV, load_config, save_project_config, scaffold_project
from duckbrain.core.consistency import check_consistency
from duckbrain.core.conversion import is_unreviewed_config, save_dcm2bids_config
from duckbrain.core.holds import HoldsError


def _touch(path, content="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _config(holds=None, **conversion):
    config = {"paths": {}, "conversion": conversion, "containers": TOOL_VERSIONS}
    if holds is not None:
        config["holds"] = holds
    return config


@pytest.fixture
def project(tmp_path, monkeypatch):
    """sub-01 with two ingested sessions, and nothing real behind sbatch."""
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user.toml"))
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    for ses in ("01", "02"):
        _touch(proj / "sourcedata" / "sub-01" / f"ses-{ses}" / "dicom" / "0001.dcm")
    monkeypatch.setattr(P, "list_jobs", lambda **kw: [])
    monkeypatch.setattr(P, "job_history", lambda days=7: [])
    return proj


def _load(project, sections):
    save_project_config(
        str(project), {"project": {"name": "t"}, "containers": TOOL_VERSIONS, **sections}
    )
    return load_config(project_dir=str(project))


@pytest.mark.parametrize(
    ("holds", "stage", "session", "held"),
    [
        ({"sub-01": "why"}, "converted", "02", True),
        ({"sub-01": "why"}, "freesurfer", "02", True),
        ({"sub-01/ses-02": "why"}, "mriqc", "02", True),
        ({"sub-01/ses-02": "why"}, "mriqc", "01", False),
        # Runs once for the whole subject, so one session's hold does not reach it.
        ({"sub-01/ses-02": "why"}, "freesurfer", "02", False),
        ({"sub-01": {"stages": ["mriqc"], "reason": "why"}}, "mriqc", "01", True),
        ({"sub-01": {"stages": ["mriqc"], "reason": "why"}}, "fmriprep", "01", False),
        ({"sub-010": "why"}, "mriqc", "01", False),
        (None, "mriqc", "01", False),
    ],
)
def test_what_a_hold_covers(holds, stage, session, held):
    block = P.launch_block(_config(holds), stage, "01", session)
    assert (block is not None) is held
    if block:
        assert block.kind == "held" and "why" in block.reason


@pytest.mark.parametrize(
    "holds",
    [
        {"01": "no prefix"},
        {"sub-01/02": "no ses prefix"},
        {"sub-01": ""},
        {"sub-01": True},
        {"sub-01": {"stages": ["fmriprep"]}},
        {"sub-01": {"stages": ["fmri-prep"], "reason": "x"}},
        {"sub-01": {"stages": "fmriprep", "reason": "x"}},
        {"sub-01": {"stages": [], "reason": "x"}},
        {"sub-01": {"stage": ["fmriprep"], "reason": "x"}},
        {"sub-01/ses-01": {"stages": ["freesurfer"], "reason": "x"}},
        ["sub-01"],
    ],
)
def test_a_section_that_cannot_be_read_holds_every_unit(holds):
    """A misspelled hold that silently did nothing would be found out only after
    the jobs it was meant to stop had run."""
    with pytest.raises(HoldsError):
        P.project_holds(_config(holds))
    block = P.launch_block(_config(holds), "mriqc", "99", "")
    assert block is not None and "Nothing launches" in block.reason


def test_a_held_unit_is_refused_and_not_runnable(project, monkeypatch):
    monkeypatch.setattr(P, "submit_job", lambda *a, **kw: pytest.fail("submitted a held unit"))
    config = _load(project, {"holds": {"sub-01/ses-02": "aborted"}})
    for export in (False, True):
        with pytest.raises(P.PipelineError, match="aborted"):
            P.advance_one(config, "converted", "01", "02", export_only=export)

    row = pd.Series(
        {"subject": "01", "session": "02", "ingested": "complete", "converted": "missing"}
    )
    assert P.stage_ready(row, "converted", config)
    assert not P.stage_runnable(row, "converted", config)
    row["session"] = "01"
    assert P.stage_runnable(row, "converted", config)


def test_a_stage_whose_version_the_project_does_not_state_is_refused(project, monkeypatch):
    """The shipped default ran instead, and changed with the next duckbrain update."""
    monkeypatch.setattr(P, "submit_job", lambda *a, **kw: pytest.fail("submitted"))
    config = _load(project, {"containers": {"mriqc_version": "24.0.2"}})
    for export in (False, True):
        with pytest.raises(P.PipelineError, match="which fmriprep version"):
            P.advance_one(config, "fmriprep", "01", "01", export_only=export)
    assert P.launch_block(config, "fmriprep_fit", "01", "").kind == "unset"
    assert P.launch_block(config, "mriqc", "01", "01") is None
    # Not container stages; each checks its own settings.
    for stage in ("nordic", "gnc", "freesurfer"):
        assert P.launch_block(config, stage, "01", "01") is None
    # A hold is the project's own decision, and says more.
    held = _load(project, {"containers": {}, "holds": {"sub-01": "why"}})
    assert P.launch_block(held, "fmriprep", "01", "01").kind == "held"


def test_without_a_reviewed_config_nothing_converts_and_nothing_is_written(project, monkeypatch):
    monkeypatch.setattr(P, "submit_job", lambda *a, **kw: pytest.fail("submitted"))
    config = _load(project, {"conversion": {"require_reviewed_config": True}})
    with pytest.raises(P.PipelineError, match="no reviewed config"):
        P.advance_one(config, "converted", "01", "01")
    assert not list(project.rglob("dcm2bids_config.json"))

    path = project / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    save_dcm2bids_config({"descriptions": []}, path, generated=True)
    block = P.launch_block(config, "converted", "01", "01")
    assert block is not None and "nobody has reviewed" in block.reason

    save_dcm2bids_config(json.loads(path.read_text()), path)  # what Save Config does
    assert P.launch_block(config, "converted", "01", "01") is None
    # Only conversion asks for a config.
    assert P.launch_block(config, "mriqc", "01", "02") is None


def test_a_quoted_setting_is_refused_rather_than_guessed(project):
    config = _load(project, {"conversion": {"require_reviewed_config": "false"}})
    block = P.launch_block(config, "converted", "01", "01")
    assert block is not None and "without quotes" in block.reason


def test_an_automatically_generated_config_says_so(project, monkeypatch):
    import duckbrain.core.conversion as C

    monkeypatch.setattr(C, "generate_session_config", lambda *a, **kw: {"descriptions": []})
    monkeypatch.setattr(P, "submit_job", lambda *a, **kw: "1")
    config = _load(project, {"paths": {"containers_dir": str(project)}})
    P.advance_one(config, "converted", "01", "01")
    saved = project / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    assert is_unreviewed_config(saved)


def test_a_config_without_the_note_counts_as_reviewed(tmp_path):
    path = tmp_path / "c.json"
    path.write_text('{"descriptions": []}')
    assert not is_unreviewed_config(path)
    path.write_text("[]")
    assert not is_unreviewed_config(path)


def _checks(config):
    return {i.check: i for i in check_consistency(config)}


def test_the_board_reports_holds_that_do_nothing_or_cannot_be_read(project):
    assert "holds" not in _checks(_load(project, {"holds": {"sub-01": "why"}}))
    unmatched = _checks(_load(project, {"holds": {"sub-02": "why"}}))["holds"]
    assert unmatched.severity == "warning" and "sub-02" in unmatched.message
    broken = _checks(_load(project, {"holds": {"sub 01": "why"}}))["holds"]
    assert broken.severity == "error"


def test_units_converted_unreviewed_are_reported_only_where_review_is_required(project):
    _touch(project / "sub-01" / "ses-01" / "anat" / "sub-01_ses-01_T1w.nii.gz")
    path = project / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    save_dcm2bids_config(
        {"descriptions": [{"datatype": "anat", "suffix": "T1w"}]}, path, generated=True
    )
    assert "config-review" not in _checks(_load(project, {}))
    config = _load(project, {"conversion": {"require_reviewed_config": True}})
    assert "sub-01" in _checks(config)["config-review"].message
