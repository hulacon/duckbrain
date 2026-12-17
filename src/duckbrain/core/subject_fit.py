"""One BOLD-to-anatomy alignment per subject, from jobs that each see one session.

fMRIPrep 26's ``--bold-coreg-level subject`` builds one BOLD reference from all of
a subject's runs and registers that to the anatomy once. It needs every run in
one job, and a densely sampled subject has hundreds. ``[fmriprep] subject_fit``
splits the work:

* **fit** (stage ``fmriprep_fit``, one job per subject): ``--level minimal`` over
  every session. It writes the anatomy, each run's motion, distortion and
  alignment transforms, and the subject's BOLD reference. No preprocessed series.
* **write** (stage ``fmriprep``, one job per session): ``--level full`` with
  ``--derivatives`` pointing at the tree the fit wrote, which it adds to.

**What makes it dangerous.** If any run of a job lacks its transform to the
subject reference, fMRIPrep rebuilds the reference from the runs that job sees
and writes it over the subject's, with a warning in the log and exit 0
(``init_bold_template_coreg_wf``). Every session written afterwards is then
aligned to a different reference from the ones before. So a write is refused
unless :func:`fit_problems` is empty, a fit and a write of one subject are never
active together (``pipeline``), and a session written before the latest fit is
graded unfinished (:func:`written_before_fit`).

**Sessions that cannot join.** fMRIPrep will not build one reference from runs of
different voxel sizes, or from runs with and without a fieldmap. Those sessions
are named in ``[fmriprep] run_level_sessions`` and preprocessed on their own,
each run aligned separately. The list is declared, not inferred, and
:func:`join_conflict` refuses a list that disagrees with the data in either
direction: a session that stops matching should be noticed, not dropped.

**Not covered.** A fit is judged against the images it was made from by date
(:func:`fit_problems`). A changed gradient coefficient file is not seen here:
rerun the fit after correcting the images again.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .ingestion import sub_ses_relpath

if TYPE_CHECKING:
    from ..config import Config

#: ``--bold-coreg-level`` arrived in this release.
_COREG_LEVEL_SINCE = (26, 0)

#: Voxel sizes fMRIPrep treats as equal (``fmriprep.utils.bids.ZOOM_TOLERANCE``).
_ZOOM_TOLERANCE = 1e-3

#: Flags this mode decides per job, so an operator's copy would contradict it.
_OWNED_FLAGS = ("--level", "--bold-coreg-level", "--derivatives", "-d")


class SubjectFitError(RuntimeError):
    """The subject-level fit cannot run, or cannot be reused, as configured."""


# ---- configuration ----------------------------------------------------------


def subject_fit(config: Config) -> bool:
    """Whether this project aligns each subject once, in a fit and per-session writes."""
    value = config.get("fmriprep", {}).get("subject_fit", False)
    if not isinstance(value, bool):
        raise SubjectFitError(f"[fmriprep] subject_fit must be true or false, not {value!r}.")
    return value


def run_level_sessions(config: Config, subject: str) -> list[str]:
    """Sessions of *subject* the project declares cannot join its BOLD reference."""
    declared = config.get("fmriprep", {}).get("run_level_sessions", []) or []
    if not isinstance(declared, list):
        raise SubjectFitError(
            '[fmriprep] run_level_sessions must be a list, such as ["sub-01/ses-01"].'
        )
    out = []
    for entry in declared:
        m = re.fullmatch(r"sub-([A-Za-z0-9]+)/ses-([A-Za-z0-9]+)", str(entry))
        if not m:
            raise SubjectFitError(
                f"[fmriprep] run_level_sessions has {entry!r}; write each as sub-01/ses-01."
            )
        if m.group(1) == subject:
            out.append(m.group(2))
    return sorted(set(out))


def version_conflict(version: str) -> str:
    """Why fMRIPrep *version* cannot do this, or ``""``."""
    m = re.match(r"\s*(\d+)\.(\d+)", str(version))
    if not m or (int(m.group(1)), int(m.group(2))) >= _COREG_LEVEL_SINCE:
        return ""
    return (
        f"[fmriprep] subject_fit needs fMRIPrep 26.0 or later, and this project pins {version}: "
        "earlier releases have no --bold-coreg-level."
    )


def flags_conflict(extra_flags: str) -> str:
    """Why the operator's *extra_flags* cannot run beside the split, or ``""``."""
    found = [
        f
        for f in _OWNED_FLAGS
        if any(t == f or t.startswith(f + "=") for t in shlex.split(extra_flags or ""))
    ]
    if not found:
        return ""
    return (
        f"Refusing to launch fMRIPrep: extra_flags sets {', '.join(found)}. With [fmriprep] "
        "subject_fit on, duckbrain sets the level, the alignment level and the derivatives "
        "itself, and differently for the fit and for each session. Remove them."
    )


# ---- which runs --------------------------------------------------------------


def _prefix(name: str) -> str:
    """A BOLD file's name as fMRIPrep's per-run outputs spell it."""
    stem = re.sub(r"_bold\.nii(\.gz)?$", "", Path(name).name)
    return re.sub(r"_(echo|part)-[A-Za-z0-9]+", "", stem)


def bold_sessions(config: Config, subject: str) -> list[str]:
    """Sessions of *subject* holding BOLD in raw BIDS."""
    from .nordic import get_bold_runs

    root = Path(config["paths"]["bids_dir"])
    sessions = sorted(d.name[4:] for d in (root / f"sub-{subject}").glob("ses-*") if d.is_dir())
    return [s for s in sessions if get_bold_runs(root, subject, s)]


def joined_sessions(config: Config, subject: str) -> list[str]:
    """The BOLD sessions whose runs share the subject's reference."""
    apart = run_level_sessions(config, subject)
    return [s for s in bold_sessions(config, subject) if s not in apart]


def _session_kinds(bids_dir: Path, subject: str, session: str) -> set[tuple[Any, ...]]:
    """What decides whether runs can share a reference, one entry per distinct kind.

    Voxel size and whether a fieldmap corrects the run; for a run without one,
    its phase-encoding direction too. ``fmriprep.utils.bids.is_valid_bold_template``
    is the rule this follows. A run counts as corrected when its ``B0FieldSource``
    names a field some fieldmap of the session declares, or, where none declares
    one, when a fieldmap's ``IntendedFor`` lists it.
    """
    import nibabel as nib

    from .consistency import _b0_values, _read_json
    from .nordic import get_bold_runs

    fmaps = [
        _read_json(f)
        for f in sorted((bids_dir / sub_ses_relpath(subject, session) / "fmap").glob("*.json"))
    ]
    declared = {v for f in fmaps for v in _b0_values(f, "B0FieldIdentifier")}
    intended = {Path(v).name for f in fmaps for v in _b0_values(f, "IntendedFor")}
    kinds: set[tuple[Any, ...]] = set()
    for bold in get_bold_runs(bids_dir, subject, session):
        sidecar = _read_json(bold.with_name(re.sub(r"\.nii(\.gz)?$", ".json", bold.name)))
        corrected = (
            bool(set(_b0_values(sidecar, "B0FieldSource")) & declared)
            if declared
            else bold.name in intended
        )
        zooms = nib.load(bold).header.get_zooms()[:3]  # type: ignore[attr-defined]
        size = tuple(round(float(z) / _ZOOM_TOLERANCE) for z in zooms)
        direction = None if corrected else str(sidecar.get("PhaseEncodingDirection"))
        kinds.add((size, corrected, direction))
    return kinds


def _same_kind(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    """Whether two kinds can share a reference. Sizes compare within the tolerance."""
    return a[1:] == b[1:] and all(abs(x - y) <= 1 for x, y in zip(a[0], b[0], strict=True))


def _describe(kind: tuple[Any, ...]) -> str:
    size = " x ".join(f"{z * _ZOOM_TOLERANCE:.3g}" for z in kind[0])
    return f"{size} mm, " + ("with a fieldmap" if kind[1] else f"no fieldmap (PE {kind[2]})")


def join_conflict(config: Config, subject: str) -> str:
    """Why the declared run-level sessions disagree with the data, or ``""``.

    Both directions are refused: a session that cannot join and is not declared,
    which fMRIPrep would stop on after its queue wait, and a declared one that
    could join, which would be left out of the subject's alignment for no reason
    anyone can see.
    """
    root = Path(config["paths"]["bids_dir"])
    sessions = bold_sessions(config, subject)
    if not sessions:
        return f"sub-{subject} has no session with BOLD runs. [fmriprep] subject_fit needs one."
    apart = run_level_sessions(config, subject)
    unknown = [s for s in apart if s not in sessions]
    if unknown:
        return (
            "[fmriprep] run_level_sessions names "
            + ", ".join(f"sub-{subject}/ses-{s}" for s in unknown)
            + ", which has no BOLD in this dataset. Correct the list."
        )
    kinds = {s: _session_kinds(root, subject, s) for s in sessions}
    joined = [s for s in sessions if s not in apart]
    if not joined:
        return f"[fmriprep] run_level_sessions lists every BOLD session of sub-{subject}."
    # The reference kind is the one most joined sessions hold: what is reported
    # is then the odd session, not everything that differs from it.
    every = [k for s in joined for k in sorted(kinds[s], key=str)]
    ref = max(every, key=lambda k: sum(_same_kind(k, o) for o in every))
    odd = [s for s in joined if not all(_same_kind(k, ref) for k in kinds[s])]
    if odd:
        shown = "; ".join(
            f"ses-{s}: {', '.join(_describe(k) for k in sorted(kinds[s], key=str))}" for s in odd
        )
        return (
            f"{len(odd)} session(s) of sub-{subject} cannot share one BOLD reference with the "
            f"rest ({_describe(ref)}): {shown}. Add them to [fmriprep] run_level_sessions to "
            "align their runs separately, or fix the data."
        )
    could = [s for s in apart if all(_same_kind(k, ref) for k in kinds[s])]
    if could:
        return (
            "[fmriprep] run_level_sessions lists "
            + ", ".join(f"sub-{subject}/ses-{s}" for s in could)
            + f", but its runs match the subject's other sessions ({_describe(ref)}) and can "
            "share their reference. Take it off the list."
        )
    return ""


# ---- the fit on disk ---------------------------------------------------------


def _tree(config: Config) -> Path:
    return Path(config["paths"]["derivatives_dir"]) / "fmriprep"


def reference_files(config: Config, subject: str) -> list[Path]:
    """The subject's BOLD reference and its transform to the anatomy."""
    func = _tree(config) / f"sub-{subject}" / "func"
    return [
        func / f"sub-{subject}_space-subject_boldref.nii.gz",
        func / f"sub-{subject}_from-subject_to-T1w_mode-image_desc-coreg_xfm.txt",
    ]


def _input_bolds(config: Config, subject: str, session: str) -> dict[str, Path]:
    """The images the fit is made from, by output prefix, as they are before unwarping."""
    from .nordic import get_bold_runs

    paths = config["paths"]
    bolds = {_prefix(b.name): b for b in get_bold_runs(paths["bids_dir"], subject, session)}
    if config.get("nordic", {}).get("use_nordic", False):
        root = Path(paths["derivatives_dir"]) / "nordic"
        bolds |= {
            k: b for b in get_bold_runs(root, subject, session) if (k := _prefix(b.name)) in bolds
        }
    return bolds


def fitted_runs(config: Config, subject: str, session: str) -> tuple[dict[str, str], int]:
    """``(problems, runs)`` of one session: what each unusable run lacks, and how many it has.

    A run is usable when both its transforms exist and are newer than its image.
    """
    func = _tree(config) / sub_ses_relpath(subject, session) / "func"
    bolds = _input_bolds(config, subject, session)
    problems = {}
    for prefix, bold in bolds.items():
        xfms = [
            func / f"{prefix}_from-orig_to-run_mode-image_desc-hmc_xfm.txt",
            func / f"{prefix}_from-run_to-subject_mode-image_desc-coreg_xfm.txt",
        ]
        try:
            fitted = min(x.stat().st_mtime for x in xfms)
        except OSError:
            problems[prefix] = "not in the fit"
            continue
        if bold.stat().st_mtime > fitted:
            problems[prefix] = "changed since the fit"
    return problems, len(bolds)


def fit_problems(config: Config, subject: str, session: str) -> str:
    """Why *session* cannot be written from the subject's fit, or ``""``.

    The reference's own record of the runs it was built from is compared with the
    subject's runs, so a session removed from the project, or declared run-level
    after the fit, is reported too: the reference still holds its data.
    """
    missing = [f.name for f in reference_files(config, subject) if not f.is_file()]
    if missing:
        return f"sub-{subject} has no finished fMRIPrep fit (no {', '.join(missing)})"
    problems, _ = fitted_runs(config, subject, session)
    if problems:
        shown = "; ".join(f"{k} ({v})" for k, v in list(problems.items())[:5])
        return f"{len(problems)} run(s) cannot use the subject's fit: {shown}"
    record = reference_files(config, subject)[0]
    try:
        content = json.loads(record.with_name(record.name.replace(".nii.gz", ".json")).read_text())
        built_from = {
            re.sub(r"_space-run_boldref\.nii(\.gz)?$", "", str(s).rsplit("/", 1)[-1])
            for s in content["Sources"]
        }
    except (OSError, ValueError, KeyError, TypeError):
        return f"the record of which runs sub-{subject}'s fit used cannot be read"
    owed = {
        _prefix(b.name)
        for s in joined_sessions(config, subject)
        for b in _input_bolds(config, subject, s).values()
    }
    if extra := sorted(built_from - owed):
        return (
            f"the fit of sub-{subject} includes {len(extra)} run(s) that should not be in it: "
            + ", ".join(extra[:5])
        )
    return ""


def written_before_fit(config: Config, subject: str, session: str) -> bool:
    """Whether *session*'s preprocessed runs are older than the subject's fit.

    The fit also rewrites the anatomy, so this holds for a run-level session too:
    its runs are aligned to an anatomical image that has been replaced.
    """
    try:
        fitted = max(f.stat().st_mtime for f in reference_files(config, subject))
    except OSError:
        return False
    func = _tree(config) / sub_ses_relpath(subject, session) / "func"
    return any(
        f.stat().st_mtime < fitted for f in func.glob(f"sub-{subject}*_desc-preproc_bold.nii.gz")
    )
