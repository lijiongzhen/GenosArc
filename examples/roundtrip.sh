#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MODEL="${MODEL:?Set MODEL to the matching local manuscript checkpoint}"
PROFILE="${PROFILE:-genos12b}"
MODE="${MODE:-manuscript}"
OUT="${OUT:-${SCRIPT_DIR}/../example-output}"
PYTHON="${PYTHON:-python3}"
if [[ -f "${REPO_ROOT}/src/genosarc_w512/__main__.py" ]]; then
    export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
fi
cli=("${PYTHON}" -m genosarc_w512)
"${cli[@]}" check-release
"${cli[@]}" check-model --profile "${PROFILE}" --model "${MODEL}"
mkdir -p -- "${OUT}"
"${PYTHON}" "${SCRIPT_DIR}/generate_example.py" "${OUT}/input.fa"
options=(--profile "${PROFILE}" --model "${MODEL}" --mode "${MODE}")
if [[ "${MODE}" == portable ]]; then
    options+=(--batch "${BATCH:-16}" --gpu-ids "${GPU_IDS:-${CUDA_VISIBLE_DEVICES:-0}}" --dtype "${DTYPE:-bf16}")
fi
"${cli[@]}" encode "${OUT}/input.fa" "${OUT}/encode" "${options[@]}"
"${cli[@]}" decode "${OUT}/encode/full_fasta.gfra1" "${OUT}/decode" --model "${MODEL}" \
    --verify-fasta "${OUT}/input.fa"
cmp -- "${OUT}/input.fa" "${OUT}/decode/decoded.fa"
echo '[PASS] complete FASTA bytes restored; inspect decode/decode_summary.json'
