"""External FreeSurfer recon — a producer stage upstream of fMRIPrep.

Runs the system FreeSurfer's ``recon-all`` (8.x on Talapas) as its own SLURM
stage, so fMRIPrep imports that reconstruction instead of building one with the
FreeSurfer bundled in its container (7.3.2 as of fMRIPrep 25.2). Asked for by
LCNI, whose pipeline already works this way; the design record and the two traps
are ``docs/pipeline-extras.md`` §9.

Three properties of the design, each load-bearing:

* **The recon lands where fMRIPrep already looks.** With the default
  ``--output-layout bids``, fMRIPrep's ``fs_subjects_dir`` defaults to
  ``<derivatives>/fmriprep/sourcedata/freesurfer`` — so a completed recon at
  :func:`subject_import_dir` is found with no ``--fs-subjects-dir`` flag at all.
  The one flag that IS required is ``--fs-no-resume``: without it, fMRIPrep
  judges any recon it dislikes *resumable* and quietly finishes it with its own
  bundled FreeSurfer — a partly-FS7 surface while you believe you got FS8, the
  silently-degrading-option rule verbatim. ``pipeline._build_fmriprep`` refuses
  to submit an external-recon project without a complete, version-matched recon
  in place, and adds the flag itself.

* **recon-all never writes into the shared subjects dir.** That directory is
  the one every concurrent fMRIPrep job installs ``fsaverage`` into — the
  ``#21`` race, closed by seeding (``core/fsaverage.py``); an in-progress recon
  would be a second writer, and recon-all also drops its *own* FreeSurfer-8
  ``fsaverage`` into whatever ``SUBJECTS_DIR`` it runs under, which must not
  displace the seeded FreeSurfer-7 tree fMRIPrep's manifest check expects. So
  the sbatch recons under :func:`staging_subjects_dir` — a dot-prefixed
  directory the surveyor's globs never match — and only a recon that finished
  (``scripts/recon-all.done`` present, exit 0) is renamed into place. Same
  GPFS filesystem, so the rename is atomic: the import dir either holds a
  complete recon or none.

* **Version identity comes from the recon itself, not the directory's
  existence.** fMRIPrep's own recon writes to the *identical* path, so "a
  subject dir exists" cannot distinguish an FS8 recon from a leftover FS7 one.
  The gate is ``scripts/build-stamp.txt`` — written by recon-all, naming the
  exact build — checked against the pinned ``[freesurfer] version`` by both the
  surveyor tracker and the fMRIPrep builder. A mismatched recon is refused with
  the fix stated, never silently imported and never silently deleted.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from .ingestion import nii_glob

if TYPE_CHECKING:
    from ..config import Config


def fs_config(config: Config) -> dict[str, object]:
    """The ``[freesurfer]`` section, or ``{}``."""
    section = config.get("freesurfer", {})
    return section if isinstance(section, dict) else {}


def use_external_fs(config: Config) -> bool:
    """Whether this project runs the external-recon stage feeding fMRIPrep."""
    return bool(fs_config(config).get("use_external", False))


def fs_version(config: Config) -> str:
    """Pinned FreeSurfer version for the external recon, e.g. ``8.2.0``."""
    return str(fs_config(config).get("version", "") or "")


def fs_bin_dir(config: Config) -> Path:
    """``bin/`` of the pinned system FreeSurfer install.

    Talapas installs each FreeSurfer as an Apptainer image fronted by thin bash
    wrappers in ``<install_root>/<version>/bin`` — so ``recon-all`` is a plain
    host command, but a container underneath, and must never be invoked from
    *inside* another container. Resolved from the pin rather than trusting
    whatever ``recon-all`` is first on ``PATH``, which tracks the site default
    and can move under us.
    """
    root = str(fs_config(config).get("install_root", "/packages/freesurfer") or "")
    return Path(root) / fs_version(config) / "bin"


def import_subjects_dir(derivatives_dir: str | Path) -> Path:
    """The shared subjects dir fMRIPrep reads with no flag (its default)."""
    return Path(derivatives_dir) / "fmriprep" / "sourcedata" / "freesurfer"


def subject_import_dir(derivatives_dir: str | Path, subject: str) -> Path:
    """Where sub-*subject*'s completed recon must sit for fMRIPrep to find it."""
    return import_subjects_dir(derivatives_dir) / f"sub-{subject}"


def staging_subjects_dir(derivatives_dir: str | Path, subject: str) -> Path:
    """Per-subject ``SUBJECTS_DIR`` the recon actually runs under.

    Dot-prefixed so no surveyor glob ever matches into it, *per-subject* so two
    concurrent recons never share a staging dir (recon-all copies fsaverage into
    its ``SUBJECTS_DIR``, and a shared staging root would re-create the ``#21``
    copy race one level down). On the same filesystem as the import dir so the
    final rename is atomic.
    """
    return import_subjects_dir(derivatives_dir) / ".recon-staging" / f"sub-{subject}"


def recon_done_file(subject_dir: str | Path) -> Path:
    """recon-all's run marker inside one subject's recon.

    NOT a success marker on its own. FreeSurfer 8's recon-all writes this file
    on **both** exit paths — the success block fills it with a rich record
    (``SUBJECT``/``START_TIME``/``END_TIME``/…), the error path writes the
    single line ``1`` (``bin/recon-all``, the ``echo "1" > $DoneFile`` arm) —
    and the pilot proved it: an OOM-killed run left a stub recon carrying both
    this file and ``recon-all.error``, and the first import gate waved it
    through (fs8_pilot job 46353636/46358868, 2026-08-19). Success is
    :func:`done_marks_success` + no error file + the artifacts, never bare
    existence.
    """
    return Path(subject_dir) / "scripts" / "recon-all.done"


def recon_error_file(subject_dir: str | Path) -> Path:
    """recon-all's error marker. Both markers are ``rm -f``-ed at the start of
    every run (same source, the ``rm -f $DoneFile`` / ``rm -f $ErrorFile``
    pair), so a stale error can never linger past a later successful re-run."""
    return Path(subject_dir) / "scripts" / "recon-all.error"


def done_marks_success(subject_dir: str | Path) -> bool:
    """Whether the done file carries the success-path record.

    The success block always writes an ``END_TIME`` line; the error path
    writes only ``1``. Checked positively for the success format rather than
    negatively against the sentinel, so an unrecognized future format fails
    closed.
    """
    try:
        text = recon_done_file(subject_dir).read_text()
    except OSError:
        return False
    return any(line.startswith("END_TIME") for line in text.splitlines())


#: The recon artifacts fMRIPrep's import actually consumes — the
#: ``--fs-no-resume`` contract makes their presence *our* responsibility
#: ("The user is responsible for ensuring that all necessary files are
#: present"). A marker-only gate is one semantics change away from importing
#: a stub; these cannot be argued with.
_REQUIRED_ARTIFACTS = (
    "surf/lh.white",
    "surf/rh.white",
    "surf/lh.pial",
    "surf/rh.pial",
    "mri/aparc+aseg.mgz",
)


def build_stamp(subject_dir: str | Path) -> str:
    """First line of ``scripts/build-stamp.txt``, or ``""``.

    recon-all writes it into every recon it produces, naming the exact build
    (e.g. ``freesurfer-linux-ubuntu22.04_x86_64-8.2.0-...``) — the one on-disk
    fact that distinguishes an FS8 recon from an FS7 one at the same path.
    """
    try:
        text = (Path(subject_dir) / "scripts" / "build-stamp.txt").read_text()
    except OSError:
        return ""
    return text.strip().splitlines()[0].strip() if text.strip() else ""


def stamp_version(stamp: str) -> str:
    """The ``X.Y.Z`` version embedded in a build stamp, or ``""``."""
    m = re.search(r"-v?(\d+\.\d+\.\d+(?:[^-\s]*)?)", stamp)
    return m.group(1) if m else ""


def recon_complete(config: Config, subject_dir: str | Path) -> bool:
    """Whether *subject_dir* holds a finished recon from the pinned FreeSurfer.

    Four requirements, each carrying real weight:

    * the done file in its **success format** (:func:`done_marks_success`) —
      bare existence also matches every failed FS8 run;
    * **no** ``recon-all.error`` — written by the failure path, cleared at the
      start of every run, so it is exactly "the last run failed";
    * the build stamp matching the exact ``[freesurfer] version`` pin —
      ``recon-all.done`` alone also matches fMRIPrep's own FS7 recon at the
      identical path, and after a pin bump an existing recon deliberately
      stops grading complete (same posture as the fMRIPrep drift check; the
      launch-gate message states the two ways out);
    * the surfaces and segmentation fMRIPrep's import consumes
      (``_REQUIRED_ARTIFACTS``) — the ``--fs-no-resume`` contract puts their
      presence on us, and no marker semantics can fake them;
    * the recon was built the way the config asks: the same ``seg_prior`` and
      ``t1w_dir`` (:func:`recon_inputs_mismatch`). A SynthSeg recon of the raw
      T1ws is a complete FS 8.2.0 recon by every test above, and would be
      imported without a word into a project that asked for FastSurfer on
      denoised T1ws.
    """
    subject_dir = Path(subject_dir)
    if not done_marks_success(subject_dir):
        return False
    if recon_error_file(subject_dir).exists():
        return False
    want = fs_version(config)
    # No pin is no answer. With none, a missing stamp also read as "", the two
    # compared equal, and a recon of unknown version graded complete.
    if not want or stamp_version(build_stamp(subject_dir)) != want:
        return False
    if recon_inputs_mismatch(config, subject_dir):
        return False
    return all((subject_dir / rel).is_file() for rel in _REQUIRED_ARTIFACTS)


def container_visible(path: str | Path) -> str:
    """*path* respelled so it resolves inside Talapas's Apptainer containers.

    ``recon-all`` here is a bash wrapper that ``apptainer exec``s into the
    FreeSurfer image, and every path handed to it crosses that boundary with
    only the site's default binds (``/projects``, ``/tmp``, ``/scratch``,
    ``$HOME``) — no explicit ``-B`` saves it, unlike duckbrain's own templates.
    On Talapas ``/projects`` is a symlink to ``/gpfs/projects``: the short form
    resolves on the host *and* inside any container, the ``/gpfs/`` form only on
    the host (verified 2026-07-24, ``docs/pipeline-extras.md`` §9 Trap 2). So
    the recon sbatch spells every path through this — a no-op for paths already
    on a bound root.
    """
    text = str(path)
    prefix = "/gpfs/projects/"
    return "/projects/" + text[len(prefix) :] if text.startswith(prefix) else text


def t1w_inputs(bids_dir: str | Path, subject: str) -> list[Path]:
    """All of sub-*subject*'s T1w images, across sessions, sorted.

    Subject-wide on purpose: the stage matches fMRIPrep 25's default
    *subject-level* anatomical reference, which merges every session's T1w into
    one anatomical. *bids_dir* is the raw tree, or a derivative tree of the same
    layout (``[freesurfer] t1w_dir``, :func:`derived_t1ws`). ``use_nordic`` never
    redirects this: NORDIC denoises func only. A ``sessionwise`` variant is a
    re-preprocessing-campaign design question, not a latent option here.
    """
    return nii_glob(bids_dir, f"sub-{subject}/**/anat/sub-{subject}*_T1w")


def t2w_inputs(bids_dir: str | Path, subject: str) -> list[Path]:
    """All of sub-*subject*'s T2w images, across sessions, sorted."""
    return nii_glob(bids_dir, f"sub-{subject}/**/anat/sub-{subject}*_T2w")


# ---- How the recon was built: segmentation prior and T1w source ---------------
#
# Two settings change what recon-all builds its surfaces on without changing a
# single file name, so neither can be judged from the recon's shape:
#
# * ``seg_prior`` — the volumetric segmentation recon-all's autorecon2/3 start
#   from. FreeSurfer 8 in its default v8 mode runs SynthSeg inside autorecon1
#   and links ``mri/aseg.auto_noCCseg.mgz`` to its output (``synthseg``). With
#   ``fastsurfer`` the recon runs in two calls: autorecon1, then FastSurfer's
#   ``--seg_only`` segmentation of recon-all's own ``orig.mgz`` replaces that
#   file, then autorecon2 + autorecon3. In v8 mode autorecon2 skips
#   ``mri_ca_label``, so the replacement survives (read in FS 8.2's recon-all,
#   2026-11-10; under ``-no-v8`` autorecon2 would overwrite it). Validated on
#   60 pilot recons, where the resumed call ran no labeller and the final file
#   was FastSurfer's byte for byte; the sbatch checks both on every run.
# * ``t1w_dir`` — a derivative tree (a denoised copy, say) whose T1ws recon-all
#   reads instead of the raw BIDS ones. Each selected raw T1w must have exactly
#   one counterpart there, matched on its name with any ``desc-`` entity
#   removed; a missing one is refused, never skipped, because recon-all
#   averages whatever it is given and a recon of three scans out of four looks
#   like any other.
#
# The recon records both in RECON_INPUTS_FILE, and recon_complete requires them
# to match the config. A recon with no record predates the file and was built
# the default way (SynthSeg, raw T1ws), which is what it is taken to be.

SEG_PRIORS = ("synthseg", "fastsurfer")

#: Written by the recon sbatch into every recon it builds. ``key=value`` lines,
#: so the sbatch's own gate can read it with grep.
RECON_INPUTS_FILE = "scripts/duckbrain-recon.txt"

_DEFAULT_INPUTS = {"seg_prior": "synthseg", "t1w_dir": ""}


class T1wSourceError(ValueError):
    """``[freesurfer] t1w_dir`` cannot supply the T1ws the recon needs."""


def seg_prior(config: Config) -> str:
    """``[freesurfer] seg_prior`` as configured (``synthseg`` when unset).

    Returned as written, not validated: an unknown value then matches no
    recon's record, so a recon reads incomplete rather than crashing the board.
    The launch refuses it with the choices named (``pipeline._build_freesurfer``).
    """
    return str(fs_config(config).get("seg_prior", "") or "synthseg").strip()


def fastsurfer_version(config: Config) -> str:
    """Pinned FastSurfer release for ``seg_prior = "fastsurfer"``, e.g. ``2.6.0``."""
    return str(fs_config(config).get("fastsurfer_version", "") or "").strip()


def fastsurfer_container(config: Config) -> Path:
    """The FastSurfer image under ``[paths] containers_dir`` for the pinned version.

    The CPU build first: recon jobs run on CPU partitions, and the GPU image is
    several GB larger for nothing there. Returns the first spelling that exists,
    else the CPU spelling (so the refusal names a path).
    """
    root = Path(str(config.get("paths", {}).get("containers_dir", "") or ""))
    v = fastsurfer_version(config)
    names = (
        f"fastsurfer-cpu-v{v}.sif",
        f"fastsurfer-v{v}.sif",
        f"fastsurfer-{v}.sif",
        f"fastsurfer_{v}.sif",
    )
    for name in names:
        if (root / name).exists():
            return root / name
    return root / names[0]


def t1w_source_dir(config: Config) -> Path | None:
    """The tree recon-all's T1ws come from, or ``None`` for the raw BIDS ones.

    YADO's, if the project runs it; else ``[freesurfer] t1w_dir``.

    A relative value is taken under ``[paths] derivatives_dir`` (``"denoised"`` is
    ``<derivatives>/denoised``), so the setting moves with the project.
    """
    from .yado import FOLDER, use_yado

    raw = FOLDER if use_yado(config) else str(fs_config(config).get("t1w_dir", "") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = Path(str(config.get("paths", {}).get("derivatives_dir", ""))) / p
    return p


_DESC = re.compile(r"_desc-[A-Za-z0-9]+")


def _t1w_key(path: Path) -> str:
    """The name that pairs a derived T1w with its raw one: no extension, no ``desc-``."""
    name = path.name.removesuffix(".gz").removesuffix(".nii")
    return _DESC.sub("", name)


def derived_t1ws(raw: list[Path], source_dir: str | Path, subject: str) -> list[Path]:
    """The counterpart in *source_dir* of each raw T1w in *raw*, in the same order.

    Raises :class:`T1wSourceError` when a raw T1w has no counterpart, or more
    than one. Derived T1ws with no raw counterpart are not used and not an
    error: the selection (``[anat] t1w_rec``) may have left their raw out.
    """
    by_key: dict[str, list[Path]] = {}
    for p in t1w_inputs(source_dir, subject):
        by_key.setdefault(_t1w_key(p), []).append(p)
    missing = [r.name for r in raw if _t1w_key(r) not in by_key]
    doubled = [k for k in (_t1w_key(r) for r in raw) if len(by_key.get(k, ())) > 1]
    if missing:
        raise T1wSourceError(
            f"[freesurfer] t1w_dir is {source_dir}, but it has no counterpart for "
            f"{', '.join(missing)}. Produce the missing image(s) there first, or clear "
            "t1w_dir to recon from the raw T1ws. A recon of fewer scans than the "
            "subject has would not say so."
        )
    if doubled:
        names = "; ".join(" and ".join(p.name for p in by_key[k]) for k in doubled)
        raise T1wSourceError(
            f"[freesurfer] t1w_dir {source_dir} holds more than one image for one raw "
            f"T1w ({names}). Leave one per raw T1w."
        )
    return [by_key[_t1w_key(r)][0] for r in raw]


def t1w_source_gaps(config: Config) -> dict[str, str]:
    """``{subject: why its surfaces cannot be built from t1w_dir yet, or ""}``.

    Every subject with a T1w in the dataset; empty when ``t1w_dir`` is not set. The
    selection and the pairing are the launch's own, so this cannot call a subject
    ready that a launch then refuses for its images.
    """
    from .anat import AnatSelectionError, select_t1ws

    source = t1w_source_dir(config)
    if source is None:
        return {}
    bids = Path(str(config["paths"]["bids_dir"]))
    out: dict[str, str] = {}
    for folder in sorted(bids.glob("sub-*/")):
        subject = folder.name.removeprefix("sub-")
        if not (raw := t1w_inputs(bids, subject)):
            continue
        try:
            derived_t1ws(select_t1ws(config, raw, subject), source, subject)
            out[subject] = ""
        except (T1wSourceError, AnatSelectionError) as exc:
            out[subject] = str(exc)
    return out


def expected_recon_inputs(config: Config) -> dict[str, str]:
    """What the config asks a recon to have been built from, as the record spells it."""
    src = t1w_source_dir(config)
    return {
        "seg_prior": seg_prior(config),
        "t1w_dir": container_visible(src) if src is not None else "",
    }


def recon_inputs(subject_dir: str | Path) -> dict[str, str]:
    """The recon's own record of how it was built; the defaults when it has none."""
    try:
        text = (Path(subject_dir) / RECON_INPUTS_FILE).read_text()
    except OSError:
        return dict(_DEFAULT_INPUTS)
    got: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in _DEFAULT_INPUTS and key.strip() not in got:
            got[key.strip()] = value.strip()
    return {**_DEFAULT_INPUTS, **got}


def recon_inputs_mismatch(config: Config, subject_dir: str | Path) -> str:
    """Why the recon at *subject_dir* was built differently from the config, or ``""``."""
    want, got = expected_recon_inputs(config), recon_inputs(subject_dir)
    diffs = [
        f"{k} {got[k] or '(raw BIDS)'!s} where the config asks for {want[k] or '(raw BIDS)'!s}"
        if k == "t1w_dir"
        else f"{k} {got[k]!r} where the config asks for {want[k]!r}"
        for k in _DEFAULT_INPUTS
        if got[k] != want[k]
    ]
    return "; ".join(diffs)
