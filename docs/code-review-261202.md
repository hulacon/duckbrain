# Codebase Assessment Report — `duckbrain`

**Repository:** `hulacon/duckbrain` (`main` @ `64528af`)
**Assessment Date:** 2026-12-02
**Scope:** Full static audit of all Python modules under `src/duckbrain/` (~30,868 LOC across `core/`, `catalog/`, `gui/`, `slurm/`, and `config.py`), SLURM templates (`templates/sbatch/*.j2`), shell/MATLAB scripts (`scripts/`), Open OnDemand templates (`ondemand/`), configuration (`config/base.toml`, `environment.yml`, `pyproject.toml`), and `patches/qsiprep/26.0.0/`. No code was modified.

---

## Executive Summary

`duckbrain` exhibits strong engineering discipline: `ruff check .` passes with zero diagnostics, `ruff format --check .` confirms all 158 files are formatted, `pyproject.toml` enforces strict whole-package `mypy` checking and a 90% branch-coverage ratchet, and previous review findings (`docs/code-review-260722.md`) were thoroughly addressed with regression tests.

Despite this strong baseline, this audit identified **59 grouped findings** (5 Critical, 29 High, 18 Medium, 7 Low). Consistent with the project's documented failure profile, the highest-impact defects cluster at **cluster/runtime seams** (sbatch scripts, Singularity bind mounts, MATLAB invocation, environment setup), **multi-user / multi-project / multi-session state boundaries** (Streamlit `st.session_state`, SLURM job tagging, crash/staleness scoping), **DICOM/BIDS conversion edge cases** (Enhanced MR, `_ND` duplicates, GRE fieldmaps, complex BOLD), and the **new `duckbrain.catalog` engine** (SQL construction, sessionless joins, empty sweeps).

| Severity | Count | Primary Themes |
|---|---:|---|
| **Critical** | 5 | SQL injection in catalog engine; silent exit-0 on NORDIC MATLAB failures; broken `setup_env.sh` (`tomli_w`); cross-subject/project JSON override leak in Conversion GUI; OOD `password` access-token leak into SLURM jobs |
| **High** | 29 | Data loss in FreeSurfer recon import and QC decision writes; missing `--bids-filter-file` Singularity bind mounts; broken crash detection (`-maxdepth 2`, project-wide cutoff, missing `qsiprep`); path/space/twin bugs in NORDIC; cross-project GUI state corruption; stored XSS via unsanitized SVG iframe; DICOM/fieldmap/physio misclassifications; broken sessionless catalog joins |
| **Medium** | 18 | Multi-session provenance/staleness/job-tracking bugs; `project_key` symlink hash mismatch hiding labmates' jobs; HTTP/2 multi-cookie auth drop; non-UTF-8/non-atomic config saves; uncompressed `.nii` gaps; GUI widget/validation mismatches; catalog edge cases |
| **Low** | 7 | Unquoted paths in templates; unhandled OSError/timeout edges; minor regex/UI/provenance rough edges |

---

## Critical Findings

### F-01 · SQL injection & quote crashes in `catalog/expectations.py`
- **Location:** [`expectations.py`](../src/duckbrain/catalog/expectations.py#L122-L140), [`run_expectations`](../src/duckbrain/catalog/expectations.py#L160-L185), [`L238-L248`](../src/duckbrain/catalog/expectations.py#L238-L248)
- **Subsystem:** Catalog Engine (`duckbrain.catalog`)
- **Details:**
  1. `scope_predicate()` interpolates dataset-owned TOML values (`dataset`, `datatypes`, `suffixes`, `descs`, `exclude_suffixes`) directly into single-quoted SQL literals (`f"dataset_relpath = '{sc['dataset']}'"`, `f"'{v}'"`) with no escaping, and `run_expectations()` splices the result into `con.execute(f"CREATE OR REPLACE VIEW observed_units AS ... WHERE {scope_predicate(decl['scope'])} GROUP BY ALL")`. DuckDB executes multi-statement SQL in `con.execute()`, so a single quote in a third-party `dataset.toml` breaks out of the string literal and enables arbitrary SQL execution (or crashes with `ParserException`).
  2. Lines 165 and 181 interpolate `{root}` directly into `'...'` SQL string literals for `read_csv('{root}/sub-*/sub-*_sessions.tsv', ...)` and `read_csv('{root}/phenotype/*.tsv', ...)` (unlike `sweep.py:198-199`, which binds `?`). Any BIDS root containing an apostrophe crashes with `ParserException`.
  3. Empty `decl["scope"]` produces `WHERE  GROUP BY ALL` and an empty filter list (e.g., `datatypes = []`) produces `datatype IN ()`, both raising `ParserException`.
- **Fix:** Escape SQL string literals via a helper (`"'" + str(v).replace("'", "''") + "'"`) inside `scope_predicate()`, return `"FALSE"` for empty `scopes`/empty `IN` lists, and pass glob paths as bound `?` parameters in `read_csv(?, ...)`.

### F-02 · NORDIC MATLAB invocation silently exits `0` (or hangs) on errors, and `nordic_toolbox_dir` is never validated
- **Location:** [`nordic_denoise.sbatch.j2`](../templates/sbatch/nordic_denoise.sbatch.j2#L72-L78), [`nordic_denoise.m`](../scripts/nordic_denoise.m#L18-L64), [`build_nordic_matlab_command`](../src/duckbrain/core/nordic.py#L53-L93), [`_build_nordic`](../src/duckbrain/core/pipeline.py#L389-L451)
- **Subsystem:** Preprocessing (NORDIC) / SLURM Templates
- **Details:**
  - Both `nordic_denoise.sbatch.j2` and `build_nordic_matlab_command` invoke `matlab -nodisplay -nosplash -nodesktop -r "...; nordic_denoise(...); exit;"` while `nordic_denoise.m` uses plain `error(...)` with no `try/catch`. When `nordic_denoise` or `NIFTI_NORDIC` errors (missing toolbox, corrupt NIfTI, OOM), MATLAB aborts before `exit;`, drops to the `>>` prompt, reads EOF on `/dev/null`, and exits with status **`0`** (or hangs until walltime kill).
  - `_build_nordic` never checks that `paths.nordic_toolbox_dir` is set or exists (default `""` in `config/base.toml:45`), so launching NORDIC without a configured toolbox succeeds in SLURM with exit `0` and zero outputs.
  - `build_nordic_matlab_command` also interpolates paths through nested bash double quotes and MATLAB single quotes and leaves `matlab_module` unquoted—reintroducing the exact two-layer shell/MATLAB escaping hazard documented in `nordic_denoise.sbatch.j2:61-64`.
- **Fix:** Use `matlab -batch "..."` (available since R2019a; default module is `matlab/R2024a`) or wrap `-r` in `try, ...; exit(0); catch ME, fprintf(2, '%s\n', getReport(ME, 'extended')); exit(1); end`. Validate `paths.nordic_toolbox_dir` exists (and contains `NIFTI_NORDIC.m`) in `_build_nordic`, and quote/env-pass arguments in `build_nordic_matlab_command`.

### F-03 · `scripts/setup_env.sh` hard-fails on every fresh build due to stale `tomli_w` import after `tomlkit` migration
- **Location:** [`setup_env.sh`](../scripts/setup_env.sh#L195-L197), [`L265-L268`](../scripts/setup_env.sh#L265-L268)
- **Subsystem:** Environment & Packaging
- **Details:** Commit `106b899` replaced `tomli-w` with `tomlkit` in `pyproject.toml`, `environment.yml`, and `conda/lock-linux-64.txt`, but `scripts/setup_env.sh` still checks `tomli-w` in the pip-shadowing guard (line 197) and executes `import ..., tomli_w` in the smoke test (lines 265, 268). Running `./scripts/setup_env.sh` on a clean environment fails with `ModuleNotFoundError: No module named 'tomli_w'` before recording `.conda-prefix`, breaking new environment setup.
- **Fix:** Replace `tomli-w` with `tomlkit` on line 197 and `tomli_w` with `tomlkit` on lines 265 and 268.

### F-04 · Global `dcm2bids_json_override` / `dcm2bids_config_editor` session keys silently apply one subject's/project's JSON config to others
- **Location:** [`3_BIDS_Conversion.py`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L541), [`L777-L788`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L777-L788), [`L1021`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L1021), [`L1411-L1452`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L1411-L1452)
- **Subsystem:** GUI (BIDS Conversion)
- **Details:** Unlike `EDITOR_KEY`/`IMPORT_KEY`/`EDITS_KEY` (keyed on `{subject}_{session}`), the manual JSON override uses un-scoped global keys `"dcm2bids_json_override"` and `"dcm2bids_config_editor"`. Enabling *"Edit the JSON directly..."* on `sub-01` (or Project A) and switching to `sub-02` (or Project B) silently keeps `sub-01`'s JSON active as `effective_config`, so saving or submitting conversion writes and runs `sub-01`'s `SeriesNumber`s and `B0FieldIdentifier`s against `sub-02`.
- **Fix:** Scope override keys (and all conversion editor keys) to `(project_key, subject, session)` and/or clear page state when switching projects.

### F-05 · Open OnDemand session access token leaks into every SLURM job environment via exported `password`
- **Location:** [`before.sh.erb`](../ondemand/template/before.sh.erb#L18), [`script.sh.erb`](../ondemand/template/script.sh.erb#L70-L76), [`serve.py`](../src/duckbrain/gui/serve.py#L23-L26)
- **Subsystem:** Security / Open OnDemand
- **Details:** `serve.py` explicitly pops `DUCKBRAIN_ACCESS_TOKEN` from `os.environ` because *"Every job the GUI submits inherits this process's environment, and a token copied into job environments and scheduler records would outlive the session it guards."* However, `before.sh.erb` exports `password="$(create_passwd 32)"`, and `script.sh.erb` copies it to `DUCKBRAIN_ACCESS_TOKEN` without calling `unset password`. Consequently, `password` (the exact access token) remains in the Streamlit server's environment and is exported into every SLURM job submitted by the GUI (`sbatch` defaults to `--export=ALL`).
- **Fix:** Add `unset password` immediately after `export DUCKBRAIN_ACCESS_TOKEN="${password}"` in `ondemand/template/script.sh.erb` (and defensively `os.environ.pop("password", None)` in `serve.py`).

---

## High Findings

### F-06 · `freesurfer_recon.sbatch.j2` can permanently delete a finished 12–36 h recon or nest it into `$FINAL/sub-XX`
- **Location:** [`freesurfer_recon.sbatch.j2`](../templates/sbatch/freesurfer_recon.sbatch.j2#L115-L120)
- **Subsystem:** Preprocessing (FreeSurfer) / SLURM Templates
- **Details:** The script does not enable `set -e` and runs `mv "$STAGED" "$FINAL"` immediately followed by `rm -rf "${SUBJECTS_DIR_STAGING:?}"` and `exit 0`. If `mv` fails (permissions, GPFS error, target conflict), `rm -rf` **permanently deletes the completed recon** while reporting success (`exit 0`). Worse, if `$FINAL` was created as a directory by a concurrent job while `recon-all` was running, `mv` without `-T` silently moves `$STAGED` *inside* `$FINAL` as `$FINAL/sub-XX`, deletes staging, and exits `0`.
- **Fix:** Use `if ! mv -T "$STAGED" "$FINAL"; then echo "ERROR: ..."; exit 1; fi` before removing `${SUBJECTS_DIR_STAGING:?}`.

### F-07 · `--bids-filter-file` is never bind-mounted into fMRIPrep or QSIPrep Singularity containers
- **Location:** [`fmriprep.sbatch.j2`](../templates/sbatch/fmriprep.sbatch.j2#L78-L88), [`qsiprep.sbatch.j2`](../templates/sbatch/qsiprep.sbatch.j2#L74-L85), [`build_fmriprep_command`](../src/duckbrain/core/fmriprep.py#L297-L345), [`_build_fmriprep`](../src/duckbrain/core/pipeline.py#L270-L307), [`_build_qsiprep`](../src/duckbrain/core/pipeline.py#L658-L664)
- **Subsystem:** Preprocessing / Pipeline / SLURM Templates
- **Details:** Both `_build_fmriprep` and `_build_qsiprep` write the BIDS filter JSON to `Path(log_dir) / "bids_filter_....json"` (`<project>/code/logs/` or `<work_dir>/logs/`) and pass `--bids-filter-file`, but neither template nor `build_fmriprep_command` bind-mounts the filter file or its parent directory. When `use_nordic = true`, fMRIPrep's `bids_dir` is `<derivatives>/nordic/bids_format` (not `<project>`), so `<project>/code/logs/bids_filter_*.json` is guaranteed to lie outside every bound directory. The same failure occurs for non-NORDIC fMRIPrep and QSIPrep whenever `paths.log_dir` sits outside `bids_dir`. On systems without matching auto-binds (including `/gpfs/projects/...` on Talapas), the container fails immediately with `FileNotFoundError`.
- **Fix:** Bind `-B {{ (filter_file ~ ":" ~ filter_file ~ ":ro") | sh }}` (or its parent dir when distinct from `bids_dir`/`output_dir`) whenever `filter_file` is set in both templates and `build_fmriprep_command`.

### F-08 · Nipype crash-dump detection misses depth-4 subject crash dumps, omits QSIPrep, and suppresses crashes across staggered batch launches
- **Location:** [`qsiprep.sbatch.j2`](../templates/sbatch/qsiprep.sbatch.j2#L102-L105), [`fmriprep.sbatch.j2`](../templates/sbatch/fmriprep.sbatch.j2#L119-L122), [`consistency.py`](../src/duckbrain/core/consistency.py#L1174-L1180), [`_last_launched`](../src/duckbrain/core/consistency.py#L1222-L1262), verified against [`patches/qsiprep/.../base.py`](../patches/qsiprep/26.0.0/qsiprep/workflows/base.py#L85-L87)
- **Subsystem:** Consistency / SLURM Templates
- **Details:**
  1. **Depth mismatch:** QSIPrep 26.0.0 explicitly configures `crashdump_dir` as `<output_dir>/sub-<id>/log/<run_uuid>` (depth 4; fMRIPrep's `single_subject_wf` uses the same layout). Both `qsiprep.sbatch.j2` and `fmriprep.sbatch.j2` guard `rm -rf "$WORK_DIR"` with `find "$OUTPUT_DIR" -maxdepth 2 -name 'crash-*'`, and `consistency.py` uses `_CRASH_GLOBS = ("logs/crash-*", "crash-*")`. Neither descends to depth 4, so per-subject crash dumps are completely missed—deleting `$WORK_DIR` on exit-0 crashes and leaving the cockpit silent.
  2. **Missing stage:** `_CRASHDUMP_STAGES` only lists `fmriprep` and `mriqc`, omitting `qsiprep`.
  3. **Cross-subject suppression:** `_last_launched(config, stage)` computes a single project-wide `max(timestamp)` across all subjects. If `sub-01` crashes at 10:30 and `sub-02` is submitted at 11:00, `cutoff` becomes `10:58`, permanently hiding `sub-01`'s unresolved crash as "superseded".
- **Fix:** In sbatch templates, search `$OUTPUT_DIR/logs` and `$OUTPUT_DIR/sub-{{ subject }}/log` (depth 2). In `consistency.py`, add `"qsiprep": "QSIPrep"` to `_CRASHDUMP_STAGES`, add `"sub-*/log/*/crash-*"` to `_CRASH_GLOBS`, and match subject-scoped crash dumps against that subject's own latest launch timestamp.

### F-09 · `nordic_denoise.sbatch.j2` breaks on paths with spaces and races/drops runs on `.nii` + `.nii.gz` twins
- **Location:** [`nordic_denoise.sbatch.j2`](../templates/sbatch/nordic_denoise.sbatch.j2#L29-L41)
- **Subsystem:** Preprocessing (NORDIC) / SLURM Templates
- **Details:**
  1. `BOLD_FILES=($(ls "${FUNC_DIR}"/*_bold.nii.gz "${FUNC_DIR}"/*_bold.nii 2>/dev/null | sort))` performs unquoted command substitution into a bash array, word-splitting any `paths.bids_dir` containing a space into broken fragments.
  2. `nordic.get_bold_runs` (via `ingestion.nii_glob`) deduplicates `.nii`/`.nii.gz` twins and sets `--array=1-{{ bold_count }}` to the deduplicated count `N`. The bash `ls` does not deduplicate, yielding `N+1` entries: two array tasks simultaneously process and overwrite the same output file while the last BOLD run is never processed. Additionally, `sort` without `LC_ALL=C` can disagree with Python's codepoint sort order.
- **Fix:** Populate `BOLD_FILES` with `mapfile -t` using Python (`{{ python_cmd | sh }}` calling `get_bold_runs`) or `LC_ALL=C` + explicit `.nii`/`.nii.gz` deduplication, and bounds-check `IDX`.

### F-10 · `[nordic] magnitude_only = false` is silently ignored and `part-phase` BOLDs are denoised as magnitude
- **Location:** [`base.toml`](../config/base.toml#L152), [`nordic_denoise.m`](../scripts/nordic_denoise.m#L47), [`L60`](../scripts/nordic_denoise.m#L60), [`get_bold_runs`](../src/duckbrain/core/nordic.py#L18-L50)
- **Subsystem:** Preprocessing (NORDIC)
- **Details:** `config/base.toml` exposes `[nordic] magnitude_only = true`, but nothing in the codebase reads it; `nordic_denoise.m` hardcodes `ARG.magnitude_only = 1` and `NIFTI_NORDIC(bold_in, [], ...)`. Worse, on BIDS datasets with `*_part-mag_bold` and `*_part-phase_bold` files, `get_bold_runs` and `nordic_denoise.sbatch.j2` match `*_part-phase_bold.nii.gz` as an independent BOLD run and run magnitude-only NORDIC on the phase image.
- **Fix:** Per duckbrain's fail-loudly rule, either implement `part-mag`/`part-phase` pairing or refuse `magnitude_only = false` and `*_part-phase_bold*` inputs in `_build_nordic` with a `PipelineError`.

### F-11 · `_build_fmriprep` with `use_nordic = true` launches fMRIPrep on partial NORDIC outputs
- **Location:** [`_build_fmriprep`](../src/duckbrain/core/pipeline.py#L270-L288)
- **Subsystem:** Pipeline Orchestration
- **Details:** `_build_fmriprep` only checks `if not denoised:` (at least 1 denoised BOLD). If only 1 of 6 NORDIC array tasks finished and the user launches fMRIPrep from the Preprocessing page (`advance_one`), duckbrain silently builds `derivatives/nordic/bids_format` with 1 denoised BOLD alongside all 6 raw sidecars/events and submits fMRIPrep on an incomplete session.
- **Fix:** Compare normalized basenames of `get_bold_runs(paths["bids_dir"], subject, session)` against `get_bold_runs(nordic_root, subject, session)` and raise `PipelineError` if any run is missing.

### F-12 · Non-atomic writes, missing lock, silent history wipe, and path traversal in `core/qc.py:save_decision`
- **Location:** [`save_decision`](../src/duckbrain/core/qc.py#L522-L553), [`write_report`](../src/duckbrain/core/qc_report.py#L993)
- **Subsystem:** QC / Data Integrity & Security
- **Details:**
  1. `save_decision` performs an unlocked read-modify-write and truncates in place with `open(decision_file, "w")`. Concurrent writers (two reviewers/tabs or an automated writer) suffer lost updates; worse, if Writer B reads while Writer A has truncated the file, `except (OSError, json.JSONDecodeError): history = []` **silently erases the entire append-only audit trail**. Valid non-dict JSON (e.g., `[]`) also raises an unhandled `AttributeError` in `_history_of()`.
  2. `decision_file = decisions_dir / f"{run_key}_decision.json"` does not validate `run_key` against `/`, `..`, or absolute paths (same missing containment check for `filename` in `qc_report.write_report`).
- **Fix:** Validate `run_key` has no path separators and stays inside `decisions_dir.resolve()`; guard read-modify-write with `fcntl.flock` on a sibling lock file; refuse to silently overwrite corrupt/non-dict JSON; write to a temp file + `fsync` + `os.replace`.

### F-13 · Stored XSS / same-origin script execution via unsanitized SVG in `st.iframe` and unescaped HTML in `qc_report.py`
- **Location:** [`_show_figure`](../src/duckbrain/gui/qc_panels.py#L57-L85), [`_render_motion_status`](../src/duckbrain/core/qc_report.py#L184-L192), [`L619-L632`](../src/duckbrain/core/qc_report.py#L619-L632), [`render_overview`](../src/duckbrain/gui/qc_panels.py#L1139-L1141)
- **Subsystem:** Security / QC GUI & Reports
- **Details:**
  1. When an `.svg` under `fmriprep_dir` or `qsiprep_dir` (including adopted/shared external BIDS trees) contains `":hover"`, `_show_figure` passes `_SVG_FIGURE_STYLE + svg` raw into `st.iframe(...)`, which Streamlit sandboxes with both `allow-scripts` and `allow-same-origin` (granting full access to the Streamlit/OnDemand origin). Because `render_inspection_page` sets `default_open=True`, any such SVG under 20 MB executes automatically on page open.
  2. `_render_motion_status` interpolates `sentence` unescaped into HTML (`f'<p class="source-note {klass}">{sentence}</p>'`), allowing HTML/JS injection from public callers of `render_report()`. Meanwhile, `describe_motion_source` embeds raw `<code>...</code>` tags that `qc_panels.py:1141` passes directly to `st.info(sentence)`, printing literal `<code>fmriprep</code>` tags in the Streamlit UI.
- **Fix:** Sanitize SVG XML before `st.iframe` (strip `<script>`, `<foreignObject>`, `on*` handlers, and `javascript:`/`data:text/html` links while preserving `<style>`). Have `describe_motion_source` return Markdown/plain text (backticks) and escape `sentence` in `_render_motion_status`.

### F-14 · Unhandled `ValueError`/`OSError` crash in `report_embed.resolve_asset` (HTTP 500 via `%00`)
- **Location:** [`resolve_asset`](../src/duckbrain/core/report_embed.py#L83-L97), [`_serve`](../src/duckbrain/gui/report_route.py#L95)
- **Subsystem:** Report Serving / Security
- **Details:** `resolve_asset` calls `(root / path).resolve()` and `candidate.is_file()` without catching `ValueError` or `OSError`. A URL-encoded NUL byte (`%00`) in `request.path_params["rel"]` raises an unhandled `ValueError: embedded null byte` (HTTP 500); symlink loops (`ELOOP`) or overlong segments (`ENAMETOOLONG`) raise `OSError`. `resolve_asset` also fails to strip whitespace or `unquote()` percent-encoded filenames (e.g., `%20`).
- **Fix:** Strip whitespace, `unquote()`, reject `\x00`, and wrap `.resolve()` / `.is_file()` in `try/except (OSError, ValueError): return None`.

### F-15 · `_links_to_nordic` matches any ancestor folder named `nordic`, breaking raw launches and corrupting surveyor grading
- **Location:** [`_links_to_nordic`](../src/duckbrain/core/consistency.py#L268-L271) (callers: `surveyor.py:378`, `fmriprep.py:200`, `consistency.py:299`, `qc_report.py:120`)
- **Subsystem:** Consistency / Surveyor / Pipeline
- **Details:** `_links_to_nordic` checks `r.endswith("nordic/bids_format") or "/nordic/" in r or r.endswith("/nordic")`. If a project lives under any path containing `/nordic/` (e.g. `/projects/hulacon/nordic/pilot_01`), a raw fMRIPrep tree's `DatasetLinks.raw` triggers a 4-way failure: `output_arm_conflict` refuses to launch raw fMRIPrep; `_fmriprep_tree_input_dir` grades raw fMRIPrep against a nonexistent `derivatives/nordic/bids_format` (`expected = set()`, grading failed BOLDs as `COMPLETE`); `_check_config_vs_provenance` emits false warnings; and `qc_report` mislabels raw QC as `"nordic"`.
- **Fix:** Match derivative structure specifically (`derivatives/nordic/bids_format` / `/derivatives/nordic/` or compare against `nordic_bids_input_dir(derivatives_dir)`).

### F-16 · `_fmriprep_status` leaks subject-level `anat_ok` to unstarted sibling sessions
- **Location:** [`_fmriprep_status`](../src/duckbrain/core/surveyor.py#L652-L676)
- **Subsystem:** Surveyor
- **Details:** `report_ok` and `anat_ok` are subject-scoped. Once `sub-01/ses-01` completes fMRIPrep (or `--anat-only`), `anat_ok` becomes `True` for all sessions of `sub-01`. For an **unstarted** `ses-02` with BOLD runs (`found = set()`, `subtree_exists = False`), line 674 (`if anat_ok or found or subtree_exists`) grades `ses-02` as `PARTIAL` instead of `MISSING` (and triggers false `consistency._check_presence` warnings under `use_nordic = true`). For an unstarted `ses-02` with no BOLD runs, line 669 grades it `COMPLETE` even though fMRIPrep never ran on `ses-02`.
- **Fix:** Remove `anat_ok` from the `PARTIAL` fallback on line 674 (`if found or subtree_exists:`) and require session-scoped evidence (`subtree_exists`) when `session != ""` and `not expected`.

### F-17 · `_job_state_maps` hides failed NORDIC array tasks and misreports running arrays as queued
- **Location:** [`_job_state_maps`](../src/duckbrain/core/pipeline.py#L1541-L1555)
- **Subsystem:** Pipeline / SLURM Monitoring
- **Details:** All tasks of a NORDIC SLURM array (`12345_1..N`) share the same `j.name`, `submit_time`, and `_base_job_id`, so `_attempt_order(j)` returns an identical tuple. On line 1553 (`>=`), a later `COMPLETED` task overwrites earlier `FAILED`/`TIMEOUT`/`OUT_OF_MEMORY` tasks, making `nordic_job` read `""` instead of `"failed"`. On line 1546, a `PENDING` task appearing after `RUNNING` tasks overwrites `active[j.name]` with `"queued"`.
- **Fix:** On `_attempt_order` ties, keep failed states over non-failed states; for `active`, give `"running"` precedence over `"queued"`.

### F-18 · `_merged_coverage` grades valid multi-acquisition QSIPrep runs as `PARTIAL` forever
- **Location:** [`_merged_coverage`](../src/duckbrain/core/surveyor.py#L247-L277)
- **Subsystem:** Surveyor (QSIPrep)
- **Details:** When a session has both an unqualified DWI pair (`sub-01_ses-01_dir-AP/PA_dwi`) and an `acq-`-qualified pair (`..._acq-b2000_dir-AP/PA_dwi`), QSIPrep produces two separate merged outputs. Because `_covers("sub-01_ses-01", e)` matches all 4 expected DWIs, the unqualified output's volume check compares its volume count against the sum of **all 4** acquisitions, fails, and credits 0 inputs—leaving a 100% successful run permanently graded `PARTIAL`.
- **Fix:** Assign each expected key to its most specific matching found output first (iterating found outputs from most entities to fewest and excluding already-claimed expected keys before summing volumes).

### F-19 · `advance_one` mutates disk before `_refuse_if_already_active` and writes NORDIC sidecars on `export_only` / failed submit
- **Location:** [`_build_nordic`](../src/duckbrain/core/pipeline.py#L402-L439), [`advance_one`](../src/duckbrain/core/pipeline.py#L927-L942), [`read_nordic_sidecars`](../src/duckbrain/core/consistency.py#L650-L669)
- **Subsystem:** Pipeline / Consistency
- **Details:**
  1. `advance_one` runs `spec.build(...)` and `_fsaverage_preflight(...)` **before** `_refuse_if_already_active(...)`. A refused duplicate launch has already overwritten `bids_filter_*.json`, mutated `derivatives/nordic/bids_format`, or written sidecars—racing with the live job.
  2. `_build_nordic` creates `derivatives/nordic/sub-XX/.../*_bold.json` and `dataset_description.json` even when `export_only=True` or `submit_job` fails, immediately flipping `_nordic_status` to `PARTIAL` and injecting phantom provenance into `read_nordic_sidecars` (which does not verify a sibling `*_bold.nii.gz` exists).
- **Fix:** Run `_refuse_if_already_active` before `spec.build` (when `not export_only`); write NORDIC sidecars only after `submit_job` succeeds (or inside the job); make `read_nordic_sidecars` require a non-empty sibling `*_bold.nii.gz`.

### F-20 · Expensive outcome checks (`_measure_sdc`, `_measure_nordic`, `_nordic_fingerprint`) silently skip uncompressed `.nii` BIDS trees
- **Location:** [`_measure_sdc`](../src/duckbrain/core/checks.py#L482), [`_measure_nordic`](../src/duckbrain/core/checks.py#L578-L583), [`_nordic_fingerprint`](../src/duckbrain/core/checks.py#L649)
- **Subsystem:** Sanity Checks
- **Details:** `_measure_sdc` does `bold.name.replace(".nii.gz", ".json")`, which leaves `.nii` unchanged and attempts to JSON-parse the binary NIfTI (`judged == 0`). `_measure_nordic` looks only for `raw_dir / out.name` (`.nii.gz`), missing uncompressed raw `.nii` inputs (`compared == 0`, silently passing even a no-op denoise). `_nordic_fingerprint` only globs `*_bold.nii.gz` in `bids_dir`.
- **Fix:** Strip `.nii.gz` / `.nii` properly when deriving sidecars, fall back to `raw_dir / out.name.removesuffix(".gz")` in `_measure_nordic`, and include `*_bold.nii` in `_nordic_fingerprint`.

### F-21 · `updates.py` sends non-GitHub/local remotes to `api.github.com` and crashes GUI pages on `http.client.HTTPException`
- **Location:** [`repo_slug`](../src/duckbrain/core/updates.py#L89-L102), [`latest_release`](../src/duckbrain/core/updates.py#L105-L130)
- **Subsystem:** Core / GUI Render Path
- **Details:** `repo_slug` never verifies that `remote.origin.url` is on `github.com`, so GitLab/Bitbucket/local filesystem remotes leak paths to `api.github.com`. Furthermore, `latest_release` does not catch `http.client.HTTPException` (e.g., `InvalidURL` on a space in a local remote path, or `IncompleteRead` / `BadStatusLine`), crashing the render path of every GUI page via `app.py:_version_note()`.
- **Fix:** Restrict `repo_slug` to verified `github.com` URLs matching `^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$` and catch `http.client.HTTPException` in `latest_release`.

### F-22 · `detect_fieldmaps` resurrects `_ND`-demoted, scanner-derived, and `physio` series into `fmap/`
- **Location:** [`detect_fieldmaps`](../src/duckbrain/core/dicom_inspect.py#L755-L760), [`_resolve_nd_duplicates`](../src/duckbrain/core/dicom_inspect.py#L535-L537)
- **Subsystem:** DICOM Inspection / BIDS Conversion
- **Details:** Line 759 selects `(_is_fieldmap(s.description) and s.classification not in EMITTED_CLASSIFICATIONS)`. Because `"derived"`, `"physio"`, and `"scout"` are not in `EMITTED_CLASSIFICATIONS`, pepolar/GRE fieldmaps demoted to `"derived"` by `_resolve_nd_duplicates` (and fieldmap-named `PhysioLog`/`MoCoSeries` series) are immediately pulled back into `fmap_series`, paired into a duplicate `"nd"` group, and emitted by `generate_config`.
- **Fix:** Restrict the fallback to `s.classification in ("", "unknown")` and clear `s.suffix_hint = ""` when demoting in `_resolve_nd_duplicates`.

### F-23 · Enhanced MR (Siemens XA30) GRE fieldmaps are dropped, and single-file Enhanced MR BOLDs are misclassified as `sbref`
- **Location:** [`dicom_header.py`](../src/duckbrain/core/dicom_header.py#L209-L212), [`L272-L279`](../src/duckbrain/core/dicom_header.py#L272-L279), [`L320-L323`](../src/duckbrain/core/dicom_header.py#L320-L323), [`L379-L394`](../src/duckbrain/core/dicom_header.py#L379-L394)
- **Subsystem:** DICOM Header Parsing
- **Details:**
  1. `read_series_header` reads `EchoNumbers` only at top level, which is absent in Enhanced MR (`XA30`), leaving `echo_numbers = ()`. `classify_from_header` then fails to tag GRE magnitudes with `suffix_hint = "magnitude"`, causing `_detect_gre_fieldmaps` to drop every Enhanced MR GRE fieldmap.
  2. `_single_volume` returns `len(files) == 1` for Enhanced MR, misclassifying every single-file 4D Enhanced MR BOLD series as `"sbref"` (header pass overrides name pass). Conversely, a single stray non-DICOM file (`.DS_Store`, `README.txt`) in a 1-file mosaic/enhanced SBRef directory makes `len(files) == 2`, flipping the SBRef to `"bold"`.
- **Fix:** Read multi-echo metadata from `PerFrameFunctionalGroupsSequence`/`SharedFunctionalGroupsSequence` for Enhanced MR; inspect `NumberOfFrames` / temporal frames instead of `len(files) == 1` on Enhanced MR; filter out dotfiles/non-DICOM files before counting.

### F-24 · Phase BOLD series (complex/NORDIC fMRI) are misclassified as magnitude BOLD and silently numbered as extra runs
- **Location:** [`classify_from_header`](../src/duckbrain/core/dicom_header.py#L367-L386), [`build_task_run_mapping`](../src/duckbrain/core/dcm2bids_config.py#L308-L328)
- **Subsystem:** DICOM Inspection / BIDS Conversion
- **Details:** `classify_from_header` only checks `header.is_phase` in the non-EPI GRE branch, never for 2D GE-EPI. Paired magnitude + phase BOLD series both classify as `("func", "bold")` without `part-mag`/`part-phase`. Without explicit `run-` tokens, `build_task_run_mapping` silently turns the phase series into `run-2_bold` with no warning—feeding phase images to fMRIPrep as BOLD data.
- **Fix:** Check `header.is_phase` on EPI series and either emit BIDS `part-mag`/`part-phase` entities sharing the same run counter or flag/exclude phase EPI explicitly.

### F-25 · Repeated BOLD descriptions corrupt SBRef pairing; `T2_FLAIR` mislabels as `T2w`; multi-word & repeated fieldmap group matching fails
- **Location:** [`build_task_run_mapping`](../src/duckbrain/core/dcm2bids_config.py#L327-L346), [`_anat_description`](../src/duckbrain/core/dcm2bids_config.py#L843-L853), [`_assign_fmap_group`](../src/duckbrain/core/dcm2bids_config.py#L1306-L1310)
- **Subsystem:** `dcm2bids` Config Generation
- **Details:**
  1. `by_base[s.description.lower()] = (task, run)` overwrites earlier runs sharing a `SeriesDescription`, causing all SBRefs to bind to the last run and collide on its filename.
  2. `_anat_description` tests `_ANAT_T2` before `"flair"`, silently labeling `t2_flair_sag`/`T2w_FLAIR` as `T2w` (and misses `spc` and end-of-string `T1`/`T2`).
  3. `_assign_fmap_group` compares camelCased `task` (`"freeRecall"`) against underscore-preserved pepolar group names (`"free_recall"`), so multi-word name matching always fails; and for repeated named pairs (`"encoding"`, `"encoding-2"`), it returns the first match instead of choosing the nearest in acquisition time.
- **Fix:** Pair SBRefs 1-to-1 by nearest series number; test `"flair"` before `_ANAT_T2`; normalize group base names with `sanitize_task_label` and pick the nearest-in-time match across repeated named groups.

### F-26 · `_nd_twin_groups` fails to rescue empty corrected twins; `_detect_gre_fieldmaps` mispairs aborted magnitudes
- **Location:** [`_nd_twin_groups`](../src/duckbrain/core/dicom_inspect.py#L458-L468), [`_detect_gre_fieldmaps`](../src/duckbrain/core/dicom_inspect.py#L684-L710)
- **Subsystem:** DICOM Inspection
- **Details:**
  1. An empty corrected directory has no DICOM header so `suffix_hint == ""`, while its populated `_ND` twin has a header-derived `suffix_hint` (e.g., `"T2w"`, `"bold"`). Line 465 compares `(t.classification, t.suffix_hint)`, so the twin match fails, the empty directory is never demoted, and a blocking `empty-source` error halts conversion.
  2. `_detect_gre_fieldmaps` pairs magnitudes in ascending order to the first later phase. If Series 5 was an aborted magnitude and Series 15/16 are a valid mag/phase pair, Series 5 grabs Series 16 (mispairing different acquisitions) and orphans Series 15.
- **Fix:** Allow an empty twin with `suffix_hint == ""` to match a populated twin of the same `classification`; pair GRE phases with their **nearest preceding** unused magnitude.

### F-27 · `write_participants_tsv(append=False)` appends duplicate rows; `read_dicom_demographics` records infant `M`/`W`/`D` ages as years
- **Location:** [`read_dicom_demographics`](../src/duckbrain/core/bids_metadata.py#L46-L51), [`write_participants_tsv`](../src/duckbrain/core/bids_metadata.py#L91-L115)
- **Subsystem:** BIDS Metadata
- **Details:**
  1. When `append=False` and `participants.tsv` exists, line 92 leaves `existing_ids = set()`, line 106 sets `write_header = False`, and line 108 opens in **`"a"`** mode instead of `"w"`, duplicating every row instead of overwriting.
  2. `read_dicom_demographics` strips `YyMmWwDd` from `PatientAge` without unit conversion, writing `"018M"` (18 months) as `18` years under `participants.json`'s `"Units": "years"`. It also returns immediately on the first readable DICOM even when both `sex` and `age` are empty.
- **Fix:** Open in `"w"` mode (with `write_header = True`) when `not append`; convert `M`/`W`/`D` age units to years and keep scanning files when demographics are empty.

### F-28 · `ingest_session` fails on broken symlinks & read-only `copy` sources; `sort_dicoms` crashes on empty `SeriesNumber` / cross-FS moves and deletes `input_dir`
- **Location:** [`ingest_session`](../src/duckbrain/core/ingestion.py#L502-L534), [`sort_dicoms`](../src/duckbrain/core/dicom_sorter.py#L136-L188)
- **Subsystem:** Data Ingestion / DICOM Sorter
- **Details:**
  1. `ingest_session` checks `if target.exists():` (which is `False` for a dangling symlink), crashing with `FileExistsError` instead of invoking `_same_source` / raising `IngestCollision`. In `method="copy"`, `shutil.copytree` preserves read-only `0555` permissions from LCNI exports, causing `.duckbrain-source` creation on line 533 to fail with `PermissionError` and leaving an untracked copy on disk.
  2. `sort_dicoms` formats `f"Series_{series_num:02d}_..."` outside `try/except`, crashing if DICOM tag `(0020,0011)` is present but empty (`""`/`None`). In move mode, `os.renames()` fails with `EXDEV` across mounts and calls `os.removedirs()`, deleting `input_dir` itself (and empty parents) once emptied.
- **Fix:** Check `target.exists() or target.is_symlink()`; copy into a temp dir, ensure write bits (`0o700`), write `.duckbrain-source`, and atomically rename. In `sort_dicoms`, coerce `series_num` defensively and use `shutil.move`.

### F-29 · `physio.assess` penalizes `recording-trigger`, writes self-contradictory TSV rows, and crashes on truncated `.tsv.gz`
- **Location:** [`assess`](../src/duckbrain/core/physio.py#L435-L465), [`_row`](../src/duckbrain/core/physio.py#L488-L505)
- **Subsystem:** Physio QA
- **Details:**
  1. For a single-column `recording-trigger` file (`Columns: ["trigger"]`), `_is_physiological("trigger", "trigger")` is `False`, so `or verdicts` falls back to `verdicts` and marks it `"trigger-only"` (`is_usable = False`), defeating lines 42–45.
  2. `_row` picks `worst` across *all* columns instead of the physiological subset used by `assess`, writing the `trigger` column's `"trigger-only"`/`"flat"` reason and metrics onto rows labeled `verdict="usable"`.
  3. Line 435 catches `(OSError, ValueError)` only—missing `EOFError` and `zlib.error` from truncated/corrupt `.tsv.gz` files, crashing `sweep()`.
- **Fix:** Catch `(OSError, ValueError, EOFError, zlib.error)`, exempt non-physiological recordings from `"trigger-only"`, and select `worst` in `_row` from the same column subset as `assess`.

### F-30 · `read_config_into_table` falsely flags every duckbrain-generated GRE fieldmap as unrepresentable
- **Location:** [`read_config_into_table`](../src/duckbrain/core/conversion_plan.py#L828-L830)
- **Subsystem:** Conversion Plan
- **Details:** `dcm2bids_config._gre_fmap_descriptions` emits `"criteria": {"SeriesNumber": ..., "EchoNumber": 1|2}`. `read_config_into_table` flags any criteria key outside `{"SeriesNumber"}` as unrepresentable, falsely warning on every reloaded duckbrain GRE config.
- **Fix:** Exempt `"EchoNumber"` when `datatype == "fmap"` and `suffix in ("magnitude1", "magnitude2")`.

### F-31 · Catalog engine breaks on sessionless datasets, duplicates per-subject overrides, and crashes on empty sweeps
- **Location:** [`expand_units`](../src/duckbrain/catalog/expectations.py#L36-L94), [`run_expectations`](../src/duckbrain/catalog/expectations.py#L267-L290), [`run_sweep`](../src/duckbrain/catalog/sweep.py#L137-L138), [`L197-L200`](../src/duckbrain/catalog/sweep.py#L197-L200)
- **Subsystem:** Catalog Engine (`duckbrain.catalog`)
- **Details:**
  1. `resolution` joins on `e.ses = o.ses` (not null-safe) and `(x.ses = '*' OR x.ses = j.ses)`. For sessionless BIDS datasets (`ses IS NULL`), `NULL = NULL` fails, reporting every unit simultaneously as `missing` and `surplus`.
  2. `expand_units` appends per-subject `[[units]]` entries without replacing matching session-type template rows, creating contradictory duplicate rows in `resolution`.
  3. `run_sweep` unlinks old `*.parquet` files and then calls `read_parquet(?, union_by_name=true)` unconditionally; if 0 datasets succeed (all failed or excluded), DuckDB raises `IOException` and aborts before writing `datasets`, `sweep_meta`, or `catalog_sweep_report.json`.
- **Fix:** Use `coalesce(e.ses, '') = coalesce(o.ses, '')`; key `expand_units` rows by unit identity so per-subject entries override templates; handle empty parquet directories by creating an empty `files` table.

### F-32 · Malformed JSON in `dcm2bids_config_editor` bricks the Conversion page; nested `st.expander` crashes Ingestion's DICOM Sorter
- **Location:** [`3_BIDS_Conversion.py`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L781-L789), [`2_Data_Ingestion.py`](../src/duckbrain/gui/views/2_Data_Ingestion.py#L380), [`L403-L419`](../src/duckbrain/gui/views/2_Data_Ingestion.py#L403-L419)
- **Subsystem:** GUI (Conversion & Ingestion)
- **Details:**
  1. Entering valid non-dict/malformed JSON (e.g., `[]`, `{"descriptions": [123]}`) in `dcm2bids_config_editor` passes `json.loads()` and crashes `read_config_into_table()` *before* the editor or Revert button renders; because the key is global, the page stays bricked across subjects and projects.
  2. `2_Data_Ingestion.py:417` opens `st.expander(f"{len(result.errors)} errors")` *inside* `with st.expander("DICOM Sorter ...")` (line 380), triggering Streamlit's `StreamlitAPIException: Expanders may not be nested inside other expanders` on any sort error. `sort_dicoms()` is also unguarded against `UnsafeSortPaths`/`OSError`.
- **Fix:** Validate `isinstance(_override_config, dict)` and catch structural errors around `read_config_into_table`/`plan_conversion`; replace the inner expander with `st.container(border=True)`/`st.code` and catch `(UnsafeSortPaths, OSError)`.

### F-33 · GRE fieldmaps displayed as "incomplete" on Conversion page; multi-session FreeSurfer jobs unreachable in Status popover; partial bulk submit wipes errors
- **Location:** [`3_BIDS_Conversion.py`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L405-L418), [`L1373-L1388`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L1373-L1388), [`_job_popover`](../src/duckbrain/gui/views/0_Project_Status.py#L366-L374), [`_bulk_submit`](../src/duckbrain/gui/views/0_Project_Status.py#L552-L556)
- **Subsystem:** GUI (Conversion & Project Status)
- **Details:**
  1. `3_BIDS_Conversion.py` hardcodes `dirs.get("ap"), dirs.get("pa")` when rendering Fieldmap Detection and group details, displaying every valid GRE (`magnitude`/`phasediff`) pair as `AP = Series — · PA = Series — ⚠ incomplete`.
  2. `STAGE_SPECS["freesurfer"].unit == "subject"` records `(sub, "", "freesurfer")` in `submissions.tsv`, but `_job_popover` looks up `latest_jobs.get((sub, ses, stage), "")` with `ses="01"`, never finding multi-session FreeSurfer job IDs, logs, or Cancel controls.
  3. `_bulk_submit` renders `st.dataframe(pd.DataFrame(results))` and immediately executes `if ok: st.rerun()`, wiping the per-unit error table whenever `0 < ok < n`.
- **Fix:** Render GRE pairs with `magnitude`/`phasediff` and `is_complete_group(dirs)`; normalize `lookup_ses = ""` for subject-unit stages in `_job_popover`; avoid immediate `st.rerun()` (or store `results` in `st.session_state`) when `ok < n`.

### F-34 · Cross-project `st.session_state` leaks, keyless `_pick` dropdown snap-back, `evidence_viewer` 20 MB guard bypass, Expectations roster overwrite, and Ingestion table-edit wipe
- **Location:** [`qc_panels.py`](../src/duckbrain/gui/qc_panels.py#L129-L145), [`L257-L273`](../src/duckbrain/gui/qc_panels.py#L257-L273), [`L1031-L1046`](../src/duckbrain/gui/qc_panels.py#L1031-L1046), [`4_Preprocessing.py`](../src/duckbrain/gui/views/4_Preprocessing.py#L100-L146), [`L326-L363`](../src/duckbrain/gui/views/4_Preprocessing.py#L326-L363), [`3a_Project.py`](../src/duckbrain/gui/views/3a_Project.py#L309-L339), [`2_Data_Ingestion.py`](../src/duckbrain/gui/views/2_Data_Ingestion.py#L143-L146)
- **Subsystem:** GUI State Management
- **Details:**
  1. **Cross-project state leaks:** Switching projects (`app.py:activate_project` / `1_Project_Setup.py:_open_project`) does not clear `st.session_state`. Shared widget keys (`reason_{run_key}`, `qp_resolution`, `fp_spaces`, `fp_extra_flags`, `expect_participants`, `nd_duplicates_choice`, `EDITOR_KEY`, etc.) silently carry Project A's notes, QSIPrep voxel resolution, fMRIPrep flags, and participant counts into Project B and save/submit them there.
  2. **Keyless `_pick` snap-back:** `qc_panels._pick` calls `st.selectbox(..., index=index)` without `key=`. Changing `index` changes Streamlit's widget ID, causing every second Modality or Run dropdown change to silently snap back.
  3. **20 MB figure guard bypass:** `evidence_viewer`'s toggle key `f"{key_prefix}fig_{domain.key}_{fig.key}"` omits `run_key` (and `render_inspection_page` passes `key_prefix=""`). Opening a <20 MB run sets the key `True`, so navigating to a >20 MB run ignores `value=False` and auto-loads 27+ MB figures anyway.
  4. **Expectations roster loss:** `3a_Project.py:333-334` unconditionally overwrites `[expected] participants` with `int(n_participants)`, destroying hand-written subject-ID list rosters (`["001", "002", ...]`) on Freeze.
  5. **Ingestion edit wipe:** Mutating `st.session_state["ingest_df"]["imported"]` in place after partial ingestion changes the DataFrame hash, remounting `st.data_editor` and wiping remaining manual `bids_subject`/`bids_session` edits.
- **Fix:** Namespace widget keys with `project_key` (or clear page keys on project switch); give `_pick` a stable `key=session_key`; include `run_key` in `evidence_viewer` widget keys; preserve `list[str]` participant rosters in `3a_Project.py`; accumulate `2_Data_Ingestion.py` table edits in a durable dict before rendering `st.data_editor`.

---

## Medium Findings

### F-35 · `project_key` hashes un-resolved `bids_dir`, hiding labmates' jobs and breaking duplicate-launch guards across `/projects` vs `/gpfs/projects`
- **Location:** [`project_key`](../src/duckbrain/config.py#L224-L240), [`belongs_to_project`](../src/duckbrain/core/pipeline.py#L1471-L1488)
- **Subsystem:** Config / Multi-User SLURM Tracking
- **Details:** On Talapas, `/projects/...` is a symlink to `/gpfs/projects/...` (`ondemand/form.yml` defaults to `/gpfs/projects/...` while docs use `/projects/...`). `project_key` hashes the raw `paths.bids_dir` string without resolving symlinks or normalizing trailing slashes. If User A opens `/projects/hulacon/study` and User B opens `/gpfs/projects/hulacon/study` (or with a trailing `/`), they compute different `project_job_comment` tags. Because `belongs_to_project` returns `job.comment == tag` immediately for any `duckbrain:`-tagged job without consulting `ledger_ids`, User B cannot see User A's jobs and `_refuse_if_already_active` fails to prevent double-submission.
- **Fix:** Canonicalize `project_dir` with `str(Path(project_dir).resolve())` (falling back to `os.path.normpath` if nonexistent) before hashing in `project_key`, keeping `Path(project_dir).name` for the human-readable slug.

### F-36 · `AccessGate._headers` drops earlier HTTP/2 `cookie` headers, and `_admit` crashes on non-Latin-1 paths
- **Location:** [`_headers`](../src/duckbrain/gui/access.py#L101-L113), [`_admit`](../src/duckbrain/gui/access.py#L172-L198)
- **Subsystem:** GUI Access Gate
- **Details:**
  1. `_headers` collapses `scope["headers"]` into a single `dict` (last value wins). Under HTTP/2 (RFC 9113 §8.2.3), browsers commonly split cookies across multiple `cookie` header entries (e.g., OnDemand session cookies in one and `duckbrain_access_*` in another). `_cookie()` then inspects only the last `cookie` header, returning HTTP 403 / WebSocket 1008 even with a valid cookie.
  2. `_admit` encodes decoded ASGI `scope["path"]` with `location.encode("latin-1")` without percent-encoding, raising `UnicodeEncodeError` (HTTP 500) on any percent-encoded UTF-8 path outside Latin-1. Also `x-forwarded-proto` comparison is case-sensitive and ignores comma-separated proxy chains.
- **Fix:** Concatenate all `b"cookie"` headers with `"; "` inside `_cookie()`; percent-encode `location` path via `urllib.parse.quote(path, safe="/:@!$&'()*+,;=-._~")`; normalize `x-forwarded-proto` with `.split(",")[0].strip().lower() == "https"`.

### F-37 · Config saving (`_dump_toml`, `write_bidsignore`) lacks UTF-8 encoding, atomic replacement, and `bool`/`int` type-safe reconciliation
- **Location:** [`_dump_toml`](../src/duckbrain/config.py#L403-L450), [`write_bidsignore`](../src/duckbrain/config.py#L766-L785)
- **Subsystem:** Configuration
- **Details:**
  1. `_dump_toml` and `write_bidsignore` call `.read_text()` / `.write_text()` without `encoding="utf-8"`, crashing with `UnicodeDecodeError`/`UnicodeEncodeError` under `LANG=C`/`LC_ALL=C` (common on HPC nodes) whenever comments contain UTF-8 characters like `—` (used throughout `base.toml`).
  2. `_dump_toml` writes directly with `path.write_text(...)` (non-atomic, unlocked), risking truncated/corrupted `duckbrain.toml` or user `config.toml` under concurrent saves from multiple members or browser tabs.
  3. `_reconcile_toml` checks `_plain(current) == value`: in Python `True == 1` and `False == 0`, so changing an integer `1` to boolean `True` (or vice versa) is skipped and preserves the wrong TOML type.
- **Fix:** Pass `encoding="utf-8"`, write atomically via a sibling temp file + `os.replace`, and check `type(_plain(current)) is type(value) and _plain(current) == value`.

### F-38 · `slurm/monitor.py` lacks timeouts and `OSError` guards in `list_jobs`, `job_status`, and `job_history`
- **Location:** [`list_jobs`](../src/duckbrain/slurm/monitor.py#L183-L240), [`job_status`](../src/duckbrain/slurm/monitor.py#L243-L290), [`job_history`](../src/duckbrain/slurm/monitor.py#L293-L364)
- **Subsystem:** SLURM Monitoring
- **Details:** Unlike `known_partitions()` and `_sacctmgr()` (both `timeout=10` + `try/except (OSError, subprocess.SubprocessError)`), `list_jobs`, `job_status`, and `job_history` have no `timeout` and no `OSError` guard. A hung SLURM controller freezes the GUI indefinitely; off-cluster direct callers get `FileNotFoundError` despite `list_jobs`'s docstring promising `[]`.
- **Fix:** Add `timeout=15` and `try/except (OSError, subprocess.SubprocessError)` returning `[]`/`None`.

### F-39 · `write_nordic_sidecars` overwrites existing provenance on uncompressed `.nii` inputs; `build_nordic_bids_input` leaks stale anats and mis-handles cross-FS copies
- **Location:** [`_is_stale`](../src/duckbrain/core/nordic.py#L135-L153), [`build_nordic_bids_input`](../src/duckbrain/core/nordic.py#L311-L362), [`write_nordic_sidecars`](../src/duckbrain/core/nordic.py#L440-L448)
- **Subsystem:** Preprocessing (NORDIC)
- **Details:**
  1. `write_nordic_sidecars` checks `(out_dir / bold.name).exists()` instead of normalizing `.nii` → `.nii.gz`. On uncompressed `.nii` datasets, existing `.nii.gz` outputs are skipped by the sbatch while their `.json` provenance sidecars are overwritten with the newer toolbox version.
  2. If a raw `anat/` directory is emptied or deleted, `anat_items` omits it from `owned`, so `_prune` never removes the deleted T1w from `derivatives/nordic/bids_format`.
  3. `_is_stale` checks `d.st_ino != s.st_ino` without `st_dev` (false matches across filesystems) and always returns `True` when `os.link` falls back to `shutil.copy2`, forcing full multi-GB re-copies on every launch.
- **Fix:** Normalize `.nii` → `.nii.gz` in `write_nordic_sidecars`; include all existing `anat/` dirs under `output_bids_input_dir / sub` in `owned`; compare `(st_dev, st_ino)` with a `(st_size, st_mtime_ns)` fallback when not hardlinked.

### F-40 · `fsaverage._INSTALL_SCRIPT` races concurrently and leaves `fsaverage/` missing for seconds; `required_spaces` misses density aliases
- **Location:** [`required_spaces`](../src/duckbrain/core/fsaverage.py#L103-L120), [`_INSTALL_SCRIPT`](../src/duckbrain/core/fsaverage.py#L239-L265)
- **Subsystem:** Preprocessing (FreeSurfer / `fsaverage`)
- **Details:**
  1. `_INSTALL_SCRIPT` runs `shutil.rmtree(doomed)` (312 files, seconds on GPFS) *between* `os.rename(dest, doomed)` and `os.rename(staging, dest)`, leaving `fsaverage/` absent for seconds during repair, and uses deterministic staging/doomed names that collide under concurrent repairs.
  2. `required_spaces` strips everything after `:`, mapping `fsaverage:den-10k` and `fsaverage:den-41k` to `"fsaverage"` instead of `"fsaverage5"`/`"fsaverage6"`, leaving them unseeded.
- **Fix:** Move `os.rename(staging, dest)` before `shutil.rmtree(doomed)`, randomize staging/doomed names with PID/UUID + lock, and map TemplateFlow density aliases (`den-10k` → `fsaverage5`, `den-41k` → `fsaverage6`, `den-3k` → `fsaverage4`, `den-642` → `fsaverage3`).

### F-41 · `fmriprep.py` & `mriqc.py` command-builder defects: self-overlapping bind, missing single-session `work_dir` / TemplateFlow isolation, `dry_run` side effect, `--session-label=` bypass
- **Location:** [`session_tracking_conflict`](../src/duckbrain/core/fmriprep.py#L66), [`build_fmriprep_command`](../src/duckbrain/core/fmriprep.py#L293-L365), [`build_mriqc_command`](../src/duckbrain/core/mriqc.py#L62-L90), [`mriqc.sbatch.j2`](../templates/sbatch/mriqc.sbatch.j2#L26-L64)
- **Subsystem:** Preprocessing (fMRIPrep & MRIQC)
- **Details:**
  1. `build_fmriprep_command` appends `-B {derivatives}:{derivatives}:ro` even when `derivatives == output_dir` (self-overlapping rw/ro bind), skips subject `work_dir` isolation when `session` is empty, and writes `bids_filter.json` even on `run_fmriprep(dry_run=True)`.
  2. `session_tracking_conflict` only checks exact token `"--session-label"`, missing `--session-label=01`.
  3. `mriqc.sbatch.j2` lacks per-job `SINGULARITYENV_TEMPLATEFLOW_HOME` / `SINGULARITY_TMPDIR` isolation (exposing batch MRIQC runs to the `#21` TemplateFlow race), and `build_mriqc_command` omits `--omp-nthreads` (causing synthstrip OOMs) and single-session `work_dir` isolation.
- **Fix:** Skip duplicate `derivatives` bind when equal to `output_dir`; isolate `work_dir` per subject even without sessions; avoid writing filters on `dry_run`; match `--session-label=` prefix; add TemplateFlow isolation to `mriqc.sbatch.j2` and `--omp-nthreads` to `build_mriqc_command`.

### F-42 · FreeSurfer version checks diverge between sbatch and Python; `recon_complete` returns `True` on empty version + missing stamp
- **Location:** [`freesurfer_recon.sbatch.j2`](../templates/sbatch/freesurfer_recon.sbatch.j2#L53), [`recon_complete`](../src/duckbrain/core/freesurfer.py#L173-L204)
- **Subsystem:** Preprocessing (FreeSurfer)
- **Details:** `freesurfer_recon.sbatch.j2` uses `grep -qF -- "-{{ fs_version }}"`, rejecting `-v8.2.0` (which `stamp_version` accepts) while accepting `-8.2.0beta` (which `recon_complete` rejects). In `freesurfer.py:202`, if `[freesurfer] version = ""` and `build-stamp.txt` is missing, `"" != ""` is `False`, returning `True`.
- **Fix:** Require `want = fs_version(config)` to be non-empty in `recon_complete`, and use boundary-anchored regex matching (`-v?<ver>([-_[:space:]]|$)`) in `freesurfer_recon.sbatch.j2`.

### F-43 · `qsiprep.parse_output_resolution` accepts `bool`, `<= 0`, `NaN`, and `Inf`; `_build_qsiprep` drops `0`
- **Location:** [`parse_output_resolution`](../src/duckbrain/core/qsiprep.py#L175-L188), [`_build_qsiprep`](../src/duckbrain/core/pipeline.py#L618-L629)
- **Subsystem:** Preprocessing (QSIPrep)
- **Details:** `output_resolution = true` parses as `1.0`, while `0`, `-2.0`, `"nan"`, and `"inf"` pass validation and fail only after SLURM queue wait. `_build_qsiprep` uses `params.get("output_resolution") or output_resolution(config)`, silently ignoring an explicit `0` override.
- **Fix:** Reject `isinstance(value, bool)` and require `math.isfinite(val) and val > 0`; test `raw in (None, "")` in `_build_qsiprep`.

### F-44 · Multi-session provenance & staleness bugs in `consistency.py` (staleness, `_latest_per_subject`, `mriqc`/`qsiprep` mixed versions, `IntendedFor`)
- **Location:** [`_check_container_drift`](../src/duckbrain/core/consistency.py#L404-L441), [`_latest_per_subject`](../src/duckbrain/core/consistency.py#L734-L828), [`_check_staleness`](../src/duckbrain/core/consistency.py#L849-L887), [`_check_fmap_intent_at`](../src/duckbrain/core/consistency.py#L1041-L1113)
- **Subsystem:** Consistency & Provenance
- **Details:**
  1. `_check_staleness` compares newest NORDIC vs fMRIPrep mtime per *subject* instead of per `(subject, session)`, causing false positives when `ses-02` runs NORDIC after `ses-01` finished fMRIPrep and false negatives when `ses-01` becomes stale before `ses-02` finishes fMRIPrep.
  2. `_latest_per_subject` collapses multi-session rows to one entry per subject, hiding mixed container versions/variants across a subject's sessions and letting an in-flight/cancelled `ses-02` row mask `ses-01`'s drift.
  3. `_recorded_container` defers mixed containers to `_check_mixed_provenance`, which only checks `fmriprep` and `nordic`—leaving mixed `mriqc` and `qsiprep` versions silently unreported by both checks.
  4. `_check_fmap_intent_at` ignores standard BIDS `IntendedFor`, flagging valid fieldmaps on external BIDS datasets as mute/unused.
- **Fix:** Scope staleness and provenance reconciliation per `(subject, session)`; extend `_check_mixed_provenance` to `mriqc` and `qsiprep`; recognize non-empty `IntendedFor` in `_check_fmap_intent_at`.

### F-45 · Surveyor & checks edge cases: `NA` handling for NORDIC/MRIQC, `tmp_dcm2bids` wildcard collision, `anat_only` space flags, unguarded I/O
- **Location:** [`_converted_status`](../src/duckbrain/core/surveyor.py#L541-L610), [`_mriqc_status`](../src/duckbrain/core/surveyor.py#L859-L890), [`_check_requested_spaces`](../src/duckbrain/core/checks.py#L364-L386)
- **Subsystem:** Surveyor / Checks
- **Details:**
  1. `_nordic_status` and `_mriqc_status` return `MISSING`/`PARTIAL` instead of `Status.NA` when a converted session has no applicable scans (e.g., anat-only or DWI-only), perpetually offering unrunnable jobs and blocking `fmriprep` under `use_nordic = true`.
  2. `_converted_status` globs `tmp_dcm2bids/sub-{subject}*`, causing a crashed `sub-01_ses-01` or `sub-010` to falsely mark `sub-01_ses-02` or `sub-01` as `PARTIAL`.
  3. `_check_requested_spaces` never checks `anat_only` or whether BOLD inputs exist, falsely flagging all `anat_only=True` fMRIPrep runs as missing every space.
  4. `surveyor.py` has unguarded `dicom.resolve()`, `iterdir()`, `stat()`, and `json.loads(...).get(...)` calls that crash `survey_project` for the entire project on one unreadable folder or malformed JSON.
- **Fix:** Return `Status.NA` for non-applicable converted units and allow `NA` dependencies in `stage_runnable`; match exact `tmp_dcm2bids` unit directory names; skip `anat_only`/BOLD-less units in `_check_requested_spaces`; guard filesystem/JSON reads in `surveyor.py`.

### F-46 · `submissions.tsv` 0-byte row loss & UTF-8 crash; `validate_bids` false `"clean"`; `extra_flags` newline injection; `containers` permanent failure caching; `toolbox.code_url` fake GitHub URLs
- **Location:** [`pipeline.py`](../src/duckbrain/core/pipeline.py#L244-L247), [`L1354-L1392`](../src/duckbrain/core/pipeline.py#L1354-L1392), [`validation.py`](../src/duckbrain/core/validation.py#L196-L234), [`L282-L298`](../src/duckbrain/core/validation.py#L282-L298), [`containers.py`](../src/duckbrain/core/containers.py#L101-L123), [`toolbox.py`](../src/duckbrain/core/toolbox.py#L134-L141)
- **Subsystem:** Core Infrastructure
- **Details:**
  1. An existing 0-byte `submissions.tsv` writes the first row without a header, and the next append's header migration deletes that row; invalid UTF-8 bytes crash `read_submissions` via an uncaught `UnicodeDecodeError`.
  2. `validate_bids` returns `"clean"` if the validator outputs any non-empty JSON object lacking `"issues"`/`"summary"` (e.g. `{"error": ...}`) with non-zero exit; `_first_json_object` fails if a leading warning contains `{` or trailing text follows `}`.
  3. Newlines in `extra_flags` break sbatch `\` line continuations (dropping `--skip-bids-validation --notrack` and running subsequent lines as shell commands); unclosed quotes raise raw `ValueError` instead of `PipelineError`.
  4. `containers._inspect_labels_cached` permanently caches transient `apptainer inspect` failures (`()`) via `@lru_cache` for the lifetime of the GUI process.
  5. `toolbox.code_url` initializes `host = "github.com"`, turning local filesystem git remotes into fabricated `https://github.com/<local-path>/tree/<sha>` URLs.
- **Fix:** Check `st_size == 0` and use `errors="replace"` for `submissions.tsv`; decode with `JSONDecoder().raw_decode` and require `"issues"` or `"summary"` in `validate_bids`; reject newlines and wrap `shlex.split` in `_build_fmriprep`/`_build_qsiprep`; cache container labels only on `returncode == 0`; initialize `host = ""` in `toolbox.code_url`.

### F-47 · `conversion_plan.py` crashes on mixed `None`/`str` fmap groups, list-valued BIDS fields, and passes orthogonal PE pairs
- **Location:** [`conversion_plan.py`](../src/duckbrain/core/conversion_plan.py#L271-L329), [`L518-L524`](../src/duckbrain/core/conversion_plan.py#L518-L524), [`L826-L875`](../src/duckbrain/core/conversion_plan.py#L826-L875)
- **Subsystem:** Conversion Plan
- **Details:**
  1. `sorted(_fmap_halves(...).items())` raises `TypeError` when a config mixes bound (`str`) and unbound (`None`) fieldmaps.
  2. Line 522 checks `len(set(directions.values())) > 1` without checking `pe_axis`, letting orthogonal pairs (`j-` AP + `i` RL) pass silently.
  3. Hand-edited configs with valid BIDS list-valued `B0FieldIdentifier`/`B0FieldSource`, list/glob `SeriesNumber` criteria, or list `custom_entities` crash with `TypeError`/`ValueError` or emit bogus `invalid-filename` errors. Line 869 (`set(out.task_by_series) - known`) misses nonexistent `anat`/`fmap`/`dwi` series numbers.
- **Fix:** Sort with `(kv[0] is not None, kv[0] or "")`; verify `len({p.pe_axis ...}) == 1` and `len(set(directions.values())) == 2`; normalize list-valued BIDS/dcm2bids fields and validate `SeriesNumber` defensively.

### F-48 · Conversion/ingestion edge cases: `auto_assign_subjects` top-up collisions, `detect_fieldmaps` ReproIn/GRE crashes, `dcm2niix_probe` symlinks/suffixes, run-counter collisions
- **Location:** [`ingestion.py`](../src/duckbrain/core/ingestion.py#L728-L736), [`dicom_inspect.py`](../src/duckbrain/core/dicom_inspect.py#L825-L900), [`dcm2niix_probe.py`](../src/duckbrain/core/dcm2niix_probe.py#L91), [`L229-L237`](../src/duckbrain/core/dcm2niix_probe.py#L229-L237), [`L356-L389`](../src/duckbrain/core/dcm2niix_probe.py#L356-L389), [`dcm2bids_config.py`](../src/duckbrain/core/dcm2bids_config.py#L308-L328)
- **Subsystem:** Ingestion & Conversion
- **Details:**
  1. `auto_assign_subjects` assigns `f"{i:02d}"` without skipping already-imported session numbers (colliding on out-of-order/manual top-ups) and creates invalid mixed sessionless+sessioned layouts when a second session arrives for a previously sessionless subject.
  2. `detect_fieldmaps` calls `int(reproin["run"])` without `.isdigit()` (crashing on `run-01a`), emits invalid hyphenated `acq-foo-2` on double-suffixed GRE collisions, and can overwrite an unnamed `"1"` group with a named `"1"` group.
  3. `dcm2niix_probe` binds `series_dir.resolve().parent` rather than `first.resolve().parent` (breaking DataLad/symlinked DICOM files), picks dotfiles like `.DS_Store` as `_first_file`, and drops `_ph`/`_real`/`_imaginary` sidecars.
  4. `build_task_run_mapping` does not reserve explicit `run_token` numbers in `counters`, uses unsanitized case-sensitive counter keys, and increments run counters across `nd_duplicates="both"` pairs.
- **Fix:** Track taken session numbers and flag sessionless→multi-session transitions; guard `isdigit()`, strip repeated `-\d+` suffixes, and deduplicate group keys; bind `first.resolve().parent` and skip dotfiles in `dcm2niix_probe`; normalize counter keys by `(sanitize_task_label(task).lower(), acq_label)` and skip claimed explicit runs.

### F-49 · Conversion/metadata/physio edge cases: empty TSV cells, `dicom_header` crashes, unfiltered `fieldmaps` after skips, `.nii` in `session_bids_exists`, `_duckbrain_converted`, physio `n/a` onset drift
- **Location:** [`bids_metadata.py`](../src/duckbrain/core/bids_metadata.py#L183-L189), [`L564-L570`](../src/duckbrain/core/bids_metadata.py#L564-L570), [`dicom_header.py`](../src/duckbrain/core/dicom_header.py#L230), [`L294`](../src/duckbrain/core/dicom_header.py#L294), [`conversion.py`](../src/duckbrain/core/conversion.py#L250-L259), [`L366-L404`](../src/duckbrain/core/conversion.py#L366-L404), [`physio.py`](../src/duckbrain/core/physio.py#L273-L315)
- **Subsystem:** Conversion / Metadata / Physio
- **Details:**
  1. `generate_participants_from_sourcedata` writes empty cells (`""`/`None`) instead of `"n/a"` (`TSV_EMPTY_CELL`).
  2. `_duckbrain_converted` ignores `dcm2bids_config_dir` and treats empty `sourcedata_dir` as `Path(".")` (CWD).
  3. `dicom_header.py` crashes `list_series` on empty/non-int `RFEchoTrainLength` (line 294) or malformed `ImagePositionPatient` (line 230).
  4. `generate_session_config` passes unfiltered `fieldmaps` to `plan_warnings` after `[series_skip]` skips; `session_bids_exists` ignores uncompressed `.nii`.
  5. `physio.measure` computes binary onset intervals on `finite = values[np.isfinite(values)]`, collapsing time across `n/a` dropouts and distorting `onset_period_s`/`onset_period_dispersion`.
- **Fix:** Normalize empty participant values to `"n/a"`; guard empty paths and check `dcm2bids_config_dir`; wrap numeric casts in `try/except`; pass `_without_skipped_groups` to `plan_warnings`; check `*.nii` in `session_bids_exists`; compute rising-edge indices on the original time-indexed array in `physio.measure`.

### F-50 · QC modules: `domain=""` verdict leak, missing `T1w`/`T2w` & non-sessionwise QSIPrep figures, stripped `space-` labels, `NaN` `cohort_position`, `ses-` keys, DWI `flag_outliers`, HTML report misattribution & `report_embed` regexes
- **Location:** [`qc.py`](../src/duckbrain/core/qc.py#L186-L208), [`L485-L546`](../src/duckbrain/core/qc.py#L485-L546), [`qc_evidence.py`](../src/duckbrain/core/qc_evidence.py#L84), [`L168-L181`](../src/duckbrain/core/qc_evidence.py#L168-L181), [`L238`](../src/duckbrain/core/qc_evidence.py#L238), [`qc_dwi.py`](../src/duckbrain/core/qc_dwi.py#L335-L347), [`qc_report.py`](../src/duckbrain/core/qc_report.py#L86), [`L345-L350`](../src/duckbrain/core/qc_report.py#L345-L350), [`L572-L657`](../src/duckbrain/core/qc_report.py#L572-L657), [`report_embed.py`](../src/duckbrain/core/report_embed.py#L67-L80), [`L143-L182`](../src/duckbrain/core/report_embed.py#L143-L182)
- **Subsystem:** QC & Report Embedding
- **Details:**
  1. Passing `domain=""` to `save_decision` writes a domain state that `load_decisions` promotes into the run-level verdict.
  2. `qc_evidence.runs_with_figures` requires `"task" in entities`, dropping all `T1w`/`T2w` fMRIPrep figures in the no-MRIQC fallback; `find_figure` ignores non-sessionwise `<qsiprep>/sub-XX/figures` layouts; `EvidenceHit.label_for` strips `space-` from `space-*_T1w.svg` because `parse_entities("space-_T1w.svg")` puts `"space"` in `own`.
  3. `cohort_position` returns negative values on `NaN` or out-of-range inputs; `build_run_key` emits `sub-02_ses-_dwi` when `ses=""`; all-`n/a` confounds create a truthy `{"mean_fd": None, ...}` dict that reports motion `"complete"` with an empty chart.
  4. `qc_dwi.flag_outliers` crashes with `KeyError` when `pe_dirs` has `NaN` (`dropna=True` default) and never clears pre-existing `is_outlier=True` because `is_outlier` matches `endswith("_outlier")`.
  5. Exported DWI HTML reports attribute all 8 QSIPrep columns to MRIQC and cite a global `1.5× IQR` rule.
  6. `report_embed._ASSET_REF` matches JS `data = "..."` / `img.src = "..."` inside `<script>`, misses single-quoted attributes, drops `?query#fragment`, skips HTML-escaping `served`, and checks schemes case-sensitively (`HTTPS://` flagged as unresolved).
- **Fix:** Reject empty `domain`; gate `"task"` check on `modality == "bold"`; fall back to subject-level QSIPrep figures; drop empty values from `own`; guard `pd.isna` and non-empty strings; pass `dropna=False` and exclude `"is_outlier"`; split MRIQC/QSIPrep headers in DWI reports; parse HTML tags cleanly in `report_embed.py`.

### F-51 · Catalog engine: `SourceDatasets` self-reference, parquet slug collisions, `auto-stub` mismatch, standalone `qc` crash, dropped root symlinks, unanchored `SUB_RE`/`SES_RE`
- **Location:** [`sweep.py`](../src/duckbrain/catalog/sweep.py#L43-L46), [`L77-L117`](../src/duckbrain/catalog/sweep.py#L77-L117), [`qc_decisions.py`](../src/duckbrain/catalog/qc_decisions.py#L85-L118), [`__main__.py`](../src/duckbrain/catalog/__main__.py#L82-L110), [`supplemental.py`](../src/duckbrain/catalog/supplemental.py#L72-L73), [`L103-L114`](../src/duckbrain/catalog/supplemental.py#L103-L114)
- **Subsystem:** Catalog Engine (`duckbrain.catalog`)
- **Details:**
  1. `read_provenance` turns a BIDS `SourceDatasets` entry with `DOI` and no `URL` into `dataset / ""`, recording the dataset as its own source (and turns `"URL": null` into `"None"`; leading `/` in `bids:` URI `rest` escapes `dataset / link`).
  2. `dataset_slug` collides on `.` vs `raw/` or `a/b` vs `a__b`, silently overwriting parquet files.
  3. `catalog/qc_decisions.py` marks legacy `auto-stub` records `automated=False` (contradicting `core/qc.py`), materializes empty-history files as null rows, and fails standalone `python -m duckbrain.catalog qc` when `inventory/` does not exist yet.
  4. `supplemental.collect_files` silently drops top-level symlinks at the raw BIDS root (both `is_file(follow_symlinks=False)` and `is_dir(follow_symlinks=False)` are `False`), and unanchored `SUB_RE`/`SES_RE` misattribute filenames like `analyses-v2.csv`, `responses-1.tsv`, or `resub-01.log`.
- **Fix:** Support `DOI`/guard empty URLs and leading `/` in `read_provenance`; hash-suffix parquet slugs; align `auto-stub`/empty-history logic with `core/qc.py` and `mkdir(parents=True)` for `db_path.parent`; handle symlinks explicitly and anchor `SUB_RE`/`SES_RE` to `(?:^|[/_])`.

### F-52 · GUI edge cases: broken DICOM symlink crash, `None` cells in Conversion/Ingestion tables, permanent `dcm2niix` probe failure caching, unguarded `save_dcm2bids_config` & config widget crashes, headroom counting labmates, Setup container & override mismatches
- **Location:** [`qc_panels.py`](../src/duckbrain/gui/qc_panels.py#L405-L422), [`L584-L589`](../src/duckbrain/gui/qc_panels.py#L584-L589), [`L1120-L1172`](../src/duckbrain/gui/qc_panels.py#L1120-L1172), [`conversion_panels.py`](../src/duckbrain/gui/conversion_panels.py#L75-L112), [`3_BIDS_Conversion.py`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L177-L199), [`L876-L915`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L876-L915), [`L1494-L1528`](../src/duckbrain/gui/views/3_BIDS_Conversion.py#L1494-L1528), [`2_Data_Ingestion.py`](../src/duckbrain/gui/views/2_Data_Ingestion.py#L244-L266), [`L339-L348`](../src/duckbrain/gui/views/2_Data_Ingestion.py#L339-L348), [`0_Project_Status.py`](../src/duckbrain/gui/views/0_Project_Status.py#L229-L291), [`L464-L489`](../src/duckbrain/gui/views/0_Project_Status.py#L464-L489), [`L1110`](../src/duckbrain/gui/views/0_Project_Status.py#L1110), [`4_Preprocessing.py`](../src/duckbrain/gui/views/4_Preprocessing.py#L43), [`L121-L352`](../src/duckbrain/gui/views/4_Preprocessing.py#L121-L352), [`1_Project_Setup.py`](../src/duckbrain/gui/views/1_Project_Setup.py#L234-L237), [`L522-L526`](../src/duckbrain/gui/views/1_Project_Setup.py#L522-L526)
- **Subsystem:** GUI Views & Panels
- **Details:**
  1. **QC UI:** `measure_table` hides the `Flagged` column on small DWI cohorts that DO have active NDC flags; `render_overview` renders an empty table when MRIQC hasn't run even though `scope_bar` announces the fMRIPrep fallback; `iqr_multiplier` outside `[1.0, 3.0]` crashes the slider.
  2. **Conversion UI:** Broken DICOM symlinks bypass the existence guard and crash `list_series` with `FileNotFoundError`; cleared `task` cells in `st.data_editor` become literal `"None"` (`task-None`); `save_dcm2bids_config` is outside `try/except`, crashing on read-only `sourcedata/` instead of showing its helpful `dcm2bids_config_dir` message; `_probe_cached` caches transient `dcm2niix` timeouts permanently.
  3. **Ingestion UI:** Cleared `bids_subject` (`None`) bypasses `!= ""` filtering (`sub-None`); `InvalidLabel` errors display the collision banner because line 339 matches `.startswith("NOT ingested")`.
  4. **Status / Preprocessing / Setup UI:** `_queue_headroom` passes `len(jobs["active"])` (including labmates' jobs) against the current user's `submit_limit`; invalid/sub-GB `memory` or invalid `output_resolution` crashes `4_Preprocessing.py` and `0_Project_Status.py` popovers; `4_Preprocessing.py:43` calls `Path(log_dir).mkdir(...)` on page load, crashing on read-only projects; `1_Project_Setup.py` container checks omit `f"{name}_{ver}.sif"` (default `singularity pull` name) and `_project_overrides` misses overrides when user config leaves a key unset.
- **Fix:** Apply targeted guards/fixes at each site (normalize `None` cells, filter `my_active` by `current_user()`, wrap `save_dcm2bids_config` & `parse_mem_gb`, check `f"{name}_{ver}.sif"`, avoid caching failed probes, remove eager `mkdir` on Preprocessing load).

---

## Low Findings

### F-53 · Unquoted interpolations and minor shell/template issues
- **Location:** [`freesurfer_recon.sbatch.j2`](../templates/sbatch/freesurfer_recon.sbatch.j2#L92), [`qsiprep.sbatch.j2`](../templates/sbatch/qsiprep.sbatch.j2#L20), [`nordic_bids_input.sbatch.j2`](../templates/sbatch/nordic_bids_input.sbatch.j2#L2), [`script.sh.erb`](../ondemand/template/script.sh.erb#L19), [`L55`](../ondemand/template/script.sh.erb#L55)
- **Details:** `{{ fs_bin_dir }}/recon-all` is unquoted (`| sh` missing); `qsiprep.sbatch.j2:20` echoes `{{ bind }}` inside double quotes without escaping; `nordic_bids_input.sbatch.j2` produces `nordic_bids_01_` / `ses-` if `session` is empty; `ondemand/template/script.sh.erb` uses `eval echo` on user-provided directory inputs, which breaks on spaces/quotes/shell metacharacters.

### F-54 · `slurm/submit.py` leaks `/tmp/*.sbatch` files when `scripts_dir=None` and races on concurrent `{job_name}.sbatch`
- **Location:** [`_stage_script`](../src/duckbrain/slurm/submit.py#L21-L35), [`submit_job`](../src/duckbrain/slurm/submit.py#L86-L105)
- **Details:** `NamedTemporaryFile(delete=False)` is never removed after `sbatch` reads it; concurrent submissions of the same `job_name` overwrite `{job_name}.sbatch` before `sbatch` / `_archive_script` finishes.

### F-55 · `gui/app.py` mutates process-global `os.environ[PROJECT_ENV]`; `gui/components.py` unguarded `Path(sel).is_dir()` & bounded `range(10_000)` counter
- **Location:** [`activate_project`](../src/duckbrain/gui/app.py#L105-L113), [`directory_picker`](../src/duckbrain/gui/components.py#L363), [`embed_tool_report`](../src/duckbrain/gui/components.py#L534)
- **Details:** Mutating `os.environ[PROJECT_ENV]` leaks project switches across concurrent browser tabs in the same Streamlit process; `Path(sel).is_dir()` lacks the `try/except OSError` guard `_nearest_dir` has; `iter(range(10_000))` raises `StopIteration` on >10,000 report assets (use `itertools.count()`).

### F-56 · `qsiprep.grouping_patch_binds` leaks raw `FileNotFoundError` in non-editable installs
- **Location:** [`grouping_patch_binds`](../src/duckbrain/core/qsiprep.py#L236)
- **Details:** `_patches_dir()` raises `FileNotFoundError` instead of `QsiprepConfigError` when `patches/qsiprep/` is absent (wheel builds only package `src/duckbrain`), bypassing `_build_qsiprep`'s `PipelineError` translation.

### F-57 · Minor `checks.py`, `expectations.py`, and `bug_report.py` edge cases
- **Location:** [`checks.py`](../src/duckbrain/core/checks.py#L472), [`L544`](../src/duckbrain/core/checks.py#L544), [`L789-L799`](../src/duckbrain/core/checks.py#L789-L799), [`expectations.py`](../src/duckbrain/core/expectations.py#L264), [`L319-L364`](../src/duckbrain/core/expectations.py#L319-L364), [`bug_report.py`](../src/duckbrain/core/bug_report.py#L75-L80), [`L108`](../src/duckbrain/core/bug_report.py#L108), [`L138-L153`](../src/duckbrain/core/bug_report.py#L138-L153)
- **Details:** `_measure_sdc` uses `_fmriprep_input_dir` instead of `_fmriprep_tree_input_dir`; `_first_volumes_match` omits `equal_nan=True`; `checks.json` is written non-atomically; `core/expectations.py` counts 0-byte NIfTIs, collapses `[""]`/`[None]` `B0FieldIdentifier` lists, and emits `""` for `"sub-"`; `bug_report._redacted` skips dicts inside lists, `newest_logs` fails the whole section if one file vanishes, and `_error_section` crashes if `last_error["trace"]` is `None`.

### F-58 · Minor `qc.py` & `catalog/` hardening: non-dict MRIQC JSON, `±inf` IQR, unclosed DuckDB handles, non-prefix `replace()`
- **Location:** [`qc.py`](../src/duckbrain/core/qc.py#L120-L131), [`L260-L267`](../src/duckbrain/core/qc.py#L260-L267), [`sweep.py`](../src/duckbrain/catalog/sweep.py#L196), [`expectations.py`](../src/duckbrain/catalog/expectations.py#L156-L180)
- **Details:** `load_mriqc_metrics` crashes on non-dict JSON; `±inf` disables `_iqr_outlier` for the whole column; all four `catalog/` tiers open DuckDB without a context manager, leaking exclusive locks on exception; `catalog/expectations.py` uses `replace(..., 'ses-', '')` globally instead of prefix-only `regexp_replace`.

### F-59 · Minor DICOM/conversion/ingestion helpers & GUI error handling
- **Location:** [`dicom_inspect.py`](../src/duckbrain/core/dicom_inspect.py#L108-L110), [`L260`](../src/duckbrain/core/dicom_inspect.py#L260), [`L356`](../src/duckbrain/core/dicom_inspect.py#L356), [`L612-L616`](../src/duckbrain/core/dicom_inspect.py#L612-L616), [`L1087-L1088`](../src/duckbrain/core/dicom_inspect.py#L1087-L1088), [`ingestion.py`](../src/duckbrain/core/ingestion.py#L238), [`L328`](../src/duckbrain/core/ingestion.py#L328), [`conversion_plan.py`](../src/duckbrain/core/conversion_plan.py#L644-L710), [`conversion.py`](../src/duckbrain/core/conversion.py#L62-L63), [`qc_panels.py`](../src/duckbrain/gui/qc_panels.py#L689), [`1_Project_Setup.py`](../src/duckbrain/gui/views/1_Project_Setup.py#L442), [`3a_Project.py`](../src/duckbrain/gui/views/3a_Project.py#L347)
- **Details:** `_recover_func_from_sbref` omits `_SBREF_SUFFIX` check; `_ND_STRIP` leaves leading `_` on `ND_mprage`; `_TASK_NOISE` strips `bold$` before `sbref$`; `validate_label` accepts non-ASCII Unicode alphanumerics; `discover_sessions` drops scan time for same-day sorting; `plan_warnings` compares raw entity order in `orphan-sbref` and cites `B0FieldIdentifier` instead of `B0FieldSource` on line 710; `build_dcm2bids_command` doesn't `.resolve()` relative bind paths; `list_series` lacks `PermissionError` guard; `qc_panels.run_signoff` calls `getpass.getuser()` unguarded; several GUI save handlers lack `try/except OSError` and `3a_Project.py:347` omits `if not project_dir:`.

---

## Recommended Remediation Sequence

1. **Immediate (Data Loss, Security, Broken Builds):**
   - Fix `scripts/setup_env.sh` (`tomli_w` → `tomlkit`, **F-03**), `ondemand/template/script.sh.erb` (`unset password`, **F-05**), and `freesurfer_recon.sbatch.j2` (`mv -T` + exit check, **F-06**).
   - Escape/parameterize SQL in `catalog/expectations.py` (**F-01**), lock & atomically write `core/qc.py:save_decision` with `run_key` validation (**F-12**), sanitize SVG in `qc_panels._show_figure` and escape HTML in `qc_report._render_motion_status` (**F-13**), and harden `report_embed.resolve_asset` (**F-14**).
   - Scope `dcm2bids_json_override` / `dcm2bids_config_editor` per `(project, subject, session)` (**F-04**) and fix the nested `st.expander` crash (**F-32**).
2. **Cluster & Pipeline Correctness:**
   - Bind-mount `--bids-filter-file` in `fmriprep.sbatch.j2` / `qsiprep.sbatch.j2` (**F-07**); fix NORDIC MATLAB `-batch`/error exit, space-safe/deduped `BOLD_FILES`, `magnitude_only` enforcement, and partial-NORDIC preflight (**F-02, F-09, F-10, F-11**).
   - Fix depth-4 nipype crash detection + per-subject cutoff + `qsiprep` coverage (**F-08**), `_links_to_nordic` (**F-15**), `_fmriprep_status` (**F-16**), `_job_state_maps` array ties (**F-17**), `_merged_coverage` (**F-18**), `advance_one` ordering (**F-19**), and `project_key` symlink canonicalization (**F-35**).
3. **DICOM/BIDS Conversion & Metadata Accuracy:**
   - Fix `detect_fieldmaps` ND/derived resurrection (**F-22**), Enhanced MR GRE & single-file BOLD headers (**F-23**), complex phase BOLDs (**F-24**), SBRef/`T2_FLAIR`/multi-word fmap matching (**F-25**), empty `_ND` twins & GRE pairing (**F-26**), `write_participants_tsv(append=False)` & pediatric ages (**F-27**), `ingest_session`/`sort_dicoms` (**F-28**), and `physio.assess` (**F-29**).
4. **GUI State, Catalog Engine & Remaining Edge Cases:**
   - Isolate cross-project `st.session_state`, fix `_pick`, `evidence_viewer` key, GRE display, FreeSurfer popover lookup, partial bulk submit, and Expectations roster preservation (**F-33, F-34, F-52**).
   - Fix `catalog/` sessionless joins, override deduplication, empty sweeps, and provenance/supplemental edge cases (**F-31, F-51**), plus HTTP/2 cookies (**F-36**), UTF-8/atomic TOML saves (**F-37**), SLURM timeouts (**F-38**), and remaining Medium/Low items.
