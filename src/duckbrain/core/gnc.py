"""Gradient-nonlinearity correction (GNC) — the stage between conversion and fMRIPrep.

MRI gradients are not linear away from isocentre, so a scanner that saves its
EPIs without correcting for it (``NonlinearGradientCorrection: false`` in the
sidecar) saves them warped. fMRIPrep has no step for this. Run as a separate
resampling before fMRIPrep it would interpolate the BOLD twice; the HCP
pipelines instead fold the warp into their one resampling, and so does this:

1. The ``gnc`` stage unwarps every EPI of a session (BOLD, SBRef, fieldmaps) and
   keeps, for each BOLD run, the warp and its Jacobian on the run's own grid.
   The field is fixed to the scanner, so one warp serves every volume.
2. fMRIPrep is given the *unwarped* images, so motion, distortion and alignment
   are estimated on true geometry.
3. For the output, the patched fMRIPrep (``patches/fmriprep/``) reads the series
   from *before* unwarping and applies the warp inside its one interpolation.

Where things live:

- ``<derivatives>/gnc/<unit>/``: warps, Jacobians, one record per image, and the
  map fMRIPrep's patch reads. Small, and needed to re-run fMRIPrep.
- ``<unwarped_dir>/gnc-<source>/bids_format/``: the unwarped images, staged as
  the BIDS tree fMRIPrep reads. Large and rebuildable, so it belongs on scratch.
  ``<source>`` is ``raw`` or ``nordic``, the BOLD it was made from; the directory
  name is what fMRIPrep records as its input, so it has to say which.

**The record is the completion marker.** It is written last, and it names the
image the unwarped copy was made from by size and mtime, and the coefficient file
by hash. A NORDIC re-run, a re-conversion or a different coefficient file makes
the unit stale instead of leaving fMRIPrep to mix geometries.

The coefficient file is the vendor's and is not ours to pass on. It is read from
the configured path and never copied; records hold its hash only.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from .nordic import (
    _TMP_PREFIX,
    _is_stale,
    _Item,
    _materialize,
    _prune,
    anat_dirs_for_subject,
    get_bold_runs,
    nordic_output_dir,
)

if TYPE_CHECKING:
    from ..config import Config

#: Where each pinned image keeps its Python packages. A bind-mounted patch must
#: land exactly on the file it replaces, so this is read out of the image once
#: per version and pinned, never derived. See ``patches/fmriprep/README.md``.
FMRIPREP_SITE_PACKAGES = {
    "26.0.0": "/app/.pixi/envs/fmriprep/lib/python3.15/site-packages",
}

#: The files the patch mounts, per pinned version, relative to site-packages.
FMRIPREP_PATCH_FILES = {
    "26.0.0": (
        "nipost/resampling.py",
        "fmriprep/interfaces/resampling.py",
        "fmriprep/workflows/bold/apply.py",
        "fmriprep/workflows/bold/base.py",
        "fmriprep/workflows/bold/fit.py",
    ),
}

#: Environment variable the patched fMRIPrep reads the map from.
MAP_ENV = "FMRIPREP_GNC_MAP"

#: How an image compares with its record. ``PURGED``: the warp and record are
#: good and only the unwarped copy on scratch is gone.
CURRENT, STALE, PURGED, MISSING = "current", "stale", "purged", "missing"


class GncError(ValueError):
    """A ``[gnc]`` setting or input that cannot be used. Raised, never degraded."""


@dataclass(frozen=True)
class GncImage:
    """One EPI to unwarp. Strings, so a plan file round-trips through JSON."""

    key: str  #: path in the BIDS tree, as fMRIPrep's patch keys its map
    source: str  #: the image to unwarp
    sidecar: str  #: the raw sidecar describing it
    unwarped: str
    record: str
    warp_prefix: str  #: ``""`` for images whose warp nothing downstream needs


# ---- configuration ----------------------------------------------------------


def use_gnc(config: Config) -> bool:
    """Whether this project corrects gradient nonlinearity before fMRIPrep."""
    value = config.get("gnc", {}).get("use_gnc", False)
    if not isinstance(value, bool):
        raise GncError(f"[gnc] use_gnc must be true or false, not {value!r}.")
    return value


def _use_nordic(config: Config) -> bool:
    return bool(config.get("nordic", {}).get("use_nordic", False))


def gnc_dir(config: Config) -> Path:
    """``<derivatives>/gnc``: warps, records and maps."""
    return Path(config["paths"]["derivatives_dir"]) / "gnc"


def gnc_bids_input_dir(config: Config) -> Path:
    """The BIDS tree of unwarped images fMRIPrep reads."""
    root = str(config.get("gnc", {}).get("unwarped_dir") or "").strip()
    if not root:
        raise GncError(
            "[gnc] unwarped_dir is not set. It holds the unwarped images fMRIPrep reads: "
            "large, rebuildable, and read by jobs on other nodes, so it must be on a "
            "shared filesystem, and scratch is the place for it."
        )
    if not os.path.isabs(root):
        raise GncError(f"[gnc] unwarped_dir must be an absolute path, not {root!r}.")
    return Path(root) / f"gnc-{'nordic' if _use_nordic(config) else 'raw'}" / "bids_format"


def coefficient_file(config: Config) -> Path:
    """The vendor's gradient coefficient file, or :class:`GncError`."""
    value = str(config.get("gnc", {}).get("coefficients") or "").strip()
    if not value:
        raise GncError(
            "[gnc] coefficients is not set. Point it at the scanner's gradient coefficient "
            "file (Siemens: coeff.grad). It comes from the vendor: ask your MR physicist, "
            "and keep it out of repositories and shared datasets."
        )
    path = Path(value)
    if not path.is_file():
        raise GncError(f"[gnc] coefficients: no file at {path}.")
    return path


def gradunwarp_path(config: Config) -> Path:
    """``gradient_unwarp.py`` in the environment that holds gradunwarp."""
    value = str(config.get("gnc", {}).get("gradunwarp") or "").strip()
    if not value:
        raise GncError(
            "[gnc] gradunwarp is not set. Point it at gradient_unwarp.py in an environment "
            "built from gradunwarp's master branch (the PyPI 1.2.3 release has its "
            "grid off by one, and the job refuses it)."
        )
    path = Path(value)
    if not os.access(path, os.X_OK):
        raise GncError(f"[gnc] gradunwarp: nothing executable at {path}.")
    return path


def gradunwarp_version(script: str | Path) -> str:
    """Which gradunwarp *script* runs: ``Owner/Repo@sha`` where pip recorded it.

    The version number cannot say: the release with the grid error and the fixed
    master branch both call themselves 1.2.3.
    """
    from .toolbox import source_ref

    for info in sorted(
        Path(script).parents[1].glob("lib/python*/site-packages/gradunwarp-*.dist-info")
    ):
        version = info.name.removeprefix("gradunwarp-").removesuffix(".dist-info")
        try:
            origin = json.loads((info / "direct_url.json").read_text())
        except (OSError, ValueError):
            return version
        url = str(origin.get("url", ""))
        commit = str(origin.get("vcs_info", {}).get("commit_id", ""))
        if not commit and url.startswith("file:"):
            return source_ref(unquote(urlparse(url).path)) or version
        return f"{url}@{commit[:7]}" if commit else version
    return ""


@lru_cache(maxsize=8)
def _sha256(path: str, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def file_sha256(path: str | Path) -> str:
    """SHA-256 of a small file, cached on its stat."""
    st = os.stat(path)
    return _sha256(str(path), st.st_mtime_ns, st.st_size)


# ---- what there is to unwarp ------------------------------------------------


def _stem(name: str) -> str:
    return name.removesuffix(".gz").removesuffix(".nii")


def gnc_images(config: Config, subject: str, session: str = "") -> list[GncImage]:
    """Every EPI of one unit: BOLD runs first, then SBRefs and fieldmaps.

    BOLD is taken from NORDIC's output when the project uses it: the correction
    interpolates, and thermal-noise denoising has to come before that. SBRefs and
    fieldmaps are always raw. Outputs are ``.nii.gz`` whatever the source spelling.
    """
    from .ingestion import nii_glob, sub_ses_relpath

    bids_dir = Path(config["paths"]["bids_dir"])
    ss = sub_ses_relpath(subject, session)
    tree = gnc_bids_input_dir(config)
    out = gnc_dir(config) / ss

    def entry(raw: Path, source: Path, datatype: str, *, warp: bool) -> GncImage:
        stem = _stem(raw.name)
        rel = Path(ss) / datatype / f"{stem}.nii.gz"
        return GncImage(
            key=rel.as_posix(),
            source=str(source),
            sidecar=str(raw.with_name(f"{stem}.json")),
            unwarped=str(tree / rel),
            record=str(out / datatype / f"{stem}_gnc.json"),
            warp_prefix=str(out / datatype / stem) if warp else "",
        )

    images = []
    denoised = nordic_output_dir(config["paths"]["derivatives_dir"], subject, session)
    for bold in get_bold_runs(bids_dir, subject, session):
        source = denoised / f"{_stem(bold.name)}.nii.gz" if _use_nordic(config) else bold
        images.append(entry(bold, source, "func", warp=True))
    for datatype, pattern in (("func", "*_sbref"), ("fmap", "*")):
        folder = bids_dir / ss / datatype
        if folder.is_dir():
            images += [entry(p, p, datatype, warp=False) for p in nii_glob(folder, pattern)]
    return images


def check_images(images: list[GncImage]) -> None:
    """Refuse a unit this correction would get wrong. Raises :class:`GncError`.

    The sidecar has to *say* ``false``. An image the scanner already corrected
    would be unwarped a second time, and one that does not say cannot be told
    apart from it.
    """
    for img in images:
        name = Path(img.key).name
        if "_echo-" in name or "_part-" in name:
            raise GncError(
                f"{name}: the gradient correction handles single-echo magnitude images only."
            )
        if img.key.split("/")[-2] == "fmap" and not name.endswith("_epi.nii.gz"):
            raise GncError(
                f"{name}: the gradient correction handles EPI (_epi) fieldmaps only. A phase "
                "fieldmap cannot be resampled this way."
            )
        if not Path(img.source).is_file():
            raise GncError(
                f"No image to correct at {img.source}."
                + (
                    " Run the NORDIC stage for it first."
                    if Path(img.source).parent != Path(img.sidecar).parent
                    else ""
                )
            )
        try:
            flag = json.loads(Path(img.sidecar).read_text()).get("NonlinearGradientCorrection")
        except (OSError, ValueError, AttributeError) as exc:
            raise GncError(f"{name}: cannot read its sidecar {img.sidecar} ({exc}).") from exc
        if flag is not False:
            raise GncError(
                f"{name}: its sidecar must say NonlinearGradientCorrection: false, and says "
                f"{'nothing' if flag is None else json.dumps(flag)}. An image the scanner "
                "already corrected would be unwarped twice."
            )


def warp_files(img: GncImage) -> tuple[Path, Path]:
    """The ``_warp`` and ``_jacobian`` images of a BOLD run."""
    return Path(f"{img.warp_prefix}_warp.nii.gz"), Path(f"{img.warp_prefix}_jacobian.nii.gz")


def source_stamp(source: str | Path) -> dict[str, Any]:
    """What identifies the exact file an unwarped image was made from."""
    st = os.stat(source)
    return {"Source": str(source), "SourceSize": st.st_size, "SourceMtimeNs": st.st_mtime_ns}


def image_state(img: GncImage, coefficients_sha256: str = "") -> str:
    """:data:`CURRENT`, :data:`STALE`, :data:`PURGED` or :data:`MISSING`.

    *coefficients_sha256* empty skips that comparison, for a caller that must
    grade a project whose coefficient file is not readable from here.
    """
    try:
        record = json.loads(Path(img.record).read_text())
        stamp = source_stamp(img.source)
    except (OSError, ValueError):
        return MISSING
    if not isinstance(record, dict) or any(record.get(k) != v for k, v in stamp.items()):
        return STALE
    if coefficients_sha256 and record.get("CoefficientsSHA256") != coefficients_sha256:
        return STALE
    if img.warp_prefix and not all(p.is_file() for p in warp_files(img)):
        return MISSING
    try:
        size = os.stat(img.unwarped).st_size
    except OSError:
        return PURGED
    return CURRENT if size == record.get("UnwarpedSize") else STALE


def plan_tasks(images: list[GncImage]) -> list[list[GncImage]]:
    """Array tasks: one per BOLD run, then one for all the short images."""
    runs = [[i] for i in images if i.warp_prefix]
    short = [i for i in images if not i.warp_prefix]
    return runs + ([short] if short else [])


def write_plan(path: str | Path, tasks: list[list[GncImage]], **settings: str) -> Path:
    """Write the array job's work list, read by :mod:`duckbrain.core.gnc_job`."""
    plan = {**settings, "tasks": [[asdict(i) for i in t] for t in tasks]}
    return write_text_atomic(path, json.dumps(plan, indent=2))


def write_text_atomic(path: str | Path, text: str) -> Path:
    """Write *text* so that a concurrent reader sees the old file or the new one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{_TMP_PREFIX}{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    tmp.write_text(text)
    os.replace(tmp, path)
    return path


# ---- fMRIPrep's side --------------------------------------------------------


def _patches_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "patches" / "fmriprep").is_dir():
            return parent / "patches" / "fmriprep"
    raise GncError(
        "This duckbrain install has no patches/fmriprep/ directory. Run duckbrain from a "
        "git checkout to use [gnc] use_gnc."
    )


def patch_binds(config: Config) -> list[str]:
    """Bind specs mounting the patched files over the image's.

    A patch is a copy of files from one release, so any other version is
    **refused**: mounted into another release it would swap five of its modules
    for older ones, and left out it would drop the correction, both silently.
    """
    version = str(config.get("containers", {}).get("fmriprep_version", ""))
    site = FMRIPREP_SITE_PACKAGES.get(version)
    if site is None:
        raise GncError(
            f"[gnc] use_gnc is on, but duckbrain has no gradient-correction patch for "
            f"fMRIPrep {version!r} (it has: {', '.join(FMRIPREP_SITE_PACKAGES)}). Pin one of "
            "those in [containers] fmriprep_version, or port the patch "
            "(patches/fmriprep/README.md)."
        )
    root = _patches_dir() / version
    files = FMRIPREP_PATCH_FILES[version]
    missing = [f for f in (*files, "SHA256SUMS") if not (root / f).is_file()]
    if missing:
        raise GncError(f"{root} is incomplete: no {', '.join(missing)}.")
    return [f"{root / f}:{site}/{f}:ro" for f in files]


def patch_checksums(config: Config) -> Path:
    """Checksums of the unpatched files in the image, which the job verifies first."""
    return _patches_dir() / str(config["containers"]["fmriprep_version"]) / "SHA256SUMS"


def map_path(config: Config, subject: str, session: str = "") -> Path:
    """The map one fMRIPrep job reads. One per launch unit, so jobs never share it."""
    from .ingestion import sub_ses_relpath

    tag = f"sub-{subject}" + (f"_ses-{session}" if session else "")
    return gnc_dir(config) / sub_ses_relpath(subject, session) / f"{tag}_gncmap.json"


def require_current(config: Config, subject: str, sessions: list[str]) -> list[GncImage]:
    """Every image of *sessions*, all current, or :class:`GncError` naming what is not."""
    sha = file_sha256(coefficient_file(config))
    images: list[GncImage] = []
    for session in sessions:
        images += gnc_images(config, subject, session)
    check_images(images)
    bad = [(Path(i.key).name, s) for i in images if (s := image_state(i, sha)) != CURRENT]
    if bad:
        why = {
            MISSING: "not corrected yet",
            STALE: "corrected from an older image or another coefficient file",
            PURGED: "unwarped copy no longer on scratch",
        }
        shown = "; ".join(f"{name} ({why[state]})" for name, state in bad[:5])
        raise GncError(
            f"{len(bad)} of {len(images)} image(s) of sub-{subject} are not ready for "
            f"fMRIPrep: {shown}{'; …' if len(bad) > 5 else ''}. Run the gradient "
            "correction stage for them first."
        )
    return images


def build_fmriprep_input(config: Config, subject: str, session: str = "") -> tuple[Path, Path]:
    """Stage the unit's BIDS input around its unwarped images, and write its map.

    Returns ``(bids_dir, map_path)``. The images are already in place; this adds
    what describes them: sidecars saying ``NonlinearGradientCorrection: true``,
    events, the subject's anatomy from every session, and the dataset's root
    files. Physio recordings are left out, since fMRIPrep reads none. Convergent
    like ``nordic.build_nordic_bids_input``, and pruned over the same scopes.
    """
    from .ingestion import sub_ses_relpath

    images = require_current(config, subject, [session])
    bids_dir = Path(config["paths"]["bids_dir"])
    tree = gnc_bids_input_dir(config)
    ss = sub_ses_relpath(subject, session)

    desired = {Path(i.unwarped) for i in images}
    for img in images:
        content = json.loads(Path(img.sidecar).read_text())
        content["NonlinearGradientCorrection"] = True
        dest = Path(_stem(img.unwarped) + ".json")
        text = json.dumps(content, indent=2)
        if not dest.is_file() or dest.read_text() != text:
            write_text_atomic(dest, text)
        desired.add(dest)

    items = []
    for datatype in ("func", "fmap"):
        folder = bids_dir / ss / datatype
        for f in sorted(folder.iterdir()) if folder.is_dir() else []:
            dest = tree / ss / datatype / f.name
            skip = f.name.endswith((".nii", ".nii.gz")) or "_physio." in f.name
            if f.is_file() and not skip and dest not in desired:
                items.append(_Item(dest, f, link=False))
    anat_dirs = []
    for raw_anat in anat_dirs_for_subject(bids_dir, subject):
        out_anat = tree / raw_anat.relative_to(bids_dir)
        anat_dirs.append(out_anat)
        items += [
            _Item(out_anat / f.name, f, link=f.name.endswith((".nii.gz", ".nii")))
            for f in sorted(raw_anat.iterdir())
            if f.is_file()
        ]
    roots = ["dataset_description.json", "participants.tsv", "participants.json", ".bidsignore"]
    items += [_Item(tree / n, bids_dir / n, link=False) for n in roots if (bids_dir / n).exists()]
    for item in items:
        if _is_stale(item):
            _materialize(item)

    staged = tree / f"sub-{subject}"
    owned = [tree / ss / "func", tree / ss / "fmap", *anat_dirs]
    owned += [staged / "anat", *staged.glob("ses-*/anat")]
    _prune(owned, desired | {i.dest for i in items})

    entries = {}
    for img in images:
        if img.warp_prefix:
            warp, jacobian = warp_files(img)
            entries[img.key] = {"source": img.source, "warp": str(warp), "jacobian": str(jacobian)}
    return tree, write_text_atomic(
        map_path(config, subject, session), json.dumps(entries, indent=2)
    )
