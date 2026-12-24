"""Smoke/interaction tests for the Project Status page (the pipeline cockpit).

The board is an actionable grid: each (unit, stage) cell is a status icon that
upgrades to a popover when it has an action — a play icon to launch (keys ``runbtn_*``),
a failed cell to view the SLURM log + re-run a failed stage (``rerun_*`` / ``dl_*``), and a
per-column header popover for bulk (``bulk_run_<stage>`` / ``bulk_confirm_<stage>``).

A cell popover computes its body **only while open** (`#42.2`), so a test that
wants what is inside one opens it first — :func:`_open_cell`, which writes the
open flag Streamlit parks in session state under the popover's key. That is the
same channel the browser uses, and it is why the flag doubles as the assertion
that a cell offered a popover at all: a gated cell registers no key.
"""

import os

import pytest
from streamlit.testing.v1 import AppTest

import duckbrain.core.pipeline as P
from conftest import TOOL_VERSIONS, page_path
from duckbrain.config import USER_CONFIG_ENV, save_project_config, scaffold_project
from duckbrain.slurm.monitor import JobInfo

PAGE = page_path("src/duckbrain/gui/views/0_Project_Status.py")


def _touch(path, content="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _btn_keys(at):
    return {b.key for b in at.button if b.key}


def _markdowns(at):
    return [m.value for m in at.markdown]


def _cell_key(stage, subject, session=""):
    return f"cellpop_{stage}_{subject}_{session}"


def _open_bulk(at, stage):
    """Rerun with a column header's bulk popover open — same rule as _open_cell."""
    key = f"bulkpop_{stage}"
    assert key in at.session_state, f"no bulk popover on the {stage} column"
    at.session_state[key] = True
    return at.run()


def _open_cell(at, stage, subject, session=""):
    """Rerun with one board cell's popover open.

    **Call it before every run that needs the body**, not once. A browser sends
    the popover's open flag back with each interaction; AppTest models no
    popover element, so the flag is a plain session-state write that survives
    exactly one run — a click inside an open cell would otherwise land on a run
    where the cell had closed again. So the shape for interacting is
    ``at.button(...).click()`` followed by ``_open_cell(...)``, which supplies
    both the flag and the rerun.
    """
    key = _cell_key(stage, subject, session)
    assert key in at.session_state, f"no popover on the {stage} cell for sub-{subject}"
    at.session_state[key] = True
    return at.run()


@pytest.fixture
def project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    # Never read the developer's real ~/.config/duckbrain — it names a
    # containers_dir that exists on Talapas and on no CI runner, so a test that
    # inherited it would assert a property of the machine and pass here while
    # failing there. That is exactly how the validator tests broke the build for
    # four commits. `test_config.py` and `test_setup_page.py` already do this.
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))
    scaffold_project(str(proj))
    # sub-01: ingested + converted (so fmriprep/mriqc are runnable); sub-02: ingested only.
    _touch(proj / "sourcedata" / "sub-01" / "dicom" / "0001.dcm")
    _touch(proj / "sourcedata" / "sub-02" / "dicom" / "0001.dcm")
    _touch(proj / "sub-01" / "anat" / "sub-01_T1w.nii.gz")
    save_project_config(str(proj), {"project": {"name": "test"}, "containers": TOOL_VERSIONS})
    os.environ["DUCKBRAIN_PROJECT_DIR"] = str(proj)
    # Deterministic: no real SLURM state unless a test says otherwise.
    monkeypatch.setattr(P, "list_jobs", lambda: [])
    monkeypatch.setattr(P, "job_history", lambda days=7: [])
    yield proj
    os.environ.pop("DUCKBRAIN_PROJECT_DIR", None)


def test_page_renders_board(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert {"Ingested", "Converted", "fMRIPrep", "MRIQC"} <= set(labels)
    # Both units render as rows in the grid (row label is a markdown cell).
    mds = _markdowns(at)
    assert "sub-01" in mds and "sub-02" in mds


def test_only_incomplete_filter_present_and_default_on(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    filt = [c for c in at.checkbox if "unfinished" in c.label][0]
    assert filt.value is True  # on by default so the board shows what needs action
    # Both fixture units are incomplete → shown; toggling off must not error.
    assert "sub-02" in _markdowns(at)
    filt.set_value(False).run()
    assert not at.exception
    assert "sub-02" in _markdowns(at)


def _all_complete(monkeypatch):
    """Survey for real, then mark every stage complete — the finished project."""
    real = P.survey_live

    def survey(config, with_jobs=False):
        matrix, jobs = real(config, with_jobs=True)
        from duckbrain.core.surveyor import stage_columns

        for stage in stage_columns(config):
            matrix[stage] = "complete"
        return (matrix, jobs) if with_jobs else matrix

    monkeypatch.setattr(P, "survey_live", survey)


def test_a_finished_project_points_at_qc(project, monkeypatch):
    """F31: with every stage done, the board hid itself and the next step (QC)
    was named nowhere on the page."""
    _all_complete(monkeypatch)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("complete across all stages" in s.value for s in at.success)
    captions = [c.value for c in at.caption]
    assert any("Next: review each run's quality in QC" in c for c in captions)


def test_the_full_pages_list_includes_qc(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("QC (review each run's quality)" in c.value for c in at.caption)


def test_the_full_pages_list_links_every_grouped_page(project):
    """F40: dropdown items come last in the Tab order, so each grouped page
    needs an in-page link; Ingestion had none."""
    from duckbrain.gui.app import _BIDS_PAGES, _QC_PAGES

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    captions = " | ".join(c.value for c in at.caption)
    for title in ("Ingestion", "Conversion", "Project", "QC (review", "QC Inspect"):
        assert title in captions, title
    assert len(_BIDS_PAGES) + len(_QC_PAGES) == 5  # a new grouped page needs a link above


def test_the_board_paginates_past_fifty_units(project, monkeypatch):
    """`#42.6`: a row is a whole `st.columns` of popovers, so several hundred of
    them per refresh is the board's own cost. The `only_incomplete` filter is no
    help precisely mid-study, when most rows *are* incomplete."""
    for i in range(3, 60):
        _touch(project / "sourcedata" / f"sub-{i:02d}" / "dicom" / "0001.dcm")

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception

    rows = [m for m in _markdowns(at) if m.startswith("sub-")]
    assert len(rows) == 50, f"rendered {len(rows)} unit rows"
    assert any("of 59" in c.value for c in at.caption)

    at.number_input(key="board_page").set_value(2).run()
    rest = [m for m in _markdowns(at) if m.startswith("sub-")]
    assert len(rest) == 9
    assert "sub-59" in rest


def test_a_small_project_gets_no_pagination_control(project):
    """Every project duckbrain has been dogfooded on is this one."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not [n for n in at.number_input if n.key == "board_page"]


def test_bulk_still_covers_every_unit_and_not_just_the_page(project, monkeypatch):
    """`runnable_by_stage` is built from the full matrix before pagination — a
    column's "run all" that quietly meant "run this page" is exactly the silent
    degrade the project forbids."""
    calls = []
    monkeypatch.setattr(
        P,
        "advance_one",
        lambda config, stage, subject, session="", **kw: calls.append(subject) or "J",
    )
    for i in range(3, 60):
        _touch(project / "sourcedata" / f"sub-{i:02d}" / "dicom" / "0001.dcm")

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    at.button(key="bulk_run_converted").click()
    _open_bulk(at, "converted")

    assert len(calls) == 58, f"bulk submitted {len(calls)} of 58 runnable units"


def test_the_refresh_cadence_follows_whether_this_project_has_jobs_queued(project, monkeypatch):
    """`#42.6`: a refresh is a full survey plus a squeue and a sacct call, and
    with nothing in the queue nothing it measures can change by itself. The
    interval is fixed when the fragment is decorated, so what is asserted here is
    the flag that selects it on the next run."""
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.checkbox(key="auto_refresh").set_value(True).run()
    assert at.session_state["cockpit_jobs_live"] is False

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "55123")
    monkeypatch.setattr(
        P,
        "list_jobs",
        lambda: [JobInfo(job_id="55123", name="fmriprep_01", state="RUNNING", partition="c")],
    )
    at.run()
    assert at.session_state["cockpit_jobs_live"] is True


def test_empty_project_shows_guidance(tmp_path, monkeypatch):
    proj = tmp_path / "empty"
    scaffold_project(str(proj))
    save_project_config(str(proj), {"project": {"name": "empty"}})
    os.environ["DUCKBRAIN_PROJECT_DIR"] = str(proj)
    monkeypatch.setattr(P, "list_jobs", lambda: [])
    monkeypatch.setattr(P, "job_history", lambda days=7: [])
    try:
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        assert not at.exception
        assert any("No subjects found" in i.value for i in at.info)
    finally:
        os.environ.pop("DUCKBRAIN_PROJECT_DIR", None)


def test_cells_offer_runnable_next_steps(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    # sub-01 is converted → fmriprep runnable; sub-02 not converted → converted runnable.
    # A runnable cell is a popover; a complete or gated one is a plain icon, so the
    # registered keys say which cells carry an action without opening any of them.
    assert _cell_key("fmriprep", "01") in at.session_state
    assert _cell_key("converted", "02") in at.session_state
    assert _cell_key("converted", "01") not in at.session_state, "complete cell offered an action"
    # Closed, so nothing inside has run yet.
    assert "runbtn_fmriprep_01_" not in _btn_keys(at)

    _open_cell(at, "fmriprep", "01")
    assert "runbtn_fmriprep_01_" in _btn_keys(at)


def test_cell_run_button_invokes_advance_one(project, monkeypatch):
    calls = {}

    def fake_advance(config, stage, subject, session="", *, export_only=False, **params):
        calls.update(stage=stage, subject=subject, session=session, params=params)
        return "JOB1"

    monkeypatch.setattr(P, "advance_one", fake_advance)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    # The sub-01 fmriprep cell's popover run button.
    _open_cell(at, "fmriprep", "01")
    at.button(key="runbtn_fmriprep_01_").click()
    _open_cell(at, "fmriprep", "01")
    assert not at.exception
    assert calls["stage"] == "fmriprep"
    assert calls["subject"] == "01"
    assert calls["session"] == ""
    # fMRIPrep params are threaded through from the popover widgets.
    assert "nprocs" in calls["params"] and "output_spaces" in calls["params"]


def test_column_bulk_run_gated_by_confirm(project, monkeypatch):
    calls = []

    def fake_advance(config, stage, subject, session="", *, export_only=False, **params):
        calls.append((stage, subject, session))
        return "J"

    monkeypatch.setattr(P, "advance_one", fake_advance)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    # The 'converted' column header bulk popover: only sub-02 is ready.
    _open_bulk(at, "converted")
    assert at.button(key="bulk_run_converted").disabled  # gated until confirmed
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    assert not at.button(key="bulk_run_converted").disabled
    at.button(key="bulk_run_converted").click()
    _open_bulk(at, "converted")
    assert not at.exception
    assert ("converted", "02", "") in calls


def test_bulk_reports_one_row_per_unit_and_stops_at_a_full_queue(project, monkeypatch):
    """`#42.4`: the loop is blocking and sequential — one sbatch per unit — so at
    100 subjects it froze the GUI for a minute with nothing on screen, and a
    rejection halfway rendered as a pile of separate errors saying the same
    thing. It reports per unit now, and a full queue stops it: that rejection
    refuses every remaining job too, so continuing only makes copies of it."""
    import duckbrain.slurm.monitor as M

    # Two units ready to convert, so there is a "remaining" to not attempt.
    _touch(project / "sourcedata" / "sub-03" / "dicom" / "0001.dcm")

    def refusing(config, stage, subject, session="", *, export_only=False, **params):
        raise RuntimeError("sbatch: error: QOSMaxSubmitJobPerUserLimit")

    monkeypatch.setattr(P, "advance_one", refusing)
    monkeypatch.setattr(M, "submit_limit", lambda **kw: None)  # preflight can't ask

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    at.button(key="bulk_run_converted").click()
    _open_bulk(at, "converted")
    assert not at.exception

    rows = [df.value for df in at.dataframe if "result" in getattr(df.value, "columns", [])]
    assert rows, "no per-unit result table"
    results = rows[0]["result"].tolist()
    assert sum("QOSMaxSubmitJobPerUserLimit" in r for r in results) == 1, (
        "one rejection was reported once per unit"
    )
    assert any("not attempted" in r for r in results)


def test_bulk_is_refused_when_the_queue_has_no_room(project, monkeypatch):
    """A silently-degrading option is worse than one that fails: submitting 2
    into 1 slot of headroom means a partial run reported as an error pile."""
    import duckbrain.slurm.monitor as M

    _touch(project / "sourcedata" / "sub-03" / "dicom" / "0001.dcm")
    monkeypatch.setattr(M, "submit_limit", lambda **kw: 1)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    assert any("at most" in e.value and "queued" in e.value for e in at.error)
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    assert at.button(key="bulk_run_converted").disabled, "confirmed past a known-full queue"


def test_bulk_says_nothing_when_the_limit_cannot_be_asked(project, monkeypatch):
    """No accounting database, no SLURM, or a site that sets no limit. Unknown
    is not zero headroom — the button must stay live."""
    import duckbrain.slurm.monitor as M

    monkeypatch.setattr(M, "submit_limit", lambda **kw: None)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    assert not at.button(key="bulk_run_converted").disabled


def test_submission_log_panel_renders(project):
    # Pre-seed the durable log; the cockpit should surface it.
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "999001")

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any((df.value.astype(str) == "999001").any().any() for df in at.dataframe)


def test_consistency_warning_panel_renders(project):
    # use_nordic on, but the fMRIPrep derivative was generated from raw data —
    # check_consistency should flag it and the cockpit should surface the warning.
    import json

    from duckbrain.config import save_project_config

    save_project_config(str(project), {"project": {"name": "test"}, "nordic": {"use_nordic": True}})
    deriv = project / "derivatives" / "fmriprep"
    deriv.mkdir(parents=True, exist_ok=True)
    (deriv / "dataset_description.json").write_text(
        json.dumps(
            {
                "Name": "fMRIPrep",
                "GeneratedBy": [{"Name": "fMRIPrep", "Version": "24.1.1"}],
                "DatasetLinks": {"raw": str(project)},  # raw = project root, not the nordic tree
            }
        )
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("config-vs-provenance" in w.value for w in at.warning)


def test_no_consistency_warning_when_clean(project):
    # The stock fixture project has no derivatives → nothing to contradict.
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert not any("provenance" in w.value.lower() for w in at.warning)


def test_running_cell_links_to_job_with_detail(project, monkeypatch):
    # A running job, recorded in the durable log so the cell can reference its id.
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "55123")
    monkeypatch.setattr(
        P,
        "list_jobs",
        lambda: [
            JobInfo(
                job_id="55123",
                name="fmriprep_01",
                state="RUNNING",
                partition="c",
                nodes="n0042",
                time_used="00:12:03",
            )
        ],
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    _open_cell(at, "fmriprep", "01")
    # The cell popover references the exact job with live detail…
    caps = [c.value for c in at.caption]
    assert any("55123" in c for c in caps)
    assert any("n0042" in c for c in caps)  # live node from squeue
    # …and there is no launch action for sub-01 fmriprep (no double-submit).
    assert "runbtn_fmriprep_01_" not in _btn_keys(at)


def test_running_cell_cancel_gated_and_invokes_scancel(project, monkeypatch):
    import duckbrain.slurm.monitor as M
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "55123")
    monkeypatch.setattr(
        P,
        "list_jobs",
        lambda: [JobInfo(job_id="55123", name="fmriprep_01", state="RUNNING", partition="c")],
    )
    cancelled = {}
    monkeypatch.setattr(M, "cancel_job", lambda jid: cancelled.setdefault("id", jid))

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    _open_cell(at, "fmriprep", "01")
    # Cancel is gated until the confirm box is ticked…
    assert at.button(key="cancel_fmriprep_01_").disabled
    at.checkbox(key="cancelchk_fmriprep_01_").set_value(True)
    _open_cell(at, "fmriprep", "01")
    assert not at.button(key="cancel_fmriprep_01_").disabled
    at.button(key="cancel_fmriprep_01_").click()
    _open_cell(at, "fmriprep", "01")
    assert not at.exception
    assert cancelled.get("id") == "55123"


def test_a_labmates_job_shows_its_owner_and_offers_no_cancel(project, monkeypatch):
    """The board sees every member's jobs on the project's account; scancel only
    works on your own, so another member's job says whose it is instead."""
    from duckbrain.config import load_config, project_job_comment, save_project_config

    save_project_config(str(project), {"slurm": {"account": "lab"}})
    tag = project_job_comment(load_config(project_dir=str(project)))
    from duckbrain.core.pipeline import record_submission

    record_submission(load_config(project_dir=str(project)), "fmriprep", "01", "", "55124")
    monkeypatch.setenv("USER", "me")
    job = JobInfo(
        job_id="55124",
        name="fmriprep_01",
        state="RUNNING",
        partition="c",
        user="alice",
        comment=tag,
    )
    monkeypatch.setattr(P, "list_jobs", lambda **kw: [job])
    monkeypatch.setattr(P, "job_history", lambda days=7, **kw: [])

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    _open_cell(at, "fmriprep", "01")
    caps = [c.value for c in at.caption]
    assert any("by alice" in c for c in caps)
    assert any("Only they can cancel" in c for c in caps)
    assert "cancel_fmriprep_01_" not in _btn_keys(at)
    assert "runbtn_fmriprep_01_" not in _btn_keys(at)  # still no double launch


def test_all_jobs_panel_lists_orphan_jobs(project, monkeypatch):
    # A job whose name maps to no board cell must still appear in the all-jobs panel.
    monkeypatch.setattr(
        P,
        "list_jobs",
        lambda: [JobInfo(job_id="80001", name="some_manual_job", state="RUNNING", partition="c")],
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any((df.value.astype(str) == "80001").any().any() for df in at.dataframe)
    assert any((df.value.astype(str) == "some_manual_job").any().any() for df in at.dataframe)


def test_failed_cell_exposes_log_and_rerun(project, monkeypatch):
    # sub-01 fmriprep reported failed by SLURM, with a recorded job + log on disk.
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "77001")
    log_dir = project / "code" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "fmriprep_77001.out").write_text("boom: a distinctive failure line\n")
    # A failed state comes from sacct history (squeue lists only active jobs).
    monkeypatch.setattr(
        P,
        "job_history",
        lambda days=7: [JobInfo(job_id="77001", name="fmriprep_01", state="FAILED", partition="c")],
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    _open_cell(at, "fmriprep", "01")
    # The failed cell's popover surfaces the SLURM log tail…
    assert any("distinctive failure line" in c.value for c in at.code)
    # …and offers a re-run + a download of the log.
    keys = _btn_keys(at)
    assert "rerun_fmriprep_01_" in keys
    assert any(b.key == "dl_stdout_fmriprep_01_" for b in at.download_button if b.key)


def test_failed_cell_shows_stderr_even_when_stdout_is_not_empty(project, monkeypatch):
    """The popover chose `stdout or stderr`, so stderr appeared only when stdout
    was entirely empty — and fMRIPrep always writes a stdout banner. The reason
    the job died was unreachable from the cell reporting that it died."""
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "77002")
    log_dir = project / "code" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "fmriprep_77002.out").write_text("fMRIPrep starting: banner line\n")
    (log_dir / "fmriprep_77002.err").write_text("Traceback: the actual reason\n")
    monkeypatch.setattr(
        P,
        "job_history",
        lambda days=7: [JobInfo(job_id="77002", name="fmriprep_01", state="FAILED", partition="c")],
    )

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    _open_cell(at, "fmriprep", "01")

    rendered = [c.value for c in at.code]
    assert any("the actual reason" in c for c in rendered), "stderr was not shown"
    assert any("banner line" in c for c in rendered), "stdout was dropped instead"


def test_a_closed_cell_reads_no_logs_and_walks_no_derivatives(project, monkeypatch):
    """`#42.2`: the popover body is the expensive part of the board.

    Streamlit's default popover computes its content on every render and ships
    it closed, so a 100-subject board globbed and read SLURM logs for every
    running cell and walked the derivatives tree twice for every runnable
    fMRIPrep cell — all of it for content nobody had opened. Counted at the two
    filesystem calls rather than at a wall-clock number, which would only
    measure this machine.
    """
    import duckbrain.core.fmriprep as F
    import duckbrain.slurm.monitor as M
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "mriqc", "01", "", "88001")
    monkeypatch.setattr(
        P,
        "job_history",
        lambda days=7: [JobInfo(job_id="88001", name="mriqc_01", state="FAILED", partition="c")],
    )

    calls = []
    real_job_log, real_has_anat = M.job_log, F.has_anat_derivatives
    monkeypatch.setattr(
        M, "job_log", lambda *a, **k: (calls.append("job_log"), real_job_log(*a, **k))[1]
    )
    monkeypatch.setattr(
        F,
        "has_anat_derivatives",
        lambda *a, **k: (calls.append("has_anat"), real_has_anat(*a, **k))[1],
    )

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    # Both cells are on the board — one failed (log), one runnable (anat reuse).
    assert _cell_key("mriqc", "01") in at.session_state
    assert _cell_key("fmriprep", "01") in at.session_state
    assert calls == [], f"a closed popover did the work anyway: {calls}"

    _open_cell(at, "fmriprep", "01")
    assert "has_anat" in calls
    assert "job_log" not in calls, "opening one cell ran another cell's body"

    _open_cell(at, "mriqc", "01")
    assert "job_log" in calls


# ---- Declared expectations (TODO #16 Slice A) --------------------------------
#
# The declaration panel itself lives on the Project page and its display
# tests live with it (``test_project_page.py``). What stays pinned HERE is the
# reading side: the warnings a declaration drives render on this page, next to
# the board they judge.


def test_a_declared_shortfall_is_reported_in_the_warnings_panel(project):
    """sub-01 has one T1w and no BOLD, so a declaration asking for two runs of
    `rest` must produce a visible error on the cockpit."""
    save_project_config(
        str(project),
        {"expected": {"session": {"anat": {"T1w": 1}, "task": {"rest": 2}}}},
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception

    # A task absent entirely is an error, not a warning — and it must reach the UI
    # as one, since severity is only meaningful if the widget honours it.
    errors = [e.value for e in at.error]
    assert any("expected-task" in e and "sub-01" in e for e in errors)


def test_no_declaration_adds_no_warnings(project):
    """Opt-out at the display layer: a project that declares nothing must not
    gain a single new line on the page."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert not [e.value for e in at.error if "expected-" in e.value]
    assert not [w.value for w in at.warning if "expected-" in w.value]


# ---- Outcome checks panel ----


def test_the_outcome_panel_measures_nothing_until_the_button_is_pressed(project, monkeypatch):
    """Same constraint as the validator panel, for the checks that open image
    data and parse reports: the fragment re-runs every 30 s, and a render may
    only read the snapshot and a fingerprint of stats."""
    import duckbrain.core.checks as C

    calls = []

    def fake(config):
        calls.append("ran")
        return C.CheckSnapshot(ran_at="2026-08-16T00:00:00", fingerprint={}, issues=())

    monkeypatch.setattr(C, "run_expensive_checks", fake)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert calls == [], "the outcome checks ran on a plain render"

    at.run()  # a second render, standing in for an auto-refresh tick
    assert calls == [], "the outcome checks ran on a re-render"

    assert "outcome_checks_btn" in _btn_keys(at)
    at.button(key="outcome_checks_btn").click().run()
    assert not at.exception
    assert calls == ["ran"]
    # The relabelled expander must open on the result, not hide it (F32 walk).
    panel = [e for e in at.expander if "Outcome checks" in e.label]
    assert panel and panel[0].proto.expanded
    at.run()  # and close again on the next ordinary render
    assert not [e for e in at.expander if "Outcome checks" in e.label][0].proto.expanded


def test_a_persisted_snapshot_renders_with_its_staleness_confessed(project):
    """The snapshot is duckbrain's only state store, and this is the term of its
    admission: a cached verdict whose inputs moved must say so on screen, never
    pass as current."""
    import json as J

    snap = {
        "ran_at": "2026-08-16T10:00:00",
        "fingerprint": {"outcome-sdc": "9:9", "outcome-nordic": "9:9"},  # matches nothing
        "issues": [
            {
                "check": "outcome-sdc",
                "message": "sub-01: preprocessed uncorrected",
                "severity": "warning",
                "subject": "01",
                "stage": "fmriprep",
            }
        ],
    }
    path = project / "code" / "logs" / "checks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(J.dumps(snap))

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    warnings = [w.value for w in at.warning]
    assert any("preprocessed uncorrected" in w for w in warnings)
    assert any("Inputs have changed since" in w for w in warnings)


def test_a_clean_outcome_result_says_what_was_checked(project):
    """F32: "Nothing flagged" alone looked the same as having nothing to check."""
    import json as J

    snap = {
        "ran_at": "2026-10-07T10:00:00",
        "fingerprint": {},
        "issues": [],
        "checked": {"outcome-sdc": 6, "outcome-nordic": 0},
    }
    path = project / "code" / "logs" / "checks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(J.dumps(snap))

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    text = "\n".join(_markdowns(at))
    assert "6 finished fMRIPrep run(s) with a fieldmap checked, none flagged" in text
    assert "nothing to check yet (no NORDIC output(s))" in text
    captions = " ".join(c.value for c in at.caption)
    assert "sidecars it was given" not in captions
    assert "board grades what exists" not in captions


def test_a_queued_unit_is_counted_once_and_as_queued(project, monkeypatch):
    """One queued fMRIPrep unit used to read "1 running · 2 missing" in the
    rollup: queued called running, and the queued unit counted again as
    missing, while its own cell said queued."""
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    cfg = load_config(project_dir=str(project))
    record_submission(cfg, "fmriprep", "01", "", "55124")
    monkeypatch.setattr(
        P,
        "list_jobs",
        lambda: [
            JobInfo(
                job_id="55124",
                name="fmriprep_01",
                state="PENDING",
                partition="c",
                nodes="",
                time_used="0:00",
            )
        ],
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    caps = [c.value for c in at.caption]
    queued, missing = ":gray[:material/schedule:]", ":gray[:material/radio_button_unchecked:]"
    assert f"{queued} 1 queued · {missing} 1 missing" in caps
    assert not any("1 running" in c for c in caps)


# ---- audit 261202 F-33 ------------------------------------------------------


def test_a_subject_level_job_is_found_from_a_session_row(tmp_path, monkeypatch):
    """FreeSurfer is recorded under an empty session (advance_one drops it),
    but the popover looked it up under the row's session, so on a multi-session
    board the running recon showed no job id, log or Cancel."""
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import record_submission

    proj = tmp_path / "proj"
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "user_config.toml"))
    scaffold_project(str(proj))
    for ses in ("01", "02"):
        _touch(proj / "sourcedata" / "sub-01" / f"ses-{ses}" / "dicom" / "0001.dcm")
        _touch(proj / "sub-01" / f"ses-{ses}" / "anat" / f"sub-01_ses-{ses}_T1w.nii.gz")
    save_project_config(str(proj), {"project": {"name": "test"}, "containers": TOOL_VERSIONS})
    os.environ["DUCKBRAIN_PROJECT_DIR"] = str(proj)
    try:
        record_submission(load_config(project_dir=str(proj)), "freesurfer", "01", "", "77001")
        monkeypatch.setattr(
            P,
            "list_jobs",
            lambda: [JobInfo(job_id="77001", name="freesurfer_01", state="RUNNING", partition="c")],
        )
        monkeypatch.setattr(P, "job_history", lambda days=7: [])
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        _open_cell(at, "freesurfer", "01", "01")
        assert not at.exception
        assert any("job `77001`" in c.value for c in at.caption)
    finally:
        os.environ.pop("DUCKBRAIN_PROJECT_DIR", None)


def test_a_partial_bulk_run_keeps_its_failures_on_screen(project, monkeypatch):
    """One success triggers the rerun that refreshes the board, and that rerun
    threw away the per-unit table, so the units that failed were not named."""
    _touch(project / "sourcedata" / "sub-03" / "dicom" / "0001.dcm")

    def half(config, stage, subject, session="", *, export_only=False, **params):
        if subject == "03":
            raise RuntimeError("no dcm2bids config for sub-03")
        return "J1"

    monkeypatch.setattr(P, "advance_one", half)
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    at.checkbox(key="bulk_confirm_converted").set_value(True)
    _open_bulk(at, "converted")
    at.button(key="bulk_run_converted").click()
    _open_bulk(at, "converted")
    assert not at.exception
    tables = [df.value for df in at.dataframe if "result" in getattr(df.value, "columns", [])]
    assert tables, "the per-unit result table was lost to the rerun"
    assert any("no dcm2bids config for sub-03" in r for r in tables[0]["result"])


# ---- audit 261202 F-52.4 ----


def test_labmates_jobs_do_not_use_up_the_users_headroom(project, monkeypatch):
    """The submit limit is per user; with a project account the active list
    holds every labmate's jobs on it, which refused a bulk run with room."""
    import duckbrain.slurm.monitor as M
    from duckbrain.config import load_config, project_job_comment

    save_project_config(str(project), {"project": {"name": "test"}, "slurm": {"account": "lab"}})
    tag = project_job_comment(load_config(project_dir=str(project)))
    labmates = [
        JobInfo(
            job_id=str(i),
            name=f"other_{i}",
            state="RUNNING",
            partition="compute",
            user="labmate",
            comment=tag,
        )
        for i in range(5)
    ]
    monkeypatch.setattr(P, "list_jobs", lambda **kw: labmates)
    monkeypatch.setattr(P, "job_history", lambda **kw: [])
    monkeypatch.setattr(M, "current_user", lambda: "me")
    monkeypatch.setattr(M, "submit_limit", lambda **kw: 3)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_bulk(at, "converted")
    assert not at.exception
    assert not any("at most" in e.value for e in at.error)


def test_a_memory_setting_the_box_cannot_show_does_not_end_the_board(project):
    save_project_config(
        str(project),
        {"project": {"name": "test"}, "slurm": {"overrides": {"fmriprep": {"memory": "512M"}}}},
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_cell(at, "fmriprep", "01")
    assert not at.exception
    assert any("box starts at 1 GB" in w.value for w in at.warning)


def test_a_resolution_that_is_not_a_number_does_not_end_the_board(project):
    for name in ("sub-01_dwi.nii.gz", "sub-01_dwi.bval", "sub-01_dwi.bvec", "sub-01_dwi.json"):
        _touch(project / "sub-01" / "dwi" / name)
    save_project_config(
        str(project), {"project": {"name": "test"}, "qsiprep": {"output_resolution": "two"}}
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _open_cell(at, "qsiprep", "01")
    assert not at.exception
    assert any("output_resolution" in e.value for e in at.error)


# ---- the conversion check ----


def _bold(project, subject, name, shape):
    import nibabel as nib
    import numpy as np

    path = project / f"sub-{subject}" / "func" / f"sub-{subject}_{name}_bold.nii.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.Nifti1Image(np.zeros(shape, dtype="int16"), np.eye(4)).to_filename(str(path))


def test_a_failed_conversion_check_names_the_files_in_the_cell(project):
    from duckbrain.config import load_config
    from duckbrain.core.conversion_check import check_project

    _bold(project, "01", "task-x_run-1", (3, 3, 3, 4))
    _bold(project, "01", "task-x_run-2", (3, 3, 2))
    check_project(load_config(project_dir=str(project)))

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at = _open_cell(at, "converted", "01")
    assert not at.exception
    errors = [e.value for e in at.error]
    assert any("sub-01_task-x_run-2_bold.nii.gz is 3D" in e for e in errors)
    assert not any("run-1" in e for e in errors)


def test_a_job_that_failed_its_conversion_check_names_the_files_too(project, monkeypatch):
    """A fresh failure opens the job's popover, not the run one."""
    from duckbrain.config import load_config
    from duckbrain.core.conversion_check import check_project
    from duckbrain.core.pipeline import record_submission

    _bold(project, "01", "task-x_run-2", (3, 3, 2))
    config = load_config(project_dir=str(project))
    check_project(config)
    record_submission(config, "converted", "01", "", "77")
    job = JobInfo(job_id="77", name="dcm2bids_01", state="FAILED", partition="c")
    monkeypatch.setattr(P, "job_history", lambda days=7: [job])

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at = _open_cell(at, "converted", "01")
    assert not at.exception
    assert any("job `77`" in c.value for c in at.caption)
    assert any("run-2_bold.nii.gz is 3D" in e.value for e in at.error)


def test_an_unchecked_conversion_is_visible_until_the_button_checks_it(project):
    _bold(project, "01", "task-x", (3, 3, 2))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("1 conversion(s) not checked" in e.label for e in at.expander)
    assert any(
        "Not checked, so graded on the number of files only: sub-01" in c.value for c in at.caption
    )
    # sub-01 has converted by count, so its cell offers nothing to run.
    assert _cell_key("converted", "01") not in at.session_state

    at.button(key="outcome_checks_btn").click().run()
    assert not at.exception
    assert any("1 conversion(s) failed their check" in e.label for e in at.expander)
    assert not any("not checked" in e.label for e in at.expander)
    assert any("sub-01" in w.value and "is 3D" in w.value for w in at.warning)
    assert _cell_key("converted", "01") in at.session_state


def test_the_button_says_why_a_conversion_could_not_be_checked(project):
    _bold(project, "01", "task-x", (3, 3, 3, 4))
    save_project_config(str(project), {"conversion": {"min_bold_volumes": 0}})
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.button(key="outcome_checks_btn").click().run()
    assert not at.exception
    assert any("min_bold_volumes" in e.value for e in at.error)


# ---- filters, per-subject bulk and holds ------------------------------------


@pytest.fixture
def sessions(project, monkeypatch):
    """Two subjects, two sessions each, all ready to convert. Returns the calls."""
    import shutil

    shutil.rmtree(project / "sourcedata")
    shutil.rmtree(project / "sub-01")
    for sub in ("01", "02"):
        for ses in ("01", "02"):
            _touch(project / "sourcedata" / f"sub-{sub}" / f"ses-{ses}" / "dicom" / "0001.dcm")
    calls = []
    monkeypatch.setattr(
        P,
        "advance_one",
        lambda config, stage, subject, session="", **kw: (
            calls.append((stage, subject, session)) or "J"
        ),
    )
    return calls


def _bulk_convert(at, confirm_key="bulk_confirm_converted"):
    _open_bulk(at, "converted")
    at.checkbox(key=confirm_key).set_value(True)
    _open_bulk(at, "converted")
    at.button(key="bulk_run_converted").click()
    return _open_bulk(at, "converted")


def test_a_subject_filter_limits_what_run_all_submits(sessions):
    """The column button acted on every subject, whatever the operator was
    working on: one click could launch a whole project."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.multiselect(key="board_subjects").set_value(["02"]).run()
    assert not at.exception
    assert not any("sub-01" in m for m in _markdowns(at))

    _open_bulk(at, "converted")
    assert any("1 subject (sub-02), 2 session(s)" in m for m in _markdowns(at))
    _bulk_convert(at, "bulk_confirm_converted_sub-02")
    assert not at.exception
    assert sessions == [("converted", "02", "01"), ("converted", "02", "02")]


def test_a_tick_given_under_a_filter_does_not_arm_the_whole_project(sessions):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.multiselect(key="board_subjects").set_value(["02"]).run()
    _open_bulk(at, "converted")
    at.checkbox(key="bulk_confirm_converted_sub-02").set_value(True)
    _open_bulk(at, "converted")
    assert not at.button(key="bulk_run_converted").disabled

    at.multiselect(key="board_subjects").set_value([])
    _open_bulk(at, "converted")
    assert at.button(key="bulk_run_converted").disabled


def test_without_a_filter_run_all_still_covers_every_unit(sessions):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _bulk_convert(at)
    assert len(sessions) == 4


def test_the_stage_filter_shows_and_runs_only_units_unfinished_there(sessions, project):
    """`converted` done for one session: filtering on it leaves the other three."""
    _touch(project / "sub-01" / "ses-01" / "anat" / "sub-01_ses-01_T1w.nii.gz")
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert _cell_key("mriqc", "01", "01") in at.session_state

    at.multiselect(key="board_stages").set_value(["converted"]).run()
    assert not at.exception
    # The converted session is hidden, so no column may launch anything for it.
    assert "bulkpop_mriqc" not in at.session_state
    _bulk_convert(at, "bulk_confirm_converted_unfinished in Converted")
    assert ("converted", "01", "01") not in sessions and len(sessions) == 3


def test_a_filter_for_a_subject_this_project_lacks_is_dropped(sessions):
    """What opening another project with a filter set gives the widget."""
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.session_state["board_subjects"] = ["99"]
    at.run()
    assert not at.exception
    assert at.multiselect(key="board_subjects").value == []


def test_a_subjects_label_runs_a_stage_for_that_subject_only(sessions):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert "subjpop_01" in at.session_state

    def reopen():
        at.session_state["subjpop_01"] = True
        at.run()

    reopen()
    at.checkbox(key="bulk_confirm_converted_01").set_value(True)
    reopen()
    at.button(key="bulk_run_converted_01").click()
    reopen()
    assert not at.exception
    assert sessions == [("converted", "01", "01"), ("converted", "01", "02")]


def test_a_held_unit_has_no_action_and_is_in_no_run_all(sessions, project):
    save_project_config(str(project), {"holds": {"sub-02/ses-02": "aborted", "sub-01": "waiting"}})
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert _cell_key("converted", "02", "02") not in at.session_state
    # Every unfinished stage of a held unit is held, so it leaves the default view.
    assert any("3 unit(s) hidden" in c.value for c in at.caption)
    _bulk_convert(at)
    assert sessions == [("converted", "02", "01")]

    next(c for c in at.checkbox if "unfinished" in c.label).set_value(False).run()
    held = [m for m in at.markdown if "held" in m.value and "pause_circle" in m.value]
    assert any("aborted" in (m.help or "") for m in held)


def test_a_broken_holds_section_says_so_and_offers_nothing(sessions, project):
    save_project_config(str(project), {"holds": {"sub 02": "typo"}})
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("[holds]" in e.value for e in at.error)
    assert "bulkpop_converted" not in at.session_state


def test_a_stage_with_no_version_is_not_offered_and_says_what_to_do(project):
    save_project_config(str(project), {"containers": {**TOOL_VERSIONS, "mriqc_version": ""}})
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert _cell_key("mriqc", "01") not in at.session_state
    (cell,) = [m for m in at.markdown if "no version set" in m.value]
    assert "Pipeline page" in cell.help
    # The other stages of the same subject are as launchable as before.
    assert _cell_key("fmriprep", "01") in at.session_state


def test_a_unit_with_no_reviewed_config_is_not_offered(sessions, project):
    save_project_config(str(project), {"conversion": {"require_reviewed_config": True}})
    reviewed = project / "sourcedata" / "sub-01" / "ses-01" / "dcm2bids_config.json"
    _touch(reviewed, '{"descriptions": [{"datatype": "anat"}]}')
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert _cell_key("converted", "01", "01") in at.session_state
    assert _cell_key("converted", "01", "02") not in at.session_state
    assert any("no reviewed config" in m for m in _markdowns(at))
    _bulk_convert(at)
    assert sessions == [("converted", "01", "01")]


def test_a_stage_nobody_here_uses_is_a_line_and_not_a_column(project, monkeypatch):
    """Four of nine columns read "n/a" on every row of an ordinary project, and
    the counts beside them were cut short for want of the width."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert labels == ["Ingested", "Converted", "fMRIPrep", "MRIQC"]
    (said,) = [c.value for c in at.caption if "Not used in this project" in c.value]
    for title in ("NORDIC", "Gradient correction", "FreeSurfer", "fMRIPrep fit", "QSIPrep"):
        assert title in said and f"**{title}**" not in _markdowns(at)

    # Launched on purpose while the project has it off: its job has to be seen.
    job = JobInfo(job_id="9", name="nordic_01", state="RUNNING", partition="c")
    monkeypatch.setattr(P, "list_jobs", lambda **kw: [job])
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert "NORDIC" in [m.label for m in at.metric]
    assert _cell_key("nordic", "01") in at.session_state
