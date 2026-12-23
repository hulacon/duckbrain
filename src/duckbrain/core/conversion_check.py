"""What a converted ``_bold`` file is, not just that it exists.

The Converted grade counts NIfTIs per datatype against the reviewed config, so
the wrong image under a BOLD name fills its slot and the unit reads complete.
That happened: the scanner operator stopped runs by hand, each left a partial
last volume, and dcm2niix writes a partial volume as a separate 3D image with
``SeriesNumber`` + 1000 and the run's own ``SeriesDescription``. A config that
matches on the description then has two acquisitions for one entry.

:func:`check_unit` opens the files. It runs once, at the end of the conversion
job, and its result is saved to ``<log_dir>/conversion_checks/``. The Status
board re-surveys every 30 s, so it never opens an image: :func:`unit_state`
reads the saved result and trusts it only while every file it judged has the
size and modification time recorded with it. ``python -m
duckbrain.core.conversion_check project`` (and the board's outcome-checks button)
covers units converted before the check existed, or outside duckbrain.

**Failures and notes.** A failure makes the unit grade partial, so it must be
something no correct conversion produces. Everything with a legitimate reading
(a run skipped on purpose, an SBRef never acquired, a sidecar with no
``SeriesNumber``) is a note: saved and printed, never graded.
``docs/sanity-checks.md`` has the reason for each.

**Unchecked is not passed.** Without a current result the unit keeps the grade
its file count earns, and the board says it has not been checked.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zlib import error as ZlibError

from .fileio import atomic_write_text
from .ingestion import nii_glob, sub_ses_relpath

if TYPE_CHECKING:
    from ..config import Config

#: What the job reads as "the check ran and the unit failed it". Neither 1 nor 2,
#: which are a Python traceback and a bad command line: a check that could not
#: run says nothing about the conversion.
EXIT_FAILED = 3
#: Bumped when a rule changes, so results saved under the old rules read as
#: unchecked instead of answering a question they were never asked.
RESULT_VERSION = 1
DEFAULT_MIN_VOLUMES = 2

#: dcm2niix adds this to the SeriesNumber of a partial volume it splits off
#: (nii_dicom.cpp, issue 742; Siemens only, from the ICE dimensions).
SPLIT_OFFSET = 1000

PASSED = "passed"
FAILED = "failed"
UNCHECKED = "unchecked"
#: The unit has no BOLD or SBRef, so there is nothing to check.
NOTHING = "nothing"

#: ``[image size, image mtime, sidecar size, sidecar mtime]``.
Stamp = list[int]


@dataclass(frozen=True)
class Finding:
    """One thing wrong (or worth knowing), and the files it is about."""

    rule: str
    files: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class CheckResult:
    """One unit's saved check: the verdict, and exactly what it was made from."""

    checked_at: str
    min_volumes: int
    intended: tuple[int, ...]
    files: dict[str, Stamp]
    failures: tuple[Finding, ...]
    notes: tuple[Finding, ...]
    version: int = RESULT_VERSION


@dataclass(frozen=True)
class CheckState:
    """What the board may say about a unit now. ``status`` is one of
    :data:`PASSED`, :data:`FAILED`, :data:`UNCHECKED`, :data:`NOTHING`."""

    status: str
    failures: tuple[Finding, ...] = ()
    notes: tuple[Finding, ...] = ()
    checked_at: str = ""
    #: A result exists, but the files (or the config) have changed since.
    stale: bool = False


# ---- settings and inputs ----------------------------------------------------


def min_bold_volumes(config: Config) -> int:
    """``[conversion] min_bold_volumes``. Raises on anything but a whole number >= 1."""
    value = (config.get("conversion") or {}).get("min_bold_volumes", DEFAULT_MIN_VOLUMES)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"[conversion] min_bold_volumes = {value!r} must be a whole number, 1 or more."
        )
    return value


def results_dir(config: Config) -> Path:
    """``<log_dir>/conversion_checks``: shared, and beside the job logs."""
    from .pipeline import _resolve_log_dir

    return Path(_resolve_log_dir(config)) / "conversion_checks"


def result_path(directory: str | Path, subject: str, session: str) -> Path:
    unit = f"sub-{subject}" + (f"_ses-{session}" if session else "")
    return Path(directory) / f"{unit}.json"


def read_descriptions(path: str | Path) -> list[dict[str, Any]] | None:
    """A dcm2bids config's descriptions, or ``None`` when it cannot be read.

    Valid JSON is not necessarily a config: a list or a string has no ``.get``,
    and that AttributeError used to end the whole survey.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    descriptions = data.get("descriptions") if isinstance(data, dict) else None
    if not isinstance(descriptions, list):
        return []
    return [d for d in descriptions if isinstance(d, dict)]


def func_images(bids_dir: str | Path, subject: str, session: str) -> list[Path]:
    """The unit's BOLDs and SBRefs, the only files this check judges."""
    func = Path(bids_dir) / sub_ses_relpath(subject, session) / "func"
    return [*nii_glob(func, "*_bold"), *nii_glob(func, "*_sbref")]


def _sidecar_path(image: Path) -> Path:
    return image.with_name(image.name.split(".")[0] + ".json")


def _stamp(image: Path) -> Stamp:
    st = image.stat()
    try:
        side = _sidecar_path(image).stat()
        return [st.st_size, st.st_mtime_ns, side.st_size, side.st_mtime_ns]
    except OSError:
        return [st.st_size, st.st_mtime_ns, 0, 0]


def _stamps(images: Iterable[Path]) -> dict[str, Stamp]:
    out = {}
    for image in images:
        try:
            out[image.name] = _stamp(image)
        except OSError:  # deleted between the listing and here
            continue
    return out


def _intended_series(descriptions: list[dict[str, Any]] | None) -> tuple[int, ...]:
    """The series the config names outright as BOLD runs.

    Only exact ``SeriesNumber`` criteria: a ``SeriesDescription`` pattern does not
    say which series, or how many, the author meant.
    """
    from .conversion_plan import _exact_series

    found = set()
    for d in descriptions or []:
        if (d.get("datatype"), d.get("suffix")) != ("func", "bold"):
            continue
        criteria = d.get("criteria")
        number = _exact_series(criteria.get("SeriesNumber")) if isinstance(criteria, dict) else None
        if number is not None:
            found.add(number)
    return tuple(sorted(found))


# ---- the check --------------------------------------------------------------

#: Entities naming a part of one acquisition, or another reconstruction of it.
#: Several files from one series that differ only here are correct: an echo each,
#: magnitude and phase, a relabelled copy.
_SAME_ACQUISITION = ("echo", "part", "rec")


def _acquisition(name: str, drop: Sequence[str] = _SAME_ACQUISITION) -> frozenset[str]:
    """A filename's (or ``custom_entities``') entities without *drop* and sub/ses."""
    tokens = name.split(".")[0].split("_")
    return frozenset(t for t in tokens if "-" in t and t.split("-")[0] not in ("sub", "ses", *drop))


def _read_sidecar(image: Path) -> dict[str, Any]:
    try:
        data = json.loads(_sidecar_path(image).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _dimensions(images: list[Path], min_volumes: int) -> list[Finding]:
    """BOLDs that are not a time series. Reads headers only.

    An ``OSError`` that is not about the file's contents (no permission, an I/O
    error) propagates: that is a check that could not run, not a bad image.
    """
    from gzip import BadGzipFile

    import nibabel as nib
    from nibabel.filebasedimages import ImageFileError

    out = []
    for image in images:
        try:
            loaded: Any = nib.load(str(image))
            shape = tuple(int(n) for n in loaded.shape)
        except (ImageFileError, BadGzipFile, EOFError, ZlibError, ValueError) as exc:
            out.append(
                Finding("dimensions", (image.name,), f"{image.name} is not a readable image: {exc}")
            )
            continue
        size = " x ".join(map(str, shape))
        if len(shape) != 4:
            why = f"is {len(shape)}D ({size}). A BOLD run is 4D."
        elif shape[3] < min_volumes:
            why = f"has {shape[3]} volume(s) ({size}). A BOLD run needs at least {min_volumes}."
        else:
            continue
        out.append(Finding("dimensions", (image.name,), f"{image.name} {why}"))
    return out


def _split_series(
    numbers: dict[str, int],
    sidecars: dict[str, dict[str, Any]],
    known: set[int],
    scanned: set[int],
) -> tuple[list[Finding], list[Finding]]:
    """BOLDs that are a fragment dcm2niix split off another series.

    The number alone proves nothing. Philips counts 101, 201, ... 1101, so its
    series 1101 always has a "parent" 101. What settles it: the scanner has no
    series of that number (*scanned*), or dcm2niix marked the image derived
    (``RawImage: false``, which it sets on exactly these), or the scanner is a
    Siemens, which numbers from 1 and is the only make dcm2niix splits this way.
    """
    failures: list[Finding] = []
    notes: list[Finding] = []
    for name, number in numbers.items():
        parent = number - SPLIT_OFFSET
        maker = str(sidecars[name].get("Manufacturer") or "").lower()
        siemens = maker.startswith("siemens")
        if parent < 1 or number in scanned or (maker and not siemens):
            continue
        derived = sidecars[name].get("RawImage") is False
        if parent in known and (siemens or derived or scanned):
            failures.append(
                Finding(
                    "split-series",
                    (name,),
                    f"{name} is a fragment of series {parent}, not a run of its own. "
                    f"dcm2niix splits off an incomplete last volume and numbers it "
                    f"{number} ({parent} + {SPLIT_OFFSET}).",
                )
            )
        else:
            notes.append(
                Finding(
                    "split-series",
                    (name,),
                    f"{name} has SeriesNumber {number}, which could be a fragment of series "
                    f"{parent}. There is not enough here to tell.",
                )
            )
    return failures, notes


def _duplicates(numbers: dict[str, int], suffix: str) -> list[Finding]:
    """Files of one suffix that come from one series and claim to be different runs."""
    by_series: dict[int, list[str]] = {}
    for name, number in numbers.items():
        by_series.setdefault(number, []).append(name)
    return [
        Finding(
            "duplicate-series",
            tuple(sorted(names)),
            f"{' and '.join(sorted(names))} all come from series {number}. "
            f"One series is one {suffix} run.",
        )
        for number, names in sorted(by_series.items())
        if len({_acquisition(n) for n in names}) > 1
    ]


def _pairing(
    bolds: list[Path], sbrefs: list[Path], descriptions: list[dict[str, Any]] | None
) -> tuple[list[Finding], list[Finding]]:
    """SBRefs and BOLDs with no partner of the same entities.

    A failure only when the config asks for both under exactly those entities, so
    the missing one was intended. Otherwise a note: an SBRef may never have been
    acquired, and its run may have been skipped.
    """
    drop = ("echo", "part")
    wanted: dict[str, set[frozenset[str]]] = {"bold": set(), "sbref": set()}
    for d in descriptions or []:
        entities = d.get("custom_entities")
        if d.get("datatype") == "func" and d.get("suffix") in wanted and isinstance(entities, str):
            wanted[str(d["suffix"])].add(_acquisition(entities, drop))

    have = {
        "bold": {p.name: _acquisition(p.name, drop) for p in bolds},
        "sbref": {p.name: _acquisition(p.name, drop) for p in sbrefs},
    }
    failures: list[Finding] = []
    notes: list[Finding] = []
    for mine, other in (("sbref", "bold"), ("bold", "sbref")):
        if mine == "bold" and not sbrefs:
            continue  # a study without SBRefs, not one missing them
        partners = set(have[other].values())
        for name, entities in have[mine].items():
            if entities in partners:
                continue
            intended = entities in wanted[mine] and entities in wanted[other]
            message = f"{name} has no {other} with the same entities" + (
                ", and the reviewed config asks for both." if intended else "."
            )
            (failures if intended else notes).append(Finding("pairing", (name,), message))
    return failures, notes


def _scanner_series(dicom_dir: str | Path | None) -> dict[int, str]:
    """``{series number: description}`` from the DICOM folder names. Opens nothing."""
    import re

    if not dicom_dir:
        return {}
    try:
        names = [e.name for e in os.scandir(dicom_dir) if e.is_dir()]
    except OSError:
        return {}
    matches = (re.match(r"^Series_(\d+)_(.*)$", n) for n in names)
    return {int(m.group(1)): m.group(2) for m in matches if m}


def _unconverted_bold(scanner: dict[int, str], converted: set[int]) -> list[Finding]:
    """BOLD series with no BIDS file. A note: leaving one out is often deliberate."""
    from .dicom_inspect import SeriesInfo, classify_series

    # Classified from the names alone, as `list_series(read_headers=False)` would;
    # that also counts every DICOM file, which a note does not need.
    series = [SeriesInfo(n, scanner[n], Path(), file_count=1) for n in sorted(scanner)]
    missing = [
        s
        for s in classify_series(series)
        if s.classification == "func" and s.series_number not in converted
    ]
    if not missing:
        return []
    listed = ", ".join(f"{s.series_number} ({s.description})" for s in missing)
    return [
        Finding(
            "unconverted-series",
            (),
            f"BOLD series with no BIDS file: {listed}. Expected if they were skipped on purpose.",
        )
    ]


def check_unit(
    bids_dir: str | Path,
    subject: str,
    session: str,
    *,
    min_volumes: int = DEFAULT_MIN_VOLUMES,
    descriptions: list[dict[str, Any]] | None = None,
    dicom_dir: str | Path | None = None,
) -> CheckResult:
    """Open one unit's converted BOLDs and judge them.

    *descriptions* (the reviewed config) and *dicom_dir* are evidence, not
    requirements: without them the rules that need them say less.
    """
    images = func_images(bids_dir, subject, session)
    # Stamped before anything is read, so a file replaced meanwhile reads stale.
    stamps = _stamps(images)
    bolds = [p for p in images if p.name.split(".")[0].endswith("_bold")]
    sbrefs = [p for p in images if p not in bolds]
    sidecars = {p.name: _read_sidecar(p) for p in images}
    numbers = {}
    for p in images:
        value = sidecars[p.name].get("SeriesNumber")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == int(value):
            numbers[p.name] = int(value)
    bold_numbers = {p.name: numbers[p.name] for p in bolds if p.name in numbers}
    sbref_numbers = {p.name: numbers[p.name] for p in sbrefs if p.name in numbers}

    scanner = _scanner_series(dicom_dir)
    intended = _intended_series(descriptions)
    known = {*numbers.values(), *scanner, *intended}

    failures = _dimensions(bolds, min_volumes)
    split_failures, notes = _split_series(bold_numbers, sidecars, known, set(scanner))
    failures += split_failures
    failures += _duplicates(bold_numbers, "bold")
    # One SBRef copied to several runs is something labs do on purpose.
    notes += _duplicates(sbref_numbers, "sbref")
    pair_failures, pair_notes = _pairing(bolds, sbrefs, descriptions)
    failures += pair_failures
    notes += pair_notes

    unnumbered = [p.name for p in bolds if p.name not in bold_numbers]
    if unnumbered:
        notes.append(
            Finding(
                "no-series-number",
                tuple(unnumbered),
                f"{len(unnumbered)} BOLD file(s) have no SeriesNumber in a sidecar, so which "
                "series they came from could not be checked.",
            )
        )
    elif bolds:
        converted = set(bold_numbers.values())
        for number in sorted(set(intended) - converted):
            failures.append(
                Finding(
                    "missing-series",
                    (),
                    f"The reviewed config converts series {number} as a BOLD run, but no "
                    "BOLD file comes from it.",
                )
            )
        notes += _unconverted_bold(scanner, converted | set(intended))

    return CheckResult(
        checked_at=datetime.now().isoformat(timespec="seconds"),
        min_volumes=min_volumes,
        intended=intended,
        files=stamps,
        failures=tuple(failures),
        notes=tuple(notes),
    )


# ---- the saved result -------------------------------------------------------


def save_result(directory: str | Path, subject: str, session: str, result: CheckResult) -> Path:
    path = result_path(directory, subject, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(asdict(result), indent=1) + "\n")
    return path


def read_result(directory: str | Path, subject: str, session: str) -> CheckResult | None:
    """The saved result, or ``None`` when absent, unreadable or from other rules."""
    try:
        text = result_path(directory, subject, session).read_text(encoding="utf-8")
        data = json.loads(text)
        if data["version"] != RESULT_VERSION:
            return None

        def findings(key: str) -> tuple[Finding, ...]:
            return tuple(
                Finding(str(f["rule"]), tuple(f["files"]), str(f["message"])) for f in data[key]
            )

        return CheckResult(
            checked_at=str(data["checked_at"]),
            min_volumes=int(data["min_volumes"]),
            intended=tuple(int(n) for n in data["intended"]),
            files={str(k): [int(n) for n in v] for k, v in data["files"].items()},
            failures=findings("failures"),
            notes=findings("notes"),
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _still_stands(finding: Finding, result: CheckResult, now: dict[str, Stamp]) -> bool:
    """Whether a failure from an outdated result is still about the same files.

    Adding a run makes the whole result stale, but the 3D image it named has not
    changed, and dropping the finding would turn the unit complete again.
    """
    # The image's shape does not depend on its sidecar; every other rule does.
    fields = 2 if finding.rule == "dimensions" else 4
    if finding.rule == "pairing" or not finding.files:
        return False  # about a file that is absent, which any change may supply
    return all(
        name in now and now[name][:fields] == result.files.get(name, [])[:fields]
        for name in finding.files
    )


def unit_state(
    config: Config,
    subject: str,
    session: str,
    *,
    images: list[Path] | None = None,
    descriptions: list[dict[str, Any]] | None = None,
) -> CheckState:
    """What the saved result still says about the unit's files. Opens no image.

    *images* and *descriptions* are for the surveyor, which has already read both;
    left out, they are looked up here.
    """
    paths = config["paths"]
    if images is None:
        images = func_images(paths["bids_dir"], subject, session)
    if not images:
        return CheckState(NOTHING)
    result = read_result(results_dir(config), subject, session)
    if result is None:
        return CheckState(UNCHECKED)
    if descriptions is None:
        from .conversion import resolve_dcm2bids_config_path

        descriptions = read_descriptions(resolve_dcm2bids_config_path(paths, subject, session))
    try:
        minimum = min_bold_volumes(config)
    except ValueError:
        minimum = -1  # matches no result: a setting that means nothing judges nothing
    now = _stamps(images)
    if (now, minimum, _intended_series(descriptions)) == (
        result.files,
        result.min_volumes,
        result.intended,
    ):
        status = FAILED if result.failures else PASSED
        return CheckState(status, result.failures, result.notes, result.checked_at)
    standing = tuple(
        f
        for f in result.failures
        if _still_stands(f, result, now)
        and (f.rule != "dimensions" or minimum == result.min_volumes)
    )
    status = FAILED if standing else UNCHECKED
    return CheckState(status, standing, (), result.checked_at, stale=True)


# ---- a whole project --------------------------------------------------------


@dataclass(frozen=True)
class UnitCheck:
    """One unit's state. ``error`` says why a check could not run."""

    subject: str
    session: str
    state: CheckState
    error: str = ""

    @property
    def label(self) -> str:
        return f"sub-{self.subject}" + (f"/ses-{self.session}" if self.session else "")


def project_states(config: Config) -> list[UnitCheck]:
    """Every unit that has BOLDs or SBRefs, with its current state. Opens no image."""
    from .surveyor import discover_units

    states = [UnitCheck(s, e, unit_state(config, s, e)) for s, e in discover_units(config["paths"])]
    return [u for u in states if u.state.status != NOTHING]


def check_project(
    config: Config,
    *,
    subject: str = "",
    session: str = "",
    recheck: bool = False,
    directory: str | Path | None = None,
) -> list[UnitCheck]:
    """Check and save every unit with no current result (all of them on *recheck*).

    One unit that cannot be read or saved is reported and does not stop the rest.
    """
    from .conversion import resolve_dcm2bids_config_path, resolve_dicom_dir

    paths = config["paths"]
    minimum = min_bold_volumes(config)
    out = []
    for unit in project_states(config):
        if (subject and unit.subject != subject) or (session and unit.session != session):
            continue
        if not recheck and unit.state.status != UNCHECKED and not unit.state.stale:
            out.append(unit)
            continue
        where = (unit.subject, unit.session)
        try:
            result = check_unit(
                paths["bids_dir"],
                *where,
                min_volumes=minimum,
                descriptions=read_descriptions(resolve_dcm2bids_config_path(paths, *where)),
                dicom_dir=resolve_dicom_dir(paths["sourcedata_dir"], *where),
            )
            save_result(directory or results_dir(config), *where, result)
        except (OSError, RuntimeError) as exc:
            out.append(UnitCheck(*where, CheckState(UNCHECKED), error=str(exc)))
            continue
        status = FAILED if result.failures else PASSED
        state = CheckState(status, result.failures, result.notes, result.checked_at)
        out.append(UnitCheck(*where, state))
    return out


# ---- command line -----------------------------------------------------------


def _report(label: str, state: CheckState, error: str = "") -> None:
    if error:
        print(f"{label}: could not be checked: {error}")
        return
    headline = {
        PASSED: "no problem found in the converted BOLD files",
        FAILED: "FAILED. This conversion is not usable as it is",
        NOTHING: "no BOLD files to check",
    }
    print(f"{label}: {headline[state.status]}")
    for note in state.notes:
        print(f"  note: {note.message}")
    for failure in state.failures:
        print(f"  problem: {failure.message}")


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -m duckbrain.core.conversion_check",
        description="Check that converted BOLD files are the runs they are named as. "
        f"Exits {EXIT_FAILED} when a unit fails.",
    )
    verbs = ap.add_subparsers(dest="verb", required=True)
    unit = verbs.add_parser("unit", help="check one unit (what the conversion job runs)")
    unit.add_argument("--bids-dir", required=True)
    unit.add_argument("--subject", required=True)
    unit.add_argument("--session", default="")
    unit.add_argument("--results-dir", required=True)
    unit.add_argument("--min-bold-volumes", type=int, default=DEFAULT_MIN_VOLUMES)
    unit.add_argument("--config-json", default="")
    unit.add_argument("--dicom-dir", default="")
    project = verbs.add_parser("project", help="check a project's already converted units")
    project.add_argument("--project-dir", required=True)
    project.add_argument("--subject", default="", help="only this subject")
    project.add_argument("--session", default="", help="only this session")
    project.add_argument(
        "--recheck", action="store_true", help="also units whose saved result is current"
    )
    project.add_argument(
        "--results-dir", default=None, help="save here instead of the project's log directory"
    )
    return ap.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse(argv)
    # As the jobs and the GUI do: a results directory made by one member has to
    # take the next member's results.
    os.umask(0o002)
    if args.verb == "unit":
        result = check_unit(
            args.bids_dir,
            args.subject,
            args.session,
            min_volumes=args.min_bold_volumes,
            descriptions=read_descriptions(args.config_json) if args.config_json else None,
            dicom_dir=args.dicom_dir,
        )
        status = FAILED if result.failures else PASSED if result.files else NOTHING
        label = f"sub-{args.subject}" + (f"/ses-{args.session}" if args.session else "")
        _report(label, CheckState(status, result.failures, result.notes))
        saved = True
        try:
            save_result(args.results_dir, args.subject, args.session, result)
        except OSError as exc:
            # A failure found is still a failure. A pass nobody recorded is not one.
            print(f"The result could not be saved: {exc}")
            saved = False
        return EXIT_FAILED if result.failures else 0 if saved else 1

    from ..config import load_config

    config = load_config(project_dir=args.project_dir)
    units = check_project(
        config,
        subject=args.subject,
        session=args.session,
        recheck=args.recheck,
        directory=args.results_dir,
    )
    for u in units:
        _report(u.label, u.state, u.error)
    failed = sum(u.state.status == FAILED for u in units)
    errors = sum(bool(u.error) for u in units)
    print(f"{len(units)} unit(s) with BOLD files: {failed} failed, {errors} could not be checked.")
    return EXIT_FAILED if failed else 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
