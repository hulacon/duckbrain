"""Catalog sweep: index every BIDS dataset under a root with bids2table.

Discovers each dataset (raw + derivatives), indexes it, writes one parquet per
dataset plus a consolidated DuckDB catalog (``files`` and ``datasets`` tables),
and returns a report with per-dataset row counts, wall times, and failures.
A dataset that fails to index is recorded in the report and the ``datasets``
table, never fatal — failures are data here.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import tempfile
import time
from collections.abc import Sequence
from typing import Any

# bids2table resolves its AnyPath alias through cloudpathlib, whose flavour
# probing breaks on plain POSIX paths under recent pathlib — pinning the alias
# to pathlib.Path before bids2table imports it sidesteps that. A
# cloudpathlib/pathlib incompatibility, not a bids2table bug; local filesystem
# indexing loses nothing.
import bids2table._pathlib as _b2t_pathlib

_b2t_pathlib.AnyPath = pathlib.Path

import bids2table as b2t  # noqa: E402
import duckdb  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

#: Path components that mark a discovered dataset as pipeline-internal
#: (scratch, logs, caches, staging inputs) rather than a canonical data
#: product. Rule-driven, not curated: nested trees like ``hippunfold/work``,
#: ``nordic/bids_input``, ``pattern_similarity/cache`` come and go with
#: pipeline runs.
INTERNAL_COMPONENTS: frozenset[str] = frozenset(
    {"work", "logs", "log", "cache", ".cache", "tmp", "scratch", "bids_input"}
)


def dataset_slug(root: pathlib.Path, dataset: pathlib.Path) -> str:
    """Filesystem-safe name for a dataset's parquet file, distinct per dataset.

    The readable part alone collided: the root and a dataset at ``raw/`` were
    both ``raw``, and ``a/b`` and ``a__b`` were both ``a__b``, so one parquet
    file silently replaced the other. A short hash of the relative path makes
    the name unique. Nothing reads these files by name: the sweep deletes them
    all first and builds the catalog from a glob.
    """
    rel = str(dataset.relative_to(root))
    readable = "raw" if rel == "." else rel.replace("/", "__")
    return f"{readable}-{hashlib.sha256(rel.encode()).hexdigest()[:10]}"


def dataset_kind(rel: str) -> str:
    """``internal`` when any path component names pipeline scratch, else
    ``canonical``. A release cut is a filter over canonical datasets — scope
    is a query, not an indexer decision."""
    if rel == ".":
        return "canonical"
    parts = set(rel.split("/"))
    return "internal" if parts & INTERNAL_COMPONENTS else "canonical"


def _source_reference(src: dict[str, Any]) -> str:
    """One SourceDatasets entry as the reference it names, or "" for none.

    BIDS allows an entry with only a ``DOI``. Read as ``URL: ""`` it resolved to
    the dataset's own directory and recorded the dataset as its own source; a
    ``"URL": null`` became the string ``"None"``.
    """
    url = src.get("URL")
    if url not in (None, ""):
        return str(url)
    doi = src.get("DOI")
    if doi in (None, ""):
        return ""
    doi = str(doi)
    return doi if doi.startswith("doi:") else f"doi:{doi}"


def read_provenance(root: pathlib.Path, dataset: pathlib.Path) -> dict[str, Any]:
    """Provenance from dataset_description.json: pipeline, version, sources.

    Sources (SourceDatasets URLs, written tree-relative) are resolved to
    root-relative paths; the raw dataset resolves to ``raw``. A BIDS URI
    (``bids:<name>:<path>``) resolves through ``DatasetLinks``. A URL that does
    not resolve to an existing directory under *root* is kept as written and
    also listed under ``unresolved_sources`` — resolution is against the
    dataset's own directory, so a root-relative ``derivatives/x`` or a
    malformed ``bids:`` URI lands on a path inside this dataset that is not its source.
    Valid JSON of the wrong shape is a ``provenance_error``, like invalid JSON:
    this runs outside the sweep's per-dataset ``try``."""
    dd = dataset / "dataset_description.json"
    if not dd.exists():
        return {}
    try:
        meta = json.loads(dd.read_text())
        generated_by = (meta.get("GeneratedBy") or [{}])[0]
        urls = [
            u for u in (_source_reference(src) for src in meta.get("SourceDatasets") or []) if u
        ]
        links = meta.get("DatasetLinks") or {}
        if not isinstance(links, dict):
            raise TypeError(f"DatasetLinks is a {type(links).__name__}, not an object")
        prov = {
            "ds_name": meta.get("Name"),
            "dataset_type": meta.get("DatasetType"),
            "pipeline": generated_by.get("Name"),
            "pipeline_version": generated_by.get("Version"),
        }
    except Exception as exc:
        return {"provenance_error": f"{type(exc).__name__}: {exc}"}
    sources: list[str] = []
    unresolved: list[str] = []
    for url in urls:
        if "://" in url or url.startswith("doi:"):
            sources.append(url)  # DOI/remote URL: keep verbatim
            continue
        path: pathlib.Path | None = dataset / url
        if url.startswith("bids:"):
            # bids:<name>:<path> — <name> is a DatasetLinks key, empty for this
            # dataset. Anything else (`bids:derivatives/x`) is not a BIDS URI.
            name, colon, rest = url[len("bids:") :].partition(":")
            link = str(links.get(name, "")) if name else "."
            if "://" in link or link.startswith("doi:"):
                sources.append(url)  # links to a remote dataset: keep verbatim
                continue
            # The path is dataset-relative; a leading "/" would make it absolute
            # and step out of the linked dataset.
            path = dataset / link / rest.lstrip("/") if colon and link else None
        target: pathlib.Path | None = None
        if path is not None:
            try:
                target = path.resolve()
                resolved = target.relative_to(root)
            except (ValueError, OSError):
                target = None
        if target is None or not target.is_dir():
            sources.append(url)  # unresolvable: keep verbatim, and say so
            unresolved.append(url)
            continue
        sources.append("raw" if str(resolved) == "." else str(resolved))
    prov["sources"] = ";".join(sources) or None
    if unresolved:
        prov["unresolved_sources"] = unresolved
    return prov


def index_dataset(root: pathlib.Path, dataset: pathlib.Path) -> pa.Table:
    """bids2table's rows for *dataset*, ``.bidsignore`` or not.

    From 2.4, bids2table leaves out what a dataset's ``.bidsignore`` lists, with
    no way to ask otherwise. That file is for the BIDS validator: fMRIPrep writes
    one naming its confounds, surfaces, boldrefs and transforms, because the
    standard does not define those names yet. The catalog answers "what exists",
    so it lists them. bids2table is given a temporary folder of links to the
    ``sub-*`` folders, which has no ``.bidsignore``, and the two columns that
    describe the folder are then set to the dataset's own. 2.4's columns from
    dataset_description.json are dropped: the ``datasets`` table has them.
    """
    with tempfile.TemporaryDirectory(prefix="duckbrain-catalog-") as tmp:
        stand_in = pathlib.Path(tmp) / "dataset"
        stand_in.mkdir()
        for subject in dataset.glob("sub-*"):
            if subject.is_dir():
                (stand_in / subject.name).symlink_to(subject.resolve())
        table = b2t.index_dataset(stand_in)
    rel = dataset.relative_to(root)
    own = {"dataset": str(pathlib.Path(root.name) / rel), "root": str(dataset)}
    for name, value in own.items():
        at = table.schema.get_field_index(name)
        table = table.set_column(at, name, pa.array([value] * table.num_rows, pa.string()))
    described = ("dataset_name", "dataset_type", "bids_version")
    return table.select([c for c in table.column_names if c not in described])


def run_sweep(
    root: pathlib.Path,
    out_dir: pathlib.Path,
    exclude: Sequence[str] = (),
) -> dict[str, Any]:
    """Sweep *root*, writing ``catalog.duckdb`` + ``catalog_parquet/`` + a JSON
    report into *out_dir*. Returns the report.

    *exclude* entries are root-relative dataset paths to skip (a skipped
    dataset still gets a ``datasets`` row, marked ``skipped``).
    """
    root = root.resolve()
    parquet_dir = out_dir / "catalog_parquet"
    parquet_dir.mkdir(parents=True, exist_ok=True)
    for stale in parquet_dir.glob("*.parquet"):
        stale.unlink()  # datasets can vanish between sweeps; never union stale files

    report: dict[str, Any] = {
        "root": str(root),
        "started_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "bids2table_version": getattr(b2t, "__version__", "unknown"),
        "duckdb_version": duckdb.__version__,
        "excluded": list(exclude),
        "datasets": [],
    }
    t_sweep = time.monotonic()

    for found in sorted(b2t.find_bids_datasets(root)):
        dataset = pathlib.Path(found)
        rel = str(dataset.relative_to(root)) if dataset != root else "."
        entry: dict[str, Any] = {
            "dataset": rel,
            "kind": dataset_kind(rel),
            "has_dataset_description": (dataset / "dataset_description.json").exists(),
            **read_provenance(root, dataset),
        }
        if "provenance_error" in entry:
            print(
                f"    WARN  {rel}: unreadable provenance: {entry['provenance_error']}", flush=True
            )
        if "unresolved_sources" in entry:
            unresolved = ", ".join(entry["unresolved_sources"])
            print(f"    WARN  {rel}: SourceDatasets not found: {unresolved}", flush=True)
        if any(rel == ex.rstrip("/") or rel.startswith(ex.rstrip("/") + "/") for ex in exclude):
            entry["skipped"] = "excluded"
            report["datasets"].append(entry)
            print(f"    skip  {rel}  (excluded)", flush=True)
            continue

        t0 = time.monotonic()
        try:
            table = index_dataset(root, dataset)
            slug = dataset_slug(root, dataset)
            # bids2table emits its own `dataset` column; ours is the
            # root-relative path, the stable join key across the sweep
            table = table.append_column(
                "dataset_relpath", pa.array([rel] * table.num_rows, pa.string())
            )
            pq.write_table(table, parquet_dir / f"{slug}.parquet")
            entry.update(rows=table.num_rows, seconds=round(time.monotonic() - t0, 1))
            print(f"{table.num_rows:8d}  {rel}  ({entry['seconds']}s)", flush=True)
        except Exception as exc:  # record and continue: failures are data here
            entry.update(
                error=f"{type(exc).__name__}: {exc}",
                seconds=round(time.monotonic() - t0, 1),
            )
            print(f"    FAIL  {rel}: {entry['error']}", flush=True)
        report["datasets"].append(entry)

    report["sweep_seconds"] = round(time.monotonic() - t_sweep, 1)

    db_path = out_dir / "catalog.duckdb"
    t0 = time.monotonic()
    # Closed on every path: a tier that raises released its exclusive lock
    # only when the frame died, which a caller keeping the traceback delays.
    with duckdb.connect(str(db_path)) as con:
        if any(parquet_dir.glob("*.parquet")):
            con.execute(
                "CREATE OR REPLACE TABLE files AS "
                "SELECT * FROM read_parquet(?, union_by_name=true)",
                [str(parquet_dir / "*.parquet")],
            )
        else:
            # Nothing indexed (every dataset failed or was excluded). read_parquet
            # raises on an empty glob, which aborted the sweep before it wrote the
            # datasets table and the report, the two places those failures are
            # recorded. An empty table with the indexer's own schema instead.
            empty = pa.Table.from_pylist(
                [], schema=b2t.get_arrow_schema().append(pa.field("dataset_relpath", pa.string()))
            )
            con.register("empty_files", empty)
            con.execute("CREATE OR REPLACE TABLE files AS SELECT * FROM empty_files")
            con.unregister("empty_files")
        counted = con.execute("SELECT count(*) FROM files").fetchone()
        n_files = int(counted[0]) if counted else 0
        con.execute(
            "CREATE OR REPLACE TABLE datasets ("
            " relpath VARCHAR, kind VARCHAR, name VARCHAR, dataset_type VARCHAR,"
            " pipeline VARCHAR, pipeline_version VARCHAR, sources VARCHAR,"
            " has_dataset_description BOOLEAN, skipped VARCHAR, error VARCHAR,"
            " n_rows BIGINT, index_seconds DOUBLE)"
        )
        con.executemany(
            "INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                [
                    d["dataset"],
                    d["kind"],
                    d.get("ds_name"),
                    d.get("dataset_type"),
                    d.get("pipeline"),
                    d.get("pipeline_version"),
                    d.get("sources"),
                    d["has_dataset_description"],
                    d.get("skipped"),
                    d.get("error"),
                    d.get("rows"),
                    d.get("seconds"),
                ]
                for d in report["datasets"]
            ],
        )
        con.execute(
            "CREATE OR REPLACE TABLE sweep_meta AS SELECT ? AS key, ? AS value",
            ["report", json.dumps(report)],
        )
    report["duckdb_seconds"] = round(time.monotonic() - t0, 1)
    report["total_rows"] = n_files

    report_path = out_dir / "catalog_sweep_report.json"
    report_path.write_text(json.dumps(report, indent=2))
    ok = sum(1 for d in report["datasets"] if "rows" in d)
    fail = sum(1 for d in report["datasets"] if "error" in d)
    warn = sum(
        1 for d in report["datasets"] if "provenance_error" in d or "unresolved_sources" in d
    )
    print(
        f"\n{ok} datasets indexed, {fail} failed, {warn} with provenance warnings, "
        f"{n_files} rows total "
        f"-> {db_path}\nreport: {report_path}",
        flush=True,
    )
    return report
