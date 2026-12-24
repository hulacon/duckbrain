"""MRIQC orchestration: build its commands, and know the files it writes.

Two output formats are in use. Up to 24.x MRIQC writes one ``<stem>.json`` per
image, holding the IQMs, the BIDS metadata and the provenance together. From
26.0 it writes ``<stem>+iqms.parquet`` with the IQMs (one row, one column per
IQM) and ``<stem>+iqms.json`` with everything else; the plain json is gone. The
IQM names are the same in both. Everything here that reads MRIQC output asks
this module which files those are, so a third format is one edit.

IQM *values* are not comparable across the two: background, noise and diffusion
measures were redefined between 24.x and 26.1. One tree therefore holds one
format, and :func:`output_format_conflict` refuses a launch that would mix them.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .containers import isolation_flags

if TYPE_CHECKING:
    from ..config import Config

#: What an IQM file adds to the image's stem, by format.
IQM_EXTENSIONS: dict[str, str] = {"json": ".json", "parquet": "+iqms.parquet"}

#: Every suffix some MRIQC release rates (FLAIR from 26.1).
IQM_SUFFIXES = ("T1w", "T2w", "bold", "dwi", "FLAIR")

#: First major version that writes parquet.
_PARQUET_SINCE = 26

#: First release whose ``snr_cc_shell<N>`` counts diffusion-weighted shells.
#: Before it, shell 1 was the b0 again and the highest shell was never reported.
_SHELLS_FIXED_IN = (26, 1, 1)


# ---- output format ----------------------------------------------------------


def iqm_file(name: str) -> tuple[str, str] | None:
    """``(image stem, format)`` when *name* is an IQM file, else ``None``.

    ``None`` covers MRIQC's other files too: ``_timeseries.json``, and the
    ``+iqms.json`` sidecar, which ends in ``.json`` but holds no IQMs.
    """
    for fmt, extension in IQM_EXTENSIONS.items():
        if name.endswith(extension):
            stem = name.removesuffix(extension)
            # The sidecar's stem ends "_bold+iqms", which is no suffix here.
            return (stem, fmt) if stem.rsplit("_", 1)[-1] in IQM_SUFFIXES else None
    return None


def iqm_globs(modality: str) -> tuple[str, ...]:
    """Filename patterns of *modality*'s IQM files, one per format."""
    return tuple(f"*_{modality}{extension}" for extension in IQM_EXTENSIONS.values())


def format_written_by(version: str) -> str | None:
    """The format the MRIQC release pinned as *version* writes, or ``None``.

    *version* is a container tag. ``None`` means the tag names no release
    (``latest``, a branch build), so what it writes cannot be told from here.
    """
    m = re.match(r"v?(\d+)\.", version.strip())
    if m is None:
        return None
    return "parquet" if int(m.group(1)) >= _PARQUET_SINCE else "json"


def configured_format(config: Config) -> str | None:
    """The format the configured ``mriqc_version`` writes, or ``None`` if unknowable."""
    return format_written_by(str(config.get("containers", {}).get("mriqc_version", "") or ""))


def read_iqms(path: Path) -> dict[str, Any]:
    """One IQM file's contents as a flat dict, whichever format it is in.

    The IQMs sit beside ``bids_meta`` and ``provenance``, the 24.x json's own
    shape, plus ``_mriqc_version``: the version MRIQC recorded in the file, or
    ``""``. Raises ``OSError`` or ``ValueError`` when the file cannot be read as
    an IQM record. A parquet whose sidecar is missing or unreadable still yields
    its IQMs, with no version.
    """
    if not path.name.endswith(IQM_EXTENSIONS["parquet"]):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an IQM record")
        provenance = data.get("provenance")
        version = provenance.get("version", "") if isinstance(provenance, dict) else ""
        return {**data, "_mriqc_version": str(version or "")}

    import pyarrow.parquet as pq

    rows = pq.read_table(path).to_pylist()
    if len(rows) != 1:
        raise ValueError(f"expected one row of IQMs, found {len(rows)}")
    try:
        sidecar = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sidecar = {}
    if not isinstance(sidecar, dict):
        sidecar = {}
    return {
        **rows[0],
        "bids_meta": sidecar.get("bids_meta", {}),
        "provenance": sidecar.get("provenance", {}),
        "_mriqc_version": str(sidecar.get("mriqc_version", "") or ""),
    }


def shell_one_is_b0(version: str) -> bool:
    """Whether MRIQC *version*'s ``snr_cc_shell1_*`` is the b0 a second time.

    *version* is what MRIQC recorded in the file. An unreadable one counts as
    affected: skipping a real shell 1 costs the session's *highest* diffusion
    SNR, which is never its worst.
    """
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    return m is None or tuple(int(part) for part in m.groups()) < _SHELLS_FIXED_IN


def output_format_conflict(config: Config) -> str:
    """Why running MRIQC now would mix two output formats in one tree.

    Returns the refusal text, or ``""`` when the launch is safe. The analogue
    of ``fmriprep.output_arm_conflict``.

    MRIQC has one output directory here. Run 26.x into a tree 24.x filled and
    both sets of IQMs sit side by side under the same stems: the 24.x jsons are
    never removed, the group tables read only their own format, and the two sets
    of values are not comparable. The other direction mixes the same way.

    Judged by the files in the tree against the format the pinned version
    writes. Not by comparing versions: the pin is a container tag and the tree
    records MRIQC's self-reported version, which need not agree. A pin that
    names no release cannot be judged and is not refused.
    """
    wanted = configured_format(config)
    if wanted is None:
        return ""
    tree = Path(config["paths"]["derivatives_dir"]) / "mriqc"
    found = _file_in_other_format(tree, wanted)
    if found is None:
        return ""
    version = config["containers"]["mriqc_version"]
    had = {"json": "24.x or older", "parquet": "26.x or newer"}
    other = "json" if wanted == "parquet" else "parquet"
    return (
        f"Refusing to launch MRIQC: {tree} holds image quality metrics written by "
        f"MRIQC {had[other]} (e.g. {found.name}), and mriqc_version is {version}, "
        f"which writes *{IQM_EXTENSIONS[wanted]} beside them. The two versions' "
        "values are not comparable, so one tree cannot hold both. Either set "
        "mriqc_version to match the tree on the Pipeline page, or move the existing "
        f"tree aside first (e.g. rename it to {tree.name}_v1) and launch into an "
        f"empty {tree.name}."
    )


def _file_in_other_format(tree: Path, wanted: str) -> Path | None:
    """Any IQM file under *tree* that is not in the *wanted* format."""
    for fmt, extension in IQM_EXTENSIONS.items():
        if fmt == wanted:
            continue
        for path in tree.rglob(f"sub-*{extension}"):
            if iqm_file(path.name) is not None:
                return path
    return None


# ---- commands ---------------------------------------------------------------

#: Where the 26.x images keep the templates MRIQC uses.
_IMAGE_TEMPLATEFLOW = "/home/mriqc/.cache/templateflow"


def templateflow_home(version: str) -> str:
    """The ``TEMPLATEFLOW_HOME`` MRIQC *version*'s image needs, or ``""`` for none.

    Up to 24.x the image sets it to its own copy of the templates. The 26.x
    image leaves it unset, and Apptainer's ``$HOME`` is the host's, so every job
    would look in the submitter's ``~/.cache/templateflow`` and download what is
    missing: jobs started together would write the same files at once, and a
    node with no network would fail. The image still ships every template human
    data needs, so it is pointed back at them (upstream's documented option).
    """
    return _IMAGE_TEMPLATEFLOW if format_written_by(version) == "parquet" else ""


def build_mriqc_command(
    bids_dir: str | Path,
    output_dir: str | Path,
    work_dir: str | Path,
    container_path: str | Path,
    subject: str | None = None,
    session: str | None = None,
    analysis_level: str = "participant",
    nprocs: int = 4,
    mem_gb: int = 16,
    extra_args: list[str] | None = None,
    mriqc_version: str = "",
) -> list[str]:
    """Construct a Singularity run command for MRIQC.

    Parameters
    ----------
    bids_dir : path
        Input BIDS directory.
    output_dir : path
        MRIQC output directory.
    work_dir : path
        Working directory.
    container_path : path
        Path to MRIQC Singularity image.
    subject : str, optional
        Subject label (without "sub-" prefix).
    session : str, optional
        Session label (without "ses-" prefix).
    analysis_level : str
        "participant" or "group".
    nprocs : int
        Number of processors.
    mem_gb : int
        Memory limit in GB.
    extra_args : list[str], optional
        Additional MRIQC arguments.
    mriqc_version : str
        The image's version tag, for :func:`templateflow_home`.

    Returns
    -------
    list[str]
        Command arguments for subprocess.
    """
    bids_dir = Path(bids_dir)
    output_dir = Path(output_dir)
    work_dir = Path(work_dir)
    container_path = Path(container_path)

    # A work dir per unit, sessionless subjects included.
    if subject:
        work_dir = work_dir / (
            f"mriqc_sub-{subject}_ses-{session}" if session else f"mriqc_sub-{subject}"
        )

    binds = [
        f"{bids_dir}:{bids_dir}:ro",
        f"{output_dir}:{output_dir}",
        f"{work_dir}:{work_dir}",
    ]

    cmd = ["singularity", "run", *isolation_flags()]
    if templates := templateflow_home(mriqc_version):
        cmd.extend(["--env", f"TEMPLATEFLOW_HOME={templates}"])
    for b in binds:
        cmd.extend(["-B", b])

    cmd.extend(
        [
            str(container_path),
            str(bids_dir),
            str(output_dir),
            analysis_level,
            "--nprocs",
            str(nprocs),
            # As mriqc.sbatch.j2 does, and for its reason: one multi-threaded
            # node at a time is the only bound on synthstrip's memory.
            "--omp-nthreads",
            str(nprocs),
            "--mem-gb",
            str(mem_gb),
            "-w",
            str(work_dir),
            "--no-sub",
        ]
    )

    if subject:
        cmd.extend(["--participant-label", subject])
    if session:
        cmd.extend(["--session-id", session])

    if extra_args:
        cmd.extend(extra_args)

    return cmd


def run_mriqc(
    dry_run: bool = False,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str] | list[str]:
    """Build and optionally execute the MRIQC command.

    All kwargs are forwarded to build_mriqc_command.
    """
    cmd = build_mriqc_command(**kwargs)
    if dry_run:
        return cmd
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def get_container_path(config: Config) -> Path:
    """Get the path to the MRIQC Singularity image from config."""
    containers_dir = Path(config["paths"]["containers_dir"])
    version = config["containers"]["mriqc_version"]
    for pattern in [
        f"mriqc-{version}.sif",
        f"mriqc-{version}.simg",
        f"mriqc_{version}.sif",
        "mriqc.sif",
        "mriqc.simg",
    ]:
        path = containers_dir / pattern
        if path.exists():
            return path
    return containers_dir / f"mriqc-{version}.sif"
