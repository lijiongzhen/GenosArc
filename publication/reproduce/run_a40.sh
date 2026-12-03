#!/usr/bin/env bash
set -euo pipefail
MODEL=${MODEL:?Set MODEL to the pinned local Genos-1.2B directory}
INPUT=${INPUT:?Set INPUT to a40/preparation/inputs/high_gc.fa from the test-data asset}
OUT_ROOT=${OUT_ROOT:?Set OUT_ROOT to a new directory}
GENOSARC_BIN=${GENOSARC_BIN:-genosarc}
[[ "$("${GENOSARC_BIN}" --version)" == 'genosarc 1.0.0-rc5+batch.1' ]]
[[ ! -e "${OUT_ROOT}" ]]
printf '%s  %s\n' 68c161530509105fccb63a745bbc46284db056a39847de98e87bdd1f96d48db5 "${INPUT}" | sha256sum -c -
mkdir -p "${OUT_ROOT}"
export CUDA_VISIBLE_DEVICES=0
export ATTN_IMPLEMENTATION=sdpa
export CUBLAS_WORKSPACE_CONFIG=:4096:8
export TORCH_ALLOW_TF32_CUBLAS_OVERRIDE=0
for replicate in 01 02 03; do
    case_dir=${OUT_ROOT}/replicate_${replicate}
    mkdir "${case_dir}"
    /usr/bin/time -v -o "${case_dir}/encode.time.txt" \
        "${GENOSARC_BIN}" compress --input "${INPUT}" --output "${case_dir}/archive.gfarcb" \
        --model "${MODEL}" --gpu-ids 0 --workers 1 --per-gpu-batch 64 \
        --dtype bf16 --deterministic --strict-deterministic \
        > "${case_dir}/encode.log" 2>&1
    "${GENOSARC_BIN}" verify --archive "${case_dir}/archive.gfarcb" --structural-only \
        > "${case_dir}/structure.json"
    /usr/bin/time -v -o "${case_dir}/decode.time.txt" \
        "${GENOSARC_BIN}" decompress --input "${case_dir}/archive.gfarcb" \
        --output "${case_dir}/restored.fa" --model "${MODEL}" --gpu-ids 0 --workers 1 \
        --dtype bf16 --deterministic --strict-deterministic \
        > "${case_dir}/decode.log" 2>&1
    cmp -- "${INPUT}" "${case_dir}/restored.fa"
    sha256sum "${case_dir}/archive.gfarcb" "${case_dir}/restored.fa"
done
