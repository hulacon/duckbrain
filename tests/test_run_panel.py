"""Running a step from its panel: who can be launched, again or not, and exporting."""

from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from conftest import TOOL_VERSIONS, page_path
from duckbrain.config import USER_CONFIG_ENV, load_config, save_project_config, scaffold_project
from duckbrain.core import pipeline
from duckbrain.core.pipeline import PipelineError, advance_one
from duckbrain.core.qc import decisions_dir, save_decision
from duckbrain.core.recipe import RECIPE_FILE
from duckbrain.gui import run_panel
from duckbrain.gui.step_settings import given
from duckbrain.gui.tally import Tally, review_tally, tally
from duckbrain.slurm import monitor

PAGE = page_path("src/duckbrain/gui/views/0a_Pipeline.py")
QUEUE_HEADROOM = run_panel.queue_headroom  # the fixture answers for it elsewhere


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Three converted subjects; MRIQC is finished for the first."""
    st.cache_data.clear()
    monkeypatch.setattr(monitor, "known_partitions", lambda: set())
    monkeypatch.setattr(run_panel, "queue_headroom", lambda *a: "")
    proj, images = tmp_path / "proj", tmp_path / "containers"
    images.mkdir()
    for key, version in TOOL_VERSIONS.items():
        (images / f"{key.removesuffix('_version')}-{version}.sif").touch()
    (tmp_path / "license.txt").touch()
    scaffold_project(str(proj))
    paths = {"containers_dir": str(images), "fs_license": str(tmp_path / "license.txt")}
    save_project_config(
        str(proj), {"project": {"name": "t"}, "containers": TOOL_VERSIONS, "paths": paths}
    )
    for sub in ("01", "02", "03"):
        func = proj / f"sub-{sub}/func"
        func.mkdir(parents=True)
        (func / f"sub-{sub}_task-rest_bold.nii.gz").write_text("x")
    done = proj / "derivatives/mriqc/sub-01/func"
    done.mkdir(parents=True)
    (done / "sub-01_task-rest_bold.json").write_text("{}")
    monkeypatch.setenv("DUCKBRAIN_PROJECT_DIR", str(proj))
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))
    return proj


@pytest.fixture
def sent(monkeypatch):
    """Units the panel launches, in place of launching them."""
    calls = []

    def record(config, stage, sub, ses="", *, export_only=False, **params):
        if sub == "03":
            raise PipelineError("no license")
        calls.append((stage, sub, export_only, params))
        return f"/logs/{stage}_{sub}.sbatch" if export_only else "1"

    monkeypatch.setattr(run_panel, "advance_one", record)
    return calls


def _open(step):
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["_map_selected"] = step
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _row(sub, stage="complete", job="", ses="", **more):
    row = {"subject": sub, "session": ses, "converted": "complete", "converted_job": ""}
    return {**row, "mriqc": stage, "mriqc_job": job, **more}


def test_units_are_sorted_by_what_can_be_done_with_them(project):
    config = load_config(project_dir=str(project))
    config["holds"] = {"sub-06": "waiting"}
    matrix = pd.DataFrame(
        [
            _row("01"),
            _row("02", "partial", "failed"),
            _row("03", "missing", "running"),
            _row("04", "missing", converted="partial"),
            _row("05", "n/a"),
            _row("06", "missing"),
        ]
    )
    units = run_panel.sort_units(matrix, "mriqc", config)
    assert units.ready == units.failed == [("02", "")]
    assert (units.active, units.waiting) == ([("03", "")], [("04", "")])
    assert [u for held in units.blocked.values() for u in held] == [("06", "")]
    assert not units.finished
    assert run_panel.sort_units(matrix, "mriqc", config, again=True).finished == [("01", "")]


def test_a_stage_with_one_job_per_subject_offers_each_subject_once(project):
    config = load_config(project_dir=str(project))
    rows = [_row("01", ses=s, freesurfer="missing", freesurfer_job="") for s in ("01", "02")]
    assert run_panel.sort_units(pd.DataFrame(rows), "freesurfer", config).ready == [("01", "")]


def test_everything_listed_is_run_and_a_refusal_is_shown(project, sent):
    at = _open("mriqc")
    assert at.button(key="_run_mriqc").disabled, "nothing is chosen yet"
    assert at.multiselect(key="_run_units_mriqc").options == ["sub-02", "sub-03"]
    at.checkbox(key="_run_all_mriqc_False").check().run()
    at.button(key="_run_mriqc").click().run()
    assert not at.exception
    assert sent == [("mriqc", "02", False, {})]
    assert any("sub-03: no license" in e.value for e in at.error)


def test_a_finished_subject_is_run_again_only_when_asked_for(project, sent):
    at = _open("mriqc")
    at.checkbox(key="_run_again_mriqc").check().run()
    at.multiselect(key="_run_units_mriqc").select("sub-01").run()
    assert any("writes over the results of 1 finished" in w.value for w in at.warning)
    at.button(key="_run_mriqc").click().run()
    assert sent == [("mriqc", "01", False, {})]


def test_a_step_that_would_not_redo_anything_does_not_offer_to(project):
    save_project_config(str(project), {"nordic": {"use_nordic": True}})
    at = _open("nordic")
    assert not [c for c in at.checkbox if "again" in c.label]
    assert any("skips runs it has already denoised" in c.value for c in at.caption)


def test_exporting_gives_the_commands_to_submit(project, sent):
    at = _open("fmriprep")
    at.multiselect(key="_run_units_fmriprep").select("sub-02").run()
    at.checkbox(key="_run_anat_only").check().run()
    at.button(key="_export_fmriprep").click().run()
    assert sent == [("fmriprep", "02", True, {"anat_only": True, "use_derivatives": False})]
    assert any(c.value == "sbatch /logs/fmriprep_02.sbatch" for c in at.code)


def test_an_exported_job_records_its_recipe_too(project):
    """Nothing of duckbrain's runs when somebody submits it by hand."""
    config = load_config(project_dir=str(project))
    script = advance_one(config, "mriqc", "02", export_only=True)
    assert Path(script).is_file()
    assert (project / "derivatives/mriqc" / RECIPE_FILE).is_file()


def test_the_map_says_what_a_step_is_given(project):
    save_project_config(
        str(project),
        {"fmriprep": {"output_spaces": ["T1w", "fsaverage6"], "extra_flags": "--dummy-scans 2"}},
    )
    line, everything = given(load_config(project_dir=str(project)), "fmriprep")
    assert line == "--dummy-scans 2"
    assert "Output spaces: T1w fsaverage6" in everything.splitlines()
    assert f"Version: {TOOL_VERSIONS['fmriprep_version']}" in everything.splitlines()


def test_a_full_queue_stops_the_rest(project, monkeypatch):
    """That refusal meets every job after it too, so trying them only makes copies."""

    def refuse(config, stage, sub, ses="", **kw):
        raise RuntimeError("sbatch: error: QOSMaxSubmitJobPerUserLimit")

    monkeypatch.setattr(run_panel, "advance_one", refuse)
    at = _open("mriqc")
    at.checkbox(key="_run_all_mriqc_False").check().run()
    at.button(key="_run_mriqc").click().run()
    (error,) = [e.value for e in at.error if "could not be submitted" in e.value]
    assert error.count("QOSMaxSubmitJobPerUserLimit") == 1
    assert "sub-03: not tried" in error


@pytest.mark.parametrize(
    ("limit", "owner", "refused"),
    [(3, "me", True), (3, "labmate", False), (None, "me", False)],
)
def test_the_queue_limit_counts_only_your_own_jobs(project, monkeypatch, limit, owner, refused):
    """The limit is per user, and a project account lists labmates' jobs too. No
    answer about the limit is not the same as no room."""
    from duckbrain.config import project_job_comment

    save_project_config(str(project), {"slurm": {"account": "lab"}})
    tag = project_job_comment(load_config(project_dir=str(project)))
    jobs = [
        monitor.JobInfo(
            job_id=str(i), name=f"x_{i}", state="RUNNING", partition="c", user=owner, comment=tag
        )
        for i in range(3)
    ]
    monkeypatch.setattr(run_panel, "queue_headroom", QUEUE_HEADROOM)
    monkeypatch.setattr(pipeline, "list_jobs", lambda **kw: jobs)
    monkeypatch.setattr(pipeline, "job_history", lambda **kw: [])
    monkeypatch.setattr(monitor, "current_user", lambda: "me")
    monkeypatch.setattr(monitor, "submit_limit", lambda **kw: limit)
    at = _open("mriqc")
    at.checkbox(key="_run_all_mriqc_False").check().run()
    assert at.button(key="_run_mriqc").disabled is refused
    assert any("at most 0 of these 2" in w.value for w in at.warning) is refused


def test_a_unit_picked_on_status_is_ready_to_run(project, sent):
    """Status picks it and opens this page. One that can't be run now is dropped."""
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["_map_selected"] = "mriqc"
    at.session_state["_run_units_mriqc"] = ["sub-02", "sub-01"]
    at.run()
    assert not at.exception
    assert at.multiselect(key="_run_units_mriqc").value == ["sub-02"]
    assert sent == [], "opening the page starts nothing"
    at.button(key="_run_mriqc").click().run()
    assert sent == [("mriqc", "02", False, {})]


# ---- every panel is laid out alike ----


@pytest.mark.parametrize("step", ["ingested", "converted", "bids", "mriqc", "fmriprep", "review"])
def test_every_step_has_settings_actions_and_details(project, step):
    """The same three places on every step, and red only on what submits jobs."""
    at = _open(step)
    assert [m.value for m in at.markdown if m.value.startswith("####")] == [
        "#### Settings and files",
        "#### Actions",
    ]
    assert at.button(key="_go_details").label == "Subject-level details"
    red = [b.key for b in at.button if b.proto.type == "primary"]
    assert red in ([], [f"_run_{step}"])


def test_details_open_status_narrowed_to_the_step(project):
    at = _open("mriqc")
    at.button(key="_go_details").click().run()
    assert at.session_state["board_steps"] == ["mriqc"]

    board = AppTest.from_file(
        page_path("src/duckbrain/gui/views/0_Project_Status.py"), default_timeout=60
    )
    board.session_state["board_steps"] = ["mriqc"]
    board.session_state["board_unfinished"] = False
    board.run()
    assert not board.exception
    assert [m.label for m in board.metric] == ["MRIQC"]
    rows = [m.value for m in board.markdown if m.value.startswith("sub-")]
    assert rows == ["sub-01", "sub-02", "sub-03"], "finished subjects are listed too"


def test_converting_again_writes_over_what_is_there(project, sent, monkeypatch):
    for sub in ("01", "02"):
        scan = project / f"sourcedata/sub-{sub}/dicom/0001.dcm"
        scan.parent.mkdir(parents=True)
        scan.write_text("x")
    at = _open("converted")
    at.checkbox(key="_run_again_converted").check().run()
    at.multiselect(key="_run_units_converted").select("sub-01").run()
    at.button(key="_run_converted").click().run()
    assert sent == [("converted", "01", False, {"force": True})]


# ---- counting ----


def test_every_unit_is_counted_once(project):
    config = load_config(project_dir=str(project))
    config["holds"] = {"sub-06": "waiting"}
    matrix = pd.DataFrame(
        [
            _row("01"),
            _row("02", "partial", "failed"),
            _row("03", "missing", "running"),
            _row("04", "partial"),
            _row("05", "n/a"),
            _row("06", "missing"),
        ]
    )
    n = tally(matrix, "mriqc", config)
    assert n == Tally(done=1, missing=1, partial=1, running=1, failed=1, held=1)
    assert n.total == 5
    assert n.in_full() == "1 done, 1 missing (1 partly done), 1 running, 1 failed, 1 held"


def test_a_review_counts_runs_a_person_decided_on(project):
    config = load_config(project_dir=str(project))
    func = project / "derivatives/mriqc/sub-01/func"
    (func / "sub-01_task-rest_run-2_bold.json").write_text("{}")
    assert review_tally(config) == Tally(done=0, missing=2)
    folder = decisions_dir(config)
    save_decision(folder, "sub-01_task-rest_bold", "keep", reviewer="Jane")
    save_decision(folder, "sub-01_task-rest_run-2_bold", "pending", automated=True)
    assert review_tally(config) == Tally(done=1, missing=1)
