"""fMRIPrep orchestration — build Singularity commands for fMRIPrep runs."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .containers import isolation_flags

if TYPE_CHECKING:
    from ..config import Config


# Only functional-family suffixes are restricted to the session. Anatomicals
# (t1w/t2w) are deliberately left unfiltered: in multi-session studies the
# anatomical is often acquired in a single session and shared, so filtering it
# to a func session would leave fMRIPrep with no anatomical. (Matches mmmdata's
# run_fmriprep.py.)

_SESSION_FILTER_SUFFIXES = ("bold", "sbref", "fmap")

# fMRIPrep 25.2 tracks sessions by default: one job reads *every* session of the
# subject as one processing group, and the session list is appended to the
# FreeSurfer subject ID (sub-01_ses-1-2). duckbrain's model predates that — one
# job per session, chosen by the filter above, with the anatomy and the recon
# subject-level (freesurfer.subject_import_dir). Under tracking the two collide:
# niworkflows refuses a session filter that disagrees with the group's session
# list before building anything ('Conflicting entities for "session" found:
# 1 // ['1', '2']'), and a recon at sub-01 is not the sub-01_ses-* fMRIPrep then
# looks for. So duckbrain turns tracking off itself, on every launch, rather than
# leave it to each project's extra_flags — the one project that knew to set it
# there was the one that had already hit the error.
NO_TRACK_SESSIONS_FLAG = "--no-track-sessions"
_TRACKING_SINCE = (25, 2)
# 26.0 made subject-level anatomy the default again: the flag only warns there,
# and 27 removes it.
_TRACKING_UNTIL = (26, 0)


def tracks_sessions(version: str) -> bool:
    """Whether fMRIPrep *version* tracks sessions by default, and so needs the flag.

    True for 25.2 up to, not including, 26.0. Older releases reject
    ``--no-track-sessions`` as an unknown argument and newer ones do not track. A
    tag with no ``major.minor`` ("latest", "unstable") is taken as current.
    """
    m = re.match(r"\s*(\d+)\.(\d+)", str(version))
    if not m:
        return False
    return _TRACKING_SINCE <= (int(m.group(1)), int(m.group(2))) < _TRACKING_UNTIL


def session_tracking_conflict(extra_flags: str, session: str = "") -> str:
    """Why the operator's *extra_flags* cannot run beside duckbrain's session handling.

    Returns the refusal text, or ``""`` when there is none. Session tracking,
    ``sessionwise`` anatomy and ``--session-label`` each hand fMRIPrep a session
    list of its own, which the per-session filter then contradicts — the run
    would die at workflow build, after its queue wait.

    ``--bold-coreg-level subject`` (fMRIPrep 26) is refused for a session-scoped
    launch (*session* given) for the opposite reason: it would *not* die. It
    builds one BOLD reference from every run the job sees and registers that to
    the anatomy once; a job here sees one session, so each session's job would
    build a "subject" reference from its own runs alone, which is
    ``--bold-coreg-level session`` under a name that says otherwise. ``session``
    and ``run`` mean what they say under a per-session job and pass.
    """
    tokens = shlex.split(extra_flags or "")
    coreg_subject = any(
        t == "--bold-coreg-level=subject"
        or (t == "--bold-coreg-level" and tokens[i + 1 : i + 2] == ["subject"])
        for i, t in enumerate(tokens)
    )
    if coreg_subject and session:
        return (
            "Refusing to launch fMRIPrep: extra_flags sets --bold-coreg-level subject, "
            "which builds one BOLD reference from all of a subject's runs. duckbrain "
            f"runs one session per job (this one: ses-{session}), so each job would "
            "build its 'subject' reference from that session's runs alone. Use "
            "--bold-coreg-level session, or take the flag out and set [fmriprep] "
            "subject_fit = true, which estimates the whole subject in one job first."
        )
    sessionwise = any(
        t == "--subject-anatomical-reference=sessionwise"
        or (t == "--subject-anatomical-reference" and tokens[i + 1 : i + 2] == ["sessionwise"])
        for i, t in enumerate(tokens)
    )
    # `--session-label=01` is the same flag as `--session-label 01`; matched
    # on the bare token only, the `=` form passed the refusal and the job died
    # at workflow build after its queue wait.
    found: list[str] = [
        f
        for f in ("--track-sessions", "--session-label")
        if any(t == f or t.startswith(f + "=") for t in tokens)
    ]
    if sessionwise:
        found.append("--subject-anatomical-reference sessionwise")
    if not found:
        return ""
    return (
        f"Refusing to launch fMRIPrep: extra_flags sets {', '.join(found)}. duckbrain "
        "runs one session per job and builds the anatomy and FreeSurfer recon once "
        f"per subject, so it passes {NO_TRACK_SESSIONS_FLAG} itself; these flags "
        "would hand fMRIPrep a session list that contradicts the job's own. Remove "
        "them from [fmriprep] extra_flags."
    )


def session_tracking_args(version: str, extra_flags: str = "") -> list[str]:
    """The session-tracking flag duckbrain adds for fMRIPrep *version*.

    Empty for a release without tracking, and when *extra_flags* already
    carries the flag (projects that set it there before duckbrain did).
    """
    if not tracks_sessions(version) or NO_TRACK_SESSIONS_FLAG in shlex.split(extra_flags or ""):
        return []
    return [NO_TRACK_SESSIONS_FLAG]


def write_bids_filter(
    path: str | Path,
    session: str = "",
    t1w_rec: str = "",
    fit_sessions: list[str] | None = None,
) -> Path:
    """Write fMRIPrep's BIDS filter JSON and return the written path.

    *session* restricts the functional acquisitions to that session; anatomicals
    are left unfiltered by session (see ``_SESSION_FILTER_SUFFIXES``). *t1w_rec*
    restricts the T1w to that ``rec-`` label — the same image the ``freesurfer``
    stage reads, so the two never build from different scans (``core/anat.py``).
    fMRIPrep merges each entry into its default query, so naming only the entity
    keeps the rest of that query intact. QSIPrep's filter has the same ``t1w``
    key and merge, so its builder writes one here with no *session*.

    *fit_sessions* is the whole-subject form: those sessions' BOLD and fieldmaps,
    and nothing on ``sbref``. fMRIPrep looks up each run's SBRef by the run's own
    entities and then applies this filter over them, so a session *list* there
    replaces the run's session and matches another session's SBRef.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    bids_filter: dict[str, dict[str, str | list[str]]] = {}
    if fit_sessions:
        bids_filter = {suf: {"session": list(fit_sessions)} for suf in ("bold", "fmap")}
    elif session:
        bids_filter = {suf: {"session": session} for suf in _SESSION_FILTER_SUFFIXES}
    if t1w_rec:
        bids_filter["t1w"] = {"reconstruction": t1w_rec}
    with open(path, "w") as f:
        json.dump(bids_filter, f, indent=2)
    return path


def write_session_filter(path: str | Path, session: str) -> Path:
    """Write a BIDS filter JSON restricting functional acquisitions to *session*."""
    return write_bids_filter(path, session=session)


def find_anat_derivatives(derivatives_dir: str | Path, subject: str) -> list[Path]:
    """Reusable preprocessed anatomicals for *subject*, newest-path-sorted.

    **Subject-scoped on purpose, not session-scoped.** fMRIPrep's own precomputed
    lookup (``smriprep.utils.bids.collect_derivatives``) queries by subject and
    never filters on session, so an anat preprocessed in ses-01 is reused for
    every other session of that subject — which is exactly the longitudinal
    pattern (recon-all once, share it) mmmdata-style studies run. Looking under
    ``sub-XX/ses-YY/`` instead refused reuse for every session but the one the
    T1w was acquired in, since fMRIPrep 24.x stamps the anat with its *source*
    session and writes it to ``sub-XX/ses-01/anat/``.

    Native space only (``_space-`` excluded), matching smriprep's ``space: null``
    query — the standard-space copies are not what ``--derivatives`` reads, and
    counting them would make a single anat look like several.
    """
    root = Path(derivatives_dir) / "fmriprep"
    if not root.is_dir():
        return []
    try:
        return sorted(
            p
            for p in root.glob(f"sub-{subject}/**/anat/sub-{subject}*_desc-preproc_T1w.nii.gz")
            if p.is_file() and p.stat().st_size > 0 and "_space-" not in p.name
        )
    except (OSError, ValueError):
        return []


def has_anat_derivatives(derivatives_dir: str | Path, subject: str) -> bool:
    """True if a prior fMRIPrep run left reusable preprocessed anatomicals for *subject*.

    Gates the "reuse anat derivatives" option. Pointing ``--derivatives`` at a tree
    that holds no anat for *subject* is a silent no-op: fMRIPrep rebuilds the whole
    anat workflow and logs nothing about the reuse it could not do, so the user
    believes they saved hours that were in fact spent. Pattern matches the
    surveyor's ``_fmriprep_status`` so both agree on what a finished anat looks like.
    """
    return bool(find_anat_derivatives(derivatives_dir, subject))


def anat_derivative_session(derivatives_dir: str | Path, subject: str) -> str:
    """Session label the reusable anat was preprocessed under, or ``""``.

    For messages only — reuse itself is subject-scoped. ``""`` covers both "no
    anat" and a subject-level ``sub-XX/anat/`` layout (older fMRIPrep), so ask
    :func:`has_anat_derivatives` whether reuse is possible at all.
    """
    found = find_anat_derivatives(derivatives_dir, subject)
    if not found:
        return ""
    ses = found[0].parent.parent.name
    return ses[4:] if ses.startswith("ses-") else ""


def output_arm_conflict(config: Config) -> str:
    """Why launching fMRIPrep now would overwrite a tree built from the *other* input.

    Returns the refusal text, or ``""`` when the launch is safe.

    fMRIPrep has one output directory here, ``<derivatives>/fmriprep``, whether
    or not ``use_nordic`` is set (``pipeline._build_fmriprep``; TODO ``#5b``
    item 1). The toggle changes only the *input*. So flipping it on a project
    whose tree was built from raw data does not produce a second arm beside the
    first — it writes NORDIC-derived outputs into the raw tree, and fMRIPrep
    rewrites the tree-level ``dataset_description.json`` on every run, so the
    whole tree's recorded provenance flips to the new input while every subject
    not re-run is still the old one. Nothing in the GUI said so. mmmdata holds
    a 535 G raw arm this would have destroyed on one mis-set toggle.

    The tree is judged by what it records, not by config: ``DatasetLinks.raw``,
    which fMRIPrep writes itself (``qc_report.fmriprep_input_variant``). A tree
    that records no link — absent, empty, or written by something that did not
    record its input — cannot be judged and is not refused; the cost of guessing
    wrong there is a rename, but the cost of refusing an externally-run tree
    that is fine would be a stage nobody can launch. The submission log is
    deliberately not consulted: it records *submissions*, cancelled and failed
    ones included, so it can claim an input the tree never received.
    """
    from .consistency import configured_arm
    from .qc_report import fmriprep_input_variant, resolve_fmriprep_dir

    on_disk = fmriprep_input_variant(config)
    if on_disk == "unknown":
        return ""
    wanted = configured_arm(config)
    if on_disk == wanted:
        return ""
    tree = resolve_fmriprep_dir(config)
    described = {
        "raw": "raw BIDS data",
        "nordic": "the NORDIC-denoised tree",
        "raw+gnc": "the gradient-corrected tree made from raw data",
        "nordic+gnc": "the gradient-corrected tree made from NORDIC output",
    }
    # Name the setting that disagrees; both, when both do.
    settings = []
    if on_disk.startswith("nordic") != wanted.startswith("nordic"):
        settings.append(("use_nordic", wanted.startswith("nordic")))
    if on_disk.endswith("+gnc") != wanted.endswith("+gnc"):
        settings.append(("[gnc] use_gnc", wanted.endswith("+gnc")))
    state = " and ".join(f"{name} is {'on' if on else 'off'}" for name, on in settings)
    names = " and ".join(name for name, _ in settings)
    return (
        f"Refusing to launch fMRIPrep: {tree} was built from {described[on_disk]}, "
        f"but {state}, so this run would feed "
        f"it {described[wanted]}. fMRIPrep writes to that one directory whichever "
        "input it reads, overwriting the subject's outputs and the tree's own "
        f"provenance record — the two arms cannot share it. Either set {names} "
        "to match the tree on the Pipeline page, or move the existing tree aside first "
        f"(e.g. rename it to {tree.name}_{on_disk.replace('+', '_')}; the Status board "
        "reports every fmriprep_* tree beside the canonical one) and launch into an empty "
        f"{tree.name}."
    )


def build_fmriprep_command(
    bids_dir: str | Path,
    output_dir: str | Path,
    work_dir: str | Path,
    subject: str,
    container_path: str | Path,
    fs_license: str | Path,
    session: str | None = None,
    output_spaces: list[str] | None = None,
    nprocs: int = 8,
    mem_gb: int = 32,
    anat_only: bool = False,
    derivatives: str | Path | None = None,
    bids_filter_file: str | Path | None = None,
    extra_args: list[str] | None = None,
    fmriprep_version: str = "",
    *,
    write_filter: bool = True,
) -> list[str]:
    """Construct a Singularity run command for fMRIPrep.

    Parameters
    ----------
    bids_dir : path
        Input BIDS directory.
    output_dir : path
        fMRIPrep output directory.
    work_dir : path
        Working directory for intermediate files.
    subject : str
        Subject label (without "sub-" prefix).
    container_path : path
        Path to fMRIPrep Singularity image.
    fs_license : path
        Path to FreeSurfer license file.
    session : str, optional
        Session label to restrict processing.
    output_spaces : list[str], optional
        Output spaces. Defaults to MNI152NLin2009cAsym:res-2, fsaverage6, func,
        T1w, fsnative — the mmmdata public-tree set since 2026-09-07.
    nprocs : int
        Number of processors.
    mem_gb : int
        Memory limit in GB.
    anat_only : bool
        Run only anatomical workflows.
    derivatives : path, optional
        Precomputed derivatives (e.g., anat-only outputs to reuse).
    bids_filter_file : path, optional
        BIDS filter JSON to restrict processing.
    extra_args : list[str], optional
        Additional fMRIPrep arguments.
    fmriprep_version : str, optional
        The container's release, which decides whether ``--no-track-sessions``
        is passed (``tracks_sessions``). Empty is taken as current.

    Returns
    -------
    list[str]
        Command arguments for subprocess.
    """
    bids_dir = Path(bids_dir)
    output_dir = Path(output_dir)
    work_dir = Path(work_dir)
    container_path = Path(container_path)
    fs_license = Path(fs_license)

    if output_spaces is None:
        output_spaces = ["MNI152NLin2009cAsym:res-2", "fsaverage6", "func", "T1w", "fsnative"]

    # A work dir per unit, sessionless too: two subjects' jobs sharing one
    # nipype cache race exactly as two sessions' do.
    work_dir = work_dir / (f"sub-{subject}_ses-{session}" if session else f"sub-{subject}")

    binds = [
        f"{bids_dir}:{bids_dir}:ro",
        f"{output_dir}:{output_dir}",
        f"{work_dir}:{work_dir}",
        f"{fs_license.parent}:{fs_license.parent}:ro",
    ]

    # Not when it is the output dir (the anat-reuse case): binding one path
    # read-write and read-only makes Singularity drop one of the two, as
    # fmriprep.sbatch.j2 already says and guards.
    if derivatives and Path(derivatives) != output_dir:
        binds.append(f"{derivatives}:{derivatives}:ro")
    # A caller's filter file can sit anywhere (duckbrain's own go to the log
    # dir), so it is bound by itself; the session filter below is written into
    # work_dir, which is already bound.
    if bids_filter_file:
        binds.append(f"{bids_filter_file}:{bids_filter_file}:ro")

    cmd = ["singularity", "run", *isolation_flags()]
    for b in binds:
        cmd.extend(["-B", b])

    cmd.extend(
        [
            str(container_path),
            str(bids_dir),
            str(output_dir),
            "participant",
            "--participant-label",
            subject,
            "--output-spaces",
            *output_spaces,
            "--fs-license-file",
            str(fs_license),
            "--nprocs",
            str(nprocs),
            "--mem-mb",
            str(mem_gb * 1024),
            "-w",
            str(work_dir),
            "--skip-bids-validation",
            "--notrack",
        ]
    )

    if anat_only:
        cmd.append("--anat-only")

    if derivatives:
        cmd.extend(["--derivatives", str(derivatives)])

    if bids_filter_file:
        cmd.extend(["--bids-filter-file", str(bids_filter_file)])
    elif session:
        filter_path = work_dir / "bids_filter.json"
        if write_filter:  # a dry run describes the command and writes nothing
            write_session_filter(filter_path, session)
        cmd.extend(["--bids-filter-file", str(filter_path)])

    cmd.extend(session_tracking_args(fmriprep_version, shlex.join(extra_args or [])))
    if extra_args:
        cmd.extend(extra_args)

    return cmd


def run_fmriprep(
    dry_run: bool = False,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str] | list[str]:
    """Build and optionally execute the fMRIPrep command.

    All kwargs are forwarded to build_fmriprep_command.
    """
    cmd = build_fmriprep_command(**kwargs, write_filter=not dry_run)
    if dry_run:
        return cmd
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def get_container_path(config: Config) -> Path:
    """Get the path to the fMRIPrep Singularity image from config."""
    containers_dir = Path(config["paths"]["containers_dir"])
    version = config["containers"]["fmriprep_version"]
    for pattern in [
        f"fmriprep-{version}.sif",
        f"fmriprep-{version}.simg",
        f"fmriprep_{version}.sif",
        "fmriprep.sif",
        "fmriprep.simg",
    ]:
        path = containers_dir / pattern
        if path.exists():
            return path
    return containers_dir / f"fmriprep-{version}.sif"


def find_fs_license(config: Config) -> Path | None:
    """Auto-detect FreeSurfer license file.

    Checks (in order):
    1. config paths.fs_license
    2. $FREESURFER_HOME/license.txt
    3. $FS_LICENSE
    4. ~/license.txt
    """
    import os

    # From config
    lic = config.get("paths", {}).get("fs_license", "")
    if lic and Path(lic).exists():
        return Path(lic)

    # Environment
    fs_home = os.environ.get("FREESURFER_HOME", "")
    if fs_home:
        p = Path(fs_home) / "license.txt"
        if p.exists():
            return p

    fs_lic = os.environ.get("FS_LICENSE", "")
    if fs_lic and Path(fs_lic).exists():
        return Path(fs_lic)

    # Home directory
    p = Path.home() / "license.txt"
    if p.exists():
        return p

    return None
