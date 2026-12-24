"""Shared Streamlit widgets for duckbrain GUI."""

from __future__ import annotations

import itertools
import os
import traceback
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import streamlit as st

if TYPE_CHECKING:
    from duckbrain.config import Config

_DP_MAX_BUTTONS = 300
_DP_LIST_HEIGHT = 280

# ---- Confirmations that outlive an st.rerun() -------------------------------
#
# Every "Saved", "Submitted" and "Cancelled" message in this GUI is written by a
# handler that immediately calls ``st.rerun()``, because the rerun is what makes
# the board or the form show the new state. Neither obvious element type survives
# that: ``st.success`` never could (the rerun restarts the script and discards
# everything written before it), and ``st.toast`` stopped — **streamlit 1.61
# discards a toast queued before a rerun, where 1.59 delivered it**. Nothing else
# on these pages changes visibly for a save, so a dropped confirmation makes the
# button look inert; for a *job launcher* it means a submitted job reports
# nothing at all.
#
# Parking the message in session state and raising it on the next run depends on
# no cross-rerun delivery guarantee, so it is correct on both sides of that
# change and on whatever comes next. Pinned by
# ``tests/test_gui_components.py::test_a_queued_toast_survives_a_rerun``.
_TOAST_QUEUE = "_duckbrain_pending_toasts"


def queue_toast(message: str, icon: str = ":material/check_circle:") -> None:
    """Show *message* as a toast on the next script run.

    For any caller that is about to ``st.rerun()``. Queued rather than raised, so
    the rerun cannot swallow it — see the note above.
    """
    st.session_state.setdefault(_TOAST_QUEUE, []).append((message, icon))


def flush_toasts() -> None:
    """Raise anything :func:`queue_toast` left for this run, and clear the queue.

    Call once near the top of a page. Safe to call when nothing is queued, and
    safe to call more than once — the queue is popped, so only the first call in a
    run raises.
    """
    for message, icon in st.session_state.pop(_TOAST_QUEUE, []):
        st.toast(message, icon=icon)


# session_state keys "Report a problem" reads: the page showing (set by app.py)
# and the last error show_error displayed.
PAGE_KEY = "_duckbrain_page"
LAST_ERROR_KEY = "_duckbrain_last_error"

#: Session keys that belong to the browser session rather than to a project,
#: and so survive :func:`enter_project`. Everything else is page state.
_SESSION_KEYS = frozenset({"project_dir", _TOAST_QUEUE, PAGE_KEY, LAST_ERROR_KEY, "_report_text"})


def session_project() -> str:
    """This browser session's project: the one it opened, else the one named at launch.

    Read from session state, which is per session. ``$DUCKBRAIN_PROJECT_DIR``
    is only the launch-time default (the OnDemand form, a test) and the GUI
    never writes it: it is process-wide, and Streamlit serves every tab from one
    process, so a switch in one tab used to change the project another tab's
    pages loaded their config from.
    """
    from duckbrain.config import PROJECT_ENV

    return st.session_state.get("project_dir") or os.environ.get(PROJECT_ENV, "")


@contextmanager
def reported_save(where: str | os.PathLike[str]) -> Iterator[None]:
    """Run a save, and what follows it, or say why it failed.

    Put the save *and* its success message or rerun inside the block: an
    ``OSError`` (a read-only project, another member's file, a full quota)
    skips the rest of the block and shows an error naming *where*, instead of
    a traceback. The page below still renders.
    """
    try:
        yield
    except OSError as exc:
        reason = exc.strerror or str(exc)
        st.error(
            f"Could not save to `{exc.filename or where}`: {reason}. Nothing was "
            "saved; check that you can write there (group permissions, quota)."
        )


def enter_project(project_dir: str) -> None:
    """Make *project_dir* this session's project, leaving the last one's page state behind.

    Page state is keyed by widget, not by project: a QC note under
    ``reason_<run>``, the QSIPrep resolution, fMRIPrep flags, a planned
    participant count. Switching kept all of it, so project B's pages opened
    showing, and would save or submit, what had been entered for project A.
    Clearing on a real switch is the whole fix; reopening the same project
    (by another spelling of its path, too) keeps everything.
    """
    from duckbrain.config import remember_project

    previous = session_project()
    if previous and os.path.realpath(previous) != os.path.realpath(project_dir):
        for key in list(st.session_state.keys()):
            if key not in _SESSION_KEYS:
                del st.session_state[key]
    st.session_state["project_dir"] = project_dir
    try:
        remember_project(project_dir)
    except OSError:
        pass  # the recent-projects menu is a convenience; opening must not fail on it


# ---- "Not ready yet" --------------------------------------------------------
#
# A page that cannot run yet is the ordinary state of a new project, not a
# fault, so it gets an info box rather than an error. The box names the missing
# step in plain words and links to the page that does it. Before this helper,
# each page wrote its own: two named config keys or told a student to "ingest
# data first" with no project open (usability F15).

SETUP_PAGE = "views/1_Project_Setup.py"
PIPELINE_PAGE = "views/0a_Pipeline.py"
STATUS_PAGE = "views/0_Project_Status.py"
GUIDE_PAGE = "views/6_Guide.py"


def not_ready(message: str, page: str, link_label: str) -> NoReturn:
    """Stop the page: say what is missing, and link to the page that fixes it."""
    st.info(message)
    try:
        st.page_link(page, label=link_label, icon=":material/arrow_forward:")
    except Exception:
        # Outside st.navigation (page tests, one-page debug runs) page_link
        # raises; the label still says where to go.
        st.caption(link_label)
    st.stop()


def require_project(config: Config) -> None:
    """Stop with a pointer to Setup unless a project is open."""
    if not (config.get("paths") or {}).get("bids_dir"):
        not_ready(
            "No project is open yet. Open one or create one in Project Setup.",
            SETUP_PAGE,
            "Go to Project Setup",
        )


def warn_unstated_versions(config: Config) -> None:
    """Say so when this project cannot launch a stage for want of a version.

    The Status board says it among its checks; this is for the other pages that
    submit jobs.
    """
    from duckbrain.core.consistency import check_unstated_versions

    for issue in check_unstated_versions(config):
        st.warning(issue.message)


def memory_box_default(memory: str | int | float, step: str) -> int:
    """Starting value of a "Memory (GB)" box: *step*'s configured allocation.

    Never below 1, and never a crash. A value that does not parse made
    parse_mem_gb raise, and one under 1 GB rounds to 0, below the box's
    min_value, which st.number_input raises on. Either ended the page. The box
    starts at 1 GB instead and says why; submission still checks the
    allocation against the tool's headroom.
    """
    from duckbrain.config import parse_mem_gb

    where = f"The {step} memory setting ({memory!r})"
    try:
        gb = parse_mem_gb(memory)
    except ValueError:
        st.warning(f"{where} is not a SLURM memory value, so the box starts at 1 GB.")
        return 1
    if gb < 1:
        st.warning(f"{where} is under 1 GB, so the box starts at 1 GB.")
        return 1
    return gb


def show_error(prefix: str, exc: Exception) -> None:
    """Render *exc* as an ``st.error``, plus the traceback when it would help.

    A ``PipelineError`` message is written for a human and names its own remedy,
    so the message is the whole story. Anything else reaching a page's catch-all
    is a bug, and its one useful artifact is the traceback — which otherwise goes
    only to the Streamlit server's stdout, a stream a browser user cannot see
    (under OnDemand it is buried in the session's ``output.log``). Surfacing it
    here, stamped with the serving checkout's version, makes a pasted report
    diagnosable by someone with no shell access to the tree that produced it.
    """
    st.error(f"{prefix}: {exc}")
    from duckbrain.core.pipeline import PipelineError

    if isinstance(exc, PipelineError):
        return
    from duckbrain.core.bids_metadata import duckbrain_version

    trace = "".join(traceback.format_exception(exc))
    # Kept for "Report a problem" (core/bug_report.py), which bundles the last
    # error this session showed. Only the last: the one on screen is what the
    # user is asking about.
    st.session_state[LAST_ERROR_KEY] = {
        "page": st.session_state.get(PAGE_KEY, ""),
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "message": f"{prefix}: {exc}",
        "trace": trace,
    }
    with st.expander("Details for a bug report"):
        st.code(f"duckbrain {duckbrain_version()}\n\n{trace}", language="text")
        st.caption("**Report a problem**, at the top of the page, bundles this with the logs.")


def _nearest_dir(path: str) -> Path:
    """Deepest existing directory at or above *path* (home as last resort)."""
    p = Path(path) if path else Path.home()
    for candidate in (p, *p.parents):
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return Path.home()


def _list_subdirs(cwd: Path) -> list[tuple[str, str]]:
    """Visible subfolders of *cwd* as ``(name, access)``, sorted by name.

    ``access`` is ``"yours"`` (you can open it and its group is one of yours),
    ``"open"`` (you can open it through some other permission), or ``"closed"``.
    Raises ``OSError`` when *cwd* itself cannot be listed.

    This is what lets a newcomer find their own PIRG in ``/projects``: about 270
    folders, of which a student can open a handful (F25, duckbrain-usability
    review). Group ownership is the signal a PIRG carries; ``os.access`` is the
    one that decides whether a click goes anywhere.
    """
    groups = set(os.getgroups())
    entries = []
    with os.scandir(cwd) as it:
        for e in it:
            if e.name.startswith("."):
                continue
            try:
                if not e.is_dir():
                    continue
                gid = e.stat().st_gid
            except OSError:
                continue
            if not os.access(e.path, os.R_OK | os.X_OK):
                access = "closed"
            elif gid in groups:
                access = "yours"
            else:
                access = "open"
            entries.append((e.name, access))
    return sorted(entries)


def directory_picker(
    label: str,
    *,
    key: str,
    default: str = "",
    must_exist: bool = False,
    allow_create: bool = False,
    help: str | None = None,
    reset_on: object = None,
    browse_from: str = "",
) -> str:
    """A server-side directory browser that works like a file manager.

    The GUI runs on the compute node, so this browses the *server's* filesystem
    (a native OS dialog would open on the wrong machine; a recursive-glob tree
    component would choke on large HPC trees). It lists one level at a time
    (a single ``iterdir``).

    Selection model: the text field holds the **committed** selection (type or
    paste a path directly). The "Browse" expander below it navigates without
    committing — clicking folders/breadcrumbs reruns only a fragment, not the
    whole page — until **✓ Use this folder** commits the browsed directory.
    With ``allow_create`` a new folder can be made. Returns the committed path.

    ``reset_on`` is the context the selection belongs to (the active project, say).
    Pass it whenever ``default`` is derived from something that can change mid
    session: when its value changes the picker re-seeds from ``default`` instead
    of holding a selection that now belongs to somewhere else.

    ``browse_from`` makes the picker start with **nothing** selected and the
    browser open there instead. For a choice that must be made on purpose: the
    project picker used to seed ``/projects`` itself, marked "✓ Selected", next
    to the page's only primary button — and a new user's first click made
    ``/projects`` the project root.
    """
    sel_key = f"__dp_{key}"  # committed selection (= text input state)
    cwd_key = f"__dp_{key}_cwd"  # directory the browser is currently showing
    new_key = f"__dp_{key}_new"
    err_key = f"__dp_{key}_err"
    flt_key = f"__dp_{key}_flt"

    # The committed selection is sticky for the whole session, which is right while
    # the context holds and wrong the moment it changes: after switching projects
    # the picker kept showing the PREVIOUS project's path — with a green
    # "✓ Selected:" on it — and saving wrote it into the new project (TODO #17.7).
    # `reset_on` is that context. When it changes, re-seed from `default`; when it
    # is None the behavior is exactly as before (seed once, never again).
    seed_key = f"__dp_{key}_seed"
    _stale = seed_key in st.session_state and st.session_state[seed_key] != reset_on
    if sel_key not in st.session_state or _stale:
        st.session_state[sel_key] = default or ("" if browse_from else str(Path.home()))
        st.session_state[cwd_key] = str(_nearest_dir(st.session_state[sel_key] or browse_from))
        st.session_state[seed_key] = reset_on
    if cwd_key not in st.session_state:
        st.session_state[cwd_key] = str(_nearest_dir(st.session_state[sel_key] or browse_from))

    def _typed() -> None:
        st.session_state[cwd_key] = str(_nearest_dir(st.session_state[sel_key] or browse_from))

    def _commit() -> None:
        # runs before widgets instantiate, so writing the text input's state is legal
        st.session_state[sel_key] = st.session_state[cwd_key]

    def _goto(target: Path) -> None:
        st.session_state[cwd_key] = str(target)
        st.session_state[flt_key] = ""

    def _create() -> None:
        name = (st.session_state.get(new_key) or "").strip()
        if name:
            target = Path(st.session_state[cwd_key]) / name
            try:
                target.mkdir(parents=True, exist_ok=True)
                _goto(target)
                st.session_state[new_key] = ""
            except OSError as e:
                st.session_state[err_key] = str(e)

    st.text_input(
        label,
        key=sel_key,
        on_change=_typed,
        help=help or "Type / paste a path, or pick one with Browse below.",
    )

    @st.fragment
    def _browser() -> None:
        cwd = Path(st.session_state[cwd_key])

        # breadcrumb — click any segment to jump straight there. The root crumb
        # says "(root)" as well as "/": a bare "/" was a glyph-only control (read
        # out as "slash" or not at all), and 16 px wide, under WCAG 2.5.8's 24 px
        # target minimum (usability F42, F44).
        crumbs = cwd.parts
        with st.container(horizontal=True, gap=None, vertical_alignment="center"):
            for i, part in enumerate(crumbs):
                if i >= 2:
                    st.markdown("/")
                st.button(
                    "/ (root)" if part == "/" else part,
                    key=f"{key}_bc{i}",
                    type="tertiary",
                    on_click=_goto,
                    args=(Path(*crumbs[: i + 1]),),
                )

        bar = st.columns([3, 1]) if allow_create else st.columns([1])
        flt = bar[0].text_input(
            "filter", key=flt_key, placeholder="filter folders…", label_visibility="collapsed"
        )
        if allow_create:
            with bar[1].popover(":material/add: New", width="stretch"):
                st.text_input("New folder name", key=new_key, placeholder="folder name")
                st.button("Create here", key=f"{key}_mk", on_click=_create)
                if err := st.session_state.pop(err_key, None):
                    st.error(f"Could not create folder: {err}")

        entries: list[tuple[str, str]] = []
        unreadable = False
        try:
            entries = _list_subdirs(cwd)
        except OSError:
            unreadable = True

        # Where a listing crosses a permission boundary (``/projects``: ~270 PIRGs,
        # a student can open a handful), your groups go first and say so, and the
        # folders you can't open are hidden unless asked for. A filter shows them
        # anyway, marked, so typing a PIRG you aren't in says "no access" rather
        # than "no match". Where nothing is closed (your home, a project) the list
        # is plain alphabetical, as before: there every folder would be "yours".
        n_closed = sum(access == "closed" for _, access in entries)
        show_closed = True
        if n_closed and not flt:
            show_closed = st.checkbox(
                f"Show {n_closed} folder{'s' if n_closed != 1 else ''} you can't open",
                key=f"{key}_closed",
            )
        if n_closed:
            rank = {"yours": 0, "open": 1, "closed": 2}
            entries = sorted(entries, key=lambda e: rank[e[1]])
        if not show_closed:
            entries = [e for e in entries if e[1] != "closed"]
        if flt:
            entries = [e for e in entries if flt.lower() in e[0].lower()]

        with st.container(height=_DP_LIST_HEIGHT, border=True):
            if unreadable:
                st.caption(":material/block: cannot read this directory")
            elif not entries:
                st.caption("(no subfolders here)" if not flt else "(no folders match the filter)")
            else:
                for i, (name, access) in enumerate(entries[:_DP_MAX_BUTTONS]):
                    suffix = ""
                    if n_closed and access == "yours":
                        suffix = " — your group"
                    elif access == "closed":
                        suffix = " — no access"
                    st.button(
                        f"{name}{suffix}",
                        icon=":material/folder:",
                        key=f"{key}_d{i}",
                        type="tertiary",
                        on_click=_goto,
                        args=(cwd / name,),
                        disabled=access == "closed",
                    )
                if len(entries) > _DP_MAX_BUTTONS:
                    st.caption(f"… {len(entries) - _DP_MAX_BUTTONS} more — narrow with the filter")

        if st.button(
            "Use this folder",
            icon=":material/check:",
            key=f"{key}_use",
            type="primary",
            on_click=_commit,
        ):
            st.rerun(scope="app")  # propagate the new selection to the whole page

    with st.expander(":material/folder_open: Browse"):
        _browser()

    # Declared, not coerced: every write to this key above is a string, and the
    # annotation is where that says so. `st.session_state` hands back `Any`.
    sel: str = st.session_state[sel_key]
    try:
        is_dir = bool(sel) and Path(sel).is_dir()
    except OSError:  # a parent you cannot enter: is_dir raises, not False
        st.caption(f":material/warning: cannot check `{sel}`: no permission on a parent folder")
        return sel
    if not sel:
        st.caption("No folder selected.")
    elif is_dir:
        st.caption(f"✓ Selected: `{sel}`")
    elif must_exist:
        st.caption(f":material/warning: does not exist: `{sel}`")
    else:
        st.caption(f"↳ will be created: `{sel}`")

    return sel


# --- Fieldmap group colour tokens -------------------------------------------
# Which fieldmap pair corrects which run is a *relation*, and it is read across
# three surfaces on the Conversion page (the series table, the group list, the
# binding editor). Giving each group one stable colour across all of them is what
# lets the eye do that join instead of working memory. See TODO #13 /
# docs/conversion-legibility.md.
#
# The colour is always paired with the group's label, never used alone: roughly
# 1 in 12 men has some colour vision deficiency, and a binding perceivable only
# as a hue is a binding some users cannot perceive. The emoji also survives
# `st.dataframe`, which renders cells as plain text — no markdown, no styling.
_FMAP_SWATCHES = [
    ("●", "blue"),
    ("●", "green"),
    ("●", "orange"),
    ("●", "violet"),
    ("●", "red"),
]
_NO_FMAP_SWATCH = ("○", "gray")


def fmap_label(group: str | None) -> str:
    """Human label for a fieldmap group key.

    The empty string is a real group key — the session with a single unnamed
    pair — so it needs a name of its own rather than reading as missing.
    """
    if group is None:
        return "no fieldmap"
    return group if group else "(unnamed)"


def fmap_swatches(groups: Iterable[str]) -> dict[str, tuple[str, str]]:
    """Assign each group an ``(emoji, badge_colour)`` pair, stable by order.

    Order is the caller's iteration order over the detected groups, which is
    acquisition order — so the first pair shot is always the first colour, for
    every subject in a study.
    """
    return {group: _FMAP_SWATCHES[i % len(_FMAP_SWATCHES)] for i, group in enumerate(groups)}


def fmap_token(group: str | None, swatches: dict[str, tuple[str, str]]) -> str:
    """Plain-text ``● encoding`` token — safe inside a dataframe cell.

    The dot is the same glyph the badge carries, and the label is what joins the
    two: a Styler can't colour an editable column, and the emoji circles this
    used to carry render as empty boxes where no emoji font is installed.
    """
    emoji, _ = swatches.get(group, _NO_FMAP_SWATCH) if group is not None else _NO_FMAP_SWATCH
    return f"{emoji} {fmap_label(group)}"


def fmap_group_detail(members: dict[str, int]) -> str:
    """``AP = Series 3 · PA = Series 4``, or a gradient-echo pair's halves.

    A group holds either an SE-EPI pair (``ap``/``pa``) or a GRE pair
    (``magnitude``/``phasediff``). Spelling every group as AP/PA showed each
    complete GRE pair as two dashes.
    """
    roles = (
        (("magnitude", "Magnitude"), ("phasediff", "Phase difference"))
        if "magnitude" in members or "phasediff" in members
        else (("ap", "AP"), ("pa", "PA"))
    )
    return " &nbsp;·&nbsp; ".join(
        f"{label} = Series {members[role] if role in members else '—'}" for role, label in roles
    )


def fmap_badge(group: str | None, swatches: dict[str, tuple[str, str]]) -> str:
    """Markdown badge for the same group — for use outside dataframes."""
    emoji, colour = swatches.get(group, _NO_FMAP_SWATCH) if group is not None else _NO_FMAP_SWATCH
    return f":{colour}-badge[{emoji} {fmap_label(group)}]"


# ---------------------------------------------------------------------------
# Embedding a tool-produced HTML report (MRIQC, fMRIPrep)
# ---------------------------------------------------------------------------
#
# The figures these reports reference have to come from *some* URL, and the one
# URL duckbrain is certain of is Streamlit's own media endpoint: same origin as
# the page, so OnDemand's reverse proxy carries it with no route, launch flag or
# symlink of ours. The alternatives were each rejected for a reason worth
# recording, since they look attractive from the outside:
#
# * Streamlit's ``server.enableStaticServing`` cannot reach a project directory.
#   Its handler resolves symlinks and then requires the result to stay under the
#   static root, so a symlink *into* ``derivatives/`` is answered with 400; and
#   making the static folder itself the symlink trips the 1 GB size check at
#   startup, which disables static serving silently. (``divatten_beta_v2``'s
#   derivatives are 34 GB.)
# * A deep link into OnDemand's Files app is not portable — it does not exist in
#   the SSH-tunnel workflow, and it would put the app's URL into duckbrain.
#
# Media files are registered per script run and garbage-collected by Streamlit
# on the next one, so only the report being looked at is ever held in memory.

_REPORT_MIMETYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".css": "text/css",
    ".js": "text/javascript",
}


def _media_url_prefix() -> str:
    """Base path the app is served under, for prefixing Streamlit media URLs.

    ``MediaFileManager`` returns a server-absolute ``/media/<id>.<ext>``, which
    is right only when the app is at the root. Under OnDemand it is served at
    ``/node/<host>/<port>/``, and the un-prefixed URL 404s — the same class of
    bug as the relative report link this whole module exists to fix.
    """
    base = (st.get_option("server.baseUrlPath") or "").strip("/")
    return f"/{base}" if base else ""


def _serve_report_asset(path: Path, coordinates: str) -> str | None:
    """Register one asset with Streamlit's media manager; return its URL."""
    from streamlit.runtime import get_instance

    mimetype = _REPORT_MIMETYPES.get(path.suffix.lower())
    if mimetype is None:
        return None
    try:
        url = get_instance().media_file_mgr.add(str(path), mimetype, coordinates)
    except Exception:
        # No runtime (bare mode), or the file became unreadable. Reported to the
        # user by the caller rather than left as a figure that silently vanishes.
        return None
    return _media_url_prefix() + url


def embed_tool_report(report_path: Path, *, height: int = 1200) -> bool:
    """Render an MRIQC/fMRIPrep HTML report inline. True if it was complete.

    The report goes into an iframe, which is what lets a whole Bootstrap page
    with its own scripts render inside the app at all. ``st.iframe`` arrived in
    Streamlit 1.56 and replaces ``st.components.v1.html``, whose announced
    removal date (2026-06-01) has passed — that is why ``pyproject.toml`` floors
    at 1.56 rather than 1.48.

    The markup is passed as a **string**, not a ``Path``. ``st.iframe`` sniffs
    its argument in order — URL, existing file, ``/``-prefixed relative URL, raw
    HTML — and a ``Path`` takes the file branch, which re-reads the file from
    disk and so discards the asset-link rewriting below that is the whole point
    of this function. A string cannot reach that branch: the file check rejects
    anything containing ``<`` before it touches the filesystem. Keep ``height``
    an ``int`` too: ``"content"`` makes Streamlit inject a sizing script and a
    ``MutationObserver`` over the whole document into the report, which is a lot
    to ask of a nireports page that already carries its own scripts.

    That iframe is *not* an origin boundary, and this docstring used to say it
    was. Streamlit sandboxes with ``allow-same-origin`` **and** ``allow-scripts``
    together, which leaves the sandbox with nothing left to withhold: a ``srcdoc``
    document then inherits the parent's origin, and under OnDemand that origin is
    shared with the OnDemand dashboard. The flags are Streamlit's to set, not
    ours, and ``st.iframe`` sets the same ones — one shared list in
    ``static/js/IFrameUtil.*.js`` serves both — so this swap neither costs nor
    buys any isolation. What actually bounds the risk is that these reports are
    generated by MRIQC and fMRIPrep from the user's own data on the user's own
    cluster, so treat the containment in ``core.report_embed.resolve_asset`` —
    which decides what may be *read and served* — as the control that is really
    doing work. Re-checked against Streamlit 1.59.1 on 2026-08-03.
    """
    from duckbrain.core.report_embed import hide_rating_widget, rewrite_asset_links

    report_path = Path(report_path)
    try:
        raw = report_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        st.error(f"Could not read `{report_path}` — {exc}")
        return False

    counter = itertools.count()
    html, unresolved = rewrite_asset_links(
        raw,
        report_path.parent,
        lambda p: _serve_report_asset(p, f"duckbrain-report.{report_path.name}.{next(counter)}"),
    )

    if unresolved:
        st.warning(
            f"{len(unresolved)} figure(s) in this report could not be served and "
            f"are missing below: {', '.join(unresolved[:3])}"
            + ("…" if len(unresolved) > 3 else "")
            + ". Download the report to see it whole."
        )

    st.iframe(hide_rating_widget(html), height=height)
    return not unresolved
