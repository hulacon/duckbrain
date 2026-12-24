"""Provenance consistency checker — flag self-contradictory pipeline state.

Phase B of the provenance work (TODO ★). Phase A made every run self-describing
(the durable submission log records tool/version/container/input-variant) and put
duckbrain-produced derivatives in the same on-disk ``dataset_description.json``
``GeneratedBy`` format that fMRIPrep/MRIQC write themselves. This module reads
that provenance back and flags where it disagrees with itself or with config.

**Source-of-truth ordering (design decision, 2026-07-16).** On-disk provenance is
*authoritative*; the submission log is an *overlay*. On-disk describes any
derivative regardless of who produced it — so an externally-run fMRIPrep folds in
as a first-class citizen and is never flagged merely for lacking a log row. The
log adds only what on-disk structurally cannot: ``dataset_description.json`` is a
single dataset-level file overwritten by whichever run finished last, so it can't
represent *mixed* provenance across subjects in one derivative dir. That is the
one thing the log-overlay checks catch.

**The log is job tracking, the files are the record (2026-07-16).** The two track
related but distinct things: the log records *submissions* — including in-flight,
cancelled, and since-deleted runs — while the filesystem records what was actually
produced. For provenance the files arbitrate, so every log-overlay check reads the
log through ``_latest_per_unit``, which drops rows with no output on disk.

**Which source serves which stage.** It follows from what duckbrain authors:

* derivatives duckbrain **produces** (NORDIC) → provenance lives *in the data*
  (per-file sidecars, then the dataset-level stamp). The sidecars are the only
  source correct at NORDIC's real granularity: the sbatch skips already-denoised
  runs, so one subject's files can legitimately differ (a partial array failure
  re-launched after a toolbox bump leaves survivors on the old toolbox), and the
  log's one-row-per-subject view would misreport all of them.
* derivatives **tools** produce (fMRIPrep/MRIQC) → the submission log, because
  they author their own outputs and overwrite their own ``dataset_description``,
  leaving duckbrain no channel inside the data that covers each run. What a
  whole folder has in common is recorded there (:mod:`.recipe`), because every
  launch into it is held to that.

The checks, and which source each rests on:

* **Config vs provenance** (on-disk) — ``use_nordic`` on but fMRIPrep's
  ``DatasetLinks.raw`` isn't the NORDIC tree, or vice-versa.
* **Container drift** (on-disk, log fallback) — config resolves a different
  container than the one that produced the derivative (pin bumped, no re-run).
  Compares container *identity*, never version strings — a pinned ``*_version``
  is a container tag, while ``GeneratedBy.Version`` is the tool's self-reported
  version, and the two legitimately differ.
* **MRIQC format** (on-disk) — the MRIQC tree holds metrics in a format the
  configured version does not write (json up to 24.x, parquet from 26.0), so a
  run now would mix two versions' values in one tree.
* **Recipe** (on-disk) — the results folder was made with other settings than
  the project's, so a launch into it is refused; and recons from more than one
  FreeSurfer under one fMRIPrep tree. :mod:`.recipe` has the rule.
* **Toolbox drift** (on-disk, log fallback) — NORDIC's equivalent, against the
  git checkout it runs from rather than an image. Here comparing versions *is*
  sound: both sides are ``git describe`` of the same repo.
* **MATLAB drift** (on-disk, log fallback) — NORDIC's *second* axis. A container
  stage has one (the image is both runtime and code); NORDIC's runtime (MATLAB)
  and code (the toolbox) move independently, so the runtime needs its own check.
* **duckbrain drift** (on-disk) — duckbrain's own release line moved. Held to a
  *lower* standard than the above, deliberately: a tool's version **is** the
  computation, whereas duckbrain's is the recipe-writer. Raised at ``note``
  severity, only for the stages where duckbrain authors the recipe, and only on a
  release-line change so rapid development stays quiet.
* **Mixed input variant / version / runtime** (log overlay) — some subjects
  launched raw, some NORDIC (or under different tool versions or runtimes) into
  the same derivative.
* **Staleness** (mtime) — a derivative older than an input it derives from
  (e.g. NORDIC re-run after fMRIPrep) → "stale, re-run".
* **Presence** (matrix) — fMRIPrep present but NORDIC missing in a NORDIC project.
* **Tool crash record** (the tool's own testimony) — fMRIPrep/MRIQC left a nipype
  ``crash-*.txt`` inside the derivative, contradicting an exit code that said the
  run succeeded. The one check here whose evidence is not two records duckbrain
  holds; see below.

**A third channel, and the one thing the source rule above missed.** That rule
governs how a derivative *was made* — container, version, input variant — and for
a tool-produced one the submission log really is duckbrain's only channel for it.
But a nipype tool keeps a second record inside its own output: one
``logs/crash-<stamp>-<user>-<node>-<uuid>.txt`` per node that failed. That record
contradicts the *exit code*, not the provenance, and neither
``dataset_description.json`` nor the log can reach it, because both describe the
run that was *asked for* rather than the one that happened. On 2026-07-24 an
fMRIPrep run raised inside its own ``fsdir`` node, had everything downstream of it
pruned, wrote that file, then printed "fMRIPrep finished successfully!" and exited
0. sacct said COMPLETED, the sacct overlay stayed silent by design, and nothing in
duckbrain read the file the tool had just written. So the crash dump is now read
directly.

Everything degrades quietly: unreadable/absent provenance yields no issue rather
than a false alarm.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pandas as pd

from .bids_metadata import duckbrain_version
from .containers import container_build_tag
from .dcm2niix_probe import PE_FOR_DIR as _PE_FOR_DIR
from .holds import HoldsError, unmatched_holds
from .mriqc import output_format_conflict
from .pipeline import (
    matlab_module,
    nordic_toolbox_dir,
    project_holds,
    read_submissions,
    resolve_container,
)
from .surveyor import survey_project
from .toolbox import describe

if TYPE_CHECKING:
    from ..config import Config


@dataclass(frozen=True)
class ConsistencyIssue:
    """One flagged inconsistency, ready to render as a ⚠️ in the cockpit.

    ``check`` is a stable category slug; ``subject`` is ``""`` for project-level
    issues. ``message`` is the user-facing explanation.

    ``severity`` is one of ``"error"`` / ``"warning"`` / ``"note"``, worst first.
    The vocabulary is shared with :mod:`duckbrain.core.checks`, which produces the
    same type into the same cockpit panel — a reader should not have to know which
    module noticed. ``"error"`` means a stage downstream will fail or silently do
    the wrong thing; ``"note"`` is worth knowing and is not a contradiction.
    """

    check: str
    message: str
    severity: str = "warning"
    subject: str = ""
    stage: str = ""


#: A zero-argument handle on the project survey, shared for the length of one
#: :func:`check_consistency` call. See :func:`_survey_once` for why it exists.
SurveyFn = Callable[[], pd.DataFrame]


def _survey_once(config: Config, matrix: pd.DataFrame | None) -> SurveyFn:
    """One survey per ``check_consistency`` call, taken at most once and reused.

    Four checks here need the completion matrix and each used to call
    ``survey_project`` itself, so a cockpit render surveyed the project **five**
    times — four here plus the one ``survey_live`` had already done before
    calling in. That is a full walk of the BIDS tree and every derivative each
    time, inside a fragment that refreshes every 30 s: measured ~25 ms/unit
    cold on GPFS, i.e. ~25 s a render at 100 subjects × 2 sessions, which is
    the refresh budget several times over (`#42.3`).

    A callable rather than an eager argument because the survey is the
    expensive thing and a run of checks can finish without needing it — a
    project with no derivative at all never reaches a matrix consumer. And a
    per-call closure rather than a module-level cache because Streamlit serves
    each session on its own thread: a shared one would hand another user's
    project to this one, and a *stale* survey is exactly what the cockpit must
    never render.
    """
    cached = matrix

    def survey() -> pd.DataFrame:
        nonlocal cached
        if cached is None:
            cached = survey_project(config)
        return cached

    return survey


# ---- on-disk provenance readers ---------------------------------------------


def _read_json(path: Path) -> dict[str, Any]:
    # The isinstance is not defensive padding — it closes the one hole in the
    # "unreadable file is not a finding" contract above. A truncated or empty
    # sidecar raises ValueError and is absorbed, but `null`, `[]` and `"text"`
    # are all *valid* JSON, so they returned None/list/str from a function
    # declared `-> dict` and the caller's next `.get()` raised AttributeError
    # out of a checker whose whole job is to survive bad files.
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class DerivativeProvenance:
    """What a derivative's ``dataset_description.json`` says about its origin."""

    exists: bool
    # `list[Any]`, not `list[dict[...]]`: this is read straight out of a
    # dataset_description.json a tool or a person wrote, so an entry can be
    # anything JSON allows. `_tool_entry` isinstance-checks each one for that
    # reason, and a narrower annotation here would make that guard look like
    # padding rather than the thing keeping a malformed file from raising.
    generated_by: list[Any]  # entries are {Name, Version, ...} when well-formed
    raw_link: str  # DatasetLinks.raw, "" if absent

    def _tool_entry(self, tool: str) -> dict[str, Any]:
        for entry in self.generated_by:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("Name", "")).lower() == tool.lower():
                return entry
        return {}

    def tool_version(self, tool: str) -> str:
        """Version *tool* self-reports in GeneratedBy (case-insensitive), or "".

        Informational only: this is the tool's own version string, which lives in
        a different namespace from the container tag config pins. Do not compare
        the two — see ``_check_container_drift``.
        """
        return str(self._tool_entry(tool).get("Version", ""))

    def _container(self, tool: str) -> dict[str, Any]:
        container = self._tool_entry(tool).get("Container", {})
        return container if isinstance(container, dict) else {}

    def tool_container(self, tool: str) -> str:
        """Container tag (the image filename) recorded for *tool*, or "".

        Only duckbrain-written descriptions carry ``Container`` (see
        ``bids_metadata.write_derivative_description``). fMRIPrep/MRIQC overwrite
        the description with their own, which records no container — hence the
        log overlay fallback in ``_check_container_drift``.
        """
        return str(self._container(tool).get("Tag", ""))

    def tool_container_uri(self, tool: str) -> str:
        """Container build source recorded for *tool* (``docker://…``), or "".

        The image's own build provenance, stronger than the filename in ``Tag``.
        """
        return str(self._container(tool).get("URI", ""))


def read_derivative_provenance(config: Config, pipeline: str) -> DerivativeProvenance:
    """Read ``<derivatives>/<pipeline>/dataset_description.json`` provenance.

    Absent/unreadable → ``exists=False`` with empty fields. Works for any
    derivative — duckbrain-produced or tool-written — since Phase A unified the
    on-disk format.
    """
    return read_provenance_at(Path(config["paths"]["derivatives_dir"]) / pipeline)


def read_provenance_at(root: str | Path) -> DerivativeProvenance:
    """Read the ``dataset_description.json`` provenance of any dataset *root*.

    Same reader for a derivative or the raw BIDS root — the latter is where
    duckbrain stamps itself for the conversion it performed.
    """
    root = Path(root)
    desc = _read_json(root / "dataset_description.json")
    if not desc:
        return DerivativeProvenance(exists=root.is_dir(), generated_by=[], raw_link="")
    links = desc.get("DatasetLinks", {})
    raw = str(links.get("raw", "")) if isinstance(links, dict) else ""
    gb = desc.get("GeneratedBy", [])
    if not isinstance(gb, list):
        gb = []
    return DerivativeProvenance(exists=True, generated_by=gb, raw_link=raw)


def _links_to_nordic(raw_link: str) -> bool:
    """True if a ``DatasetLinks.raw`` value points at a NORDIC-denoised tree.

    Judged on the link's last components only, in the shapes a NORDIC input
    tree actually takes:
    - duckbrain's own ``<derivatives>/nordic/bids_format``
      (``nordic.nordic_bids_input_dir``);
    - a tree one level inside ``derivatives/nordic/``, such as mmmdata's
      ``derivatives/nordic/bids_input``;
    - ``derivatives/nordic`` itself;
    - the gradient-corrected tree made from NORDIC output
      (``gnc.gnc_bids_input_dir``), whose BOLD is denoised too.

    The old test, ``"/nordic/" in r``, matched any ancestor. A project under
    ``/projects/<lab>/nordic/<study>`` then read its raw fMRIPrep tree as
    NORDIC-fed: raw launches were refused, the surveyor graded against an empty
    NORDIC tree, and QC was labelled "nordic".
    """
    parts = PurePosixPath(raw_link.strip().rstrip("/")).parts
    return (
        parts[-2:] == ("nordic", "bids_format")
        or parts[-2:] == ("derivatives", "nordic")
        or parts[-3:-1] == ("derivatives", "nordic")
        or parts[-2:] == ("gnc-nordic", "bids_format")
    )


def _links_to_gnc(raw_link: str) -> bool:
    """True when a ``DatasetLinks.raw`` value points at a gradient-corrected tree."""
    parts = PurePosixPath(raw_link.strip().rstrip("/")).parts
    return parts[-1:] == ("bids_format",) and parts[-2:-1] in (("gnc-raw",), ("gnc-nordic",))


def input_arm(*, nordic: bool, gnc: bool) -> str:
    """Name of an fMRIPrep input: ``raw`` or ``nordic``, with ``+gnc`` when corrected.

    One spelling for what config asks for, what a tree records and what the
    submission log says, so the three can be compared as strings.
    """
    return ("nordic" if nordic else "raw") + ("+gnc" if gnc else "")


def recorded_arm(raw_link: str) -> str:
    """The :func:`input_arm` a tree's recorded input names."""
    return input_arm(nordic=_links_to_nordic(raw_link), gnc=_links_to_gnc(raw_link))


def configured_arm(config: Config) -> str:
    """The :func:`input_arm` the next fMRIPrep launch of this project would read."""
    from .gnc import use_gnc

    return input_arm(nordic=_use_nordic(config), gnc=use_gnc(config))


def _use_nordic(config: Config) -> bool:
    return bool(config.get("nordic", {}).get("use_nordic", False))


def _newest_mtime(root: Path, pattern: str) -> float | None:
    """Newest mtime among files matching *pattern* under *root*, or None."""
    newest: float | None = None
    try:
        for p in root.glob(pattern):
            if p.is_file():
                m = p.stat().st_mtime
                if newest is None or m > newest:
                    newest = m
    except (OSError, ValueError):
        return None
    return newest


# ---- individual checks ------------------------------------------------------


def _check_config_vs_provenance(config: Config) -> list[ConsistencyIssue]:
    prov = read_derivative_provenance(config, "fmriprep")
    if not prov.exists or not prov.raw_link:
        return []
    on_nordic = _links_to_nordic(prov.raw_link)
    want_nordic = _use_nordic(config)
    if want_nordic and not on_nordic:
        return [
            ConsistencyIssue(
                "config-vs-provenance",
                stage="fmriprep",
                message=(
                    "Project config has use_nordic on, but the fMRIPrep derivative "
                    f"was generated from raw data (DatasetLinks.raw = {prov.raw_link}). "
                    "Re-run fMRIPrep on the NORDIC tree, or turn use_nordic off."
                ),
            )
        ]
    if not want_nordic and on_nordic:
        return [
            ConsistencyIssue(
                "config-vs-provenance",
                stage="fmriprep",
                message=(
                    "Project config has use_nordic off, but the fMRIPrep derivative "
                    f"was generated from a NORDIC tree (DatasetLinks.raw = {prov.raw_link}). "
                    "Turn use_nordic on, or re-run fMRIPrep on raw data."
                ),
            )
        ]
    wanted, recorded = configured_arm(config), recorded_arm(prov.raw_link)
    if wanted != recorded:
        want_gnc = wanted.endswith("+gnc")
        return [
            ConsistencyIssue(
                "config-vs-provenance",
                stage="fmriprep",
                message=(
                    f"Project config has [gnc] use_gnc {'on' if want_gnc else 'off'}, "
                    "but the fMRIPrep derivative was generated "
                    f"{'without' if want_gnc else 'with'} the gradient correction "
                    f"(DatasetLinks.raw = {prov.raw_link}). Set use_gnc to match the tree, or "
                    "re-run fMRIPrep."
                ),
            )
        ]
    return []


def _check_fs8_fmriprep_pairing(config: Config) -> list[ConsistencyIssue]:
    """External FS8 recon paired with a pre-25 fMRIPrep pin — untested territory.

    Config-vs-config, not config-vs-provenance: it fires *before* anyone spends
    the hours, which is the point — the audience is a user who inherited a
    project config or is new to the pipeline, not the person who chose both
    pins on purpose. The pairing is not known-broken (the flags exist and were
    verified against the 24.1.1 image; ``docs/pipeline-extras.md`` §9), so this
    is a warning, never a refusal: fMRIPrep ships its own FreeSurfer 7 and runs
    some of its binaries against the imported surfaces, and the only pairing
    with any validation behind it — community reports plus duckbrain's own
    pilot (fs8_pilot, 2026-08-19) — is fMRIPrep 25.x. A pre-25 fMRIPrep has
    never been observed consuming an FS8 recon, in either direction.

    An unparseable version string yields no issue — unknowable, not wrong —
    and the container-drift check already covers a pin that names no image.
    """
    from .freesurfer import use_external_fs

    if not use_external_fs(config):
        return []
    version = str(config.get("containers", {}).get("fmriprep_version", ""))
    m = re.match(r"(\d+)", version.strip())
    if not m or int(m.group(1)) >= 25:
        return []
    return [
        ConsistencyIssue(
            "fs8-fmriprep-pairing",
            stage="fmriprep",
            message=(
                "This project imports an external FreeSurfer 8 recon "
                f"(use_external), but pins fMRIPrep {version} — a pairing with no "
                "known validation. fMRIPrep 25.x is the version community reports "
                "and duckbrain's own pilot verified against FS8 recons; an older "
                "fMRIPrep may work but has not been observed doing so. Set "
                "[containers] fmriprep_version to 25.2.5 (the supported LTS) "
                "unless you have a specific reason to stay, and check the outputs "
                "closely if you do."
            ),
        )
    ]


def _configured_container(config: Config, stage: str) -> tuple[str, str]:
    """What config currently points at for *stage*: ``(filename, build_tag)``.

    Resolved via ``pipeline.resolve_container`` — the same resolution the builder
    and ``run_provenance`` use — so a comparison against recorded provenance is
    like-for-like. ``build_tag`` is the image's own record of what it was built
    from, ``""`` when unreadable.
    """
    try:
        path = resolve_container(config, stage)
        if not path:
            return "", ""
        return Path(path).name, container_build_tag(path)
    except Exception:
        return "", ""


def _recorded_container(config: Config, stage: str, tool: str, survey: SurveyFn) -> tuple[str, str]:
    """What produced the derivative: ``(filename, build_tag)``, "" where unknown.

    On-disk provenance is authoritative (``GeneratedBy[].Container`` — ``Tag`` is
    the filename, ``URI`` the build source); the submission log is the overlay,
    consulted only when on-disk records no container — the norm, since
    fMRIPrep/MRIQC overwrite the description with their own and omit it. An
    externally-produced derivative has neither and correctly yields ``("", "")``.
    """
    prov = read_derivative_provenance(config, stage)
    on_disk_name = prov.tool_container(tool)
    if on_disk_name:
        return on_disk_name, _uri_to_build_tag(prov.tool_container_uri(tool))

    latest = _latest_per_unit(config, stage, survey)

    def _single(column: str) -> str:
        # Mixing across units is _check_mixed_provenance's business, not ours.
        values = {
            str(row.get(column, "")).strip()
            for row in latest.values()
            if str(row.get(column, "")).strip()
        }
        return values.pop() if len(values) == 1 else ""

    return _single("runtime"), _single("code_source")


def _uri_to_build_tag(uri: str) -> str:
    """``docker://nipreps/mriqc:24.0.2`` → ``nipreps/mriqc:24.0.2``."""
    return uri.split("://", 1)[1] if "://" in uri else uri


def _check_container_drift(config: Config, *, survey: SurveyFn) -> list[ConsistencyIssue]:
    """Config now points at a different container than the one that produced the
    derivative — i.e. the pin was bumped without re-running.

    Compares **container identity**, never version strings. The pinned
    ``*_version`` is a container *tag* (it builds ``<tool>-<tag>.simg``), whereas
    a tool's ``GeneratedBy.Version`` is its own self-reported version — different
    namespaces that need not agree. Confirmed on real data 2026-07-16:
    ``mriqc-24.0.2.simg`` is built from ``nipreps/mriqc:24.0.2`` (so the filename
    is *right*) yet self-reports ``24.1.0.dev0+gd5b13cb5.d20240826``, an upstream
    packaging artifact. Comparing those flagged a correctly-configured project.

    Prefers **build provenance** (the Docker tag the image records being built
    from) over the filename when both sides know it: the filename is a
    convention, so it misses an image rebuilt in place and cries wolf over one
    merely renamed. Falls back to the filename when build tags are unavailable
    (e.g. runs logged before ``code_source`` was recorded), and stays silent when
    neither side is knowable.
    """
    issues: list[ConsistencyIssue] = []
    for stage, tool in (("fmriprep", "fMRIPrep"), ("mriqc", "MRIQC"), ("qsiprep", "QSIPrep")):
        if not read_derivative_provenance(config, stage).exists:
            continue
        rec_name, rec_tag = _recorded_container(config, stage, tool, survey)
        cfg_name, cfg_tag = _configured_container(config, stage)

        if rec_tag and cfg_tag:
            drifted, was, now, basis = rec_tag != cfg_tag, rec_tag, cfg_tag, "built from"
        elif rec_name and cfg_name:
            drifted, was, now, basis = rec_name != cfg_name, rec_name, cfg_name, "container"
        else:
            continue

        if drifted:
            issues.append(
                ConsistencyIssue(
                    "container-drift",
                    stage=stage,
                    message=(
                        f"Config now resolves {tool} to {basis} `{now}`, but the "
                        f"existing derivative was produced with `{was}`. The pin was "
                        "bumped (or the image rebuilt) without re-running. Set it back, or "
                        "start a new folder on the Pipeline page."
                    ),
                )
            )
    return issues


def _cell(value: Any) -> str:
    """A survey or log cell as a plain label; NaN and None read as ``""``."""
    return "" if value is None or pd.isna(value) else str(value).strip()


#: One unit of work: (subject, session), session ``""`` when there is none.
Unit = tuple[str, str]


def _units_with_output(survey: SurveyFn, stage: str) -> set[Unit]:
    """Units that actually have *stage* output on disk (complete or partial)."""
    matrix = survey()
    if matrix.empty or stage not in matrix.columns:
        return set()
    done = matrix[matrix[stage].isin(("complete", "partial"))]
    sessions = done["session"] if "session" in done.columns else [""] * len(done)
    return {(_cell(sub), _cell(ses)) for sub, ses in zip(done["subject"], sessions, strict=True)}


def _unit_label(unit: Unit) -> str:
    subject, session = unit
    return f"{subject} ses-{session}" if session else subject


def _check_toolbox_drift(config: Config) -> list[ConsistencyIssue]:
    """The NORDIC toolbox checkout has moved since it produced the derivative.

    NORDIC's analogue of ``container-drift``, kept separate because its artifact
    is a git checkout, not an image. Unlike the container case, comparing
    *versions* is sound here: both sides are ``git describe`` of the same repo —
    one namespace, so equality means what it looks like.

    This is the drift most likely to actually happen. A container image is
    effectively immutable once pulled, but the toolbox is a git checkout on a
    group-writable shared path: any lab member's ``git pull`` silently changes
    denoising for every project pointing at it, with no path or config change to
    notice. A ``-dirty`` marker likewise surfaces a hand-edited toolbox.
    """
    if not read_derivative_provenance(config, "nordic").exists:
        return []
    recorded = _recorded_toolbox(config)
    current = describe(nordic_toolbox_dir(config))
    if not recorded or not current or recorded == current:
        return []
    return [
        ConsistencyIssue(
            "toolbox-drift",
            stage="nordic",
            message=(
                f"The NORDIC toolbox is now at `{current}`, but the existing NORDIC "
                f"derivative was produced with `{recorded}`. The checkout moved (a "
                "`git pull`, or a local edit if marked -dirty) — the derivative no "
                "longer reflects the toolbox that would run today. Re-run NORDIC, or "
                "check out the recorded version."
            ),
        )
    ]


def _release_line(version: str) -> str:
    """The part of *version* whose change implies a change in behavior, or "".

    duckbrain is developed in rapid increments and every derivative records the
    exact commit, so comparing full versions would flag constantly and mean
    nothing. Semver says only a major bump breaks — and pre-1.0, that role falls
    to *minor* (``0.1`` → ``0.2`` may break, ``0.1.0`` → ``0.1.4`` may not). So
    ``v0.1.0``, ``v0.1.0-3-gabc1234`` and ``v0.1.4-dirty`` all reduce to ``0.1``:
    iteration within a release line is invisible, a new line is not.

    An unparseable version — a bare sha from an untagged checkout — yields "",
    meaning unknowable. Never a guess.
    """
    m = re.match(r"v?(\d+)\.(\d+)", version.strip())
    if not m:
        return ""
    major, minor = int(m.group(1)), int(m.group(2))
    return f"{major}.{minor}" if major == 0 else str(major)


# Stages where duckbrain *authors the recipe*, so its own version bears on the
# output. Everywhere else it merely launches a container with flags — duckbrain
# v0.1.0 and v0.9.0 passing identical flags to one fMRIPrep image produce
# identical results, and flagging that would be noise with no signal under it.
_DUCKBRAIN_RECIPE_STAGES = {
    "converted": (
        "duckbrain generates the dcm2bids config — which series become T1w/bold, "
        "task names, fieldmap pairing — so a release-line change can alter the "
        "BIDS layout itself"
    ),
    "nordic": (
        "duckbrain supplies NORDIC's MATLAB entrypoint and sbatch recipe, so a "
        "release-line change can alter what NORDIC actually does"
    ),
    # The external FreeSurfer recon is deliberately NOT here, though duckbrain
    # authors its recipe too: this check compares against a dataset_description
    # the stage would have to write, and the recon lands inside fMRIPrep's own
    # sourcedata/freesurfer tree, which is a FreeSurfer SUBJECTS_DIR and not a
    # derivative dataset of ours to stamp. Its identity question — which
    # FreeSurfer built this — is answered by the recon's own build-stamp, which
    # both launch gates verify against the [freesurfer] pin (core/freesurfer.py);
    # the submission log carries duckbrain's version as for every stage.
}


def _check_duckbrain_drift(config: Config) -> list[ConsistencyIssue]:
    """duckbrain's own release line has moved since it produced an output.

    Deliberately *not* held to the same standard as fMRIPrep/NORDIC drift, on two
    counts. First, it is a different kind of fact: a tool's version **is** the
    computation, whereas duckbrain's is the recipe-writer — so this is raised at
    ``note`` severity, not ``warning``. Second, it is limited to the stages where
    duckbrain actually writes the recipe (``_DUCKBRAIN_RECIPE_STAGES``); for
    fMRIPrep/MRIQC duckbrain is a launcher and its version says nothing about the
    data.

    Only the *release line* is compared, so rapid development between releases
    stays silent. Dataset-level by nature: duckbrain stamps the dataset root, not
    each subject, so mixed duckbrain versions *within* one dataset are invisible
    here — accepted deliberately rather than add a log column for a question
    ("which duckbrain converted sub-07") that metadata management doesn't ask.
    """
    current = _release_line(duckbrain_version())
    if not current:
        return []
    roots = {
        "converted": Path(config["paths"]["bids_dir"]),
        "nordic": Path(config["paths"]["derivatives_dir"]) / "nordic",
    }
    issues: list[ConsistencyIssue] = []
    for stage, why in _DUCKBRAIN_RECIPE_STAGES.items():
        prov = read_provenance_at(roots[stage])
        if not prov.exists:
            continue
        recorded = _release_line(prov.tool_version("duckbrain"))
        if not recorded or recorded == current:
            continue
        issues.append(
            ConsistencyIssue(
                "duckbrain-drift",
                severity="note",
                stage=stage,
                message=(
                    f"This output was produced by duckbrain {recorded}.x; duckbrain is "
                    f"now {current}.x. Not a problem in itself — but {why}. Worth "
                    "noting for provenance; re-run only if you want the current "
                    "behavior."
                ),
            )
        )
    return issues


def _check_matlab_drift(config: Config) -> list[ConsistencyIssue]:
    """The MATLAB module changed since it produced the NORDIC derivative.

    NORDIC's *second* version axis. A container stage has only one — the image is
    both runtime and code — but NORDIC's runtime (MATLAB) and code (the toolbox
    checkout) move independently, so a `matlab_module` bump is invisible to
    ``toolbox-drift`` and needs its own check.
    """
    if not read_derivative_provenance(config, "nordic").exists:
        return []
    recorded = _recorded_runtime(config, "nordic")
    current = matlab_module(config)
    if not recorded or not current or recorded == current:
        return []
    return [
        ConsistencyIssue(
            "matlab-drift",
            stage="nordic",
            message=(
                f"NORDIC now runs under `{current}`, but the existing derivative was "
                f"produced under `{recorded}`. The MATLAB module changed without a "
                "re-run — the derivative reflects a different runtime than the one "
                "that would run today."
            ),
        )
    ]


# ---- NORDIC sidecars: per-file provenance -----------------------------------
#
# The source rule this codebase follows:
#
#   derivatives duckbrain *produces* (nordic)    → provenance lives IN the data
#   derivatives *tools* produce (fmriprep/mriqc) → the log, the only channel we have
#
# duckbrain writes NORDIC's outputs, so it stamps each one (``write_nordic_sidecars``)
# — and those sidecars are the only source correct at NORDIC's real granularity.
# The sbatch skips already-denoised runs, so one subject's files can genuinely carry
# *different* provenance (a partial array failure re-launched after a toolbox bump
# leaves survivors on the old toolbox). The log records one row per submission, so
# its latest-per-subject view would report the new toolbox for all of them.


def read_nordic_sidecars(config: Config) -> list[dict[str, Any]]:
    """Per-file provenance from every NORDIC output sidecar.

    Each entry is the sidecar's ``Duckbrain`` object plus a ``subject`` key.
    Sidecars without one (produced before duckbrain wrote them, or by other
    means) are skipped — unknowable, not evidence. So is a sidecar with no
    non-empty denoised image beside it: it describes a run that was launched,
    not one that produced anything.
    """
    root = Path(config["paths"]["derivatives_dir"]) / "nordic"
    found: list[dict[str, Any]] = []
    try:
        paths = sorted(root.glob("sub-*/**/func/*_bold.json"))
    except (OSError, ValueError):
        return []
    for path in paths:
        image = path.with_name(path.name.removesuffix(".json") + ".nii.gz")
        try:
            if image.stat().st_size == 0:
                continue
        except OSError:
            continue
        prov = _read_json(path).get("Duckbrain")
        if not isinstance(prov, dict) or not prov:
            continue
        subject = path.name.split("_", 1)[0].removeprefix("sub-")
        found.append({**prov, "subject": subject})
    return found


def _sidecar_groups(config: Config, field: str) -> dict[str, list[str]]:
    """Subjects grouped by their sidecars' *field* value, blanks ignored.

    A subject appears under two values when its own files disagree — which is
    real, and precisely what the log cannot express.
    """
    groups: dict[str, set[str]] = {}
    for prov in read_nordic_sidecars(config):
        value = str(prov.get(field, "")).strip()
        if value:
            groups.setdefault(value, set()).add(prov["subject"])
    return {v: sorted(subs) for v, subs in groups.items()}


def _sidecar_consensus(config: Config, field: str) -> str | None:
    """The one *field* value all NORDIC sidecars agree on.

    ``""`` when they disagree — mixing is ``_check_mixed_provenance``'s business,
    not drift's. ``None`` when no sidecar records the field at all, so the caller
    can fall back rather than read silence as agreement.
    """
    groups = _sidecar_groups(config, field)
    if not groups:
        return None
    return next(iter(groups)) if len(groups) == 1 else ""


def _recorded_runtime(config: Config, stage: str) -> str:
    """Runtime recorded for *stage*'s derivative, or "" if unknown.

    Sidecars first — they are per-file, so the most specific truth we hold. Then
    the dataset-level ``GeneratedBy`` entry ``_runtime_generated_by`` writes (a
    non-container runtime has no dedicated BIDS field, so MATLAB gets its own
    entry).
    """
    consensus = _sidecar_consensus(config, "Runtime")
    if consensus is not None:
        return consensus
    for entry in read_derivative_provenance(config, stage).generated_by:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("Name", ""))
        if name and name.lower() == "matlab":
            version = str(entry.get("Version", ""))
            return f"{name}/{version}" if version else name
    return ""


def _recorded_toolbox(config: Config) -> str:
    """``git describe`` recorded for the NORDIC derivative, or "" if unknown.

    Sidecars first (per-file, so the most specific), then the dataset-level
    ``GeneratedBy`` — which the *last* launch overwrites, so it cannot represent a
    part-re-run derivative. Unknowable → "", never a guess: a NORDIC tree produced
    before duckbrain recorded this, or by other means, is not evidence of drift.
    """
    consensus = _sidecar_consensus(config, "ToolVersion")
    if consensus is not None:
        return consensus
    return read_derivative_provenance(config, "nordic").tool_version("nordic")


def _latest_per_unit(config: Config, stage: str, survey: SurveyFn) -> dict[Unit, dict[str, Any]]:
    """Latest submission-log row per (subject, session) for *stage*, reconciled against disk.

    The log and the filesystem track two related but distinct things: the log
    records *submissions* (job tracking, including in-flight work), while the
    files record what was actually *produced*. For provenance — a claim about
    what a derivative is made of — the files are the arbiter. So rows whose
    output isn't on disk are dropped: a cancelled or deleted run, or one still
    in flight, must not contribute provenance for a unit the derivative
    doesn't contain.

    Per unit, not per subject: fMRIPrep, MRIQC and QSIPrep run one session per
    job. Keyed by subject, a subject's sessions collapsed to whichever row was
    logged last, which hid two sessions run under different versions, and let
    an in-flight ses-02 row (the subject having output from ses-01) stand in
    for ses-01's provenance.

    Within what survives, the log is still the overlay that on-disk can't
    replace: it alone says *how* each unit was produced. A re-run supersedes
    its predecessor (the log is oldest-first, so the last write wins).
    """
    subs = read_submissions(config)
    if subs.empty or "stage" not in subs.columns:
        return {}
    on_disk = _units_with_output(survey, stage)
    stage_rows = subs[subs["stage"] == stage]
    latest: dict[Unit, dict[str, Any]] = {}
    for _, row in stage_rows.iterrows():
        unit = (_cell(row.get("subject")), _cell(row.get("session")))
        if unit in on_disk:
            latest[unit] = row.to_dict()
    return latest


def _mixed_issue(
    check: str, stage: str, label: str, what: str, groups: dict[str, list[str]]
) -> list[ConsistencyIssue]:
    fix = (
        "Re-run so it is uniform."
        if stage == "nordic"
        else "Start a new folder on the Pipeline page and run everyone into it."
    )
    if len(groups) < 2:
        return []
    return [
        ConsistencyIssue(
            check,
            stage=stage,
            message=(
                f"{label} was run under different {what} within the same derivative "
                f"({_describe_groups(groups)}), so they cannot be compared. {fix}"
            ),
        )
    ]


def _check_mixed_provenance(config: Config, *, survey: SurveyFn) -> list[ConsistencyIssue]:
    """Subjects (or files) produced under different variants/versions/runtimes.

    ``dataset_description.json`` is dataset-level and overwritten by whichever run
    finished last, so mixing is invisible there. The source used per stage follows
    the rule above: duckbrain writes NORDIC's files, so their sidecars are read;
    fMRIPrep's outputs are its own, so the submission log is the only channel.
    """
    issues: list[ConsistencyIssue] = []

    # The tools that write their own outputs: the log overlay is the only
    # channel. MRIQC and QSIPrep used to go unchecked here, and
    # _recorded_container defers mixing to this check, so a derivative mixing
    # their versions was reported by neither.
    for stage, label in (("fmriprep", "fMRIPrep"), ("mriqc", "MRIQC"), ("qsiprep", "QSIPrep")):
        latest = _latest_per_unit(config, stage, survey)
        if not latest:
            continue
        for check, what, column in (
            ("mixed-provenance", "input variants", "input_variant"),
            ("mixed-version", "tool versions", "tool_version"),
            ("mixed-runtime", "runtimes", "runtime"),
        ):
            issues += _mixed_issue(
                check, stage, label, f"{what} across units", _group_units_by(latest, column)
            )

    # NORDIC — its own sidecars, the only source correct per *file*. A subject
    # listed under two values means its own runs disagree (a part re-run), which
    # the log's one-row-per-subject view cannot express. Input variant is not
    # checked: NORDIC always consumes raw.
    issues += _mixed_issue(
        "mixed-version",
        "nordic",
        "NORDIC",
        "toolbox versions",
        _sidecar_groups(config, "ToolVersion"),
    )
    issues += _mixed_issue(
        "mixed-runtime", "nordic", "NORDIC", "runtimes", _sidecar_groups(config, "Runtime")
    )
    return issues


def _check_recipe(config: Config) -> list[ConsistencyIssue]:
    """Results a launch would refuse to add to, for what no check above compares.

    Version and input have checks of their own, which also judge folders no
    launch is refused for (:mod:`.recipe` has the rule). Brain surfaces are read
    from the recons, so subjects given FreeSurfer 8 partway are found whether or
    not the folder carries a recipe.
    """
    from .recipe import conflict, recon_kinds, tree_dir

    issues = _mixed_issue(
        "mixed-surfaces",
        "fmriprep",
        "fMRIPrep",
        "brain surfaces",
        recon_kinds(config, tree_dir(config, "fmriprep")),
    )
    for stage in ("fmriprep", "mriqc", "qsiprep"):
        found = conflict(config, stage)
        if found and set(found.changed) - {"version", "input"}:
            issues.append(ConsistencyIssue("recipe", stage=stage, message=found.message()))
    return issues


def _group_units_by(latest: dict[Unit, dict[str, Any]], column: str) -> dict[str, list[str]]:
    """Units grouped by their recorded *column* value, ignoring blanks.

    Blanks are "unknown", not a distinct value — otherwise a derivative half of
    whose runs predate a provenance field would read as mixed.
    """
    groups: dict[str, list[str]] = {}
    for unit, row in latest.items():
        value = _cell(row.get(column, ""))
        if value:
            groups.setdefault(value, []).append(_unit_label(unit))
    return groups


def _describe_groups(groups: dict[str, list[str]]) -> str:
    return "; ".join(f"{v}: {', '.join(sorted(s))}" for v, s in sorted(groups.items()))


def _check_staleness(config: Config) -> list[ConsistencyIssue]:
    """Heuristic: NORDIC re-run after fMRIPrep leaves fMRIPrep stale (mtime).

    Compared per unit (subject, or subject and session), never project-wide.
    The check's first live firing (2026-08-18) was a NORDIC run for a subject
    fMRIPrep had never touched, and the project-wide newest-vs-newest
    comparison smeared "stale" over five finished subjects whose inputs never
    changed. A warning that overreaches gets ignored, which is how a true
    staleness later walks past it. A unit with NORDIC output and no fMRIPrep
    is not stale, just not run yet: the cockpit board already shows that, and
    `_check_presence` guards the inverse.
    """
    if not _use_nordic(config):
        return []
    deriv = Path(config["paths"]["derivatives_dir"])
    try:
        nordic_subjects = sorted(d for d in (deriv / "nordic").glob("sub-*") if d.is_dir())
    except OSError:
        return []
    issues: list[ConsistencyIssue] = []
    for sub_dir in nordic_subjects:
        # Per unit, not per subject: NORDIC and fMRIPrep both run one session
        # per job. Per subject, ses-02's fresh NORDIC run made ses-01's finished
        # fMRIPrep read stale, and a stale ses-01 hid behind ses-02's newer
        # fMRIPrep output.
        units = [sub_dir] if (sub_dir / "func").is_dir() else []
        units += sorted(d for d in sub_dir.glob("ses-*") if (d / "func").is_dir())
        for unit in units:
            rel = unit.relative_to(deriv / "nordic")
            nordic_new = _newest_mtime(unit, "func/*_bold.nii.gz")
            fmriprep_old = _newest_mtime(
                deriv / "fmriprep" / rel, "func/*_desc-preproc_bold.nii.gz"
            )
            if nordic_new is None or fmriprep_old is None or nordic_new <= fmriprep_old:
                continue
            label = " ".join(rel.parts)
            issues.append(
                ConsistencyIssue(
                    "staleness",
                    subject=sub_dir.name.removeprefix("sub-"),
                    stage="fmriprep",
                    message=(
                        f"{label}: NORDIC output is newer than the fMRIPrep "
                        "derivative that should consume it — NORDIC was likely re-run "
                        "after fMRIPrep. This unit's fMRIPrep is stale; re-run it "
                        "on the updated NORDIC data."
                    ),
                )
            )
    return issues


def _check_presence(config: Config, *, survey: SurveyFn) -> list[ConsistencyIssue]:
    """In a NORDIC project, fMRIPrep present but its NORDIC input missing."""
    if not _use_nordic(config):
        return []
    matrix = survey()
    issues: list[ConsistencyIssue] = []
    for _, r in matrix.iterrows():
        fp, nd = r.get("fmriprep", "missing"), r.get("nordic", "missing")
        if fp in ("complete", "partial") and nd == "missing":
            sub, ses = r["subject"], r["session"]
            unit = f"sub-{sub}" + (f"/ses-{ses}" if ses else "")
            issues.append(
                ConsistencyIssue(
                    "presence",
                    subject=sub,
                    stage="nordic",
                    message=(
                        f"{unit}: fMRIPrep output exists but its NORDIC input is "
                        "missing, though the project is configured for NORDIC. The "
                        "fMRIPrep run may not reflect the intended denoised input."
                    ),
                )
            )
    return issues


def _check_mriqc_format(config: Config) -> list[ConsistencyIssue]:
    """The MRIQC tree holds metrics in a format the configured version does not write.

    Those files are not counted toward completion (``surveyor``), so without
    this a finished tree reads partial and nothing on the board says why.
    """
    message = output_format_conflict(config)
    if not message:
        return []
    return [
        ConsistencyIssue(
            "mriqc-format",
            stage="mriqc",
            message=("Files from the other MRIQC version are not counted as complete. " + message),
        )
    ]


# ---- public API -------------------------------------------------------------

# The expected phase-encoding direction per ``dir-`` entity is `_PE_FOR_DIR`,
# imported from dcm2niix_probe because that module runs the same comparison
# *before* conversion. Two copies would let a plan pass preflight and fail here.

_DIR_ENTITY_RE = re.compile(r"_dir-([A-Za-z0-9]+)")


def _check_pe_direction(config: Config) -> list[ConsistencyIssue]:
    """Flag files whose header PE direction disagrees with their ``dir-`` label.

    duckbrain used to *force* ``PhaseEncodingDirection`` to match the ``_ap``/
    ``_pa`` token in the series name, overwriting the value dcm2niix derives from
    the DICOM header. That could only lose information, and a mis-signed
    direction applies distortion correction backwards rather than skipping it.

    So the header is now left alone and the disagreement is reported here. A
    mismatch is a genuine signal about the acquisition — a protocol whose name
    says AP while the scanner encoded PA means either the console labelling is
    wrong (every downstream assumption about that study inherits it) or the
    series was re-used from another protocol. Both are worth a human look, and
    neither is something to silently paper over.

    **Diffusion carries the same label and is checked the same way.** It is read
    from the same name token, and the RL/LR rows of
    :data:`~duckbrain.core.dcm2niix_probe.PE_FOR_DIR` — which diffusion is the
    only thing that exercises — rest on two agreeing studies rather than on a
    convention, so real converted data is exactly where they want verifying. The
    plan's ``pe-direction`` warning asks this before converting; this asks it of
    what was actually written, and the two must cover the same files or a
    conversion passes one and is never seen by the other.
    """
    issues: list[ConsistencyIssue] = []
    bids_dir = (config.get("paths") or {}).get("bids_dir") or ""
    if not bids_dir or not Path(bids_dir).is_dir():
        return issues

    sidecars = sorted(
        {
            p
            for pattern in ("sub-*/**/fmap/*_epi.json", "sub-*/**/dwi/*.json")
            for p in Path(bids_dir).glob(pattern)
        }
    )
    for sidecar in sidecars:
        match = _DIR_ENTITY_RE.search(sidecar.name)
        if not match:
            continue
        expected = _PE_FOR_DIR.get(match.group(1).upper())
        if expected is None:
            continue
        actual = _read_json(sidecar).get("PhaseEncodingDirection")
        if not actual or actual == expected:
            continue
        subject = next(
            (p.name.replace("sub-", "") for p in sidecar.parents if p.name.startswith("sub-")),
            "",
        )
        issues.append(
            ConsistencyIssue(
                check="pe-direction",
                subject=subject,
                stage="converted",
                message=(
                    f"`{sidecar.name}` is labelled `dir-{match.group(1).upper()}` "
                    f"(expected `PhaseEncodingDirection` {expected}) but its "
                    f"header says `{actual}`. The header is authoritative and is "
                    "what fMRIPrep uses, so the *label* is the suspect one — "
                    "check how that series is named at the console."
                ),
            )
        )
    return issues


def _b0_values(sidecar: dict[str, Any], key: str) -> list[str]:
    """The ``B0Field*`` (or ``IntendedFor``) values on *sidecar*: BIDS allows str or list."""
    raw = sidecar.get(key)
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, list):
        return [v for v in raw if isinstance(v, str) and v]
    return []


def _fmap_intent_units(root: Path) -> list[Path]:
    """Directories holding a ``func``/``fmap`` pair — ``sub-*`` or ``sub-*/ses-*``."""
    return sorted(
        {
            d.parent
            for pattern in ("sub-*/{}", "sub-*/ses-*/{}")
            for name in ("func", "fmap")
            for d in root.glob(pattern.format(name))
            if d.is_dir()
        }
    )


def _examples(names: list[str], limit: int = 3) -> str:
    shown = ", ".join(f"`{n}`" for n in names[:limit])
    return shown + (f" (+{len(names) - limit} more)" if len(names) > limit else "")


def _check_fmap_intent_at(root: Path, where: str) -> list[ConsistencyIssue]:
    """The fieldmap-intent check over one BIDS tree; see ``_check_fmap_intent``."""
    issues: list[ConsistencyIssue] = []
    for unit in _fmap_intent_units(root):
        subject = next(
            (
                p.name.replace("sub-", "")
                for p in [unit, *unit.parents]
                if p.name.startswith("sub-")
            ),
            "",
        )
        fmaps = sorted((unit / "fmap").glob("*.json")) if (unit / "fmap").is_dir() else []
        funcs = (
            sorted([*(unit / "func").glob("*_bold.json"), *(unit / "func").glob("*_sbref.json")])
            if (unit / "func").is_dir()
            else []
        )
        if not fmaps and not funcs:
            continue

        declared: set[str] = set()
        bad_fmaps, untagged = [], []
        for f in fmaps:
            data = _read_json(f)
            ids = _b0_values(data, "B0FieldIdentifier")
            declared.update(ids)
            if _b0_values(data, "B0FieldSource"):
                bad_fmaps.append(f.name)
            elif not ids:
                untagged.append((f.name, bool(_b0_values(data, "IntendedFor"))))
        # Standard BIDS IntendedFor binds a fieldmap too, but sdcflows (fMRIPrep
        # 25.2.5, find_estimators) falls back to it only when no fieldmap
        # declares a B0FieldIdentifier. Without that fallback, fieldmaps on an
        # external dataset that uses IntendedFor all read as mute.
        mute_fmaps = [name for name, intended in untagged if declared or not intended]
        overridden = [name for name, intended in untagged if declared and intended]

        bad_funcs, dangling, unbound = [], [], []
        for f in funcs:
            data = _read_json(f)
            if _b0_values(data, "B0FieldIdentifier"):
                bad_funcs.append(f.name)
                continue
            sources = _b0_values(data, "B0FieldSource")
            if not sources:
                if declared:
                    unbound.append(f.name)
            elif not set(sources) & declared:
                dangling.append(f.name)

        def add(message: str) -> None:
            issues.append(
                ConsistencyIssue(
                    check="fmap-intent",
                    subject=subject,  # noqa: B023 — called in-iteration, never stored
                    stage="converted",
                    message=message,
                )
            )

        if bad_fmaps or bad_funcs:
            add(
                f"{where}: fieldmap intent is **inverted**. "
                + (
                    f"Fieldmaps carrying `B0FieldSource`: {_examples(bad_fmaps)}. "
                    if bad_fmaps
                    else ""
                )
                + (
                    f"BOLD/SBRef carrying `B0FieldIdentifier`: {_examples(bad_funcs)}. "
                    if bad_funcs
                    else ""
                )
                + "The field is *estimated* from scans sharing a `B0FieldIdentifier` "
                "and *applied* to scans sharing a `B0FieldSource`, so the fieldmap "
                "carries the identifier and the BOLD/SBRef the source. Inverted, no "
                "tool can act on it and fMRIPrep runs without distortion correction. "
                "Re-convert this session, or swap the two keys in these sidecars."
            )
        if dangling:
            add(
                f"{where}: {_examples(dangling)} name a `B0FieldSource` that no "
                f"fieldmap here declares as `B0FieldIdentifier` "
                f"(declared: {', '.join(sorted(declared)) or 'none'}). "
                "Nothing will estimate that field, so these runs get no distortion "
                "correction — fMRIPrep will still exit 0 and report SDC `None`."
            )
        if unbound:
            add(
                f"{where}: {_examples(unbound)} carry no `B0FieldSource` although this "
                "session has fieldmaps, so they are excluded from distortion "
                "correction. An unbound SBRef matters more than it looks: fMRIPrep "
                "builds the BOLD reference from it when present."
            )
        if mute_fmaps:
            add(
                f"{where}: {_examples(mute_fmaps)} carry no `B0FieldIdentifier`, so "
                "nothing can reference them and the field is never estimated."
                + (
                    f" {_examples(overridden)} do carry `IntendedFor`, but another "
                    "fieldmap here declares a `B0FieldIdentifier`, and fMRIPrep then "
                    "ignores `IntendedFor`."
                    if overridden
                    else ""
                )
            )
    return issues


def _check_fmap_intent(config: Config) -> list[ConsistencyIssue]:
    """Flag fieldmap metadata no tool can act on — the TODO #14 detector.

    duckbrain shipped ``B0FieldIdentifier`` on BOLDs and ``B0FieldSource`` on
    fieldmaps, exactly backwards, and **nothing complained**: the dataset
    validates, dcm2bids succeeds, and fMRIPrep exits 0 having quietly skipped
    susceptibility distortion correction. The only trace was one line in an HTML
    report — "Susceptibility distortion correction: None".

    That is the failure this check exists to make loud, and it is deliberately
    wider than the original bug. The inversion is only one way to end up with
    fieldmap metadata that resolves to nothing; a *dangling* source (no fieldmap
    declares the identifier it names) produces the identical silent outcome and
    is the shape a hand-edited or partially-assembled tree fails in.

    Hence it runs over the NORDIC ``bids_format`` tree as well as raw BIDS. That
    staged tree is what fMRIPrep actually reads on the NORDIC path, it is
    assembled rather than converted, and ``nordic._is_stale`` exists because it
    could serve a stale ``B0FieldSource`` forever — the same failure one layer
    along.

    That second root was spelled out here as ``bids_input`` while ``nordic.py``
    assembled ``bids_format``, so the ``is_dir()`` guard below skipped it on
    every NORDIC project and this check never once ran on fMRIPrep's actual
    input. Hence :func:`nordic.nordic_bids_input_dir` rather than a fourth copy
    of the literal; pinned by
    ``test_fmap_intent_reads_the_tree_nordic_really_assembles``, since the test
    that was here built ``bids_input`` itself and so passed on the bug.

    Reports, never repairs: which of re-converting or swapping the keys is right
    depends on what else the sidecars have been edited to say.
    """
    from .nordic import nordic_bids_input_dir

    issues: list[ConsistencyIssue] = []
    paths = config.get("paths") or {}
    roots = [(paths.get("bids_dir") or "", "raw BIDS")]
    derivatives = paths.get("derivatives_dir") or ""
    if derivatives:
        roots.append((str(nordic_bids_input_dir(derivatives)), "NORDIC fMRIPrep input"))
    for root, where in roots:
        if root and Path(root).is_dir():
            issues.extend(_check_fmap_intent_at(Path(root), where))
    return issues


# ---- the tool's own crash record --------------------------------------------

#: Stages run by a nipype workflow, and the name to call the tool by. Nipype
#: writes one crash dump per failed node, and both of these put it in the
#: derivative's own ``logs/``. That shared behaviour is the whole generality of
#: this check — nothing in it knows what either tool does.
#:
#: Verified for fMRIPrep against a real dump (the path it logged on 2026-07-24).
#: MRIQC is inferred from the same ``<output>/logs`` convention its ``config-*.toml``
#: and ``mriqc-*.log`` already follow; no MRIQC crash file exists on this
#: filesystem to confirm it, which is what the second glob below hedges.
_CRASHDUMP_STAGES = {"fmriprep": "fMRIPrep", "mriqc": "MRIQC", "qsiprep": "QSIPrep"}

#: Where to look, shallowly. The first is what fMRIPrep and MRIQC configure for
#: workflow-level nodes; the second is nipype's own default (the working
#: directory), kept as a cheap second guess. Directory reads, never a recursive
#: walk — this runs on the cockpit's 30 s render path over derivative trees that
#: reach 147 GB.
_CRASH_GLOBS = ("logs/crash-*", "crash-*")

#: Where each *subject's* workflow dumps: fMRIPrep and QSIPrep both set the
#: subject workflow's ``crashdump_dir`` to ``<output>/sub-<id>/log/<run_uuid>``
#: (QSIPrep: ``workflows/base.py``, read in ``patches/qsiprep/26.0.0``). Two
#: levels below what ``_CRASH_GLOBS`` reach, so every subject-level crash went
#: unseen; mmmdata's fMRIPrep tree held such files from August 2026. One
#: directory read per subject and per run_uuid, still not a walk.
_SUBJECT_CRASH_GLOB = "sub-*/log/*/crash-*"

#: ``crash-20260724-183435-bhutch-<node>-<uuid>.txt``. Nipype stamps the wall
#: clock of the machine that crashed into the *filename*, which is why staleness
#: is judged from the name and never from the mtime: an mtime is destroyed by any
#: copy of the tree that does not preserve it, so one ``cp -r`` of a project would
#: resurface every superseded crash at once. The name survives that, and reading
#: it costs no ``stat()``.
_CRASH_STAMP = re.compile(r"^crash-(\d{8}-\d{6})-")

#: How far a crash may precede the submission it belongs to and still read as
#: current. Two clocks are involved, not one — the login node writes
#: ``submissions.tsv``, the compute node writes the crash file — so an exact
#: comparison would claim a precision neither side offers. Biased deliberately
#: toward reporting: a false alarm costs one line a reader settles by opening the
#: named file, and the silence it replaces cost a week. On the run this check
#: exists for the real gap was 90 seconds.
_CRASH_CLOCK_GRACE = timedelta(minutes=2)


def _crash_files(root: Path) -> list[tuple[Path, str | None]]:
    """Nipype crash dumps under *root*, newest-named first, each with its subject.

    The subject (bare label) is known only for a dump in a subject's own
    ``sub-<id>/log/``; a workflow-level dump carries ``None``.
    """
    found: dict[Path, str | None] = {}
    for pattern in _CRASH_GLOBS:
        try:
            found.update((p, None) for p in root.glob(pattern) if p.is_file())
        except (OSError, ValueError):
            continue
    try:
        for p in root.glob(_SUBJECT_CRASH_GLOB):
            if p.is_file():
                found[p] = p.relative_to(root).parts[0].removeprefix("sub-")
    except (OSError, ValueError):
        pass
    return sorted(found.items(), key=lambda kv: kv[0].name, reverse=True)


def _crash_stamp(name: str) -> datetime | None:
    """The wall clock nipype wrote into a crash filename, or None if unreadable."""
    match = _CRASH_STAMP.match(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def _last_launched(config: Config, stage: str, subject: str | None = None) -> datetime | None:
    """When duckbrain last submitted *stage* for this project, or None.

    With *subject*, the latest submission of *stage* for that subject only. A
    subject's own crash dump is superseded only by a re-run *of that subject*:
    judged against the project-wide latest, one subject's unresolved crash was
    hidden the moment any other subject was launched after it.

    Read from the raw submission log, **not** through ``_latest_per_unit``.
    That view drops rows whose subject has no output on disk, and a run that
    produced nothing on disk is exactly the population this serves — the
    reconciliation that makes it right for provenance would make it blind here.

    Unguarded on purpose: ``read_submissions`` never raises on a malformed log
    (it falls back to a tolerant hand parse), and ``check_consistency`` already
    keeps one check from sinking the panel. A second guard here would only add a
    branch no test can reach.
    """
    subs = read_submissions(config)
    if subs.empty or "stage" not in subs.columns:
        return None
    rows = subs[subs["stage"] == stage]
    if subject is not None and "subject" in rows.columns:
        rows = rows[rows["subject"].astype(str).str.removeprefix("sub-") == subject]
    stamps = []
    for value in rows.get("timestamp", []):
        try:
            stamps.append(datetime.fromisoformat(str(value).strip()))
        except ValueError:
            continue
    return max(stamps) if stamps else None


def _is_current_crash(path: Path, cutoff: datetime | None) -> bool:
    """Whether a crash dump belongs to the latest attempt, not a superseded one.

    Unknowable means current. Two silences could each be read as "stale", and both
    readings would be wrong. A project with no submission log is one duckbrain
    never launched — an externally-run derivative, which this module folds in as a
    first-class citizen everywhere else — so there is no superseding run for the
    file to be left over from. And a crash filename nipype has since renamed is a
    file whose age cannot be established, not a file that is old. Defaulting
    either to "stale" would switch this check off silently, on exactly the
    projects and tool versions nobody is watching.
    """
    if cutoff is None:
        return True
    stamped = _crash_stamp(path.name)
    return stamped is None or stamped >= cutoff


def _check_tool_crashes(config: Config) -> list[ConsistencyIssue]:
    """A nipype tool recorded a crashed node while its job still exited 0.

    **The durable lesson, and why this is an error rather than a note: an exit
    code is not a success signal for a nipype tool.** fMRIPrep creates some nodes
    with ``run_without_submitting=True``; under nipype's MultiProc plugin those
    execute on the master thread, and when one raises the crash goes through
    ``_clean_queue`` whose return value is discarded. The node never lands in
    ``notrun``, ``report_nodes_not_run`` sees an empty list, the workflow prints
    "fMRIPrep finished successfully!", and the process returns 0 — with everything
    downstream of the node pruned. No ``set -e``, no ``$?`` check and no sacct
    overlay can catch that, because the process genuinely succeeded. The only
    artifact that disagrees is the crash file the tool wrote itself, and until
    this check nothing in duckbrain read a tool log or a crash file at all.

    Observed 2026-07-24 on ``divatten_beta_v2``: 46 minutes, native-space BOLD
    only, no recon-all, no anat datasinks, no standard-space or surface
    resampling, zero confounds.

    **Staleness is the whole difficulty**, because a crash file outlives the
    attempt that wrote it and a naive check cries wolf forever. A dump is reported
    only when nipype's own filename stamp falls at or after the most recent
    submission duckbrain logged for that stage; older dumps belong to superseded
    attempts. No state store is added and none is needed — the submission log and
    the tool's filename already carry both halves. The rule only has to cover an
    *in-place* re-run, since a crash record lives inside the derivative it
    describes and deleting the tree takes it along.

    **No subject attribution, deliberately.** The filename embeds a nipype node
    name, and the node that motivated this — ``fsdir_run_…`` — is project-level
    with no subject anywhere in it. Recovering one would mean encoding fMRIPrep's
    internal ``single_subject_%s_wf`` naming into duckbrain, which is an
    implementation detail and not an interface; a wrong attribution renders as
    ``(sub-XXX)`` in the cockpit and sends the reader to the wrong log; and the
    remedy does not vary by subject — open the file. The node name is printed
    unparsed instead, which is where the subject is when there is one.
    """
    derivatives = (config.get("paths") or {}).get("derivatives_dir") or ""
    if not derivatives:
        return []
    root = Path(derivatives)
    issues: list[ConsistencyIssue] = []
    for stage, tool in _CRASHDUMP_STAGES.items():
        launched = _last_launched(config, stage)
        cutoffs: dict[str | None, datetime | None] = {}
        current = []
        for path, subject in _crash_files(root / stage):
            if subject not in cutoffs:
                when = _last_launched(config, stage, subject) if subject else launched
                cutoffs[subject] = when - _CRASH_CLOCK_GRACE if when is not None else None
            if _is_current_crash(path, cutoffs[subject]):
                current.append(path)
        if not current:
            continue
        provenance = (
            f"Stamped at or after duckbrain's most recent {stage} submission "
            f"({launched:%Y-%m-%d %H:%M}), so this is the run you are looking at, not a "
            "superseded attempt."
            if launched is not None
            else f"duckbrain has no {stage} submission logged for this project, so there "
            "is no superseded run this could be left over from."
        )
        issues.append(
            ConsistencyIssue(
                "tool-crash",
                severity="error",
                stage=stage,
                message=(
                    f"{tool} recorded {len(current)} crashed node(s) inside its own "
                    f"derivative, under `{root.name}/{stage}/`: "
                    f"{_examples([str(p.relative_to(root / stage)) for p in current], limit=2)}. "
                    f"**The job's exit code does not carry this.** A node {tool} runs on "
                    "the master thread can raise, have everything downstream of it "
                    "pruned, and still leave the workflow reporting success and exiting "
                    "0 — so neither the exit status nor a COMPLETED in the job monitor is "
                    f"evidence this run did what was asked. {provenance} Open the file: "
                    "it names the node and holds the traceback. Then check what the "
                    "derivative is actually missing before using it."
                ),
            )
        )
    return issues


def _check_holds(config: Config, *, survey: SurveyFn) -> list[ConsistencyIssue]:
    """A ``[holds]`` section that cannot be read, or that names units we don't have."""
    try:
        holds = project_holds(config)
    except HoldsError as exc:
        return [
            ConsistencyIssue(
                "holds", f"{exc} Nothing can be launched until this is fixed.", severity="error"
            )
        ]
    if not holds:
        return []
    matrix = survey()
    units = {(str(r["subject"]), str(r["session"])) for _, r in matrix.iterrows()}
    unmatched = unmatched_holds(holds, units)
    if not unmatched:
        return []
    return [
        ConsistencyIssue(
            "holds",
            f"[holds] names {', '.join(h.unit for h in unmatched)}, which this project does "
            "not have. If that is a misspelling, the unit it was meant for is not held.",
        )
    ]


def _check_unreviewed_conversions(config: Config, *, survey: SurveyFn) -> list[ConsistencyIssue]:
    """Units converted from a generated config in a project that asks for review.

    Only where ``require_reviewed_config`` is on. Elsewhere converting from a
    generated config is how the project works, and a standing notice about every
    unit would train people to skip the panel.
    """
    from .conversion import (
        is_unreviewed_config,
        requires_reviewed_config,
        resolve_dcm2bids_config_path,
    )

    try:
        if not requires_reviewed_config(config):
            return []
    except ValueError as exc:
        return [ConsistencyIssue("config-review", str(exc), severity="error", stage="converted")]
    units = sorted(
        f"sub-{subject}" + (f"/ses-{session}" if session else "")
        for subject, session in _units_with_output(survey, "converted")
        if is_unreviewed_config(resolve_dcm2bids_config_path(config["paths"], subject, session))
    )
    if not units:
        return []
    return [
        ConsistencyIssue(
            "config-review",
            f"{len(units)} unit(s) were converted from a config duckbrain generated and "
            f"nobody has reviewed: {_examples(units)}. Review them "
            "on the Conversion page.",
            stage="converted",
        )
    ]


def check_unstated_versions(config: Config) -> list[ConsistencyIssue]:
    """Container versions the project does not state, whose stages are refused.

    One line for the project, beside the cells' own. Not for a project with no
    config: it is not set up yet, and Setup writes them when it creates it.
    """
    from ..config import uses_tool

    code_dir = config.get("paths", {}).get("code_dir")
    if not code_dir or not (Path(code_dir) / "duckbrain.toml").exists():
        return []
    unset = [
        k
        for k, v in config.get("containers", {}).items()
        if not v and uses_tool(config, k.removesuffix("_version"))
    ]
    if not unset:
        return []
    listed = ", ".join(f"`{key}`" for key in sorted(unset))
    return [
        ConsistencyIssue(
            "unstated-versions",
            f"This project does not say which version it runs for {listed}, so those stages "
            "cannot be launched. The Pipeline page offers values and writes them into the project.",
        )
    ]


def check_consistency(
    config: Config, *, matrix: pd.DataFrame | None = None
) -> list[ConsistencyIssue]:
    """Run all provenance-consistency checks; return the flagged issues.

    Empty list means nothing inconsistent was found. Ordering is stable (tool
    crash record, holds, config review, unstated versions, config-vs-provenance,
    FS8/fMRIPrep pairing, version drift, MRIQC format, mixed provenance, recipe, staleness,
    presence, fieldmap PE direction, fieldmap intent) so the cockpit
    renders deterministically. The crash record goes first because the panel
    renders in list order and does not sort errors to the top, and it is the one
    finding that says every other line below it may be describing a run that did
    not happen.

    Pass *matrix* when the caller has already surveyed the project — the cockpit
    has, one line earlier, via ``survey_live``. Several checks below want the same
    completion matrix, and handing them the one that exists is the difference
    between one survey per render and five (`#42.3`, and :func:`_survey_once`
    for what that cost). Anything ``survey_live`` overlaid on it is additive:
    the base status columns these checks read are the surveyor's own, untouched.
    Omit it and the survey is taken here, once, and only if a check asks.
    """
    survey = _survey_once(config, matrix)
    issues: list[ConsistencyIssue] = []
    # Only the matrix consumers name the survey; the rest keep the plain
    # `(config)` signature that says they need nothing else.
    checks: tuple[Callable[[Config], list[ConsistencyIssue]], ...] = (
        _check_tool_crashes,
        partial(_check_holds, survey=survey),
        partial(_check_unreviewed_conversions, survey=survey),
        check_unstated_versions,
        _check_config_vs_provenance,
        _check_fs8_fmriprep_pairing,
        partial(_check_container_drift, survey=survey),
        _check_mriqc_format,
        _check_toolbox_drift,
        _check_matlab_drift,
        _check_duckbrain_drift,
        partial(_check_mixed_provenance, survey=survey),
        _check_recipe,
        _check_staleness,
        partial(_check_presence, survey=survey),
        _check_pe_direction,
        _check_fmap_intent,
    )
    for check in checks:
        try:
            issues.extend(check(config))
        except Exception:
            # A single check blowing up must not sink the whole panel.
            continue
    return issues
