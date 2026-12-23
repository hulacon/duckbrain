# Presets: starting points for new projects

A preset fills in the settings a new project needs and its owner may not know:
the Slurm account, where the containers and the FreeSurfer license are, which
versions to run. A lab or a course writes one, and Setup then asks **Start this
project from** whenever someone opens a folder that is not a duckbrain project
yet. Without any preset, Setup does not ask and uses duckbrain's defaults.

A preset is **copied** into the new project's `code/duckbrain.toml`. From then on
the settings are the project's. Editing or deleting a preset changes no project
that already exists.

## Add one

Put a `.toml` file in this directory of the duckbrain checkout your group
launches from. Git ignores it, so it stays with that checkout. To keep presets
somewhere else, set `DUCKBRAIN_PRESETS_DIR` where duckbrain is launched.

```toml
[preset]
name = "Example lab"                    # what the menu shows
description = "Shared containers, no NORDIC"

[slurm]
account = "examplelab"

[paths]
containers_dir = "/projects/examplelab/shared/containers"
fs_license = "/projects/examplelab/shared/license.txt"

[containers]
fmriprep_version = "25.2.5"

[nordic]
use_nordic = false

# A course where everyone converts the same scans can set the DICOM folder too.
[dcm_source]
dir = "/projects/examplelab/dicoms/study"
```

- Every section is optional, and any section of `config/base.toml` may be set.
  What a preset leaves out starts from duckbrain's defaults.
- Everyone who uses the preset must be able to read the paths in it. A folder in
  your home directory is usually private.
- `[paths]` takes `containers_dir`, `fs_license`, `nordic_toolbox_dir` and
  `work_dir`. The other paths follow from the project folder.
- A project's name and authors, and anybody's email, cannot be set here.
- A preset with a mistake in it is left out of the menu, and Setup says what is
  wrong.
