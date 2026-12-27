# Denoising T1w scans with YADO

[YADO](https://github.com/Deep-MI/YADO) removes noise from structural MRI scans
([paper](https://srassmann.github.io/assets/files/2026_ECCV_YADO.pdf)). duckbrain can run it
on every T1w before FreeSurfer builds surfaces. **Only the surfaces change:** fMRIPrep still
makes its own T1w and its alignments from the scans in your BIDS dataset.

It is off unless you add it. Whether denoising suits your study is your lab's decision.

## What you need

- The **FreeSurfer 8** step, since it is the only one that reads YADO's images.
- **T1w scans with voxels of about 1 mm** (0.9 to 1.1). duckbrain refuses others, because
  YADO's authors say to use the model that matches the scan, and this is the only one set up.
- **A GPU.** It takes about 5 minutes for a subject with four scans.
- **YADO's files**, in `yado/` inside your containers folder. About 13 GB:

```bash
cd /path/to/your/containers && mkdir -p yado/weights && cd yado
git clone https://github.com/Deep-MI/YADO repo
git -C repo checkout publication-version
wget https://zenodo.org/records/19088324/files/dagobah.sif
wget https://zenodo.org/records/21065203/files/oasis_t1w_1p0_u-ReN2N.zip
unzip oasis_t1w_1p0_u-ReN2N.zip -d weights
```

Then drag **YADO** onto the map. Your lab may already have the files: name their folder in
YADO's panel.

## What happens to each scan

1. SynthStrip, from FreeSurfer 8, makes a brain mask, which is widened by 2 voxels.
2. YADO crops the scan to that mask plus 10 voxels, and denoises the crop.
3. duckbrain puts the crop back into the whole head.

The result has the scan's own grid and 256 grey levels. Inside the crop it is YADO's
prediction. Outside, it is the scan on YADO's intensity scale, **not denoised**. Use it for
the brain, not for the skull, face or background.

## What is YADO's default, and what is not

| | duckbrain | YADO |
|---|---|---|
| Code, weights, container | The authors' release, unmodified | |
| Model | `oasis_t1w_1p0_u-ReN2N` | Recommended for a 1 mm T1w |
| Guidance by a T2w | **None** | Recommended if you have a matching T2w |
| Crop | Its own `--mask` option, with the mask from step 1 | Optional. Without it, a fixed box at the image's center |
| Space | Each scan's own, before any resampling | Suggests the final space, to avoid interpolating after denoising |
| Several scans of one person | Each denoised by itself; FreeSurfer then averages them | Not covered |
| Putting the crop back | **duckbrain's** (step 3) | Outputs the crop only |

- **No T2w guidance**, because it needs a whole-brain T2w aligned to every T1w. If you have
  one in each session, a guided model may do better, and duckbrain can't run it yet.
- **The mask** places the crop by the brain. Without one, YADO places it by the image's
  center. The job stops if any of the mask falls outside the crop.
- **The crop is put back** because FreeSurfer centers its 1 mm grid on the image it is given.
  A cropped image would move that grid.

## What is recorded

YADO's commit, weights and container are fixed in duckbrain, not settings. They are checked
when you press Run and again when the job starts, against the commit and SHA-256 sums in
`src/duckbrain/core/yado.py`. Each image's `.json` names them, with the FreeSurfer version,
the GPU and the job. `derivatives/yado/provenance/` has a record of each job.

**One GPU type for everyone.** The same code on another type can change some voxels by one
grey level, so the type is part of how the folder's results were made. Change it, or the
FreeSurfer version, after the first subject and duckbrain asks you to start a new folder. The
one it starts with is Talapas's. Elsewhere, set yours in YADO's panel.
