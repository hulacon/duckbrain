"""Launching one step from its panel on the Pipeline page.

:func:`sort_units` says what can be launched, from the survey the page already
took. :func:`launch` submits or exports a batch. :func:`run_panel` draws both.
A widget-free core, so that what may be launched is testable without a page.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import streamlit as st

from duckbrain.core.pipeline import (
    STAGE_SPECS,
    _resolve_log_dir,
    advance_one,
    launch_block,
    stage_ready,
    stage_specs,
)
from duckbrain.gui.components import queue_toast
from duckbrain.gui.step_settings import PASSES, current, memory_field, with_memory

if TYPE_CHECKING:
    import pandas as pd

    from duckbrain.config import Config

#: ``(subject, session)``, the session empty where there is none.
Unit = tuple[str, str]

#: Why a finished subject cannot be run again from here. A step that is not listed
#: writes over its earlier results, so running it again redoes them.
NO_RERUN = {
    "nordic": "NORDIC skips runs it has already denoised. To redo one, delete its file from "
    "`derivatives/nordic/` first.",
    "gnc": "gradunwarp redoes an image by itself when the scan or the coefficient file changes.",
    "freesurfer": "Finished surfaces are never replaced. To redo a subject, move its FreeSurfer "
    "folder away first.",
}

_RESULT = "_run_result"
_LAUNCHES = "_run_launches"


@dataclass
class Units:
    """One stage's subjects or sessions, by what can be done with them now."""

    ready: list[Unit] = field(default_factory=list)
    #: Finished, and could be launched again.
    finished: list[Unit] = field(default_factory=list)
    active: list[Unit] = field(default_factory=list)
    failed: list[Unit] = field(default_factory=list)
    #: An earlier step is not finished.
    waiting: list[Unit] = field(default_factory=list)
    #: The project holds them back: ``{reason: units}``.
    blocked: dict[str, list[Unit]] = field(default_factory=dict)


def label(unit: Unit) -> str:
    return f"sub-{unit[0]}" + (f" ses-{unit[1]}" if unit[1] else "")


def sort_units(matrix: pd.DataFrame, stage: str, config: Config, *, again: bool = False) -> Units:
    """Sort every unit *stage* applies to. *matrix* is ``survey_live``'s.

    A failed unit is in ``failed`` and, as it can be launched, in ``ready`` too.
    ``finished`` is filled only when *again* asks for it.
    """
    out = Units()
    if stage not in matrix.columns:
        return out
    seen: set[Unit] = set()
    per_session = stage_specs(config)[stage].unit == "session"
    for _, row in matrix.iterrows():
        session = str(row["session"]) if per_session else ""
        unit = (str(row["subject"]), session)
        if unit in seen or row[stage] == "n/a":
            continue
        seen.add(unit)
        job = row.get(f"{stage}_job", "")
        if job in ("running", "queued"):
            out.active.append(unit)
            continue
        if job == "failed":
            out.failed.append(unit)
        done = row[stage] == "complete"
        if done and not again:
            continue
        if not stage_ready(row, stage, config, again=again):
            out.waiting.append(unit)
        elif block := launch_block(config, stage, *unit):
            if block.kind == "waiting":
                out.waiting.append(unit)
            else:
                out.blocked.setdefault(block.reason, []).append(unit)
        else:
            (out.finished if done else out.ready).append(unit)
    return out


def queue_headroom(config: Config, n: int, queued: int) -> str:
    """Empty unless SLURM would refuse some of *n* submissions for a full queue.

    A ceiling nobody has met here — Talapas allows 30001 submitted jobs — and one
    that is ordinary at 100 or 500 elsewhere, where a 200-unit bulk run walks
    into it halfway and reports as a pile of identical rejections. ``None`` from
    ``submit_limit`` means the question could not be asked, which is not the same
    as no headroom: say nothing rather than refuse a submission the cluster would
    have taken.

    *queued* comes from the caller's own squeue pull rather than a fresh one.
    """
    from duckbrain.slurm.monitor import submit_limit

    limit = submit_limit(account=config.get("slurm", {}).get("account", ""))
    if limit is None:
        return ""
    if queued + n <= limit:
        return ""
    return (
        f"SLURM allows you {limit} submitted job(s) at once and {queued} are already "
        f"queued, so at most {max(limit - queued, 0)} of these {n} would be accepted. "
        "Submit in batches, or wait for the queue to drain."
    )


def log_folder_problem(config: Config) -> str:
    """Why no job can be started here: its script and log have nowhere to go. Else empty."""
    folder = Path(_resolve_log_dir(config))
    # A launch makes the folder, so what counts is the nearest one that is there.
    # ``os.path``, as ``Path.exists`` raises where a parent may not be entered.
    there = next(p for p in (folder, *folder.parents) if os.path.exists(p))
    if there.is_dir() and os.access(there, os.W_OK | os.X_OK):
        return ""
    return (
        f"You can't write to this project's log folder, `{folder}`, so no job can be started "
        "or exported. Ask whoever owns it for write access, or name another folder as "
        "`log_dir` under `[paths]` in the project's `code/duckbrain.toml`."
    )


def launch(
    config: Config, stage: str, units: list[Unit], params: dict[str, Any], *, export: bool
) -> tuple[list[str], list[str]]:
    """Submit (or write the script of) each unit: ``(job ids or paths, problems)``.

    One unit's refusal does not stop the rest, except a full queue, which would
    refuse every one after it too.
    """
    from duckbrain.slurm.monitor import is_submit_limit_rejection

    made: list[str] = []
    problems: list[str] = []
    doing = "Writing" if export else "Submitting"
    bar = st.progress(0.0, text=f"{doing} {len(units)} job(s)…")
    for i, unit in enumerate(units):
        try:
            made.append(advance_one(config, stage, *unit, export_only=export, **params))
        except Exception as exc:  # each unit's own refusal, shown beside its name
            problems.append(f"{label(unit)}: {exc}")
            if is_submit_limit_rejection(str(exc)):
                problems += [
                    f"{label(u)}: not tried, SLURM refused the one before it"
                    for u in units[i + 1 :]
                ]
                break
        bar.progress((i + 1) / len(units), text=f"{doing} job {i + 1} of {len(units)}")
    bar.empty()
    return made, problems


def _show_result(stage: str) -> None:
    """What the last press did, kept until the next one: the rerun would drop it."""
    result = st.session_state.get(_RESULT)
    if not result or result["stage"] != stage:
        return
    if result["problems"]:
        st.error(
            f"{len(result['problems'])} could not be "
            f"{'written' if result['export'] else 'submitted'}:\n"
            + "\n".join(f"- {p}" for p in result["problems"])
        )
    if result["export"] and result["made"]:
        import shlex

        n = len(result["made"])
        st.success(
            f"Wrote {n} job script{'' if n == 1 else 's'}. Submit "
            f"{'it' if n == 1 else 'them'} from a terminal on the cluster:"
        )
        st.code("\n".join(f"sbatch {shlex.quote(p)}" for p in result["made"]), language="bash")


def _options(stage: str, config: Config, again: bool) -> dict[str, Any]:
    """Choices that belong to one launch and not to the project."""
    if stage == "converted":
        return {
            "force": st.checkbox(
                "Write over files already converted",
                again,
                key=f"_run_force_{again}",
                help="Needed to redo a session. Without it, dcm2bids leaves the files that are "
                "there as they are.",
            )
        }
    if stage != "fmriprep" or config.get("fmriprep", {}).get("subject_fit"):
        return {}
    return {
        "anat_only": st.checkbox(
            "Anatomy only", key="_run_anat_only", help="Process the T1w images and stop there."
        ),
        "use_derivatives": st.checkbox(
            "Reuse the anatomy already processed",
            key="_run_reuse",
            help="Takes the subject's processed anatomy from an earlier run, from any of its "
            "sessions. Leave it off if the anatomy is what went wrong.",
        ),
    }


def _memory(stage: str, config: Config) -> int | None:
    """Memory for this launch alone, or ``None`` for the project's setting."""
    setting = memory_field(stage)
    if setting is None:
        return None
    usual = current(config, setting)
    # The count is part of the key, so the box is empty again after a launch.
    sent = st.session_state.get(_LAUNCHES, 0)
    return st.number_input(
        "Memory for this launch (GB)",
        min_value=1,
        value=None,
        placeholder=f"{usual}, from the settings" if usual else "From the settings",
        key=f"_run_memory_{stage}_{sent}",
        help="Only for the jobs you start or export now, such as a subject whose job ran out "
        "of memory. The project's setting stays as it is.",
    )


def run_panel(config: Config, stages: tuple[str, ...], matrix: pd.DataFrame, queued: int) -> bool:
    """Draw it. True when jobs were submitted, so what is running has changed."""
    stage = stages[0]
    if problem := log_folder_problem(config):
        st.warning(problem)
    if len(stages) > 1:
        stage = st.radio("Pass", stages, format_func=PASSES.__getitem__, key="_run_pass")
    what = stage_specs(config)[stage].unit
    if what == "session" and not matrix["session"].astype(bool).any():
        what = "subject"
    again = False
    if stage not in NO_RERUN:
        again = st.checkbox(
            f"Also offer finished {what}s, to run them again",
            key=f"_run_again_{stage}",
            help="A new run writes over the old results."
            if stage in STAGE_SPECS
            else "Whether a new run writes over the old results is up to this step's script.",
        )
    units = sort_units(matrix, stage, config, again=again)
    offered = {label(u): u for u in [*units.ready, *units.finished]}

    for reason, held in units.blocked.items():
        named = "" if len(held) > 3 else f" ({', '.join(map(label, held))})"
        st.info(f"{len(held)} {what}{'' if len(held) == 1 else 's'} can't be run{named}: {reason}")
    if units.waiting:
        n = len(units.waiting)
        st.caption(f"{n} {what}{' is' if n == 1 else 's are'} waiting for an earlier step.")
    if stage in NO_RERUN:
        st.caption(NO_RERUN[stage])
    if not offered:
        st.markdown(f"No {what} is ready to run now.")
        _show_result(stage)
        return False

    everyone = st.checkbox(f"All of them ({len(offered)})", key=f"_run_all_{stage}_{again}")
    # Status picks a unit before opening this page, and a pick can go out of date.
    key = f"_run_units_{stage}"
    if any(p not in offered for p in st.session_state.get(key, [])):
        st.session_state[key] = [p for p in st.session_state[key] if p in offered]
    picked = st.multiselect(
        f"{what.capitalize()}s to run",
        list(offered),
        key=key,
        placeholder=", ".join(offered) if everyone else f"Choose {what}s",
        disabled=everyone,
        format_func=lambda x: f"{x} (finished)" if offered.get(x) in units.finished else x,
    )
    chosen = list(offered.values()) if everyone else [offered[p] for p in picked if p in offered]
    params = _options(stage, config, again)
    memory = _memory(stage, config)
    if redo := [u for u in chosen if u in units.finished]:
        st.warning(
            f"This {'writes' if stage in STAGE_SPECS else 'may write'} over the results of "
            f"{len(redo)} finished "
            f"{what}{'' if len(redo) == 1 else 's'}."
        )
    n = len(chosen)
    full = queue_headroom(config, n, queued) if n else ""
    if full:
        st.warning(full)
    count = f"{n} job{'' if n == 1 else 's'}" if n else "jobs"
    run, export = st.columns(2)
    go = run.button(
        f"Run {count}",
        type="primary",
        icon=":material/play_arrow:",
        disabled=not n or bool(full),
        key=f"_run_{stage}",
        width="stretch",
    )
    save = export.button(
        f"Export {count}",
        icon=":material/description:",
        disabled=not n,
        key=f"_export_{stage}",
        help="Writes the job scripts without submitting them, so you can read, change and "
        "submit them yourself.",
        width="stretch",
    )
    if go or save:
        given = with_memory(config, stage, memory) if memory else config
        made, problems = launch(given, stage, chosen, params, export=save)
        st.session_state[_RESULT] = {
            "stage": stage,
            "export": save,
            "made": made,
            "problems": problems,
        }
        if go and made:
            st.session_state[_LAUNCHES] = st.session_state.get(_LAUNCHES, 0) + 1
            queue_toast(f"Submitted {len(made)} job{'' if len(made) == 1 else 's'}")
            return True
    _show_result(stage)
    return False
