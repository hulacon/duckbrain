"""The project's pipeline drawn as a map: the home page's picture.

The picture is computed, never stored. Which steps run comes from the project's
own on/off settings, and the lines come from ``effective_dependencies``, the
function that decides what a launch waits for. So the map cannot show an order
the jobs would not follow. That is also why a step has one place it can go.

Folders are drawn as folders: the scanner's, the BIDS dataset, and under each
step the one it writes to. ``locations`` says where each really is.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import streamlit as st

from duckbrain.config import uses_tool
from duckbrain.core.freesurfer import import_subjects_dir
from duckbrain.core.gnc import GncError, gnc_bids_input_dir, gnc_dir
from duckbrain.core.ingestion import build_dcm_source_path
from duckbrain.core.nordic import nordic_bids_input_dir
from duckbrain.core.pipeline import effective_dependencies
from duckbrain.core.qc import decisions_dir

if TYPE_CHECKING:
    from streamlit.components.v2.types import ComponentRenderer

    from duckbrain.config import Config


@dataclass(frozen=True)
class Step:
    name: str
    blurb: str
    col: int
    row: int
    kind: str
    #: The on/off setting, for a step a project may leave out.
    switch: tuple[str, str] | None = None
    version: tuple[str, str] | None = None


STEPS: dict[str, Step] = {
    "ingested": Step("Scanner files", "DICOMs", 0, 1, "folder"),
    "converted": Step(
        "dcm2bids", "Sorts into BIDS", 1, 1, "prep", version=("containers", "dcm2bids_version")
    ),
    "bids": Step("BIDS dataset", "Your project", 2, 1, "folder"),
    "mriqc": Step(
        "MRIQC",
        "Grades scans",
        3,
        0,
        "check",
        ("mriqc", "use_mriqc"),
        ("containers", "mriqc_version"),
    ),
    "nordic": Step("NORDIC", "Removes noise", 3, 1, "func", ("nordic", "use_nordic")),
    "gnc": Step("gradunwarp", "Undoes warping", 4, 1, "func", ("gnc", "use_gnc")),
    "freesurfer": Step(
        "FreeSurfer 8",
        "Builds surfaces",
        4,
        2,
        "func",
        ("freesurfer", "use_external"),
        ("freesurfer", "version"),
    ),
    "fmriprep": Step(
        "fMRIPrep", "Cleans fMRI", 5, 1, "func", version=("containers", "fmriprep_version")
    ),
    "qsiprep": Step(
        "QSIPrep",
        "Diffusion",
        5,
        3,
        "dwi",
        ("qsiprep", "use_qsiprep"),
        ("containers", "qsiprep_version"),
    ),
    # Read by several steps and joined to none, so it stands apart.
    "shared": Step("Shared settings", "Account, paths", 0, 3, "shared"),
    # Not a stage: no job runs it and nothing waits for it. It is drawn because
    # the pipeline isn't finished until somebody has looked.
    "review": Step("Your review", "Keep or drop", 6, 1, "human"),
}

#: What a reviewer looks at, so what leads to the last step.
_REVIEWED = ("mriqc", "fmriprep", "qsiprep")


#: Steps no job runs: places on the map, not stages.
NOT_STAGES = ("ingested", "converted", "bids", "review", "shared")


def dicom_source(config: Config) -> str:
    """The study's DICOM export, older ``group``/``project`` settings included."""
    try:
        return str(build_dcm_source_path(config))
    except ValueError:
        return ""


def is_on(config: Config, stage: str) -> bool:
    if stage in ("mriqc", "qsiprep"):
        return uses_tool(config, stage)
    switch = STEPS[stage].switch
    return switch is None or bool(config.get(switch[0], {}).get(switch[1], False))


def passes(config: Config, step: str) -> tuple[str, ...]:
    """The stages behind one box, in the order they run.

    One each, except fMRIPrep with ``subject_fit``: a fit per subject, then a job
    per session that writes from it. Those are two stages to launch and wait for,
    but one tool, container, set of arguments and output folder, so one box.
    """
    if step == "fmriprep" and config.get("fmriprep", {}).get("subject_fit", False):
        return ("fmriprep_fit", "fmriprep")
    return (step,)


@dataclass(frozen=True)
class Folder:
    """One place a step reads from or writes to."""

    what: str
    path: str
    #: What to count in it: ``sub-*`` folders, unless it is laid out otherwise.
    pattern: str = "sub-*/"
    unit: str = "subject"

    def count(self) -> int:
        try:
            return sum(1 for _ in Path(self.path).glob(self.pattern)) if self.path else 0
        except OSError:
            return 0

    def summary(self) -> str:
        if not self.path:
            return "Not set yet"
        n = self.count()
        return f"{n} {self.unit}{'' if n == 1 else 's'}" if n else "Nothing here yet"


def locations(config: Config) -> dict[str, tuple[list[Folder], list[Folder]]]:
    """``{step: (what it reads, what it writes)}`` for this project's settings.

    What fMRIPrep reads follows ``pipeline._fmriprep_input``: the gradient-corrected
    tree if there is one, else NORDIC's, else the BIDS dataset. MRIQC and QSIPrep
    read the BIDS dataset whatever else is on.
    """
    paths = config["paths"]
    out = Path(paths["derivatives_dir"])
    scans = Folder("Scanner export", dicom_source(config), "*/", "folder")
    copied = Folder("Your copy of the scans", str(paths["sourcedata_dir"]))
    bids = Folder("BIDS dataset", str(paths["bids_dir"]))
    denoised = Folder("Denoised scans", str(out / "nordic"))
    recon = Folder("Brain surfaces", str(import_subjects_dir(out)))
    fmriprep = Folder("fMRIPrep results", str(out / "fmriprep"))
    mriqc = Folder("Quality measures", str(out / "mriqc"))
    qsiprep = Folder("QSIPrep results", str(out / "qsiprep"))
    decisions = Folder("Your decisions", str(decisions_dir(config)), "*_decision.json", "run")

    source = denoised if is_on(config, "nordic") else bids
    try:
        unwarped = str(gnc_bids_input_dir(config))
    except GncError:
        unwarped = ""
    corrected = Folder("Corrected scans", unwarped)
    if is_on(config, "gnc"):
        functional = [corrected]
    elif is_on(config, "nordic"):
        functional = [Folder("Denoised scans", str(nordic_bids_input_dir(out)))]
    else:
        functional = [bids]
    if is_on(config, "freesurfer"):
        functional.append(recon)
    results = {"mriqc": mriqc, "fmriprep": fmriprep, "qsiprep": qsiprep}
    reviewed = [results[k] for k in _REVIEWED if is_on(config, k)]
    return {
        "ingested": ([scans], [copied]),
        "converted": ([copied], [bids]),
        "bids": ([], [bids]),
        "mriqc": ([bids], [mriqc]),
        "nordic": ([bids], [denoised]),
        "gnc": ([source], [Folder("Warps and records", str(gnc_dir(config))), corrected]),
        "freesurfer": ([bids], [recon]),
        "fmriprep": (functional, [fmriprep]),
        "qsiprep": ([bids], [qsiprep]),
        "review": (reviewed, [decisions]),
        "shared": ([], []),
    }


#: ``{stage: (units finished, units it applies to)}``.
Progress = Mapping[str, tuple[int, int]]
#: ``{stage: (running, queued, failed)}``, in units.
Traffic = Mapping[str, tuple[int, int, int]]
#: ``{step: (one line of what it is given, all of it)}``.
Details = Mapping[str, tuple[str, str]]


def _traffic(config: Config, step: str, traffic: Traffic) -> tuple[str, str, bool]:
    """``(short, in full, whether any failed)`` for the jobs of *step*."""
    of_step = [traffic.get(stage, (0, 0, 0)) for stage in passes(config, step)]
    running, queued, failed = (sum(n) for n in zip(*of_step, strict=True))
    parts = [(running, "running"), (queued, "queued"), (failed, "failed")]
    full = ", ".join(f"{n} {word}" for n, word in parts if n)
    short = full
    if running and queued:  # no room for three
        short = f"{running + queued} active" + (f", {failed} failed" if failed else "")
    return short, full, bool(failed)


def map_data(
    config: Config,
    selected: str,
    issues: dict[str, str],
    progress: Progress | None = None,
    traffic: Traffic | None = None,
    details: Details | None = None,
) -> dict[str, Any]:
    """What the drawing needs: the steps, and the lines between those in use.

    *progress* is ``None`` until the project has been surveyed, which takes seconds
    in a large one; the map is drawn first and says it is still counting.
    """
    external = bool(config.get("project", {}).get("external_bids"))
    hidden = ("ingested", "converted") if external else ()
    on = [s for s in STEPS if is_on(config, s) and s not in hidden]
    edges = [[s, "review"] for s in _REVIEWED if s in on]
    if not external:
        edges += [["ingested", "converted"], ["converted", "bids"]]
    for stage in on:
        if stage in NOT_STAGES:
            continue
        # What the first pass waits for: a later one waits for that and for the pass
        # before it, which is inside the same box.
        deps = effective_dependencies(config, passes(config, stage)[0])
        # Waiting for the conversion is reading the dataset it wrote.
        edges += [["bids" if d == "converted" else d, stage] for d in deps]
    where = locations(config)
    steps = []
    for key, step in STEPS.items():
        if key in hidden:
            continue
        version = ""
        if step.version:
            version = str(config.get(step.version[0], {}).get(step.version[1], ""))
        if len(passes(config, key)) > 1:
            version = " · ".join(filter(None, [version, "2 passes"]))
        places = where[key][0 if key == "ingested" else 1]
        folder = places[0] if places else Folder("", "")
        given, all_given = (details or {}).get(key, ("", ""))
        line, tally, filled = given, "", False
        jobs, jobs_full, failed = _traffic(config, key, traffic or {})
        if step.kind == "folder":
            line = folder.summary()
            done, total = (progress or {}).get("converted", (0, 0))
            if key == "bids" and not external and total:
                line = f"{done} of {total} done"
        elif key == "review":
            filled = folder.count() > 0
            tally = str(folder.count() or "")
        elif progress is None:
            tally = "…"
        elif key in progress:
            done, total = progress[key]
            filled = done > 0
            tally = f"{done}/{total}" if total else "n/a"
        steps.append(
            {
                "key": key,
                "name": step.name,
                "blurb": step.blurb,
                "line": line,
                "about": all_given,
                "jobs": jobs,
                "jobsFull": jobs_full,
                "failed": failed,
                "col": step.col,
                "row": step.row,
                "kind": step.kind,
                "version": version,
                # dcm2bids writes the BIDS dataset, which has its own place on the map.
                "folder": ""
                if not folder.path or step.kind == "folder" or key == "converted"
                else Path(folder.path).name,
                "tally": tally,
                "filled": filled,
                "path": folder.path,
                "optional": step.switch is not None,
                "on": key in on,
                "issue": issues.get(key, ""),
            }
        )
    return {"steps": steps, "edges": edges, "selected": selected}


_CSS = """
.wrap{overflow-x:auto;font-family:var(--st-font)}
.map{position:relative;width:1120px;height:482px}
svg{position:absolute;inset:0;pointer-events:none}
path{fill:none;stroke:#9aa1ad;stroke-width:3;stroke-linecap:round}
button{font:inherit;color:#16171d;cursor:pointer;text-align:left}
button:focus-visible{outline:3px solid #16171d;outline-offset:2px}
.step{position:absolute;width:132px;height:70px;padding:6px 10px;border:2px solid transparent;
border-radius:14px;display:flex;flex-direction:column;justify-content:center;gap:1px}
.step b{font-size:15px;line-height:1.2}.step span,.step small{font-size:13px;line-height:1.3}
.step span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.jobs{position:absolute;width:132px;font-size:13px;line-height:16px;padding:1px 8px;color:#16171d}
.jobs.failed{color:#c62828;font-weight:700}
.step.sel{border-color:#c62828}
.step svg{position:static;width:18px;height:18px;flex:none}
.step.folder{background:#dbe7f7;border-radius:4px 10px 10px 10px}
.step.folder::before{content:"";position:absolute;left:-2px;top:-10px;width:46px;height:10px;
background:#dbe7f7;border-radius:6px 6px 0 0}
.out{position:absolute;width:132px;height:26px;padding:0 8px;border:0;background:#dbe7f7;
border-radius:0 0 10px 10px;display:flex;align-items:center;gap:5px;font-size:13px}
.out svg{position:static;width:15px;height:15px;flex:none}.out i{margin-left:auto;font-style:normal;
font-weight:700}.out.none{background:#f0f2f6;color:#5a5c63}
.has{border-radius:14px 14px 0 0}
.prep{background:#fff0b8}.func{background:#ffd9cc}.check{background:#cfeee3}.dwi{background:#dcd9f7}.shared{background:#f8d7e8}
.human{background:#16171d;color:#fff}
.issue::after{content:"!";position:absolute;top:-10px;right:-8px;width:24px;height:24px;
border-radius:50%;background:#c62828;color:#fff;font-weight:700;display:grid;place-items:center}
.slot{position:absolute;width:132px;height:70px;border:2px dashed #c62828;border-radius:14px;
background:#fff;display:none;place-items:center;font-size:13px;color:#c62828}
.slot.show{display:grid}
.tray{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:8px;min-height:48px;
font-size:14px}
.tile{padding:10px 16px;border-radius:999px;border:2px dashed #8d5a4b;background:#fff6f3;
font-size:14px}
"""

_JS = """
const W = 132, H = 70, CX = 164, CY = 122, X0 = 0, Y0 = 12, GAP = CX - W;
const at = s => [X0 + s.col * CX, Y0 + s.row * CY];
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
};
const ICON = 'M1.5 3.5h4.2l1.4 1.6h7.4v7.9h-13z';
const folderIcon = full => {
  const NS = 'http://www.w3.org/2000/svg';
  const v = document.createElementNS(NS, 'svg'), p = document.createElementNS(NS, 'path');
  v.setAttribute('viewBox', '0 0 16 16'); v.setAttribute('aria-hidden', 'true');
  p.setAttribute('d', ICON);
  p.style.cssText = `fill:${full ? '#2f6db5' : 'none'};stroke:#2f6db5;stroke-width:1.3`;
  v.append(p);
  return v;
};
export default function ({ data, parentElement, setTriggerValue }) {
  const host = parentElement.querySelector('.wrap');
  const map = el('div', 'map'), tray = el('div', 'tray');
  const by = Object.fromEntries(data.steps.map(s => [s.key, s]));
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('width', 1120); svg.setAttribute('height', 482);
  svg.setAttribute('aria-hidden', 'true');
  for (const [a, b] of data.edges) {
    const [ax, ay] = at(by[a]), [bx, by_] = at(by[b]);
    const x1 = ax + W, y1 = ay + H / 2, x2 = bx, y2 = by_ + H / 2;
    // Every turn is made in the gap between two columns. A longer curve runs behind
    // the steps it passes, and then seems to come out of one of them. A branch
    // leaves the main row at once and rejoins it at the last moment.
    const x = by[b].row === 1 ? x2 - GAP : x1, m = x + GAP / 2;
    const p = document.createElementNS(NS, 'path');
    p.setAttribute('d', `M${x1} ${y1}H${x}C${m} ${y1} ${m} ${y2} ${x + GAP} ${y2}H${x2}`);
    svg.append(p);
  }
  map.append(svg);
  let dragging = null;
  const slotFor = {};
  for (const s of data.steps) {
    const [x, y] = at(s);
    const place = e => { e.style.left = x + 'px'; e.style.top = y + 'px'; };
    if (s.on) {
      const b = el('button', `step ${s.kind}` + (s.key === data.selected ? ' sel' : '')
        + (s.issue ? ' issue' : '') + (s.folder ? ' has' : ''));
      b.append(el('b', '', s.name));
      if (s.version) b.append(el('small', '', s.version));
      if (s.line) b.append(el('span', '', s.line));
      b.title = [s.issue, s.blurb, s.about].filter(Boolean).join('\\n');
      b.setAttribute('aria-pressed', s.key === data.selected);
      b.onclick = () => setTriggerValue('picked', s.key);
      if (s.optional) {
        b.draggable = true;
        b.ondragstart = e => { dragging = s; e.dataTransfer.setData('text/plain', s.key); };
        b.ondragend = () => { dragging = null; };
      }
      place(b); map.append(b);
      if (s.folder) {
        const f = el('button', 'out' + (s.filled ? '' : ' none'));
        f.append(folderIcon(s.filled), el('span', '', s.folder + '/'), el('i', '', s.tally));
        f.title = s.path;
        f.setAttribute('aria-label', `${s.name} writes to ${s.path}`
          + (/^\\d+\\/\\d+$/.test(s.tally) ? `, ${s.tally.replace('/', ' of ')} finished` : ''));
        f.onclick = b.onclick;
        f.style.left = x + 'px'; f.style.top = y + H + 'px';
        map.append(f);
      }
      if (s.jobs) {
        const j = el('div', 'jobs' + (s.failed ? ' failed' : ''), s.jobs);
        j.title = s.jobsFull;
        j.style.left = x + 'px'; j.style.top = y + H + (s.folder ? 26 : 0) + 'px';
        map.append(j);
      }
    } else {
      const slot = el('div', 'slot', 'goes here');
      place(slot); map.append(slot); slotFor[s.key] = slot;
      const t = el('button', 'tile', '+ ' + s.name);
      t.title = s.blurb;
      const show = v => slot.classList.toggle('show', v);
      t.draggable = true;
      t.onmouseenter = t.onfocus = () => show(true);
      t.onmouseleave = t.onblur = () => show(false);
      t.onclick = () => setTriggerValue('toggled', s.key);
      t.ondragstart = e => {
        dragging = s; e.dataTransfer.setData('text/plain', s.key); show(true);
      };
      t.ondragend = () => { dragging = null; show(false); };
      tray.append(t);
    }
  }
  const drop = (zone, wantOn) => {
    zone.ondragover = e => { if (dragging && dragging.on === wantOn) e.preventDefault(); };
    zone.ondrop = e => {
      e.preventDefault();
      if (dragging && dragging.on === wantOn) setTriggerValue('toggled', dragging.key);
    };
  };
  drop(map, false); drop(tray, true);
  tray.prepend(el('span', '', tray.children.length
    ? 'Optional steps (drag one in, or click):' : 'Every optional step is in use.'));
  host.replaceChildren(map, tray);
}
"""


def _register() -> ComponentRenderer:
    return st.components.v2.component(
        "duckbrain_pipeline_map", html='<div class="wrap"></div>', css=_CSS, js=_JS
    )


_component = _register()


def pipeline_map(
    config: Config,
    selected: str,
    issues: dict[str, str],
    progress: Progress | None = None,
    traffic: Traffic | None = None,
    details: Details | None = None,
) -> tuple[str, str]:
    """Draw the map. Returns ``(step clicked, step added or removed)``, each maybe empty."""
    global _component
    drawing: dict[str, Any] = {
        "key": "pipeline_map",
        "data": map_data(config, selected, issues, progress, traffic, details),
        "on_picked_change": lambda: None,
        "on_toggled_change": lambda: None,
    }
    try:
        result = _component(**drawing)
    except ValueError:
        # Registered with a Streamlit runtime that has since been replaced, which
        # happens in page tests: each starts its own, and this module is imported once.
        _component = _register()
        result = _component(**drawing)
    return result.picked or "", result.toggled or ""
