"""How far along one step is: every subject or session, in exactly one state.

The map prints these under each box and the step's panel says them in words, so
both come from here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from duckbrain.core.pipeline import project_holds, stage_specs

if TYPE_CHECKING:
    import pandas as pd

    from duckbrain.config import Config


@dataclass(frozen=True)
class Tally:
    done: int = 0
    #: Not done, with no job, and not held back. Includes ``partial``.
    missing: int = 0
    #: Of those, how many have some of their results.
    partial: int = 0
    running: int = 0
    queued: int = 0
    failed: int = 0
    held: int = 0

    @property
    def total(self) -> int:
        return self.done + self.missing + self.running + self.queued + self.failed + self.held

    def progress(self) -> str:
        if not self.total:
            return "n/a"
        if self.done == self.total:
            return f"All {self.done} done"
        return f"{self.done} done, {self.missing} missing"

    def jobs(self, *, short: bool = False) -> str:
        """The rest. *short* adds up running and queued, for the width of a box."""
        parts = [(self.running, "running"), (self.queued, "queued")]
        if short and self.running and self.queued:
            parts = [(self.running + self.queued, "active")]
        parts += [(self.failed, "failed"), (self.held, "held")]
        return ", ".join(f"{n} {word}" for n, word in parts if n)

    def in_full(self) -> str:
        partly = f" ({self.partial} partly done)" if self.partial else ""
        return ", ".join(filter(None, [self.progress() + partly, self.jobs()]))


def tally(matrix: pd.DataFrame, stage: str, config: Config) -> Tally:
    """Count *stage* over ``survey_live``'s *matrix*, one per job it would take."""
    if stage not in matrix.columns:
        return Tally()
    spec = stage_specs(config).get(stage)
    per_subject = spec is not None and spec.unit == "subject"
    rows = matrix.drop_duplicates(["subject"] if per_subject else ["subject", "session"])
    try:
        holds = project_holds(config)
    except ValueError:  # unreadable; the step's panel and Status say so
        holds = []
    n = dict.fromkeys(("done", "missing", "partial", "running", "queued", "failed", "held"), 0)
    for _, row in rows.iterrows():
        state, job = row[stage], row.get(f"{stage}_job", "")
        unit = str(row["subject"]), "" if per_subject else str(row["session"])
        if state == "n/a":
            continue
        if job in ("running", "queued", "failed"):
            n[job] += 1
        elif state == "complete":
            n["done"] += 1
        elif any(h.covers(stage, *unit) for h in holds):
            n["held"] += 1
        else:
            n["missing"] += 1
            n["partial"] += state == "partial"
    return Tally(**n)


def review_tally(config: Config) -> Tally:
    """BOLD runs somebody has decided on, and those still to look at.

    From file names: opening every run's measures takes minutes in a large study.
    """
    from duckbrain.core.mriqc import iqm_file, iqm_globs
    from duckbrain.core.qc import decision_search_dirs, load_decisions, parse_entities
    from duckbrain.core.qc_evidence import all_runs_with_figures
    from duckbrain.core.qc_report import build_run_key

    out = Path(config["paths"]["derivatives_dir"])
    names = [p.name for glob in iqm_globs("bold") for p in (out / "mriqc").rglob(glob)]
    runs = {build_run_key(parse_entities(f[0]), "bold") for n in names if (f := iqm_file(n))}
    if not runs and (out / "fmriprep").is_dir():
        runs = set(all_runs_with_figures(out / "fmriprep"))
    if not runs:
        return Tally()
    decided = {
        k for k, d in load_decisions(decision_search_dirs(config)).items() if d["signed_off"]
    }
    return Tally(done=len(runs & decided), missing=len(runs - decided))
