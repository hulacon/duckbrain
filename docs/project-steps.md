# Adding a step of your own

Your pipeline is probably more than duckbrain ships with: a denoiser before the
surfaces, a GLM after fMRIPrep. If the step is a script you would `sbatch`, duckbrain can
run it like its own steps. It gets a box on the map, a Run button, a column on Status,
holds, a log entry, and a record of exactly what ran.

You describe the step in `code/duckbrain.toml`. There is no form for it yet.

```toml
[steps.denoise]
label   = "Denoise T1w"
about   = "Removes noise from each T1w scan before surfaces are built from it."
script  = "code/lab-scripts/denoise.sbatch"
helpers = ["code/lab-scripts/paste.py"]
unit    = "subject"
before  = "freesurfer"
inputs  = "sub-{subject}/**/anat/*_T1w.nii.gz"
outputs = "denoised/sub-{subject}/**/anat/*_desc-denoised_T1w.nii.gz"
methods = "https://example.edu/lab/denoising"

[steps.denoise.uses]
code    = { repo = "https://github.com/example/denoiser", commit = "86f9d1a", path = "/shared/denoiser" }
weights = { doi = "10.5281/zenodo.0000000", sha256 = "…64 characters…", path = "/shared/model.pth" }
```

The name in `[steps.denoise]` is 2 to 20 lowercase letters and digits.

## The keys

| Key | |
|---|---|
| `script` | **Required.** The script, from the project folder or as a full path. |
| `outputs` | **Required.** The files it makes, inside `derivatives/`. The first part is the step's own folder, which no other step may write to. A list means one of each. |
| `inputs` | The scans it works on, from the project folder. A subject is done when every one has its output, and a subject with none is left out. Without it, a subject is done when each `outputs` pattern matches a file. |
| `unit` | `"session"` (the default) or `"subject"`: what one job does. |
| `after` | What has to be finished first. `"converted"` (the default), `"fmriprep"`, `"freesurfer"`, `"mriqc"`, `"nordic"`, `"gnc"`, `"qsiprep"` or another of your steps. |
| `before` | What must wait for it. The same names, without `converted`. |
| `label`, `about` | Its name on the map, and a sentence for its panel. |
| `args`, `env` | Arguments and environment variables for the script. |
| `slurm` | Options that replace the script's own, such as `{ time = "04:00:00" }`. |
| `helpers` | Other files of yours that the script reads. |
| `uses` | Everything from outside. See below. |
| `methods` | A link to a page that explains the step and where it departs from the tool's defaults. |

`{subject}` and `{session}` stand for the labels, without `sub-` and `ses-`. In a study
without sessions, `ses-{session}` is dropped.

Inputs and outputs are paired by what names the scan (subject, session, task, run and so
on), so an output must keep those parts of its input's name. An output that names less
covers all it could stand for: one map per session covers that session's runs.

## What the script gets

- `SUBJECT` and `SESSION` in its environment, your `env`, and `args` as arguments.
- Its own `#SBATCH` options. duckbrain sets the job name, log, account and email itself, and
  fills in partition, time, CPUs and memory from the project if the script leaves them out.
- One job per subject or session. Array jobs are refused.

It must exit with an error when it fails. It should either skip files it has already made
or write over them safely, because a job can be run again.

If FreeSurfer is to build surfaces from what the step makes, also set **Use processed T1w
images from** in FreeSurfer's panel to the step's folder. That is the only built-in step
that can *read* what a step of yours makes. The others can only wait for it.

A step must write to a folder of its own. One that changes the BIDS dataset in place, such
as defacing, can't be a project step yet.

To denoise T1w scans, look at [YADO](yado.md) first: duckbrain comes with it.

## Which code ran

A year from now somebody will ask what made these files. So duckbrain does not launch a
step it could not answer that for:

- **Your script and helpers** must be committed to git, with no edits since. If the commit
  was never pushed, the panel says so, since nobody else could find it.
- **Each thing under `uses`** needs one exact version:

  | For | Give |
  |---|---|
  | A git checkout | `repo`, `path` and `commit` (a hash; a branch or a tag can move) |
  | A file: a model, a container image | `path`, `sha256` (from `sha256sum`), and `doi` or `url` |
  | An environment module | `module = "fsl/6.0.7.9"` |

- **When there is no version to give**, write `unversioned = "the reason"`: under `uses`, or
  on the step itself for a script that can't be in git. The reason goes into the record.

duckbrain can't see what a script runs, so it can't tell when something is missing from
`uses`. A module's version is recorded and not checked.

All of it is checked when you press Run, and again when the job starts: a job can wait for
hours while a shared checkout moves on. If something changed, the job stops before running
anything.

**Where the record is.** Each finished job leaves
`derivatives/<folder>/provenance/sub-XX_<job>.json`, which goes where the results go. The
submission log has the script's commit too.

**One folder holds results made one way.** Change the script, a helper, an argument or a
version after the first subject and further launches are refused, as for fMRIPrep. The
step's panel offers a new folder, and the old results are kept under another name. Other
commits to the same repository don't count as a change.
