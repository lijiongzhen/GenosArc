#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=../../cluster/muxi_60x8/muxi_runtime_env.sh
source "${REPO_ROOT}/cluster/muxi_60x8/muxi_runtime_env.sh"

OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required}
[[ "${GENOSARC_LAUNCHER_PREPARED:-0}" == 1 ]] || {
    echo "[FAIL] invoke run_muxi_acceptance_job.sh, not this internal runner"; exit 2;
}
[[ -d "${OUT_ROOT}" && -f "${OUT_ROOT}/launcher_started" ]] || {
    echo "[FAIL] launcher did not prepare OUT_ROOT: ${OUT_ROOT}"; exit 2;
}
[[ ! -e "${OUT_ROOT}/acceptance_started_epoch.txt" ]] || {
    echo "[FAIL] acceptance output contains prior run state: ${OUT_ROOT}"; exit 2;
}
exec > >(tee -a "${OUT_ROOT}/logs/acceptance.log") 2>&1
date +%s > "${OUT_ROOT}/acceptance_started_epoch.txt"

WHEEL=${WHEEL:-}
RELEASE_MANIFEST=${RELEASE_MANIFEST:-}
SOURCE_FASTA=${SOURCE_FASTA:-}
EXPECTED_SOURCE_SHA256=${EXPECTED_SOURCE_SHA256:-ed20dceeb315cffa2bc3de050d846eceefc552451fef741f0dd95b0149d10fce}
MODEL=${MODEL:-}
BASE_PYTHON=${BASE_PYTHON:-python}
RUNTIME_REQUIREMENTS=${RUNTIME_REQUIREMENTS:-${REPO_ROOT}/environments/muxi-c550-rc5-requirements.txt}
CHUNK_TIMEOUT_SECONDS=${CHUNK_TIMEOUT_SECONDS:-10800}
PHASE_STARTUP_TIMEOUT_SECONDS=${PHASE_STARTUP_TIMEOUT_SECONDS:-1800}
STALL_TIMEOUT_SECONDS=${STALL_TIMEOUT_SECONDS:-1800}
ROUNDTRIP_TIMEOUT_SECONDS=${ROUNDTRIP_TIMEOUT_SECONDS:-10800}
TERMINATION_GRACE_SECONDS=${TERMINATION_GRACE_SECONDS:-30}
BOOTSTRAP_TIMEOUT_SECONDS=${BOOTSTRAP_TIMEOUT_SECONDS:-600}
RUNTIME_INSTALL_TIMEOUT_SECONDS=${RUNTIME_INSTALL_TIMEOUT_SECONDS:-1800}

failure_phase=STARTING
write_state() {
    local state=$1
    local temporary=${OUT_ROOT}/.acceptance_state.txt.tmp.$$
    {
        echo "status=${state}"
        echo "phase=${failure_phase}"
        echo "host=$(hostname)"
        echo "pid=$$"
        echo "updated_at=$(date '+%F %T %Z')"
    } > "${temporary}"
    mv "${temporary}" "${OUT_ROOT}/acceptance_state.txt"
}
begin_phase() {
    failure_phase=$1
    write_state RUNNING
    echo "[ACCEPTANCE PHASE] phase=${failure_phase} time=$(date '+%F %T %Z')"
}
on_exit() {
    status=$?
    if (( status != 0 )); then
        reported_phase=${failure_phase}
        if [[ "${failure_phase}" == ROUNDTRIP && -f "${OUT_ROOT}/acceptance_state.txt" ]]; then
            nested_phase=$(awk -F= '$1 == "phase" {print $2; exit}' "${OUT_ROOT}/acceptance_state.txt")
            [[ -n "${nested_phase}" ]] && reported_phase=${nested_phase}
        fi
        failure_phase=${reported_phase}
        temporary=${OUT_ROOT}/.acceptance_failure.txt.tmp.$$
        {
            echo "status=FAIL"
            echo "phase=${failure_phase}"
            echo "exit_code=${status}"
            echo "host=$(hostname)"
            echo "ended_at=$(date '+%F %T %Z')"
        } > "${temporary}"
        mv "${temporary}" "${OUT_ROOT}/acceptance_failure.txt"
        write_state FAILED
    fi
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
write_state RUNNING
echo "[ACCEPTANCE START] host=$(hostname) time=$(date '+%F %T %Z')"

begin_phase VALIDATING_INPUTS
[[ -f "${WHEEL}" ]] || { echo "[FAIL] wheel not found: ${WHEEL}"; exit 2; }
[[ -f "${WHEEL}.sha256" ]] || { echo "[FAIL] wheel checksum sidecar not found: ${WHEEL}.sha256"; exit 2; }
[[ -f "${RELEASE_MANIFEST}" ]] || { echo "[FAIL] release manifest not found: ${RELEASE_MANIFEST}"; exit 2; }
[[ -f "${SOURCE_FASTA}" ]] || { echo "[FAIL] FASTA not found: ${SOURCE_FASTA}"; exit 2; }
[[ -d "${MODEL}" ]] || { echo "[FAIL] model not found: ${MODEL}"; exit 2; }
[[ -f "${RUNTIME_REQUIREMENTS}" ]] || {
    echo "[FAIL] runtime requirements not found: ${RUNTIME_REQUIREMENTS}"; exit 2;
}
command -v "${BASE_PYTHON}" >/dev/null 2>&1 || { echo "[FAIL] Python not found: ${BASE_PYTHON}"; exit 2; }
[[ -d "${REPO_ROOT}/.git" ]] || { echo "[FAIL] acceptance runner is not in a Git checkout"; exit 2; }

begin_phase VALIDATING_RELEASE
release_commit=$(timeout 30 "${BASE_PYTHON}" -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["git"]["commit"])' \
    "${RELEASE_MANIFEST}")
checkout_commit=$(timeout 30 git -c safe.directory="${REPO_ROOT}" \
    -C "${REPO_ROOT}" rev-parse HEAD)
[[ "${checkout_commit}" == "${release_commit}" ]] || {
    echo "[FAIL] checkout commit ${checkout_commit} != release commit ${release_commit}"; exit 2;
}
manifest_runtime_sha=$(timeout 30 "${BASE_PYTHON}" -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["runtime_environment"]["requirements_sha256"])' \
    "${RELEASE_MANIFEST}")
observed_runtime_sha=$(sha256sum "${RUNTIME_REQUIREMENTS}" | awk '{print $1}')
[[ "${observed_runtime_sha}" == "${manifest_runtime_sha}" ]] || {
    echo "[FAIL] runtime requirements SHA256 mismatch"; exit 2;
}
checkout_status=$(timeout 30 git -c safe.directory="${REPO_ROOT}" \
    -C "${REPO_ROOT}" status --porcelain=v1 --untracked-files=all)
[[ -z "${checkout_status}" ]] || { echo "[FAIL] acceptance runner checkout is not clean"; exit 2; }
(
    cd "$(dirname "${WHEEL}")"
    timeout 60 sha256sum -c "$(basename "${WHEEL}.sha256")"
)
cp "${RELEASE_MANIFEST}" "${OUT_ROOT}/release_manifest.json"
cp "${WHEEL}.sha256" "${OUT_ROOT}/"
cp "${RUNTIME_REQUIREMENTS}" "${OUT_ROOT}/runtime_requirements.txt"

begin_phase INSTALLING
timeout --signal=TERM --kill-after=30 "${BOOTSTRAP_TIMEOUT_SECONDS}" \
    "${BASE_PYTHON}" -m venv --system-site-packages "${OUT_ROOT}/venv"
GENOSARC_BIN=${OUT_ROOT}/venv/bin/genosarc
timeout --signal=TERM --kill-after=30 "${RUNTIME_INSTALL_TIMEOUT_SECONDS}" \
    "${OUT_ROOT}/venv/bin/python" -m pip install --disable-pip-version-check \
    --requirement "${RUNTIME_REQUIREMENTS}" \
    > "${OUT_ROOT}/logs/runtime_install.log" 2>&1
timeout --signal=TERM --kill-after=30 "${BOOTSTRAP_TIMEOUT_SECONDS}" \
    "${OUT_ROOT}/venv/bin/python" -m pip install --no-deps "${WHEEL}" \
    > "${OUT_ROOT}/logs/wheel_install.log" 2>&1
version=$(timeout 60 "${GENOSARC_BIN}" --version)
[[ "${version}" == "genosarc 1.0.0-rc5" ]] || {
    echo "[FAIL] unexpected installed version: ${version}"; exit 2;
}
timeout 120 "${OUT_ROOT}/venv/bin/python" - "${RUNTIME_REQUIREMENTS}" <<'PY'
import importlib.metadata
import pathlib
import sys

for raw in pathlib.Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    name, expected = line.split("==", 1)
    observed = importlib.metadata.version(name)
    if observed != expected:
        raise SystemExit(f"runtime package {name}=={expected} required, observed {observed}")
PY
timeout 120 "${OUT_ROOT}/venv/bin/python" -m pip freeze \
    > "${OUT_ROOT}/installed_packages.txt"

begin_phase GPU_PREFLIGHT
timeout --signal=TERM --kill-after=30 600 \
    "${GENOSARC_BIN}" check-runtime --expected-gpus 8 \
    --requirements "${RUNTIME_REQUIREMENTS}" \
    --output "${OUT_ROOT}/runtime_report.json" \
    > "${OUT_ROOT}/logs/runtime_check.log" 2>&1

begin_phase PREPARING
timeout --signal=TERM --kill-after=30 1800 \
    "${GENOSARC_BIN}" prepare-cluster --fasta "${SOURCE_FASTA}" \
    --out-root "${OUT_ROOT}" --chunk-size 27000000 --ranks 1 \
    --per-gpu-batch 320 --expected-source-sha256 "${EXPECTED_SOURCE_SHA256}" \
    > "${OUT_ROOT}/logs/prepare_cluster.log" 2>&1
timeout --signal=TERM --kill-after=30 1800 \
    "${GENOSARC_BIN}" fingerprint-model --model "${MODEL}" \
    --output "${OUT_ROOT}/model_provenance.json" \
    > "${OUT_ROOT}/logs/model_fingerprint.log" 2>&1

begin_phase ROUNDTRIP
timeout --signal=TERM --kill-after="${TERMINATION_GRACE_SECONDS}" "${ROUNDTRIP_TIMEOUT_SECONDS}" env \
    CHUNK_ID=0 OUT_ROOT="${OUT_ROOT}" SOURCE_FASTA="${SOURCE_FASTA}" MODEL="${MODEL}" \
    GENOSARC_BIN="${GENOSARC_BIN}" GPU_IDS=0,1,2,3,4,5,6,7 WORKERS=8 \
    GLOBAL_ABORT_FILE="${OUT_ROOT}/abort_requested.txt" \
    CHUNK_TIMEOUT_SECONDS="${CHUNK_TIMEOUT_SECONDS}" \
    PHASE_STARTUP_TIMEOUT_SECONDS="${PHASE_STARTUP_TIMEOUT_SECONDS}" \
    STALL_TIMEOUT_SECONDS="${STALL_TIMEOUT_SECONDS}" \
    KILL_GRACE_SECONDS="${TERMINATION_GRACE_SECONDS}" \
    SUPERVISOR_STATE_FILE="${OUT_ROOT}/acceptance_state.txt" \
    "${REPO_ROOT}/cluster/muxi_60x8/run_one_chunk.sh" 0

begin_phase ACCEPTANCE_SUMMARY
timeout --signal=TERM --kill-after=30 300 \
    "${GENOSARC_BIN}" summarize-acceptance --out-root "${OUT_ROOT}" \
    --release-manifest "${RELEASE_MANIFEST}" --wheel "${WHEEL}" \
    --chunk-id 0 --expected-bases 27000000 \
    > "${OUT_ROOT}/logs/acceptance_summary.log" 2>&1
cat "${OUT_ROOT}/acceptance_status.txt"
failure_phase=COMPLETE
write_state COMPLETE
echo "[ACCEPTANCE PASS] host=$(hostname) time=$(date '+%F %T %Z')"
