"""Pipeline controller — advance_one dispatch, job-naming, and error contract.

These lock in the behavior the Project Status cockpit will depend on: the
``{prefix}_{tag}`` job name (the squeue/sacct join key), export-vs-submit, and
that misconfigured / non-launchable stages raise ``PipelineError`` rather than
submitting junk.
"""

import re
from pathlib import Path

import pandas as pd
import pytest

import duckbrain.core.pipeline as P
from conftest import TOOL_VERSIONS
from duckbrain.config import MEM_HEADROOM_GB
from duckbrain.core.pipeline import (
    SLURM_STAGES,
    STAGE_SPECS,
    PipelineError,
    advance_one,
    effective_dependencies,
    read_submissions,
    record_submission,
    run_provenance,
    stage_runnable,
    survey_live,
    tag_for,
)
from duckbrain.slurm.monitor import JobInfo


@pytest.fixture(autouse=True)
def _no_fsaverage_preflight(monkeypatch):
    """Stub the fMRIPrep pre-flight for every test in this file.

    ``advance_one`` installs FreeSurfer's ``fsaverage*`` templates before an
    fMRIPrep job can be submitted (``core.fsaverage``, ``TODO.md`` ``#21``), and
    that needs a real container — which CI does not have and these tests do not
    want, since what they cover is build and dispatch. The pre-flight has its own
    tests in ``test_fsaverage.py``; stubbing it here keeps a failure there from
    also failing seven tests that are about something else.
    """
    monkeypatch.setattr(P, "_fsaverage_preflight", lambda config, stage, params: None)


def _config(root):
    return {
        "paths": {
            "bids_dir": str(root),
            "sourcedata_dir": str(root / "sourcedata"),
            "derivatives_dir": str(root / "derivatives"),
            "log_dir": str(root / "code" / "logs"),
            "work_dir": "/tmp",
        },
        "containers": dict(TOOL_VERSIONS),
    }


# ---- registry / naming ------------------------------------------------------


def test_tag_for_sessionless_and_multisession():
    assert tag_for("04", "") == "04"
    assert tag_for("04", "01") == "04_01"


def test_slurm_stages_all_have_builders():
    assert set(SLURM_STAGES) == {
        "converted",
        "fmriprep_fit",
        "fmriprep",
        "nordic",
        "gnc",
        "freesurfer",
        "mriqc",
        "qsiprep",
    }
    for stage in SLURM_STAGES:
        assert STAGE_SPECS[stage].build is not None


def test_dependency_chain():
    assert STAGE_SPECS["converted"].depends_on == "ingested"
    assert STAGE_SPECS["fmriprep"].depends_on == "converted"
    assert STAGE_SPECS["mriqc"].depends_on == "converted"
    assert STAGE_SPECS["freesurfer"].depends_on == "converted"
    # QSIPrep depends on plain `converted` and always will: it has no anat-reuse
    # flag, and its ACPC/LPS+ anatomical is not fMRIPrep's to reuse anyway. See
    # core/qsiprep.py's module docstring.
    assert STAGE_SPECS["qsiprep"].depends_on == "converted"


def test_stage_units_and_job_tags():
    # freesurfer is the one subject-level stage: its job tag drops the session,
    # so the launcher, the submission record, and the live-state join all name
    # one job per subject however many session rows the matrix holds.
    assert STAGE_SPECS["freesurfer"].unit == "subject"
    assert STAGE_SPECS["freesurfer"].job_tag("04", "02") == "04"
    for stage in ("converted", "fmriprep", "nordic", "mriqc"):
        assert STAGE_SPECS[stage].unit == "session"
        assert STAGE_SPECS[stage].job_tag("04", "02") == "04_02"


# ---- non-launchable stages --------------------------------------------------


def test_unknown_stage_raises():
    with pytest.raises(PipelineError, match="Unknown stage"):
        advance_one({"paths": {}}, "bogus", "04", "")


def test_ingested_is_not_launchable():
    with pytest.raises(PipelineError, match="not launchable"):
        advance_one({"paths": {}}, "ingested", "04", "")


# ---- converted (dcm2bids): happy-path dispatch, naming, export --------------


def _patch_dcm2bids(monkeypatch, tmp_path, capture):
    import duckbrain.core.conversion as C

    monkeypatch.setattr(C, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(C, "resolve_dicom_dir", lambda sd, sub, ses: tmp_path / "dcm")
    monkeypatch.setattr(C, "generate_session_config", lambda d, sub, ses, **kw: {})
    monkeypatch.setattr(C, "save_dcm2bids_config", lambda cfg, path, **kw: None)
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: f"#script:{template}")

    def fake_submit(script, job_name, scripts_dir=None):
        capture.update(script=script, job_name=job_name, scripts_dir=scripts_dir)
        return "JOB123"

    monkeypatch.setattr(P, "submit_job", fake_submit)


def test_converted_submits_with_expected_job_name(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    jid = advance_one(_config(tmp_path), "converted", "008", "")
    assert jid == "JOB123"
    assert cap["job_name"] == "dcm2bids_008"
    assert cap["script"] == "#script:dcm2bids"
    # scripts/logs land in the shared log_dir, not node-local work_dir.
    assert cap["scripts_dir"].endswith("/code/logs")


def test_converted_generates_its_config_through_the_image_it_will_convert_with(
    monkeypatch, tmp_path
):
    """Otherwise the preflight's phase-encoding check reads a different dcm2niix.

    Cheap pin on the one line joining `resolve_container`'s answer to the probe;
    without it this path checks less than the reviewed one and submits what the
    Conversion page refuses.
    """
    import duckbrain.core.conversion as C

    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        C, "generate_session_config", lambda d, sub, ses, **kw: cap.update(kw) or {}
    )
    advance_one(_config(tmp_path), "converted", "008", "")
    assert cap["container"] == "cont.simg"


def test_converted_multisession_job_name(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    advance_one(_config(tmp_path), "converted", "008", "01")
    assert cap["job_name"] == "dcm2bids_008_01"


def test_export_only_writes_script_and_does_not_submit(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    written = {}
    monkeypatch.setattr(
        P,
        "export_script",
        lambda content, path: written.update(content=content, path=str(path)) or path,
    )
    ref = advance_one(_config(tmp_path), "converted", "008", "", export_only=True)
    assert not cap  # submit_job never called
    assert str(ref).endswith("dcm2bids_008.sbatch")
    assert written["content"] == "#script:dcm2bids"


# ---- stage preconditions raise PipelineError --------------------------------


def test_fmriprep_missing_license_raises(monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F

    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: None)
    with pytest.raises(PipelineError, match="FreeSurfer license"):
        advance_one(_config(tmp_path), "fmriprep", "008", "")


def test_nordic_no_bold_raises(monkeypatch, tmp_path):
    import duckbrain.core.nordic as N

    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: [])
    with pytest.raises(PipelineError, match="BOLD"):
        advance_one(_config(tmp_path), "nordic", "008", "")


def _with_toolbox(cfg, root):
    """A directory _build_nordic accepts as the NORDIC_Raw toolbox."""
    toolbox = root / "NORDIC_Raw"
    toolbox.mkdir(exist_ok=True)
    (toolbox / "NIFTI_NORDIC.m").write_text("function NIFTI_NORDIC(varargin)\nend\n")
    cfg["paths"]["nordic_toolbox_dir"] = str(toolbox)
    return cfg


@pytest.mark.parametrize("toolbox", ["", "empty_dir", "missing"])
def test_nordic_refuses_a_toolbox_dir_without_nifti_nordic(monkeypatch, tmp_path, toolbox):
    """Unset (the shipped default) or wrong, the job used to queue, fail inside
    MATLAB, and report exit 0. Refused before anything is written."""
    import duckbrain.core.nordic as N

    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: [tmp_path / "a_bold.nii.gz"])
    monkeypatch.setattr(P, "submit_job", lambda *a, **k: pytest.fail("submitted"))
    cfg = _config(tmp_path)
    if toolbox == "empty_dir":
        (tmp_path / "empty_dir").mkdir()
    cfg["paths"]["nordic_toolbox_dir"] = str(tmp_path / toolbox) if toolbox else ""
    with pytest.raises(PipelineError, match="nordic_toolbox_dir"):
        advance_one(cfg, "nordic", "008", "")
    assert not (tmp_path / "derivatives" / "nordic").exists()


def test_nordic_refuses_magnitude_only_false(monkeypatch, tmp_path):
    """The setting was read by nothing: `false` silently ran magnitude-only."""
    import duckbrain.core.nordic as N

    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: [tmp_path / "a_bold.nii.gz"])
    cfg = _with_toolbox(_config(tmp_path), tmp_path)
    cfg["nordic"] = {"magnitude_only": False}
    with pytest.raises(PipelineError, match="magnitude_only"):
        advance_one(cfg, "nordic", "008", "")


def test_nordic_refuses_phase_bold_runs(monkeypatch, tmp_path):
    import duckbrain.core.nordic as N

    runs = [tmp_path / "sub-008_task-x_part-mag_bold.nii.gz"]
    runs.append(tmp_path / "sub-008_task-x_part-phase_bold.nii.gz")
    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: runs)
    monkeypatch.setattr(P, "submit_job", lambda *a, **k: pytest.fail("submitted"))
    cfg = _with_toolbox(_config(tmp_path), tmp_path)
    with pytest.raises(PipelineError, match="part-phase"):
        advance_one(cfg, "nordic", "008", "")


def test_nordic_launch_stamps_derivative_provenance(monkeypatch, tmp_path):
    import json

    import duckbrain.core.nordic as N

    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: [tmp_path / "a_bold.nii.gz"])
    monkeypatch.setattr(P, "build_context", lambda *a, **k: {})
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: "#script")
    monkeypatch.setattr(P, "submit_job", lambda script, job_name, scripts_dir=None: "JOBN")
    cfg = _with_toolbox(_config(tmp_path), tmp_path)
    advance_one(cfg, "nordic", "008", "")
    # NORDIC writes no provenance itself, so duckbrain stamps the derivative root
    # in the same BIDS-Derivatives format the checker reads from other tools.
    desc = json.loads(
        (tmp_path / "derivatives" / "nordic" / "dataset_description.json").read_text()
    )
    assert desc["DatasetType"] == "derivative"
    assert [g["Name"] for g in desc["GeneratedBy"]] == ["duckbrain", "nordic"]
    assert desc["DatasetLinks"]["raw"] == cfg["paths"]["bids_dir"]


def _nordic_launch_stubs(monkeypatch, tmp_path):
    import duckbrain.core.nordic as N

    bids = tmp_path / "sub-008" / "func"
    bids.mkdir(parents=True, exist_ok=True)
    bold = bids / "sub-008_task-x_bold.nii.gz"
    bold.write_text("x")
    monkeypatch.setattr(N, "get_bold_runs", lambda b, sub, ses: [bold])
    monkeypatch.setattr(P, "build_context", lambda *a, **k: {})
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: "#script")
    return _with_toolbox(_config(tmp_path), tmp_path)


def _nordic_written(tmp_path):
    root = tmp_path / "derivatives" / "nordic"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


def test_a_nordic_export_writes_no_provenance(monkeypatch, tmp_path):
    """An exported script may never be run. Its sidecars made the surveyor read
    the unit PARTIAL and claimed a run that had not happened."""
    cfg = _nordic_launch_stubs(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "export_script", lambda script, path: path)
    advance_one(cfg, "nordic", "008", "", export_only=True)
    assert _nordic_written(tmp_path) == []


def test_a_failed_nordic_submit_writes_no_provenance(monkeypatch, tmp_path):
    cfg = _nordic_launch_stubs(monkeypatch, tmp_path)

    def refuse(*a, **k):
        raise RuntimeError("sbatch: error: invalid account")

    monkeypatch.setattr(P, "submit_job", refuse)
    with pytest.raises(RuntimeError):
        advance_one(cfg, "nordic", "008", "")
    assert _nordic_written(tmp_path) == []


def test_a_submitted_nordic_job_writes_its_sidecars(monkeypatch, tmp_path):
    cfg = _nordic_launch_stubs(monkeypatch, tmp_path)
    monkeypatch.setattr(P, "submit_job", lambda script, job_name, scripts_dir=None: "J")
    advance_one(cfg, "nordic", "008", "")
    written = _nordic_written(tmp_path)
    assert "dataset_description.json" in written
    assert any(w.endswith("_bold.json") for w in written)


def test_a_refused_duplicate_launch_writes_nothing(monkeypatch, tmp_path):
    """The duplicate check ran after the build, so a refused launch had already
    rewritten files the live job was reading."""
    cfg = _nordic_launch_stubs(monkeypatch, tmp_path)
    live = JobInfo(job_id="77", name="nordic_008", state="RUNNING", partition="c")
    monkeypatch.setattr(P, "list_jobs", lambda **k: [live])
    monkeypatch.setattr(P, "current_user", lambda: "")
    monkeypatch.setattr(P, "submit_job", lambda *a, **k: pytest.fail("submitted"))
    with pytest.raises(PipelineError, match="already running"):
        advance_one(cfg, "nordic", "008", "")
    assert _nordic_written(tmp_path) == []


# ---- anat-derivatives reuse gating ------------------------------------------
#
# fMRIPrep accepts --derivatives pointing at a tree holding no anat for the
# subject: it rebuilds the anat workflow and logs nothing about the reuse it
# could not do. Requesting reuse must therefore fail loudly at submit time
# rather than burn hours pretending to have saved them.


def _write_anat_deriv(root, subject, session=""):
    """Lay down the marker a finished fMRIPrep anat leaves behind."""
    ss = f"sub-{subject}" + (f"/ses-{session}" if session else "")
    anat = Path(root) / "derivatives" / "fmriprep" / ss / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    f = anat / f"sub-{subject}_desc-preproc_T1w.nii.gz"
    f.write_text("x")
    return f


def _patch_fmriprep(monkeypatch, tmp_path, cap):
    import duckbrain.core.fmriprep as F

    lic = tmp_path / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)
    monkeypatch.setattr(F, "write_bids_filter", lambda path, **kw: path)
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: cap.update(ctx=ctx) or "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")


def test_has_anat_derivatives_detects_finished_anat(tmp_path):
    from duckbrain.core.fmriprep import has_anat_derivatives

    deriv = str(tmp_path / "derivatives")
    assert has_anat_derivatives(deriv, "008") is False  # no tree at all
    _write_anat_deriv(tmp_path, "008")
    assert has_anat_derivatives(deriv, "008") is True
    assert has_anat_derivatives(deriv, "014") is False  # other subject's anat


def test_has_anat_derivatives_is_per_subject_not_per_session(tmp_path):
    # The longitudinal case: one anat, acquired in ses-01, shared by every later
    # session. fMRIPrep 24.x stamps it with its source session and writes it to
    # sub-XX/ses-01/anat/, while smriprep's precomputed lookup queries by subject
    # only — so ses-02 can and must reuse it. Scoping this glob to the session was
    # what refused reuse for every session but the anat's own.
    from duckbrain.core.fmriprep import anat_derivative_session, has_anat_derivatives

    deriv = str(tmp_path / "derivatives")
    _write_anat_deriv(tmp_path, "008", "01")
    assert has_anat_derivatives(deriv, "008") is True
    assert anat_derivative_session(deriv, "008") == "01"
    assert has_anat_derivatives(deriv, "014") is False


def test_find_anat_derivatives_ignores_standard_space_copies(tmp_path):
    # smriprep queries `space: null`, so only the native-space image is a
    # reusable anat. Counting the MNI copy would make one anat look like two.
    from duckbrain.core.fmriprep import find_anat_derivatives

    _write_anat_deriv(tmp_path, "008", "01")
    anat = tmp_path / "derivatives" / "fmriprep" / "sub-008" / "ses-01" / "anat"
    (anat / "sub-008_space-MNI152NLin2009cAsym_res-2_desc-preproc_T1w.nii.gz").write_text("x")
    assert [p.name for p in find_anat_derivatives(str(tmp_path / "derivatives"), "008")] == [
        "sub-008_desc-preproc_T1w.nii.gz"
    ]


def test_fmriprep_reuse_across_sessions_passes_derivatives_path(monkeypatch, tmp_path):
    # The beta-tester report: anat preprocessed in ses-01, ses-02 refused.
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_anat_deriv(tmp_path, "008", "01")
    advance_one(_config(tmp_path), "fmriprep", "008", "02", use_derivatives=True)
    assert cap["ctx"]["derivatives"] == str(tmp_path / "derivatives" / "fmriprep")


def test_has_anat_derivatives_ignores_empty_file(tmp_path):
    from duckbrain.core.fmriprep import has_anat_derivatives

    f = _write_anat_deriv(tmp_path, "008")
    f.write_text("")  # a crashed run can leave a zero-byte stub
    assert has_anat_derivatives(str(tmp_path / "derivatives"), "008") is False


def test_fmriprep_reuse_without_prior_anat_raises(monkeypatch, tmp_path):
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    with pytest.raises(PipelineError, match="no preprocessed anatomicals"):
        advance_one(_config(tmp_path), "fmriprep", "014", "", use_derivatives=True)
    assert not cap  # nothing rendered or submitted


def test_fmriprep_reuse_with_prior_anat_passes_derivatives_path(monkeypatch, tmp_path):
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_anat_deriv(tmp_path, "008")
    advance_one(_config(tmp_path), "fmriprep", "008", "", use_derivatives=True)
    assert cap["ctx"]["derivatives"] == str(tmp_path / "derivatives" / "fmriprep")


# ---- params flow through to the rendered context ----------------------------


def test_fmriprep_params_reach_context(monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F

    (tmp_path / "fs").mkdir()
    lic = tmp_path / "fs" / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)
    monkeypatch.setattr(F, "write_bids_filter", lambda path, **kw: path)

    cap = {}
    monkeypatch.setattr(
        P, "render_sbatch", lambda template, ctx: cap.update(template=template, ctx=ctx) or "s"
    )
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")

    advance_one(
        _config(tmp_path),
        "fmriprep",
        "008",
        "",
        nprocs=4,
        mem_gb=99,
        output_spaces="MNI152NLin2009cAsym T1w",
        anat_only=True,
    )
    assert cap["template"] == "fmriprep"
    ctx = cap["ctx"]
    # Both resource knobs name the allocation. `--nprocs` is its cpus outright;
    # fMRIPrep's memory ceiling is derived from its memory.
    assert ctx["slurm"]["cpus"] == "4"
    assert ctx["slurm"]["memory"] == "99G"
    assert ctx["mem_gb"] == 99 - MEM_HEADROOM_GB
    # A string of spaces is split into a list; anat_only flows through.
    assert ctx["output_spaces"] == ["MNI152NLin2009cAsym", "T1w"]
    assert ctx["anat_only"] is True
    assert ctx["derivatives"] == ""  # use_derivatives defaulted False


# ---- one statement of each resource per script -------------------------------

# What each nipype tool calls its scheduler's memory target, and the factor
# between that flag's unit and GB.
_MEM_FLAG = {"fmriprep": ("--mem-mb", 1024), "mriqc": ("--mem-gb", 1)}


def _mem_numbers(script, stage):
    """(allocation, tool ceiling), both GB, read back out of a rendered script."""
    from duckbrain.config import parse_mem_gb

    flag, per_gb = _MEM_FLAG[stage]
    alloc = re.search(r"#SBATCH --mem=(\S+)", script).group(1)
    told = re.search(rf"{flag} (\d+)", script).group(1)
    return parse_mem_gb(alloc), int(told) // per_gb


def _real_script(monkeypatch, tmp_path, stage, **params):
    """The sbatch text `advance_one` would submit, rendered for real.

    Rendered rather than asserted on the context, because the defect this covers
    was two template lines disagreeing — a context assertion can only see the
    side it already knows to look at.
    """
    import duckbrain.core.fmriprep as F
    import duckbrain.core.mriqc as M
    from duckbrain.slurm.templates import render_sbatch

    (tmp_path / "fs").mkdir(exist_ok=True)
    lic = tmp_path / "fs" / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)
    monkeypatch.setattr(M, "get_container_path", lambda cfg: "cont.simg")

    cap = {}
    monkeypatch.setattr(
        P, "render_sbatch", lambda template, ctx: cap.update(t=template, ctx=ctx) or "s"
    )
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    advance_one(_config(tmp_path), stage, "008", "", **params)
    return render_sbatch(cap["t"], cap["ctx"])


@pytest.mark.parametrize("stage", ["fmriprep", "mriqc"])
def test_a_script_states_its_memory_once(monkeypatch, tmp_path, stage):
    """The allocation is authoritative and the tool's ceiling is derived from it.

    fMRIPrep used to carry both ``#SBATCH --mem=48G`` and ``--mem-mb 32768``,
    from two config keys with nothing relating them, and warned ``Some nodes
    exceed the total amount of memory available (32.77GB)`` on a run that had
    48 GB. ``config.tool_mem_gb`` says why the allocation is the side that wins.
    """
    alloc, told = _mem_numbers(_real_script(monkeypatch, tmp_path, stage), stage)
    assert told == alloc - MEM_HEADROOM_GB


@pytest.mark.parametrize("stage", ["fmriprep", "mriqc"])
def test_raising_the_memory_knob_moves_both_numbers(monkeypatch, tmp_path, stage):
    """The GUI knob names the allocation, so an operator cannot raise one side.

    Letting it set only the tool's target is the same bug wearing a slider: the
    job would keep the cgroup limit it had and be OOM-killed at the old ceiling.
    """
    script = _real_script(monkeypatch, tmp_path, stage, mem_gb=64)
    assert _mem_numbers(script, stage) == (64, 64 - MEM_HEADROOM_GB)


def _cpu_numbers(script):
    """(allocated cpus, --nprocs) read back out of a rendered script."""
    alloc = re.search(r"#SBATCH --cpus-per-task=(\d+)", script).group(1)
    told = re.search(r"--nprocs (\d+)", script).group(1)
    return int(alloc), int(told)


@pytest.mark.parametrize("stage", ["fmriprep", "mriqc"])
def test_a_script_states_its_cpus_once(monkeypatch, tmp_path, stage):
    """``--nprocs`` *is* the allocation's CPUs — no headroom, unlike memory.

    Both tools document ``--nprocs`` as a budget counted across all their
    processes, which is the same quantity ``--cpus-per-task`` grants, so there is
    nothing to hold back. fMRIPrep took it from a separate ``[fmriprep] nprocs``
    that happened to agree with the allocation, which is not the same as being
    derived from it.
    """
    alloc, told = _cpu_numbers(_real_script(monkeypatch, tmp_path, stage))
    assert told == alloc


@pytest.mark.parametrize("stage", ["fmriprep", "mriqc"])
def test_raising_the_cpu_knob_moves_both_numbers(monkeypatch, tmp_path, stage):
    """As with memory: an operator cannot raise one side and not the other.

    Only fMRIPrep exposes the knob today. MRIQC honours the parameter anyway, and
    is covered here for the same reason it accepts it: a stage that ignores what
    its twin acts on is how the next knob gets wired up to nothing.
    """
    assert _cpu_numbers(_real_script(monkeypatch, tmp_path, stage, nprocs=16)) == (16, 16)


@pytest.mark.parametrize("nprocs", [None, 16])
def test_mriqc_runs_one_multithreaded_node_at_a_time(monkeypatch, tmp_path, nprocs):
    """``--omp-nthreads`` tracks ``--nprocs``, which is what bounds the memory.

    MRIQC's scheduler admits a node when a process slot and its *declared*
    ``mem_gb`` both fit, and synthstrip declares nothing — so it is admitted
    against nipype's 0.2 GB default and ``--mem-gb`` never restrains it. Threads
    are the part the scheduler honours: equal to ``--nprocs``, one such node fills
    the slots and the rest wait. Left unset MRIQC reads the image's
    ``OMP_NUM_THREADS=1``, and ``--nprocs`` synthstrips ran together at 12.25 GB
    each, which OOM-killed 9 of a beta user's 14 runs at the 32 GB default.

    Parametrised over the knob because the flags have to move together: a raised
    CPU count that lifted ``--nprocs`` alone would restore the failure exactly.
    """
    params = {} if nprocs is None else {"nprocs": nprocs}
    script = _real_script(monkeypatch, tmp_path, "mriqc", **params)
    alloc, told = _cpu_numbers(script)
    omp = int(re.search(r"--omp-nthreads (\d+)", script).group(1))
    assert omp == told == alloc


@pytest.mark.parametrize("key", ["mem_gb", "nprocs"])
def test_a_config_that_still_pins_an_fmriprep_resource_is_refused(monkeypatch, tmp_path, key):
    """Not ignored — the key reads as the number in force, and would not be one.

    The same rule as every other option that cannot do what it says: raise, so
    the operator fixes the config, rather than submit a job whose real resources
    are numbers they never wrote.
    """
    cfg = _config(tmp_path)
    cfg["fmriprep"] = {key: 32}
    with pytest.raises(PipelineError, match="no longer read"):
        advance_one(cfg, "fmriprep", "008", "")


# ---- live-state fusion (survey_live) + run gating ---------------------------

_COLS = ["subject", "session", "ingested", "converted", "fmriprep", "mriqc"]


def _fake_matrix(row):
    return pd.DataFrame([row], columns=_COLS)


def _patch_survey(monkeypatch, row, active=None, hist=None):
    monkeypatch.setattr(P, "survey_project", lambda cfg: _fake_matrix(row))
    monkeypatch.setattr(P, "list_jobs", lambda: active or [])
    monkeypatch.setattr(P, "job_history", lambda days=7: hist or [])


def test_survey_live_overlays_running_and_blocks_run(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "partial",
            "mriqc": "missing",
        },
        active=[JobInfo(job_id="1", name="fmriprep_04", state="RUNNING", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == "running"
    # partial-on-disk but a live job → must NOT be runnable (no double-submit).
    assert stage_runnable(row, "fmriprep") is False


_NORDIC_ROW = {
    "subject": "04",
    "session": "01",
    "ingested": "complete",
    "converted": "complete",
    "nordic": "partial",
    "fmriprep": "missing",
    "mriqc": "missing",
}


def _patch_nordic_survey(monkeypatch, active=None, hist=None):
    _patch_survey(monkeypatch, _NORDIC_ROW, active=active, hist=hist)
    monkeypatch.setattr(P, "survey_project", lambda cfg: pd.DataFrame([_NORDIC_ROW]))


def _array_task(task, state):
    return JobInfo(
        job_id=f"500_{task}",
        name="nordic_04_01",
        state=state,
        partition="c",
        submit_time="2026-12-02T10:00:00",
    )


@pytest.mark.parametrize("order", ["failed_first", "failed_last"])
def test_one_failed_array_task_reads_failed_whatever_the_listing_order(monkeypatch, order):
    """sacct lists every task of a NORDIC array under one name, with one submit
    time and one base id. A COMPLETED task listed after the FAILED one hid the
    failure."""
    tasks = [_array_task(1, "FAILED"), _array_task(2, "COMPLETED"), _array_task(3, "COMPLETED")]
    if order == "failed_last":
        tasks.reverse()
    _patch_nordic_survey(monkeypatch, hist=tasks)
    assert survey_live({}).iloc[0]["nordic_job"] == "failed"


def test_a_running_array_with_pending_tasks_reads_running(monkeypatch):
    active = [_array_task(1, "RUNNING"), _array_task(2, "PENDING")]
    _patch_nordic_survey(monkeypatch, active=active)
    assert survey_live({}).iloc[0]["nordic_job"] == "running"


def test_survey_live_pending_reads_queued(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        active=[JobInfo(job_id="1", name="fmriprep_04", state="PENDING", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == "queued"
    assert stage_runnable(row, "fmriprep") is False


def test_survey_live_complete_not_downgraded_by_stale_failure(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "complete",
            "mriqc": "missing",
        },
        hist=[JobInfo(job_id="9", name="fmriprep_04", state="FAILED", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == ""  # filesystem COMPLETE wins over stale sacct FAIL
    assert stage_runnable(row, "fmriprep") is False


def test_survey_live_failed_overlay_is_runnable(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[JobInfo(job_id="9", name="fmriprep_04", state="TIMEOUT", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == "failed"
    assert stage_runnable(row, "fmriprep") is True


def test_survey_live_failed_but_later_completed_is_not_failed(monkeypatch):
    """A later COMPLETED clears the earlier FAILED — and the sacct rows are given
    newest-first, so this fails if the reduction is order-insensitive.

    The version of this test that shipped listed them oldest-first, which the
    old two-unordered-sets implementation passed either way round. It asserted
    the right answer while proving nothing about chronology.
    """
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[
            JobInfo(
                job_id="9",
                name="dcm2bids_04",
                state="COMPLETED",
                partition="c",
                submit_time="2026-07-22T11:00:00",
            ),
            JobInfo(
                job_id="8",
                name="dcm2bids_04",
                state="FAILED",
                partition="c",
                submit_time="2026-07-22T09:00:00",
            ),
        ],
    )
    row = survey_live({}).iloc[0]
    assert row["converted_job"] == ""


def test_survey_live_completed_then_failed_shows_the_failure(monkeypatch):
    """The chronology nobody tested (DB-006).

    History reduced to "names that failed" and "names that completed", and a
    failure was reported only when a name was in the first and not the second.
    So once a job name had ever completed, no later failure could ever surface —
    for the remaining seven days of the sacct window the retry's failure was
    invisible and the cell read as quietly idle.
    """
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[
            JobInfo(
                job_id="8",
                name="dcm2bids_04",
                state="COMPLETED",
                partition="c",
                submit_time="2026-07-22T09:00:00",
            ),
            JobInfo(
                job_id="9",
                name="dcm2bids_04",
                state="FAILED",
                partition="c",
                submit_time="2026-07-22T11:00:00",
            ),
        ],
    )
    row = survey_live({}).iloc[0]
    assert row["converted_job"] == "failed"


def test_survey_live_orders_attempts_by_job_id_without_timestamps(monkeypatch):
    """sacct can report Submit as 'Unknown'; the numeric job id still orders."""
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[
            JobInfo(
                job_id="120",
                name="dcm2bids_04",
                state="FAILED",
                partition="c",
                submit_time="Unknown",
            ),
            JobInfo(
                job_id="99",
                name="dcm2bids_04",
                state="COMPLETED",
                partition="c",
                submit_time="Unknown",
            ),
        ],
    )
    # 120 > 99 numerically; a string compare would put "99" last and hide the fail.
    assert survey_live({}).iloc[0]["converted_job"] == "failed"


def test_survey_live_an_active_retry_outranks_any_history(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        active=[JobInfo(job_id="10", name="dcm2bids_04", state="RUNNING", partition="c")],
        hist=[
            JobInfo(
                job_id="9",
                name="dcm2bids_04",
                state="FAILED",
                partition="c",
                submit_time="2026-07-22T09:00:00",
            )
        ],
    )
    assert survey_live({}).iloc[0]["converted_job"] == "running"


def test_survey_live_with_jobs_returns_single_pull_index(monkeypatch):
    active = [JobInfo(job_id="1", name="fmriprep_04", state="RUNNING", partition="c")]
    hist = [JobInfo(job_id="9", name="mriqc_04", state="COMPLETED", partition="c")]
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "partial",
            "mriqc": "complete",
        },
        active=active,
        hist=hist,
    )
    matrix, jobs = survey_live({}, with_jobs=True)
    assert matrix.iloc[0]["fmriprep_job"] == "running"
    # the raw JobInfo lists and an id-index come from the SAME pull
    assert {j.job_id for j in jobs["active"]} == {"1"}
    assert {j.job_id for j in jobs["history"]} == {"9"}
    assert jobs["by_id"]["1"].name == "fmriprep_04"
    assert jobs["by_id"]["9"].state == "COMPLETED"


def test_survey_live_default_return_is_matrix_only(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
    )
    out = survey_live({})  # no with_jobs → bare DataFrame, back-compat
    assert isinstance(out, pd.DataFrame)


def test_stage_runnable_dependency_gating(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "missing",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
    )
    row = survey_live({}).iloc[0]
    assert stage_runnable(row, "converted") is True  # ingested complete → go
    assert stage_runnable(row, "fmriprep") is False  # converted not complete → gated


def test_effective_dependencies_use_nordic():
    off = {}
    on = {"nordic": {"use_nordic": True}}
    # fMRIPrep swings from converted -> nordic when use_nordic is on.
    assert effective_dependencies(off, "fmriprep") == ("converted",)
    assert effective_dependencies(on, "fmriprep") == ("nordic",)
    # Other stages are unaffected; NORDIC stays a converted producer.
    assert effective_dependencies(on, "mriqc") == ("converted",)
    assert effective_dependencies(on, "nordic") == ("converted",)
    assert effective_dependencies(on, "converted") == ("ingested",)
    # The root stage has no dependencies, and an unknown stage has none either.
    assert effective_dependencies(on, "ingested") == ()
    assert effective_dependencies(on, "nonesuch") == ()


def test_effective_dependencies_external_freesurfer():
    fs_on = {"freesurfer": {"use_external": True}}
    both = {"freesurfer": {"use_external": True}, "nordic": {"use_nordic": True}}
    # The recon joins as a SECOND producer of fMRIPrep — alongside whichever
    # input producer the project uses — and stays a converted producer itself.
    assert effective_dependencies(fs_on, "fmriprep") == ("converted", "freesurfer")
    assert effective_dependencies(both, "fmriprep") == ("nordic", "freesurfer")
    assert effective_dependencies(both, "freesurfer") == ("converted",)
    # MRIQC keeps grading the raw acquisition regardless.
    assert effective_dependencies(both, "mriqc") == ("converted",)


def test_stage_runnable_use_nordic_gates_fmriprep_on_nordic():
    # converted done, nordic not yet: fMRIPrep is runnable normally but gated
    # when use_nordic is on (its input doesn't exist yet).
    row = {
        "subject": "08",
        "session": "",
        "ingested": "complete",
        "converted": "complete",
        "nordic": "missing",
        "fmriprep": "missing",
        "mriqc": "missing",
        "converted_job": "",
        "nordic_job": "",
        "fmriprep_job": "",
        "mriqc_job": "",
    }
    assert stage_runnable(row, "fmriprep") is True  # static dep = converted
    assert (
        stage_runnable(row, "fmriprep", {"containers": TOOL_VERSIONS}) is True
    )  # config off = converted
    on = {"nordic": {"use_nordic": True}, "containers": TOOL_VERSIONS}
    assert stage_runnable(row, "fmriprep", on) is False
    # Once NORDIC completes, the use_nordic gate opens.
    row2 = {**row, "nordic": "complete"}
    assert stage_runnable(row2, "fmriprep", on) is True


def _patch_fmriprep_deps(monkeypatch, tmp_path, denoised, raw=None):
    """Stub fMRIPrep + NORDIC deps; capture the rendered context. Returns cap dict.

    *raw* is what the raw BIDS tree holds; by default the same runs as *denoised*.
    """
    import duckbrain.core.fmriprep as F
    import duckbrain.core.nordic as N

    (tmp_path / "fs").mkdir()
    lic = tmp_path / "fs" / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)
    monkeypatch.setattr(F, "write_bids_filter", lambda path, **kw: path)
    monkeypatch.setattr(
        N,
        "get_bold_runs",
        lambda root, sub, ses: (
            denoised
            if str(root).endswith("/derivatives/nordic")
            else (denoised if raw is None else raw)
        ),
    )
    built = {}
    monkeypatch.setattr(N, "build_nordic_bids_input", lambda **kw: built.update(kw) or tmp_path)
    cap = {"built": built}
    monkeypatch.setattr(P, "render_sbatch", lambda t, ctx: cap.update(ctx=ctx) or "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    return cap


def test_fmriprep_use_nordic_swaps_input_to_bids_format(monkeypatch, tmp_path):
    cap = _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[tmp_path / "b_bold.nii.gz"])
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    advance_one(cfg, "fmriprep", "008", "")
    # fMRIPrep reads the assembled bids_format tree, not raw BIDS.
    assert cap["ctx"]["bids_dir"].endswith("/derivatives/nordic/bids_format")
    assert cap["built"]["subject"] == "008"


def test_fmriprep_use_nordic_without_denoised_raises(monkeypatch, tmp_path):
    # Raw BIDS holds a BOLD: a unit with none has nothing for NORDIC to do and
    # is launched (test_an_anat_only_unit_launches_without_nordic_output).
    raw = [tmp_path / "sub-008_task-x_bold.nii.gz"]
    _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[], raw=raw)
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    with pytest.raises(PipelineError, match="no NORDIC-denoised"):
        advance_one(cfg, "fmriprep", "008", "")


def test_fmriprep_use_nordic_refuses_a_partly_denoised_session(monkeypatch, tmp_path):
    """One finished NORDIC task used to be enough to launch fMRIPrep on a
    tree that was mostly raw sidecars without their denoised BOLDs."""
    raw = [tmp_path / f"sub-008_task-x_run-{i}_bold.nii.gz" for i in (1, 2, 3)]
    _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=raw[:1], raw=raw)
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    with pytest.raises(PipelineError, match="2 BOLD run") as e:
        advance_one(cfg, "fmriprep", "008", "")
    assert "run-2" in str(e.value) and "run-3" in str(e.value)


def test_fmriprep_use_nordic_matches_an_uncompressed_raw_run(monkeypatch, tmp_path):
    """NORDIC writes .nii.gz whatever it read, so a raw .nii run is covered."""
    _patch_fmriprep_deps(
        monkeypatch,
        tmp_path,
        denoised=[tmp_path / "sub-008_task-x_bold.nii.gz"],
        raw=[tmp_path / "sub-008_task-x_bold.nii"],
    )
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    advance_one(cfg, "fmriprep", "008", "")


def test_fmriprep_without_use_nordic_reads_raw_bids(monkeypatch, tmp_path):
    cap = _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[])
    cfg = _config(tmp_path)  # no [nordic] -> use_nordic defaults off
    advance_one(cfg, "fmriprep", "008", "")
    assert cap["ctx"]["bids_dir"] == str(tmp_path)  # raw bids_dir, tree never built
    assert cap["built"] == {}


def test_survey_live_multisession_join_key(monkeypatch):
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "01",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        active=[JobInfo(job_id="1", name="fmriprep_04_01", state="RUNNING", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == "running"


def test_survey_live_graceful_when_slurm_unavailable(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("squeue: command not found")

    monkeypatch.setattr(
        P,
        "survey_project",
        lambda cfg: _fake_matrix(
            {
                "subject": "04",
                "session": "",
                "ingested": "complete",
                "converted": "complete",
                "fmriprep": "missing",
                "mriqc": "missing",
            }
        ),
    )
    monkeypatch.setattr(P, "list_jobs", boom)
    monkeypatch.setattr(P, "job_history", boom)
    row = survey_live({}).iloc[0]
    assert row["fmriprep_job"] == ""  # no overlay, no crash
    assert stage_runnable(row, "fmriprep") is True


# ---- durable submission log -------------------------------------------------


def test_advance_one_records_submission(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    cfg = _config(tmp_path)
    advance_one(cfg, "converted", "008", "01")
    subs = read_submissions(cfg)
    assert len(subs) == 1
    r = subs.iloc[0]
    assert (r["stage"], r["subject"], r["session"], r["job_id"]) == (
        "converted",
        "008",
        "01",
        "JOB123",
    )
    assert r["timestamp"]  # non-empty ISO stamp
    # Provenance is captured alongside the launch (container from the stubbed
    # get_container_path; no version key in the test config, so tool_version is "").
    assert (r["tool"], r["runtime"]) == ("dcm2bids", "cont.simg")


# ---- the request record (docs/sanity-checks.md, Slice B) --------------------


def test_advance_one_writes_a_request_record(monkeypatch, tmp_path):
    """`script_path` makes the ask recoverable by re-parsing bash; the request
    record is the ask itself, machine-readable, one file per job id."""
    import json

    _patch_dcm2bids(monkeypatch, tmp_path, {})
    cfg = _config(tmp_path)
    advance_one(cfg, "converted", "008", "01")

    path = Path(read_submissions(cfg).iloc[0]["request_path"])
    assert path == tmp_path / "code" / "logs" / "requests" / "JOB123.json"
    record = json.loads(path.read_text())
    assert (record["stage"], record["subject"], record["session"], record["job_id"]) == (
        "converted",
        "008",
        "01",
        "JOB123",
    )
    assert record["duckbrain"]  # provenance: git describe of the checkout
    # The launch's own choices are recorded...
    assert record["request"]["force"] is False
    assert "slurm" in record["request"]
    # ...study-wide config state is not — it is every launch's, not this one's.
    assert "paths" not in record["request"]
    assert "containers" not in record["request"]


def test_fmriprep_request_records_the_resolved_ask(monkeypatch, tmp_path):
    """The record holds the values after params-over-config fallback — resolved
    `output_spaces` as a list, the allocation, the flags — because 'requested vs
    written spaces' has to read the ask exactly as the sbatch got it."""
    import json

    import duckbrain.core.fmriprep as F

    (tmp_path / "fs").mkdir()
    lic = tmp_path / "fs" / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda cfg: "cont.simg")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J77")

    advance_one(
        _config(tmp_path),
        "fmriprep",
        "008",
        "",
        output_spaces="MNI152NLin2009cAsym:res-2 fsaverage6",
        anat_only=True,
    )
    record = json.loads((tmp_path / "code" / "logs" / "requests" / "J77.json").read_text())
    assert record["request"]["output_spaces"] == ["MNI152NLin2009cAsym:res-2", "fsaverage6"]
    assert record["request"]["anat_only"] is True
    assert record["request"]["extra_flags"] == ""
    assert record["request"]["slurm"]["cpus"]  # the SLURM ask rides along


def test_a_request_record_failure_does_not_sink_the_submission(monkeypatch, tmp_path):
    """Same contract as the TSV row: recording must never cost a launch — and a
    failure in the JSON half must not take the TSV row down with it."""

    def boom(*args, **kwargs):
        raise OSError("disk full")

    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    monkeypatch.setattr(P, "record_request", boom)
    cfg = _config(tmp_path)
    assert advance_one(cfg, "converted", "008", "") == "JOB123"
    r = read_submissions(cfg).iloc[0]
    assert r["job_id"] == "JOB123"
    assert r["request_path"] == ""


# ---- run provenance ---------------------------------------------------------


def test_run_provenance_reads_version_and_container(monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F

    monkeypatch.setattr(F, "get_container_path", lambda cfg: "/imgs/fmriprep-24.1.1.sif")
    cfg = _config(tmp_path)
    cfg["containers"] = {"fmriprep_version": "24.1.1"}
    prov = run_provenance(cfg, "fmriprep")
    assert prov["tool"] == "fmriprep"
    assert prov["tool_version"] == "24.1.1"
    assert prov["runtime"] == "fmriprep-24.1.1.sif"  # basename only
    assert prov["input_variant"] == "raw"


def test_run_provenance_fmriprep_input_variant_nordic(monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F

    monkeypatch.setattr(F, "get_container_path", lambda cfg: "fmriprep.sif")
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    assert run_provenance(cfg, "fmriprep")["input_variant"] == "nordic"


def test_run_provenance_degrades_when_container_unresolvable(tmp_path):
    # No containers config and no stubbed resolver — every field falls back to "",
    # never raising, so provenance can't sink a submission.
    prov = run_provenance({**_config(tmp_path), "containers": {}}, "mriqc")
    assert prov["tool"] == "mriqc"
    assert prov["tool_version"] == ""
    assert prov["runtime"] == ""
    assert prov["input_variant"] == "raw"


def test_run_provenance_nordic_without_a_toolbox_has_no_version(tmp_path):
    prov = run_provenance(_config(tmp_path), "nordic")
    assert prov["tool"] == "nordic"
    assert prov["tool_version"] == ""  # no toolbox configured: unknowable, not guessed
    assert prov["runtime"] == ""  # NORDIC runs no container, ever
    assert prov["code_source"] == ""
    assert prov["input_variant"] == "raw"


def test_unset_toolbox_never_describes_the_current_directory(monkeypatch, tmp_path):
    """Regression: Path("") is `.`, so an unset nordic_toolbox_dir used to
    resolve to the CWD and record *duckbrain's own* git version as the
    toolbox's. Silently wrong provenance is worse than none."""
    monkeypatch.chdir(tmp_path)  # any repo-like CWD must not leak in
    cfg = _config(tmp_path)
    cfg["paths"]["nordic_toolbox_dir"] = ""
    prov = run_provenance(cfg, "nordic")
    assert prov["tool_version"] == ""
    assert prov["code_source"] == ""


def test_run_provenance_nordic_reads_the_toolbox_checkout(tmp_path):
    repo = _git_repo(
        tmp_path / "NORDIC_Raw", remote="https://github.com/SteenMoeller/NORDIC_Raw.git"
    )
    cfg = _config(tmp_path)
    cfg["paths"]["nordic_toolbox_dir"] = str(repo)
    prov = run_provenance(cfg, "nordic")
    sha = _sha(repo)
    assert prov["tool"] == "nordic"
    assert prov["tool_version"] == sha  # no tags yet: --always gives the sha
    assert prov["code_source"] == f"SteenMoeller/NORDIC_Raw@{sha}"
    assert prov["runtime"] == ""


def test_run_provenance_nordic_records_matlab_as_its_runtime(tmp_path):
    """NORDIC's two axes land in the same pair of slots a container stage uses:
    the runtime slot is free precisely because NORDIC runs no image."""
    repo = _git_repo(
        tmp_path / "NORDIC_Raw", remote="https://github.com/SteenMoeller/NORDIC_Raw.git"
    )
    cfg = _config(tmp_path)
    cfg["paths"]["nordic_toolbox_dir"] = str(repo)
    cfg["nordic"] = {"matlab_module": "matlab/R2024a"}
    prov = run_provenance(cfg, "nordic")
    assert prov["runtime"] == "matlab/R2024a"  # what ran it
    assert prov["code_source"].startswith("SteenMoeller/NORDIC_Raw@")  # where code came from


def test_run_provenance_container_stage_runtime_is_the_image(monkeypatch, tmp_path):
    """The mirror: for a container the image *is* the runtime."""
    import duckbrain.core.fmriprep as F

    monkeypatch.setattr(F, "get_container_path", lambda cfg: tmp_path / "fmriprep-24.1.1.sif")
    prov = run_provenance(_config(tmp_path), "fmriprep")
    assert prov["runtime"] == "fmriprep-24.1.1.sif"


def test_nordic_stamp_records_matlab_as_its_own_generatedby_entry(monkeypatch, tmp_path):
    import json

    import duckbrain.core.nordic as N

    monkeypatch.setattr(N, "get_bold_runs", lambda bids, sub, ses: [tmp_path / "a_bold.nii.gz"])
    monkeypatch.setattr(P, "build_context", lambda *a, **k: {})
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: "#script")
    monkeypatch.setattr(P, "submit_job", lambda script, job_name, scripts_dir=None: "JOBN")
    cfg = _with_toolbox(_config(tmp_path), tmp_path)
    cfg["nordic"] = {"matlab_module": "matlab/R2024a"}
    advance_one(cfg, "nordic", "008", "")
    desc = json.loads(
        (tmp_path / "derivatives" / "nordic" / "dataset_description.json").read_text()
    )
    # GeneratedBy is a list, so MATLAB — a genuine second tool in the chain, with
    # no dedicated BIDS field — earns its own entry.
    assert [g["Name"] for g in desc["GeneratedBy"]] == ["duckbrain", "nordic", "matlab"]
    assert desc["GeneratedBy"][2]["Version"] == "R2024a"


def test_run_provenance_nordic_marks_a_locally_edited_toolbox_dirty(tmp_path):
    """A hand-edited NIFTI_NORDIC.m makes results unreproducible — that belongs
    in the record."""
    repo = _git_repo(tmp_path / "NORDIC_Raw")
    (repo / "NIFTI_NORDIC.m").write_text("% locally hacked\n")
    cfg = _config(tmp_path)
    cfg["paths"]["nordic_toolbox_dir"] = str(repo)
    assert run_provenance(cfg, "nordic")["tool_version"].endswith("-dirty")


def test_read_submissions_backfills_legacy_columns(tmp_path):
    # A log written before provenance columns existed still reads back with the
    # full schema (new columns empty), so consumers can rely on it.
    cfg = _config(tmp_path)
    log = tmp_path / "code" / "logs" / "submissions.tsv"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("timestamp\tsubject\tsession\tstage\tjob_id\n2026-01-01\t01\t\tfmriprep\tJ1\n")
    df = read_submissions(cfg)
    assert list(df.columns) == list(P._SUBMISSION_COLUMNS)
    assert df.iloc[0]["tool"] == ""
    assert df.iloc[0]["job_id"] == "J1"


def test_export_only_is_not_recorded(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    monkeypatch.setattr(P, "export_script", lambda content, path: path)
    cfg = _config(tmp_path)
    advance_one(cfg, "converted", "008", "", export_only=True)
    assert read_submissions(cfg).empty


def test_read_submissions_limit_and_order(tmp_path):
    cfg = _config(tmp_path)
    for i in range(5):
        record_submission(cfg, "fmriprep", f"{i:03d}", "", f"J{i}")
    recent = read_submissions(cfg, limit=3)
    assert list(recent["subject"]) == ["002", "003", "004"]  # tail, oldest-first


# ---- legacy submission-log migration ----------------------------------------
#
# Provenance columns were added after logs existed in the wild. Real case
# (divatten_gui_beta, 2026-07-16): a log with the original 5-column header
# `timestamp/subject/session/stage/job_id`. Appending a wider provenance row
# under that narrower header produces a ragged file that pd.read_csv refuses
# outright — taking the log, the Job Monitor, and every log-overlay consistency
# check down with it on the next launch.


def _git_repo(path, remote=None):
    """A throwaway git checkout, standing in for a user's NORDIC_Raw clone."""
    import subprocess

    path.mkdir(parents=True, exist_ok=True)

    def run(*a):
        return subprocess.run(["git", "-C", str(path), *a], check=True, capture_output=True)

    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    (path / "NIFTI_NORDIC.m").write_text("% stub\n")
    run("add", "-A")
    run("commit", "-qm", "initial")
    if remote:
        run("remote", "add", "origin", remote)
    return path


def _sha(path):
    import subprocess

    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


_LEGACY_HEADER = "timestamp\tsubject\tsession\tstage\tjob_id"
_LEGACY_ROWS = [
    "2026-07-10T13:56:08\t008\t\tconverted\t45191143",
    "2026-07-15T13:31:43\t04\t\tnordic\t45428802",
]


def _write_legacy_log(cfg):
    path = Path(cfg["paths"]["log_dir"]) / "submissions.tsv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([_LEGACY_HEADER, *_LEGACY_ROWS]) + "\n")
    return path


def test_appending_to_a_legacy_log_keeps_it_readable(tmp_path):
    cfg = _config(tmp_path)
    _write_legacy_log(cfg)
    record_submission(
        cfg,
        "fmriprep",
        "099",
        "",
        "J999",
        tool="fmriprep",
        runtime="fmriprep-24.1.1.simg",
        input_variant="raw",
    )
    df = read_submissions(cfg)  # must not raise
    assert len(df) == 3
    assert list(df["job_id"]) == ["45191143", "45428802", "J999"]


def test_migration_preserves_legacy_rows_by_column_name(tmp_path):
    cfg = _config(tmp_path)
    _write_legacy_log(cfg)
    record_submission(cfg, "fmriprep", "099", "", "J999", tool="fmriprep")
    df = read_submissions(cfg)
    legacy = df.iloc[0]
    # No data shifted columns; new fields fill empty rather than borrowing values.
    assert legacy["subject"] == "008"
    assert legacy["stage"] == "converted"
    assert legacy["job_id"] == "45191143"
    assert legacy["runtime"] == ""
    assert legacy["code_source"] == ""


def test_migration_is_idempotent(tmp_path):
    cfg = _config(tmp_path)
    _write_legacy_log(cfg)
    record_submission(cfg, "fmriprep", "01", "", "J1")
    record_submission(cfg, "fmriprep", "02", "", "J2")
    path = Path(cfg["paths"]["log_dir"]) / "submissions.tsv"
    header_lines = [ln for ln in path.read_text().splitlines() if ln.startswith("timestamp\t")]
    assert len(header_lines) == 1
    assert len(read_submissions(cfg)) == 4


_RENAMED_HEADER = (
    "timestamp\tsubject\tsession\tstage\ttool\ttool_version\t"
    "container\tcontainer_source\tinput_variant\tjob_id"
)
_RENAMED_ROW = (
    "2026-07-16T10:00:00\t01\t\tfmriprep\tfmriprep\t24.1.1\t"
    "fmriprep-24.1.1.simg\tnipreps/fmriprep:24.1.1\traw\tJ1"
)


def test_migration_carries_renamed_columns_rather_than_dropping_them(tmp_path):
    """container/container_source were renamed to runtime/code_source. The
    migration maps rows by *name* and rewrites the file in place, so without a
    rename map those values would be silently and permanently lost."""
    cfg = _config(tmp_path)
    path = Path(cfg["paths"]["log_dir"])
    path.mkdir(parents=True, exist_ok=True)
    (path / "submissions.tsv").write_text(_RENAMED_HEADER + "\n" + _RENAMED_ROW + "\n")

    record_submission(cfg, "fmriprep", "02", "", "J2", tool="fmriprep")
    df = read_submissions(cfg)
    old = df.iloc[0]
    assert old["runtime"] == "fmriprep-24.1.1.simg"
    assert old["code_source"] == "nipreps/fmriprep:24.1.1"
    assert old["tool_version"] == "24.1.1"


def test_read_submissions_renames_without_migrating(tmp_path):
    """Reading alone must not require a write — an old-named log still reads."""
    cfg = _config(tmp_path)
    path = Path(cfg["paths"]["log_dir"])
    path.mkdir(parents=True, exist_ok=True)
    (path / "submissions.tsv").write_text(_RENAMED_HEADER + "\n" + _RENAMED_ROW + "\n")
    df = read_submissions(cfg)
    assert df.iloc[0]["runtime"] == "fmriprep-24.1.1.simg"
    assert df.iloc[0]["code_source"] == "nipreps/fmriprep:24.1.1"


def test_migration_rewrites_a_stale_named_header(tmp_path):
    """Same width, old names: still needs rewriting, or the header stays wrong
    on disk forever (the parser renames on read, hiding it)."""
    cfg = _config(tmp_path)
    path = Path(cfg["paths"]["log_dir"])
    path.mkdir(parents=True, exist_ok=True)
    log = path / "submissions.tsv"
    log.write_text(_RENAMED_HEADER + "\n" + _RENAMED_ROW + "\n")
    record_submission(cfg, "fmriprep", "02", "", "J2", tool="fmriprep")
    assert log.read_text().splitlines()[0].split("\t")[6:8] == ["runtime", "code_source"]


def test_read_submissions_tolerates_an_already_ragged_log(tmp_path):
    """A log corrupted by a pre-migration append still reads best-effort — a
    durable record is worth more read imperfectly than not at all."""
    cfg = _config(tmp_path)
    path = _write_legacy_log(cfg)
    with open(path, "a") as f:  # the wide row that used to break the parser
        f.write(
            "2026-07-16T10:00:00\t099\t\tfmriprep\tfmriprep\t24.1.1\t"
            "fmriprep-24.1.1.simg\tnipreps/fmriprep:24.1.1\traw\tJ999\n"
        )
    df = read_submissions(cfg)
    assert len(df) == 3
    assert list(df["subject"]) == ["008", "04", "099"]


def test_submission_log_write_failure_never_sinks_submit(monkeypatch, tmp_path):
    cap = {}
    _patch_dcm2bids(monkeypatch, tmp_path, cap)
    monkeypatch.setattr(
        P, "record_submission", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
    )
    # Submission still returns its job id despite the logging blowup.
    assert advance_one(_config(tmp_path), "converted", "008", "") == "JOB123"


# ---- DB-002: PARTIAL is the state that lets real failures through ------------


def test_partial_stage_lets_a_failed_badge_through(monkeypatch):
    """COMPLETE suppresses a stale sacct failure — and that rule was only safe
    once COMPLETE stopped meaning "one output exists".

    While a 1-of-4 conversion graded COMPLETE, the suppression hid the three
    genuine failures. Now that shortfall grades PARTIAL, which never reaches the
    suppression branch, so the badge appears with no change to the rule itself.
    """
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "partial",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[JobInfo(job_id="9", name="dcm2bids_04", state="FAILED", partition="c")],
    )
    row = survey_live({}).iloc[0]
    assert row["converted_job"] == "failed"


def test_complete_stage_still_suppresses_a_stale_failure(monkeypatch):
    """The other half of the rule, pinned so nobody re-derives it.

    A failed run followed by a successful re-run leaves a real FAILED record and
    a complete tree; the tree is the truth.
    """
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "complete",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
        hist=[JobInfo(job_id="9", name="dcm2bids_04", state="FAILED", partition="c")],
    )
    assert survey_live({}).iloc[0]["converted_job"] == ""


def test_a_partial_dependency_blocks_the_downstream_stage(monkeypatch):
    """The reason DB-002 was more than a display bug: a green-but-partial
    conversion unlocked preprocessing on a half-converted unit."""
    _patch_survey(
        monkeypatch,
        {
            "subject": "04",
            "session": "",
            "ingested": "complete",
            "converted": "partial",
            "fmriprep": "missing",
            "mriqc": "missing",
        },
    )
    row = survey_live({}).iloc[0]
    assert stage_runnable(row, "fmriprep") is False


# ---- DB-012: each attempt's script survives the next attempt ----------------


def _fake_sbatch(job_id):
    """Stand in for subprocess.run(['sbatch', ...])."""
    from types import SimpleNamespace

    return lambda *a, **kw: SimpleNamespace(
        returncode=0, stdout=f"Submitted batch job {job_id}\n", stderr=""
    )


def test_each_submission_keeps_its_own_script(tmp_path, monkeypatch):
    """The staged filename came from the job name alone, and a job name is
    deterministic per unit and stage — so every retry overwrote the previous
    attempt's script before submitting. After a re-run with different resources
    the failed attempt's exact command line was unrecoverable, even though its
    .out log and its submissions.tsv row both still existed."""
    import subprocess

    from duckbrain.slurm.submit import archived_script_path, submit_job

    scripts = tmp_path / "logs"

    monkeypatch.setattr(subprocess, "run", _fake_sbatch("1001"))
    submit_job("#!/bin/bash\n# attempt one, mem=32G\n", "fmriprep_04", scripts_dir=scripts)

    monkeypatch.setattr(subprocess, "run", _fake_sbatch("1002"))
    submit_job("#!/bin/bash\n# attempt two, mem=64G\n", "fmriprep_04", scripts_dir=scripts)

    first = archived_script_path(scripts, "fmriprep_04", "1001")
    second = archived_script_path(scripts, "fmriprep_04", "1002")
    assert "mem=32G" in first.read_text(), "the first attempt's script was overwritten"
    assert "mem=64G" in second.read_text()
    # ...and the convenient "latest" copy is still there.
    assert "mem=64G" in (scripts / "fmriprep_04.sbatch").read_text()


def test_a_failed_submission_archives_nothing(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from duckbrain.slurm.submit import submit_job

    scripts = tmp_path / "logs"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="Invalid partition"),
    )

    with pytest.raises(RuntimeError):
        submit_job("#!/bin/bash\n", "fmriprep_04", scripts_dir=scripts)

    assert not list(scripts.glob("fmriprep_04_*.sbatch"))


def test_submission_record_points_at_the_archived_script(tmp_path):
    """The record said which container ran but not what was asked of it."""
    config = {"paths": {"log_dir": str(tmp_path / "code" / "logs")}}
    record_submission(
        config, "fmriprep", "04", "", "1001", script_path="/logs/fmriprep_04_1001.sbatch"
    )

    log = tmp_path / "code" / "logs" / "submissions.tsv"
    header, row = log.read_text().strip().splitlines()
    assert "script_path" in header.split("\t")
    assert (
        row.split("\t")[header.split("\t").index("script_path")] == "/logs/fmriprep_04_1001.sbatch"
    )


def test_an_older_log_gains_the_script_and_request_columns(tmp_path):
    """Appending a wider row under a narrower header makes a ragged file that
    pandas refuses, taking the Job Monitor down with it."""
    log = tmp_path / "code" / "logs" / "submissions.tsv"
    log.parent.mkdir(parents=True)
    log.write_text(
        "timestamp\tsubject\tsession\tstage\ttool\ttool_version\truntime\t"
        "code_source\tinput_variant\tjob_id\n"
        "2026-07-01T10:00:00\t04\t\tfmriprep\tfmriprep\t24.1.1\timg\tsrc\traw\t900\n"
    )
    config = {"paths": {"log_dir": str(log.parent)}}
    record_submission(
        config, "mriqc", "05", "", "1001", script_path="/s.sbatch", request_path="/r.json"
    )

    lines = log.read_text().strip().splitlines()
    assert lines[0].split("\t")[-3:] == ["script_path", "request_path", "user"]
    assert lines[1].split("\t")[9] == "900"  # the old row kept its job id
    assert lines[1].split("\t")[-3:] == ["", "", ""]  # ...and fills the new fields empty
    assert lines[2].split("\t")[-3:-1] == ["/s.sbatch", "/r.json"]


# ---- freesurfer stage (external recon, docs/pipeline-extras.md §9) -----------

FS8_STAMP = "freesurfer-linux-ubuntu22.04_x86_64-8.2.0-20250101-abcdef0"
FS7_STAMP = "freesurfer-linux-centos7_x86_64-7.3.2-20220804-6354275"


def _fs_config(tmp_path, **extra):
    """A config with a fake pinned FreeSurfer install on disk."""
    cfg = _config(tmp_path)
    bindir = tmp_path / "fsinstall" / "8.2.0" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / "recon-all").write_text("#!/bin/bash\n")
    cfg["freesurfer"] = {
        "version": "8.2.0",
        "install_root": str(tmp_path / "fsinstall"),
        **extra,
    }
    return cfg


def _t1w(root, subject="008", session="01"):
    anat = root / f"sub-{subject}" / f"ses-{session}" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    (anat / f"sub-{subject}_ses-{session}_T1w.nii.gz").write_bytes(b"x")


def _recon_on_disk(tmp_path, subject="008", stamp=FS8_STAMP, complete=True):
    """A recon in the shape FS8 actually leaves: success writes a rich done
    record (END_TIME line) plus the surfaces; failure (complete=False) is the
    OOM stub pilot 46358868 wrongly imported — done file reading "1", an
    error file, no surfaces."""
    subj = tmp_path / "derivatives" / "fmriprep" / "sourcedata" / "freesurfer" / f"sub-{subject}"
    scripts = subj / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "build-stamp.txt").write_text(stamp + "\n")
    if complete:
        (scripts / "recon-all.done").write_text("------------------------------\nEND_TIME t1\n")
        for rel in (
            "surf/lh.white",
            "surf/rh.white",
            "surf/lh.pial",
            "surf/rh.pial",
            "mri/aparc+aseg.mgz",
        ):
            p = subj / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
    else:
        (scripts / "recon-all.done").write_text("1\n")
        (scripts / "recon-all.error").write_text("------------------------------\n")


def _license(monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F

    lic = tmp_path / "license.txt"
    lic.write_text("x")
    monkeypatch.setattr(F, "find_fs_license", lambda cfg: lic)


def test_freesurfer_job_is_subject_level(monkeypatch, tmp_path):
    """The session is dropped at advance_one, once: the job name carries no
    session tag and the builder sees ``session == ""`` however the launch was
    addressed — so a launch from any session row is the same one job."""
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path, session="01")
    _t1w(tmp_path, session="02")

    cap = {}
    monkeypatch.setattr(
        P, "render_sbatch", lambda template, ctx: cap.update(t=template, ctx=ctx) or "s"
    )
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: cap.update(name=n) or "J")
    advance_one(_fs_config(tmp_path), "freesurfer", "008", "02")

    assert cap["name"] == "freesurfer_008"
    assert cap["t"] == "freesurfer_recon"
    assert cap["ctx"]["session"] == ""
    assert len(cap["ctx"]["t1w_files"]) == 2  # both sessions' T1w, one recon


def test_freesurfer_without_version_pin_raises(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    cfg = _config(tmp_path)
    cfg["freesurfer"] = {"use_external": True}
    with pytest.raises(PipelineError, match=r"\[freesurfer\] version"):
        advance_one(cfg, "freesurfer", "008", "")


def test_freesurfer_missing_install_raises(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    cfg = _fs_config(tmp_path)
    cfg["freesurfer"]["version"] = "9.9.9"  # pinned, not on disk
    with pytest.raises(PipelineError, match="recon-all not found"):
        advance_one(cfg, "freesurfer", "008", "")


def test_freesurfer_no_t1w_raises(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    with pytest.raises(PipelineError, match="No T1w"):
        advance_one(_fs_config(tmp_path), "freesurfer", "008", "")


def test_freesurfer_existing_matching_recon_is_nothing_to_do(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    _recon_on_disk(tmp_path)
    with pytest.raises(PipelineError, match="nothing to do"):
        advance_one(_fs_config(tmp_path), "freesurfer", "008", "")


def test_freesurfer_existing_mismatched_recon_refused_not_clobbered(monkeypatch, tmp_path):
    """An FS7 recon at the import path — fMRIPrep's own output from a pre-toggle
    run — is refused with both versions named, never deleted or re-reconned
    over. Deleting a reconstruction is not a launcher's call."""
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    _recon_on_disk(tmp_path, stamp=FS7_STAMP)
    with pytest.raises(PipelineError, match=r"7\.3\.2.*8\.2\.0"):
        advance_one(_fs_config(tmp_path), "freesurfer", "008", "")


def _robustfov_pair(root, subject="008", session="01"):
    """A T1w and its robustfov crop — one scan under two rec- labels."""
    _t1w(root, subject, session)
    anat = root / f"sub-{subject}" / f"ses-{session}" / "anat"
    (anat / f"sub-{subject}_ses-{session}_rec-robustfov_T1w.nii").write_bytes(b"x")


def test_freesurfer_refuses_one_scan_under_two_rec_labels(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _robustfov_pair(tmp_path)
    with pytest.raises(PipelineError, match=r"\[anat\] t1w_rec"):
        advance_one(_fs_config(tmp_path), "freesurfer", "008", "")


def test_freesurfer_reads_only_the_declared_rec_label(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _robustfov_pair(tmp_path)
    cfg = _fs_config(tmp_path)
    cfg["anat"] = {"t1w_rec": "robustfov"}
    cap = {}
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: cap.update(ctx=ctx) or "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    advance_one(cfg, "freesurfer", "008", "")
    assert [Path(p).name for p in cap["ctx"]["t1w_files"]] == [
        "sub-008_ses-01_rec-robustfov_T1w.nii"
    ]


# ---- fMRIPrep import gate (--fs-no-resume) ------------------------------------


def _fmriprep_script(monkeypatch, tmp_path, cfg, session=""):
    """The sbatch text fMRIPrep would submit under *cfg*, rendered for real."""
    import duckbrain.core.fmriprep as F
    from duckbrain.slurm.templates import render_sbatch

    _license(monkeypatch, tmp_path)
    monkeypatch.setattr(F, "get_container_path", lambda c: "cont.simg")

    cap = {}
    monkeypatch.setattr(
        P, "render_sbatch", lambda template, ctx: cap.update(t=template, ctx=ctx) or "s"
    )
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    advance_one(cfg, "fmriprep", "008", session)
    return render_sbatch(cap["t"], cap["ctx"])


def test_fmriprep_without_complete_recon_refuses_to_submit(monkeypatch, tmp_path):
    """use_external on + no (or incomplete, or wrong-version) recon = the state
    where fMRIPrep would silently build or resume a recon with its own bundled
    FreeSurfer 7. The launch refuses instead (§9 Trap 1)."""
    cfg = _fs_config(tmp_path, use_external=True)
    with pytest.raises(PipelineError, match="freesurfer stage first"):
        _fmriprep_script(monkeypatch, tmp_path, cfg)
    _recon_on_disk(tmp_path, stamp=FS7_STAMP)  # wrong FreeSurfer entirely
    with pytest.raises(PipelineError, match="freesurfer stage first"):
        _fmriprep_script(monkeypatch, tmp_path, cfg)


def test_fmriprep_with_complete_recon_passes_fs_no_resume(monkeypatch, tmp_path):
    cfg = _fs_config(tmp_path, use_external=True)
    _recon_on_disk(tmp_path)
    assert "--fs-no-resume" in _fmriprep_script(monkeypatch, tmp_path, cfg)


def test_fmriprep_without_external_fs_never_passes_fs_no_resume(monkeypatch, tmp_path):
    assert "--fs-no-resume" not in _fmriprep_script(monkeypatch, tmp_path, _config(tmp_path))


# ---- the recon stage's seg_prior and t1w_dir ---------------------------------


def _fastsurfer_config(tmp_path, **extra):
    """_fs_config asking for FastSurfer, with the image on disk."""
    cfg = _fs_config(tmp_path, seg_prior="fastsurfer", fastsurfer_version="2.6.0", **extra)
    containers = tmp_path / "containers"
    containers.mkdir(exist_ok=True)
    (containers / "fastsurfer-cpu-v2.6.0.sif").write_bytes(b"x")
    cfg["paths"]["containers_dir"] = str(containers)
    return cfg


def _yado_t1w(root, subject="008", session="01", desc="yado"):
    anat = root / "derivatives" / "yado" / f"sub-{subject}" / f"ses-{session}" / "anat"
    anat.mkdir(parents=True, exist_ok=True)
    (anat / f"sub-{subject}_ses-{session}_desc-{desc}_T1w.nii.gz").write_bytes(b"x")


def _recon_ctx(monkeypatch, cfg):
    cap = {}
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: cap.update(ctx=ctx) or "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    advance_one(cfg, "freesurfer", "008", "")
    return cap["ctx"]


def test_freesurfer_default_build_is_synthseg_from_raw(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    ctx = _recon_ctx(monkeypatch, _fs_config(tmp_path))
    assert ctx["seg_prior"] == "synthseg"
    assert ctx["t1w_dir"] == ""
    assert ctx["fastsurfer_container"] == ""


@pytest.mark.parametrize(
    "extra, match",
    [
        (dict(seg_prior="fastsurfr"), "must be one of synthseg, fastsurfer"),
        (dict(seg_prior="fastsurfer"), "fastsurfer_version is not set"),
        (
            dict(seg_prior="fastsurfer", fastsurfer_version="9.9.9"),
            "FastSurfer 9.9.9 image not found",
        ),
        (dict(t1w_dir="yado"), "does not exist"),
    ],
)
def test_freesurfer_refuses_a_build_it_cannot_do(monkeypatch, tmp_path, extra, match):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    with pytest.raises(PipelineError, match=match):
        advance_one(_fs_config(tmp_path, **extra), "freesurfer", "008", "")


def test_freesurfer_fastsurfer_on_derived_t1ws(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path, session="01")
    _t1w(tmp_path, session="02")
    _yado_t1w(tmp_path, session="01")
    _yado_t1w(tmp_path, session="02")
    ctx = _recon_ctx(monkeypatch, _fastsurfer_config(tmp_path, t1w_dir="yado"))
    assert ctx["seg_prior"] == "fastsurfer"
    assert ctx["fastsurfer_version"] == "2.6.0"
    assert ctx["fastsurfer_container"].endswith("fastsurfer-cpu-v2.6.0.sif")
    assert ctx["t1w_dir"].endswith("derivatives/yado")
    assert [Path(p).name for p in ctx["t1w_files"]] == [
        "sub-008_ses-01_desc-yado_T1w.nii.gz",
        "sub-008_ses-02_desc-yado_T1w.nii.gz",
    ]


def test_freesurfer_refuses_a_derived_tree_missing_a_scan(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path, session="01")
    _t1w(tmp_path, session="02")
    _yado_t1w(tmp_path, session="01")
    with pytest.raises(PipelineError, match="sub-008_ses-02_T1w"):
        advance_one(_fs_config(tmp_path, t1w_dir="yado"), "freesurfer", "008", "")


def test_freesurfer_existing_recon_built_otherwise_is_refused_with_why(monkeypatch, tmp_path):
    _license(monkeypatch, tmp_path)
    _t1w(tmp_path)
    _recon_on_disk(tmp_path)  # complete FS8, no record: SynthSeg from raw
    with pytest.raises(PipelineError, match="built with seg_prior 'synthseg'"):
        advance_one(_fastsurfer_config(tmp_path), "freesurfer", "008", "")


def test_fmriprep_refuses_a_recon_built_otherwise_and_says_how(monkeypatch, tmp_path):
    """A complete SynthSeg recon must not be imported into a project that asked
    for FastSurfer: by every other test it is a finished FS 8.2.0 recon."""
    cfg = _fastsurfer_config(tmp_path, use_external=True)
    _recon_on_disk(tmp_path)
    with pytest.raises(PipelineError, match="it was built with seg_prior 'synthseg'"):
        _fmriprep_script(monkeypatch, tmp_path, cfg)


# ---- one output directory, two possible inputs: the clobber guard -----------
#
# fMRIPrep writes to derivatives/fmriprep whether use_nordic is on or off; the
# toggle only changes what it reads. So a launch whose input disagrees with what
# the tree already records is not a second arm, it is an overwrite of the first
# — and fMRIPrep rewrites the tree-level dataset_description on every run, so the
# whole tree's provenance flips with it (TODO #5b item 1). The tree is judged by
# the DatasetLinks.raw fMRIPrep itself writes, never by config.


def _write_fmriprep_desc(root, raw_link):
    """A fMRIPrep-written dataset_description.json, with or without its input link."""
    import json

    deriv = Path(root) / "derivatives" / "fmriprep"
    deriv.mkdir(parents=True, exist_ok=True)
    desc = {
        "Name": "fMRIPrep - fMRI PREProcessing workflow",
        "BIDSVersion": "1.9.0",
        "DatasetType": "derivative",
        "GeneratedBy": [{"Name": "fMRIPrep", "Version": "25.2.5"}],
    }
    if raw_link is not None:
        desc["DatasetLinks"] = {"raw": raw_link}
    (deriv / "dataset_description.json").write_text(json.dumps(desc))


def _nordic_config(root, use_nordic):
    cfg = _config(root)
    cfg["nordic"] = {"use_nordic": use_nordic}
    return cfg


@pytest.mark.parametrize("export_only", [False, True])
def test_fmriprep_refuses_to_feed_nordic_into_a_raw_tree(monkeypatch, tmp_path, export_only):
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_fmriprep_desc(tmp_path, raw_link=str(tmp_path))
    with pytest.raises(PipelineError, match="built from raw BIDS data.*use_nordic is on"):
        advance_one(_nordic_config(tmp_path, True), "fmriprep", "008", "", export_only=export_only)
    assert not cap  # nothing rendered, submitted, or exported
    # Refused before the NORDIC input tree was assembled on disk.
    assert not (tmp_path / "derivatives" / "nordic").exists()


def test_fmriprep_refuses_to_feed_raw_into_a_nordic_tree(monkeypatch, tmp_path):
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_fmriprep_desc(tmp_path, raw_link=str(tmp_path / "derivatives/nordic/bids_format"))
    with pytest.raises(
        PipelineError, match="built from the NORDIC-denoised tree.*use_nordic is off"
    ):
        advance_one(_nordic_config(tmp_path, False), "fmriprep", "008", "")
    assert not cap


def test_fmriprep_refusal_names_the_tree_and_both_remedies(monkeypatch, tmp_path):
    _patch_fmriprep(monkeypatch, tmp_path, {})
    _write_fmriprep_desc(tmp_path, raw_link=str(tmp_path))
    with pytest.raises(PipelineError) as excinfo:
        advance_one(_nordic_config(tmp_path, True), "fmriprep", "008", "")
    msg = str(excinfo.value)
    assert str(tmp_path / "derivatives" / "fmriprep") in msg
    assert "Pipeline page" in msg  # remedy 1: make the toggle match the tree
    assert "fmriprep_raw" in msg  # remedy 2: move the tree aside, named for what it holds


def test_fmriprep_launches_when_the_tree_matches_the_toggle(monkeypatch, tmp_path):
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_fmriprep_desc(tmp_path, raw_link=str(tmp_path))
    advance_one(_nordic_config(tmp_path, False), "fmriprep", "008", "")
    assert cap["ctx"]["output_dir"] == str(tmp_path / "derivatives" / "fmriprep")


def test_fmriprep_launches_into_a_tree_that_records_no_input(monkeypatch, tmp_path):
    # An externally-run tree with no DatasetLinks cannot be judged, and refusing
    # it would leave a stage nobody can launch; a missing tree is the normal
    # first run. Neither is a clobber the guard can establish.
    cap = {}
    _patch_fmriprep(monkeypatch, tmp_path, cap)
    _write_fmriprep_desc(tmp_path, raw_link=None)
    advance_one(_nordic_config(tmp_path, False), "fmriprep", "008", "")
    assert cap
    cap.clear()
    advance_one(_nordic_config(tmp_path / "fresh", False), "fmriprep", "008", "")
    assert cap


# ---- fMRIPrep reads the same T1w the freesurfer stage does (core/anat.py) ----


def test_fmriprep_refuses_one_scan_under_two_rec_labels(monkeypatch, tmp_path):
    # fMRIPrep would not crash on the pair — it would average the scan with its
    # own crop and say nothing. So the refusal has to come from us.
    _robustfov_pair(tmp_path)
    with pytest.raises(PipelineError, match=r"\[anat\] t1w_rec"):
        _fmriprep_script(monkeypatch, tmp_path, _config(tmp_path))


@pytest.mark.parametrize("session", ["", "01"])
def test_fmriprep_filters_the_t1w_to_the_declared_rec_label(monkeypatch, tmp_path, session):
    import json

    import duckbrain.core.fmriprep as F

    _robustfov_pair(tmp_path)
    cfg = _config(tmp_path)
    cfg["anat"] = {"t1w_rec": "robustfov"}
    _license(monkeypatch, tmp_path)
    monkeypatch.setattr(F, "get_container_path", lambda c: "cont.simg")
    cap = {}
    monkeypatch.setattr(P, "render_sbatch", lambda template, ctx: cap.update(ctx=ctx) or "s")
    monkeypatch.setattr(P, "submit_job", lambda s, n, scripts_dir=None: "J")
    advance_one(cfg, "fmriprep", "008", session)

    bids_filter = json.loads(Path(cap["ctx"]["filter_file"]).read_text())
    assert bids_filter["t1w"] == {"reconstruction": "robustfov"}
    # The session restriction, when there is one, survives beside it.
    assert ("bold" in bids_filter) == bool(session)


# ---- fMRIPrep 25.2 session tracking (core/fmriprep.py) -----------------------


@pytest.mark.parametrize("session", ["", "01"])
def test_fmriprep_turns_session_tracking_off(monkeypatch, tmp_path, session):
    """25.2 tracks sessions by default, so a session job reads every session of the
    subject and the session filter contradicts it — niworkflows refuses before
    building anything ('Conflicting entities for "session"'). Off on every
    launch, the anat-only and sessionless ones too: tracking also renames the
    FreeSurfer subject away from the subject-level recon."""
    cfg = _config(tmp_path)
    cfg["containers"] = {"fmriprep_version": "25.2.5"}
    script = _fmriprep_script(monkeypatch, tmp_path, cfg, session=session)
    assert script.count("--no-track-sessions") == 1


def test_fmriprep_does_not_repeat_a_flag_the_project_already_passes(monkeypatch, tmp_path):
    cfg = _config(tmp_path)
    cfg["fmriprep"] = {"extra_flags": "--no-track-sessions --subject-anatomical-reference unbiased"}
    script = _fmriprep_script(monkeypatch, tmp_path, cfg, session="01")
    assert script.count("--no-track-sessions") == 1
    assert "--subject-anatomical-reference unbiased" in script


def test_fmriprep_before_25_2_gets_no_tracking_flag(monkeypatch, tmp_path):
    # 24.x and 25.0/25.1 reject the flag as an unknown argument.
    cfg = _config(tmp_path)
    cfg["containers"] = {"fmriprep_version": "24.1.1"}
    assert "--no-track-sessions" not in _fmriprep_script(monkeypatch, tmp_path, cfg, session="01")


@pytest.mark.parametrize(
    "flags",
    [
        "--track-sessions",
        "--subject-anatomical-reference sessionwise",
        "--subject-anatomical-reference=sessionwise",
        "--session-label 01",
    ],
)
def test_fmriprep_refuses_flags_that_hand_it_a_session_list(monkeypatch, tmp_path, flags):
    cfg = _config(tmp_path)
    cfg["fmriprep"] = {"extra_flags": flags}
    with pytest.raises(PipelineError, match="extra_flags"):
        _fmriprep_script(monkeypatch, tmp_path, cfg, session="01")
    # Refused before the filter file is written.
    assert not list(Path(cfg["paths"]["log_dir"]).glob("bids_filter_*.json"))


# ---- audit 261202 F-45.1 ----------------------------------------------------


def test_an_anat_only_unit_launches_without_nordic_output(monkeypatch, tmp_path):
    """No BOLD in raw BIDS: NORDIC has nothing to denoise, so its absence is
    no reason to refuse. The staged tree still carries the subject's anat."""
    cap = _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[], raw=[])
    cfg = _config(tmp_path)
    cfg["nordic"] = {"use_nordic": True}
    advance_one(cfg, "fmriprep", "008", "")
    assert cap["ctx"]["bids_dir"].endswith("/derivatives/nordic/bids_format")


def test_an_na_nordic_satisfies_fmriprep_but_an_na_ingest_does_not_open_conversion():
    row = {
        "subject": "08",
        "session": "",
        "ingested": "n/a",
        "converted": "complete",
        "nordic": "n/a",
        "fmriprep": "missing",
        "converted_job": "",
        "fmriprep_job": "",
    }
    on = {"nordic": {"use_nordic": True}, "containers": TOOL_VERSIONS}
    assert stage_runnable(row, "fmriprep", on) is True
    # An external-BIDS project ingests nothing; that must not offer dcm2bids.
    assert stage_runnable({**row, "converted": "missing"}, "converted", on) is False


# ---- audit 261202 F-46.1: the submissions log ---------------------------------


def test_an_empty_log_gets_a_header_and_keeps_its_first_row(tmp_path):
    cfg = _config(tmp_path)
    log = tmp_path / "code" / "logs" / "submissions.tsv"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("")
    record_submission(cfg, "fmriprep", "01", "", "J1", tool="fmriprep")
    record_submission(cfg, "fmriprep", "02", "", "J2", tool="fmriprep")
    assert list(read_submissions(cfg)["job_id"]) == ["J1", "J2"]


def test_an_undecodable_byte_neither_hides_the_log_nor_stops_logging(tmp_path):
    cfg = _config(tmp_path)
    record_submission(cfg, "fmriprep", "01", "", "J1", tool="fmriprep")
    log = tmp_path / "code" / "logs" / "submissions.tsv"
    with open(log, "ab") as f:
        f.write(b"2026-01-01\t02\t\tfmriprep\tJ2\xff\n")
    assert "J1" in list(read_submissions(cfg)["job_id"])
    record_submission(cfg, "fmriprep", "03", "", "J3", tool="fmriprep")
    assert "J3" in list(read_submissions(cfg)["job_id"])


# ---- audit 261202 F-46.3: operator extra_flags --------------------------------


@pytest.mark.parametrize("flags", ["--use-syn-sdc\n--fd-spike-threshold 0.5", "--a\r--b"])
def test_extra_flags_with_a_line_break_are_refused(monkeypatch, tmp_path, flags):
    """Rendered unquoted inside a backslash-continued command, a newline ended
    it early: the trailing --skip-bids-validation --notrack were dropped and
    the rest ran as shell commands."""
    _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[tmp_path / "b_bold.nii.gz"])
    with pytest.raises(PipelineError, match="one line"):
        advance_one(_config(tmp_path), "fmriprep", "008", "", extra_flags=flags)


def test_extra_flags_with_an_unclosed_quote_are_a_pipeline_error(monkeypatch, tmp_path):
    _patch_fmriprep_deps(monkeypatch, tmp_path, denoised=[tmp_path / "b_bold.nii.gz"])
    with pytest.raises(PipelineError, match="cannot be read"):
        advance_one(_config(tmp_path), "fmriprep", "008", "", extra_flags="--x 'open")


# ---- audit 261202 F-54 ----


def test_a_temporary_script_is_removed_after_submission(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from duckbrain.slurm.submit import submit_job

    staged = []

    def run(cmd, **kw):
        staged.append(Path(cmd[-1]))
        return SimpleNamespace(returncode=0, stdout="Submitted batch job 7\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert submit_job("#!/bin/bash\n", "fmriprep_04") == "7"
    assert staged and not staged[0].exists(), "the /tmp script was left behind"


def test_concurrent_submissions_of_one_unit_each_submit_their_own(tmp_path, monkeypatch):
    """Both staged as {job_name}.sbatch: the second overwrote the first between
    its write and its sbatch."""
    import subprocess
    from types import SimpleNamespace

    from duckbrain.slurm.submit import archived_script_path, submit_job

    scripts = tmp_path / "logs"
    read = {}

    def run(cmd, **kw):
        path = Path(cmd[-1])
        if "A" not in read:
            read["A"] = ""
            submit_job("#!/bin/bash\n# B\n", "fmriprep_04", scripts_dir=scripts)
            read["A"] = path.read_text()
            job = "1"
        else:
            read["B"] = path.read_text()
            job = "2"
        return SimpleNamespace(returncode=0, stdout=f"Submitted batch job {job}\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    submit_job("#!/bin/bash\n# A\n", "fmriprep_04", scripts_dir=scripts)
    assert "# A" in read["A"], "job 1 was submitted with the other submission's script"
    assert "# A" in archived_script_path(scripts, "fmriprep_04", "1").read_text()
    assert "# B" in archived_script_path(scripts, "fmriprep_04", "2").read_text()
    assert not list(scripts.glob(".fmriprep_04.*.sbatch")), "a staged copy was left behind"


def test_fmriprep_refuses_a_subject_level_bold_reference_per_session(monkeypatch, tmp_path):
    """Wired at the launch, not only in the helper: the session reaches the check."""
    cfg = _config(tmp_path)
    cfg["fmriprep"] = {"extra_flags": "--bold-coreg-level subject"}
    with pytest.raises(PipelineError, match="ses-01"):
        _fmriprep_script(monkeypatch, tmp_path, cfg, session="01")
