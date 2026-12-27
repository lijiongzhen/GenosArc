#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODEL="${MODEL:?Set MODEL to the matching local manuscript checkpoint}"
PROFILE="${PROFILE:-genos12b}"
MODE="${MODE:-manuscript}"
OUT="${OUT:-${SCRIPT_DIR}/../example-output}"
mkdir -p -- "${OUT}"
PYTHON="${PYTHON:-python3}"
"${PYTHON}" "${SCRIPT_DIR}/generate_example.py" "${OUT}/input.fa"
genosarc-w512 check-model --profile "${PROFILE}" --model "${MODEL}"
options=(--profile "${PROFILE}" --model "${MODEL}" --mode "${MODE}")
if [[ "${MODE}" == portable ]]; then
    options+=(--batch "${BATCH:-16}" --gpu-ids "${GPU_IDS:-${CUDA_VISIBLE_DEVICES:-0}}" --dtype "${DTYPE:-bf16}")
fi
genosarc-w512 encode "${OUT}/input.fa" "${OUT}/encode" "${options[@]}"
genosarc-w512 decode "${OUT}/encode/full_fasta.gfra1" "${OUT}/decode" --model "${MODEL}" \
    --verify-fasta "${OUT}/input.fa"
cmp -- "${OUT}/input.fa" "${OUT}/decode/decoded.fa"
echo '[PASS] complete FASTA bytes restored; inspect decode/decode_summary.json'
