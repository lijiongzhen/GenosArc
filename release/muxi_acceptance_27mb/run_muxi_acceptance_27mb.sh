#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=../../cluster/muxi_60x8/muxi_runtime_env.sh
source "${REPO_ROOT}/cluster/muxi_60x8/muxi_runtime_env.sh"

WHEEL=${WHEEL:?WHEEL is required}
RELEASE_MANIFEST=${RELEASE_MANIFEST:?RELEASE_MANIFEST is required}
SOURCE_FASTA=${SOURCE_FASTA:?SOURCE_FASTA is required}
EXPECTED_SOURCE_SHA256=${EXPECTED_SOURCE_SHA256:-ed20dceeb315cffa2bc3de050d846eceefc552451fef741f0dd95b0149d10fce}
MODEL=${MODEL:?MODEL is required}
OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required and must be new}
BASE_PYTHON=${BASE_PYTHON:-python}
CHUNK_TIMEOUT_SECONDS=${CHUNK_TIMEOUT_SECONDS:-10800}
STALL_TIMEOUT_SECONDS=${STALL_TIMEOUT_SECONDS:-3600}

[[ -f "${WHEEL}" ]] || { echo "[FAIL] wheel not found: ${WHEEL}"; exit 2; }
[[ -f "${WHEEL}.sha256" ]] || { echo "[FAIL] wheel checksum sidecar not found: ${WHEEL}.sha256"; exit 2; }
[[ -f "${RELEASE_MANIFEST}" ]] || { echo "[FAIL] release manifest not found: ${RELEASE_MANIFEST}"; exit 2; }
[[ -f "${SOURCE_FASTA}" ]] || { echo "[FAIL] FASTA not found: ${SOURCE_FASTA}"; exit 2; }
[[ -d "${MODEL}" ]] || { echo "[FAIL] model not found: ${MODEL}"; exit 2; }
[[ ! -e "${OUT_ROOT}" ]] || { echo "[FAIL] OUT_ROOT must be new: ${OUT_ROOT}"; exit 2; }
command -v "${BASE_PYTHON}" >/dev/null 2>&1 || { echo "[FAIL] Python not found: ${BASE_PYTHON}"; exit 2; }
[[ -d "${REPO_ROOT}/.git" ]] || { echo "[FAIL] acceptance runner is not in a Git checkout"; exit 2; }
release_commit=$("${BASE_PYTHON}" -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["git"]["commit"])' \
    "${RELEASE_MANIFEST}")
checkout_commit=$(git -C "${REPO_ROOT}" rev-parse HEAD)
[[ "${checkout_commit}" == "${release_commit}" ]] || {
    echo "[FAIL] checkout commit ${checkout_commit} != release commit ${release_commit}"; exit 2;
}
[[ -z "$(git -C "${REPO_ROOT}" status --porcelain=v1 --untracked-files=all)" ]] || {
    echo "[FAIL] acceptance runner checkout is not clean"; exit 2;
}

mkdir -p "${OUT_ROOT}/logs"
exec > >(tee -a "${OUT_ROOT}/logs/acceptance.log") 2>&1
date +%s > "${OUT_ROOT}/acceptance_started_epoch.txt"
echo "[ACCEPTANCE START] host=$(hostname) time=$(date '+%F %T %Z')"

failure_phase=setup
on_exit() {
    status=$?
    if (( status != 0 )); then
        {
            echo "status=FAIL"
            echo "phase=${failure_phase}"
            echo "exit_code=${status}"
            echo "ended_at=$(date '+%F %T %Z')"
        } > "${OUT_ROOT}/acceptance_failure.txt"
    fi
}
trap on_exit EXIT

failure_phase=wheel_checksum
(
    cd "$(dirname "${WHEEL}")"
    sha256sum -c "$(basename "${WHEEL}.sha256")"
)
cp "${RELEASE_MANIFEST}" "${OUT_ROOT}/release_manifest.json"
cp "${WHEEL}.sha256" "${OUT_ROOT}/"

failure_phase=clean_install
"${BASE_PYTHON}" -m venv --system-site-packages "${OUT_ROOT}/venv"
GENOSARC_BIN=${OUT_ROOT}/venv/bin/genosarc
"${OUT_ROOT}/venv/bin/python" -m pip install --no-deps "${WHEEL}" \
    > "${OUT_ROOT}/logs/wheel_install.log" 2>&1
version=$(${GENOSARC_BIN} --version)
[[ "${version}" == "genosarc 1.0.0-rc1" ]] || {
    echo "[FAIL] unexpected installed version: ${version}"; exit 2;
}
"${OUT_ROOT}/venv/bin/python" -m pip freeze > "${OUT_ROOT}/installed_packages.txt"

failure_phase=runtime_check
timeout --signal=TERM --kill-after=30 600 \
    "${GENOSARC_BIN}" check-runtime --expected-gpus 8 \
    > "${OUT_ROOT}/logs/runtime_check.log" 2>&1

failure_phase=prepare_plan
timeout --signal=TERM --kill-after=30 1800 \
    "${GENOSARC_BIN}" prepare-cluster --fasta "${SOURCE_FASTA}" \
    --out-root "${OUT_ROOT}" --chunk-size 27000000 --ranks 1 \
    --per-gpu-batch 320 --expected-source-sha256 "${EXPECTED_SOURCE_SHA256}" \
    > "${OUT_ROOT}/logs/prepare_cluster.log" 2>&1
timeout --signal=TERM --kill-after=30 1800 \
    "${GENOSARC_BIN}" fingerprint-model --model "${MODEL}" \
    --output "${OUT_ROOT}/model_provenance.json" \
    > "${OUT_ROOT}/logs/model_fingerprint.log" 2>&1

failure_phase=roundtrip
CHUNK_ID=0 OUT_ROOT="${OUT_ROOT}" SOURCE_FASTA="${SOURCE_FASTA}" MODEL="${MODEL}" \
    GENOSARC_BIN="${GENOSARC_BIN}" GPU_IDS=0,1,2,3,4,5,6,7 WORKERS=8 \
    GLOBAL_ABORT_FILE="${OUT_ROOT}/abort_requested.txt" \
    CHUNK_TIMEOUT_SECONDS="${CHUNK_TIMEOUT_SECONDS}" \
    STALL_TIMEOUT_SECONDS="${STALL_TIMEOUT_SECONDS}" \
    "${REPO_ROOT}/cluster/muxi_60x8/run_one_chunk.sh" 0

failure_phase=acceptance_summary
"${GENOSARC_BIN}" summarize-acceptance --out-root "${OUT_ROOT}" \
    --release-manifest "${RELEASE_MANIFEST}" --wheel "${WHEEL}" \
    --chunk-id 0 --expected-bases 27000000 \
    > "${OUT_ROOT}/logs/acceptance_summary.log" 2>&1
cat "${OUT_ROOT}/acceptance_status.txt"
echo "[ACCEPTANCE PASS] host=$(hostname) time=$(date '+%F %T %Z')"
