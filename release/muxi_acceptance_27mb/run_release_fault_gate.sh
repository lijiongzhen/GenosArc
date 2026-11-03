#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=../../cluster/muxi_60x8/muxi_runtime_env.sh
source "${REPO_ROOT}/cluster/muxi_60x8/muxi_runtime_env.sh"

OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required and must be new}
WHEEL=${WHEEL:?WHEEL is required}
BASE_PYTHON=${BASE_PYTHON:-python}
RUNTIME_REQUIREMENTS=${RUNTIME_REQUIREMENTS:-${REPO_ROOT}/environments/muxi-c550-rc5-requirements.txt}
[[ ! -e "${OUT_ROOT}" ]] || { echo "[FAIL] OUT_ROOT must be new: ${OUT_ROOT}"; exit 2; }
[[ -f "${WHEEL}" ]] || { echo "[FAIL] wheel not found: ${WHEEL}"; exit 2; }
[[ -f "${WHEEL}.sha256" ]] || { echo "[FAIL] wheel checksum sidecar not found"; exit 2; }
[[ -f "${RUNTIME_REQUIREMENTS}" ]] || {
    echo "[FAIL] runtime requirements not found: ${RUNTIME_REQUIREMENTS}"; exit 2;
}
mkdir -p "${OUT_ROOT}/logs" "${OUT_ROOT}/fixtures"
exec > >(tee -a "${OUT_ROOT}/logs/fault_gate.log") 2>&1

failure_case=bootstrap
on_exit() {
    status=$?
    if (( status != 0 )); then
        {
            echo "status=FAIL"
            echo "case=${failure_case}"
            echo "exit_code=${status}"
            echo "host=$(hostname)"
            echo "ended_at=$(date '+%F %T %Z')"
        } > "${OUT_ROOT}/fault_gate_failure.txt"
    fi
}
trap on_exit EXIT

echo "[FAULT GATE START] host=$(hostname) time=$(date '+%F %T %Z')"
(
    cd "$(dirname "${WHEEL}")"
    sha256sum -c "$(basename "${WHEEL}.sha256")"
)
timeout --signal=TERM --kill-after=30 600 \
    "${BASE_PYTHON}" -m venv --system-site-packages "${OUT_ROOT}/venv"
timeout --signal=TERM --kill-after=30 1800 \
    "${OUT_ROOT}/venv/bin/python" -m pip install --disable-pip-version-check \
    --requirement "${RUNTIME_REQUIREMENTS}" \
    > "${OUT_ROOT}/logs/runtime_install.log" 2>&1
timeout --signal=TERM --kill-after=30 600 \
    "${OUT_ROOT}/venv/bin/python" -m pip install --no-deps "${WHEEL}" \
    > "${OUT_ROOT}/logs/install.log" 2>&1
GENOSARC_BIN=${OUT_ROOT}/venv/bin/genosarc
version=$(timeout 60 "${GENOSARC_BIN}" --version)
[[ "${version}" == "genosarc 1.0.0-rc5" ]] || {
    echo "[FAIL] unexpected installed version: ${version}"; exit 2;
}

failure_case=wrong_model_path
set +e
timeout --signal=TERM --kill-after=2 30 \
    "${GENOSARC_BIN}" fingerprint-model \
    --model "${OUT_ROOT}/fixtures/does-not-exist" \
    --output "${OUT_ROOT}/fixtures/wrong-model.json" \
    > "${OUT_ROOT}/logs/wrong_model_path.log" 2>&1
status=$?
set -e
(( status != 0 && status != 124 )) \
    && grep -q 'model directory does not exist' "${OUT_ROOT}/logs/wrong_model_path.log" \
    || { echo "[FAIL] wrong model path was not rejected cleanly"; exit 1; }
echo "[FAULT PASS] case=${failure_case} status=${status}"

failure_case=insufficient_gpu_count
set +e
timeout --signal=TERM --kill-after=30 600 \
    "${GENOSARC_BIN}" check-runtime --expected-gpus 9 \
    > "${OUT_ROOT}/logs/insufficient_gpu_count.log" 2>&1
status=$?
set -e
(( status != 0 && status != 124 )) \
    && grep -q 'expected 9 visible GPUs, observed 8' "${OUT_ROOT}/logs/insufficient_gpu_count.log" \
    || { echo "[FAIL] expected the eight-GPU node to reject expected-gpus=9"; exit 1; }
echo "[FAULT PASS] case=${failure_case} status=${status}"

failure_case=gpu_api_hang
gpu_hang_core=${OUT_ROOT}/fixtures/gpu_api_hang.sh
apply_gpu_hang_fixture() {
    {
        echo '#!/bin/bash'
        echo "echo '[RUNTIME CHECK] stage=gpu_begin gpu=0'"
        echo "trap '' TERM"
        echo 'sleep 60'
    } > "${gpu_hang_core}"
    chmod +x "${gpu_hang_core}"
}
apply_gpu_hang_fixture
set +e
OUT_ROOT=${OUT_ROOT}/gpu_api_hang_job \
ACCEPTANCE_CORE=${gpu_hang_core} \
ACCEPTANCE_TOTAL_TIMEOUT_SECONDS=3 TERMINATION_GRACE_SECONDS=2 LAUNCHER_POLL_SECONDS=1 \
    "${SCRIPT_DIR}/run_muxi_acceptance_job.sh" \
    > "${OUT_ROOT}/logs/gpu_api_hang.log" 2>&1
status=$?
set -e
(( status == 124 )) \
    && grep -q '"process_group_reaped": "true"' "${OUT_ROOT}/gpu_api_hang_job/failure_status.json" \
    || { echo "[FAIL] simulated GPU API hang was not cleaned up"; exit 1; }
echo "[FAULT PASS] case=${failure_case} status=${status}"

make_watchdog_fixture() {
    local root=$1
    local mode=$2
    mkdir -p "${root}"
    printf '>chr1\nACGT\n' > "${root}/source.fa"
    printf 'chr1\t4\t6\t4\t5\n' > "${root}/source.fai"
    {
        printf 'chunk_id\tcontig\tcontig_length\tstart0\tend0\tlength\tregion\tsource_fasta\tsource_fai\tchunk_fasta\tcase_dir\n'
        printf '0\tchr1\t4\t0\t4\t4\tchr1:1-4\tsource.fa\t%s/source.fai\tchunks/chunk.fa\tcases/chunk\n' "${root}"
    } > "${root}/chunk_manifest.tsv"
    fake_cli=${root}/fake_genosarc.sh
    {
        echo '#!/bin/bash'
        echo 'set -u'
        echo 'command=$1; shift'
        echo 'if [[ "${command}" == slice-fasta ]]; then'
        echo '  while (( $# )); do [[ "$1" == --output ]] && { shift; output=$1; }; shift; done'
        echo '  mkdir -p "$(dirname "${output}")"; printf ">chr1:1-4\\nACGT\\n" > "${output}"; exit 0'
        echo 'fi'
        echo 'if [[ "${command}" == compress ]]; then'
        echo '  for worker in 0 1 2 3 4 5 6 7; do'
        echo '    file=$(printf "%s/worker_%03d.json" "${GENOSARC_HEARTBEAT_DIR}" "${worker}")'
        if [[ "${mode}" == model_load ]]; then
            echo '    printf "{\\\"event\\\": \\\"model_load_start\\\"}\\n" > "${file}"'
        else
            echo '    printf "{\\\"event\\\": \\\"wave_complete\\\"}\\n" > "${file}"'
        fi
        echo '  done'
        echo "  trap '' TERM; sleep 60"
        echo 'fi'
        echo 'exit 0'
    } > "${fake_cli}"
    chmod +x "${fake_cli}"
}

run_watchdog_fault() {
    local name=$1
    local mode=$2
    local expected_reason=$3
    local case_root=${OUT_ROOT}/${name}
    make_watchdog_fixture "${case_root}" "${mode}"
    set +e
    env GENOSARC_BIN="${case_root}/fake_genosarc.sh" OUT_ROOT="${case_root}" \
        MODEL="${case_root}/model" SOURCE_FASTA="${case_root}/source.fa" CHUNK_ID=0 \
        CHUNK_TIMEOUT_SECONDS=30 PHASE_STARTUP_TIMEOUT_SECONDS=3 \
        STALL_TIMEOUT_SECONDS=3 WATCHDOG_POLL_SECONDS=1 KILL_GRACE_SECONDS=1 \
        ABORT_KILL_GRACE_SECONDS=1 \
        "${REPO_ROOT}/cluster/muxi_60x8/run_one_chunk.sh" 0 \
        > "${OUT_ROOT}/logs/${name}.log" 2>&1
    local status=$?
    set -e
    (( status != 0 )) \
        && grep -q "reason=${expected_reason}" "${case_root}/cases/chunk/case_status.txt" \
        || { echo "[FAIL] ${name} did not produce ${expected_reason}"; exit 1; }
    echo "[FAULT PASS] case=${name} status=${status} reason=${expected_reason}"
}

failure_case=model_load_hang
run_watchdog_fault model_load_hang model_load startup_timeout
failure_case=wave_midrun_hang
run_watchdog_fault wave_midrun_hang wave worker_7_no_progress_timeout

failure_case=complete
{
    echo "status=PASS"
    echo "release=1.0.0-rc5"
    echo "cases=5"
    echo "host=$(hostname)"
    echo "completed_at=$(date '+%F %T %Z')"
} > "${OUT_ROOT}/fault_gate_status.txt"
echo "[FAULT GATE PASS] cases=5 time=$(date '+%F %T %Z')"
