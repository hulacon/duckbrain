"""The project's pipeline drawn as a map: SKETCH, not wired into Setup.

The picture is computed, never stored. Which steps run comes from the project's
own on/off settings, and the lines come from ``effective_dependencies``, the
function that decides what a launch waits for. So the map cannot show an order
the jobs would not follow. That is also why a step has one place it can go.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import streamlit as st

from duckbrain.config import uses_tool
from duckbrain.core.pipeline import effective_dependencies

if TYPE_CHECKING:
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
    "ingested": Step("Scanner files", "DICOMs from LCNI", 0, 1, "data"),
    "converted": Step(
        "dcm2bids", "Sorts into BIDS", 1, 1, "prep", version=("containers", "dcm2bids_version")
    ),
    "mriqc": Step(
        "MRIQC",
        "Grades raw scans",
        2,
        0,
        "check",
        ("mriqc", "use_mriqc"),
        ("containers", "mriqc_version"),
    ),
    "nordic": Step("NORDIC", "Removes noise", 2, 1, "func", ("nordic", "use_nordic")),
    "gnc": Step("Gradient fix", "Undoes warping", 3, 1, "func", ("gnc", "use_gnc")),
    "freesurfer": Step(
        "FreeSurfer 8",
        "Builds surfaces",
        3,
        2,
        "func",
        ("freesurfer", "use_external"),
        ("freesurfer", "version"),
    ),
    "fmriprep_fit": Step(
        "Subject fit", "Aligns sessions", 4, 1, "func", ("fmriprep", "subject_fit")
    ),
    "fmriprep": Step(
        "fMRIPrep", "Cleans up fMRI", 5, 1, "func", version=("containers", "fmriprep_version")
    ),
    "qsiprep": Step(
        "QSIPrep",
        "Diffusion scans",
        5,
        3,
        "dwi",
        ("qsiprep", "use_qsiprep"),
        ("containers", "qsiprep_version"),
    ),
    # Not a stage: no job runs it and nothing waits for it. It is drawn because
    # the pipeline isn't finished until somebody has looked.
    "review": Step("Your review", "Keep or exclude", 6, 1, "human"),
}

#: What a reviewer looks at, so what leads to the last step.
_REVIEWED = ("mriqc", "fmriprep", "qsiprep")


def is_on(config: Config, stage: str) -> bool:
    if stage in ("mriqc", "qsiprep"):
        return uses_tool(config, stage)
    switch = STEPS[stage].switch
    return switch is None or bool(config.get(switch[0], {}).get(switch[1], False))


def map_data(config: Config, selected: str, issues: dict[str, str]) -> dict[str, Any]:
    """What the drawing needs: the steps, and the lines between those in use."""
    external = bool(config.get("project", {}).get("external_bids"))
    on = [s for s in STEPS if is_on(config, s) and not (external and s == "ingested")]
    edges = [[s, "review"] for s in _REVIEWED if s in on]
    for stage in on:
        deps = [d for d in effective_dependencies(config, stage) if d in on]
        # The fit takes what fMRIPrep would have, so those lines go to it alone. Only
        # the fit: fMRIPrep reads the scans themselves as well as FreeSurfer's recon,
        # and without the direct line the scans would seem to pass through FreeSurfer.
        fit = "fmriprep_fit"
        implied = set(effective_dependencies(config, fit)) if fit in deps else set()
        edges += [[d, stage] for d in deps if d not in implied]
    steps = []
    for key, step in STEPS.items():
        if external and key == "ingested":
            continue
        name, blurb = step.name, step.blurb
        if external and key == "converted":
            name, blurb = "Your BIDS data", "Already converted"
        version = ""
        if step.version and not (external and key == "converted"):
            version = str(config.get(step.version[0], {}).get(step.version[1], ""))
        steps.append(
            {
                "key": key,
                "name": name,
                "blurb": blurb,
                "col": step.col,
                "row": step.row,
                "kind": step.kind,
                "version": version,
                "optional": step.switch is not None,
                "on": key in on,
                "issue": issues.get(key, ""),
            }
        )
    return {"steps": steps, "edges": edges, "selected": selected}


_CSS = """
.wrap{overflow-x:auto;font-family:var(--st-font)}
.map{position:relative;width:1120px;height:432px}
svg{position:absolute;inset:0;pointer-events:none}
path{fill:none;stroke:#9aa1ad;stroke-width:3;stroke-linecap:round}
button{font:inherit;color:#16171d;cursor:pointer;text-align:left}
button:focus-visible{outline:3px solid #16171d;outline-offset:2px}
.step{position:absolute;width:134px;height:84px;padding:10px 12px;border:2px solid transparent;
border-radius:14px;display:flex;flex-direction:column;justify-content:center;gap:1px}
.step b{font-size:16px;line-height:1.2}.step span,.step small{font-size:13px;line-height:1.3}
.step.sel{border-color:#c62828}
.data{background:#e6e8ec}.prep{background:#fff0b8}.func{background:#ffd9cc}.check{background:#cfeee3}.dwi{background:#dcd9f7}
.human{background:#16171d;color:#fff}
.issue::after{content:"!";position:absolute;top:-10px;right:-8px;width:24px;height:24px;
border-radius:50%;background:#c62828;color:#fff;font-weight:700;display:grid;place-items:center}
.slot{position:absolute;width:134px;height:84px;border:2px dashed #c62828;border-radius:14px;
background:#fff;display:none;place-items:center;font-size:13px;color:#c62828}
.slot.show{display:grid}
.tray{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:8px;min-height:48px;
font-size:14px}
.tile{padding:10px 16px;border-radius:999px;border:2px dashed #8d5a4b;background:#fff6f3;
font-size:14px}
"""

_JS = """
const W = 134, H = 84, CX = 164, CY = 112, X0 = 0, Y0 = 6, GAP = CX - W;
const at = s => [X0 + s.col * CX, Y0 + s.row * CY];
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
};
export default function ({ data, parentElement, setTriggerValue }) {
  const host = parentElement.querySelector('.wrap');
  const map = el('div', 'map'), tray = el('div', 'tray');
  const by = Object.fromEntries(data.steps.map(s => [s.key, s]));
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('width', 1120); svg.setAttribute('height', 432);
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
        + (s.issue ? ' issue' : ''));
      b.append(el('b', '', s.name), el('span', '', s.blurb));
      if (s.version) b.append(el('small', '', s.version));
      if (s.issue) b.title = s.issue;
      b.setAttribute('aria-pressed', s.key === data.selected);
      b.onclick = () => setTriggerValue('picked', s.key);
      if (s.optional) {
        b.draggable = true;
        b.ondragstart = e => { dragging = s; e.dataTransfer.setData('text/plain', s.key); };
        b.ondragend = () => { dragging = null; };
      }
      place(b); map.append(b);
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

_component = st.components.v2.component(
    "duckbrain_pipeline_map", html='<div class="wrap"></div>', css=_CSS, js=_JS
)


def pipeline_map(config: Config, selected: str, issues: dict[str, str]) -> tuple[str, str]:
    """Draw the map. Returns ``(step clicked, step added or removed)``, each maybe empty."""
    result = _component(
        key="pipeline_map",
        data=map_data(config, selected, issues),
        on_picked_change=lambda: None,
        on_toggled_change=lambda: None,
    )
    return result.picked or "", result.toggled or ""
