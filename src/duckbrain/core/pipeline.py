"""Pipeline controller — launch one stage for one (subject, session) unit.

The GUI pages historically inlined the "advance this unit to the next stage"
trio (``build_context`` → ``render_sbatch`` → ``submit_job``) inside their submit
loops, once per stage, with the stage-specific context assembly copy-pasted.

This module lifts that into a single reusable entry point, :func:`advance_one`,
so both the stage pages *and* the Project Status cockpit call the same code. Each
SLURM stage declares a :class:`StageSpec` (its job-name prefix, the prior stage it
depends on, and a builder that assembles the template context). See
``docs/pipeline-cockpit.md`` (TODO #0).

Ingestion is deliberately NOT launchable here: it is synchronous and maps raw
scanner folders → units (the unit doesn't exist until after it runs), so it stays
on the Data Ingestion page. Its spec is present with ``is_slurm=False`` only so
callers can reason about dependencies.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

import pandas as pd

from ..slurm.monitor import JobInfo, current_user, job_history, list_jobs
from ..slurm.submit import archived_script_path, export_script, submit_job
from ..slurm.templates import build_context, render_sbatch
from .holds import Hold, HoldsError, parse_holds
from .surveyor import Status, discover_units, survey_project, unit_status

if TYPE_CHECKING:
    from ..config import Config
    from ..slurm.templates import TemplateContext

    #: What a stage's builder is. Spelling it out is the point of the alias: a
    #: bare ``Callable`` on ``StageSpec.build`` accepted any function at all,
    #: including the wrong arity, and the four builders it holds are the four
    #: functions above.
    #:
    #: **Inside the guard, unlike the two aliases below**, and that placement is
    #: load-bearing rather than tidy. ``from __future__ import annotations``
    #: defers *annotations*; an alias is an ordinary assignment and is evaluated
    #: when the module loads, so naming ``Config`` here at module scope raises
    #: ``NameError`` on import — which mypy cannot see, because to mypy the guard
    #: is always taken. Six test files failed to collect before this moved.
    StageBuilder = Callable[[Config, str, str, str, "JobParams"], tuple[str, TemplateContext]]

#: Per-launch options — what the caller chose for *this* run, as opposed to what
#: the project is configured with. Reaches every builder as ``**params`` from a
#: GUI widget or a cockpit default, so its keys differ per stage (``force``,
#: ``reuse_anat``, ``output_spaces``, …) and its values are whatever that widget
#: produced. Every read is a ``.get()`` with a config fallback, which is what
#: makes ``dict[str, Any]`` the description rather than the shrug.
JobParams = dict[str, Any]

#: fMRIPrep's default ``--output-spaces``: the five-space public-tree set
#: (T1w + fsnative joined it 2026-09-08). One list, imported by the GUI pages
#: that surface it; ``[fmriprep].output_spaces`` in config overrides.
DEFAULT_OUTPUT_SPACES = [
    "MNI152NLin2009cAsym:res-2",
    "fsaverage6",
    "func",
    "T1w",
    "fsnative",
]


class PipelineError(RuntimeError):
    """A stage could not be launched (misconfig, missing inputs, etc.).

    Raised with a user-facing message so the caller (page or cockpit) can show it
    without a traceback.
    """


def tag_for(subject: str, session: str) -> str:
    """Job/script name fragment: ``sub_ses`` when session present, else ``sub``.

    Must match the convention the pages use so job names join back to squeue/sacct
    rows (see the cockpit plan's live-state fusion).
    """
    return f"{subject}_{session}" if session else subject


def _resolve_log_dir(config: Config) -> str:
    """Shared-FS dir for logs, submitted scripts, and filter files.

    Mirrors the pages' fallback: derived ``log_dir`` (``<project>/code/logs``), or
    ``<work_dir>/logs`` if unset. Never node-local ``work_dir`` itself.
    """
    paths = config.get("paths", {})
    return paths.get("log_dir") or f"{paths.get('work_dir', '/tmp')}/logs"


# ---- per-stage context builders --------------------------------------------
#
# Each returns ``(template_name, context)`` for render_sbatch. Params come from
# the caller (GUI widgets or cockpit defaults) via **params, falling back to
# config so a bare ``advance_one(config, stage, sub, ses)`` works.


def _build_dcm2bids(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    from ..config import write_bidsignore
    from .bids_metadata import (
        converter_generated_by,
        dataset_extra_fields,
        ensure_dataset_description,
        ensure_readme,
    )
    from .conversion import (
        dcm2bids_config_write_path,
        generate_session_config,
        get_container_path,
        resolve_dcm2bids_config_path,
        resolve_dicom_dir,
        save_dcm2bids_config,
    )
    from .conversion_check import min_bold_volumes, results_dir

    minimum = min_bold_volumes(config)  # refuses a malformed setting before any write
    sourcedata_dir = config["paths"]["sourcedata_dir"]
    bids_dir = config["paths"]["bids_dir"]
    # Top up `.bidsignore` on every conversion, not only at scaffold time. It is
    # idempotent and appends only what is missing, and this is the one choke point
    # every dcm2bids submission passes through — so a project scaffolded before an
    # entry existed still gets it. Without this, the `*_sbref.bval` entry `#19.1`
    # added would only ever reach projects created afterwards, and an existing one
    # that acquired diffusion would fail validation with nothing to explain why.
    write_bidsignore(bids_dir)
    # The two root files BIDS asks for, for the same reason and at the same point:
    # both were reachable only from buttons on the Ingestion page (the README from
    # nowhere at all), so a project nobody clicked through converted fine and then
    # failed validation for something duckbrain owed it. Both `ensure_` verbs
    # decline an existing file, so this can run at every submission without ever
    # overwriting a hand-edited description.
    #
    # Not in `scaffold_project`, unlike `.bidsignore`: that file's content is
    # config-free and these are not. At scaffold time there is no project name, no
    # authors and no converter to record, so the file would land thin and then be
    # declined here forever.
    project_name = (config.get("project") or {}).get("name", "")
    ensure_dataset_description(
        bids_dir,
        name=project_name,
        extra_fields=dataset_extra_fields(config),
        # `converting=True`: a dcm2bids submission is being built right here, so
        # the converter claim is true by construction — including for the very
        # first conversion, before any on-disk evidence of one exists.
        generated_by=converter_generated_by(config, converting=True),
    )
    ensure_readme(bids_dir, name=project_name)
    force = bool(params.get("force", False))
    container_path = get_container_path(config)
    dicom_dir = resolve_dicom_dir(sourcedata_dir, subject, session)
    cfg_path = resolve_dcm2bids_config_path(config["paths"], subject, session)
    # Reuse a previously reviewed/saved config; only auto-generate when absent.
    # Auto-generation inherits the project-wide task/run mapping (if any), so a
    # bulk/cockpit convert honors the study's once-defined task labels.
    if not cfg_path.exists():
        # Nothing reviewed anywhere, so this generates one — and it must land
        # somewhere writable, which the read resolver does not promise.
        cfg_path = dcm2bids_config_write_path(config["paths"], subject, session)
        from .dcm2bids_config import fmap_rules_from_config, task_rules_from_config
        from .dicom_inspect import nd_policy_from_config
        from .series_skip import skip_descriptions_from_config
        from .series_types import type_rules_from_config

        rules = task_rules_from_config(config)
        fmap_rules = fmap_rules_from_config(config)
        save_dcm2bids_config(
            generate_session_config(
                dicom_dir,
                subject,
                session,
                rules=rules,
                fmap_rules=fmap_rules,
                nd_duplicates=nd_policy_from_config(config),
                type_rules=type_rules_from_config(config),
                skip_descriptions=skip_descriptions_from_config(config),
                # The same image this session will convert through, so the
                # preflight's phase-encoding check reads the build that will do
                # the work. Without it this path checks less than the reviewed
                # one and submits what the Conversion page refuses.
                container=container_path,
            ),
            cfg_path,
            generated=True,
        )
    ctx = build_context(
        config,
        "dcm2bids",
        subject=subject,
        session=session,
        dicom_dir=str(dicom_dir),
        config_json=str(cfg_path),
        config_json_dir=str(cfg_path.parent),
        container_path=str(container_path),
        force=force,
        # The conversion check the job ends with (core/conversion_check.py).
        min_bold_volumes=minimum,
        check_results_dir=str(results_dir(config)),
        src_dir=str(Path(__file__).resolve().parents[2]),
        python_cmd=sys.executable,
    )
    return "dcm2bids", ctx


def _operator_flags(params: dict[str, Any], section: dict[str, Any], tool: str) -> str:
    """The operator's ``extra_flags`` for *tool*, refused if they cannot render.

    They go into the job script unquoted, as one line of a ``\\``-continued
    command (they must word-split). A newline in them ended that command early,
    dropping the flags after it (``--skip-bids-validation --notrack``) and
    running the rest as shell commands of their own. An unclosed quote raised a
    bare ``ValueError`` from ``shlex`` rather than the error every launcher
    renders.
    """
    raw = str(params.get("extra_flags", section.get("extra_flags", ""))).strip()
    if "\n" in raw or "\r" in raw:
        raise PipelineError(
            f"[{tool}] extra_flags must be one line: a line break in them ends the "
            "job's command early. Put every flag on the same line."
        )
    try:
        shlex.split(raw)
    except ValueError as exc:
        raise PipelineError(f"[{tool}] extra_flags cannot be read: {exc} ({raw!r}).") from exc
    return raw


def _fmriprep_setup(config: Config, params: JobParams) -> tuple[str, Path, Path, str]:
    """``(extra_flags, container, fs_license, output_dir)``, or the refusal.

    Shared by the two fMRIPrep stages. Everything here is a property of the
    project, checked before anything is assembled or written.
    """
    from .fmriprep import find_fs_license, get_container_path, output_arm_conflict

    fp_cfg = config.get("fmriprep", {})

    # Checked before anything touches the filesystem: these are config errors, and
    # reporting one behind a missing container or licence would bury it. A config
    # that still names a resource fMRIPrep now takes from the SLURM allocation is
    # refused rather than ignored — the key reads as the number in force, and
    # quietly would not be.
    for key, flag, slurm_key in (
        ("mem_gb", "--mem-mb", "memory"),
        ("nprocs", "--nprocs", "cpus"),
    ):
        if key in fp_cfg:
            raise PipelineError(
                f"[fmriprep] {key} is no longer read — fMRIPrep's {flag} comes from "
                f"the SLURM allocation. Delete it and set "
                f"[slurm.overrides.fmriprep] {slurm_key} instead."
            )
    extra_flags = _operator_flags(params, fp_cfg, "fmriprep")
    container = get_container_path(config)
    fs_license = find_fs_license(config)
    if not fs_license:
        raise PipelineError(
            "FreeSurfer license not found. Set it under Shared settings on the Pipeline page."
        )

    # One output directory serves both input variants, so a launch whose input
    # disagrees with what the tree already holds is a clobber, not a second arm
    # (TODO #5b item 1). Refused before anything is assembled or written: the
    # NORDIC input tree below is built on disk, and an exported script is one
    # the user will sbatch by hand, so the check has to precede both.
    conflict = output_arm_conflict(config)
    if conflict:
        raise PipelineError(conflict)
    return extra_flags, container, fs_license, f"{config['paths']['derivatives_dir']}/fmriprep"


def _fmriprep_input(
    config: Config, subject: str, session: str, *, stage_tree: bool = True
) -> tuple[str, dict[str, Any]]:
    """``(bids_dir, gnc_args)``: the tree fMRIPrep reads for one unit, staged.

    Input source is the only variable between with- and without-NORDIC runs
    (TODO #5b Case 1). Default: raw BIDS. With ``use_nordic``, the unit's
    self-contained bids_format tree (denoised BOLDs + anat/fmap/sidecars + root
    files) is assembled and read instead.

    ``stage_tree=False`` names the tree without assembling it, for
    :func:`preview_script`. The gradient-corrected one cannot be named without
    being assembled, so it refuses.
    """
    paths = config["paths"]
    derivatives_dir = paths["derivatives_dir"]
    if _use_gnc(config):
        if not stage_tree:
            raise PipelineError(
                "With gradient correction on, fMRIPrep's command is put together from the "
                "corrected images when the job is launched, so it can't be shown before then."
            )
        # The gradient-corrected tree replaces NORDIC's: it is made from the
        # denoised runs when use_nordic is on, and refuses unless every raw run
        # has been through both.
        gnc_args = _gnc_fmriprep_args(config, subject, session)
        return gnc_args.pop("bids_dir"), gnc_args
    if _use_nordic(config):
        from .nordic import build_nordic_bids_input, get_bold_runs, nordic_bids_input_dir

        nordic_root = f"{derivatives_dir}/nordic"
        denoised = get_bold_runs(nordic_root, subject, session)
        raw_bolds = get_bold_runs(paths["bids_dir"], subject, session)
        unit = f"sub-{subject}{('/ses-' + session) if session else ''}"
        # A unit with no BOLD at all (anat-only) has nothing for NORDIC to do;
        # the staged tree still carries the subject's anat, so fMRIPrep runs.
        if raw_bolds and not denoised:
            raise PipelineError(
                f"use_nordic is on but no NORDIC-denoised BOLDs were found for {unit}. "
                "Run the NORDIC stage first."
            )

        # Every raw run, not just one: launched while the NORDIC array was still
        # running (or after a task failed), fMRIPrep used to get a tree holding
        # some denoised runs beside every raw run's sidecar and events.
        # NORDIC always writes .nii.gz, so names compare in that spelling.
        def _stem(p: Path) -> str:
            return p.name.removesuffix(".gz").removesuffix(".nii")

        missing = sorted({_stem(b) for b in raw_bolds} - {_stem(d) for d in denoised})
        if missing:
            raise PipelineError(
                f"use_nordic is on but {len(missing)} BOLD run(s) of {unit} have no "
                f"NORDIC output yet: {', '.join(missing)}. Wait for the NORDIC job "
                "to finish (or re-run it for the failed runs) before fMRIPrep."
            )
        if stage_tree:
            build_nordic_bids_input(
                bids_dir=paths["bids_dir"],
                subject=subject,
                session=session,
                nordic_derivatives_dir=nordic_root,
            )
        return str(nordic_bids_input_dir(derivatives_dir)), {}
    return str(paths["bids_dir"]), {}


def _fmriprep_t1w_rec(config: Config, subject: str) -> str:
    """The declared T1w ``rec-`` label, refusing a subject that needs one and has none.

    The selection runs whether or not a label is declared: with none, it is what
    refuses a subject holding one scan under two labels, which fMRIPrep would
    otherwise average with itself.
    """
    from .anat import AnatSelectionError, select_t1ws, t1w_rec
    from .freesurfer import t1w_inputs

    try:
        select_t1ws(config, t1w_inputs(config["paths"]["bids_dir"], subject), subject)
    except AnatSelectionError as e:
        raise PipelineError(str(e)) from None
    return t1w_rec(config)


def _fmriprep_fs_no_resume(config: Config, subject: str) -> bool:
    """Whether to pass ``--fs-no-resume``, refusing when the external recon is not ready."""
    derivatives_dir = config["paths"]["derivatives_dir"]
    # External FreeSurfer recon (TODO #7.7, docs/pipeline-extras.md §9). The
    # recon sits at fMRIPrep's default fs_subjects_dir, so no path flag is
    # needed — but --fs-no-resume is, and it is only sound when the recon is
    # verifiably complete AND from the pinned FreeSurfer: without the flag,
    # fMRIPrep *resumes* any recon it judges unfinished using its own bundled
    # FreeSurfer 7, yielding a mixed-version surface that announces nothing
    # (the anat-reuse silent no-op, again). So the gate raises unless
    # recon_complete — done-marker plus build-stamp version — holds.
    if _use_external_fs(config):
        from .freesurfer import (
            fs_version,
            recon_complete,
            recon_inputs_mismatch,
            subject_import_dir,
        )

        recon_dir = subject_import_dir(derivatives_dir, subject)
        if not recon_complete(config, recon_dir):
            built = recon_inputs_mismatch(config, recon_dir) if recon_dir.is_dir() else ""
            raise PipelineError(
                f"[freesurfer] use_external is on, but sub-{subject} has no complete "
                f"FreeSurfer {fs_version(config)} recon at {recon_dir}"
                + (f" built the way [freesurfer] asks (it was built with {built})" if built else "")
                + ". Run the freesurfer stage first — submitting now would let fMRIPrep "
                "build or resume a recon with its own bundled FreeSurfer instead."
            )
        return True
    return False


def _fmriprep_resources(config: Config, step: str, params: JobParams) -> tuple[dict[str, str], int]:
    """``(allocation, mem_gb)``: the SLURM fields the knobs set, and fMRIPrep's own ceiling.

    Both resource knobs name the SLURM allocation. ``nprocs`` is the allocation's
    CPUs outright — fMRIPrep documents --nprocs as the budget across all its
    processes, which is the same quantity --cpus-per-task grants. ``mem_gb`` is
    the allocated memory, from which --mem-mb is derived (config.tool_mem_gb
    says why the allocation is the authoritative side of that one). The template
    reads both flags from the allocation, so a raised knob moves the #SBATCH
    directive and the tool flag together.
    """
    from ..config import get_slurm_resources, parse_mem_gb, tool_mem_gb

    slurm = get_slurm_resources(config, step)
    cpus = int(params.get("nprocs", slurm["cpus"]))
    alloc_gb = int(params.get("mem_gb", parse_mem_gb(slurm["memory"])))
    return (
        {"cpus": str(cpus), "memory": f"{alloc_gb}G"},
        tool_mem_gb(config, step, alloc_gb=alloc_gb),
    )


def _fmriprep_spaces(config: Config, params: JobParams) -> list[str]:
    spaces = params.get(
        "output_spaces", config.get("fmriprep", {}).get("output_spaces", DEFAULT_OUTPUT_SPACES)
    )
    return spaces.split() if isinstance(spaces, str) else list(spaces)


def _use_subject_fit(config: Config) -> bool:
    """Whether fMRIPrep runs as a whole-subject fit and per-session writes."""
    from .subject_fit import SubjectFitError, subject_fit

    try:
        return subject_fit(config)
    except SubjectFitError as exc:
        raise PipelineError(str(exc)) from exc


def _check_subject_fit(config: Config, subject: str, extra_flags: str) -> None:
    """What the fit and the write both refuse: the version, the flags and the session list."""
    from .subject_fit import SubjectFitError, flags_conflict, join_conflict, version_conflict

    try:
        conflict = (
            version_conflict(config.get("containers", {}).get("fmriprep_version", ""))
            or flags_conflict(extra_flags)
            or join_conflict(config, subject)
        )
    except SubjectFitError as exc:
        raise PipelineError(str(exc)) from exc
    if conflict:
        raise PipelineError(conflict)


def _subject_fit_write_args(config: Config, subject: str, session: str) -> dict[str, Any]:
    """How one session is written when the subject was fitted as a whole.

    A joined session reuses every transform the fit wrote. A run-level one reuses
    only the anatomy, through a view holding nothing else: pointed at the whole
    tree, a rerun would pick up its own earlier transforms, which after a new fit
    lead to an anatomical image that no longer exists.
    """
    from .fmriprep import has_anat_derivatives
    from .subject_fit import fit_problems, reference_files, run_level_sessions

    if session in run_level_sessions(config, subject):
        derivatives_dir = config["paths"]["derivatives_dir"]
        if not has_anat_derivatives(derivatives_dir, subject) or not all(
            f.is_file() for f in reference_files(config, subject)
        ):
            raise PipelineError(
                f"sub-{subject} has no finished fMRIPrep fit. ses-{session} is preprocessed on "
                "its own, but on the anatomy the fit writes. Run the fMRIPrep fit stage first."
            )
        return {"coreg_level": "run", "anat_view": True}
    problem = fit_problems(config, subject, session)
    if problem:
        raise PipelineError(
            f"Refusing to write ses-{session}: {problem}. fMRIPrep would rebuild the subject's "
            "alignment from this session alone and overwrite the shared one. Run the fMRIPrep "
            f"fit stage for sub-{subject} again, then its sessions."
        )
    return {"coreg_level": "subject", "anat_view": False}


def _build_fmriprep(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    from .fmriprep import (
        has_anat_derivatives,
        session_tracking_args,
        session_tracking_conflict,
        write_bids_filter,
    )

    derivatives_dir = config["paths"]["derivatives_dir"]
    fp_cfg = config.get("fmriprep", {})

    # A config error, so it precedes the container and licence checks: reporting
    # it behind a missing one of those would bury it.
    split = _use_subject_fit(config)
    conflict = session_tracking_conflict(
        _operator_flags(params, fp_cfg, "fmriprep"), "" if split else session
    )
    if conflict:
        raise PipelineError(conflict)
    extra_flags, container, fs_license, output_dir = _fmriprep_setup(config, params)

    anat_only = bool(params.get("anat_only", False))
    use_derivatives = bool(params.get("use_derivatives", False))
    fit_args: dict[str, Any] = {}
    if split:
        if anat_only:
            raise PipelineError(
                "[fmriprep] subject_fit is on, so the fMRIPrep fit stage builds the anatomy. An "
                "Anat-only run would replace it under sessions already aligned to it. Run the "
                "fit stage instead."
            )
        _check_subject_fit(config, subject, extra_flags)
        fit_args = _subject_fit_write_args(config, subject, session)
        use_derivatives = True

    fmriprep_input, gnc_args = _fmriprep_input(
        config, subject, session, stage_tree=not params.get("preview")
    )

    # A session filter restricts fMRIPrep to one session (multi-session only);
    # a declared T1w rec- label restricts the anatomical to the image the
    # freesurfer stage reads.
    rec = _fmriprep_t1w_rec(config, subject)
    filter_file = ""
    if session or rec:
        filter_file = str(
            write_bids_filter(
                Path(log_dir) / f"bids_filter_{tag_for(subject, session)}.json",
                session=session,
                t1w_rec=rec,
            )
        )

    # Reuse is only meaningful when this SUBJECT already has preprocessed
    # anatomicals — in any session, because fMRIPrep's precomputed lookup is
    # subject-scoped (see has_anat_derivatives). Without the check fMRIPrep
    # accepts --derivatives pointing at a tree with no anat for the subject,
    # rebuilds the anat workflow, and reports nothing — the option looks honoured
    # but did nothing.
    if use_derivatives and not has_anat_derivatives(derivatives_dir, subject):
        raise PipelineError(
            f"Reuse anat derivatives is on, but sub-{subject} has no preprocessed "
            "anatomicals in any session. Run fMRIPrep once with Anat-only first, or "
            "clear the reuse option."
        )
    fs_no_resume = _fmriprep_fs_no_resume(config, subject)
    allocation, mem_gb = _fmriprep_resources(config, "fmriprep", params)

    ctx = build_context(
        config,
        "fmriprep",
        subject=subject,
        session=session,
        bids_dir=fmriprep_input,
        output_dir=output_dir,
        container_path=str(container),
        fs_license=str(fs_license),
        fs_license_dir=str(fs_license.parent),
        output_spaces=_fmriprep_spaces(config, params),
        filter_file=filter_file,
        anat_only=anat_only,
        derivatives=output_dir if use_derivatives else "",
        extra_flags=extra_flags,
        session_tracking_args=session_tracking_args(
            config.get("containers", {}).get("fmriprep_version", ""), extra_flags
        ),
        fs_no_resume=fs_no_resume,
        mem_gb=mem_gb,
        **gnc_args,
        **fit_args,
    )
    ctx["slurm"] = {**ctx["slurm"], **allocation}
    return "fmriprep", ctx


def _build_fmriprep_fit(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    """The whole-subject estimation. ``core/subject_fit.py`` is the design record.

    Nothing already in the tree is reused, the anatomy included: a fit that read
    its own earlier transforms would return them unchanged whatever had happened
    to the images. The gradient-correction patch is not mounted, because only the
    resampling uses it and a fit does none.
    """
    from .fmriprep import session_tracking_args, session_tracking_conflict, write_bids_filter
    from .subject_fit import joined_sessions

    if not _use_subject_fit(config):
        raise PipelineError(
            "[fmriprep] subject_fit is off, so nothing would read a whole-subject fit. Turn it "
            "on in the project's code/duckbrain.toml first."
        )
    flags = _operator_flags(params, config.get("fmriprep", {}), "fmriprep")
    conflict = session_tracking_conflict(flags)
    if conflict:
        raise PipelineError(conflict)
    extra_flags, container, fs_license, output_dir = _fmriprep_setup(config, params)
    _check_subject_fit(config, subject, extra_flags)
    rec = _fmriprep_t1w_rec(config, subject)
    fs_no_resume = _fmriprep_fs_no_resume(config, subject)

    sessions = joined_sessions(config, subject)
    if _use_gnc(config):
        # All sessions at once, so that one message names everything still owed
        # instead of the first session's share of it.
        from .gnc import GncError, require_current

        try:
            require_current(config, subject, sessions)
        except GncError as exc:
            raise PipelineError(str(exc)) from exc
    fmriprep_input = ""
    for ses in sessions:
        fmriprep_input, _ = _fmriprep_input(
            config, subject, ses, stage_tree=not params.get("preview")
        )
    filter_file = write_bids_filter(
        Path(log_dir) / f"bids_filter_{subject}_fit.json", fit_sessions=sessions, t1w_rec=rec
    )
    allocation, mem_gb = _fmriprep_resources(config, "fmriprep_fit", params)
    ctx = build_context(
        config,
        "fmriprep_fit",
        subject=subject,
        session="",
        bids_dir=fmriprep_input,
        output_dir=output_dir,
        container_path=str(container),
        fs_license=str(fs_license),
        fs_license_dir=str(fs_license.parent),
        output_spaces=_fmriprep_spaces(config, params),
        filter_file=str(filter_file),
        anat_only=False,
        derivatives="",
        extra_flags=extra_flags,
        session_tracking_args=session_tracking_args(
            config.get("containers", {}).get("fmriprep_version", ""), extra_flags
        ),
        fs_no_resume=fs_no_resume,
        mem_gb=mem_gb,
        fit=True,
        coreg_level="subject",
    )
    ctx["slurm"] = {**ctx["slurm"], **allocation}
    return "fmriprep", ctx


def _gnc_fmriprep_args(config: Config, subject: str, session: str) -> dict[str, Any]:
    """fMRIPrep's input and extra mounts when the gradient correction is on."""
    from .gnc import GncError, build_fmriprep_input, gnc_dir, patch_binds, patch_checksums

    paths = config["paths"]
    try:
        # The version check first: it is a config error, and staging the tree
        # for a launch that cannot happen would bury it.
        binds = patch_binds(config)
        checksums = patch_checksums(config)
        tree, gnc_map = build_fmriprep_input(config, subject, session)
    except GncError as exc:
        raise PipelineError(str(exc)) from exc
    # What the map names: the warps, and the series from before unwarping.
    source_root = (
        f"{paths['derivatives_dir']}/nordic" if _use_nordic(config) else str(paths["bids_dir"])
    )
    return {
        "bids_dir": str(tree),
        "gnc_map": str(gnc_map),
        "gnc_binds": [*binds, *(f"{d}:{d}:ro" for d in (gnc_dir(config), source_root))],
        "gnc_checksums": str(checksums),
    }


def _build_gnc(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    """The gradient-nonlinearity correction. ``core/gnc.py`` is the design record."""
    from .gnc import (
        CURRENT,
        GncError,
        check_images,
        coefficient_file,
        file_sha256,
        gnc_images,
        gradunwarp_path,
        image_state,
        plan_tasks,
        write_plan,
    )

    unit = f"sub-{subject}{('/ses-' + session) if session else ''}"
    repo = Path(__file__).resolve().parents[3]
    try:
        coefficients = coefficient_file(config)
        gradunwarp = gradunwarp_path(config)
        images = gnc_images(config, subject, session)
        if not any(i.warp_prefix for i in images):
            raise PipelineError(f"No BOLD runs found for {unit}.")
        check_images(images)
        sha = file_sha256(coefficients)
        tasks = plan_tasks([i for i in images if image_state(i, sha) != CURRENT])
    except GncError as exc:
        raise PipelineError(str(exc)) from exc
    if not tasks:
        raise PipelineError(
            f"Every image of {unit} is already corrected with these coefficients — nothing to do."
        )
    plan_file = write_plan(
        Path(log_dir) / f"gnc_plan_{tag_for(subject, session)}.json",
        tasks,
        coefficients=str(coefficients),
        gradunwarp=str(gradunwarp),
        unwarp_script=str(repo / "scripts" / "gnc" / "unwarp_series.sh"),
    )
    ctx = build_context(
        config,
        "gnc",
        subject=subject,
        session=session,
        tasks=[[i.key for i in t] for t in tasks],
        plan_file=str(plan_file),
        fsl_module=str(config.get("gnc", {}).get("fsl_module") or "fsl"),
        src_dir=str(repo / "src"),
        python_cmd=sys.executable,
    )
    return "gnc", ctx


def _stamp_gnc_provenance(config: Config, subject: str, session: str) -> None:
    """Write ``derivatives/gnc``'s dataset description. Guarded, as NORDIC's is."""
    try:
        from .bids_metadata import write_derivative_description
        from .gnc import gnc_dir

        prov = run_provenance(config, "gnc")
        write_derivative_description(
            gnc_dir(config),
            "gnc",
            tool=prov["tool"],
            tool_version=prov["code_source"] or prov["tool_version"],
            source_dataset=config["paths"]["bids_dir"],
        )
    except Exception:
        pass


def _build_nordic(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    from .nordic import get_bold_runs

    paths = config["paths"]
    bolds = get_bold_runs(paths["bids_dir"], subject, session)
    if not bolds:
        raise PipelineError("No BOLD runs found for this subject/session.")
    # nordic_denoise.m runs magnitude-only NORDIC and nothing else. The setting
    # used to be read by nothing, so `false` silently ran magnitude-only, and a
    # part-phase BOLD was "denoised" as if it were a magnitude image.
    if config.get("nordic", {}).get("magnitude_only", True) is not True:
        raise PipelineError(
            "[nordic] magnitude_only = false is not supported: duckbrain runs "
            "magnitude-only NORDIC. Set it to true, or leave it out."
        )
    phase = [b.name for b in bolds if "_part-phase_" in b.name]
    if phase:
        raise PipelineError(
            "These BOLD runs are phase images, which magnitude-only NORDIC would "
            f"denoise as magnitude: {', '.join(phase)}. Complex NORDIC is not "
            "supported; exclude them from this session's NORDIC run."
        )
    # The job addpath()s this directory and calls NIFTI_NORDIC from it. Unset, or
    # pointing anywhere without that function, the job fails inside MATLAB, so
    # refuse here, before the queue wait and before anything is
    # written for a run that cannot happen.
    toolbox = nordic_toolbox_dir(config)
    if not toolbox:
        raise PipelineError(
            "paths.nordic_toolbox_dir is not set. Point it at a NORDIC_Raw checkout "
            "(the NORDIC step on the Pipeline page, or [paths] in the project config)."
        )
    if not (Path(toolbox) / "NIFTI_NORDIC.m").is_file():
        raise PipelineError(
            f"paths.nordic_toolbox_dir ({toolbox}) has no NIFTI_NORDIC.m; "
            "it must be the NORDIC_Raw toolbox directory."
        )
    # NORDIC's sbatch shells out to a duckbrain script in the repo's scripts/ dir.
    scripts_dir = Path(__file__).resolve().parents[3] / "scripts"
    ctx = build_context(
        config,
        "nordic",
        subject=subject,
        session=session,
        bold_files=[str(b) for b in bolds],
        scripts_dir=str(scripts_dir),
        python_cmd=sys.executable,
    )
    return "nordic_denoise", ctx


def _stamp_nordic_provenance(config: Config, subject: str, session: str) -> None:
    """Write NORDIC's dataset description and per-run sidecars.

    NORDIC is a MATLAB job that writes no provenance of its own, so duckbrain
    stamps the derivative in the format the consistency checker reads from
    tool-written derivatives. Called by :func:`advance_one` only once the job
    is submitted. The builder used to write these before submitting, so an
    export, a refused duplicate or a failed sbatch still created
    ``derivatives/nordic/sub-*/…/*_bold.json``. That subtree made the surveyor
    read the unit PARTIAL, and the sidecars claimed a run that never happened.
    Guarded: a provenance write never undoes a submission.
    """
    paths = config["paths"]
    try:
        from .bids_metadata import duckbrain_version, write_derivative_description
        from .containers import container_uri
        from .nordic import write_nordic_sidecars
        from .toolbox import code_url

        prov = run_provenance(config, "nordic")
        image = resolve_container(config, "nordic")
        write_derivative_description(
            f"{paths['derivatives_dir']}/nordic",
            "nordic",
            tool=prov["tool"],
            tool_version=prov["tool_version"],
            container=image.name if image else "",
            container_uri=container_uri(image) if image else "",
            code_url=code_url(nordic_toolbox_dir(config)),
            runtime=prov["runtime"],
            source_dataset=paths["bids_dir"],
        )
        # Per-file sidecars too: dataset_description is dataset-level and the
        # submission log doesn't travel with the data, so only these keep a
        # copied/archived NORDIC output self-describing.
        write_nordic_sidecars(
            paths["bids_dir"],
            paths["derivatives_dir"],
            subject,
            session,
            provenance={
                "Version": duckbrain_version(),
                "Tool": prov["tool"],
                "ToolVersion": prov["tool_version"],
                "Runtime": prov["runtime"],
                "CodeSource": prov["code_source"],
                "InputVariant": prov["input_variant"],
            },
        )
    except Exception:
        pass


def _build_freesurfer(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    """External FreeSurfer recon for one *subject* (``session`` already
    normalized to ``""`` by ``advance_one`` — the stage is subject-level).

    Preconditions raise rather than degrade, per the silently-degrading-option
    rule: the two states this refuses (no pinned FreeSurfer on disk, an existing
    recon from a different FreeSurfer than the pin) are exactly the ones that
    would otherwise surface as a wrong surface imported without a word. See
    ``core/freesurfer.py`` for the design and ``docs/pipeline-extras.md`` §9 for
    its record.
    """
    from .anat import AnatSelectionError, select_t1ws
    from .fmriprep import find_fs_license
    from .freesurfer import (
        SEG_PRIORS,
        T1wSourceError,
        build_stamp,
        container_visible,
        derived_t1ws,
        expected_recon_inputs,
        fastsurfer_container,
        fastsurfer_version,
        fs_bin_dir,
        fs_version,
        import_subjects_dir,
        recon_complete,
        recon_inputs_mismatch,
        seg_prior,
        staging_subjects_dir,
        stamp_version,
        subject_import_dir,
        t1w_inputs,
        t1w_source_dir,
        t2w_inputs,
    )

    paths = config["paths"]
    derivatives_dir = paths["derivatives_dir"]

    version = fs_version(config)
    if not version:
        raise PipelineError(
            "[freesurfer] version is not set. Pin the FreeSurfer release the recon "
            'stage should run (e.g. version = "8.2.0").'
        )
    bin_dir = fs_bin_dir(config)
    if not (bin_dir / "recon-all").exists():
        raise PipelineError(
            f"recon-all not found at {bin_dir}. Check [freesurfer] install_root and "
            "version against the site's FreeSurfer installs."
        )
    fs_license = find_fs_license(config)
    if not fs_license:
        raise PipelineError(
            "FreeSurfer license not found. Set it under Shared settings on the Pipeline page."
        )

    # How the recon is built (core/freesurfer.py, "How the recon was built").
    # Checked before the existing-recon test so a typo is named as one, not
    # reported as a mismatch with the recon on disk.
    prior = seg_prior(config)
    if prior not in SEG_PRIORS:
        raise PipelineError(
            f"[freesurfer] seg_prior is {prior!r}; it must be one of {', '.join(SEG_PRIORS)}."
        )
    fastsurfer_sif = None
    if prior == "fastsurfer":
        if not fastsurfer_version(config):
            raise PipelineError(
                '[freesurfer] seg_prior is "fastsurfer" but fastsurfer_version is not '
                'set. Pin the FastSurfer release (e.g. fastsurfer_version = "2.6.0").'
            )
        fastsurfer_sif = fastsurfer_container(config)
        if not fastsurfer_sif.exists():
            raise PipelineError(
                f"FastSurfer {fastsurfer_version(config)} image not found at "
                f"{fastsurfer_sif}. Pull it there (apptainer pull "
                f"docker://deepmi/fastsurfer:cpu-v{fastsurfer_version(config)}) or fix "
                "[freesurfer] fastsurfer_version."
            )
    source_dir = t1w_source_dir(config)
    if source_dir is not None and not source_dir.is_dir():
        raise PipelineError(
            f"[freesurfer] t1w_dir is {source_dir}, which does not exist. Produce the "
            "derived T1ws there first, or clear t1w_dir to recon from the raw T1ws."
        )

    final = subject_import_dir(derivatives_dir, subject)
    if final.is_dir():
        # Never clobber an existing recon, whatever produced it. A complete
        # matching one means nothing to do; anything else at this path (an FS7
        # recon from a pre-toggle fMRIPrep run, a crashed import) is the user's
        # to remove or re-pin — deleting a reconstruction is not a launcher's
        # call to make.
        if recon_complete(config, final):
            raise PipelineError(
                f"sub-{subject} already has a complete FreeSurfer {version} recon at "
                f"{final} — nothing to do."
            )
        stamped = stamp_version(build_stamp(final)) or "unknown version"
        built = recon_inputs_mismatch(config, final)
        raise PipelineError(
            f"A FreeSurfer recon already exists at {final} ({stamped}, incomplete or "
            f"not matching the pinned {version}"
            + (f"; built with {built}" if built else "")
            + "). Move it away to re-recon, or set [freesurfer] to match it."
        )

    t1ws = t1w_inputs(paths["bids_dir"], subject)
    if not t1ws:
        raise PipelineError(
            f"No T1w images found for sub-{subject} in the BIDS tree — recon-all "
            "needs at least one."
        )
    # Each T1w becomes its own -i, so one scan under two rec- labels is two
    # "scans" of mismatched dimensions to recon-all (core/anat.py).
    try:
        t1ws = select_t1ws(config, t1ws, subject)
    except AnatSelectionError as e:
        raise PipelineError(str(e)) from None
    # The selection is made on the raw tree, whose labels are the dataset's;
    # the derived tree only supplies each selected scan's counterpart.
    if source_dir is not None:
        try:
            t1ws = derived_t1ws(t1ws, source_dir, subject)
        except T1wSourceError as e:
            raise PipelineError(str(e)) from None
    t2ws = t2w_inputs(paths["bids_dir"], subject)
    inputs = expected_recon_inputs(config)

    ctx = build_context(
        config,
        "freesurfer",
        subject=subject,
        session="",
        fs_bin_dir=container_visible(bin_dir),
        fs_version=version,
        fs_license_file=container_visible(fs_license),
        subjects_dir=container_visible(staging_subjects_dir(derivatives_dir, subject)),
        import_dir=container_visible(import_subjects_dir(derivatives_dir)),
        t1w_files=[container_visible(p) for p in t1ws],
        # recon-all takes a single -T2; the first (lexicographically earliest
        # session's) is the deterministic choice when several exist.
        t2w_file=container_visible(t2ws[0]) if t2ws else "",
        seg_prior=inputs["seg_prior"],
        t1w_dir=inputs["t1w_dir"],
        fastsurfer_container=container_visible(fastsurfer_sif) if fastsurfer_sif else "",
        fastsurfer_version=fastsurfer_version(config),
    )
    return "freesurfer_recon", ctx


def _build_mriqc(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    from ..config import get_slurm_resources, parse_mem_gb, tool_mem_gb
    from .mriqc import get_container_path, output_format_conflict, templateflow_home

    # One output tree, and an exported script is one the user will sbatch by
    # hand, so the check precedes both.
    conflict = output_format_conflict(config)
    if conflict:
        raise PipelineError(conflict)

    container = get_container_path(config)
    mq_slurm = get_slurm_resources(config, "mriqc")
    # Same rule as fMRIPrep, and both params mean the same thing here as there —
    # the allocation.
    cpus = int(params.get("nprocs", mq_slurm["cpus"]))
    alloc_gb = int(params.get("mem_gb", parse_mem_gb(mq_slurm.get("memory", "32G"))))
    ctx = build_context(
        config,
        "mriqc",
        subject=subject,
        session=session,
        container_path=str(container),
        mem_gb=tool_mem_gb(config, "mriqc", alloc_gb=alloc_gb),
        templateflow_home=templateflow_home(
            str(config.get("containers", {}).get("mriqc_version", "") or "")
        ),
    )
    ctx["slurm"] = {**ctx["slurm"], "cpus": str(cpus), "memory": f"{alloc_gb}G"}
    return "mriqc", ctx


def _build_qsiprep(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams
) -> tuple[str, TemplateContext]:
    """The diffusion branch. ``docs/pipeline-extras.md`` §1 is the design record.

    **Why there is no anat-reuse arm here, unlike ``_build_fmriprep``:** QSIPrep
    has no precomputed-anat flag of any kind, and its anatomical is LPS+ and
    AC-PC realigned where fMRIPrep's is RAS+ in the original orientation —
    sharing between them is not merely unsupported, it is wrong. That is why
    this stage's ``depends_on`` is the plain string ``"converted"`` and
    ``effective_dependencies`` needs no new arm.

    The session needs no BIDS filter file: ``--session-id`` is native to
    QSIPrep. ``fmriprep.write_session_filter`` exists only because fMRIPrep must
    leave anat *unfiltered*, and QSIPrep answers that with
    ``--subject-anatomical-reference`` instead. A filter is written only to
    carry ``[anat] t1w_rec`` (``core/anat.py``).
    """
    from ..config import get_slurm_resources, parse_mem_gb, tool_mem_gb
    from .anat import AnatSelectionError, select_t1ws, t1w_rec
    from .fmriprep import find_fs_license, write_bids_filter
    from .freesurfer import t1w_inputs
    from .ingestion import nii_glob, sub_ses_relpath
    from .qsiprep import (
        QsiprepConfigError,
        anatomical_reference,
        get_container_path,
        get_dwi_runs,
        grouping_patch_binds,
        output_resolution,
        parse_output_resolution,
    )

    paths = config["paths"]
    qp_cfg = config.get("qsiprep", {})

    # Config errors first, before anything touches the filesystem — reporting one
    # behind a missing container or licence would bury it. Both of these come out
    # of core.qsiprep as QsiprepConfigError and are re-raised here as the
    # user-facing PipelineError every launcher already renders.
    try:
        # An explicit override is used even when falsy: `or` turned a launch's
        # 0 into the config value, so the bad value was never seen, let alone
        # refused.
        resolution = params.get("output_resolution")
        if resolution in (None, ""):
            resolution = output_resolution(config)
        if resolution in (None, ""):
            raise PipelineError(
                "[qsiprep] output_resolution is not set. It is the isotropic voxel size "
                "in mm everything is resampled to, in a single interpolation — a "
                "study-level scientific choice with no defensible default, so duckbrain "
                "refuses to guess one. Set it in the project's code/duckbrain.toml."
            )
        # Through the same parser as the config path, so the GUI's free text
        # fails with the sentence that names the key rather than a bare
        # "could not convert string to float".
        resolution = parse_output_resolution(resolution)
        anat_ref = anatomical_reference(config, session)
        patch_binds = grouping_patch_binds(config)
    except QsiprepConfigError as exc:
        raise PipelineError(str(exc)) from exc

    if not get_dwi_runs(paths["bids_dir"], subject, session):
        raise PipelineError(
            f"No diffusion data for sub-{subject}"
            f"{('/ses-' + session) if session else ''} — nothing for QSIPrep to run on."
        )

    # The T1ws QSIPrep will read: a session-scoped unit runs sessionwise, so its
    # query is pinned to the session's own anat; a sessionless one reads them all.
    # QSIPrep conforms and averages several T1ws as fMRIPrep does, so one scan
    # under two rec- labels is the same silent self-average here. A session with
    # no T1w is left to QSIPrep as before — there is nothing to choose between.
    if session:
        rel = sub_ses_relpath(subject, session)
        t1ws = nii_glob(paths["bids_dir"], f"{rel}/anat/sub-{subject}*_T1w")
    else:
        t1ws = t1w_inputs(paths["bids_dir"], subject)
    rec = t1w_rec(config)
    filter_file = ""
    if t1ws:
        try:
            select_t1ws(config, t1ws, subject)
        except AnatSelectionError as e:
            raise PipelineError(str(e)) from None
        if rec:
            filter_file = str(
                write_bids_filter(
                    Path(log_dir) / f"bids_filter_qsiprep_{tag_for(subject, session)}.json",
                    t1w_rec=rec,
                )
            )

    fs_license = find_fs_license(config)
    if not fs_license:
        raise PipelineError(
            "FreeSurfer license not found. Set it under Shared settings on the Pipeline page."
        )

    qp_slurm = get_slurm_resources(config, "qsiprep")
    cpus = int(params.get("nprocs", qp_slurm["cpus"]))
    alloc_gb = int(params.get("mem_gb", parse_mem_gb(qp_slurm["memory"])))

    ctx = build_context(
        config,
        "qsiprep",
        subject=subject,
        session=session,
        bids_dir=paths["bids_dir"],
        # Passed as the output dir ITSELF, not its parent: QSIPrep's
        # DerivativesDataSink sets out_path_base='' and writes straight into what
        # it is given, so duckbrain's one-dir-per-stage convention holds by naming
        # the stage dir here. The `<out>/qsiprep/…` in the published docs is stale.
        output_dir=f"{paths['derivatives_dir']}/qsiprep",
        container_path=str(get_container_path(config)),
        fs_license=str(fs_license),
        fs_license_dir=str(fs_license.parent),
        output_resolution=resolution,
        anatomical_reference=anat_ref,
        filter_file=filter_file,
        patch_binds=patch_binds,
        extra_flags=_operator_flags(params, qp_cfg, "qsiprep"),
        mem_gb=tool_mem_gb(config, "qsiprep", alloc_gb=alloc_gb),
    )
    ctx["slurm"] = {**ctx["slurm"], "cpus": str(cpus), "memory": f"{alloc_gb}G"}
    return "qsiprep", ctx


# ---- stage registry ---------------------------------------------------------


@dataclass(frozen=True)
class StageSpec:
    """How one pipeline stage is launched and where it sits in the dependency chain.

    ``name`` matches the surveyor's stage column. ``job_prefix`` + ``tag_for`` give
    the SLURM job name (the join key for live-state fusion). ``depends_on`` is the
    surveyor stage that must be COMPLETE before this stage is actionable. ``build``
    assembles ``(template, context)``; ``None`` for non-SLURM stages.

    ``unit`` is the granularity one job covers: ``"session"`` (the default — one
    job per matrix row) or ``"subject"`` (one job covers every session row of the
    subject, so the job name and the live-state join drop the session tag). The
    external FreeSurfer recon is the subject-level case: recon-all consumes all
    of a subject's T1w at once, matching fMRIPrep 25's default subject-level
    anatomical reference.
    """

    name: str
    job_prefix: str
    depends_on: str | None
    build: StageBuilder | None = None
    is_slurm: bool = True
    unit: str = "session"
    #: Writes that describe a submitted job, run only after ``sbatch`` accepted
    #: it: never for an export, a refused duplicate or a failed submission.
    after_submit: Callable[[Config, str, str], None] | None = None

    def job_tag(self, subject: str, session: str) -> str:
        """The unit tag for job/script names — session dropped for subject-level
        stages, so every caller building or matching a job name agrees."""
        return tag_for(subject, session if self.unit == "session" else "")


STAGE_SPECS: dict[str, StageSpec] = {
    "ingested": StageSpec("ingested", "ingest", None, build=None, is_slurm=False),
    "converted": StageSpec("converted", "dcm2bids", "ingested", build=_build_dcm2bids),
    "fmriprep_fit": StageSpec(
        "fmriprep_fit", "fmriprep_fit", "converted", build=_build_fmriprep_fit, unit="subject"
    ),
    "fmriprep": StageSpec("fmriprep", "fmriprep", "converted", build=_build_fmriprep),
    "nordic": StageSpec(
        "nordic", "nordic", "converted", build=_build_nordic, after_submit=_stamp_nordic_provenance
    ),
    "gnc": StageSpec(
        "gnc", "gnc", "converted", build=_build_gnc, after_submit=_stamp_gnc_provenance
    ),
    "freesurfer": StageSpec(
        "freesurfer", "freesurfer", "converted", build=_build_freesurfer, unit="subject"
    ),
    "mriqc": StageSpec("mriqc", "mriqc", "converted", build=_build_mriqc),
    "qsiprep": StageSpec("qsiprep", "qsiprep", "converted", build=_build_qsiprep),
}

# SLURM-launchable stages of duckbrain's own, in pipeline order.
SLURM_STAGES = tuple(s for s, spec in STAGE_SPECS.items() if spec.is_slurm)


def _build_project_step(
    config: Config, subject: str, session: str, log_dir: str, params: JobParams, *, name: str
) -> tuple[str, TemplateContext]:
    from .project_steps import StepError, job_context, project_steps

    try:
        ctx = job_context(config, project_steps(config)[name], subject, session)
    except (StepError, OSError, UnicodeDecodeError) as exc:
        raise PipelineError(str(exc)) from exc
    return "project_step", build_context(config, name, subject=subject, session=session, **ctx)


def stage_specs(config: Config) -> dict[str, StageSpec]:
    """duckbrain's stages, then the project's own (``core/project_steps.py``)."""
    from .project_steps import project_steps

    own = {
        name: StageSpec(
            name,
            name,
            step.after[0],
            build=partial(_build_project_step, name=name),
            unit=step.unit,
        )
        for name, step in project_steps(config).items()
    }
    return {**STAGE_SPECS, **own}


def slurm_stages(config: Config) -> tuple[str, ...]:
    """Every stage this project can launch: what the boards iterate."""
    return tuple(s for s, spec in stage_specs(config).items() if spec.is_slurm)


def _use_nordic(config: Config) -> bool:
    """Whether this project routes fMRIPrep through NORDIC (TODO #5b Case 1)."""
    return bool(config.get("nordic", {}).get("use_nordic", False))


def _use_gnc(config: Config) -> bool:
    """Whether fMRIPrep reads gradient-corrected images and folds the warp in."""
    from .gnc import GncError, use_gnc

    try:
        return use_gnc(config)
    except GncError as exc:
        raise PipelineError(str(exc)) from exc


def _use_external_fs(config: Config) -> bool:
    """Whether this project feeds fMRIPrep an external FreeSurfer recon."""
    from .freesurfer import use_external_fs

    return use_external_fs(config)


def effective_dependencies(config: Config, stage: str) -> tuple[str, ...]:
    """Every stage that must be COMPLETE before *stage* is runnable.

    Same as ``STAGE_SPECS[stage].depends_on`` except for fMRIPrep, the one stage
    with more than one producer, all of them config-conditional: its *input*
    producer is ``nordic`` (not ``converted``) when the project has
    ``use_nordic`` on — the denoised tree must exist first — and the external
    FreeSurfer recon joins as a second producer when ``use_external`` is on.
    NORDIC and the recon stage stay pure ``converted`` producers regardless.
    The gradient correction (``use_gnc``) slots between the two: it reads what
    fMRIPrep would have read, and fMRIPrep then waits for it instead. With
    ``[fmriprep] subject_fit`` the same producers gate the whole-subject fit, and
    each session waits for that as well.

    A tuple, not a string, since the fMRIPrep case above forced the question
    (TODO ``#5b``): two config-conditional dependencies on one stage is the
    whole requirement, so the answer is the minimal generalization of the
    return type — not the named-pipeline DAG Case 3 parks, which waits for
    branch counts to actually grow.

    **MRIQC is deliberately not rewritten, and the asymmetry is the point.**
    ``use_nordic`` is a statement about *fMRIPrep's input*, not about the
    project; MRIQC always reads raw BIDS (``mriqc.sbatch.j2`` passes
    ``paths.bids_dir``) and stays runnable as soon as conversion finishes. That
    is what MRIQC is for: it grades the unprocessed acquisition, as a gate before
    anyone spends fMRIPrep hours. Pointing it at denoised data would break it —
    its noise-family IQMs measure thermal noise, which is precisely what NORDIC
    removes, so they would describe the denoiser rather than the scan and stop
    being comparable to any normative distribution. The artefacts a QC gate is
    for (motion, spikes, dropout) survive NORDIC anyway.

    Read as a bug once already, because the reasoning lived nowhere. The
    consequence a reviewer must be told — that MRIQC IQMs and fMRIPrep motion
    then describe two different images — is stated by ``qc_report``'s footnote,
    not fixed here.
    """
    from .project_steps import project_steps

    steps = project_steps(config)
    if stage in steps:
        extra = [n for n, s in steps.items() if stage in s.before]
        return tuple(dict.fromkeys([*steps[stage].after, *extra]))
    spec = STAGE_SPECS.get(stage)
    if spec is None:
        return ()
    # The first of fMRIPrep's two passes reads everything the second does.
    reader = "fmriprep" if stage == "fmriprep_fit" else stage
    first = tuple(n for n, s in steps.items() if reader in s.before)
    source = "nordic" if _use_nordic(config) else "converted"
    if stage == "gnc":
        return (source, *first)
    if stage in ("fmriprep", "fmriprep_fit"):
        deps = ["gnc" if _use_gnc(config) else source]
        if _use_external_fs(config):
            deps.append("freesurfer")
        if stage == "fmriprep" and _use_subject_fit(config):
            deps.append("fmriprep_fit")
        return (*deps, *first)
    return (*((spec.depends_on,) if spec.depends_on else ()), *first)


# ---- public API -------------------------------------------------------------


def _fsaverage_preflight(config: Config, stage: str, params: JobParams) -> None:
    """Install FreeSurfer's ``fsaverage*`` templates before any fMRIPrep job runs.

    Here rather than in ``_build_fmriprep`` because this is a **project-level**
    precondition, not a per-unit one: it is the same directory for every subject,
    and it has to be settled before the *first* job starts, not alongside each.
    ``advance_one`` is the one chokepoint every launcher goes through — the
    Preprocessing page, the cockpit, and anything added later — so putting it
    here means no caller can forget it. ``core.fsaverage`` memoises per process,
    so submitting 37 subjects launches the container once.

    Runs for ``export_only`` too. An exported script is one the user will
    ``sbatch`` themselves, usually as a batch, which is the exposed case.

    Raises rather than warns, per the rule in ``CLAUDE.md``: jobs that race over
    a half-installed tree fail three hours later, silently, and leave the
    directory poisoned for every later run (``TODO.md`` ``#21``).
    """
    if stage not in ("fmriprep", "fmriprep_fit"):
        return

    from .fmriprep import get_container_path
    from .fsaverage import FsaverageError, ensure

    fp_cfg = config.get("fmriprep", {})
    spaces = params.get(
        "output_spaces",
        fp_cfg.get("output_spaces", DEFAULT_OUTPUT_SPACES),
    )
    extra_flags = str(params.get("extra_flags", fp_cfg.get("extra_flags", "")))
    try:
        ensure(
            get_container_path(config),
            config["paths"]["derivatives_dir"],
            spaces,
            extra_flags=extra_flags,
        )
    except FsaverageError as exc:
        raise PipelineError(str(exc)) from exc


def _fit_conflicts(config: Config, stage: str, subject: str) -> Callable[[str], bool] | None:
    """Which job names must not be active beside *stage*, under ``subject_fit``.

    A fit rewrites the transforms and the anatomy its sessions are written from,
    so a fit waits for every fMRIPrep job of the subject, and they wait for it.
    """
    if stage not in ("fmriprep", "fmriprep_fit") or not _use_subject_fit(config):
        return None
    if stage == "fmriprep":
        return lambda name: name == f"fmriprep_fit_{subject}"
    return lambda name: name == f"fmriprep_{subject}" or name.startswith(f"fmriprep_{subject}_")


def _refuse_if_already_active(
    config: Config, job_name: str, conflicts: Callable[[str], bool] | None = None
) -> None:
    """Raise if this project already has *job_name* queued or running.

    *conflicts* names other jobs that must not be active either.

    The board's run gate reads a survey that can be minutes old, and two people
    can open the same cell; this asks Slurm again at the moment of submitting.
    It narrows the window to the seconds between this query and ``sbatch``; it
    does not close it. Where Slurm cannot be asked, it does not block: the board's
    gate still stands, and refusing every submission because ``squeue`` hiccupped
    would be worse.
    """
    from ..config import project_job_comment

    account = _slurm_account(config)
    try:
        # By name where one name settles it; all of them when others matter too.
        jobs = list_jobs(account=account or None, name=None if conflicts else job_name)
    except Exception:
        return
    tag, me = project_job_comment(config), current_user()
    ledger = _ledger_job_ids(config) if account else set()
    for j in jobs:
        other = conflicts is not None and conflicts(j.name)
        if (j.name == job_name or other) and belongs_to_project(j, tag, ledger, me):
            who = "you" if j.user in ("", me) else j.user
            raise PipelineError(
                f"{j.name} is already {j.state.lower()} as job {j.job_id}, submitted "
                f"by {who}. Wait for it to finish, or cancel it, before launching "
                + (f"{job_name}: they share the subject's fit." if other else "again.")
            )


@dataclass(frozen=True)
class LaunchBlock:
    """Why the project does not allow a launch that is otherwise possible.

    ``kind`` is ``"held"``, ``"unset"`` (no version stated), ``"unreviewed"``,
    ``"recipe"`` (its results folder holds results made another way), ``"steps"``
    (``[steps]`` cannot be read) or ``"waiting"`` (a step of the project's own comes
    first, or it is one and another of the subject's sessions is not ready);
    ``reason`` is a sentence for the operator.
    """

    kind: str
    reason: str


def project_holds(config: Config) -> list[Hold]:
    """The project's ``[holds]``, checked against the stages that exist.

    Raises :class:`~duckbrain.core.holds.HoldsError` when the section is wrong.
    """
    specs = stage_specs(config)
    stages = slurm_stages(config)
    return parse_holds(config, stages, [s for s in stages if specs[s].unit == "subject"])


def _without_scans(config: Config, subject: str, session: str) -> bool:
    """A session that has a folder and never had a scan, such as a test on a computer.

    No step will ever finish for it, so nothing may wait for one.
    """
    return (
        unit_status(config, "ingested", subject, session) is Status.MISSING
        and unit_status(config, "converted", subject, session) is not Status.COMPLETE
    )


def _own_step_gate(
    config: Config, stage: str, subject: str, session: str, holds: list[Hold]
) -> LaunchBlock | None:
    """What a step of the project's own still waits for, or is waited for by.

    Asked at the launch and not only of the board's row, for two reasons. No
    builder knows that the project put a step before it. And a step that runs once
    per subject reads all of the sessions, where a row shows one.
    """
    from .project_steps import project_steps

    steps = project_steps(config)
    if not steps:
        return None
    deps = [d for d in effective_dependencies(config, stage) if stage in steps or d in steps]
    if not deps:
        return None
    specs = stage_specs(config)
    sessions = [session]
    if specs[stage].unit == "subject":
        # A session set aside must not keep the others waiting. Holding the whole
        # subject is another matter: then what comes first is simply not done.
        sessions = [
            ses
            for sub, ses in discover_units(config["paths"])
            if sub == subject
            and not any(h.session and h.covers(d, sub, ses) for h in holds for d in deps)
            and not _without_scans(config, sub, ses)
        ]
    for dep in deps:
        for ses in sessions:
            if unit_status(config, dep, subject, ses) not in (Status.COMPLETE, Status.NA):
                where = f" ses-{ses}" if ses and specs[dep].unit == "session" else ""
                name = steps[dep].label if dep in steps else dep
                return LaunchBlock("waiting", f"{name} is not finished for sub-{subject}{where}.")
    return None


def launch_block(config: Config, stage: str, subject: str, session: str) -> LaunchBlock | None:
    """The project's own objection to launching *stage* for this unit, or ``None``.

    Read by the board to draw the cell and by :func:`advance_one` to refuse, so
    the two cannot disagree. A ``[holds]`` section that cannot be read blocks
    every launch: ignoring it would launch exactly what someone tried to stop.

    A session's hold does not reach a stage that runs once per subject, which
    has no session to match. Hold the subject for that.
    """
    from .project_steps import StepError, parse_steps

    try:
        parse_steps(config)
    except StepError as exc:
        return LaunchBlock("steps", f"{exc} Nothing launches until this is fixed.")
    if stage_specs(config)[stage].unit == "subject":
        session = ""
    try:
        holds = project_holds(config)
    except HoldsError as exc:
        return LaunchBlock("held", f"{exc} Nothing launches until this is fixed.")
    for hold in holds:
        if hold.covers(stage, subject, session):
            return LaunchBlock("held", f"{hold.unit} is held by this project: {hold.reason}")
    tool, key = _STAGE_TOOL.get(stage, ("", None))
    if key and not config.get("containers", {}).get(key):
        return LaunchBlock(
            "unset",
            f"This project does not say which {tool} version it runs ([containers] {key}). "
            "Set it on the Pipeline page.",
        )
    if stage == "converted":
        return _unreviewed_block(config, subject, session)
    from .recipe import conflict

    if found := conflict(config, stage):
        return LaunchBlock("recipe", found.message())
    return _own_step_gate(config, stage, subject, session, holds)


def tree_jobs(config: Config, tree: str) -> list[str]:
    """This project's queued and running jobs that write into *tree* (``recipe.TREES``).

    Raises :class:`PipelineError` where Slurm exists and does not answer: the
    callers are about to act on there being none.
    """
    from ..config import project_job_comment
    from ..slurm.monitor import known_partitions
    from .recipe import trees

    account = _slurm_account(config)
    jobs = list_jobs(account=account or None)
    if not jobs and shutil.which("squeue") and not known_partitions():
        raise PipelineError("Slurm did not answer, so its jobs could not be checked. Try again.")
    prefixes = tuple(f"{stage_specs(config)[s].job_prefix}_" for s in trees(config)[tree][1])
    tag, me = project_job_comment(config), current_user()
    ledger = _ledger_job_ids(config) if account else set()
    return sorted(
        j.name
        for j in jobs
        if j.name.startswith(prefixes) and belongs_to_project(j, tag, ledger, me)
    )


def start_new_folder(config: Config, tree: str) -> Path:
    """Set *tree*'s results aside so that the next launch starts an empty folder.

    Returns where the old results are now. Refused while a job is writing there,
    or waiting to: it would go on into a folder that has moved.
    """
    from .fileio import locked
    from .recipe import lock_path, set_aside

    lock = lock_path(config, tree)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with locked(lock):
        if jobs := tree_jobs(config, tree):
            raise PipelineError(
                f"{len(jobs)} job{'' if len(jobs) == 1 else 's'} of this project "
                f"({', '.join(jobs[:3])}{', …' if len(jobs) > 3 else ''}) still write into that "
                "folder. Wait for them to finish, or cancel them, first."
            )
        return set_aside(config, tree)


def _unreviewed_block(config: Config, subject: str, session: str) -> LaunchBlock | None:
    """Set when the project converts only from reviewed configs and this unit has none."""
    from .conversion import (
        dcm2bids_config_write_path,
        is_unreviewed_config,
        requires_reviewed_config,
        resolve_dcm2bids_config_path,
    )

    try:
        if not requires_reviewed_config(config):
            return None
    except ValueError as exc:
        return LaunchBlock("unreviewed", str(exc))
    path = resolve_dcm2bids_config_path(config["paths"], subject, session)
    if not path.exists():
        wanted = dcm2bids_config_write_path(config["paths"], subject, session)
        problem = f"There is no reviewed config at {wanted}."
    elif is_unreviewed_config(path):
        problem = f"duckbrain generated {path} and nobody has reviewed it."
    else:
        return None
    return LaunchBlock(
        "unreviewed",
        f"{problem} This project converts only from reviewed configs "
        "([conversion] require_reviewed_config). Review the session on the "
        "Conversion page and press Save Config JSON.",
    )


def advance_one(
    config: Config,
    stage: str,
    subject: str,
    session: str = "",
    *,
    export_only: bool = False,
    **params: Any,
) -> str:
    """Launch (or export) the SLURM job that advances one unit through *stage*.

    Parameters
    ----------
    config : dict
        Loaded duckbrain config with derived ``[paths]``.
    stage : str
        A key of :data:`STAGE_SPECS` (surveyor stage name). Must be SLURM-launchable.
    subject, session : str
        The unit. ``session`` is ``""`` for single-session studies.
    export_only : bool
        Write the sbatch script to ``log_dir`` and return its path instead of
        submitting.
    **params
        Stage-specific overrides (e.g. fMRIPrep ``output_spaces``, ``nprocs``,
        ``mem_gb``, ``anat_only``, ``use_derivatives``, ``extra_flags``; dcm2bids
        ``force``). Omitted values fall back to config defaults.

    Returns
    -------
    str
        The SLURM job id, or the exported script path when ``export_only``.

    Raises
    ------
    PipelineError
        Unknown/non-SLURM stage, a unit the project holds back
        (:func:`launch_block`), or a stage precondition failed (missing license,
        no BOLD runs, etc.).
    """
    spec = stage_specs(config).get(stage)
    if spec is None:
        raise PipelineError(f"Unknown stage {stage!r}.")
    if not spec.is_slurm or spec.build is None:
        raise PipelineError(f"Stage {stage!r} is not launchable as a SLURM job.")
    # A subject-level stage covers every session row at once, so the session is
    # dropped HERE — one place — and the builder, job name, submission record,
    # and live-state join all agree without each knowing about stage units.
    if spec.unit == "subject":
        session = ""

    # An export too: the script it writes is one somebody will sbatch.
    blocked = launch_block(config, stage, subject, session)
    if blocked is not None:
        raise PipelineError(blocked.reason)
    from .recipe import RecipeError, claim, conflict, tree_for

    # Again with this launch's own flags, which can differ from the project's.
    if found := conflict(config, stage, params):
        raise PipelineError(found.message())

    job_name = f"{spec.job_prefix}_{spec.job_tag(subject, session)}"
    # Before the build: builders write (a BIDS filter file, the NORDIC input
    # tree), and a duplicate launch refused after them had already rewritten
    # files the live job is reading.
    if not export_only:
        _refuse_if_already_active(config, job_name, _fit_conflicts(config, stage, subject))

    log_dir = _resolve_log_dir(config)
    Path(log_dir).mkdir(parents=True, exist_ok=True)

    template, ctx = spec.build(config, subject, session, log_dir, params)

    # After build, so a per-unit precondition (missing licence, no denoised BOLD)
    # reports itself before the project-level install is attempted; and before
    # both submit and export, since an exported script is one the user will
    # sbatch as a batch, which is the exposed case.
    _fsaverage_preflight(config, stage, params)

    script = render_sbatch(template, ctx)

    # An export too: nothing of duckbrain's runs when somebody submits it by hand.
    try:
        claim(config, stage, params, lambda: tree_jobs(config, tree_for(stage, config) or ""))
    except RecipeError as exc:
        raise PipelineError(str(exc)) from exc
    if export_only:
        return str(export_script(script, Path(log_dir) / f"{job_name}.sbatch"))

    job_id = submit_job(script, job_name, scripts_dir=log_dir)
    if spec.after_submit is not None:
        spec.after_submit(config, subject, session)
    # Durable record of what we launched — survives past sacct's ~7-day window
    # and is independent of the ephemeral Job Monitor. Never let logging failure
    # sink an otherwise-successful submission. The request record gets its own
    # guard inside the outer one: a failure there must not also cost the TSV row.
    try:
        request_path = ""
        try:
            request_path = str(record_request(config, stage, subject, session, job_id, ctx))
        except Exception:
            request_path = ""
        record_submission(
            config,
            stage,
            subject,
            session,
            job_id,
            script_path=str(archived_script_path(log_dir, job_name, job_id)),
            request_path=request_path,
            **run_provenance(config, stage),
        )
    except Exception:
        pass
    return job_id


def preview_script(config: Config, stage: str, subject: str, session: str = "") -> str:
    """The job script :func:`advance_one` would submit, without writing anything.

    The same builder and template, so what is shown is what runs. The small files
    a builder leaves beside the logs (a BIDS filter, a plan) go to a temporary
    folder, and the script names where a launch would put them. Raises
    :class:`PipelineError` with the reason a launch would be refused.

    dcm2bids is not offered: its builder writes the dataset's own metadata files.
    """
    import tempfile

    spec = stage_specs(config).get(stage)
    if spec is None or spec.build is None or stage == "converted":
        raise PipelineError(f"Stage {stage!r} has no command to preview.")
    if spec.unit == "subject":
        session = ""
    blocked = launch_block(config, stage, subject, session)
    if blocked is not None:
        raise PipelineError(blocked.reason)
    with tempfile.TemporaryDirectory(prefix="duckbrain-preview-") as scratch:
        template, ctx = spec.build(config, subject, session, scratch, {"preview": True})
        return render_sbatch(template, ctx).replace(scratch, str(_resolve_log_dir(config)))


def container_command(script: str) -> str:
    """The ``singularity run`` command in *script*, continuation lines and all."""
    lines = script.splitlines()
    for start, line in enumerate(lines):
        if line.startswith("singularity run"):
            end = start
            while end < len(lines) - 1 and lines[end].endswith("\\"):
                end += 1
            return "\n".join(lines[start : end + 1])
    return ""


# ---- durable submission log (cockpit phase 4) -------------------------------

_SUBMISSION_LOG = "submissions.tsv"
# Provenance columns (tool/tool_version/container/input_variant) sit between the
# unit and the job id so a run is self-describing: *what* tool at *what* version,
# from *which* container, over *which* input variant (raw vs NORDIC-denoised).
# This is duckbrain's own per-run record — the one source that can catch mixed
# provenance in a single derivative dir (on-disk dataset_description.json is
# dataset-level and overwritten by the last run). See TODO ★ Phase A.
# ``runtime`` is what executed the tool, ``code_source`` where its code came from.
# For a container stage the image is the runtime and its Docker tag names the code
# inside; NORDIC has two genuinely distinct artifacts (MATLAB runs it, the toolbox
# checkout is the code). One pair of columns spans both — see run_provenance.
# ``script_path`` points at the immutable per-attempt copy of what was actually
# submitted. Without it the record said which container ran but not what was
# asked of it — and the on-disk script was overwritten by the next retry, so
# after a re-run with different resources or flags the exact command line of the
# failed attempt was unrecoverable even though its log and its row both survived.
# ``request_path`` is the machine-readable half of the same fact: the script
# makes the ask *recoverable* by re-parsing bash, the request record makes it
# *recorded* — which is what a check comparing requested output spaces against
# written ones reads. Design record: ``docs/sanity-checks.md``, Slice B.
_SUBMISSION_COLUMNS = [
    "timestamp",
    "subject",
    "session",
    "stage",
    "tool",
    "tool_version",
    "runtime",
    "code_source",
    "input_variant",
    "job_id",
    "script_path",
    "request_path",
    # Who submitted it. Last so a reader that indexes columns by position keeps
    # working; the header migration adds it to older logs, empty for their rows.
    "user",
]

# Columns renamed since logs were first written. The migration maps rows by *name*,
# so without this a renamed column's values would be silently dropped — and the log
# is rewritten in place, making that loss permanent.
_SUBMISSION_RENAMES = {
    "container": "runtime",
    "container_source": "code_source",
}

# Which underlying tool each surveyor stage runs, and the config key holding its
# pinned version. NORDIC is a MATLAB-toolbox stage with no semantic version key.
_STAGE_TOOL = {
    "converted": ("dcm2bids", "dcm2bids_version"),
    "fmriprep": ("fmriprep", "fmriprep_version"),
    "fmriprep_fit": ("fmriprep", "fmriprep_version"),
    "mriqc": ("mriqc", "mriqc_version"),
    "nordic": ("nordic", None),
    "gnc": ("gradunwarp", None),
    "freesurfer": ("freesurfer", None),
    "qsiprep": ("qsiprep", "qsiprep_version"),
}


def matlab_module(config: Config) -> str:
    """MATLAB module NORDIC runs under, e.g. ``matlab/R2024a``.

    NORDIC's *runtime* — the second of its two version axes, independent of the
    toolbox checkout that supplies its code.
    """
    return str(config.get("nordic", {}).get("matlab_module", "") or "")


def nordic_toolbox_dir(config: Config) -> str:
    """Configured NORDIC toolbox checkout, or ``""``.

    Each user holds their own clone (the licence forbids redistribution), so this
    path — and the commit at it — varies per user. See ``core.toolbox``.
    """
    return str(config.get("paths", {}).get("nordic_toolbox_dir", "") or "")


def resolve_container(config: Config, stage: str) -> Path | None:
    """The container file *stage* would run, via the stage's own resolution.

    Single source of truth for "which image does config point at", so provenance
    recording and the consistency checker can never disagree with the builder.
    ``None`` for stages that run no container (e.g. NORDIC, a MATLAB job).
    """
    if stage == "converted":
        from .conversion import get_container_path
    elif stage in ("fmriprep", "fmriprep_fit"):
        from .fmriprep import get_container_path
    elif stage == "mriqc":
        from .mriqc import get_container_path
    elif stage == "qsiprep":
        from .qsiprep import get_container_path
    else:
        return None
    return get_container_path(config)


def run_provenance(config: Config, stage: str) -> dict[str, str]:
    """Best-effort provenance for a launch: tool, version, runtime, code source,
    input variant.

    Two slots span both kinds of stage. ``runtime`` is what executed the tool —
    the container image, or MATLAB for NORDIC. ``code_source`` is where its code
    came from: for an image, its *build provenance* (the Docker tag it was
    bootstrapped from, read out of the image's own labels — a stronger identity
    than the filename, which is only a convention; see ``core.containers``); for
    NORDIC, the toolbox checkout as ``Owner/Repo@sha`` (``core.toolbox``). A
    container needs only one artifact because the image is both; NORDIC's two move
    independently.

    ``input_variant`` is ``nordic`` when fMRIPrep is routed through the denoised
    tree, else ``raw``. Every field degrades to ``""`` off the resolvable path —
    provenance should never block a submission.
    """
    from .project_steps import StepError, code_records, project_steps

    if step := project_steps(config).get(stage):
        ref = version = ""
        try:
            script = code_records(config, step)[0]
            version = str(script.get("commit") or f"unversioned {script['sha256']}")[:12]
            ref = f"{script.get('repository') or step.script}@{version}"
        except (StepError, OSError):
            pass
        return {
            "tool": step.name,
            # A step duckbrain ships runs a tool of its own; the code source is duckbrain.
            "tool_version": step.uses[0].version[:12] if step.recipe else version,
            "runtime": Path(step.script).name,
            "code_source": ref,
            "input_variant": "",
        }
    tool, version_key = _STAGE_TOOL.get(stage, ("", None))
    containers = config.get("containers", {})
    tool_version = containers.get(version_key, "") if version_key else ""

    runtime = ""
    code_source = ""
    try:
        path = resolve_container(config, stage)
        if path:
            # A container image *is* the runtime; its Docker tag names the code.
            runtime = Path(path).name
            from .containers import container_build_tag

            code_source = container_build_tag(path)
    except Exception:
        runtime = runtime or ""
        code_source = ""

    # NORDIC's two artifacts are genuinely distinct: MATLAB executes it, and its
    # code is a git checkout of the toolbox (core.toolbox). They map onto the same
    # pair of slots a container stage uses — the runtime slot is free precisely
    # because NORDIC runs no image.
    if stage == "nordic":
        try:
            from .toolbox import describe, source_ref

            repo = nordic_toolbox_dir(config)
            tool_version = describe(repo)
            code_source = source_ref(repo)
            runtime = matlab_module(config)
        except Exception:
            tool_version = tool_version or ""
            code_source = ""
            runtime = ""

    # The external recon runs the *system* FreeSurfer — no duckbrain-managed
    # container, no checkout. Its version is the [freesurfer] pin (verified
    # against the recon's own build-stamp at both launch gates), and the install
    # path is the runtime; there is no separate code artifact to cite.
    if stage == "freesurfer":
        try:
            from .freesurfer import fs_bin_dir, fs_version

            tool_version = fs_version(config)
            runtime = str(fs_bin_dir(config).parent)
        except Exception:
            tool_version = tool_version or ""
            runtime = ""

    if stage == "gnc":
        try:
            from .gnc import gradunwarp_path, gradunwarp_version

            code_source = gradunwarp_version(gradunwarp_path(config))
        except Exception:
            code_source = ""

    if stage in ("fmriprep", "fmriprep_fit"):
        from .consistency import configured_arm

        input_variant = configured_arm(config)
    elif stage == "gnc":
        input_variant = "nordic" if _use_nordic(config) else "raw"
    elif stage in ("mriqc", "nordic", "freesurfer", "qsiprep"):
        input_variant = "raw"
    else:
        input_variant = ""

    return {
        "tool": tool,
        "tool_version": tool_version,
        "runtime": runtime,
        "code_source": code_source,
        "input_variant": input_variant,
    }


def _submission_log_path(config: Config) -> Path:
    return Path(_resolve_log_dir(config)) / _SUBMISSION_LOG


def _parse_log_rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    """Parse the log's header and rows, mapping each row onto its header names.

    Tolerant by design: ragged rows (from a pre-migration append of a wider row
    onto a narrower header) are zipped against the header rather than rejected,
    so a log that is already mixed-width still reads.
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], []
    header = [_SUBMISSION_RENAMES.get(c, c) for c in lines[0].split("\t")]
    rows = [dict(zip(header, ln.split("\t"), strict=False)) for ln in lines[1:]]
    return header, rows


def _migrate_log_header(path: Path) -> None:
    """Rewrite an existing log to the current column set, preserving its rows.

    The provenance columns were added after logs already existed in the wild
    (`divatten_gui_beta`'s is the original 5-column ``timestamp/subject/session/
    stage/job_id``). Appending a wider row under a narrower header produces a
    ragged file that ``pd.read_csv`` refuses outright — which would take the
    submission log, the Job Monitor, and every log-overlay consistency check down
    with it. So bring the header up to date *before* appending.

    Rows are re-mapped by column *name* (honoring ``_SUBMISSION_RENAMES``, so a
    renamed column keeps its values rather than being silently dropped into a
    rewritten file), so no data moves columns and new fields fill empty. Rewritten
    atomically: a crash mid-migration leaves the original log intact, never a
    half-written one. Idempotent, and a no-op for a current
    or absent log.
    """
    if not path.exists():
        return
    try:
        # errors="replace": one undecodable byte (a pasted note, a foreign
        # editor) must not stop every later launch from being logged.
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    raw_header = text.splitlines()[0].split("\t") if text.strip() else []
    if not raw_header or raw_header == _SUBMISSION_COLUMNS:
        return
    # Compare the header *as written*: _parse_log_rows renames on the way in, so a
    # log using the old column names would otherwise look current and keep its
    # stale header on disk forever.
    _, rows = _parse_log_rows(text)
    tmp = path.with_suffix(path.suffix + ".migrating")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\t".join(_SUBMISSION_COLUMNS) + "\n")
            for row in rows:
                f.write("\t".join(row.get(c, "") for c in _SUBMISSION_COLUMNS) + "\n")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)  # leave the original untouched


# ---- per-launch request record (the L2 slice of #16; sanity-checks.md) ------

#: Subdirectory of ``log_dir`` holding one JSON per submitted job, named
#: ``<job_id>.json`` — the same immutable per-attempt identity
#: ``archived_script_path`` uses, and it lives on shared FS for the same reason
#: the scripts do.
_REQUESTS_DIR = "requests"

#: Context keys ``build_context`` injects from the project config wholesale —
#: study-wide state every launch shares, not what *this* launch asked for.
#: Everything else in a builder's context is the resolved request: the per-launch
#: values after ``params``-over-config fallback, exactly what the sbatch rendered
#: from. Recording that remainder rather than a curated per-stage field list is
#: deliberate — a knob added to a builder later lands in the record automatically
#: instead of drifting out of it, which is how ``submissions.tsv`` came to carry
#: tool identity and nothing else.
_CONTEXT_CONFIG_KEYS = frozenset(
    {"paths", "containers", "fmriprep", "nordic", "container_flags", "bids_validate"}
)


def request_path_for(config: Config, job_id: str) -> Path:
    """Where one job's request record lives: ``<log_dir>/requests/<job_id>.json``."""
    return Path(_resolve_log_dir(config)) / _REQUESTS_DIR / f"{job_id}.json"


def record_request(
    config: Config,
    stage: str,
    subject: str,
    session: str,
    job_id: str,
    ctx: TemplateContext,
) -> Path:
    """Write the machine-readable record of what this launch asked for.

    ``script_path`` already archives *how* the ask was rendered; this is the ask
    itself, before it became bash — resolved ``output_spaces``, ``anat_only``,
    the generated filter file, extra flags, the SLURM allocation. Keys are
    sorted so two records diff cleanly, because "config drift between runs" is
    one of the two questions this record exists to answer (the other, requested
    versus written output spaces, is ``checks._check_requested_spaces``).

    The top level carries identity and provenance; the launch's own choices sit
    under ``"request"``. ``default=str`` because context values only need to be
    renderable, not JSON-native — a ``Path`` must degrade to its string, never
    take the record down.
    """
    from ..config import flat_settings, tool_settings
    from .bids_metadata import duckbrain_version

    request = {
        k: v
        for k, v in ctx.items()
        if k not in _CONTEXT_CONFIG_KEYS and k not in ("subject", "session")
    }
    record = {
        "duckbrain": duckbrain_version(),
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "stage": stage,
        "subject": subject,
        "session": session,
        "job_id": str(job_id),
        "user": current_user(),
        "request": request,
        # Two records of one unit that differ here ran different pipelines.
        "settings": flat_settings(tool_settings(config)),
    }
    path = request_path_for(config, job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(record, f, indent=2, sort_keys=True, default=str)
    return path


def record_submission(
    config: Config,
    stage: str,
    subject: str,
    session: str,
    job_id: str,
    *,
    tool: str = "",
    tool_version: str = "",
    runtime: str = "",
    code_source: str = "",
    input_variant: str = "",
    script_path: str = "",
    request_path: str = "",
) -> Path:
    """Append one launched job to ``<log_dir>/submissions.tsv`` (tab-separated).

    Provenance fields (``tool``/``tool_version``/``runtime``/``code_source``/
    ``input_variant``/``script_path``/``request_path``) are keyword-only with
    empty defaults, so older/hand callers still work; the cockpit passes them via
    :func:`run_provenance` and :func:`record_request`. Idempotent header: writes
    the column row only when creating the file.
    """
    path = _submission_log_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _log_lock(path):
        return _append_submission(
            path,
            [
                subject,
                session,
                stage,
                tool,
                tool_version,
                runtime,
                code_source,
                input_variant,
                str(job_id),
                script_path,
                request_path,
                current_user(),
            ],
        )


def _log_lock(path: Path) -> AbstractContextManager[None]:
    """Hold an exclusive lock on ``<path>.lock`` (best effort).

    Two people's GUIs append to one project's log. The append alone is a single
    small write, but the header migration replaces the file, and an append
    landing during that replace goes to the old file and is lost. The lock
    itself is :func:`.fileio.locked`.
    """
    from .fileio import locked

    return locked(path)


def _append_submission(path: Path, fields: list[str]) -> Path:
    """Append one row (after the timestamp) under an up-to-date header."""
    _migrate_log_header(path)
    # An empty file needs the header as much as an absent one: written without
    # it, the first row became the header the next append's migration read, and
    # that row was dropped.
    write_header = not path.exists() or path.stat().st_size == 0
    ts = datetime.now().isoformat(timespec="seconds")
    row = [ts, *fields]
    with open(path, "a", encoding="utf-8") as f:
        if write_header:
            f.write("\t".join(_SUBMISSION_COLUMNS) + "\n")
        f.write("\t".join(row) + "\n")
    return path


def read_submissions(config: Config, limit: int | None = None) -> pd.DataFrame:
    """Read the durable submission log (empty frame if none). Oldest-first.

    Reindexed to the current column set so a legacy log written before the
    provenance columns existed still reads back with those columns present
    (empty), and consumers can rely on a stable schema.

    Never raises on a malformed log: a ragged file (a wider row appended under a
    narrower header, before :func:`_migrate_log_header` existed) falls back to a
    tolerant hand parse rather than taking down every caller. A durable record is
    worth more read best-effort than not at all.
    """
    path = _submission_log_path(config)
    if not path.exists():
        return pd.DataFrame(columns=_SUBMISSION_COLUMNS)
    try:
        df = pd.read_csv(
            path, sep="\t", dtype=str, encoding="utf-8", encoding_errors="replace"
        ).fillna("")
        df = df.rename(columns=_SUBMISSION_RENAMES)
    except (ValueError, OSError, pd.errors.ParserError):
        try:
            # renames on the way in; errors="replace" as in the migration
            _, rows = _parse_log_rows(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return pd.DataFrame(columns=_SUBMISSION_COLUMNS)
        df = pd.DataFrame(rows, dtype=str).fillna("")
    df = df.reindex(columns=_SUBMISSION_COLUMNS, fill_value="")
    return df.tail(limit) if limit else df


# ---- live SLURM-state fusion (cockpit phase 2) ------------------------------
#
# The surveyor reads only the filesystem, so a job that is *running right now*
# leaves the same half-populated derivative as one that *crashed* — both grade
# PARTIAL. An actionable cockpit must not offer "re-run" on a live job (that
# double-submits). survey_live() overlays scheduler truth (squeue + sacct) onto
# the filesystem matrix, keyed by the f"{prefix}_{tag}" job name.

# squeue states we treat as not-yet-running (everything else active = running).
_QUEUED_STATES = {"PENDING", "CONFIGURING"}
# sacct terminal states that mean the last attempt did not succeed.
_FAILED_STATES = {
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "OUT_OF_MEMORY",
    "NODE_FAIL",
    "BOOT_FAIL",
    "DEADLINE",
    "PREEMPTED",
}


def _norm_state(state: str) -> str:
    """Leading SLURM state token, upper-cased (sacct emits e.g. 'CANCELLED by 42')."""
    return state.split()[0].upper() if state else ""


def _attempt_order(job: JobInfo) -> tuple[str, int]:
    """Sort key putting the most recent attempt of a job name last.

    ``submit_time`` is sacct's ``Submit``, ISO-8601 and so lexically ordered;
    it reads ``Unknown`` or empty for some records, which sorts before any real
    timestamp — right, since a record we can't date shouldn't outrank one we can.
    The numeric job id breaks ties (two submissions in the same second) and is
    monotonic within a cluster. Array tasks arrive as ``12345_3``; the base id is
    what orders attempts, the task index is noise here.
    """
    ts = job.submit_time if job.submit_time and job.submit_time[0].isdigit() else ""
    base = str(job.job_id).split("_")[0].split(".")[0]
    return (ts, int(base) if base.isdigit() else 0)


class JobIndex(TypedDict):
    """One squeue+sacct pull, indexed the three ways the cockpit reads it.

    A ``TypedDict`` rather than a dataclass because it is already subscripted at
    every call site and in the tests; the keys are all required, so the plain
    class form says everything. What it buys over the bare ``dict`` it replaces:
    ``jobs["by_id"]`` and ``jobs["active"]`` are a mapping and a list, and
    nothing but ``dict[str, Any]`` could have described both at once.
    """

    by_id: dict[str, JobInfo]
    active: list[JobInfo]
    history: list[JobInfo]


def _slurm_account(config: Config) -> str:
    """The project's Slurm account, or ``""`` when the project names none."""
    return str((config.get("slurm") or {}).get("account") or "")


def _ledger_job_ids(config: Config) -> set[str]:
    """Job ids this project's submission log recorded (best effort)."""
    try:
        return set(read_submissions(config)["job_id"].astype(str))
    except Exception:
        return set()


def _base_job_id(job_id: str) -> str:
    """``12345`` for ``12345``, ``12345_3`` or ``12345.batch``."""
    return str(job_id).split("_")[0].split(".")[0]


def belongs_to_project(job: JobInfo, tag: str, ledger_ids: set[str], me: str) -> bool:
    """Whether *job* is one of this project's, whoever submitted it.

    A tagged job (any ``duckbrain:`` comment) belongs when its tag is this
    project's, or when this project's submission log recorded its id: that is
    what keeps another project's identically named ``fmriprep_04_01`` off this
    board. The log matters for a tag computed from another spelling of the same
    project directory, as every tag was before ``project_key`` resolved
    symlinks. Untagged jobs predate the tag. They belong if this project's
    submission log recorded their id, or if they are the viewer's own, which is
    what the board showed before it could see anyone else's, so nothing it used
    to show disappears.
    """
    from ..config import JOB_COMMENT_PREFIX

    if _base_job_id(job.job_id) in ledger_ids:
        return True
    if job.comment.startswith(JOB_COMMENT_PREFIX):
        return job.comment == tag
    return not job.user or job.user == me


def _job_state_maps(
    config: Config | None = None,
) -> tuple[dict[str, str], dict[str, JobInfo], list[JobInfo], list[JobInfo]]:
    """Build name→state lookups from squeue (active) and sacct (recent history).

    Returns ``(active, latest, active_jobs, hist)`` — the first two are the
    name-keyed maps survey_live overlays; the last two are the raw
    :class:`JobInfo` lists (so a single squeue/sacct pull can also feed the
    cockpit's per-cell job detail + the all-jobs panel without querying twice).
    Degrades to empty maps/lists when SLURM isn't reachable (e.g. off-cluster).

    **Scoped to the project, not to the viewer.** When the project names a
    Slurm account, both queries cover every user's jobs on it, and only this
    project's (:func:`belongs_to_project`) reach the name-keyed maps. So a cell
    a labmate is running reads running for everyone, and cannot be launched a
    second time from here. The raw lists keep the viewer's own jobs from other
    projects too, because the all-jobs panel is the viewer's catch-all. With no
    account configured it falls back to the viewer's own jobs, as before.

    History reduces to the **latest attempt per job name**, not to a pair of
    unordered "has failed" / "has completed" sets. Those sets discarded order
    entirely, so a name that had ever completed could never show a failure again:
    attempt 1 completes, attempt 2 fails, and the cell stayed silent for the
    remaining seven days of the window (DB-006 in the 2026-07-22 review). The
    test that was supposed to pin this asserted the failed-then-completed case,
    which an order-insensitive implementation passes either way round.
    """
    from ..config import project_job_comment

    config = config or {}
    account = _slurm_account(config)
    scope = {"account": account} if account else {}
    try:
        active_all = list_jobs(**scope)
    except Exception:
        active_all = []
    try:
        hist_all = job_history(days=7, **scope)
    except Exception:
        hist_all = []

    me = current_user()
    tag = project_job_comment(config)
    ledger = _ledger_job_ids(config) if account else set()

    def mine_or_ours(j: JobInfo) -> bool:
        return belongs_to_project(j, tag, ledger, me) or j.user == me

    active_jobs = [j for j in active_all if mine_or_ours(j)]
    hist = [j for j in hist_all if mine_or_ours(j)]

    active: dict[str, str] = {}
    for j in active_jobs:
        if not belongs_to_project(j, tag, ledger, me):
            continue
        # One name can be several live records: the tasks of an array (NORDIC
        # runs one per BOLD run). Any running task makes the cell running; a
        # task still pending behind it must not overwrite that with "queued".
        if _norm_state(j.state) not in _QUEUED_STATES:
            active[j.name] = "running"
        else:
            active.setdefault(j.name, "queued")

    latest: dict[str, JobInfo] = {}
    for j in hist:
        if not belongs_to_project(j, tag, ledger, me):
            continue
        prev = latest.get(j.name)
        if prev is None or _attempt_order(j) > _attempt_order(prev):
            latest[j.name] = j
        elif _attempt_order(j) == _attempt_order(prev) and (_norm_state(j.state) in _FAILED_STATES):
            # A tie is one attempt seen as several records: the tasks of an
            # array share name, submit time and base id. The attempt failed if
            # any task did, so a failed task is kept over a completed sibling
            # listed after it (which used to hide the failure).
            latest[j.name] = j
    return active, latest, active_jobs, hist


def survey_live(
    config: Config, with_jobs: bool = False
) -> pd.DataFrame | tuple[pd.DataFrame, JobIndex]:
    """:func:`~duckbrain.core.surveyor.survey_project` overlaid with SLURM state.

    For each surveyor stage that is SLURM-launchable (converted/fmriprep/mriqc),
    adds a companion ``<stage>_job`` column with one of ``running`` / ``queued``
    / ``failed`` / ``""``. Precedence: an active job wins; else a filesystem
    COMPLETE is never downgraded by a stale sacct failure; else the **latest**
    recent attempt of that job name reads ``failed`` if it failed.

    The base status columns are left untouched — filesystem truth and scheduler
    truth stay separate, debuggable facts.

    With ``with_jobs=True`` returns ``(matrix, jobs)`` where ``jobs`` is
    ``{"by_id": {job_id: JobInfo}, "active": [...], "history": [...]}`` from the
    *same* squeue/sacct pull — so the cockpit can show per-cell job detail and an
    all-jobs panel without querying SLURM again. Default returns just the matrix.
    """
    matrix = survey_project(config)
    active, latest, active_jobs, hist = _job_state_maps(config)

    specs = stage_specs(config)
    overlay_stages = [s for s, spec in specs.items() if spec.is_slurm]
    for stage in overlay_stages:
        if stage not in matrix.columns:  # defensive: stage w/o a surveyor column
            continue
        spec = specs[stage]
        vals = []
        for _, row in matrix.iterrows():
            name = f"{spec.job_prefix}_{spec.job_tag(row['subject'], row['session'])}"
            if name in active:
                vals.append(active[name])
            elif row[stage] == Status.COMPLETE.value:
                vals.append("")
            elif (job := latest.get(name)) is not None and _norm_state(job.state) in _FAILED_STATES:
                vals.append("failed")
            else:
                vals.append("")
        matrix[f"{stage}_job"] = vals

    if with_jobs:
        by_id: dict[str, JobInfo] = {}
        for j in hist:  # active overrides history for the same id
            by_id[str(j.job_id)] = j
        for j in active_jobs:
            by_id[str(j.job_id)] = j
        return matrix, {"by_id": by_id, "active": list(active_jobs), "history": list(hist)}
    return matrix


#: Dependencies whose n/a grade is per unit and means "nothing to produce".
_NA_SATISFIES = frozenset({"nordic", "gnc", "fmriprep_fit"})


def stage_runnable(row: pd.Series, stage: str, config: Config | None = None) -> bool:
    """Whether *stage* can be launched now for the unit in *row* (a survey_live row).

    True when the stage is ready (:func:`stage_ready`) and, given a *config*, the
    project does not hold it back (:func:`launch_block`). This is the cockpit's
    per-cell run gate.
    """
    if not stage_ready(row, stage, config):
        return False
    return (
        config is None
        or launch_block(config, stage, str(row["subject"]), str(row["session"])) is None
    )


def stage_ready(
    row: pd.Series, stage: str, config: Config | None = None, *, again: bool = False
) -> bool:
    """Whether the pipeline's own state allows launching *stage* for this unit.

    True when the stage is SLURM-launchable, not already complete, has no active
    (running/queued) job, and its dependency stage is complete. *again* allows a
    COMPLETE stage too, for a caller that offers to run finished units again.

    When *config* is supplied, dependencies are resolved via
    :func:`effective_dependencies`, so a ``use_nordic`` project gates fMRIPrep on
    ``nordic`` instead of ``converted`` and an external-recon project gates it on
    ``freesurfer`` too. Omitting *config* keeps the static ``STAGE_SPECS``
    dependency (back-compat for existing callers).
    """
    spec = (stage_specs(config) if config is not None else STAGE_SPECS).get(stage)
    if spec is None or not spec.is_slurm or stage not in row:
        return False
    if row.get(f"{stage}_job", "") in ("running", "queued"):
        return False
    # COMPLETE: nothing left to do. NA: nothing to do at all — the stage does not
    # apply to this project (NORDIC without use_nordic), and offering it launched
    # days of compute for a derivative nothing would read (TODO #17.4).
    if row[stage] == Status.NA.value or (row[stage] == Status.COMPLETE.value and not again):
        return False
    deps = (
        effective_dependencies(config, stage)
        if config is not None
        else ((spec.depends_on,) if spec.depends_on else ())
    )
    for dep in deps:
        if row.get(dep) == Status.COMPLETE.value:
            continue
        # NORDIC is n/a in a converted unit with no BOLD: nothing to denoise,
        # so nothing to wait for. Other n/a dependencies are not satisfied:
        # `ingested` n/a means an external-BIDS project, where conversion must
        # never be offered.
        # A step of the project's own is n/a where there is no scan of its kind.
        if (dep in _NA_SATISFIES or dep not in STAGE_SPECS) and row.get(dep) == Status.NA.value:
            continue
        return False
    return True
