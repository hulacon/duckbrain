"""Predict what a dcm2bids config will actually produce, for review before it runs.

The Conversion page asks a user to approve a *transformation* — these DICOM
series become those BIDS files — but the outputs only ever existed as
``custom_entities`` fragments inside the generated JSON. Reviewing a mapping
therefore meant simulating :func:`~duckbrain.core.dcm2bids_config.generate_config`
by hand. This module renders the other half so it can be shown next to the input.

**The plan is derived from the generated config, never re-derived from the series
list.** That is the whole design constraint, and it is the same stance
:func:`~duckbrain.core.dcm2bids_config.resolve_fmap_assignments` takes for the
fieldmap binding: a second, independent derivation of BIDS filenames would agree
with dcm2bids right up until one of them changed, and a preview that is subtly
wrong is worse than no preview — the user would have approved it. Everything here
reads the config dict that dcm2bids itself will consume, so the two cannot drift.

The one thing the config does not state outright is which *group* a
``B0FieldIdentifier`` refers to, since it carries the composed
``B0map_<group>_sub<X>ses<Y>`` string. That is recovered exactly rather than
guessed: the ``fmap`` descriptions pair each identifier with the description
``id`` it was built from (``fmap-epi-ap-<group>``), so the mapping is read back
out of the same artifact instead of being parsed out of the string — group names
can legitimately contain underscores (``se_epi_ap_foo_bar``), which would make
splitting the composed identifier ambiguous.

See ``docs/conversion-legibility.md`` for the design.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import TYPE_CHECKING

from . import bids_schema
from .conversion import CONFIG_NOTE_KEY
from .dcm2niix_probe import PE_FOR_DIR, SeriesProbe
from .dicom_inspect import (
    EMITTED_CLASSIFICATIONS,
    FieldmapDetection,
    SeriesInfo,
    is_complete_group,
)

if TYPE_CHECKING:
    from .dcm2bids_config import Dcm2BidsConfig, Description

# Classifications dcm2bids is *supposed* to leave behind. Everything else that
# goes unclaimed is worth surfacing: an anat whose suffix vocabulary didn't match
# used to vanish silently, which is exactly the failure this list must not hide.
_EXPECTED_DROPS = frozenset({"scout", "physio", "derived"})

# A datatype duckbrain *recognises* but cannot yet express. Naming the limit is
# the point: dropped with "classified unknown" reads as a naming problem the
# user could fix on the console, and they cannot.
#
# The fmap hint used to say gradient-echo fieldmaps were unsupported outright.
# They have been supported since `#19.6`, and the hint fires whenever *any* fmap
# series is dropped — so an unpaired half produced a message that was simply
# false, and told the user to stop expecting something duckbrain would have done.
# What actually strands a gradient-echo fieldmap now is a half it could not pair;
# pinned by tests/test_conversion_plan.py.
_UNSUPPORTED_HINT = {
    "fmap": (
        " A gradient-echo fieldmap needs both halves — the magnitude series and"
        " the phase-difference series that follows it, sharing a description. A"
        " half on its own cannot estimate a field, so the scans it would have"
        " corrected will be preprocessed without distortion correction."
    ),
}

# dcm2bids writes a sidecar beside each of these; the image is the representative.
# For diffusion it also writes the `.bval` and `.bvec` dcm2niix produced, by the
# same convention — its `move` step globs every companion of the source basename.
# So one planned image still stands for the whole set, and `PlannedFile` needs no
# extra field to say so.
_IMAGE_EXT = ".nii.gz"


@dataclass
class PlannedFile:
    """One BIDS file the config will produce.

    ``entities`` is the ``custom_entities`` string exactly as the config wrote
    it; ``filename`` and ``path`` reorder its tokens the way dcm2bids will (see
    :func:`_bids_filename`), so they state what lands on disk even when the
    config's order doesn't. ``path`` is relative to the BIDS root. ``fmap_group`` is the
    fieldmap group this file binds to — the pair that corrects it for a bold, or
    the pair it belongs to for a fieldmap — and is ``None`` when there is none.
    """

    series_number: int
    description: str
    datatype: str
    suffix: str
    entities: str
    filename: str
    path: str
    description_id: str
    fmap_group: str | None = None
    # Files in the source series directory. Zero means the plan predicts a file
    # dcm2bids cannot produce — an empty series directory reads as source data
    # by name, then converts to nothing. 0.43% of the LCNI corpus.
    source_file_count: int = -1

    @property
    def is_bold(self) -> bool:
        return self.datatype == "func" and self.suffix == "bold"


@dataclass
class DroppedSeries:
    """A series no description claims — dcm2bids will not convert it.

    ``expected`` marks the classifications that are *meant* to be left behind
    (scout, physio), so the unexpected ones can be reported louder without
    burying them in the routine noise.
    """

    series_number: int
    description: str
    classification: str
    expected: bool
    # Why something deliberately demoted this series, when something did. An
    # expected drop is otherwise reported only as a count, which is right for a
    # scout but not for a choice the project made on the user's behalf.
    reason: str = ""


@dataclass
class ConversionPlan:
    """Everything a config will and won't produce, for one session."""

    files: list[PlannedFile] = field(default_factory=list)
    dropped: list[DroppedSeries] = field(default_factory=list)

    @property
    def by_series(self) -> dict[int, list[PlannedFile]]:
        """Planned files indexed by source series number.

        A list per series rather than a single file: nothing in the config
        format stops two descriptions matching one ``SeriesNumber``, and a
        preview that silently showed only the last one would hide precisely the
        duplicate the collision check exists to catch.
        """
        out: dict[int, list[PlannedFile]] = {}
        for f in self.files:
            out.setdefault(f.series_number, []).append(f)
        return out

    def bolds_for_group(self, group: str | None) -> list[PlannedFile]:
        """Bold runs bound to ``group`` — the task↔fieldmap relation, one way round."""
        return [f for f in self.files if f.is_bold and f.fmap_group == group]

    def corrected_by(self, group: str | None) -> list[PlannedFile]:
        """Every scan ``group`` corrects — bolds *and* their SBRefs.

        Distinct from :meth:`bolds_for_group`, which answers the narrower
        "which runs". An SBRef is bound by :func:`~duckbrain.core.dcm2bids_config.
        generate_config` exactly as its BOLD is, and it is not a detail: fMRIPrep
        builds the BOLD reference from the SBRef when one exists, so an SBRef
        missing from this view reads as unbound when it is not.
        """
        return [
            f
            for f in self.files
            if f.datatype == "func" and f.suffix in ("bold", "sbref") and f.fmap_group == group
        ]


# The entity table the pinned dcm2bids (3.2.0, `utils/utils.py` in the image)
# reorders every filename against before writing it — `setDstFile` in its
# `acquisition.py`, on by default; duckbrain never passes
# `--do_not_reorder_entities`. Confirmed against the container's source
# 2026-08-17 (the check `#19.11` asked for). `sub`/`ses` lead the table, which
# is why composing them as a fixed prefix below is the same result.
_DCM2BIDS_ENTITY_ORDER = (
    "sample",
    "task",
    "tracksys",
    "acq",
    "ce",
    "trc",
    "stain",
    "rec",
    "dir",
    "run",
    "mod",
    "echo",
    "flip",
    "inv",
    "mt",
    "part",
    "proc",
    "hemi",
    "space",
    "split",
    "recording",
    "chunk",
    "seg",
    "res",
    "den",
    "label",
    "desc",
)


def _bids_filename(subject: str, session: str, entities: str, suffix: str) -> str:
    """Compose ``sub-X[_ses-Y][_<entities>]_<suffix>.nii.gz`` as dcm2bids will write it.

    The entity tokens are reordered against ``_DCM2BIDS_ENTITY_ORDER`` because
    that is what the tool itself does to every filename before writing: a
    hand-edited ``run-1_task-x`` comes out of dcm2bids as ``task-x_run-1``, so a
    preview that kept the config's order would promise a filename the tool won't
    write — and would miss the collision between two entity strings that differ
    only in order. The mirror is exact, quirks included: a repeated key
    last-wins, an unknown key (``foo-bar``) is appended after the known ones in
    the order it appeared, and a token that is not one ``key-value`` pair — a
    bare word, or a value containing ``-`` — is moved to the end beside the
    suffix. Those last two produce names the schema check below then refuses,
    which is the reporting path; quietly dropping them here would not be.
    """
    pairs: dict[str, str] = {}
    bare: list[str] = []
    for token in entities.split("_"):
        if not token:
            continue
        halves = token.split("-")
        if len(halves) == 2:
            pairs[halves[0]] = halves[1]
        else:
            bare.append(token)
    parts = [f"sub-{subject}"] if subject else []
    if session:
        parts.append(f"ses-{session}")
    parts.extend(f"{key}-{pairs.pop(key)}" for key in _DCM2BIDS_ENTITY_ORDER if key in pairs)
    parts.extend(f"{key}-{value}" for key, value in pairs.items())
    parts.extend(bare)
    parts.append(suffix)
    return "_".join(parts) + _IMAGE_EXT


def _entities_text(value: object) -> str:
    """``custom_entities`` as dcm2bids 3.2.0 reads it: a list is ``_``-joined.

    ``str()`` of a list rendered ``['acq-x', 'run-1']`` into the previewed
    filename, which then failed the BIDS pattern as a bogus invalid-filename.
    """
    if isinstance(value, list):
        return "_".join(str(v) for v in value)
    return "" if value is None else str(value)


def _entity_set(entities: str) -> frozenset[str]:
    """An entity string's ``key-value`` tokens, order ignored."""
    return frozenset(t for t in entities.split("_") if t)


def _b0_ids(value: object) -> list[str]:
    """A ``B0Field*`` value as a list: BIDS allows a string or a list of them."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v]
    return []


def _exact_series(pattern: object) -> int | None:
    """The one series a ``SeriesNumber`` criterion names, or None for a pattern."""
    if isinstance(pattern, bool):
        return None
    if isinstance(pattern, int):
        return pattern
    if isinstance(pattern, str) and pattern.strip().isdigit():
        return int(pattern)
    return None


def _matched_series(pattern: object, numbers: set[int]) -> set[int]:
    """The session series dcm2bids 3.2.0 would match with this ``SeriesNumber``.

    Its ``Sidecar.isLink``: a dict ``{"any": [...]}`` matches any of its
    patterns, and anything else is ``fnmatch(str(series), str(pattern))``. A
    hand-edited glob or ``any`` used to reach ``int()`` and end the preview
    with a ValueError or TypeError.
    """
    exact = _exact_series(pattern)
    if exact is not None:
        return {exact}
    if isinstance(pattern, dict):
        subs = pattern.get("any") if set(pattern) == {"any"} else None
        if not isinstance(subs, list):
            return set()
        return set().union(*(_matched_series(p, numbers) for p in subs))
    return {n for n in numbers if fnmatch(str(n), str(pattern))}


def _group_by_identifier(descriptions: list[Description]) -> dict[str, str]:
    """Map each composed ``B0map_…`` identifier back to its group name.

    Read off the ``fmap`` descriptions, which hold both halves: the ``id`` was
    built as ``fmap-epi-<dir>[-<group>]`` and ``B0FieldSource`` is the composed
    identifier. Exact by construction — no string splitting, so a group name
    containing an underscore stays unambiguous.
    """
    out: dict[str, str] = {}
    for d in descriptions:
        if d.get("datatype") != "fmap":
            continue
        identifiers = _b0_ids((d.get("sidecar_changes") or {}).get("B0FieldIdentifier"))
        if not identifiers:
            continue
        desc_id = str(d.get("id", ""))
        group = ""
        # 'fmap-epi-ap-<group>' for a pepolar half, 'fmap-phasediff-<group>' and
        # 'fmap-magnitude1-<group>' for the gradient-echo trio.
        for prefix in (
            "fmap-epi-ap",
            "fmap-epi-pa",
            "fmap-magnitude1",
            "fmap-magnitude2",
            "fmap-phasediff",
        ):
            if desc_id.startswith(prefix):
                group = desc_id[len(prefix) :].lstrip("-")
                break
        for identifier in identifiers:
            out[identifier] = group
    return out


def plan_conversion(
    config: Dcm2BidsConfig,
    series_list: list[SeriesInfo],
    subject: str = "",
    session: str = "",
) -> ConversionPlan:
    """Render a generated dcm2bids config into the files it will produce.

    Parameters
    ----------
    config : dict
        The config dict from
        :func:`~duckbrain.core.dcm2bids_config.generate_config` — the same object
        that gets written to ``dcm2bids_config.json`` and consumed by the tool.
    series_list : list[SeriesInfo]
        Classified series for this session, used to name the source of each
        planned file and to find the ones nothing claims.
    subject, session : str
        Bare labels (``"001"``, ``"02"``), matching
        :func:`~duckbrain.core.ingestion.sub_ses_relpath`.

    Returns
    -------
    ConversionPlan
        Planned files plus the series left unconverted.
    """
    descriptions = config.get("descriptions") or []
    group_by_id = _group_by_identifier(descriptions)
    desc_by_series = {s.series_number: s.description for s in series_list}
    files_by_series = {s.series_number: s.file_count for s in series_list}

    ses_dir = f"ses-{session}/" if session else ""
    sub_dir = f"sub-{subject}/" if subject else ""

    files: list[PlannedFile] = []
    claimed: set[int] = set()
    numbers = set(desc_by_series)

    for d in descriptions:
        criteria = d.get("criteria") or {}
        pattern = criteria.get("SeriesNumber")
        if pattern is None:
            # Every description generate_config emits matches on SeriesNumber.
            # A hand-edited config need not, and there is nothing to preview for
            # it — skip rather than invent a filename.
            continue
        # A glob or {"any": [...]} claims what it matches, but names no one
        # series to preview a file for.
        claimed |= _matched_series(pattern, numbers)
        series_number = _exact_series(pattern)
        if series_number is None:
            continue

        datatype = str(d.get("datatype", ""))
        suffix = str(d.get("suffix", ""))
        entities = _entities_text(d.get("custom_entities"))
        sidecar = d.get("sidecar_changes") or {}

        ids = _b0_ids(sidecar.get("B0FieldIdentifier")) or _b0_ids(sidecar.get("B0FieldSource"))
        fmap_group = next((group_by_id[i] for i in ids if i in group_by_id), None)

        filename = _bids_filename(subject, session, entities, suffix)
        files.append(
            PlannedFile(
                series_number=series_number,
                description=desc_by_series.get(series_number, ""),
                datatype=datatype,
                suffix=suffix,
                entities=entities,
                filename=filename,
                path=f"{sub_dir}{ses_dir}{datatype}/{filename}",
                description_id=str(d.get("id", "")),
                fmap_group=fmap_group,
                source_file_count=files_by_series.get(series_number, -1),
            )
        )

    dropped = [
        DroppedSeries(
            series_number=s.series_number,
            description=s.description,
            classification=s.classification,
            expected=s.classification in _EXPECTED_DROPS,
            reason=s.drop_reason,
        )
        for s in series_list
        if s.series_number not in claimed
    ]

    return ConversionPlan(files=files, dropped=dropped)


_DIR_ENTITY_RE = re.compile(r"(?:^|_)dir-([A-Za-z0-9]+)")


def _fmap_halves(
    plan: ConversionPlan, probes: dict[int, SeriesProbe] | None
) -> dict[str | None, dict[int, SeriesProbe]]:
    """Probed *pepolar* fieldmap halves per group, keyed by series number.

    Only files that are both planned as a fieldmap *and* were probed appear, so
    a session with no probes yields nothing and every check over this is skipped
    rather than guessing.

    ``suffix == "epi"`` is what restricts this to pepolar, and it is not a
    refinement — without it the only consumer is wrong. A gradient-echo fieldmap
    puts a magnitude series and its phase series in *one* group (see
    ``_group_by_identifier``), so this yields two entries that share a
    phase-encoding direction **by construction**: they are two reconstructions
    of one acquisition, not two traversals of k-space. "Opposing traversal" is
    not a property they can have, so testing them for it can only produce a
    false error — and it did, on every GRE session, which is 32 of the LCNI
    corpus's fieldmaps against the 22 pepolar ones the check is for. Pinned by
    ``test_a_gradient_echo_group_is_not_read_as_a_pepolar_pair``.
    """
    if not probes:
        return {}
    halves: dict[str | None, dict[int, SeriesProbe]] = {}
    for f in plan.files:
        probe = probes.get(f.series_number)
        if f.datatype != "fmap" or f.suffix != "epi" or probe is None:
            continue
        halves.setdefault(f.fmap_group, {})[f.series_number] = probe
    return halves


@dataclass
class PlanWarning:
    """One preflight finding about a plan.

    ``severity`` is ``"error"`` (the conversion will lose data), ``"warning"``
    (probably wrong, worth a look) or ``"info"`` (a legitimate choice worth
    seeing stated). ``series`` lists the DICOM series numbers involved so a GUI
    can point at the rows.
    """

    kind: str
    severity: str
    message: str
    series: list[int] = field(default_factory=list)


def plan_warnings(
    plan: ConversionPlan,
    fieldmaps: FieldmapDetection | None = None,
    probes: dict[int, SeriesProbe] | None = None,
) -> list[PlanWarning]:
    """Preflight a plan: what will go wrong, or is worth confirming, before submitting.

    Reports; never repairs. That is `TODO` ``#5``'s standing rule — a bad guess
    made *visible* is the job, and quietly rewriting a mapping here would be the
    silently-degrading behavior ``CLAUDE.md`` forbids.

    ``probes`` is what dcm2niix says about each series, keyed on series number
    (:func:`~duckbrain.core.dcm2niix_probe.by_series_number`). Optional, and its
    absence costs only the phase-encoding checks — everything else reads the
    plan. Callers that can afford the ~0.5 s should pass it: the phase-encoding
    direction is the one thing in a fieldmap plan that duckbrain otherwise takes
    entirely on the operator's word.

    Ordered most severe first, so a caller can render them as-is.
    """
    out: list[PlanWarning] = []

    # --- Empty source: a planned file whose series directory holds no DICOM.
    # An empty directory still classifies by name ("mprage" -> anat) and gets a
    # description, so the plan predicts a file — but dcm2bids finds nothing to
    # convert and exits 0, and the table of inputs looks complete. This is the
    # one failure a preview of *outputs* can't show without checking the source.
    for f in sorted(plan.files, key=lambda f: f.series_number):
        if f.source_file_count == 0:
            out.append(
                PlanWarning(
                    kind="empty-source",
                    severity="error",
                    message=(
                        f"Series {f.series_number} `{f.description}` is planned as "
                        f"`{f.path}`, but its directory holds no DICOM files. "
                        "dcm2bids will convert nothing for it and report success — "
                        "the file will simply be absent."
                    ),
                    series=[f.series_number],
                )
            )

    # --- Collisions: two descriptions writing the same file. dcm2bids writes one
    # and the other is simply lost, which is invisible in a table of inputs.
    by_path: dict[str, list[PlannedFile]] = {}
    for f in plan.files:
        by_path.setdefault(f.path, []).append(f)
    for path, hits in sorted(by_path.items()):
        if len(hits) > 1:
            nums = sorted(h.series_number for h in hits)
            out.append(
                PlanWarning(
                    kind="collision",
                    severity="error",
                    message=(
                        f"{len(hits)} series map to the same file `{path}` "
                        f"(series {', '.join(str(n) for n in nums)}). Only one "
                        "will be written — give them distinct task or run values."
                    ),
                    series=nums,
                )
            )

    # --- Filenames the BIDS schema does not recognise. dcm2bids writes whatever
    # the config composes — its only reaction to an unknown entity is a log line
    # — but every BIDS app *indexes* by these patterns, so a nonconforming file
    # converts fine and then does not exist as far as fMRIPrep or MRIQC are
    # concerned, and the validator flags it after the job already ran. Checked
    # on the reordered path (`_bids_filename`), so a wrong *order* alone is
    # never reported — dcm2bids fixes that itself. Generated configs compose
    # from sanitized labels and schema suffixes (zero findings across 268
    # LCNI-corpus + mmmsourcedata sessions, 3162 planned files, measured
    # 2026-08-17), so what this catches in practice
    # is the hand-edited JSON override. Only a subject-rooted path can conform;
    # plans built without a subject label (tests, mostly) skip rather than
    # drown in findings about a prefix no caller composed.
    for f in sorted(plan.files, key=lambda f: f.series_number):
        if not f.path.startswith("sub-") or bids_schema.conforms(f.path):
            continue
        out.append(
            PlanWarning(
                kind="invalid-filename",
                severity="error",
                message=(
                    f"Series {f.series_number} `{f.description}` is planned as "
                    f"`{f.path}`, which matches no filename pattern in the BIDS "
                    f"schema (BIDS {bids_schema.bids_version()}). dcm2bids will "
                    "write the file anyway, but BIDS tools index by these "
                    "patterns — fMRIPrep and MRIQC would never see it, and the "
                    "dataset fails validation. Check the entities and suffix; a "
                    "hand-edited `custom_entities` is the usual cause."
                ),
                series=[f.series_number],
            )
        )

    # --- Pepolar pairs that don't oppose. A pepolar fieldmap estimates the field
    # from two acquisitions traversed in *opposite* directions; two halves with
    # the same phase-encoding direction carry the same distortion and estimate
    # nothing. dcm2bids converts them happily, fMRIPrep accepts the pair, and the
    # correction it computes is meaningless — so this is an error, not a warning.
    #
    # Orientation-free, unlike the ``dir-`` label check below: it asks only that
    # the two signs differ on a shared axis, so it holds for an oblique or
    # coronal acquisition where the AP/PA convention does not.
    # Unbound (None) groups sort first: a plan mixing them with named groups
    # made sorted() compare None with str and raise TypeError.
    for group, halves in sorted(
        _fmap_halves(plan, probes).items(), key=lambda kv: (kv[0] is not None, kv[0] or "")
    ):
        directions = {half: probe.phase_encoding_direction for half, probe in halves.items()}
        if len(directions) < 2 or "" in directions.values():
            continue
        axes = {d[0] for d in directions.values()}
        if len(axes) > 1:
            out.append(
                PlanWarning(
                    kind="pe-orthogonal",
                    severity="warning",
                    message=(
                        f"The halves of fieldmap group **{group or '(unnamed)'}** were "
                        f"acquired along different axes "
                        f"({', '.join(f'`{d}`' for d in sorted(set(directions.values())))}). "
                        "A pepolar pair traverses one axis in opposing directions. "
                        "fMRIPrep's 3dQwarp path refuses this pair outright (sdcflows: "
                        "'Cannot handle orthogonal PE encodings'); check that the "
                        "right series are grouped."
                    ),
                    series=sorted(halves),
                )
            )
            continue
        if len(set(directions.values())) > 1:
            continue
        nums = sorted(f for f in halves)
        out.append(
            PlanWarning(
                kind="pe-collinear",
                severity="error",
                message=(
                    f"Both halves of fieldmap group **{group or '(unnamed)'}** were "
                    f"acquired with phase encoding `{next(iter(directions.values()))}`. "
                    "A pepolar pair has to traverse k-space in opposing directions; "
                    "these two carry the same distortion, so the field estimated "
                    "from them is meaningless and the runs bound to this group "
                    "would be *mis*-corrected rather than left alone."
                ),
                series=nums,
            )
        )

    # --- Half pairs: a group missing one of its two halves cannot be used for
    # distortion correction. detect_fieldmaps already warns; repeated here so
    # everything blocking a good conversion is in one panel.
    #
    # Completeness is `is_complete_group` and nothing else. Testing ap/pa
    # membership here instead read *every* gradient-echo group as a half pair —
    # a {magnitude, phasediff} group has neither key — so each one was reported
    # as unusable while its runs were in fact bound to it. That predicate exists
    # to be the single answer to "is this group usable"; the GUI's completeness
    # check had already been moved onto it and this call site had not.
    if fieldmaps is not None:
        for group, dirs in sorted(fieldmaps.groups.items()):
            if is_complete_group(dirs):
                continue
            label = group or "(unnamed)"
            # Name the halves the flavour actually needs: a pepolar pair is two
            # phase-encoding directions, a gradient-echo one is two series.
            needs = (
                "both a magnitude and a phase series"
                if {"magnitude", "phasediff"} & set(dirs)
                else "both AP and PA"
            )
            out.append(
                PlanWarning(
                    kind="half-pair",
                    severity="warning",
                    message=(
                        f"Fieldmap group **{label}** has only "
                        f"{', '.join(sorted(dirs)).upper()} — a pair needs {needs}, "
                        "so this group can't correct anything and isn't offered "
                        "for binding."
                    ),
                    series=sorted(dirs.values()),
                )
            )

    # --- The ``dir-`` label against what the scanner actually did. Everything
    # duckbrain knows about AP vs PA comes from the ``_ap``/``_pa`` token in the
    # operator's series name: the raw tag ``InPlanePhaseEncodingDirection`` gives
    # ROW/COL with no polarity, and on XA30 it is absent altogether. dcm2niix
    # resolves the sign, so this is the first point where the guess can be
    # checked. `consistency._check_pe_direction` asks the same question of
    # the emitted sidecars; asking it here is what makes the answer actionable,
    # since after conversion the mislabelled pair has already been written.
    #
    # A mismatch is reported, never repaired — forcing the sidecar to match the
    # name is what duckbrain used to do, and it can only lose information.
    #
    # Diffusion is checked on the same footing: its `dir-` label comes from the
    # same name token and is the only thing telling four acquisitions of one
    # sequence apart. What a wrong one costs differs, though, so the consequence
    # clause below is per-datatype rather than one sentence that is false half the
    # time — nothing corrects from a dwi's `dir-` label.
    _PE_CONSEQUENCE = {
        "fmap": (
            "Check before converting: a mis-signed direction applies distortion "
            "correction backwards rather than skipping it."
        ),
        "dwi": (
            "Check before converting: `dir-` is the only thing that tells this "
            "session's diffusion acquisitions apart, so a wrong one mislabels the "
            "file — and misleads anything that later pairs them for distortion "
            "correction."
        ),
    }
    for f in sorted(plan.files, key=lambda f: f.series_number):
        probe = (probes or {}).get(f.series_number)
        match = _DIR_ENTITY_RE.search(f.entities)
        if probe is None or f.datatype not in _PE_CONSEQUENCE or not match:
            continue
        expected_pe = PE_FOR_DIR.get(match.group(1).upper())
        actual = probe.phase_encoding_direction
        if expected_pe is None or not actual or actual == expected_pe:
            continue
        out.append(
            PlanWarning(
                kind="pe-direction",
                severity="warning",
                message=(
                    f"Series {f.series_number} `{f.description}` is planned as "
                    f"`{f.filename}`, but dcm2niix reads its phase encoding as "
                    f"`{actual}` where `dir-{match.group(1)}` implies `{expected_pe}`. "
                    "Either the series is named for the wrong direction, or it "
                    "isn't an axial acquisition — the label convention assumes "
                    f"one. {_PE_CONSEQUENCE[f.datatype]}"
                ),
                series=[f.series_number],
            )
        )

    # --- An SBRef whose BOLD isn't being written. The SBRef exists to be that
    # run's reference volume, so on its own it references nothing: fMRIPrep has
    # no bold to attach it to and it sits in func/ looking like data. Reachable
    # only by skipping the bold and not the sbref, which the table makes easy
    # because they are two rows — so name the second row rather than quietly
    # tidying up, which would be duckbrain deciding what the user meant.
    # Matched on the entity string, which is what makes a BOLD and its SBRef one
    # run: generate_config composes both from the same (task, acq, run), so they
    # agree exactly or they are not a pair. Diffusion is the same shape one datatype
    # over — `_disambiguate_dwi` hands a reference its volume series' `run-`
    # precisely so this comparison stays exact — so the check is keyed on each
    # datatype's main suffix rather than hardcoding `func`/`bold`.
    for datatype, main in (("func", "bold"), ("dwi", "dwi")):
        # As sets of key-value tokens: a hand-edited custom_entities may name
        # the same entities in another order, which is the same run.
        main_entities = {
            _entity_set(f.entities)
            for f in plan.files
            if f.datatype == datatype and f.suffix == main
        }
        orphans = [
            f
            for f in sorted(plan.files, key=lambda f: f.series_number)
            if f.datatype == datatype
            and f.suffix == "sbref"
            and _entity_set(f.entities) not in main_entities
        ]
        for f in orphans:
            out.append(
                PlanWarning(
                    kind="orphan-sbref",
                    severity="warning",
                    message=(
                        f"Series {f.series_number} `{f.description}` will be written as "
                        f"`{f.filename}`, but no {main.upper()} run is being written for "
                        f"`{f.entities}`. An SBRef is the reference volume *for* a run — "
                        "on its own it corrects and references nothing. Untick `convert` "
                        "for it too, unless you meant to keep it."
                    ),
                    series=[f.series_number],
                )
            )

    # --- Series nothing claims. Unexpected ones first: an anat whose suffix
    # vocabulary didn't match is a real bug and looks exactly like a scout here.
    #
    # A drop carrying a `reason` is excluded: something *chose* it — the ND
    # policy, or the user unticking `convert` — and the loop below states it as a
    # note. Without this an ND-demoted anat was reported twice, once as a warning
    # saying nothing claimed it and once as the note explaining what did, and a
    # deliberately skipped run would nag on every rerun of a reviewed session.
    unexpected = [d for d in plan.dropped if not d.expected and not d.reason]
    for d in unexpected:
        out.append(
            PlanWarning(
                kind="dropped",
                severity="warning",
                message=(
                    f"Series {d.series_number} `{d.description}` "
                    f"(classified *{d.classification or 'unknown'}*) matches no "
                    "description and will not be converted."
                    + _UNSUPPORTED_HINT.get(d.classification, "")
                ),
                series=[d.series_number],
            )
        )

    # --- Bolds with no distortion correction, when a usable pair exists. A
    # deliberate 'none' looks identical, so this states the outcome rather than
    # calling it wrong.
    complete = (
        [g for g, dirs in fieldmaps.groups.items() if is_complete_group(dirs)]
        if fieldmaps is not None
        else []
    )
    if complete:
        uncorrected = [f for f in plan.files if f.is_bold and f.fmap_group is None]
        if uncorrected:
            nums = sorted(f.series_number for f in uncorrected)
            out.append(
                PlanWarning(
                    kind="uncorrected",
                    severity="info",
                    message=(
                        f"{len(uncorrected)} bold run(s) will be written with no "
                        "`B0FieldSource`, so fMRIPrep will preprocess them "
                        "without distortion correction, even though this session "
                        "has a usable fieldmap pair. Intentional if you set the "
                        "binding to `none`."
                    ),
                    series=nums,
                )
            )

    # --- Drops somebody chose, rather than drops the data implies. These are
    # expected, so the count below would swallow them — but a scout the scanner
    # produced and a reconstruction the project picked between are not the same
    # kind of "expected", and only one of them is a decision the user may want to
    # revisit. The kind is not `nd-duplicate`: the ND policy was the first thing
    # to set a reason, not the only one — an unticked `convert` box arrives here
    # too, and a label naming one source misreads every other.
    for d in sorted(plan.dropped, key=lambda d: d.series_number):
        if not d.reason:
            continue
        out.append(
            PlanWarning(
                kind="deliberate-drop",
                severity="info",
                message=(
                    f"Series {d.series_number} `{d.description}` will not be converted: {d.reason}."
                ),
                series=[d.series_number],
            )
        )

    expected = [d for d in plan.dropped if d.expected]
    if expected:
        out.append(
            PlanWarning(
                kind="dropped",
                severity="info",
                message=(
                    f"{len(expected)} series left unconverted as expected "
                    f"({', '.join(sorted({d.classification for d in expected}))})."
                ),
                series=sorted(d.series_number for d in expected),
            )
        )

    return out


# --- Reading a hand-edited config back into the table -----------------------
# The table is *lossy* relative to the config: criteria beyond SeriesNumber,
# arbitrary sidecar_changes, custom description ids and dcm2bids' own options
# have no column. That is exactly why this is an explicit, one-shot import rather
# than continuous two-way sync — a round trip that ran on every keystroke would
# drop those silently, which is the failure mode this codebase keeps refusing.
# Here the loss is *reported*, and the user decides.

_ENTITY_RE = re.compile(r"(?:^|_)(task|run)-([A-Za-z0-9]+)")

# Everything the table can express. Anything else in a description is loss.
_KNOWN_DESC_KEYS = frozenset(
    {"id", "datatype", "suffix", "criteria", "custom_entities", "sidecar_changes"}
)
_KNOWN_SIDECAR_KEYS = frozenset(
    {"TaskName", "B0FieldIdentifier", "B0FieldSource", "PhaseEncodingDirection"}
)


@dataclass
class ConfigImport:
    """A hand-edited config expressed in the conversion table's terms.

    ``unrepresentable`` lists, in plain sentences, everything the table has no
    column for. It is the point of the whole exercise: an import that quietly
    discarded a custom ``criteria`` would be worse than refusing to import.
    """

    task_by_series: dict[int, str] = field(default_factory=dict)
    run_by_series: dict[int, int | None] = field(default_factory=dict)
    group_by_series: dict[int, str | None] = field(default_factory=dict)
    unrepresentable: list[str] = field(default_factory=list)
    # Series present in the session that no description claims — the config's
    # native spelling of "not converted", and what the `convert` column reads
    # back. Restricted to the convertible classifications, because a scout is
    # unclaimed in every config ever generated and unticking its box would say
    # nothing. Without this a reviewed skip silently re-ticked itself on reload
    # while the *saved* config still omitted the series, so the table promised a
    # file the conversion would not write.
    skipped_series: set[int] = field(default_factory=set)


def read_config_into_table(config: Dcm2BidsConfig, series_list: list[SeriesInfo]) -> ConfigImport:
    """Parse a dcm2bids config back into per-series task / run / fieldmap values.

    The inverse of what the Conversion Plan table generates, as far as the table
    can go. Entities are read from ``custom_entities`` (the same string
    :func:`plan_conversion` renders into a filename) and the fieldmap group from
    the composed ``B0map_…`` identifier, so both stay consistent with the plan.
    """
    out = ConfigImport()
    descriptions = config.get("descriptions") or []
    group_by_id = _group_by_identifier(descriptions)
    _classification = {s.series_number: s.classification for s in series_list}

    for key in sorted(set(config) - {"descriptions", CONFIG_NOTE_KEY}):
        out.unrepresentable.append(
            f"top-level `{key}` is kept in the JSON but has no column in the table"
        )

    numbers = {s.series_number for s in series_list}
    named: set[int] = set()
    claimed: set[int] = set()
    for d in descriptions:
        criteria = d.get("criteria") or {}
        pattern = criteria.get("SeriesNumber")
        label = d.get("id") or "(unnamed description)"
        if pattern is None:
            out.unrepresentable.append(
                f"`{label}` does not match on SeriesNumber, so it has no table row"
            )
            continue
        claimed |= _matched_series(pattern, numbers)
        maybe_series = _exact_series(pattern)
        if maybe_series is None:
            out.unrepresentable.append(
                f"`{label}` matches SeriesNumber `{pattern}`, a pattern rather than one "
                "series, so it has no table row"
            )
            continue
        series_number = maybe_series
        named.add(series_number)

        # EchoNumber is duckbrain's own: the GRE emitter splits one magnitude
        # series into magnitude1/magnitude2 by echo (dcm2bids_config's
        # `_gre_fmap_descriptions`), and the table regenerates exactly that from
        # the series. Flagging it warned on every reloaded GRE config duckbrain
        # had written itself.
        allowed = {"SeriesNumber"}
        if d.get("datatype") == "fmap" and d.get("suffix") in ("magnitude1", "magnitude2"):
            allowed.add("EchoNumber")
        extra_criteria = sorted(set(criteria) - allowed)
        if extra_criteria:
            out.unrepresentable.append(f"`{label}` also matches on {', '.join(extra_criteria)}")
        extra_keys = sorted(set(d) - _KNOWN_DESC_KEYS)
        if extra_keys:
            out.unrepresentable.append(f"`{label}` sets {', '.join(extra_keys)}")

        # A description states a datatype/suffix, and the table's Type column is
        # not seeded from it — Type comes from `classify_series`, which the import
        # runs downstream of and cannot reach. So a config disagreeing with how
        # duckbrain classified a series loses that disagreement on regeneration,
        # and silently: the table would show duckbrain's datatype under a banner
        # saying the JSON had loaded. Reported instead, naming the control that
        # makes the change stick. (`func`+`sbref` is the sbref classification;
        # every other datatype names itself.)
        want = str(d.get("datatype", ""))
        if want == "func" and str(d.get("suffix", "")) == "sbref":
            want = "sbref"
        got = _classification.get(series_number)
        if want and got and want != got:
            out.unrepresentable.append(
                f"`{label}` converts series {series_number} as `{want}` but duckbrain "
                f"reads it as `{got}`, and the table keeps `{got}`. Set the Type "
                "column to make the change stick."
            )

        sidecar = d.get("sidecar_changes") or {}
        extra_sidecar = sorted(set(sidecar) - _KNOWN_SIDECAR_KEYS)
        if extra_sidecar:
            out.unrepresentable.append(f"`{label}` sets sidecar_changes {', '.join(extra_sidecar)}")

        entities = dict(_ENTITY_RE.findall(_entities_text(d.get("custom_entities"))))
        if "task" in entities:
            out.task_by_series[series_number] = entities["task"]
        run = entities.get("run")
        out.run_by_series[series_number] = int(run) if run is not None and run.isdigit() else None

        ids = _b0_ids(sidecar.get("B0FieldIdentifier")) or _b0_ids(sidecar.get("B0FieldSource"))
        if len(ids) > 1:
            out.unrepresentable.append(
                f"`{label}` lists {len(ids)} fieldmap identifiers; the table holds one group"
            )
        out.group_by_series[series_number] = next(
            (group_by_id[i] for i in ids if i in group_by_id), None
        )

    # Every series a description names, not only those with a task: an anat,
    # fmap or dwi description for a series this session lacks went unreported.
    for series_number in sorted(named - numbers):
        out.unrepresentable.append(
            f"series {series_number} is named in the config but not in this session"
        )

    out.skipped_series = {
        s.series_number
        for s in series_list
        if s.classification in EMITTED_CLASSIFICATIONS and s.series_number not in claimed
    }

    return out
