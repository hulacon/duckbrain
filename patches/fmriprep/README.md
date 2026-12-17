# fMRIPrep patches

Files here are bind-mounted **read-only over the matching file inside the pinned
fMRIPrep image** when a project sets `[gnc] use_gnc = true`. Each is a whole-file
copy from one release with our change applied, so each set lives under that
release's version directory and any other version is refused
(`core/gnc.py:patch_binds`). `SHA256SUMS` lists the *unpatched* files, by their
path in the image; the job checks it first and stops if the image holds anything
else.

## `26.0.0/` — the gradient warp in fMRIPrep's one resampling

`gnc.diff` is the change, against fMRIPrep 26.0.0 (nipost 0.4.0).

**Why.** fMRIPrep does not correct gradient nonlinearity. Unwarping the images
before fMRIPrep would interpolate the BOLD twice. The HCP pipelines apply the
gradient warp together with the motion, distortion and alignment transforms, and
this makes fMRIPrep do the same.

**What it does.** fMRIPrep is run on a BIDS tree whose BOLD, SBRef and fieldmaps
are already unwarped, and estimates everything on those. When it resamples a BOLD
series, the patch reads the series from *before* unwarping, adds the gradient
displacement to the sampling coordinates, and multiplies by the warp's Jacobian.

- Only the resampling is touched (`--level resampling` and `full`). What
  fMRIPrep fits is stock code.
- The environment variable `FMRIPREP_GNC_MAP` names a JSON file keyed on the BOLD
  path relative to the BIDS root:
  `{"sub-##/ses-##/func/<name>_bold.nii.gz": {"source": …, "warp": …, "jacobian": …}}`.
- `warp` is the displacement in voxels (array axes i, j, k) from an unwarped voxel
  to the voxel it was imaged at, on the grid of `source`. `jacobian` is its
  determinant. `core/gnc_job.py` writes both.
- Without the variable the patched code is stock fMRIPrep. With it, a run missing
  from the map is an error.
- Single-echo BOLD with static fieldmaps only; anything else is an error.

The log carries `Gradient warp for <run>: …` once per run.

**Port it** to a new release by applying `gnc.diff` with `patch --fuzz=0` to that
release's files. If it does not apply, read what changed in the resampling before
forcing it. Then add the version's directory, with `SHA256SUMS` from the new image,
and its entries in `core/gnc.py`.

**Retire it** when fMRIPrep takes a gradient warp itself.

## Licence

fMRIPrep and nipost are Apache-2.0. The files here are modified copies, changed as
`gnc.diff` records; `26.0.0/LICENSE` is the licence both packages ship.
