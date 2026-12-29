# Changelog

Notable changes to duckbrain. Format follows [Keep a Changelog](https://keepachangelog.com);
versioning follows [Semantic Versioning](https://semver.org).

duckbrain is distributed by `git clone` and served from a working copy, so most
users sit *between* releases. Provenance therefore records a `git describe` of the
actual checkout (e.g. `v0.1.0-3-gabc1234`), not the release number below — see
`core.bids_metadata._duckbrain_generated_by`.

## [Unreleased]

### Changed

- **The home page is a map of your pipeline.** A project now opens on **Pipeline**:
  the steps it runs, in order, with the folder each one reads and writes and how
  many subjects are finished. Click a step for its settings, its container, the
  exact command it runs, and a link to the page that runs it. Optional steps
  (NORDIC, gradunwarp, FreeSurfer 8, MRIQC, QSIPrep) can be dragged in or out,
  or clicked. A red **!** marks a step that cannot run yet.
  - Aligning all of a subject's sessions together (`[fmriprep] subject_fit`) is a
    switch in fMRIPrep's panel, which then shows the progress, resources and
    command of each of its two passes.
  - The settings that were on **Setup** are each under the step that uses them.
    What several steps use (account, partitions, containers folder, FreeSurfer
    license, scratch folder) is under **Shared settings**. Setup now only opens
    and creates projects. Nothing in a project's config file changes.
  - Tool versions are picked from the images in the containers folder.
  - Some settings that needed a text editor are on the page now: each step's CPUs,
    memory and time limit, fMRIPrep's output spaces, extra arguments, and the
    QC flagging thresholds.
- **The Preprocessing page is gone.** Every step runs from its own panel on **Pipeline**.
  - **Memory for this launch**, under a step's Actions, gives more (or less) memory to
    the jobs you start now, such as a subject whose job ran out. The project's
    setting stays as it is. Every step duckbrain ships has it; it used to be three.
  - CPUs, output spaces and extra arguments are project settings only.
  - Pipeline says when you can't write to the project's log folder, before you try
    to launch.
- **`participants.tsv` and `dataset_description.json` are shown before they are changed.**
  The Project page shows each file as it is, and what an update would add. Updating
  keeps everything already there. **Start over** writes the file again from nothing,
  and keeps the old one in `code/replaced/`.
- **The BIDS dataset's panel can list the project folder**: each subject's scans
  counted by kind, each results folder, and every file in one you choose.
- Each step's panel quotes the tool's own description and links to it, then says what
  the step reads here. The advice on whether to use a step is gone.
- Every settings form names the file it saves to, and the button that goes to Status
  says so.
- **One results folder holds results made one way.** fMRIPrep, MRIQC and QSIPrep
  each write every subject into one folder. Changing the version partway used to
  leave a folder with both, where every subject counted as finished and the
  folder's own description named only the last version. Now a launch is refused
  when the folder holds results made another way. For fMRIPrep that is its
  version, NORDIC, gradunwarp, whose brain surfaces it uses, whether sessions are
  aligned together, the T1w selection, and extra arguments; for QSIPrep its
  version, voxel size, distortion grouping, T1w selection and extra arguments;
  for MRIQC its version. CPUs, memory, time and output spaces can still change.
  - **Changing one of these on the Pipeline page asks first**, if there are
    results: keep things as they are, or start a new folder. The old results are
    kept beside it (`fmriprep_26.0.0`), and everyone is run again.
  - **A folder that is already mixed takes no more runs.** Start a new one from
    fMRIPrep's, MRIQC's or QSIPrep's box on the Pipeline page.
  - Each folder carries a small `.duckbrain-recipe.json`, written at the first
    launch. A folder from before this gets one at its next launch.
  - Status names the subjects when one folder mixes FreeSurfer 8 surfaces with
    fMRIPrep's own.
- **A project can say it does not use MRIQC or QSIPrep** (`[mriqc] use_mriqc`,
  `[qsiprep] use_qsiprep`). The stage reads n/a and nothing asks for its
  container. Both are on unless you turn them off.
- **Tool versions and paths belong to the project, not to whoever launches.**
  Container versions, the containers directory, the FreeSurfer license, the
  NORDIC toolbox and the scratch directory are now project settings on the Setup
  page, saved in `code/duckbrain.toml`. A new project starts with them written
  down. Before, they came from each person's own config unless the project
  happened to set them, so two people on one project could run different
  versions.
  - **Action needed for some existing projects.** A project that does not state
    a container version can no longer launch the stage that needs it. Setup
    lists what is missing, with the value from your own config or duckbrain's
    default, and writes it into the project with one button. Status, Conversion
    and Preprocessing say when this is needed.
  - Your own config (`~/.config/duckbrain/config.toml`) now holds only your
    SLURM email settings and recent projects. Anything else in it is ignored,
    including a SLURM account, partition or memory. So is `config/local.toml`.
  - Setup's fields now show the value a job will use, and its container checks
    look where the job will look. They showed and checked your own values even
    when the project set others.
  - The containers directory starts empty. It used to suggest `~/containers`,
    which nobody else on a project can read.
  - Each job's request record lists the tool settings it ran with.
- **The Status board fits a laptop.** Stages nobody in the project uses are named
  in one line instead of taking a column each. The overview's counts are no
  longer cut short ("116/…") in a project of 100 subjects or more.
- Buttons and messages on the board name the tool ("Run QSIPrep", "submit 3
  Gradient correction job(s)"), not duckbrain's internal stage keys.
- QSIPrep's empty resolution box says it is required.

### Added

- **YADO, a denoiser for T1w scans, as an optional step before FreeSurfer 8.** It runs the
  authors' release, with its code, weights and container pinned and checked. duckbrain
  makes the brain mask it is given, and puts its result back into the whole head.
  For 1 mm scans only, and off by default. [docs/yado.md](docs/yado.md) says how to
  get it, and what is YADO's default and what is not.
- **Steps of your own.** A project can add its scripts to the pipeline in
  `code/duckbrain.toml`: a denoiser before the surfaces, a GLM after fMRIPrep.
  Each gets a box on the map, a Run button, a column on Status, holds and a log
  entry. The script must be committed to git, and every model, container or
  toolbox it uses named with an exact version or a stated reason there is none.
  Both are checked at launch and again when the job starts, and a record is
  kept beside the results. See
  [docs/project-steps.md](docs/project-steps.md).
- FreeSurfer's panel shows the FastSurfer version and the folder of processed
  T1w images, and the map shows that folder with how many subjects are ready.
- **Presets: a lab's or a course's starting point for new projects.** A preset is
  a file with the account, paths and versions a new project should start with.
  When one exists, Setup asks which to start from and copies it into the
  project. Changing a preset later changes no existing project.
  `config/presets/README.md` says how to write one.
- **A converted BOLD is checked, not only counted.** The Converted stage graded a
  session complete when it held enough files, so a wrong image under a BOLD name went
  unnoticed. Runs stopped by hand produced exactly that: dcm2niix writes the
  incomplete last volume as a separate 3D image, and it could take a run's name.
  Each conversion job now ends by opening its BOLD files. It fails if one is not 4D,
  has fewer than `[conversion] min_bold_volumes` volumes (default 2), is a fragment
  of another series, shares its series with another run, or if a series the config
  names is missing. The session then grades partial and its cell names the files.
  Sessions converted before this keep their grade and are listed as not checked under
  Outcome checks on the Project Status page; the button there checks them, as does
  `python -m duckbrain.core.conversion_check project --project-dir <project>`.
  A session that fails can become runnable again under Converted, so look before
  using Run all. `docs/sanity-checks.md` has the rules.
- **The Status board can be limited to some subjects, and to stages with work
  left.** Two filters above the board, **Subjects** and **Unfinished in**, limit
  the rows. A column's **Run all** now covers exactly the rows the filters show,
  on every page, and its title says which subjects that is. A subject with
  several ready sessions also has a **Run all** of its own, on its label. With no
  filter set, Run all covers what it did before.
- **Project holds.** `[holds]` in `code/duckbrain.toml` names subjects or sessions
  the project does not want launched, each with a reason, for every stage or only
  some. They show as *held* on the board, and no page can launch them. A mistake
  in the section stops every launch and says what is wrong, instead of leaving a
  hold that does nothing.
- **`[conversion] require_reviewed_config`.** When true, a session converts only
  from a dcm2bids config somebody reviewed; duckbrain does not generate one.
  Off by default. Either way, a config duckbrain generates now says in the file
  that it is unreviewed, until it is saved from the Conversion page.
- **`docs/gradient-correction.md`: what the gradient-correction stage does and why.**
  It covers the inputs and the exact tool calls, the step-by-step map to the HCP pipelines,
  each difference from HCP with its reason (float output; the gradient Jacobian
  applied always, which matches HCP with spin-echo fieldmaps but not for runs
  without a fieldmap, with the reason), the code duckbrain adds and why it is needed, and the checks that guard it.
  `unwarp_series.sh`'s header now gives the same reasons.
- **One BOLD-to-anatomy alignment per subject, in jobs of one session each.**
  fMRIPrep 26's `--bold-coreg-level subject` needs all of a subject's runs in one
  job. `[fmriprep] subject_fit = true` splits it: a new fMRIPrep fit stage
  estimates every session of a subject (`--level minimal`), and each session's
  fMRIPrep job then writes its series from that fit. fMRIPrep rebuilds and
  overwrites the subject's alignment when a job finds any run without its
  transform, with only a warning, so a session is refused unless every one of its
  runs is in the fit and older than it; a fit and a session of one subject are
  never active together; and sessions written before the latest fit read partial
  on the board. Sessions that cannot share the alignment (another voxel size, or
  no fieldmap where the rest have one) go in `[fmriprep] run_level_sessions`,
  which is checked against the data in both directions.
- **Gradient-nonlinearity correction, folded into fMRIPrep's one resampling.**
  For scanners that save EPIs uncorrected (`NonlinearGradientCorrection: false`),
  `[gnc] use_gnc = true` adds a Gradient correction stage between conversion (or
  NORDIC) and fMRIPrep. It unwarps every BOLD, SBRef and fieldmap of a session
  with gradunwarp and FSL, one array task per run, into `[gnc] unwarped_dir`, and
  keeps the warps in `derivatives/gnc`. fMRIPrep estimates everything on the
  unwarped images, and a patch mounted over five of its files
  (`patches/fmriprep/`, 26.0.0 only) resamples the original series with the
  warp included, as the HCP pipelines do, instead of interpolating twice.
  Refused: an image whose sidecar does not say `false`; multi-echo, phase and
  non-EPI-fieldmap data; another fMRIPrep version, or an image of 26.0.0 whose
  files are not the ones the patch was made from; and an fMRIPrep launch while
  any image is uncorrected, or corrected from an older source or other
  coefficients. A tree built without the correction is not overwritten by a run
  with it. The coefficient file is the vendor's and is only ever read in place.
- **MRIQC 26 output is read, beside 24.x's.** MRIQC 26 replaces each run's
  `<stem>.json` with `<stem>+iqms.parquet`. The Status board and the QC pages
  read both. To run it, set `mriqc_version = "26.1.1"` (the shipped default is
  still 24.0.2) with the image at `<containers_dir>/mriqc-26.1.1.sif`.
  The two versions' values are not comparable, so one tree holds one format:
  - Launching is refused when `derivatives/mriqc` already holds the other
    version's metrics. Move that tree aside first. The Status board's
    consistency panel says so too.
  - Only the format the configured version writes counts toward completion. A
    26.x run that failed in a 24.x tree reads partial, not complete.
  - The QC pages show only the 26.x files of a mixed tree, and say how many
    they left out. A metrics file that cannot be read is now named instead of
    skipped.
  - Diffusion SNR follows each file's own version: up to 26.1.0 MRIQC's shell 1
    is the b0 again and the highest shell is missing. The worst-shell value is
    lower on 26.1.1 for that reason.
  - The 26.x job points `TEMPLATEFLOW_HOME` at the templates inside the image.
    The image leaves it unset, so under Apptainer each job would otherwise
    download them into `~/.cache/templateflow`.
  - 26.1.1 needs far more memory for long BOLD runs, and the default 32 GB is
    too little above roughly 250 volumes of a 124 x 124 x 69 grid. Raise
    `[slurm.overrides.mriqc] memory` first; `config/base.toml` has the rule.
- **The FreeSurfer recon stage can build on FastSurfer's segmentation, and
  read its T1ws from a derivative tree.** `[freesurfer] seg_prior =
  "fastsurfer"` (with `fastsurfer_version` pinned, image at
  `<containers_dir>/fastsurfer-cpu-v<version>.sif`) runs recon-all in two
  calls: autorecon1, then FastSurfer's `--seg_only` segmentation of
  recon-all's own `orig.mgz` replaces `aseg.auto_noCCseg.mgz`, then
  autorecon2 + autorecon3. The job refuses to import the recon unless the
  segmentation is on `orig.mgz`'s grid, the resumed call ran no labeller of
  its own, and the final file is FastSurfer's byte for byte.
  `[freesurfer] t1w_dir` points recon-all at a derivative tree (a denoised
  copy, say; relative paths are under the derivatives dir). Each raw T1w must
  have exactly one counterpart there, matched on its name with any `desc-`
  entity removed, and a missing one is refused rather than skipped.
  Defaults are unchanged (`synthseg`, raw T1ws).
- **fMRIPrep's `--bold-coreg-level subject` is refused for a per-session
  launch.** It builds one BOLD reference from every run the job sees, and a
  duckbrain job sees one session, so each session would silently get a
  one-session "subject" reference. `session` and `run` pass; a sessionless
  study's job sees every run and passes too.
- **Every recon records how it was built** (`scripts/duckbrain-recon.txt`:
  segmentation prior, T1w source, inputs, job). The stage's status, its
  import, and fMRIPrep's `--fs-no-resume` gate now require the record to
  match `[freesurfer]`: a complete SynthSeg recon of the raw T1ws is no
  longer imported into a project that asks for FastSurfer on denoised T1ws.
  Refusals name the difference. A recon from before the record is taken as
  built the default way, so existing projects grade as before.
- **A project's Status board shows every member's jobs.** Every job now
  carries the project's tag as its Slurm comment
  (`#SBATCH --comment=duckbrain:<project>-<hash>`). When the project config
  names a Slurm `account`, the board asks Slurm for the whole account and
  keeps the jobs with this project's tag, whoever submitted them. A cell a
  labmate is running reads running, names who submitted it, and offers no
  Run button. Cancel is offered only on your own jobs. The all-jobs panel
  gains a User column and lists this project's jobs from everyone plus your
  own from anywhere. This also fixes a bug where another of your projects'
  identically named job (`fmriprep_04_01`) showed up on this project's board.
  Jobs submitted before the tag existed still count when they are yours or
  when this project's submission log recorded their id. Without an account
  configured, the board shows your own jobs as before.
- **Launching re-checks Slurm first.** `advance_one` refuses a launch when
  this project already has the same job queued or running, and names who
  submitted it. This closes the gap left by a board that can be minutes old.
  If Slurm cannot be asked, the launch goes ahead.
- **The submission log records who submitted each job.** New `user` column
  in `code/logs/submissions.tsv` (older logs gain it, empty for their old
  rows), and a `user` field in each `requests/<job_id>.json`. Appends and
  the header migration are serialised with a lock file, so two members'
  GUIs cannot lose each other's rows.
- **A guide to reviewing the GUI off the cluster, `docs/off-cluster.md`.**
  It is for people with no Talapas account who want to read the screens,
  try the controls and report what confuses them. The guide installs
  duckbrain on a laptop and fetches a public demo dataset (OpenNeuro
  ds000102 with its published MRIQC and fMRIPrep outputs, about 400 MB).
  It then lists what each page does without SLURM or containers: QC review
  works fully, and Submit fails for each subject naming the missing
  `sbatch`. Running duckbrain off the cluster is still unsupported; this is
  for review only.

### Fixed

- **Validate now** closed its panel when it finished, so the result was hidden.
- **Adding people to a `participants.tsv` saved without a final newline** put the first
  new person on the end of the last row, which lost them and spoiled that row's last
  value. Check a file you edited by hand and then generated again.
- **The version of duckbrain that ran is recorded for everyone.** Git refuses to
  read a checkout another person owns. On a shared copy of duckbrain, jobs
  launched by anyone but its owner were therefore recorded with the bare release
  number, and NORDIC runs with no toolbox version. Records already written stay
  as they are.
- **The SSH tunnel command names a login host that exists**,
  `login.talapas.uoregon.edu`. The one `launch.sh` printed did not resolve.
- From a run on the QC Inspect page, one press of the browser's Back button
  returns to the Overview. It took three.
- **The catalog keeps the files a `.bidsignore` lists.** From bids2table 2.4 the
  indexer skips them, and fMRIPrep's `.bidsignore` names its confounds, surfaces,
  boldrefs and transforms: on the lab dataset, `derivatives/fmriprep_v1` went from
  25,947 rows to 13,140 and lost all 903 confounds tables. The sweep now hands
  bids2table a folder of links to each dataset's `sub-*` folders and writes the
  dataset's own `dataset` and `root` back. Same catalog as before on 2.3; on 2.4
  the only changes are 2.4's own (`atlas`, `tpl`, `scale`, `cohort` become
  columns; JSON data files are indexed).
- **A NORDIC run that fails in MATLAB now fails its job.** The job used to
  start MATLAB with `-r "...; exit;"`. An error skipped the `exit`, MATLAB
  read end-of-input at its prompt and returned 0, so the board showed success
  for a run that wrote nothing. It now uses `matlab -batch`, which fails on an
  error, and it also fails if MATLAB exits cleanly but leaves no denoised
  file. Launching NORDIC with no `nordic_toolbox_dir` set, or with one that
  has no `NIFTI_NORDIC.m`, is refused before anything is written or queued.
- **The OnDemand session's access token no longer reaches submitted jobs.**
  OnDemand hands the token over as `password`, and that copy stayed in the
  GUI's environment, which every submitted job inherits. It is now removed
  once the gate has it.
- **The hand-edited dcm2bids JSON stays with the session it was written
  for.** With the Advanced override switched on, moving to another session
  used to keep the first session's JSON, which the second session would then
  save and submit as its own.
- **The catalog's expectations tier accepts apostrophes.** An apostrophe in
  a dataset path, a declared label or the BIDS root used to break the
  expectations build. Empty lists in a `[[scope]]` are accepted too.
- **`scripts/setup_env.sh` builds a fresh environment again.** It still
  imported `tomli_w` after the switch to `tomlkit`.
- **A finished FreeSurfer recon is never deleted by a failed import.** If
  moving the recon into the shared import directory failed, the job used to
  delete the staged copy anyway and report success, losing 12–36 hours of
  recon-all. It now keeps the staged copy and fails, and the next launch
  imports it without re-running.
- **QC verdicts cannot overwrite each other or erase a record's history.**
  Two reviewers saving at once could lose one entry. A record file that
  could not be read used to be replaced by a fresh one holding only the new
  entry. Saves are now locked and atomic, and an unreadable record is left
  alone and reported on the Inspect page.
- **QC figures can no longer run script.** A hover-animated SVG figure is
  now shown in a frame where its scripts cannot run, so an SVG planted in a
  derivatives folder cannot act as whoever opens the Inspect page. The
  hover animation still works.
- **The full-window report link answers 404, not a server error,** for a
  malformed or looping path. A figure whose name is percent-encoded in the
  report (`a%20b.svg`) now resolves.
- **Hand-edited dcm2bids JSON that is valid JSON but not a config** is
  reported in the preflight instead of crashing the Conversion page. A DICOM
  sort that refuses (input and output overlap) shows its reason instead of a
  traceback.
- **fMRIPrep and QSIPrep can read the BIDS filter file.** The file lives in
  the project's log directory, which was not bound into the container, so
  any session filter or T1w `rec-` selection failed at startup.
- **Each NORDIC array task denoises the run it was counted for.** The job
  rebuilt its run list with `ls`, which split paths containing a space and
  listed both halves of a `.nii`/`.nii.gz` pair. The list is now written
  into the script from the same discovery that sizes the array.
- **NORDIC refuses what it cannot do.** `magnitude_only = false` and
  `part-phase` BOLD runs are refused at launch (complex NORDIC is not
  supported). fMRIPrep with `use_nordic` is refused until every BOLD run
  has its denoised output, rather than launching on a partly raw tree.
- **Crash records inside a subject's own log folder are seen.** fMRIPrep
  and QSIPrep write most crash files to `sub-<id>/log/<run>/`, which
  neither the job's work-dir cleanup nor the board's crash check reached.
  QSIPrep crashes are now reported too, and a subject's crash is cleared
  only by a re-run of that subject.
- **A project under a folder named `nordic` reads as raw.** Any ancestor
  called `nordic` made a raw fMRIPrep tree read as NORDIC-fed: raw launches
  were refused, grading used the wrong inputs, and QC said "nordic".
- **A session fMRIPrep never started reads missing, not partial,** once
  another session of the same subject has finished.
- **A NORDIC array with one failed task reads failed,** and an array with
  tasks running and pending reads running.
- **QSIPrep sessions with several acquisitions grade complete when they
  are.** An unqualified pair beside an `acq-` pair used to read partial for
  good.
- **A refused or exported launch writes nothing.** The duplicate-job check
  now runs before any file is written, and NORDIC's provenance sidecars are
  written only once the job is accepted.
- **A failed config save no longer empties the file.**
  - Project and user configs are written as UTF-8 and replaced in one step.
    Under a Latin locale, one failed save used to leave a 0-byte
    `duckbrain.toml`.
  - Changing a setting between `1` and `true` is now saved.
- **Access gate:**
  - a valid cookie sent in a split HTTP/2 cookie header is accepted;
  - a non-Latin-1 page path redirects instead of failing;
  - `X-Forwarded-Proto` is read case-insensitively, from the first hop.
- **The board survives a hung or absent SLURM.** squeue and sacct queries
  time out after 15 s, and off the cluster they read as no jobs.
- **NORDIC:**
  - relaunching keeps the provenance of `.nii` runs already denoised;
  - an anat removed from raw BIDS leaves the staged tree;
  - a tree on another filesystem is not copied again at every launch.
- **fsaverage repair:**
  - the template is never missing while it is being repaired;
  - concurrent repairs don't collide;
  - `fsaverage:den-10k`-style spaces are checked as the template they
    copy.
- **Switching projects no longer carries the last project's page state.**
  Before, QC notes, fMRIPrep flags, the QSIPrep resolution and the planned
  participant count followed you into the next project opened in the same
  session.
- **QC pages:**
  - the Modality and Run boxes no longer snap back on every second change;
  - a run's figure set larger than the auto-open limit stays closed,
    whatever the previous run did.
- **Freeze keeps a declared roster of subject labels** instead of replacing
  it with its count.
- **Project Status:**
  - a multi-session FreeSurfer cell shows its job id, log and Cancel;
  - a partly failed bulk run keeps its per-unit table on screen.
- **Conversion page:** a gradient-echo fieldmap pair is shown as
  magnitude/phase difference, and as complete.
- **Catalog:**
  - sessionless datasets resolve, instead of every unit reading as both
    missing and surplus;
  - a per-subject unit replaces the template row it overrides;
  - a sweep that indexes nothing still writes its report;
  - exception notes are listed in a stable order.
- **Requires Streamlit 1.60 or newer.** Older versions wiped subject and
  session mappings typed into the Ingestion table after an ingest.
- **Conversion no longer brings back series it dropped.** A demoted `_ND`
  fieldmap pair, a fieldmap-named PhysioLog and a MoCo series each used to
  come back as an extra fieldmap group.
- **The phase half of a complex BOLD export is not converted as another
  run.** It is listed as dropped, with the reason.
- **Several conversion mappings are right in more sessions:**
  - each SBRef pairs with its own run when runs share a name, whichever
    side of its run the scanner numbered it;
  - `t2_flair_*` is written as FLAIR, not T2w;
  - a multi-word fieldmap name matches its task;
  - a re-shot named fieldmap binds by time;
  - an empty corrected series degrades to its populated `_ND` twin;
  - an aborted GRE magnitude no longer takes the next pair's phase.
- **Ingestion and the DICOM sorter handle more real folders.** A link
  whose source has moved is reported as a collision. Read-only (0555)
  sources copy and are marked. An empty SeriesNumber sorts as `Series_00`.
  Moving files no longer deletes the emptied input folder and its parents.
- **participants.tsv:** ages given in days, weeks or months are converted
  to years, and overwrite mode overwrites instead of repeating rows.
- **Physio QA:** a `recording-trigger` file that carries triggers reads
  usable. A row's reason matches its verdict. A truncated or corrupt
  `.tsv.gz` reads unreadable instead of stopping the sweep.
- **Reloading a GRE config duckbrain wrote** no longer warns that its echo
  split cannot be represented.
- **Two people opening one project by different paths see each other's
  jobs.** `/projects/...` and `/gpfs/projects/...` (or a trailing slash)
  used to give the project two identities, so the board hid a labmate's
  jobs and the same unit could be launched twice.
- **fMRIPrep and MRIQC launches:** `--session-id=...` written with `=` is
  refused like the spaced form. A sessionless unit gets its own work dir.
  The derivatives directory is not bound twice when it is also the output.
  MRIQC gets `--omp-nthreads`. A dry run writes no filter file.
- **FreeSurfer recon import:** the job and the launcher read the build stamp
  the same way, so `v8.2.0` is accepted and `8.2.0beta` is not, by both. A
  recon with no version pin and no stamp no longer grades complete.
- **QSIPrep `output_resolution`** must be a finite number of millimetres
  above zero. `true`, `0`, negatives, `nan` and `inf` are refused at launch
  rather than failing in the job. A launch override of `0` is no longer
  replaced by the config value.
- **Consistency checks work per session.** NORDIC-vs-fMRIPrep staleness,
  container drift and mixed-version checks compare each (subject, session)
  rather than each subject. Mixed versions are now reported for MRIQC and
  QSIPrep as well as fMRIPrep. A fieldmap bound by standard `IntendedFor`
  is not reported as unused, unless another fieldmap in the session
  declares a `B0FieldIdentifier` (fMRIPrep then ignores `IntendedFor`).
- **The board:** NORDIC and MRIQC read n/a for a converted unit with
  nothing for them to process, and an n/a NORDIC no longer holds back that
  unit's fMRIPrep. A crashed conversion's leftover scratch dir is now found
  where dcm2bids writes it, and only for its own unit. One unreadable DICOM
  link or a malformed dcm2bids config no longer stops the whole survey. An
  anat-only unit is not reported as missing every requested output space.
- **The submissions log:** an empty log file gets its header, so its first
  row is kept, and one undecodable byte no longer stops the log being read
  or written.
- **BIDS validation:** a validator run that printed no report is shown as
  not run, never as clean. A report surrounded by text containing braces is
  still read.
- **`extra_flags`** for fMRIPrep and QSIPrep must be one line. A line break
  used to cut the job's command short. An unclosed quote is reported as a
  launch error.
- **Container provenance:** a failed `apptainer inspect` is retried later
  instead of being remembered for the life of the GUI.
- **`CodeURL`** is left empty for a git remote that is a local path,
  instead of an invented `github.com` address.
- **Conversion plan:** a plan mixing an unbound fieldmap group with named
  ones no longer crashes the preview. Fieldmap halves acquired along
  different axes are flagged. Hand-edited configs using a `SeriesNumber`
  glob or `{"any": [...]}`, a list `custom_entities`, or list-valued
  `B0Field*` keys load instead of crashing, and the table says what it
  cannot show.
- **Auto-assign:** a top-up's new sessions skip numbers the subject
  already holds in sourcedata. A new folder for a subject ingested without
  sessions is held with a note instead of making an invalid mixed layout,
  and a subject that already has sessions keeps getting them.
- **Fieldmap detection:** a non-numeric ReproIn `run-` (such as `run-01a`)
  no longer stops detection for the session. An unnamed pair and a group
  named like its key no longer overwrite each other. A gradient-echo key
  suffixed twice no longer writes an illegal `acq-` value.
- **The phase-encoding probe** follows DICOMs that are themselves links (a
  DataLad dataset), skips dotfiles such as `.DS_Store`, and maps back
  `_ph`, `_real` and `_imaginary` sidecars.
- **Run numbers:** a counted run no longer takes a number an explicit
  `run-` token uses. Rule tasks that write the same label share one count.
  Under `nd_duplicates = "both"` the two reconstructions of a run share its
  number.
- **participants.tsv:** a missing sex or age is written as `n/a`, not as an
  empty cell.
- **Conversion provenance** is found when dcm2bids configs live in
  `dcm2bids_config_dir`, and an unset `sourcedata_dir` is never read as the
  working directory.
- **DICOM headers** with a malformed `ImagePositionPatient` or
  `RFEchoTrainLength` no longer stop the series listing.
- **Bulk conversion** counts a session converted to uncompressed `.nii` as
  already converted.
- **Physio QA:** `n/a` dropouts no longer shorten a trigger channel's
  measured onset period.
- **QC decisions:** an empty review domain is refused. One already on disk
  is no longer read as the run's verdict.
- **QC evidence:** with no MRIQC, T1w and T2w are listed from fMRIPrep's
  anatomical figures. QSIPrep figures are found in a subject-level tree.
  Figures in two template spaces are labelled apart.
- **QC report:** a run with all-`n/a` framewise displacement shows no motion
  rather than an empty "complete" chart. An empty session no longer writes
  `ses-` into a run key, and a cohort position is never negative.
- **DWI QC:** a session with unknown phase-encoding directions no longer
  crashes outlier flagging. The exported report credits QSIPrep with its
  columns and states the rules it flagged by.
- **Report embed:** single-quoted references are served. JavaScript strings
  are left alone, `HTTPS://` counts as remote, and queries and fragments
  are kept.
- **Catalog:**
  - A DOI-only `SourceDatasets` entry is no longer recorded as the dataset
    being its own source.
  - Two datasets can no longer write the same parquet file.
  - `auto-stub` decisions count as automated, and an empty decision file
    is no row.
  - `python -m duckbrain.catalog qc` runs on a dataset with no
    `inventory/` yet.
  - Top-level links at the raw root are listed, and `sub-`/`ses-` match
    only whole entities.
- **QC pages:** with no MRIQC, the Overview lists the runs read from
  fMRIPrep's figures. A small diffusion batch's NDC flags keep their
  column.
- **Conversion page:**
  - A broken `dicom/` link is reported instead of crashing.
  - A cleared task cell stops the page with a message instead of writing
    `task-None`.
  - A config that cannot be saved says how to fix it.
  - A dcm2niix timeout is no longer remembered until the server restarts.
- **Ingestion page:** a cleared subject cell is treated as empty, and an
  invalid label is no longer reported as a collision.
- **Project Status:** bulk-run headroom counts your own jobs, not your
  labmates'.
- **Project Status and Preprocessing:** a bad memory setting, a
  non-numeric QSIPrep resolution or an uncreatable log directory is now a
  message, not a crash.
- **Project Setup:**
  - Containers named `name_version.sif` are found.
  - A project override is reported even when the shared setting is unset.
- **OnDemand launch:** the duckbrain and project directories typed into
  the form are no longer run through `eval`. Spaces and quotes survive,
  and a `$(...)` is not executed. `~`, `$USER`, `$HOME` and the legacy
  `%{ENV:USER}` still expand.
- **Job scripts:** the `recon-all` path and the QSIPrep patch binds are
  quoted. Each submission is staged under its own name, so two
  submissions of one unit can no longer swap scripts, and no `.sbatch`
  is left in `/tmp`.
- **Several browser tabs:** switching project in one tab no longer
  switches the project other tabs load.
- **Saving:** a save into a read-only project (Setup, Project,
  Conversion defaults, the dcm2bids config) says why instead of crashing.
  Convert stops rather than submitting from a config it could not write.
- **QC sign-off** works without a passwd entry for your uid, recording
  `uid-<n>`.
- **Outcome checks:**
  - The SDC check reads the input its fMRIPrep tree records, and handles
    uncompressed `.nii` trees.
  - The NORDIC check compares against a `.nii` raw input, and treats
    identical NaN voxels as identical.
  - `checks.json` is written atomically.
- **Expectations:** a 0-byte image is not counted. `[""]` fieldmap
  identifiers no longer merge groups, and a bare `sub-` is not a
  participant.
- **QC outliers:** an infinite IQM no longer widens (or disables) its
  column's fence. A non-object MRIQC JSON is skipped.
- **Catalog:** a tier that fails releases its lock on the database, and
  only a leading `ses-`/`sub-` is stripped.
- **DICOM and ingestion:**
  - An `ND_` prefix finds its corrected twin.
  - A `_bold_SBRef` reference gets its BOLD's task.
  - Same-day sessions are numbered by scan time.
  - Labels must be ASCII.
  - An unreadable series folder is reported, not a crash.
- **Conversion plan:** an SBRef whose entities are in another order is not
  an orphan, and the "uncorrected" note names `B0FieldSource`.
- **Bug report:** credentials inside arrays of tables are redacted, and a
  log that vanishes mid-listing is skipped.
- **Update check:** only a `github.com` origin is checked, and an HTTP
  protocol error no longer blanks the page.

- **Saving settings no longer deletes the comments in a config file.**
  Every GUI save (Setup, task and fieldmap mappings, expectations, series
  types) re-wrote `code/duckbrain.toml` from scratch, so any comment explaining
  why a value was chosen disappeared on the next save. The writer now
  updates the existing file in place with `tomlkit` instead of `tomli-w`.
  Changed values are replaced, removed keys go, comments stay, and a save
  that changes nothing leaves the file byte for byte as it was.
- **Files a project member creates stay writable by the rest of the
  project.** Every sbatch template now runs `umask 0002` as its first
  command, and so do both GUI launchers (`scripts/launch.sh` and the
  OnDemand script). Slurm creates a job's log with the submitting process's
  umask, so the launchers need it too. Before this, anyone whose login umask
  was the common `022` wrote derivatives, logs, QC decisions and project
  config that the rest of their PIRG could read but not change. That matters
  as soon as a second person opens a shared project.
- **The motion summary names the confounds files it could not read.**
  `qc.summarize_motion` used to drop a confounds TSV that failed to parse
  without a word, so its run looked absent rather than broken. It now lists
  each one in `attrs["unreadable"]` with its error and raises a
  `RuntimeWarning`, and the QC page shows a warning banner. Files without a
  `framewise_displacement` column (older fMRIPrep) are still skipped
  silently: they were read and have nothing to summarise.
- **QSIPrep no longer grades COMPLETE when a merge dropped runs.** A merged
  output used to cover every input its name was coarser than. Now it must also
  hold their volumes, counted from the `.bval` sidecars, halved under
  `--distortion-group-merge average`. Without that check, the four-PE
  sessions whose LR/RL group QSIPrep 26.0.0 dropped graded COMPLETE at half
  their volumes. Now they grade PARTIAL, and `run_progress` says `0/4`. Where
  a sidecar is missing, grading falls back to names as before.

## [0.8.2] — 2026-10-15

### Added

- **Diffusion on the QC pages, reviewed per session.** `dwi` is a fourth
  modality on the Overview and Inspect pages. Each row is a session, built by
  `core/qc_dwi.py` from QSIPrep's session QC table and MRIQC's runs (worst run,
  worst shell), and its verdict is filed under `sub-XX_ses-YY_dwi`. All 14
  session measures have guidance entries placed in the four review domains.
  Outliers are judged only against sessions acquired with the same
  phase-encoding directions. Below the `min_runs_for_flags` floor the IQR
  fence stands down as it does everywhere, but the neighbouring-DWI
  correlation keeps its two small-batch rules (DSI Studio's MAD fence and the
  within-participant drop).
- **QSIPrep's figures as evidence.** `EvidenceFigure` gains a `source`
  (`fmriprep` | `qsiprep`) and a `session` scope. Diffusion is reviewed from
  QSIPrep's session-level `figures/` only: carpet plot, distortion correction,
  coregistration, brain mask, normalization, sampling scheme, denoising and
  bias correction. Figures written per run or per distortion group are all
  offered, labelled by `dir-`. A figure set over 20 MB (a four-direction
  session's denoising figures, ~27 MB) starts closed even where the page opens
  the others.
- **The tools' own reports for a diffusion session.** Every MRIQC run report
  of the session, one per direction, and QSIPrep's session report (either of
  its two shapes). Previously the one-report-per-key map would have kept
  whichever direction it read last.
- **`ReviewDomain.modality_caveats`.** A modality can replace or withdraw a
  domain's caveat. The `tpm_overlap_*` caveat on alignment is not true of
  diffusion.

### Fixed

- **Diffusion QC's `snr_dwi_min` no longer includes the b0.** MRIQC 24.x
  numbers its corpus-callosum SNR one shell off: `snr_cc_shell1_*` is the b0
  a second time, and the highest diffusion shell is never reported. The
  diffusion-weighted minimum now reads shell 2 and up.

- **Diffusion QC no longer reads MRIQC's `ndc`.** MRIQC 24.x computes its
  neighbouring-DWI correlation on the wrong axis: it masks the series to a
  voxels-by-volumes array and then indexes it with volume numbers, so the value
  correlates a few voxels at the edge of the brain mask. It can mark a good run
  as collapsed, and the session table's `ndc_min` passed that straight into the
  outlier flags. NDC now comes from QSIPrep's `raw_neighbor_corr` and
  `t1_neighbor_corr` only.

- **The catalog no longer fabricates or hides `SourceDatasets` provenance.**
  These change what a rebuilt catalog contains; nothing duckbrain writes into a
  dataset changes. The catalog does not record duckbrain's own version (the
  sweep report records `bids2table_version` and `duckdb_version`), so a rebuild
  will not show which engine produced it.
  - `datasets.sources` holds a source's URL as written when it does not resolve
    to an existing directory under the root. It used to hold a path invented by
    resolving the URL against the dataset's own folder, so a root-relative
    `derivatives/x` became `derivatives/y/derivatives/x`.
  - Such sources are listed under `unresolved_sources` in the sweep report
    (`catalog_sweep_report.json` and `sweep_meta`), printed as a warning, and
    counted in the run summary. No table schema changed.
  - A valid BIDS URI, `bids:<name>:<path>`, resolves through `DatasetLinks`; an
    empty `<name>` means the dataset itself. A malformed `bids:` string is
    reported as unresolved.
  - A `dataset_description.json` that is valid JSON of the wrong shape (for
    example `GeneratedBy` as an object) is a per-dataset provenance error. It
    used to abort the whole sweep.
  - An exclude entry with a trailing slash (`derivatives/x/`) excludes that
    dataset. It used to exclude only its children.

- **The drafted expectations on the Project page are readable.** The draft
  was shown with Python syntax colours, which drew its quoted names in a pale
  green too faint to read against the code background (2.88:1, under the
  4.5:1 that WCAG AA asks for). It is plain text now.
- **The folder browser's top crumb says what it is.** It was a bare "/",
  which a screen reader reads as "slash" or skips. It now reads "/ (root)".

## [0.8.1] — 2026-10-08

### Added

- **Report a problem.** A button at the top of every page builds one text
  file for a bug report: what you say happened, duckbrain's version, the last
  error it showed you, your recent jobs, the end of the newest log files, and
  the project's settings (any credential-shaped setting is replaced by
  `<redacted>`). It shows the whole text before you download it, and sends
  nothing: the file holds paths and log text from your project, so you read
  it and send it yourself.

### Changed

- **duckbrain has an icon, in the browser tab and on the OnDemand tile.** A
  white brain on the theme's red replaces the 🧠 tab icon. Streamlit drew that
  emoji as text, so on a compute node's browser, which has no emoji font, the
  tab showed an empty box. The new icon is drawn as shapes and needs no font.
  OnDemand's Interactive Apps list showed a generic tile icon, and now shows
  the same mark.
- **The GUI's symbols render on every browser.** Status cells, page links,
  buttons and expanders used about 40 emoji. On a browser with no emoji font,
  such as an OnDemand Interactive Desktop on a compute node, every one of them
  was an empty box. They are now Material Symbols, which Streamlit serves
  itself, so they need no font on the machine and no internet. Each status has
  its own shape (a check for complete, a half-filled circle for partial, a
  spinner for running, a clock for queued, an alert for failed, an empty circle
  for missing), so colour is not the only cue. Table cells can't hold those
  icons. There, fieldmap groups show as `● <group>`, the same dot as the badge
  above the table, and the Ingestion "Imported" column uses ✓ and ?.

## [0.8.0] — 2026-10-08

### Security

- **The GUI answers only the person who started it.** It acts as that
  person, on their files and their Slurm account, and the "Custom fMRIPrep
  flags" field reaches the job script as shell. Before this change, any
  Talapas user who could reach the node and port could drive it. Under
  OnDemand that was any signed-in user, through the `/node/` proxy. Under
  `launch.sh` it was anyone on the cluster network, since it bound `0.0.0.0`.
  Both launchers now serve `gui/serve.py`, which puts the app behind a
  per-session token (`gui/access.py`). OnDemand's **Connect** button carries
  the token, and `launch.sh` prints a link carrying it. The first request
  trades it for an HttpOnly, `SameSite=Strict` cookie, so reloads, new tabs
  and page moves need nothing more. Every route is gated, including the
  websocket, uploads and media, and nobody types a password. `launch.sh` also
  binds `127.0.0.1` now, and prints a two-hop tunnel
  (`ssh -L PORT:localhost:PORT -J you@login you@node`). Requires
  `streamlit>=1.57`.

### Added

- **MRIQC and fMRIPrep reports open full-window in their own tab.** Inspect
  gains "Open … in a new tab" beside each report. The figures stream from
  disk as the browser asks for them, so a 50 MB fMRIPrep report no longer has
  to be read into the server's memory first. The route sits behind the same
  access gate as the rest of the GUI, and serves only report folders Inspect
  has linked to. Available when started by OnDemand or `launch.sh`.
- **The QC pages stop flagging outliers below 10 runs of a modality, and say
  so.** The IQR fence is computed within the project, and its quartiles over a
  handful of runs move with every run added, so a small project (one subject
  scanned once) got flags that were noise. Below the floor, every measure is
  still shown, no run is flagged, and a notice explains why. New setting
  `[qc] min_runs_for_flags` (default 10), overridable per project.

### Changed

- **Text and buttons meet WCAG AA contrast in the light theme.** Streamlit's
  default captions (3.69:1), inline code in captions (2.36:1) and primary
  buttons (3.3:1) fell short of 4.5:1 on every page. A `.streamlit/config.toml`
  beside `app.py` sets the light theme's text, code and primary colours (now
  4.67:1, 4.94:1 and 5.62:1). Inline code is near-black: inside a caption
  Streamlit fades it to 60 %, and no visibly green colour passes after that.
  Gray badge text (3.44:1) is darkened to 5.59:1 as well. Both launchers pick it
  up without new flags. Dark mode is unchanged.
- **QC Inspect's "N flagged" is neutral gray, not a green up-arrow**, which read
  as good news for a count of outliers.
- **No "Deploy" button.** The toolbar runs in `viewer` mode. Deploy led to
  Streamlit Community Cloud. The menu's Rerun and Clear cache go with it; Status
  keeps its own Refresh.
- **Pages have readable URLs**: `/preprocessing`, `/guide`, `/ingestion`,
  `/conversion`, `/project`, `/qc-overview`, `/qc-inspect`, and `/status` or
  `/setup`. Project and Inspect were `/a_Project` and `/a_QC_Inspect`. The
  landing page (Status with a project open, Setup without) is served only at
  `/`: Streamlit gives the default page no path of its own.
- **Status names the tools the way they spell themselves**: fMRIPrep, MRIQC,
  NORDIC, FreeSurfer, QSIPrep, not "Fmriprep" and "Mriqc".
- **Page sections are h2, not h3**, so heading navigation in a screen reader no
  longer skips a level under each page title.
- **Setup's NORDIC and FreeSurfer switches explain themselves in one plain
  sentence each**, saying what the switch does and when to leave it off. The
  maintainer's detail moved into each switch's help.
- **Ingestion's Auto-assign numbers subjects sub-01, sub-02, … in scan order**
  instead of copying each folder's number (`psy607_000` → `000`). Folders
  already in sourcedata keep the subject and session they were ingested as,
  and new subjects take the next free numbers, so a top-up ingest never
  reuses a label. A lone folder with under half the series of the fullest
  one is left blank as a possible pilot or phantom, with a note saying so.
  The Auto-assign message now stays put while you edit the table.
- **Preprocessing marks the NORDIC and QSIPrep tabs "(n/a)" when the project
  doesn't need them**: NORDIC without `use_nordic`, QSIPrep with no `dwi/`
  data anywhere. Each tab says why at the top, matching Status. The controls
  stay, since NORDIC can still be run deliberately.
- **Inspect's "Position in cohort" bars are grey, not red.** A red bar filled
  by rank made the best tSNR look like the worst. The bar now shows only
  where the run sits, and the "Better" column says which way is good.
- **The embedded MRIQC report no longer offers its own "Rating widget".** It
  recorded nothing in duckbrain, where verdicts are saved only by
  Keep/Exclude/Investigate, so a rating there looked like a review that never
  happened. It is hidden in the embed; the report on disk is unchanged.
- **The folder browser shows which folders are yours.** In a listing that
  mixes access, such as `/projects` with every PIRG on the cluster, folders
  in your groups come first, marked "your group", and folders you can't open
  are hidden behind "Show N folders you can't open". A filter still finds
  them, greyed out and marked "no access", so typing a PIRG you aren't in
  explains itself. Listings with nothing closed, like your home or a project,
  look as before. The breadcrumb's root "/" is now a 24 px target (WCAG 2.5.8).
- **fMRIPrep's default output spaces add `T1w` and `fsnative`.** A project
  that doesn't set `[fmriprep] output_spaces` now gets five spaces:
  `MNI152NLin2009cAsym:res-2`, `fsaverage6`, `func`, `T1w` and `fsnative`.
  `T1w` is one subject-native volume grid at BOLD resolution (`func` is each
  run's own scanner grid, so it can't be pooled), and `fsnative` is the
  subject's own surface. A project that sets the key keeps its own list.

### Fixed

- **Inspect no longer tells you to run MRIQC when it already has.** "The
  measures need MRIQC" printed under every run's measure table, even with
  MRIQC complete. It now shows only when the run has no MRIQC measures.
- **Clicking a run's name in the QC Overview opens it.** Only the checkbox at
  the far left of the Runs table used to respond; a click on the name just
  outlined the cell. Any cell in the row now opens the run on Inspect.
- **Below the flagging floor, the QC pages stop offering flag controls.** With
  fewer runs than `[qc] min_runs_for_flags`, the IQR-multiplier slider is
  disabled, the Distributions caption no longer describes an outlier fence,
  and Inspect drops its always-empty Flagged column.
- **A finished project's Status page points at QC.** When every stage is
  complete, the board says "Next: review each run's quality in QC" with a
  link, and QC joins the "Open the full pages" list.
- **Every page that can't run yet says why in plain words, with a link to
  the page that fixes it.** With no project open, all seven working pages now
  say "No project is open yet" and link to Project Setup. Ingestion no longer
  names config keys (`dcm_source.dir`): it asks for the DICOM source directory
  in Setup. On a project that started from existing BIDS data, it says there
  is nothing to import. Conversion no longer says "ingest data first" when no
  project is open.
- **Outcome checks say what they checked.** A clean result used to read only
  "Nothing flagged", the same as having nothing to check. Each check now
  reports its count (e.g. "6 finished fMRIPrep run(s) with a fieldmap checked,
  none flagged"), and the explanation is in plain words. Snapshots written
  before this show no counts until re-run.
- **fMRIPrep runs on a multi-session subject again under 25.2.** fMRIPrep 25.2
  tracks sessions by default: a job reads every session of the subject at once,
  so duckbrain's one-session filter contradicted it and the run died at workflow
  build with `Conflicting entities for "session" found`. Tracking would also have
  renamed the FreeSurfer subject (`sub-01_ses-1-2`) away from the subject-level
  recon. duckbrain now passes `--no-track-sessions` on every fMRIPrep launch
  whose pin is 25.2 or later (once, if a project's `extra_flags` already carries
  it), and refuses `extra_flags` that set `--track-sessions`, `sessionwise`
  anatomy or `--session-label`, which would hand fMRIPrep a session list of its
  own.
- **Setup opens a project named at launch.** A project directory given on the
  OnDemand form (or in `DUCKBRAIN_PROJECT_DIR`) was open to the project bar and
  to Status, but Setup said "Open or create a project above" and hid its
  settings until the user opened it again. Setup now opens it the way the button
  does, and reports a root it cannot write instead of half-opening it.
- **A deep link no longer lands on a bare page with Streamlit's own sidebar.**
  If a freshly started server's first request was a page URL (a tab left open
  across a session restart), Streamlit auto-registered `gui/pages/` and served
  the page without the app around it: no top bar, no project bar, and a sidebar
  of raw filenames. The page scripts now live in `gui/views/`, which Streamlit
  does not scan.
- **Opening a project no longer creates `sourcedata/` (or `derivatives/`) in its
  root when `[paths]` places that directory elsewhere.** A study that keeps raw
  data in a sibling tree, outside the BIDS root it shares, got an empty
  `sourcedata/` planted in that root on every Open. The configured location is
  not created at Open either; ingestion creates it on first import. A new
  project, with no such setting, is scaffolded exactly as before.
- **A T1w stored twice, under two `rec-` labels, no longer reaches recon-all as
  two scans.** A `rec-robustfov` crop beside its uncropped original was handed
  to the `freesurfer` stage's recon-all as two `-i` inputs, which stopped within
  seconds with "inputs have mismatched dimensions!". fMRIPrep and QSIPrep would
  have averaged the scan with its own crop without saying so. New project setting
  `[anat] t1w_rec = "<label>"`: the `freesurfer` stage reads only that T1w, and
  fMRIPrep's and QSIPrep's BIDS filters restrict their T1w to the same label.
  With no label set, all three refuse at launch a unit holding one scan under two
  labels, and the message names the setting. (A session-scoped QSIPrep unit
  judges only its own session's T1ws: it builds that session's anatomical from
  them alone.) A label that matches none of a unit's T1ws is refused too, rather
  than falling back to all of them.
- **QSIPrep sessions with opposing-PE pairs on two axes keep all four runs and
  merge.** QSIPrep 26.0.0 gives both eddy groups of an AP/PA + LR/RL session the
  same name and silently drops one (the run exits 0 with half the volumes); and
  once both survive, `--distortion-group-merge concat` cannot complete: each group
  reaches the merge split into 3D volumes (`DimensionError` in `MergeDWIs`),
  skips its final B1 bias correction, and the merge never writes the b=0
  reference or raw series its own later steps need. `[qsiprep] patch_grouping =
  true` now bind-mounts six patched files over the image's: `grouping.py`
  (distinct group names) and a backport of upstream's repair of the merge
  (commit 1a9efb6, #1092, and main's rule that a single-group session is not
  merged) — each group is concatenated and bias-corrected before the merge, as an
  unmerged session is. Use it with `extra_flags = "--distortion-group-merge
  concat"`; `patches/qsiprep/README.md` has the account and the check that
  retires each.
- **Every fMRIPrep tree on the Status board is graded against the input it
  records, not the project toggle.** `use_nordic` picked the grading input for
  *every* `fmriprep*` column at once, so with the toggle on a raw-built variant
  was graded against the NORDIC tree (and could read COMPLETE while short of
  raw runs), and with it off a NORDIC-built variant was pinned at PARTIAL for
  raw runs NORDIC never produced. Each tree's own `DatasetLinks.raw` now decides,
  the same field the launch guard trusts; a tree that records no input falls
  back to the toggle as before. The count on a variant cell follows the same
  rule, so status and number cannot disagree. (TODO `#5b` item 2.)
- **fMRIPrep refuses to overwrite a tree built from the other input.** fMRIPrep
  has one output directory, `derivatives/fmriprep`, whether `use_nordic` is on
  or off; the toggle only changes what it reads. Flipping it on a project whose
  tree was preprocessed from raw data therefore never produced a second arm —
  it wrote NORDIC-derived outputs into the raw one, and rewrote the tree's
  `dataset_description.json` so its recorded provenance flipped for every
  subject, re-run or not. Nothing in the GUI said so. Launch and export now
  read the tree's own `DatasetLinks.raw` and refuse when it disagrees with the
  toggle, naming the tree, both inputs, and the two ways out: set `use_nordic`
  to match, or move the tree aside (`fmriprep_raw`, say — the Status board
  already reports every `fmriprep_*` tree beside the canonical one) and launch
  into an empty directory. A tree that records no input is not refused, since
  it cannot be judged. (TODO `#5b` item 1.)
- **The phase-encoding check runs on symlink-ingested sessions.** Ingestion's
  default (and recommended) method links `sub-XX/dicom` to the DICOM export.
  The preflight probe staged each series through that link, but the container
  saw only the resolved export, so every staged file dangled. Preflight then
  said "Phase encoding was not checked" on every such session, which turned
  off the check that catches swapped AP/PA fieldmaps. The probe now stages the
  resolved files.
- **Setup's first screen no longer starts on `/projects`.** The project picker
  used to pre-select `/projects`, mark it "Selected", and put it beside the
  only primary button, which then failed with advice to ask the folder's
  owner. The picker now starts empty with Open disabled, and the browser opens
  at `/projects`. An unwritable folder that isn't a dataset says to choose a
  folder of your own. Open / Create confirms with a toast, so the project bar
  no longer says "No project open" beside the success message. "Saved to"
  captions read "Saves to", and the recent-project "✕" is a "Forget" button a
  screen reader can name.
- **Status counts queued jobs apart from running ones.** A single queued unit
  read "1 running · 1 missing": queued was shown as running, and the unit was
  counted twice.
- **QC guidance no longer explains diffusion runs with BOLD rules.** MRIQC
  writes `fd_mean`, `fd_num` and `fd_perc` for diffusion too, but there they
  reflect registration across b-value shells, not head motion. The BOLD
  advice (a 0.25 mm exclusion threshold, censoring) was attached to them, and
  so were measures MRIQC never writes for diffusion. Each QC domain now says
  plainly that it doesn't apply to `dwi`.

## [0.7.0] — 2026-08-27

### Added

- **Diffusion preprocessing — a QSIPrep stage.** A new `qsiprep` stage runs
  QSIPrep 26.0.0 per `(subject, session)` on a unit's `dwi/` data, with its own
  Preprocessing tab, its own column on the Status board, and the same launch,
  log-tail, cancel and re-run controls every other stage has. It is orthogonal
  to the BOLD pipeline — it depends only on conversion, shares nothing with
  fMRIPrep (QSIPrep has no anat-reuse flag, and its AC-PC/LPS+ anatomical is
  not fMRIPrep's to reuse anyway), and a session **without** diffusion reads
  *n/a* rather than being billed forever for work it will never have.

  Three things it refuses rather than guesses, because each one silently
  degrades a run otherwise. `--output-resolution` — the isotropic voxel size
  everything is resampled to, in a single interpolation — has **no default**:
  set `[qsiprep] output_resolution` in the project's `code/duckbrain.toml` or
  the submission is refused, because a wrong value produces data that looks
  entirely usable and is wrongly sampled. `--subject-anatomical-reference` is
  forced to `sessionwise` for a session-scoped unit; pinning anything else is
  refused, since every other value writes one anatomical reference and one
  report at the *subject* level, where the second session launched overwrites
  the first's with nothing said. And a unit with no diffusion refuses to
  launch instead of spending a walltime slot to discover the same thing.

  Completion is graded against the unit's own DWI runs **allowing for QSIPrep's
  merging**: it concatenates scans sharing a warped space before head-motion
  correction, so several inputs become one output, and a grader demanding one
  output per input would have read a completely successful run as *partial*
  forever and invited a re-run that changed nothing. The honest cost, worth
  knowing: a run genuinely dropped inside a merged group cannot be detected from
  filenames — that is what a project's `[expected]` section is for.

  You need the container: `qsiprep-26.0.0.sif` in your containers directory
  (`apptainer pull docker://pennlinc/qsiprep:26.0.0`), plus the FreeSurfer
  licence QSIPrep uses for SynthStrip/SynthSeg. **eddy is hours per subject**,
  and the shipped SLURM defaults (48 h, 48 G, 8 CPUs, long partition) are the
  shape of the fMRIPrep allocation rather than measured numbers — raise them if
  a job is killed rather than assuming they were chosen for this tool.

- **External FreeSurfer recon stage feeding fMRIPrep** (`docs/pipeline-extras.md`
  §9; asked for by LCNI). Set `[freesurfer] use_external = true` in a project's
  `code/duckbrain.toml` and the new `freesurfer` stage runs the pinned system
  FreeSurfer's `recon-all` (default pin 8.2.0) once per **subject** — all
  sessions' T1w together, plus a T2w for pial refinement when one exists —
  stages the recon privately, and imports only a *completed* recon into
  `<derivatives>/fmriprep/sourcedata/freesurfer/`, the path fMRIPrep reads with
  no flag. fMRIPrep then gains `--fs-no-resume` and **refuses to submit** until
  the subject's recon is complete *and* build-stamped with the pinned version —
  without both, fMRIPrep quietly builds or resumes a recon with its own bundled
  FreeSurfer 7 and nothing says so. A pre-existing recon at the import path from
  a different FreeSurfer is likewise refused with the fix stated, never graded
  complete, silently imported, or deleted. The Status board gains the column and
  the per-subject run control automatically; dependency resolution now returns
  every producer a stage waits for (`pipeline.effective_dependencies`), so an
  external-recon project gates fMRIPrep on both its input tree and the recon.

- **A project can adopt an existing BIDS dataset — no DICOM conversion.**
  Point Project Setup's project directory at a BIDS root converted elsewhere
  (heudiconv output, an OpenNeuro download) and turn on **"This project uses
  an existing BIDS dataset (no DICOM conversion)"**: the Status board marks
  ingestion *n/a* instead of billing you forever for DICOMs that don't exist
  (so the "only unfinished" filter and the all-complete state finally work
  for such projects), `participants.tsv` is rostered from the tree's own
  `sub-*` directories with demographics at `n/a` rather than invented, Setup
  stops asking for a DICOM source or a dcm2bids container, and fMRIPrep /
  MRIQC / NORDIC run as usual. Uncompressed NIfTI (`.nii`) datasets are now
  seen everywhere compressed ones are — previously a bare-`.nii` tree graded
  as unconverted and every downstream stage stayed locked. See
  `docs/external-bids.md` for the workflow and its caveats.

- **The QC Overview now renders the IQR strip plots live under the run
  table** — the same per-measure distribution charts the exported dashboard
  carries, without exporting anything: one box per subject with every run as
  a point, flagged runs marked ✗. Clicking a point opens that run on the
  Inspect page, exactly as clicking its table row does. The exported report's
  charts are the same figure and gain clickable-point metadata but otherwise
  look as before (points now sit at deterministic jitter positions rather
  than the browser's random ones).

- **The Data Ingestion table now shows which source sessions are already
  imported.** An "Imported" column joins each discovered DICOM folder against
  what sourcedata holds, using the provenance ingestion already leaves behind
  (a symlink's target, or the source marker written into copies): ✅ names the
  sub/ses the folder was ingested into, ❓ flags folders that *may* be
  imported because sourcedata holds copies made before the marker existed, and
  blank means not imported. Imported rows are badged rather than hidden, so a
  source folder that changed after ingest (a re-export, added series) stays
  visible for comparison.

- **The Contract A catalog engine lives here now** (`duckbrain.catalog`,
  migrated from mmmdata's `scripts/catalog_*.py`): `python -m duckbrain.catalog
  rebuild --root <bids_root>` indexes a whole BIDS tree — raw plus every
  derivative — into `<root>/inventory/catalog.duckdb` (bids2table sweep with
  provenance-resolved `datasets` table, declared-expectations tier with the
  four-state `resolution` view, QC-decision ingest, and a supplemental tier
  that makes unindexed files queryable rather than invisible). The engine is
  generic; everything dataset-specific comes from the dataset's
  `expectations/dataset.toml` (`[catalog]` section for indexing scope). Its
  dependencies (bids2table, duckdb, pyarrow) sit behind a new optional extra,
  `duckbrain[catalog]`; the CLI refuses with the install hint rather than
  degrading. The QC ingest imports `core/qc.py`'s reading semantics directly,
  retiring the out-of-repo replication of the two on-disk decision schemas.
  Verified against the live mmmdata catalog: identical row counts on every
  table and an identical resolution tally (34 datasets, 40,691 files rows,
  full rebuild 36 s).

- **The conversion preflight now checks every planned filename against the
  BIDS schema itself** (via `bidsschematools`, a new dependency the setup
  script's pip step installs). A name no BIDS tool would index — a hand-edited
  `custom_entities` with an illegal value, an unknown entity, a misspelled
  suffix — is reported as an error before anything is submitted, and bulk
  convert refuses the session rather than paying for a SLURM job whose output
  fMRIPrep and MRIQC would silently ignore. Generated configs are unaffected:
  measured across 268 real sessions, duckbrain's own plans produce zero
  findings.

- **Unexpected GUI errors now carry a "Details for a bug report" expander** —
  the full traceback, stamped with the running checkout's `git describe`, so a
  pasted report identifies its version by itself. Expected refusals (a
  `PipelineError`, whose message names its own remedy) stay one line.
  Previously the traceback reached only the Streamlit server's stdout, which a
  browser user cannot see — under OnDemand it is buried in the session's
  `output.log` — so a remote helper got `Error: 'NoneType' …` and nothing more.

### Changed

- **The GUI holds up at ~100 subjects.** Asked for by a prospective user whose
  study is that size, against dogfooding at 5–40. Nothing was architecturally
  wrong — SLURM polling has always been one `squeue` and one `sacct` per render,
  whatever the cohort — but several hot paths re-derived the world each time the
  Status board refreshed. Now: the QC pages cache their motion summary and read
  one column of each confounds file instead of all ~200 (a slider drag was
  re-parsing ~1 GB); a Status board cell computes its popover's contents only
  when you open it, rather than reading every running job's SLURM log and
  walking the derivatives tree on every 30 s refresh; the provenance checks
  reuse the survey the board just took instead of taking four more of their own;
  and MRIQC's flat output layout is listed once per survey rather than once per
  subject-session. **Bulk submission** ("run all" on a column header) now shows
  progress and one result row per unit instead of freezing the page, refuses up
  front when SLURM's submit limit has no room for the batch, and stops — rather
  than producing one identical error per unit — if the queue fills mid-run.
  **The board paginates past 50 units** (bulk still covers every unit, not the
  page), and **auto-refresh is adaptive**: every 30 s while the project has jobs
  in the queue, every 5 minutes when it does not.

- **The GUI's top bar is reorganized around a BIDSification group** (decided
  with the 2026-08-18 eyeball pass): **Status · Setup · Preprocessing · Guide
  · BIDSification ▾ · QC ▾**. The new **Project** page (in BIDSification,
  after Ingestion and Conversion) collects the dataset-management cluster
  that used to straddle three pages — `participants.tsv` /
  `dataset_description.json` generation (from Ingestion), the BIDS validation
  panel and the declared-expectations editor (from Status) — so Status is
  purely the cockpit + SLURM view and Setup is purely configuration. The
  warnings a declaration drives still render on Status, next to the board
  they judge. The **"New to Talapas?" page merged into Guide** (one
  orientation page, and the bar's longest label gone); the newcomer guide
  itself stays in the repo at `docs/new-to-talapas.md`. And **the landing
  page is now computed**: a session with a project open lands on Status, a
  project-less one lands on Setup.

- **The Conversion page's `becomes` column shows entities in the order
  dcm2bids will actually write them.** The tool reorders every filename
  against the BIDS entity table at runtime, so a hand-edited
  `run-1_task-x` used to preview as a filename that would never exist; it now
  previews reordered — and two edits that collide only *after* reordering are
  caught as the collision they are instead of silently overwriting each other.

- **The QC dashboard is two pages instead of five** (beta-tester feedback).
  The Overview is now cohort-level only — its runs table gained at-a-glance
  columns (Mean FD, % high motion, tSNR for BOLD; a count of IQR-flagged
  measures everywhere), and clicking a row opens that run on the new
  **Inspect a run** page, which replaces the four per-aspect pages: all
  domains' measures in one table, every evidence figure shown on arrival
  (toggles now hide rather than reveal), the tool's own report, and a
  glossary of every measure at the foot of the page. Sign-off is one
  interface per run — recording a Keep/Exclude/Investigate verdict *is* the
  review; the per-aspect "Reviewed — no concerns / concerns" states are gone
  from the UI, and anything recorded with them remains readable on the
  Inspect page as history.

### Fixed

- **A dcm2niix probe that fails now says so instead of reading as a clean
  session.** The Conversion page's preflight asks dcm2niix about each series to
  check the phase-encoding direction its `dir-` label claims — the one field no
  raw DICOM tag carries. Checking that dcm2niix is *installed* is not the same
  as checking that it *runs*, and it was the only check being made: a dcm2niix
  that exited non-zero returned the same empty result as a session with nothing
  to probe, so the panel said "dcm2niix ran but read none of these series" —
  false, and naming nothing anyone could act on — while a bulk convert lost the
  check for every session without a word. A run that did not complete now
  carries its own reason (the exit code and dcm2niix's last line, a timeout, or
  an exec error): the preflight caption prints it, the green tick stays off, and
  the bulk path warns per session as it already did for a missing dcm2niix.
  Found on a dev box whose `dcm2niix` is a pip console-script shim; nothing is
  known to have been wrong in production, where it is a real binary.

- **The BIDS-metadata buttons no longer destroy what an imported dataset
  brought with it.** Both fixes matter most for a project pointed at a BIDS
  tree duckbrain didn't convert (heudiconv output, an OpenNeuro download):
  "Generate participants.tsv" overwrote an existing `participants.json`
  with duckbrain's two-column sidecar, silently destroying any other column
  definitions (group, handedness, …) — it now writes the sidecar only when
  none exists. And "Generate dataset_description.json" *replaced* the
  `GeneratedBy` list, discarding the real converter's provenance entry in
  favour of a fabricated dcm2bids attribution; entries now merge by `Name`
  (foreign entries survive, duckbrain's refresh in place), and the dcm2bids
  entry is only claimed when duckbrain actually converted — at the conversion
  choke point, or when sourcedata holds the saved per-session conversion
  config that proves it.

- **The NORDIC-staleness warning now compares per subject, not project-wide**
  — its first real firing (2026-08-18) was a NORDIC run for a subject fMRIPrep
  had never touched, and the project-wide newest-vs-newest mtime comparison
  flagged fMRIPrep stale across the whole project, prescribing a re-run of
  five subjects whose inputs never changed. The check now compares each
  subject's own NORDIC bold against its own preprocessed bold, flags only
  subjects where both exist and NORDIC is newer, and names each one in its
  warning. A subject with NORDIC output and no fMRIPrep is not stale — it is
  not run yet, which the pipeline board already shows.

- **The QC pages now load every metric the guidance registry documents** —
  the IQM column list was a hand-written whitelist frozen at six bold columns
  (seven anat) while the registry grew to fifteen (seventeen), so documented
  measures like SNR, non-standardized DVARS, the AFNI quality index and
  outlier ratio, global correlation, ghost-to-signal ratio and estimated
  smoothness rendered as blank cells indistinguishable from a broken loader
  (reported by a beta tester, 2026-08-17). Columns are now derived from the
  registry per modality (`qc.iqm_columns`), so the table a reviewer reads,
  the outlier fence, and the exported report all agree with the taxonomy.
  Consequences: the IQR outlier fence now runs over the full set, so ⚠️ flag
  counts rise, and the exported report's table gains the same columns.

## [0.6.0] — 2026-08-16

### Fixed

- **MRIQC status in longitudinal projects** — the pipeline board required a
  session-scoped T1w IQM json from every session, but a longitudinal study
  acquires its anatomical once, so each fully-QC'd func-only session sat at
  *partial* forever beside a run counter reading 9/9 (reported by a beta tester
  on the mmmduck project, 2026-08-11). The MRIQC expectation is now derived
  from the session's own BIDS images — its BOLDs plus whatever rated anat
  (T1w/T2w) it actually holds, judged per image — and the partial-cell count
  spans those same images, so the colour and the number can no longer disagree.
  Flat-layout globs are session-scoped too: a session MRIQC never touched now
  reads *missing* instead of inheriting *partial* from a sibling session's
  output.

### Added

- **A project-level series skip** (`#13.1`). A new `[series_skip]` section in
  the project config lists the SeriesDescriptions a study acquires and never
  converts — the anat-only curation case, or a protocol's always-discarded
  first fieldmap — instead of unticking `convert` per session. Skipped series
  arrive unticked on the Conversion page (re-ticking wins for that session
  only), bulk convert and the cockpit honour the same list, and skipping one
  half of a fieldmap pair still takes the whole pair. A fourth "save as
  project default" button on the Conversion page writes the section from the
  table: only descriptions with *no* ticked row are promoted — where two runs
  share a description and you kept one, that stays a per-session decision —
  and re-ticking every row of a saved description and saving again removes
  it. The plan's drop note says the skip came from the project config, so a
  study-wide decision doesn't read as this session's edit. A malformed
  section refuses to load rather than quietly converting what the study
  excluded.
- **Outcome checks — what the tools actually did, on demand** (`#16.2`). A new
  "Outcome checks" panel on the Project Status page runs two checks that read
  the tools' own output: fMRIPrep's per-run *susceptibility distortion
  correction* verdict compared against the fieldmap intent in the sidecars it
  was given (the check the fieldmap-intent bug showed was missing — a run can
  grade complete everywhere while its report says correction was `None`), and
  each NORDIC output compared against its raw input, flagging a denoise that
  silently changed nothing. These open reports and image data, so they never
  run on the auto-refreshing board: they run when you press the button, and
  the result is kept in `code/logs/checks.json` together with a fingerprint of
  the inputs it measured — the panel shows *when* it was measured and warns
  when a new run, a fixed sidecar, or deleted files have made it stale, rather
  than presenting an old "clean" as current.

- **Every SLURM launch now writes a request record** —
  `<project>/code/logs/requests/<job_id>.json`, holding the resolved ask
  (fMRIPrep `output_spaces`, `anat_only`, extra flags, the generated BIDS
  filter file, the SLURM allocation, …) alongside the archived sbatch, with a
  `request_path` column in `submissions.tsv` pointing at it. The sbatch made
  those choices *recoverable* by re-parsing bash; the record makes them
  *recorded*, machine-readable, and diffable across runs (keys are sorted so
  two records `diff` cleanly). Existing submission logs gain the column
  automatically. (`#16.1`)
- **A `requested-spaces` check** — the record's first consumer, in the
  cockpit's consistency panel. The pipeline board deliberately grades fMRIPrep
  on acquisitions, not representations, so a run that quietly dropped a
  requested output space (say `fsaverage6`) reads complete everywhere. This
  check compares the recorded `--output-spaces` against the `space-` entities
  actually present in the unit's func output — only for the newest attempt per
  unit, and only once the unit reads complete. It needs no `[expected]`
  section: the request record is duckbrain's own declaration. (`#16.1`)

## [0.5.0] — 2026-08-11

### Added

- **A newcomer guide, `docs/new-to-talapas.md`**, for users new to cluster
  computing, the command line, or GitHub altogether. The rest of the docs and
  GUI assume you know what a compute node is and why jobs charge to a PIRG;
  this guide doesn't — it gives the concepts in plain words, links the
  canonical tutorials (Software Carpentry's shell and git lessons, RACS,
  conda, SLURM, BIDS, fMRIPrep, MRIQC), and ends with the list that matters
  most for a newcomer whose PI is not duckbrain's maintainer: **which setup
  steps encode a lab decision** — PIRG and SLURM account, the shared conda
  environment, the containers directory, tool versions and options, NORDIC —
  and so should be checked with your PI rather than defaulted. It lives in
  the repository rather than the GUI so it is readable on GitHub *during*
  setup — the people who need it most are exactly the people who can't
  launch the GUI yet. (It began as an in-app page and moved the same day.)
  The GUI's **New to Talapas?** page and `QUICKSTART.md`'s opening section
  are signposts to it, so there is one canonical copy instead of twin lists
  held in sync by a test.

### Changed

- **Both GUI launch routes are now documented as real, current paths** rather
  than an unresolved question: an interactive session + `scripts/launch.sh`
  (what current beta testers use — via an SSH tunnel, or with no tunnel at
  all from a browser inside an OnDemand Interactive Desktop) and the personal
  OnDemand sandbox app (what the maintainer uses; still gated on RACS
  enabling app development per account). The long-term RACS-published shared
  app remains the goal and remains open. The documented clone URL is now
  HTTPS, which needs no GitHub account or SSH key.

- **A conda environment, and it is now the documented install path.**
  `./scripts/setup_env.sh` builds it from the new `environment.yml` — Python
  pinned at 3.11, runtime dependencies from conda-forge only, duckbrain and the
  dev tools pip-installed at `pyproject.toml`'s pins — and verifies rather than
  assumes: it fails unless every conda package resolved from conda-forge, no
  runtime package was shadowed by a pip wheel, and every import actually
  resolves from inside the environment. On Talapas the script is the *only*
  safe route: if you ever ran FSL's `fslinstaller`, your `~/.condarc` pins
  FSL's channel with markers `conda env create` cannot override. By default
  the env is built at a shared prefix (`/projects/hulacon/shared/envs/duckbrain`
  — one build serves the PIRG; `--personal` and `--prefix <path>` for
  everything else), and its exact solve is committed as
  `conda/lock-linux-64.txt`. A `.venv` still works and is still honoured.

- **The launchers find the environment themselves.** `setup_env.sh` records
  the env's location in a gitignored `.conda-prefix`; both
  `scripts/launch.sh` and the OnDemand app prefer it over `.venv`, and run
  with `PYTHONNOUSERSITE=1` so stale `pip install --user` packages under
  `~/.local` can never shadow the environment's — the same leak that once put
  a host NumPy inside every container, on the host side this time, and it was
  caught live during the first build of this env. The environment also sets
  that guard itself on `conda activate`.

## [0.4.0] — 2026-08-06

### Added

- **An exit code of 0 is not a success signal for fMRIPrep or MRIQC, and
  duckbrain now says so.** A run on 2026-07-24 raised inside its own
  FreeSurfer-directory setup node, had everything downstream of it pruned,
  produced native-space BOLD and nothing else in 46 minutes — no recon-all, no
  confounds, no standard-space or surface output — then printed "fMRIPrep
  finished successfully!" and exited 0. SLURM reported COMPLETED. It took a week
  to explain.

  The cause is structural, not a one-off: fMRIPrep runs a few nodes on its master
  thread, and a crash there never reaches the workflow's own not-run report, so
  the process really does succeed. Nothing your job script can check will catch
  it. What fMRIPrep *does* do is write a crash file into its own output
  directory, and duckbrain had never read one. It does now — the Project Status
  warnings panel reports any `crash-*.txt` under `derivatives/fmriprep/logs` or
  `derivatives/mriqc/logs`, names the file so you can open it, and says what the
  exit code cannot.

  Crash files from a superseded attempt stay quiet: a dump is reported only when
  it is stamped at or after the most recent run duckbrain launched for that
  stage. Where that is unknowable — no submission log, or a filename duckbrain
  can't date — it reports rather than falls silent, and says which case it is.

- **fMRIPrep is no longer graded complete without its confounds.** A subject
  reads COMPLETE only when every BOLD run has both a preprocessed image *and* a
  `_desc-confounds_timeseries.tsv`. That file is where every motion number in the
  QC dashboard comes from, so a run that wrote preprocessed images and no
  confounds used to read finished on the board while the QC tables showed no
  motion at all and explained nothing. The `n/N` beside a partial cell counts the
  same thing, so the number and the colour cannot disagree.

  One caveat: if you pass `--level minimal` or `--level resampling` through the
  advanced flags box, fMRIPrep legitimately writes no confounds and those units
  will read partial. duckbrain does not record the flags a run was launched with,
  and it will not guess.

- **The conversion preflight now checks phase encoding against the scanner, and
  says when it couldn't.** The `dir-ap`/`dir-pa` label duckbrain writes has
  always come from the `_ap`/`_pa` token in the operator's series name — the raw
  DICOM tag gives an axis with no polarity and is absent entirely on XA30 — so
  it was the one thing in a fieldmap plan taken purely on trust. duckbrain now
  runs dcm2niix header-only before conversion and reports two things a plan
  cannot show on its own: a **pepolar pair whose halves were acquired the same
  way** (an error — such a pair estimates nothing, and fMRIPrep would
  *mis*-correct the runs bound to it rather than skip them), and a **`dir-` label
  that disagrees with what the scanner actually did** (a warning).

  It costs ~0.5 s per session and is cached, because it reads one file per series
  rather than the whole session — 0.15 s warm against the 90 s that reading every
  file would take. It prefers your pinned `dcm2bids` image over a host `dcm2niix`,
  so the preview comes from the same build that will do the conversion, and it
  says so when it falls back.

  **When it can't run, the panel says so instead of looking clean.** A machine
  with no container runtime is a normal state, not an error — but a preflight
  that quietly skips a check and still shows a green tick is exactly the failure
  this project treats as worse than a visible refusal, so the success message is
  replaced rather than annotated. Bulk conversion checks the same things, and
  states once up front when it won't be able to.

- **BIDS validation actually validates.** It has been on by default since
  2026-07-21 and had never been usable: on every project the validator followed
  the `sourcedata/sub-XX/dicom` symlink that ingestion creates and reported every
  DICOM behind it as `NOT_INCLUDED`. On `divatten_beta` — the project the docs
  call known-clean — it indexed **24 647 files / 37 GB** and `NOT_INCLUDED` was
  the *only* error it reported, so any real finding was buried under thousands of
  lines.

  The cause is in the validator, not the dataset. bids-validator 1.14.6 recurses
  into a symlinked directory using the **target** path against an unchanged
  dataset root, so each file's reported path escapes the dataset
  (`./../../gpfs/projects/…/*.dcm`) — and the ignore test runs against *that*,
  which is why the validator's own default ignore list, which already contains
  `/sourcedata`, never fires. **No `.bidsignore` entry could have fixed it**: the
  default is already stronger than anything we could add. The only remedy is the
  `--ignoreSymlinks` flag, and dcm2bids gives no way to pass it, so duckbrain now
  invokes `bids-validator` itself after each conversion. Measured on
  `dwi_eyeball`: 2605 files and 2540 `NOT_INCLUDED` errors before, **66 files and
  zero after, in 0.98 s**; 3.5 s on a project with 147 GB of derivatives.

  Validation still **reports and never blocks** — the validator's exit code does
  not become the job's, which is also what `--bids_validate` did in practice,
  since dcm2bids ran it under a wrapper that never inspected the return code.

- **A "Validate BIDS" panel on Project Status**, so validation is something you
  can re-run rather than only a side effect of converting. It runs nothing until
  you press the button — the cockpit re-renders every 30 s and a subprocess over
  the whole tree cannot live on that path — and reports when it *could not* run
  rather than showing an empty result that reads as clean.

- **duckbrain writes the root files BIDS asks for.** `dataset_description.json`
  is compulsory and was reachable only from a button on the Ingestion page, so a
  project nobody clicked through converted fine and then failed a compulsory-file
  check; a root `README` was never written at all. Both are now ensured at the
  conversion choke point, and both decline an existing file rather than
  overwriting it. New `[project] authors` (a Setup-page field, one name per line)
  fills in BIDS `Authors`, which the validator warns about when absent.

- **Diffusion is converted.** `dwi` was a datatype duckbrain recognised and then
  dropped, with the plan explaining why. It now writes
  `dwi/sub-X[_ses-Y][_acq-Z][_dir-D][_run-N]_dwi.nii.gz`, and a diffusion
  reference (a `_SBRef` series whose volume sibling is diffusion) is written
  beside it as `_sbref` rather than mistaken for half a fieldmap.

  **The `.bval` and `.bvec` come with it, and needed no code.** The open item
  described the cost as "no bval/bvec handling"; that was a misdiagnosis. dcm2bids
  moves every companion dcm2niix produced — its `move` step globs the source
  basename and whitelists `.nii`/`.gz`/`.json`/`.bval`/`.bvec` — so claiming the
  series was the whole of the work. Verified by converting real multi-shell data
  rather than by reading the source.

  `dir-` now covers `LR`/`RL` as well as `AP`/`PA`, because diffusion is routinely
  acquired in four directions. **Fieldmap *pairing* is unchanged** and still
  AP/PA-only: no data on hand holds an LR/RL fieldmap to validate that against, so
  `detect_fieldmaps` now recognises such a direction and says it will not pair it,
  where before it said it could not read it.

  `dwi` also became a value you can declare in the `Type` column. Declaring the
  volume series reclaims its `_SBRef` sibling automatically, so there is no
  separate value for the reference.

  One consequence surfaced only by converting: BIDS defines `.bval`/`.bvec` for
  the `_dwi` suffix, but dcm2niix writes them for a single-volume diffusion
  *reference* as well and dcm2bids moves companions without looking at the
  datatype — so a legal `dwi/…_sbref.nii.gz` arrives with two files the validator
  rejects. `.bidsignore` now covers them, and **every conversion tops that file
  up** rather than only newly created projects, so a project made before this
  release gets the entry the first time it converts.

- **The Conversion page's `Type` column is editable, and a correction can be
  saved for the whole study.** Until now the only way to fix a datatype duckbrain
  read wrong was to hand-edit the dcm2bids JSON. The column is now a dropdown,
  and a `⭑ Save series types as project default` button writes the corrections to
  the project config's new `[series_types]` section, keyed on series description —
  so every other subject, bulk convert and the cockpit classify the same way. A
  declared series shows `project` in `Type from`.

  Two things the naive version gets wrong. **An anatomical names its BIDS
  suffix** (`anat/T1w`, not `anat`): the suffix comes from the series *name*
  vocabulary, which for a study-specific label fires nothing and drops the series
  without a word — so declaring `food_r1` an anatomical would write no file, the
  exact failure the control exists to prevent. A declaration therefore outranks
  the name, where the header's suffix hint deliberately does not. **`fmap` is not
  offered**, because a label alone cannot make it emit: a fieldmap has to be
  *paired*, and the direction is read from the description, so a missed one needs
  a detection rule rather than a declaration.

  The dropdown still lists the classifications duckbrain inferred for the session
  — a select cell cannot render a value outside its options — and picking one of
  those is refused by name rather than accepted and ignored. Dropping a series is
  still the `convert` checkbox: what a series *is* and what to do with it stayed
  two questions.

- **Loading a hand-edited JSON back into the table now reports a datatype it
  won't carry over.** The Type column is seeded by classification, which the
  import runs downstream of, so a config converting a series as something else
  lost that on regeneration — silently, under a banner saying the JSON had
  loaded.

- **A session you regenerate a config for may grade `PARTIAL` where it graded
  `COMPLETE`.** The Project Status board counts converted NIfTIs per datatype
  against the saved config's descriptions, so a session that acquired diffusion
  now *expects* a `dwi/` tree it does not yet have. Regenerating the config is
  what moves it, not the upgrade itself — a session whose saved config is
  untouched reads exactly as before. Reconvert to clear it.

- **MRIQC's and fMRIPrep's own reports are openable again**, from "Open the
  tool's own report" on the QC Overview. The QC pages review a run through
  individual figures and native tables, which is the right default — but the
  tools' own documents carry things no per-figure view reconstructs: the methods
  boilerplate a paper has to cite, fMRIPrep's About section and its error list,
  and the report in the order nireports chose to argue it. Since the pages
  replaced the old embedded view, none of that had a route; you had to find the
  file on the filesystem.

  Each report sits behind its own toggle **labelled with what it will cost** —
  the document plus every figure it draws on, which is roughly 15 MB for an
  MRIQC report and 80 MB for an fMRIPrep subject. Nothing is read until you ask
  for it, because the server holds those bytes in memory once it has. MRIQC's is
  matched to the selected run and fMRIPrep's to its subject, preferring a
  session-specific report where one exists.

- **MRIQC's CPUs and memory are editable from the Preprocessing page**, the same
  two boxes fMRIPrep already had. Reported by a beta user whose MRIQC job was
  OOM-killed: the SLURM Resources panel on the MRIQC tab displayed the
  allocation but nothing on the page could change it, so raising it meant
  hand-editing `[slurm.overrides.mriqc] memory` in the project's
  `code/duckbrain.toml` and knowing that was where to look.

  Both boxes name the **allocation**, as fMRIPrep's do — raising memory moves
  `#SBATCH --mem` and the `--mem-gb` derived from it (8 GB lower) together, so
  the number you type is the one SLURM enforces. If MRIQC is being killed for
  memory, 32 GB is the shipped default and this is the box to raise. Note that
  CPUs behaves differently here than under fMRIPrep: the 24.0.2 image sets
  `OMP_NUM_THREADS=1`, so `--nprocs` buys that many single-threaded processes
  and is the whole of MRIQC's parallelism.

### Changed

- **A job's CPUs are now one number too.** fMRIPrep's `--nprocs` came from
  `[fmriprep] nprocs` while `#SBATCH --cpus-per-task` came from the SLURM
  override. They agreed at the shipped defaults by coincidence, so raising the
  allocation got you a job that still ran eight processes wide.

  `--nprocs` is now the allocation's CPUs outright — no headroom, unlike memory,
  because fMRIPrep counts `--nprocs` across all its processes and that is exactly
  what `--cpus-per-task` grants. **If your config sets `[fmriprep] nprocs`,
  delete it**; like `mem_gb`, it is refused at submission rather than ignored.
  Set `[slurm.overrides.fmriprep] cpus` instead. The GUI knob is now labelled
  "CPUs" and moves both numbers.

  `--omp-nthreads` is still not passed, deliberately: fMRIPrep sets it to
  `min(nprocs - 1, 8)`, so it already follows from the allocation. MRIQC is
  different and worth knowing if you tune it — its per-process thread count comes
  from the container's `OMP_NUM_THREADS`, which the 24.0.2 image sets to 1, so
  `cpus` buys you that many single-threaded processes.

- **A job's memory is now one number, and fMRIPrep is told the truth about it.**
  Every generated fMRIPrep script carried two: `#SBATCH --mem=48G`, the limit
  SLURM actually enforces, and `--mem-mb 32768` from a separate `[fmriprep]
  mem_gb` setting, which is what fMRIPrep scheduled against. Nothing related
  them, so raising one left the other behind — and at the shipped defaults
  fMRIPrep spent every run warning that some of its nodes were too big for the
  memory available while 16 GB it had been allocated went unused.

  The SLURM allocation is now the only memory setting: `[slurm.overrides.<stage>]
  memory`. What the tool inside is told is derived from it, 8 GB lower, so a node
  that overshoots its target still dies inside the allocation instead of being
  OOM-killed by the cgroup. This is what MRIQC already did; fMRIPrep now works
  the same way, and MRIQC's numbers are unchanged.

  **If your project or user config sets `[fmriprep] mem_gb`, delete it** — the
  key is no longer read, and a submission that finds it is refused with a message
  saying so rather than quietly using a ceiling you didn't write. Set the
  allocation instead. The GUI's fMRIPrep memory box now says "Memory (GB)" and
  names the allocation, so raising it moves both numbers together.

- **Streamlit 1.56 is now the minimum** (was 1.48). The embedded MRIQC/fMRIPrep
  report viewer used `st.components.v1.html`, whose announced removal date —
  2026-06-01 — has passed; it still works in 1.56–1.59, but the first upgrade to
  drop it would blank every embedded report with no warning. It now uses
  `st.iframe`, which landed in 1.56. If you installed duckbrain before this,
  `pip install -e .` again from your checkout. Nothing else changes: the frame
  gets the same sandbox flags it always did, and reports render as before.

### Fixed

- **MRIQC jobs were being OOM-killed at the shipped defaults, and the allocation
  was never the problem.** A beta user ran fourteen MRIQC jobs at duckbrain's
  `32G` / 4-CPU default and nine came back `OUT_OF_MEMORY`; two more finished
  within a gigabyte of the wall. Every failure was synthstrip, MRIQC's brain
  extraction, and several jobs died with two copies of it resident at once.

  MRIQC's scheduler starts a step when a CPU slot and the step's *declared*
  memory estimate both fit. Synthstrip declares no estimate, so it inherits a
  0.2 GB default and MRIQC's `--mem-gb` — the number duckbrain derives from your
  allocation — is never consulted for it. Raising memory alone therefore bought
  nothing: the extra room simply let the same number of copies grow into it.

  What the scheduler does honour is threads, so duckbrain now passes
  `--omp-nthreads` alongside `--nprocs` and keeps them equal. One heavyweight
  step runs at a time across all the CPUs you allocated, instead of one per CPU
  competing for the same memory. Measured on a real T1w, synthstrip peaks at
  12.25 GB whether it is given one thread or four, and runs **2.4× faster
  threaded** (77 s → 32 s) — so this costs no wall clock, and four concurrent
  copies had been asking for 49 GB of a 32 GB allocation.

  **No configuration change is needed and the defaults are unchanged**: `32G`
  comfortably holds the one synthstrip that can now be resident. If you raised
  `[slurm.overrides.mriqc] memory` to work around this, you can put it back. Note
  that on this stage the CPU knob is a memory decision as much as a speed one —
  the Preprocessing page's help text now says so.

- **A sidecar containing valid JSON that isn't an object crashed the consistency
  checker.** The checker reads every sidecar defensively — an unreadable or
  truncated file is treated as empty rather than stopping the scan — but that
  guard only covered files that *fail to parse*. A sidecar holding `null`, `[]`
  or a bare string parses fine and is not a JSON object, so the checker got back
  something it could not read keys from and raised `AttributeError` mid-scan,
  reporting nothing about the rest of the project. Such a file now reads as
  empty, like any other unusable sidecar, and the scan finishes.

- **Two studies with the same subject label could share one fMRIPrep cache.**
  Scratch for a job was `<work_dir>/sub-<label>` — and `work_dir` is node-local
  `/tmp`, while subject labels restart at `01` in every study. Two projects that
  both have a `sub-010` and land on the same compute node were writing into one
  nipype working directory. nipype serves a cache hit indistinguishably from a
  computation, so one study's intermediate results could stand in for another's
  with nothing on the board or in the log to show it. Scratch is now qualified by
  project (and by user, since `/tmp` is shared between people too), so nothing
  collides. Nothing you do changes: the path is derived, and `work_dir` in your
  config still names the base.

  If you have run fMRIPrep or MRIQC on a shared node before this, treat any
  derivative you cannot account for as suspect and re-run it. There is no way
  after the fact to tell a reused cache entry from a computed one.

- **Jobs now clear their own scratch, instead of leaving it on the node forever.**
  Nothing had ever removed a work directory, so node-local disk filled with
  intermediates from finished runs until something else evicted them. A job now
  removes its own when the run looks finished — and *not* when it doesn't, so a
  crash keeps its cache for you to read and a re-run after a walltime kill
  resumes from where the killed attempt got to rather than starting over.

  "Looks finished" deliberately isn't the exit code: fMRIPrep and MRIQC can exit
  0 from a run that crashed on nipype's master thread (see the crash-record entry
  above), and deleting the evidence on the strength of that would be trusting the
  one signal known to lie. A job cleans up only if it also wrote no crash file
  during the attempt.

- **Preprocessing silently dropped subjects the session selection didn't cover.**
  In a study where subjects don't share sessions — one scanned in `ses-01`,
  another only in `ses-02` — selecting both subjects and one session submitted
  jobs for the matching subject and skipped the other without a word. The
  results table listed what *was* launched, so a batch missing half its subjects
  looked exactly like one that worked, and the omission surfaced only later as a
  stage that never completed. Skipped subjects are now named, and a selection
  that leaves nothing to launch says so rather than rendering an empty table.

- **The QC pages showed the previous MRIQC run's numbers until the Streamlit
  server was restarted.** Re-run MRIQC on a subject — after fixing a conversion,
  or with a newer container — and the measures, the outlier flags and the cohort
  positions on all five QC pages went on describing the run before it. Nothing
  said so: the page renders identically either way, and the numbers look
  plausible, because they were true once.

  The metrics load is cached against a `(count, newest mtime)` fingerprint of the
  MRIQC directory, and Streamlit was discarding it — `st.cache_data` excludes
  arguments whose name begins with an underscore from the cache key, and the
  parameter was named `_fingerprint`. So the effective key was the directory and
  the modality, neither of which changes when MRIQC re-runs into the same place.
  Renaming the parameter is the entire fix.

  Two tests hold it now: one changes a metric on disk and asserts the second read
  sees it, and one parses every `st.cache_*` function in the package and rejects
  any key argument wearing a leading underscore, so the next cache cannot repeat
  it.

- **A gradient-echo fieldmap would have been refused as a broken pepolar pair.**
  The "both halves encoded the same way" check bucketed every planned fieldmap
  file by group with no test for which *kind* of fieldmap it was. A gradient-echo
  fieldmap puts its magnitude and phase series in one group, and those share a
  phase-encoding direction by construction — they are two reconstructions of one
  acquisition, not two traversals of k-space — so the check read them as a pair
  that estimates nothing. Since that is an error, bulk conversion would have
  refused the session outright. Caught before the check had any caller, but it
  would have hit 32 of the 54 fieldmap sessions in the reference corpus, against
  the 22 pepolar ones the check is actually for.

- **`dataset_description.json` was rewritten wholesale** every time the Ingestion
  page's "Generate" button was pressed, destroying any hand-added `License`,
  `Funding`, `EthicsApprovals`, `DatasetDOI` or `Authors`. It now merges,
  preserving every field duckbrain does not own. This is a behaviour change, and
  strictly the safer one — it also had to be true before `Authors` could become a
  field a user types into Setup, since the button would otherwise blank it.

- **Both reconstructions of an anatomical were converted, on scanners that don't
  write the `ND` tag.** Siemens saves some series twice — `ABCD_T1w_MPR_vNav`
  beside `ABCD_T1w_MPR_vNav_ND` — and duckbrain converts whichever copy your
  project asks for (`[conversion] nd_duplicates`, distortion-corrected by
  default). But it only recognised the pair when the *header* also carried an
  `ND` token, and some scanners write no reconstruction token at all. On those,
  duckbrain read the silence as "the name must mean something else here",
  converted both copies, and never showed the reconstruction choice on the
  Conversion page. A session that acquired the T1w twice then wrote `run-1`
  through `run-4`, two of which are one acquisition reconstructed twice.

  **Check any project whose anatomicals came out with more `run-` entities than
  you acquired.** Reconverting keeps one copy and states which, the choice now
  appears on the Conversion page for those sessions, and the copy left behind is
  reported as a note rather than dropped in silence. On the tree this was found
  on, 26 series across 11 sessions were affected.

  The header now has to *contradict* the name rather than merely fail to confirm
  it: only a `DIS2D`/`DIS3D` token — what the distortion-corrected copy carries —
  overrules an `_ND` name. Nothing changes for scanners that do write the token.

- **A diffusion reference scan was converted as a fieldmap, and functional runs
  were distortion-corrected from it.** If your protocol acquires a multi-shell
  diffusion series in two phase-encoding directions, each with its own SBRef,
  duckbrain paired the two SBRefs into a pepolar fieldmap — and because that
  false pair often sits nearer in time to a BOLD run than the real fieldmap does,
  the run bound to it. The dataset validates, dcm2bids is happy and nothing warns,
  but fMRIPrep then estimates the field from two diffusion reference volumes and
  applies it to your functional data.

  **Check any project with diffusion in the protocol.** In the BOLD sidecars,
  `B0FieldSource` naming a diffusion series (e.g. `B0map_cmrr_diff_3shell_sbref`)
  rather than your fieldmap is the symptom; anything preprocessed that way should
  be reconverted and re-run. On the tree this was found on, all five sessions that
  had both were affected, and none bound to the real fieldmap sitting beside it.

  A diffusion SBRef carries no `DIFFUSION` token in `ImageType`, and diffusion
  *is* spin-echo EPI — so a single-volume one is genuinely indistinguishable, on
  its own header, from half a pepolar fieldmap. duckbrain now settles it from the
  series it references: strip `_SBRef`, and if that sibling is diffusion, so is
  this. Such a series is reported as diffusion duckbrain cannot yet convert
  instead of being converted as something it is not, and shows `sibling` in the
  Conversion page's `Type from` column.

- **A comment inside an sbatch command truncated the command.** fMRIPrep runs
  that reused anat derivatives failed with BIDS validation errors, and every
  dcm2bids job exited 127. Reported by the same beta tester as the anat-reuse fix
  below, on sessions 2+ — and their diagnosis was exactly right.

  A Jinja comment renders to nothing but still emits its own trailing newline.
  Two of them sat *between* continued lines of a `singularity run ... \`
  invocation, so each rendered a blank line after a trailing backslash, which
  ends the command right there. Everything below it became a separate command
  that bash reported as "not found" — and `EXIT_CODE=$?` then captured that 127
  instead of the container's exit status, so the job reported failure regardless
  of what the tool did.

  fMRIPrep lost `--skip-bids-validation --notrack`, and only on the anat-reuse
  path: the comment was inside the `{% if derivatives %}` branch, so a plain run
  rendered nothing there and worked, while a reuse run dropped the flags and let
  fMRIPrep's own validator reject the dataset. That is precisely the ses-01-fine
  / ses-03-broken split that was reported. dcm2bids lost `--bids_validate` and
  `--force_dcm2bids --clobber` on *every* job — unconditionally, since 2026-07-24
  — so a forced reconvert silently kept the old sidecars, undoing the fix that
  introduced the comment.

  Template comments now live above `singularity run`, never inside it. Pinned for
  all five templates by `test_no_comment_breaks_a_line_continuation`, which
  splices the continuations the way bash does and asserts no command begins with
  a flag.

- **Anat reuse now works across sessions — the whole point of it in a
  longitudinal study.** "Reuse anat derivatives" refused every session except the
  one the anatomical was acquired in, with *"no preprocessed anatomicals exist for
  sub-06/ses-02. Run fMRIPrep once with Anat-only first"* — even though sub-06's
  anat was sitting finished in ses-01. Found by a beta tester on an mmmdata-shaped
  project, where the design is exactly recon-all once and share it.

  duckbrain looked for the anat under `sub-06/ses-02/`, but fMRIPrep 24.x stamps
  the anat with the session it came *from* and writes it to `sub-06/ses-01/anat/`.
  So the gate was stricter than the thing it guards: fMRIPrep's own precomputed
  lookup (`smriprep.utils.bids.collect_derivatives`) queries by **subject** and
  never filters on session. Verified against the tester's real derivatives — run
  on ses-02, it returns the complete ses-01 cache (preprocessed T1w, brain mask,
  dseg, TPMs, MNI and fsnative transforms, all eight surface pairs), so the anat
  workflow is skipped in full. The reuse would have worked all along; only
  duckbrain's check said otherwise.

  The checkbox now names its source ("reuses the anatomicals already on disk for
  ses-01") rather than reusing another session's anat silently.

- **The Project Status board no longer pins a finished session at PARTIAL for a
  missing anat that is not missing.** Same session-scoped assumption, same fix:
  the fMRIPrep tracker looks for the subject's anat anywhere under `sub-XX/`. A
  multi-session subject with every BOLD preprocessed used to read partial forever
  in every session but its anat's.

- **The coverage gate could never see a single Streamlit page, and had been tuned
  to a total that left them out.** The source was `duckbrain` — a package *name*,
  which coverage resolves by module name. Streamlit execs a page as a module
  called `5_QC_Overview`, not a `duckbrain` submodule and not even a legal Python
  identifier, so no page could match and all seven reported 0%. Roughly 1200
  statements of the code users actually click were excluded from the ratchet the
  whole time it existed, and the comment explaining the low number named the wrong
  cause, which is why it went a week unexamined.

  A path source (`src/duckbrain`) matches by directory and traces them. Nothing
  about the tests changed and the total went 73% → 87%, because the pressure was
  already there and the report was discarding it: the Conversion page is 80%
  covered by tests that were already passing. The floor moves 70 → 85. One real
  gap surfaced with it — `4_Preprocessing.py` at 0%, a page that submits SLURM
  jobs and writes project config with no test driving it — and is left visible
  rather than papered over.

## [0.3.0] — 2026-07-29

### Added

- **The GUI tells you when you are running an old duckbrain.** The bar at the top
  of every page now shows the version you are on — a `git describe` of your
  checkout, which is also what a bug report needs to quote — and links the newer
  release when one exists.

  This closes a real gap rather than adding chrome. duckbrain is distributed by
  `git clone` and the GUI serves whatever is checked out, so a user could sit on
  one commit indefinitely with nothing to say a fix had landed — and the fixes
  that most need to travel are the ones with no symptom. The
  `B0FieldIdentifier`/`B0FieldSource` inversion produced datasets that validate,
  convert cleanly, and are silently uncorrected.

  It compares against **published releases, not `origin/main`**: sitting a few
  commits past a tag is the normal state, so "behind main" would fire for
  everyone, always. When it cannot reach GitHub it says *nothing* — never that you
  are up to date, since it has no way to tell that apart from a failed check. Set
  `DUCKBRAIN_NO_UPDATE_CHECK=1` to switch it off entirely.

  To be told about releases by email: on the repo, **Watch → Custom → Releases**.

- **You can leave a series out of the conversion.** The plan table has a
  `convert` checkbox: untick a row and `becomes` reads *not converted*, no file
  is written for it, and the rest of the session is unaffected. Series duckbrain
  has no way to convert anyway — scouts, physio logs, diffusion — start unticked.

  **Unticking never removes the row**, so nothing you untick by accident
  disappears — the row stays exactly where it was with the box clear, and ticking
  it again puts the file straight back. Nothing is written until you submit.

  Unticking one half of a fieldmap pair removes the **whole pair**, because a
  field is estimated from both halves or not at all; a lone `fmap/` file would be
  something no scan can be corrected from. The runs that were using that pair are
  still converted, just without distortion correction, and you are told which and
  why. Skipping a BOLD without also skipping its SBRef is reported too — an SBRef
  is the reference volume *for* a run, so on its own it references nothing.

  A skip is **per session**. It is recorded in that session's saved
  `dcm2bids_config.json`, which is what the conversion actually runs, so it
  survives leaving the page and coming back. It does not carry to other subjects:
  if the same unwanted series appears in every session, you untick it in each.

- **Each aspect of a run can be signed off on its own.** Every domain page now
  has *Reviewed — no concerns* / *Reviewed — concerns*, with a note, recorded
  against your username and against that aspect only. It is optional and gates
  nothing: a run you can see is wrecked can still be excluded immediately,
  without touring four pages first.

  A domain review is **never** a verdict on the run. The Overview shows how many
  aspects you have reviewed ("3/4 aspects reviewed · no verdict recorded") as a
  prompt, and nothing derives a keep/exclude from it — the four domains do not
  cover every way a run can be unusable (task timing, stimulus delivery, a
  participant asleep with their eyes open), so "reviewed everything" and "this run
  is usable" are different claims and only you can make the second.

- **fMRIPrep's own report is now readable from the QC Dashboard.** A panel at the
  top of the page opens the per-subject report — tissue segmentation, spatial
  normalization, surface reconstruction, susceptibility distortion correction
  before/after, per-run carpet plots and confound correlations. None of these
  were reachable from the GUI before: every QC view is organised around runs, and
  fMRIPrep writes one document per *subject*, so there was nowhere for it to
  hang. The panel sits above the point where the page stops for missing MRIQC
  metrics, so an fMRIPrep derivative is readable whether or not MRIQC has run.

  This includes the **animated** reportlets — the ones that flicker between
  before and after for susceptibility distortion correction and for both
  coregistrations. **Hover the mouse over one to play it**; fMRIPrep leaves the
  animation paused until you do, so a still frame is what it should look like at
  rest.

  The report's size is stated before you open it (~80 MB of figures for a
  13-run subject) and nothing is loaded until you ask for it, because the figures
  are read into the session's memory in order to be served — and the OnDemand
  form defaults to 4 GB.
- **A NORDIC project's QC report now says its IQMs come from raw data.** MRIQC
  always grades the raw acquisition, on purpose — NORDIC removes the thermal
  noise that MRIQC's noise measures are measuring, so denoised IQMs would
  describe the denoiser rather than the scan. That means on a NORDIC project the
  IQM columns and the fMRIPrep motion columns describe different images, and only
  the motion side said so. MRIQC is also, for the same reason, still submittable
  before NORDIC has run, where fMRIPrep is not.
- **The conversion table says whether a Type was read or guessed.** A new
  "Type from" column reads `header` when the DICOM headers state the datatype and
  `name` when it was inferred from the series description — which is the guess,
  and the one worth checking, since a study-specific name like `food` or `Whack`
  says nothing about datatype. duckbrain has recorded this since header
  classification landed; it had just never reached the screen.
- **You can choose which reconstruction converts** where the scanner saved a
  series twice — once distortion-corrected and once with `ND` in the name. Set
  `[conversion] nd_duplicates` to `corrected` (the default, and what duckbrain
  has always done), `uncorrected`, or `both`. The Conversion page offers it as a
  choice on any session that actually holds duplicates, and can save it as the
  project default so bulk convert and the cockpit build the same thing. Under
  `both` the two copies are written as `acq-dis` and `acq-nd`, and a duplicated
  fieldmap becomes two independent fieldmaps, with runs bound to the corrected
  one unless you say otherwise. Whichever you pick, a copy whose folder holds no
  DICOM files is never chosen over one that does.
- **Duplicate copies that are dropped now say so.** They were counted as
  "left unconverted as expected" alongside the scanner localizers, which hid a
  choice being made on your behalf about which image ships.
- **QC decisions now record who made them.** The reviewer is taken from the
  session, so nothing has to be typed and nothing can be left blank. Recording a
  keep/exclude/investigate without an identifiable reviewer is now refused rather
  than saved anonymously.
- **`pending` joins the decision vocabulary**, and automated writers may record
  only that — a machine's suggestion is carried alongside as a recommendation
  where it cannot be mistaken for a judgement.
- **Decision counts separate signed-off from automated and unattributed**, since
  "has a decision" and "was reviewed" are different claims. Decisions written
  before duckbrain captured a reviewer are shown as unattributed and flagged on
  the QC page, so they can be re-recorded rather than silently counted.
- **The QC page now renders a full QC report**, with a run table, IQM
  distributions, outlier detail and the guidance glossary inline — and the same
  report downloads as one self-contained HTML file, or saves into
  `derivatives/duckbrain_qc/` beside the MRIQC and fMRIPrep reports. Links to
  MRIQC reports are relative, so a saved report keeps working when it is moved or
  copied off the cluster.
- **The report states which data the motion numbers came from.** fMRIPrep output
  lives in one directory whether or not `use_nordic` is set, so nothing in the
  path distinguished mean FD computed on NORDIC-denoised data from the same
  number computed on raw data. It is now read from the derivative's own
  provenance and shown.
- **QC measures now come with an explanation and a citation.** A registry of 30
  MRIQC/fMRIPrep measures records, for each one, why it is worth looking at, what
  a human should check by eye, what gets flagged without them, and where the
  guidance comes from — 29 sources, checked against tool source and primary
  literature rather than common practice. Much of what it establishes is that a
  measure has **no** defensible absolute cutoff: tSNR has no published basis for
  "below 20 is poor", and Power's 0.5/0.2 mm figures censor individual frames, so
  applying them to a run's mean is a category error. Nothing is surfaced in the
  GUI yet.
- **`[qc]` config section** (`fd_threshold`, `investigate_threshold`,
  `iqr_multiplier`), so a project can set a QC threshold in its own
  `code/duckbrain.toml` instead of it being a UI slider in one place and a Python
  default in another. A config that cannot be read now warns instead of quietly
  falling back.
- **A run now binds to the fieldmap it was acquired next to**, when a session
  has more than one fieldmap pair. Previously every run bound to whichever pair
  sorted first, so a session that shot one fieldmap, ran some tasks, then shot a
  second fieldmap and ran more, corrected every run with the first pair. An
  explicit `[fmap_mapping]` rule and a matching name still take precedence — this
  only changes the automatic fallback.
- **An empty series directory is now flagged** instead of silently producing no
  file. An empty folder still looks like source data by name, so the conversion
  plan predicted a file that dcm2bids then couldn't create; the plan now checks
  the source and reports it.

- **Conversion now reads the DICOM header, not just the sequence name.** Which
  datatype a series is — anatomical, functional, fieldmap, single-band reference
  — is decided by what the scanner recorded, falling back to the name only when
  the header can't say.

  This matters if your protocol names sequences after the *task* rather than the
  scan type. Series called `food`, `Whack`, `Resting1`, `WMS_R1` or `EPI196` are
  ordinary BOLD runs, and duckbrain previously classified them "unknown" and
  converted nothing — on some sessions producing the anatomical and the
  fieldmaps and none of the functional data. No naming vocabulary can fix that,
  because a site is under no obligation to name a sequence after what it is.

  Checked against 15 studies in the LCNI repository: of the series their curator
  converted, duckbrain now picks the right datatype for **all 359**, and
  reproduces **391 of their 392 BIDS files**. The one miss is a suffix typo in
  the reference dataset.

- **Gradient-echo fieldmaps (magnitude + phase difference) convert.** Previously
  only spin-echo AP/PA pairs did, so a study using the gradient-echo flavour got
  no fieldmap at all and its functional runs were preprocessed without
  distortion correction. duckbrain now produces `magnitude1`, `magnitude2` and
  `phasediff`, and binds the runs they correct.

- **Fieldmap pairs named `distortion_ap`/`distortion_pa`** (and `topup`,
  `pepolar`, `b0map`) are recognised. Previously only `se_epi`-style names were.

- **Diffusion series and gradient-echo fieldmaps duckbrain cannot convert are
  now named as such**, with the consequence spelled out, instead of being
  reported as unrecognised names you might fix on the console.

- **Declared study expectations, and the checks that read them** (`[expected]` in
  a project's `code/duckbrain.toml`). You can now state what a session of your
  study is *supposed* to contain — how many participants, how many T1w scans,
  how many fieldmap pairs, how many runs of each task — and duckbrain flags any
  session that falls short.

  This closes a gap that was invisible by construction. Every other expectation
  in duckbrain is worked out *from* the data it is judging: the subject list from
  what exists on disk, the expected runs from the runs that converted. So a run
  the scanner aborted, or a subject scanned but never ingested, shrinks the
  expectation to match and the status board reads complete. Validated on real
  data: with one task's BOLD removed, the status matrix still reported every
  subject **complete** while the new check caught it.

  Declare it from the Project Status page: pick a session you have reviewed and
  trust, and freeze what it contains as the study's rule. Genuine deviations —
  the subject whose last run was aborted — go under `[expected.exceptions]` with
  a reason, so they stop being reported without being forgotten.

  **Absent means off.** A project that declares nothing gets no expectation
  checks and no new warnings; removing the declaration turns them back off.
  Findings appear in the cockpit's existing warnings panel, which now
  distinguishes errors from warnings and notes. Nothing blocks: a shortfall is
  reported, never a gate on running a stage.
- **A consistency check for fieldmap intent (`fmap-intent`).** The inverted
  `B0FieldIdentifier`/`B0FieldSource` bug fixed on 2026-07-21 was invisible to
  every tool involved — the dataset validated, dcm2bids succeeded, and fMRIPrep
  exited 0 having quietly skipped susceptibility distortion correction. The
  cockpit now flags it directly, on the raw BIDS tree and on the NORDIC
  `bids_input` tree that fMRIPrep actually reads on the NORDIC path.

  It is deliberately wider than the bug it comes from. Inversion is only one way
  to end up with fieldmap metadata nothing can act on, so it also catches a
  `B0FieldSource` that no fieldmap declares as an identifier, a BOLD or SBRef
  with no source at all in a session that *has* fieldmaps, and a fieldmap no
  scan can reference. Each fails identically and silently. It reports and never
  repairs: whether to re-convert or swap the keys depends on what else those
  sidecars have been edited to say.
- **Continuous integration** — `ruff check`, `ruff format --check`, an import
  check and `pytest --cov` now run on every push and pull request, against
  Python 3.10 and 3.12. Nothing about duckbrain's behaviour changes; what changes
  is that a regression can no longer merge on the strength of one machine being
  green. Lint, formatter and coverage settings live in `pyproject.toml`, so a
  local run enforces exactly what CI does — and the formatter is version-bounded
  so that keeps being true. An unpinned gate re-resolves itself on every run and
  can turn a passing commit red with nothing in the repo having changed, which is
  what ruff 0.16 did the day it began formatting Python inside Markdown. The
  coverage floor starts at 60% (measured 61%) and only ever goes up.

  Two bugs fell out of the first lint run: a return annotation in
  `slurm/monitor.py` referenced `Path` with no such import (harmless until
  something introspected it), and `dcm2bids_config._fmap_description` looked up a
  series description it never used. Both fixed.
- **The Conversion page is one table.** DICOM Series, Task/Run Mapping and
  Fieldmap Binding were three surfaces that shared a grain but not a table, so
  reviewing a session meant joining series numbers, task labels and group names by
  eye. They are now a single editor — one row per DICOM series, carrying every
  decision that shapes the output (`task`, `run`, `fieldmap`) next to the output
  itself (`becomes`). Fieldmap rows show the pair they belong to, so the
  run↔pair relation reads off a single row in both directions, and a **Preflight**
  panel sits above it.
- **Fieldmap bindings now attach per run, not per task.** A pair re-shot *within*
  one task — where the runs before and after it want different pairs — could not
  be expressed at all before. `FmapRule` takes an optional `run`, and a run-level
  rule beats a task-wide one. Every existing `[fmap_mapping]` keeps working
  unchanged: a rule with no `run` still means every run of that task. Saved
  project defaults collapse back to task-wide rows wherever all runs agree, so the
  config stays readable.
- **Load a hand-edited config JSON back into the table** — explicit and one-shot,
  and it *reports what it couldn't represent* (criteria beyond `SeriesNumber`,
  arbitrary `sidecar_changes`, custom ids, dcm2bids options) rather than dropping
  them. Continuous two-way sync was considered and rejected for exactly that
  reason; see `docs/conversion-legibility.md`.
- **Conversion Plan — the Conversion page now shows what it will produce.** It
  asked you to approve a transformation while showing only its *inputs*; the
  predicted BIDS filenames existed nowhere except as `custom_entities` fragments
  inside the generated JSON, so reviewing a mapping meant simulating the config
  generator in your head. A new section renders the other half: every series with
  the file it becomes (or an explicit **— not converted**), a **preflight** panel
  above it, and a **which pair corrects which run** view that reads the fieldmap
  relation the direction users actually ask about. The plan is derived from the
  generated config dict — the same one dcm2bids consumes, hand edits included — so
  it cannot drift from what actually runs.
- **Preflight checks before submitting a conversion** (`core.conversion_plan`):
  two series resolving to the same filename (an **error** — dcm2bids writes one
  and loses the other), a fieldmap group holding one phase-encoding direction, a
  series no description claims (an unmatched anat used to vanish silently and
  looked exactly like a dropped scout), and bolds that will be written without
  distortion correction while a usable pair exists. Reports, never repairs.
- **Stable colour tokens per fieldmap pair**, shared across every surface on the
  page, so the series↔pair↔task join is done by eye instead of working memory.
  Colour is always paired with the group's label — never the only channel.

- **BIDS validation now runs automatically after every conversion.** dcm2bids has
  its own `--bids_validate`, and the validator already ships inside the dcm2bids
  container — so this costs nothing and needed no new install. On by default
  (`[conversion] bids_validate = true` to opt out); findings appear in the SLURM
  log the cockpit already shows. Worth knowing what it does *not* do: it checks
  structure and naming, not semantic intent, and would not have caught the
  fieldmap bug below.
- **New consistency check `fmap-pe-direction`** — flags a fieldmap whose `dir-AP`
  / `dir-PA` label disagrees with the `PhaseEncodingDirection` in its header. The
  header is authoritative, so the *label* is the suspect one, and a mismatch
  usually means the console protocol is misnamed — which every downstream
  assumption about that study would inherit.

### Changed

- **Everything duckbrain writes now lives under `derivatives/duckbrain/`.** QC
  decisions go to `derivatives/duckbrain/qc/decisions/` and exported QC reports
  to `derivatives/duckbrain/qc/reports/`, so a project shows at a glance which
  derivatives came from a tool and which from duckbrain. The tool trees —
  `fmriprep/`, `mriqc/`, `nordic/` — are unchanged; those are the tools' own
  output and BIDS expects them where they are.

  **Nothing needs moving, and nothing is moved for you.** Decisions written
  before this — in `derivatives/preprocessing_qc/` — are still read, and so are
  mmmdata's, which still writes there. New decisions go to the new location and
  supersede the old ones for the same run, with both halves of the history
  visible. If you had reviewed runs already, they will look exactly as they did.

- **QC is now five pages grouped by what you are actually asking, instead of one
  long dashboard.** The old page put every measure, every figure and every
  decision in one scroll, with the explanation of what each number meant in a
  glossary far from the number. QC now sits under a single collapsible **QC**
  item in the top bar: an **Overview** with the cohort and the keep/exclude
  verdict, then **Signal & contrast**, **Temporal stability**, **Alignment &
  distortion** and **Artifacts & inhomogeneity** — each reviewing the selected run
  for one question at a time, with each measure's guidance attached to it.

  Each measure is now shown with **where the run sits among the runs around it**,
  not just its value. That is the comparison the guidance has always said to make:
  these numbers carry scanner and protocol batch effects and have almost no
  defensible absolute cutoffs, so "unusual here" is the honest reading and a bare
  value is not.

  Your selection travels in the URL, so a link to one run's alignment review can
  be sent to someone else, and the page it opens is the page you were looking at.

  Faster, too: a domain page loads in about a second on a 65-run project where the
  old page took eighteen, because it renders its own domain rather than a 5 MB
  chart bundle. The standalone HTML report is still exported from the Overview,
  now built only when you ask for it.

- **The QC Dashboard shows fMRIPrep's figures one run at a time, instead of the
  whole 80 MB subject report.** Reviewing distortion correction meant loading
  every figure fMRIPrep wrote for a subject — 83 MB on a real project — to look
  at one 1.1 MB picture. The panel now offers the specific figures the alignment
  review needs (SDC before/after, BOLD-to-T1w and fieldmap coregistration, brain
  mask and CompCor ROIs, segmentation, normalization, surface reconstruction),
  each behind its own toggle with its size named first, scoped to a run you pick.
  The SDC before/after animation still works: the flicker is CSS carried inside
  each SVG, so it does not need the enclosing report. The whole report is still
  one toggle away for anything the curated list does not cover.

  Each figure now also says **what to look for in it**, and — new — what it means
  when it is *missing*. A run with no SDC figure was preprocessed with no
  distortion correction at all, which the old panel had no way to tell you.

- **QC decision files are written in the same schema mmmdata uses**
  (`{"run_key": …, "decisions": [...]}`, append-only). Both the old and new
  shapes are read, and both flat and `sub-XX/` layouts are found, so no existing
  file needs converting — and none is ever rewritten on read.

### Fixed

- **An edit to the conversion table stays edited.** Changing a row's `fieldmap`,
  `task`, `run` or `convert` used to hold for one redraw and then snap back to
  duckbrain's own value — with nothing to explain it, since the revert lands on
  the *next* rerun, not the edit. Anything at all could trigger it: editing a
  second row, clicking a button, or the connection dropping and re-establishing,
  which happens by itself on an idle OnDemand tab. Reported by a beta tester as
  "it soon changes back".

  **The half nobody could see mattered more.** The table would say
  `— not converted` for a series while **Save Config** wrote a config that still
  contained it, and that file — not the table — is what a later bulk convert
  runs. So a review could be made, watched to take effect, and silently not
  reach the conversion. Anyone who edited this table and saved should reopen the
  session, check the rows read as intended, and save again.

  The cause was that `st.data_editor` keys its state on a hash of the table it
  is handed, not on the `key` you give it, so writing an edit back into the
  table discards the edit. duckbrain now keeps its own record of your edits.
  They also **persist** now, so the table carries a note saying how many rows
  are yours, with **↺ Discard my row edits** to put every row back to the
  derived value.
- **A run that loses its fieldmap is now written uncorrected, as the page says
  it is — not corrected by a different pair.** Where a binding could not be
  honoured (you unticked one half of a pair, or pointed a run at a pair holding
  one phase-encoding direction), duckbrain dropped the binding, which handed the
  run back to automatic assignment. In a session with a second complete pair
  that meant the run *was* distortion-corrected, by a pair you had not chosen,
  while the message on screen said it was uncorrected — the one place the
  substitution would have shown said the opposite. The binding is now stated as
  "no distortion correction" rather than removed.

  **Who should look:** anyone who unticked a fieldmap half in a session holding
  more than one pair, and saved. Reopen those sessions and check the fieldmap
  column reads as intended.
- **Binding a run to an incomplete fieldmap pair no longer hides the conversion
  table.** It was reported as an error above the table, which took the table —
  and with it the only cell that could undo the binding — off the screen. It is
  now a warning: the table stays, the row still shows what you picked, and the
  run converts without distortion correction until you change it. (The sibling
  case, unticking one half of a pair, was fixed this way earlier; this was the
  same trap in the same page.)
- **A series dropped on purpose no longer reads as a problem.** Where the
  duplicate-reconstruction choice left a series out, the preflight reported it
  twice — once as a warning saying nothing claimed the series (which means a
  misclassification, a real bug) and once as the note explaining what did. Now
  only the note.

- **Concurrent fMRIPrep jobs no longer destroy each other's FreeSurfer templates.**
  fMRIPrep copies `fsaverage` into a SUBJECTS_DIR shared by every job in the
  project, and a job arriving while another is copying deletes the partial tree
  (it looks like a stale FreeSurfer-6 install). The result is a permanently
  incomplete `fsaverage`, no error anywhere, and `recon-all` failures hours later
  blaming a "stale freesurfer version". duckbrain now installs the templates once
  before submitting anything and verifies them against the container's own file
  list, so every job finds a complete tree and copies nothing. It **refuses to
  submit** if it cannot do this, rather than launching a batch it cannot protect.
  Submitting a whole study is unaffected in speed: the container is inspected once.

  If you have a project that already hit this, the broken tree is self-perpetuating
  — fMRIPrep's own repair check passes on it. Deleting
  `derivatives/fmriprep/sourcedata/freesurfer/fsaverage` once is enough; the next
  submission reinstalls it.
- **The QC run table now says which tool produced each column.** It is a join of
  two derivatives presented as one table, and nothing marked the seam — so MRIQC's
  `fd_mean` and fMRIPrep's `mean_fd` sat side by side, near-anagrams of each
  other, both mean framewise displacement, computed by different tools on
  different images whenever NORDIC is in play. A spanning header row now attributes
  each block to **MRIQC** or **fMRIPrep**, and the blocks are shaded to match.
- **Missing fMRIPrep motion no longer looks like good motion.** The motion columns
  were dropped whenever no run carried them, so a table that was entirely MRIQC
  looked exactly like one where both tools agreed. The report now states which of
  the reasons applies — fMRIPrep has not run, it ran but wrote no confounds files,
  its confounds matched none of these runs, or it covered only some of them — and
  an individual empty motion cell renders as `—` rather than blank. Found on a
  real project where 65 MRIQC runs loaded against zero confounds files.
- **MRIQC reports are now reachable from the QC Dashboard.** Every per-run
  "View report" link in the embedded report did nothing when clicked — not an
  error, nothing at all — because the link was relative to the *exported* copy's
  location, and the embedded copy lives in a sandboxed iframe with no location of
  its own. Under OnDemand it resolved to a path the proxy does not serve. Each
  run's expander in the QC Decisions panel now has a **Show MRIQC report** toggle
  that renders the real report, figures included, inside the app; the run table's
  Report column names the report rather than offering a link that cannot work.
  Reports open one at a time on purpose: their figures are 4–15 MB per run.
- **The fieldmap-intent check never ran on NORDIC projects.** It looked for
  fMRIPrep's assembled input tree under `derivatives/nordic/bids_input`, which
  duckbrain has never written — the tree is `bids_format`. Because a missing
  directory is skipped rather than reported, the one check that catches fMRIPrep
  silently declining distortion correction was inert on exactly the projects
  where the input tree is assembled by hand and can go stale on its own. The path
  now comes from one function both ends share.

- **A duplicated gradient-echo fieldmap no longer loses a usable pair.** Where a
  session held both reconstructions of a fieldmap — four series, two names — the
  uncorrected magnitude was matched against the corrected *phase* and dropped on
  the strength of it. If the corrected magnitude's folder was then empty, both
  uncorrected series went too and the session was left with no usable fieldmap
  even though a complete one was sitting there. The choice is now made once per
  pair, so a fieldmap's magnitude and phase always come from the same
  reconstruction.
- **A session that shot the same anatomical twice and saved both reconstructions
  gained a spurious third anatomical.** One of the four series went unclaimed and
  converted alongside the two the setting had chosen.
- **A turbo spin echo is now recognised as one from the scanner header.** T2w
  anatomicals classified only because their *name* happened to contain `t2`, so a
  site naming them anything else lost them; a dual-echo (PD+T2) turbo spin echo
  was also on course to convert as half a fieldmap.
- **A scanner localizer is now recognised from the sequence it ran**, not only
  from its name — so a site whose console calls it something other than
  `scout`/`localizer` no longer gets a warning about a series duckbrain should
  have known to skip. A 3D SPACE anatomical named after its pulse sequence is
  likewise no longer dropped.
- **An unpaired gradient-echo fieldmap half no longer claims the flavour is
  unsupported.** It has been supported since the previous release's fix; the
  message now names what is actually missing.
- **The QC page now finds MRIQC output on a study without sessions.** It looked
  only for `sub-XX/ses-YY/<datatype>/`, so a single-session study matched nothing
  and the page reported no metrics and suggested running MRIQC — which had
  already run, successfully. Sessioned and flat layouts are unaffected.
- **A session with two gradient-echo fieldmap pairs now converts.** Both pairs
  were written to the same filenames, which the collision check caught as an
  error — so nothing was ever silently overwritten, but the session could not be
  converted at all, and the message suggested setting task or run values that a
  fieldmap does not have. Each pair now gets its own `acq-` or `run-` entity,
  exactly as spin-echo pairs already did. Which run each pair corrects is
  unchanged.
- **A complete gradient-echo fieldmap is no longer reported as unusable.** Every
  session with one was told the fieldmap "can't correct anything and isn't
  offered for binding". Both halves of that were false — the group was complete,
  and the runs were bound to it — so the warning was pure noise on a correct
  conversion.
- **A single-volume reference is no longer mistaken for a functional run on
  non-mosaic data.** Telling a single-band reference from its BOLD relied on the
  file count, which equals the volume count only for Siemens mosaic exports. With
  mosaic disabled, or on GE/Philips, a one-volume reference is one file per slice
  and read as a multi-volume run; it is now settled by the slice geometry.
- **A distortion-uncorrected `_ND` copy is no longer dropped when its corrected
  twin is present but empty.** One real session had the corrected anatomical
  folder present yet empty beside a populated `_ND` copy, and dropping the copy
  left it with no anatomical at all.

- **A task whose name contains `t1_` or `t2_` is no longer converted as an
  anatomical.** The anat vocabulary matched anywhere in the name, so real
  functional runs called `BART1_…`, `SST2_…` and `React2_…` were written as T1w
  and T2w images — and because anatomicals carried no run entity, they landed on
  the *same filename* as the real MPRAGE and silently replaced it.

- **Repeated anatomicals get `run-` entities instead of overwriting each
  other.** Two T1w scans in one session previously resolved to one filename.

- **Siemens localizers named `AAHScout` or `aa_scout` are recognised as
  localizers.** They previously fell through as unrecognised, one spurious
  warning each — hundreds per project.

- **The vNav navigator setter and Siemens' distortion-uncorrected `_ND` copy no
  longer convert as extra anatomicals.** Both collided with the real MPRAGE. An
  `_ND` series is only dropped when its corrected twin is present, so a site
  that acquires `_ND` alone still gets its anatomical.

- **Bulk convert, the cockpit and SLURM submissions now refuse a session whose
  series would overwrite each other's output.** The Conversion page has always
  reported these; the non-interactive path submitted anyway, and dcm2bids kept
  whichever series it wrote last and exited successfully.

- **A repeated task named by suffix — `MAB1`, `MAB2`, `MAB3` — is one task with
  three runs**, not three tasks. Acquisition parameters in the name
  (`GNG1_mb3_g2_2mm_te27`) are no longer part of the task label.

- **Fieldmap pairs whose name contains the letters `ap` or `pa` outside the
  direction token** are grouped correctly. `AP_fieldmap_se_epi_2mm_ap` was split
  into two groups and never paired, and `se_epi_pa_apex` was read as AP.


- **"Force overwrite existing BIDS output" overwrote nothing.** duckbrain passed
  dcm2bids `--force_dcm2bids`, which only overwrites the *temporary* dcm2niix
  output under `tmp_dcm2bids/`. The flag that overwrites the BIDS output is
  `--clobber`, and it was never passed — so dcm2bids skipped every destination
  file that already existed and exited 0. Reconverting an already-converted
  session re-ran dcm2niix, wrote nothing, and reported success. Both flags are
  now sent, in the sbatch template and the subprocess path alike.

  The practical consequence: no fix to the generated config could reach a
  subject that had been converted once. That is how the B0 identifier fix above
  failed to take.
- **A stale saved conversion config is now reported instead of silently
  winning.** `<sourcedata>/sub-XX/[ses-YY]/dcm2bids_config.json` is reused by
  bulk convert and the cockpit, and only regenerated when absent — right when
  the file records a review you made, wrong when duckbrain's generator has
  changed since. The Conversion page now compares the saved file against what
  would be generated for that session today and names the descriptions and
  fields that differ.

  Reported, not resolved. A difference can equally mean "I edited this
  deliberately" or "duckbrain changed underneath me", and the file records no
  provenance to tell them apart — regenerating would discard a real review,
  ignoring it discards a real fix. A config that still matches says nothing, so
  a reviewed session stays quiet.
- **NORDIC could disappear from the Project Status board with no way to bring it
  back.** The cockpit marks the NORDIC stage **n/a** — and offers no run control
  — for any project that hasn't set `use_nordic`, which is right: NORDIC is
  opt-in, and grading it missing made every non-NORDIC project show unfinished
  work forever. But `use_nordic` had no control anywhere in the GUI. It existed
  only as a default in `config/base.toml`, so a project could not state that it
  *did* use NORDIC, and the stage simply vanished from the board unless you
  hand-edited the project's `code/duckbrain.toml`.

  Project Setup now carries the toggle. Off, fMRIPrep reads the raw BIDS tree and
  the board shows NORDIC as n/a; on, fMRIPrep reads
  `derivatives/nordic/bids_format` and waits for the NORDIC stage. NORDIC runs as
  a producer either way — the setting only decides whether anything consumes what
  it produces — and launching it deliberately from Preprocessing → NORDIC works
  regardless, as it did throughout.
- **A voxel size in a fieldmap's series name aborted every fMRIPrep run.** The
  B0 identifier is composed from the fieldmap group name, which comes straight
  off the scanner's SeriesDescription — `se_epi_2.5mm_ap` yields the group
  `2.5mm` and the identifier `B0map_2.5mm`. sdcflows names a nipype node after
  whatever it reads from `B0FieldIdentifier`, and nipype accepts only `[\w-]`,
  so the period killed the run at workflow-build time (`Node name
  "out_B0map_2.5mm" is not valid`) before a single volume was processed.
  Characters illegal in a node name are now stripped, giving `B0map_25mm`;
  hyphens and underscores are kept, because the repeat-pair suffix
  (`encoding-2`) and the subject/session suffix need them to stay distinct.

  This is the fieldmap-intent fix surfacing a second bug underneath it. While
  `B0FieldIdentifier` and `B0FieldSource` were inverted, sdcflows found no
  estimator, never built a node named after the identifier, and fMRIPrep ran
  happily without distortion correction. Correcting the intent made PEPOLAR
  estimation genuinely fire, and the malformed identifier was read for the first
  time. Every test fixture had used group names that were already alphanumeric,
  which is why nothing caught it. Datasets converted before this fix keep the
  old identifier and need their `B0Field*` sidecar values rewritten (or the
  subject reconverted) before fMRIPrep will run.

  Two group names that differ only in punctuation (`2.5mm` and `25mm`) would
  reduce to one identifier and hand fMRIPrep both pairs as a single estimator —
  distortion correction built from the wrong images, which looks processed. That
  now raises at config-generation time instead.

*The block below answers an external code review of 2026-07-22
(`docs/code-review-260722.md`); see TODO `#18`.*

- **A stage is complete when every run is, not when one output matched a glob.**
  Conversion, NORDIC, fMRIPrep and MRIQC each graded complete off a single
  wildcard, so a unit with four BOLD runs where one succeeded read green at every
  stage. Not merely cosmetic: green unlocks the next stage and suppresses a real
  sacct failure, so one surviving run both hid three failures and let fMRIPrep
  start on a half-converted unit. Completion now compares the runs a unit has
  against the outputs they produced. **Expect cells that read green yesterday to
  turn yellow** — the run popover says "2 of 4 runs present" so a partial cell
  explains itself.
- **NORDIC's assembled input tree takes anatomy from every session of a subject.**
  It took anat only from the current session, contradicting fMRIPrep's own
  deliberately-unfiltered anat policy — so with `use_nordic`, a subject whose T1w
  was acquired once in `ses-01` gave fMRIPrep a `ses-02` tree containing no
  anatomical at all. ⚠️ **This can change anat handling for a NORDIC project
  already mid-study**, since fMRIPrep now sees every session's anat and makes its
  own selection, exactly as a non-NORDIC run always has.
- **That tree also converges now instead of only growing.** Every copy was
  skip-if-exists and nothing was ever removed, so an edited sidecar (fieldmap
  intent, task labels) or a deleted run stayed in the tree fMRIPrep reads
  indefinitely. Staged files are refreshed when their source changes and pruned
  when it is gone — scoped so concurrent per-unit jobs cannot delete each other's
  files. Concurrent builds no longer crash on a hardlink collision, and fall back
  to copying where hardlinks are unavailable (a different filesystem, some NFS).
- **The Setup page's save no longer deletes hand-written SLURM settings.**
  Saving replaced the whole `[slurm]` section while writing only four of its keys,
  so a hand-tuned `[slurm.overrides.fmriprep]` — live config — was deleted by a
  project rename, and later submissions silently used different resources. Each
  form now owns named fields; everything else in the section survives.
- **A failure that follows a success is visible again.** Seven days of job history
  reduced to "names that failed" and "names that completed", so once a job name
  had ever completed, no later failure could ever surface. The latest attempt
  decides.
- **A failed cell shows stderr.** It displayed stdout and fell back to stderr only
  when stdout was empty — and fMRIPrep always writes a stdout banner, so the
  traceback was unreachable from the cell reporting the failure. Log reads are
  also bounded now; the cockpit re-read complete multi-megabyte logs on every
  30-second refresh to show their last 4000 characters.
- **Per-session conversion records what it launched.** The Conversion page
  submitted its own job instead of going through the pipeline controller, so the
  most-used conversion path wrote no provenance row and left the cockpit with no
  job id — its cells read "No job id recorded" for every conversion started there.
- **Each submitted script is kept.** Retrying a stage overwrote the previous
  attempt's script, and the submission record held no parameters, so a failed
  attempt's exact command line was unrecoverable even with its log and its record
  still on disk. Scripts are archived per job id and referenced from the record.
- **Paths with spaces or shell metacharacters no longer break the sbatch
  scripts** — `/projects/lcni/dcm/hulacon/Hutchinson/New Program` is a real
  export. Paths are quoted as single shell arguments, and the NORDIC templates no
  longer interpolate them into Python and MATLAB string literals nested inside
  bash strings, where an apostrophe escaped the literal and a `$` was expanded
  before Python or MATLAB saw it.
- **The DICOM sorter no longer builds paths from unchecked scanner metadata.**
  `PatientName` / `StudyDescription` / `SeriesDescription` went into the
  destination unmodified: a name of `../../escape` wrote outside the project
  directory, and an absolute-looking `StudyDescription` part discarded the output
  root entirely. Components are sanitized and containment is enforced;
  overlapping input/output roots are refused, since with the default *move* the
  tool would rearrange the source tree into itself.
- **Re-ingesting a copied session is a no-op again**, not a collision with its own
  output — a regression in the previous commit's collision check, which compared
  resolved paths (right for a symlink, meaningless for a directory). Subject and
  session labels typed into the mapping table are validated before they become
  paths, and the whole selection is checked for duplicate destinations before
  anything is written.
- **The hand-edited config JSON now drives the whole Conversion page.** With the
  override on, the `task` / `run` / `fieldmap` columns kept showing table state
  and kept accepting edits, while a different config was submitted — three
  controls that silently did nothing, with the only notice inside a collapsed
  expander at the bottom of the page. Those columns are now read from the JSON and
  read-only while it drives, the state is announced above the table, and because
  everything downstream derives from the same frame, "Save as project default" now
  persists the bindings you reviewed rather than the table's.
- **A previously reviewed `dcm2bids_config.json` is surfaced.** That file — not
  the table — is what a bulk or cockpit convert consumes, but the page only ever
  wrote it, so a reviewed session reopened showing heuristic values and submitting
  overwrote the review without a word. It now reports the saved file, when it was
  saved, that submitting replaces it, and offers to load it into the table.
- **Pickers follow a project switch.** The directory picker committed its
  selection once per session, so after switching projects the DICOM-source and
  project-directory fields still showed the *previous* project's paths — under a
  green "✓ Selected:" — and saving wrote them into the new project.
- **"Shared resources" shows the shared value.** The section saves to the user
  config but was seeded from the fully merged config, so it displayed a project's
  own override under a heading that says "all your projects", and saving pushed
  that project's container versions onto every other project. A project that pins
  something different is now called out explicitly.
- **Ingestion no longer reports success for a session it didn't write.** Ingest is
  idempotent, and the page couldn't tell a real link from a no-op — so two scanner
  folders mapped to one subject/session both showed green while only the first was
  on disk. Re-ingesting the same folder is still a quiet no-op; a *different*
  folder colliding on an ingested subject/session is now refused and named.
- **The QC "Reason" field no longer records a verdict.** Typing a note on an
  undecided run saved `decision="investigate"` while the heading still read "no
  decision". The reason is carried into whichever verdict you click.
- **Saving on the Project Setup page no longer deletes the rest of the project
  config.** It wrote the file whole, so saving a SLURM account silently discarded
  the study's `[task_mapping]` and `[fmap_mapping]` — the task labels and fieldmap
  bindings defined on the Conversion page — along with `[fmriprep]`, `[nordic]`,
  `[conversion]` and any hand-written key, and reported success. Both project and
  user saves are now section-scoped read-modify-write, the contract
  `save_project_task_map` already had. The user config likewise keeps its
  `[recent]` projects.
- **The SLURM partition set on the Setup page now reaches jobs.** Every stage
  carried a shipped per-stage partition that outranked it, so the field was inert
  while looking functional (`account` and `email` did work). Stages now declare
  *which of two roles* they need — fMRIPrep is the long one — and both role names
  resolve from `[slurm] partition` / `partition_long`, which is also the first
  thing that has ever read `partition_long`. Per-stage `time`/`memory`/`cpus` are
  deliberately unchanged: those are tuned per stage and a project-wide default
  should not retune them.
  - ⚠️ **Check your project's partition.** duckbrain's default was `medium`, which
    is not a Talapas partition; projects created before this carry it, and it was
    harmless only while the field was inert. The Setup page now validates both
    partitions against `sinfo` and refuses to let a bad one pass unnoticed.
- **A BOLD is no longer bound to an incomplete fieldmap pair.** When a session had
  no complete pair, every incomplete one became a candidate, so an aborted lone AP
  got bound — contradicting the Fieldmap Detection panel, which says an incomplete
  pair isn't offered. The per-session page then hard-errored on a binding it had
  made itself, and the bulk path submitted it. No complete pair now means no
  binding, which is an honest "no distortion correction".
- **NORDIC no longer shows as unfinished work in projects that don't use it.**
  Without `use_nordic` nothing reads NORDIC output, but the stage graded *missing*
  for every unit: the rollup read `0/N`, the board offered a one-click "run all",
  and "every stage complete" could never be reached. It reads `—` / `n/a` now and
  is not launchable from the board. The Preprocessing page's NORDIC tab still runs
  it deliberately.
- **duckbrain no longer overwrites `PhaseEncodingDirection`.** It was forced to
  `j-`/`j` from the `_ap`/`_pa` token in the series name, clobbering the value
  dcm2niix derives from the DICOM header. That could only lose information — a
  no-op when they agree, and wrong when they don't — and a mis-signed phase
  encoding direction doesn't skip distortion correction, it applies it backwards,
  deforming the data while looking processed. The header is now left alone and
  disagreements are reported (see `fmap-pe-direction` above).
- **`.bidsignore` now covers `tmp_dcm2bids/`.** dcm2bids' working directory holds
  a log named `sub-XXX_ses-YY_*.log`, so the BIDS validator inferred a phantom
  subject with no valid data — three of the four errors on a real dataset. Only
  `work/`, which dcm2bids never writes to, was listed.
- 🔴 **Fieldmap intent was inverted, so susceptibility distortion correction never
  ran.** BIDS estimates the field from scans sharing a `B0FieldIdentifier` and
  applies it to scans sharing a `B0FieldSource`; duckbrain wrote the identifier on
  the **bold** and the source on the **fieldmap** — exactly backwards. Nothing
  errored: the dataset validates, dcm2bids is happy, and fMRIPrep simply reports
  *"Susceptibility distortion correction: None"* and preprocesses uncorrected.
  Confirmed on the real `divatten_gui_beta` runs, which have complete AP/PA pairs
  and no `--ignore` flags. **Datasets converted before this fix have unusable
  fieldmap metadata and their fMRIPrep derivatives ran without SDC** — re-convert
  (or patch the sidecars) and re-run fMRIPrep.
- **SBRefs are now bound to the same fieldmap pair as their BOLD.** They were
  written with no fieldmap association at all. This matters more than it looks:
  fMRIPrep uses an SBRef, when present, to build the BOLD reference that
  coregistration and SDC operate on, so an unassociated SBRef made that reference
  the one image in the chain nothing corrected.
- **`use_sessions` accepts both a TOML boolean and the GUI's string form.** A
  project config carrying `use_sessions = true` (which is what a hand-written one
  naturally has) crashed the whole Project Setup page with
  `ValueError: 'True' is not in list`. Worse and quieter: `bool("false")` is
  `True` in Python, so a project that turned the `ses-` entity **off** through the
  Setup page got session entities anyway — the option did the opposite of what it
  said. Both forms now normalize in one place in core
  (`ingestion.normalize_use_sessions`), and a value duckbrain doesn't recognize
  falls back to `auto` *and says so* on the Setup page instead of being swallowed.
- **The dcm2bids JSON editor no longer silently overrides the tables.** The text
  area held its own widget state, so once you typed in it the Task/Run Mapping and
  Fieldmap Binding tables stopped reconciling and nothing said which of the two
  would be submitted — despite the page declaring the tables the source of truth.
  Hand-editing is now an explicit, labelled opt-in with a revert.

## [0.2.0] — 2026-07-21

### Added
- **Project-wide fieldmap binding** — when a session holds more than one usable
  fieldmap pair, a study can now declare which pair corrects which task instead of
  accepting the automatic choice (name match, else the first pair — there is no
  temporal-proximity logic). Set it on the Conversion page's new **Fieldmap
  Binding** table, which also *shows* the binding for the first time: previously
  the func↔fmap link was only visible as `B0FieldIdentifier` strings inside the
  generated JSON. Persisted to the project config's `[fmap_mapping]` and threaded
  through bulk/cockpit conversion, so both paths agree. A binding naming a group a
  session doesn't have — or one holding a single phase-encoding direction, or any
  group at all in a session that collected no fieldmaps — **fails loudly**:
  quietly using a different pair, or none, is precisely what an explicit binding
  exists to prevent. The reserved group `none` binds a task to no fieldmap, for a
  run that shouldn't be distortion-corrected. A session with no fieldmaps and no
  binding is unchanged: no `B0FieldIdentifier`, no `fmap/`, fMRIPrep runs without
  susceptibility distortion correction.
- **Project-wide task mapping** — define a study's `SeriesDescription → task`
  mapping once and inherit it across every subject (per-session edits still
  override). Persisted to the project config's `[task_mapping]`; threaded through
  bulk/cockpit conversion. Live-validated through the Conversion page.
- **Actionable cockpit board** — the Project Status matrix cells are now the launch
  controls. A cell opens a popover: **▶** to launch the next step (params inline),
  or, when a job exists, a reference to the **exact SLURM job** (id + live
  squeue/sacct detail + log tail) with **cancel** for in-flight jobs and **re-run**
  for failed ones. Column headers run a whole stage (guarded). Replaces the former
  separate launch selectbox + bulk expander + read-only table.
- **Job tracking folded into Project Status** — the standalone Job Monitor page is
  retired; its squeue/sacct tables and log viewer live on as the cockpit's "All
  SLURM jobs" panel (the catch-all for jobs not tied to a board cell), fed from the
  same single SLURM pull. `survey_live(config, with_jobs=True)` exposes the job
  index; `cancel_job()` wraps `scancel`; `find_job_logs()` resolves array-job logs.
- **ReproIn console naming is understood** —
  [ReproIn](https://github.com/ReproNim/reproin) sequence names
  (`func-bold_ses-pre_task-faces_acq-1mm_run-01_dir-AP`) are parsed for their BIDS
  entities, and those are trusted ahead of the inferring heuristics: the seqtype
  sets the datatype, `acq-` names the fieldmap group, `run-` pairs the fieldmaps,
  and `task-`/`run-` set the func entities. duckbrain still converts with
  dcm2bids — only the convention is adopted, not heudiconv or the ReproIn
  heuristic. Without this, a ReproIn-named study converted with **no fieldmaps at
  all and no warning**. The Conversion page says when it detects the convention.
- **Sources that group sessions by protocol** — a DICOM source whose session
  folders sit one level down (mmmdata's `anat_session/`, `func_session_*/`) is now
  discovered; previously it produced an empty list. Descent only happens when the
  top level yields nothing parseable, so the flat LCNI layout is untouched, and the
  grouping folder is recorded as a protocol label, not part of the subject/session
  identity.
- **A Notes column on the ingestion table** — flags rows needing attention rather
  than accepting a guess silently: an unreadable folder, a subject that still reads
  as a session label or a date, and two folders claiming the same `sub-XX/ses-YY`
  (real in mmmdata, and ingestion is idempotent, so the second would have quietly
  resolved to the first).

### Changed
- **MRIQC default pinned to `24.0.2`** (was `24.1.0`) — `24.0.2` is both the
  validated version and MRIQC's latest stable release; there is no `24.1.0` Docker
  tag (that string is only the `24.0.2` container's internal self-report). The old
  default pointed the build command at a nonexistent tag.

### Fixed
- **Reacquired *named* fieldmap pairs were silently discarded.** A session that
  reshoots `se_epi_ap_encoding` between task blocks kept only the last pair — one
  real session shoots three and converted one. Named groups now pair by
  acquisition order exactly as unnamed pairs already did, emitting
  `acq-encoding_run-1` / `_run-2` / … instead of one overwritten `dir-AP`.
- **A bold could be linked to a fieldmap group with only one direction.** An
  aborted opening AP sorts first, and the first group won by default — giving
  fMRIPrep a distortion correction it cannot run. Only groups holding both AP and
  PA are candidates now.
- **A session label with a qualifier was adopted as the subject.** `sess04CR` (a
  condition tag) and `sess3.2` (a rescan) did not match the session pattern, so
  `MMM03_sess04CR` parsed as subject `sess04CR`: the real subject disappeared and
  its sessions became phantom subjects.
- **Discovery crashed on a session folder the user cannot read.** Shared LCNI
  exports hold other people's sessions with no group read bit, and one
  `PermissionError` took down the whole ingestion page. Such folders are now kept
  and annotated — dropping them would hide a real subject.
- **"Reuse anat derivatives" silently did nothing** when there were no anat
  derivatives to reuse. fMRIPrep accepts `--derivatives` pointing at a tree with no
  anat for the subject, rebuilds the whole anat workflow, and logs nothing about
  the reuse it could not do — so the option looked honoured while costing the hours
  it claimed to save. Requesting reuse without a prior anat-only run now fails at
  submit time; the cockpit disables the option per unit and says why.
- **fMRIPrep bind-mounted its output directory twice** (read-write, then read-only
  for `--derivatives`) whenever anat reuse was on. Singularity resolved the overlap
  by dropping one of the two; had it dropped the read-write bind, fMRIPrep could
  not have written its outputs.
- **Invalid BIDS task labels** — a user-entered task label (mapping-table edit or
  hand-written rule) was emitted verbatim, so `resting_test` produced the invalid
  `task-resting_test`. Labels are now sanitized to alphanumeric at the entity
  boundary for every path, with a GUI warning showing the rewrite.
- **NORDIC logs unresolvable** — `job_log` globbed `*_<id>.out` and missed NORDIC's
  array logs (`nordic_%A_%a.out`); a new `find_job_logs` adds the array pattern.

## [0.1.0] — 2026-07-16

First tagged release. Feature-complete across the three planned phases, with all
core stages validated live on Talapas against real data.

### Added
- **DICOM → BIDS ingestion and conversion** — DICOM sorter, inspector/classifier,
  and `dcm2bids` conversion. Validated end-to-end: output filename set is
  identical to canonical heudiconv output for the DIVATTEN dataset.
- **Preprocessing stages** — fMRIPrep, MRIQC, and NORDIC denoising, submitted via
  SLURM with dependency chaining. All validated live.
- **NORDIC → fMRIPrep chaining** — a per-project `[nordic] use_nordic` flag routes
  fMRIPrep through denoised data. NORDIC stays a pure producer; fMRIPrep's input
  is the only variable.
- **Pipeline cockpit (Project Status)** — a `(subject, session) × stage` matrix
  fusing filesystem completion with live SLURM state, with dependency-gated
  per-unit launching and a durable submission log.
- **Provenance recording** — every run records tool, version, runtime, and code
  source; duckbrain-produced derivatives carry BIDS `GeneratedBy`.
- **Consistency checker** — surfaces config-vs-provenance, container/toolbox/MATLAB
  drift, mixed provenance, staleness, and presence mismatches in the cockpit.
- **Open OnDemand app** — launches the GUI as a Batch Connect interactive app.
- **Streamlit GUI** — project setup, ingestion, conversion, preprocessing, QC, and
  job monitoring.

### Fixed
Notable bugs caught by live validation rather than unit tests:
- **MRIQC OOM** — the sbatch `--mem` and MRIQC `--mem-gb` came from one value, so
  MRIQC's soft target had no cgroup headroom. Decoupled (`--mem-gb` = alloc − 8G).
- **Surveyor false-green** — MRIQC graded complete on the anat T1w JSON alone, so
  func-crashed subjects read 🟢. Now requires func IQMs when the input has func.
- **NORDIC never ran** — three latent bugs: an m-file `DIROUT`/`fn_out` double
  path, a `{#` Jinja collision meaning the sbatch template had never rendered, and
  hardcoded `ses-` paths breaking sessionless data.
- **Provenance false positive** — drift compared a config-pinned container *tag*
  against a tool's *self-reported* version. Different namespaces: `mriqc-24.0.2.simg`
  reports `24.1.0.dev0+gd5b13cb5`. Now compares container identity.
- **Submission-log corruption** — appending a provenance row to a pre-provenance
  log made a ragged file `pd.read_csv` refuses, which would have taken down the
  log, Job Monitor, and every log-overlay check on the next launch. The header now
  migrates atomically before appending.

- **Opening a project on a BIDS root you cannot write reports the problem
  instead of crashing.** The first open scaffolds `code/logs/` and friends in
  the root; on an unwritable one — adopting a dataset a colleague owns — that
  died in a raw `PermissionError` as the first thing a new user saw. It now
  says what duckbrain needed to write and how to fix the permissions, and
  declines to half-activate the project.

- **`setup_env.sh` derives its shared prefix from the clone's own PIRG**, as
  the README has claimed all along: a clone under `/projects/osl/…` now
  defaults to `/projects/osl/shared/envs/duckbrain` instead of failing against
  hulacon's hardcoded path — and only after the multi-minute solve. An
  unwritable prefix is refused up front, and a clone outside `/projects`
  (no PIRG to share with) must say `--personal` or `--prefix`.

### Licensing
- Released under **GPL-3.0-or-later**. Supersedes an unbacked `license = "MIT"`
  claim in `pyproject.toml` (no `LICENSE` file had ever existed).

[Unreleased]: https://github.com/hulacon/duckbrain/compare/v0.8.2...HEAD
[0.8.2]: https://github.com/hulacon/duckbrain/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/hulacon/duckbrain/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/hulacon/duckbrain/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/hulacon/duckbrain/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/hulacon/duckbrain/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/hulacon/duckbrain/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/hulacon/duckbrain/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hulacon/duckbrain/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hulacon/duckbrain/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hulacon/duckbrain/releases/tag/v0.1.0
