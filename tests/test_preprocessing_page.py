"""The Preprocessing page: guards, target expansion, and what reaches ``advance_one``.

Almost every test here stubs ``advance_one``. The page's job is to call the right
stage, for the right units, with the parameters the user set — that boundary is
what a page test can assert and ``test_pipeline.py`` already covers what happens
on the far side of it. Going through the real ``advance_one`` for fMRIPrep would
drag in ``_fsaverage_preflight``, which shells into a container.

One test (``test_mriqc_submit_renders_a_real_sbatch``) does run the real thing,
via MRIQC — the only stage with no fsaverage preflight and no FreeSurfer licence
— so that the page-to-SLURM wiring is exercised end to end at least once.
"""

import os

import pytest
from streamlit.testing.v1 import AppTest

from conftest import page_path
from duckbrain.config import USER_CONFIG_ENV, save_project_config, scaffold_project

PAGE = page_path("src/duckbrain/gui/views/4_Preprocessing.py")


def _bold(project, subject, session, count=1):
    """Create *count* BOLD files for a unit, making the sub-/ses- tree as needed."""
    func = project / f"sub-{subject}"
    if session:
        func = func / f"ses-{session}"
    func = func / "func"
    func.mkdir(parents=True, exist_ok=True)
    stem = f"sub-{subject}" + (f"_ses-{session}" if session else "")
    for run in range(1, count + 1):
        (func / f"{stem}_task-rest_run-{run}_bold.nii.gz").touch()


def _isolate(proj, tmp_path):
    """Point duckbrain at *proj* and away from the developer's own user config.

    The second half is not optional: this box has a real ``~/.config/duckbrain``
    naming a ``containers_dir`` that exists here and does not on a CI runner
    (``memory/local-tests-are-not-ci-tests``).
    """
    os.environ["DUCKBRAIN_PROJECT_DIR"] = str(proj)
    os.environ[USER_CONFIG_ENV] = str(tmp_path / "no-such-user-config.toml")


def _clear():
    os.environ.pop("DUCKBRAIN_PROJECT_DIR", None)
    os.environ.pop(USER_CONFIG_ENV, None)


@pytest.fixture
def project(tmp_path):
    """Two subjects that do NOT share a session — sub-01 has both, sub-02 only ses-02.

    The asymmetry is the point: it is what makes the target-expansion tests
    (a subject dropped because the selection misses its sessions) possible.
    """
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    _bold(proj, "01", "01", count=2)
    _bold(proj, "01", "02", count=1)
    _bold(proj, "02", "02", count=3)
    save_project_config(str(proj), {"project": {"name": "test", "use_sessions": "yes"}})
    _isolate(proj, tmp_path)
    yield proj
    _clear()


@pytest.fixture
def single_session(tmp_path):
    """Two subjects with no ``ses-`` level at all."""
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    _bold(proj, "01", "")
    _bold(proj, "02", "")
    save_project_config(str(proj), {"project": {"name": "test", "use_sessions": "no"}})
    _isolate(proj, tmp_path)
    yield proj
    _clear()


@pytest.fixture
def calls(monkeypatch):
    """Record every ``advance_one`` call and return a fake job id.

    Patched on the module, not on the page: the page does its
    ``from duckbrain.core.pipeline import advance_one`` inside the submit branch,
    at call time, so the module attribute is what it resolves.
    """
    recorded = []

    def _fake(config, stage, subject, session="", **params):
        recorded.append((stage, subject, session, params))
        return "424242"

    monkeypatch.setattr("duckbrain.core.pipeline.advance_one", _fake)
    return recorded


def _pick(at, key, values):
    """Set a multiselect and rerun, so widgets gated on it appear."""
    at.multiselect(key=key).set_value(values).run()
    return at


def _texts(elements):
    return [e.value for e in elements]


def _rows(at):
    """The results table, as a list of row dicts."""
    assert len(at.dataframe) == 1, f"expected one results table, got {len(at.dataframe)}"
    return at.dataframe[0].value.to_dict("records")


# ---- guards and early stops -------------------------------------------------


def test_missing_base_config_stops_before_the_tabs(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKBRAIN_CONFIG_DIR", str(tmp_path / "empty"))
    (tmp_path / "empty").mkdir()
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("Project Setup" in e.value for e in at.error)
    assert not at.tabs


def test_no_bids_dir_reports_it(tmp_path, monkeypatch):
    monkeypatch.delenv("DUCKBRAIN_PROJECT_DIR", raising=False)
    monkeypatch.setenv(USER_CONFIG_ENV, str(tmp_path / "no-such-user-config.toml"))
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("No project is open yet" in i.value for i in at.info)


def test_bids_tree_with_no_subjects_warns(tmp_path):
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    save_project_config(str(proj), {"project": {"name": "test"}})
    _isolate(proj, tmp_path)
    try:
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        assert not at.exception
        assert any("No subjects found" in w.value for w in at.warning)
    finally:
        _clear()


def test_render_creates_the_log_dir(project):
    logs = project / "code" / "logs"
    logs.rmdir()
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert logs.is_dir(), "log_dir must exist before any job writes a script into it"


def test_every_tab_renders(project):
    """Pins the get_slurm_resources import being above the tabs.

    It used to be imported inside the fMRIPrep tab and read by the other three, so
    an early exit there turned NORDIC, MRIQC and QSIPrep into a NameError.
    """
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert len(at.tabs) == 4
    assert {b.label for b in at.button} >= {
        "Submit fMRIPrep Jobs",
        "Submit NORDIC Jobs",
        "Submit MRIQC Jobs",
        "Submit QSIPrep Jobs",
    }


def test_tabs_a_project_does_not_need_say_n_a(project):
    """F18: Status marks NORDIC (no use_nordic) and QSIPrep (no dwi) n/a; the
    tabs used to present both as ordinary work."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["fMRIPrep", "NORDIC (n/a)", "MRIQC", "QSIPrep (n/a)"]
    infos = " ".join(i.value for i in at.info)
    assert "Not used by this project" in infos
    assert "has diffusion (dwi) data" in infos


def test_tabs_a_project_needs_carry_no_n_a(project):
    save_project_config(str(project), {"nordic": {"use_nordic": True}})
    dwi = project / "sub-01" / "ses-01" / "dwi"
    dwi.mkdir(parents=True)
    (dwi / "sub-01_ses-01_dwi.nii.gz").touch()
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["fMRIPrep", "NORDIC", "MRIQC", "QSIPrep"]
    infos = " ".join(i.value for i in at.info)
    assert "Not used by this project" not in infos
    assert "has diffusion (dwi) data" not in infos


# ---- session pickers and target expansion -----------------------------------


def test_single_session_study_offers_no_session_picker(single_session):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01"])
    assert not at.exception
    assert any("Single-session study" in c.value for c in at.caption)
    with pytest.raises(KeyError):
        at.multiselect(key="fp_sessions")


def test_session_options_are_the_union_over_selected_subjects(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["02"])
    assert at.multiselect(key="fp_sessions").options == ["02"]

    _pick(at, "fp_subjects", ["01", "02"])
    assert at.multiselect(key="fp_sessions").options == ["01", "02"]


def test_submit_fans_out_over_every_subject_session_pair(project, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01", "02"])
    _pick(at, "fp_sessions", ["01", "02"])
    at.button(key="fp_submit").click().run()
    assert not at.exception
    # sub-01 has both sessions, sub-02 only ses-02 — so three units, not four.
    assert [(sub, ses) for _, sub, ses, _ in calls] == [("01", "01"), ("01", "02"), ("02", "02")]


def test_single_session_subject_submits_with_an_empty_session(single_session, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01"])
    at.button(key="fp_submit").click().run()
    assert not at.exception
    assert [(sub, ses) for _, sub, ses, _ in calls] == [("01", "")]


# ---- what reaches advance_one -----------------------------------------------


def test_fmriprep_submit_passes_every_option_the_user_set(project, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["02"])
    _pick(at, "fp_sessions", ["02"])
    at.text_input(key="fp_spaces").set_value("T1w fsnative")
    at.number_input(key="fp_nprocs").set_value(4)
    at.number_input(key="fp_mem").set_value(16)
    at.checkbox(key="fp_anat_only").set_value(True)
    at.checkbox(key="fp_use_derivatives").set_value(True)
    at.text_input(key="fp_extra_flags").set_value("--dummy-scans 2").run()

    at.button(key="fp_submit").click().run()
    assert not at.exception

    stage, sub, ses, params = calls[0]
    assert (stage, sub, ses) == ("fmriprep", "02", "02")
    assert params == {
        "export_only": False,
        "output_spaces": "T1w fsnative",
        "anat_only": True,
        "use_derivatives": True,
        "extra_flags": "--dummy-scans 2",
        "nprocs": 4,
        "mem_gb": 16,
    }


def test_the_resource_knobs_default_to_the_slurm_allocation(project, calls):
    """Not to separate ``[fmriprep]`` keys — there are no longer any.

    The knobs name the allocation so that raising one moves both the ``#SBATCH``
    directive and the fMRIPrep flag taken from it; defaulting them to anything
    else would put the two back out of step the moment either is touched.
    """
    from duckbrain.config import get_slurm_resources, load_config, parse_mem_gb

    slurm = get_slurm_resources(load_config(), "fmriprep")
    alloc, cpus = parse_mem_gb(slurm["memory"]), int(slurm["cpus"])

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert (at.number_input(key="fp_mem").value, at.number_input(key="fp_nprocs").value) == (
        alloc,
        cpus,
    )
    _pick(at, "fp_subjects", ["02"])
    _pick(at, "fp_sessions", ["02"])
    at.button(key="fp_submit").click().run()
    assert (calls[0][3]["mem_gb"], calls[0][3]["nprocs"]) == (alloc, cpus)


def test_the_slurm_panel_describes_the_job_about_to_be_sent(project, calls):
    """Not the config file — the knobs override what the panel reads from.

    The panel is what an operator checks before hitting submit, so showing the
    configured allocation beside a knob that has changed it is the same two-numbers
    problem one layer up.
    """
    import json

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.number_input(key="fp_mem").set_value(64)
    at.number_input(key="fp_nprocs").set_value(16).run()
    shown = json.loads(at.json[0].value)
    assert (shown["memory"], shown["cpus"]) == ("64G", "16")


def test_export_sets_export_only_and_reports_a_path(project, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["02"])
    _pick(at, "fp_sessions", ["02"])
    at.button(key="fp_export").click().run()
    assert not at.exception

    assert calls[0][3]["export_only"] is True
    row = _rows(at)[0]
    assert row["status"] == "exported"
    assert row["path"] == "424242"
    assert "job_id" not in row


def test_nordic_passes_nothing_but_export_only(project, calls):
    """NORDIC is the one stage with no options at all, resources included.

    Its builder takes no resource params, so a knob here would render and reach
    nothing — the whole failure mode ``test_mriqc_submit_passes_its_resource_knobs``
    exists to rule out on the stage that does read them.
    """
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "nd_subjects", ["02"])
    _pick(at, "nd_sessions", ["02"])
    at.button(key="nd_submit").click().run()
    assert not at.exception
    assert calls == [("nordic", "02", "02", {"export_only": False})]


def test_mriqc_submit_passes_its_resource_knobs(project, calls):
    """MRIQC's allocation is editable from the GUI, like fMRIPrep's.

    Reported by a beta user whose MRIQC job was OOM-killed: the numbers were
    reachable only by editing the project's TOML, even though ``_build_mriqc``
    had honoured both parameters since they were added.
    """
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "mq_subjects", ["02"])
    _pick(at, "mq_sessions", ["02"])
    at.number_input(key="mq_nprocs").set_value(12)
    at.number_input(key="mq_mem").set_value(64).run()
    at.button(key="mq_submit").click().run()
    assert not at.exception
    assert calls == [("mriqc", "02", "02", {"export_only": False, "nprocs": 12, "mem_gb": 64})]


def test_the_mriqc_resource_knobs_default_to_the_slurm_allocation(project, calls):
    from duckbrain.config import get_slurm_resources, load_config, parse_mem_gb

    slurm = get_slurm_resources(load_config(), "mriqc")
    alloc, cpus = parse_mem_gb(slurm["memory"]), int(slurm["cpus"])

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert (at.number_input(key="mq_mem").value, at.number_input(key="mq_nprocs").value) == (
        alloc,
        cpus,
    )
    _pick(at, "mq_subjects", ["02"])
    _pick(at, "mq_sessions", ["02"])
    at.button(key="mq_submit").click().run()
    assert (calls[0][3]["mem_gb"], calls[0][3]["nprocs"]) == (alloc, cpus)


# ---- validation -------------------------------------------------------------


def test_submit_without_a_subject_errors_and_launches_nothing(project, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    at.button(key="fp_submit").click().run()
    assert not at.exception
    assert any("at least one subject" in e.value for e in at.error)
    assert calls == []


def test_submit_without_a_session_errors_and_launches_nothing(project, calls):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01"])
    at.button(key="fp_submit").click().run()
    assert not at.exception
    assert any("at least one session" in e.value for e in at.error)
    assert calls == []


# ---- failure reporting ------------------------------------------------------


def test_a_failing_unit_becomes_an_error_row_and_the_batch_goes_on(project, monkeypatch):
    """The anat-reuse precondition is the case this shape exists for.

    ``advance_one`` refuses rather than submitting a job that silently rebuilds
    the anat (``memory/silent-nooption-failures``). The page must surface that
    refusal per unit and still launch the units that are fine.
    """
    from duckbrain.core.pipeline import PipelineError

    def _fake(config, stage, subject, session="", **params):
        if subject == "01":
            raise PipelineError(f"sub-{subject} has no preprocessed anatomicals")
        return "424242"

    monkeypatch.setattr("duckbrain.core.pipeline.advance_one", _fake)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01", "02"])
    _pick(at, "fp_sessions", ["02"])
    at.checkbox(key="fp_use_derivatives").set_value(True).run()
    at.button(key="fp_submit").click().run()
    assert not at.exception

    rows = {r["subject"]: r for r in _rows(at)}
    assert rows["01"]["status"] == "error"
    assert "no preprocessed anatomicals" in rows["01"]["error"]
    assert rows["02"]["status"] == "submitted"
    assert rows["02"]["job_id"] == "424242"


def test_a_subject_the_selection_misses_is_named_not_dropped(project, calls):
    """sub-02 has only ses-02, so a ses-01 selection leaves it with no units.

    It used to vanish from the batch in silence: the user selected two subjects,
    one job was launched, and the table looked like a complete run. Naming it is
    the whole fix.
    """
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01", "02"])
    _pick(at, "fp_sessions", ["01"])
    at.button(key="fp_submit").click().run()
    assert not at.exception

    assert [(sub, ses) for _, sub, ses, _ in calls] == [("01", "01")]
    assert any("sub-02" in w.value for w in at.warning)
    assert [r["subject"] for r in _rows(at)] == ["01"]


def test_changing_subjects_clears_a_session_that_no_longer_applies(project, calls):
    """Streamlit's own doing, and it is why the all-dropped case has no page path.

    The session multiselect offers only the union of the selected subjects'
    sessions, so when the subject selection changes under it the old value stops
    being an option and Streamlit clears it. The "select a session" guard then
    catches the submit. ``run_batch``'s empty-batch branch is tested directly in
    ``test_preproc_panels.py`` instead.
    """
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "fp_subjects", ["01"])
    _pick(at, "fp_sessions", ["01"])
    _pick(at, "fp_subjects", ["02"])
    assert not at.exception
    assert at.session_state["fp_sessions"] == []

    at.button(key="fp_submit").click().run()
    assert any("at least one session" in e.value for e in at.error)
    assert calls == []


# ---- tab-specific display ---------------------------------------------------


def test_use_nordic_banner_appears_only_when_the_project_sets_it(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not any("use_nordic" in i.value for i in at.info)

    save_project_config(
        str(project),
        {"project": {"name": "test", "use_sessions": "yes"}, "nordic": {"use_nordic": True}},
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert any("use_nordic" in i.value for i in at.info)


def test_nordic_tab_previews_the_bold_count_per_unit(project):
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "nd_subjects", ["01", "02"])
    _pick(at, "nd_sessions", ["01", "02"])
    assert not at.exception

    md = _texts(at.markdown)
    assert any("sub-01/ses-01: **2 BOLD runs**" in m for m in md)
    assert any("sub-01/ses-02: **1 BOLD runs**" in m for m in md)
    assert any("sub-02/ses-02: **3 BOLD runs**" in m for m in md)


# ---- one real trip through advance_one --------------------------------------


def test_mriqc_submit_renders_a_real_sbatch(project, tmp_path, monkeypatch):
    """Page -> advance_one -> rendered script -> submission log, for real.

    MRIQC because it is the only stage with neither an fsaverage preflight nor a
    FreeSurfer licence requirement, so a container image and a runtime on PATH
    are the whole of what has to be pinned.

    The memory knob is raised here rather than left at its default because the
    thing a beta user's OOM needed was for one number typed on the page to move
    *both* of the script's — the cgroup limit that kills the job and the target
    MRIQC aims at inside it. Only a rendered script can show that; a context
    assertion checks whichever side it already knows to look at.
    """
    import duckbrain.core.pipeline as P

    containers = tmp_path / "containers"
    containers.mkdir()
    (containers / "mriqc-24.0.2.sif").write_bytes(b"")
    user_config = tmp_path / "user.toml"
    user_config.write_text(
        f'[paths]\ncontainers_dir = "{containers}"\n\n[containers]\nmriqc_version = "24.0.2"\n'
    )
    os.environ[USER_CONFIG_ENV] = str(user_config)
    monkeypatch.setattr(
        "shutil.which", lambda name: f"/usr/bin/{name}" if name == "apptainer" else None
    )

    submitted = []

    def _fake_submit(script, job_name, scripts_dir=None):
        submitted.append((script, job_name))
        return "55123"

    monkeypatch.setattr(P, "submit_job", _fake_submit)

    at = AppTest.from_file(PAGE, default_timeout=60).run()
    _pick(at, "mq_subjects", ["02"])
    _pick(at, "mq_sessions", ["02"])
    at.number_input(key="mq_nprocs").set_value(12)
    at.number_input(key="mq_mem").set_value(64).run()
    at.button(key="mq_submit").click().run()
    assert not at.exception

    assert len(submitted) == 1, "one unit selected, so exactly one job"
    script, job_name = submitted[0]
    assert job_name == "mriqc_02_02"
    assert "#!/bin/bash" in script
    assert "sub-02" in script
    assert str(containers / "mriqc-24.0.2.sif") in script

    from duckbrain.config import MEM_HEADROOM_GB

    assert "#SBATCH --mem=64G" in script
    assert f"--mem-gb {64 - MEM_HEADROOM_GB}" in script
    assert "#SBATCH --cpus-per-task=12" in script
    assert "--nprocs 12" in script

    assert _rows(at)[0]["job_id"] == "55123"
    log = project / "code" / "logs" / "submissions.tsv"
    assert log.exists(), "a submission must leave a durable record"
    assert "55123" in log.read_text()


# ---- audit 261202 F-52.4 ----


def test_a_log_dir_that_cannot_be_made_is_a_warning(project, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        save_project_config(
            str(project),
            {
                "project": {"name": "test", "use_sessions": "yes"},
                "paths": {"log_dir": str(locked / "logs")},
            },
        )
        at = AppTest.from_file(PAGE, default_timeout=60).run()
        assert not at.exception
        assert any("cannot be created" in w.value for w in at.warning)
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("memory", ["lots", "512M"])
def test_a_memory_setting_the_box_cannot_show_is_a_warning(project, memory):
    save_project_config(
        str(project),
        {
            "project": {"name": "test", "use_sessions": "yes"},
            "slurm": {"overrides": {"fmriprep": {"memory": memory}}},
        },
    )
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    assert not at.exception
    assert any("box starts at 1 GB" in w.value for w in at.warning)
