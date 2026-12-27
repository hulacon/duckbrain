#!/bin/bash
# YADO denoising of every T1w of one subject. Run by duckbrain's YADO step
# (core/yado.py), which sets the variables below and has checked YADO's commit,
# weights and container against their pins. docs/yado.md says what is YADO's
# default here and what is not.
#
# Per T1w: a SynthStrip brain mask, widened by 2 voxels, goes to YADO's own --mask
# option, which crops to it plus 10 voxels. (A wider mask can overflow the 224 voxels
# the model takes.) yado_paste.py then puts the denoised crop back into the whole head,
# so that FreeSurfer gets the scan's own field of view and grid.
#
# An image already written is skipped, so a preempted job picks up where it stopped.
# One made another way stops the job. Changing what the images hold means a new
# METHOD in core/yado.py; tests/test_yado.py asks when this file changes.
set -eo pipefail
: "${SUBJECT:?}" "${BIDS_DIR:?}" "${OUT_DIR:?}" "${YADO_REPO:?}" "${YADO_RUN:?}" "${YADO_IMAGE:?}"
: "${YADO_COMMIT:?}" "${WEIGHTS_SHA256:?}" "${IMAGE_SHA256:?}" "${FS_IMAGE:?}" "${FS_VERSION:?}"
die() { echo "ERROR: $*"; exit 1; }

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
MASK="mri_synthstrip -t 2, mri_binarize --min 0.5 --dilate 2"
URL=https://github.com/Deep-MI/YADO
WEIGHTS=https://doi.org/$WEIGHTS_DOI IMAGE=https://doi.org/$IMAGE_DOI

WORK=$(mktemp -d "${TMPDIR:-/tmp}/yado_sub-${SUBJECT}_XXXXXX")
trap 'rm -rf "$WORK"' EXIT
export APPTAINER_BINDPATH="${APPTAINER_BINDPATH:+$APPTAINER_BINDPATH,}$BIDS_DIR,$YADO_REPO,$YADO_RUN,$HERE,$WORK"
export APPTAINERENV_FS_LICENSE=$FS_LICENSE
# shellcheck disable=SC2086  # several flags
freesurfer() { apptainer exec $APPTAINER_FLAGS "$FS_IMAGE" bash -c '"$FREESURFER_HOME/bin/$0" "$@"' "$@"; }

mapfile -t T1WS < <(find -L "$BIDS_DIR/sub-$SUBJECT" -path '*/anat/*' -name "sub-${SUBJECT}*_T1w.nii.gz" | sort)
[ "${#T1WS[@]}" -gt 0 ] || die "no T1w under $BIDS_DIR/sub-$SUBJECT"
# -L, because the other forms name the card and not the slice of it a job got.
GPU=$(nvidia-smi -L | sed -e 's/ (UUID.*//' -e 's/ *Device .*//' | tr -s ' \n' ' ' | sed 's/ $//') || GPU=""
echo "${#T1WS[@]} T1w images. GPU: ${GPU:-unknown}"

mkdir -p "$OUT_DIR"
if [ ! -e "$OUT_DIR/dataset_description.json" ]; then
    cat > "$WORK/dataset_description.json" <<JSON
{
  "Name": "YADO-denoised T1w",
  "BIDSVersion": "1.9.0",
  "DatasetType": "derivative",
  "GeneratedBy": [
    {"Name": "YADO", "Version": "$YADO_COMMIT", "CodeURL": "$URL/tree/$YADO_COMMIT",
     "Description": "Denoiser, run unmodified. Model $YADO_MODEL, $WEIGHTS",
     "Container": {"Type": "apptainer", "Tag": "dagobah.sif", "URI": "$IMAGE"}},
    {"Name": "duckbrain", "Version": "$DUCKBRAIN_VERSION", "CodeURL": "https://github.com/hulacon/duckbrain",
     "Description": "Makes the brain mask YADO is given, and puts its crop back into the whole head"},
    {"Name": "FreeSurfer", "Version": "$FS_VERSION", "Description": "mri_synthstrip and mri_binarize, for the mask"}
  ]
}
JSON
    cp "$WORK/dataset_description.json" "$OUT_DIR/.dataset_description.$SUBJECT"
    mv "$OUT_DIR/.dataset_description.$SUBJECT" "$OUT_DIR/dataset_description.json"
fi

for IN in "${T1WS[@]}"; do
    rel="${IN#"$BIDS_DIR"/}"
    name=$(basename "$IN" _T1w.nii.gz)
    OUT="$OUT_DIR/$(dirname "$rel")/${name}_desc-yado_T1w"
    if [ -s "$OUT.nii.gz" ] && [ -s "$OUT.json" ]; then
        for want in "$YADO_COMMIT" "$WEIGHTS_SHA256" "$IMAGE_SHA256" "$FS_VERSION" "$MASK"; do
            grep -qF -- "$want" "$OUT.json" || die "$OUT.nii.gz was made another way (its .json lacks: $want)"
        done
        echo "Done already: $rel"
        continue
    fi
    echo "--- $rel"
    W="$WORK/$name"
    mkdir -p "$W" "$(dirname "$OUT")"
    freesurfer mri_synthstrip -i "$IN" -m "$W/brain.nii.gz" -t 2
    freesurfer mri_binarize --i "$W/brain.nii.gz" --min 0.5 --dilate 2 --o "$W/mask.nii.gz"
    # shellcheck disable=SC2086
    (cd "$YADO_REPO" && apptainer exec $APPTAINER_FLAGS --nv --pwd "$YADO_REPO" "$YADO_IMAGE" \
        python wrapper.py -r "$YADO_RUN" -o "$W/pred.nii.gz" --mask "$W/mask.nii.gz" "$IN")
    # shellcheck disable=SC2086
    apptainer exec $APPTAINER_FLAGS "$YADO_IMAGE" env PYTHONPATH="$YADO_REPO" python "$HERE/yado_paste.py" \
        "$IN" "$W/pred.nii.gz" "$W/mask.nii.gz" "$W/out.nii.gz" "$W/paste.json"
    cat > "$W/out.json" <<JSON
{
  "Sources": ["bids::$rel"],
  "Description": "YADO-denoised T1w, uint8, input grid. Inside the crop: the model's prediction; outside: the input rescaled as YADO rescales it.",
  "YADOModel": "$YADO_MODEL",
  "YADORepo": "$URL",
  "YADORepoCommit": "$YADO_COMMIT",
  "YADOWeights": {"DOI": "$WEIGHTS_DOI", "Checkpoint": "ckpt/last.pth", "SHA256": "$WEIGHTS_SHA256"},
  "YADOContainer": {"DOI": "$IMAGE_DOI", "File": "dagobah.sif", "SHA256": "$IMAGE_SHA256"},
  "Mask": "$MASK",
  "FreeSurferVersion": "$FS_VERSION",
  "DuckbrainVersion": "$DUCKBRAIN_VERSION",
  "GPU": "$GPU",
  "SLURMJobID": "${SLURM_JOB_ID:-}",
  "PasteQC": $(cat "$W/paste.json")
}
JSON
    # The .json last: an image without one is made again.
    for ext in nii.gz json; do
        cp "$W/out.$ext" "$OUT.$ext.part"
        mv "$OUT.$ext.part" "$OUT.$ext"
    done
done
echo "All ${#T1WS[@]} T1w images are in $OUT_DIR"
