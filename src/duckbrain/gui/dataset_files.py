"""The dataset's own files on the Project page: what each says now, and changing it.

Each is shown as it is on disk. **Update** adds what is missing and keeps the rest,
and says beforehand what it would add. **Start over** writes the file again from
nothing, so it asks first and keeps the old one in ``code/replaced/``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import streamlit as st

from duckbrain.config import external_bids
from duckbrain.core.bids_metadata import (
    converter_generated_by,
    dataset_description,
    dataset_extra_fields,
    generate_participants_from_bids,
    generate_participants_from_sourcedata,
    set_aside,
    unlisted_participants,
    write_dataset_description,
)
from duckbrain.gui.components import queue_toast, reported_save

if TYPE_CHECKING:
    from duckbrain.config import Config


def _where(path: Path) -> None:
    if path.exists():
        changed = datetime.fromtimestamp(path.stat().st_mtime)
        st.caption(f"`{path}` · last changed {changed:%Y-%m-%d %H:%M}")
    else:
        st.caption(f"`{path}` · not written yet")


def _buttons(
    path: Path,
    write: Callable[[bool], object],
    *,
    nothing_to_add: bool,
    unreadable: bool,
    loses: str,
) -> None:
    """**Create**, or **Update** and **Start over**. ``write(fresh)`` does the writing."""

    def do(fresh: bool, said: str) -> None:
        with reported_save(path):
            kept = set_aside(path) if fresh else None
            write(fresh)
            queue_toast(said + (f". The old one is `{kept}`" if kept else ""))
            st.rerun()

    if not path.exists():
        if st.button(f"Create {path.name}", key=f"create_{path.name}", disabled=nothing_to_add):
            do(False, f"Created {path.name}")
        return
    update, over = st.columns(2)
    if update.button(
        f"Update {path.name}",
        key=f"update_{path.name}",
        disabled=nothing_to_add or unreadable,
        width="stretch",
    ):
        do(False, f"Updated {path.name}")
    with over.popover("Start over", width="stretch"):
        st.markdown(f"Writes `{path.name}` again from nothing. {loses}")
        st.caption("A copy of the present file is kept in the project's `code/replaced/`.")
        if st.button(f"Replace {path.name}", key=f"replace_{path.name}"):
            do(True, f"Wrote {path.name} again")


def participants(config: Config) -> None:
    paths = config["paths"]
    root = Path(paths["bids_dir"])
    path = root / "participants.tsv"
    adopted = external_bids(config)
    source = root if adopted else Path(paths["sourcedata_dir"])
    st.subheader("participants.tsv")
    st.caption("One row per person in the dataset.")
    _where(path)
    table = None
    if path.exists():
        try:
            # As text: pandas would show 21 as 21.0 beside an n/a, and n/a as None.
            table = pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False)
        except (OSError, ValueError) as exc:
            st.warning(f"This file can't be read as a table: {exc}")
        else:
            st.dataframe(table, width="stretch", hide_index=True)
    unreadable = path.exists() and (table is None or "participant_id" not in table.columns)
    if unreadable and table is not None:
        st.warning("This file has no `participant_id` column, so it can't be updated.")
    anyone = any(d.is_dir() for d in source.glob("sub-*"))
    new = [] if unreadable else unlisted_participants(root, source)
    if not anyone:
        st.info(
            "This project has no subject folders yet."
            if adopted
            else "No scans have been imported yet, so there is nobody to list. Import them "
            "under **Scanner files** on the Pipeline page. If this dataset was converted "
            "outside duckbrain, say so there under **BIDS dataset**."
        )
    elif new:
        named = ", ".join(new[:8]) + (f" and {len(new) - 8} more" if len(new) > 8 else "")
        source_said = (
            "duckbrain has no DICOMs for them, so sex and age are written as n/a."
            if adopted
            else "Sex and age are read from their DICOMs."
        )
        kept = " Rows already there stay as they are." if table is not None else ""
        verb = "Updating adds" if path.exists() else "Creating it lists"
        st.markdown(f"{verb} {len(new)}: {named}. {source_said}{kept}")
    elif not unreadable:
        st.markdown("Everybody is listed.")

    def write(fresh: bool) -> None:
        with st.spinner("Reading who is in the project…"):
            if adopted:
                generate_participants_from_bids(root, append=not fresh)
            else:
                generate_participants_from_sourcedata(source, root, append=not fresh)

    _buttons(
        path,
        write,
        nothing_to_add=not new,
        unreadable=unreadable or not anyone,
        loses="Columns, values and rows added by hand are not carried over.",
    )


def description(config: Config) -> None:
    root = Path(config["paths"]["bids_dir"])
    path = root / "dataset_description.json"
    st.subheader("dataset_description.json")
    st.caption("What the dataset is, who made it, and with which tools. BIDS requires it.")
    _where(path)
    present: dict[str, Any] | None = None
    if path.exists():
        try:
            read = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            st.warning(f"This file can't be read, so it can't be updated: {exc}")
        else:
            if isinstance(read, dict):
                present = read
                st.code(json.dumps(read, indent=2, ensure_ascii=False), language=None)
            else:
                st.warning("This file doesn't hold a description, so it can't be updated.")
    wanted: dict[str, Any] = {
        "name": config.get("project", {}).get("name", ""),
        "extra_fields": dataset_extra_fields(config),
        "generated_by": converter_generated_by(config),
    }
    after = dataset_description(root, **wanted)
    changes = [k for k in after if present is None or present.get(k) != after[k]]
    if present is not None:
        st.markdown(
            f"Updating changes {', '.join(f'`{k}`' for k in changes)}, and keeps every other field."
            if changes
            else "It matches the project's settings."
        )
        if changes:
            with st.expander("The changed fields"):
                st.code(
                    json.dumps({k: after[k] for k in changes}, indent=2, ensure_ascii=False),
                    language=None,
                )
    st.caption(
        "The name and authors come from duckbrain's settings for this project, under "
        "**BIDS dataset** on the Pipeline page."
    )
    _buttons(
        path,
        lambda fresh: write_dataset_description(root, **wanted, fresh=fresh),
        nothing_to_add=not changes,
        unreadable=path.exists() and present is None,
        loses="Fields added by hand, such as a license or funding, are not carried over.",
    )
