"""Units a project does not want launched, declared in its own config.

A project is not always meant to advance everywhere at once: a rebuild goes one
check subject first, a subject is still being scanned, an aborted session keeps
its source folder for the record. Every such cell still looks ready to the
Status board, so the only protection was the operator remembering. A hold puts
it in ``code/duckbrain.toml``, with its reason, for everyone on the project::

    [holds]
    "sub-07" = "still collecting"
    "sub-09/ses-31" = "aborted session, never convert"
    "sub-04" = { stages = ["fmriprep"], reason = "after the check subject" }

**One mechanism, enforced at** :func:`duckbrain.core.pipeline.advance_one`, which
every launcher goes through. The board reads the same answer to draw a held cell,
so what it shows and what is refused cannot differ.

**A mistake in the section holds everything.** A misspelled stage or subject
label would otherwise be a hold that silently does nothing, found out when the
jobs it should have stopped have run. An entry that parses but names no unit is
reported on the board instead (:func:`unmatched_holds`): the subject may simply
not have been scanned yet.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..config import Config

_UNIT = re.compile(r"sub-([A-Za-z0-9]+)(?:/ses-([A-Za-z0-9]+))?")
_FIELDS = {"stages", "reason"}


class HoldsError(ValueError):
    """The project's ``[holds]`` section cannot be read as written."""


@dataclass(frozen=True)
class Hold:
    """One ``[holds]`` entry. ``session == ""`` holds the whole subject, and
    ``stages is None`` holds every stage."""

    subject: str
    session: str
    stages: frozenset[str] | None
    reason: str

    @property
    def unit(self) -> str:
        return f"sub-{self.subject}" + (f"/ses-{self.session}" if self.session else "")

    def covers(self, stage: str, subject: str, session: str) -> bool:
        return (
            subject == self.subject
            and (not self.session or session == self.session)
            and (self.stages is None or stage in self.stages)
        )


def _parse_entry(
    unit: str, value: Any, stages: Collection[str], subject_stages: Collection[str]
) -> Hold:
    match = _UNIT.fullmatch(unit)
    if match is None:
        raise HoldsError(f"[holds] has {unit!r}; write each unit as sub-01 or sub-01/ses-01.")
    subject, session = match.group(1), match.group(2) or ""

    if isinstance(value, str):
        named, reason = None, value
    elif isinstance(value, dict):
        unknown = sorted(set(value) - _FIELDS)
        if unknown:
            raise HoldsError(
                f'[holds] "{unit}" sets {", ".join(unknown)}; only stages and reason are read.'
            )
        named, reason = value.get("stages"), value.get("reason", "")
    else:
        raise HoldsError(
            f'[holds] "{unit}" must be a reason in quotes, or '
            '{ stages = ["fmriprep"], reason = "..." }.'
        )
    if not isinstance(reason, str) or not reason.strip():
        raise HoldsError(f'[holds] "{unit}" needs a reason: the board shows it to everyone.')

    if named is None:
        return Hold(subject, session, None, reason.strip())
    if not isinstance(named, list) or not named or not all(isinstance(s, str) for s in named):
        raise HoldsError(f'[holds] "{unit}" stages must be a list, such as ["fmriprep"].')
    wrong = sorted(set(named) - set(stages))
    if wrong:
        raise HoldsError(
            f'[holds] "{unit}" names unknown stage(s) {", ".join(wrong)}; '
            f"the stages are {', '.join(stages)}."
        )
    whole = sorted(set(named) & set(subject_stages))
    if session and whole:
        raise HoldsError(
            f'[holds] "{unit}" holds {", ".join(whole)}, which runs once for the whole '
            f'subject. Hold "sub-{subject}" instead.'
        )
    return Hold(subject, session, frozenset(named), reason.strip())


def parse_holds(
    config: Config, stages: Collection[str], subject_stages: Collection[str] = ()
) -> list[Hold]:
    """The project's holds. Raises :class:`HoldsError` on anything unreadable.

    *stages* are the launchable stage names, *subject_stages* those of them that
    run once per subject; the caller passes them because the pipeline module owns
    the list and imports this one.
    """
    section = config.get("holds", {})
    if not isinstance(section, dict):
        raise HoldsError('[holds] must be a section of "sub-01" = "reason" lines.')
    return [_parse_entry(unit, value, stages, subject_stages) for unit, value in section.items()]


def unmatched_holds(holds: Iterable[Hold], units: Collection[tuple[str, str]]) -> list[Hold]:
    """Holds that name no ``(subject, session)`` the project has."""
    subjects = {subject for subject, _ in units}
    return [
        h
        for h in holds
        if (h.subject not in subjects if not h.session else (h.subject, h.session) not in units)
    ]
