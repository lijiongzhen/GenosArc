#!/bin/bash
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=muxi_runtime_env.sh
source "${SCRIPT_DIR}/muxi_runtime_env.sh"

GENOSARC_BIN=${GENOSARC_BIN:-genosarc}
SOURCE_FASTA=${SOURCE_FASTA:?SOURCE_FASTA is required}
MODEL=${MODEL:?MODEL is required}
RUNTIME_REQUIREMENTS=${RUNTIME_REQUIREMENTS:-${REPO_ROOT}/environments/muxi-c550-rc5-requirements.txt}
OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required and must be new}
EXPECTED_SOURCE_SHA256=${EXPECTED_SOURCE_SHA256:-}
ALLOCATION_WORKERS=${ALLOCATION_WORKERS:-60}
GPUS_PER_WORKER=${GPUS_PER_WORKER:-8}
CHUNK_SIZE=${CHUNK_SIZE:-27000000}
GPU_IDS=${GPU_IDS:-0,1,2,3,4,5,6,7}
WORKERS=${WORKERS:-8}
GLOBAL_ABORT_FILE=${GLOBAL_ABORT_FILE:-${OUT_ROOT}/abort_requested.txt}
PREFLIGHT_TIMEOUT_SECONDS=${PREFLIGHT_TIMEOUT_SECONDS:-300}
PREFLIGHT_BARRIER_TIMEOUT_SECONDS=${PREFLIGHT_BARRIER_TIMEOUT_SECONDS:-900}
GLOBAL_TIMEOUT_SECONDS=${GLOBAL_TIMEOUT_SECONDS:-36000}
FINAL_POLL_SECONDS=${FINAL_POLL_SECONDS:-30}

is_int() { [[ "${1:-}" =~ ^[0-9]+$ ]]; }
detect_rank() {
    local name value host
    for name in RANK THIS_NODE_RANK NODE_RANK GROUP_RANK VC_TASK_INDEX VC_WORKER_ID OMPI_COMM_WORLD_RANK SLURM_NODEID; do
        value=${!name:-}
        if is_int "${value}"; then echo "${value}"; return; fi
    done
    host=${HOSTNAME:-$(hostname)}
    if [[ "${host}" =~ -([0-9]+)$ ]]; then echo "${BASH_REMATCH[1]}"; return; fi
    echo invalid
}

command -v "${GENOSARC_BIN}" >/dev/null 2>&1 || {
    echo "[FAIL] installed genosarc executable is not on PATH: ${GENOSARC_BIN}"; exit 2;
}
[[ -f "${RUNTIME_REQUIREMENTS}" ]] || {
    echo "[FAIL] runtime requirements not found: ${RUNTIME_REQUIREMENTS}"; exit 2;
}
version=$(${GENOSARC_BIN} --version 2>&1) || exit $?
[[ "${version}" == "genosarc 1.0.0-rc5" ]] || {
    echo "[FAIL] v1.0.0-rc5 is required, observed: ${version}"; exit 2;
}
[[ "${ALLOCATION_WORKERS}" == "60" && "${GPUS_PER_WORKER}" == "8" \
    && "${WORKERS}" == "8" && "${GPU_IDS}" == "0,1,2,3,4,5,6,7" ]] || {
    echo "[FAIL] this launcher requires 60 ranks x 8 local GPUs"; exit 2;
}
NODE_RANK=$(detect_rank)
if ! is_int "${NODE_RANK}" || (( NODE_RANK >= ALLOCATION_WORKERS )); then
    echo "[FAIL] cannot resolve an active rank in 0..$((ALLOCATION_WORKERS - 1)): ${NODE_RANK}"
    exit 2
fi
if is_int "${WORLD_SIZE:-}" && (( WORLD_SIZE != ALLOCATION_WORKERS )); then
    echo "[FAIL] WORLD_SIZE=${WORLD_SIZE} != ${ALLOCATION_WORKERS}"
    exit 2
fi
export NODE_RANK

mkdir -p "${OUT_ROOT}/logs" "${OUT_ROOT}/rank_registry" \
    "${OUT_ROOT}/preflight_ok" "${OUT_ROOT}/worker_status" \
    "${OUT_ROOT}/runtime_reports"
rank_tag=$(printf '%03d' "${NODE_RANK}")
exec > >(tee -a "${OUT_ROOT}/logs/rank${rank_tag}.log") 2>&1
echo "[RANK START] rank=${NODE_RANK} host=$(hostname) time=$(date '+%F %T %Z') version=${version}"

worker_status=1
worker_phase=start
failure_reason=not_completed
worker_status_written=0
CHUNKS=()

request_abort() {
    local reason=$1
    ( set -o noclobber; {
        echo "requested_at=$(date '+%F %T %Z')"
        echo "rank=${NODE_RANK}"
        echo "host=$(hostname)"
        echo "phase=${worker_phase}"
        echo "reason=${reason}"
    } > "${GLOBAL_ABORT_FILE}" ) 2>/dev/null || true
}

write_worker_status() {
    local temporary=${OUT_ROOT}/worker_status/.rank${rank_tag}.status.tmp.$$
    {
        echo "status=${worker_status}"
        echo "rank=${NODE_RANK}"
        echo "host=$(hostname)"
        echo "phase=${worker_phase}"
        echo "failure_reason=${failure_reason}"
        echo "chunks=${CHUNKS[*]:-}"
        echo "ended_at=$(date '+%F %T %Z')"
    } > "${temporary}"
    mv "${temporary}" "${OUT_ROOT}/worker_status/rank${rank_tag}.status"
    worker_status_written=1
}

on_exit() {
    local status=$?
    if (( worker_status_written == 0 )); then
        worker_status=1
        failure_reason=${failure_reason:-unhandled_exit_${status}}
        request_abort "${failure_reason}"
        write_worker_status || true
    fi
}
trap on_exit EXIT

abort_rank() {
    failure_reason=$1
    worker_phase=failed
    worker_status=1
    request_abort "${failure_reason}"
    write_worker_status
    echo "[RANK FAIL] rank=${NODE_RANK} reason=${failure_reason}"
    exit "${2:-1}"
}

registration=${OUT_ROOT}/rank_registry/rank${rank_tag}.txt
if ! ( set -o noclobber; {
    echo "rank=${NODE_RANK}"
    echo "host=$(hostname)"
    echo "pid=$$"
    echo "registered_at=$(date '+%F %T %Z')"
} > "${registration}" ) 2>/dev/null; then
    abort_rank duplicate_or_stale_rank_${NODE_RANK} 2
fi

worker_phase=prepare_plan
if (( NODE_RANK == 0 )); then
    if [[ -f "${OUT_ROOT}/plan.ready" || -f "${OUT_ROOT}/completion_status.json" \
        || -f "${OUT_ROOT}/chunk_manifest.tsv" || -f "${GLOBAL_ABORT_FILE}" ]]; then
        abort_rank output_root_contains_prior_run_state 2
    fi
    date +%s > "${OUT_ROOT}/job_started_epoch.txt"
    prepare_args=(--fasta "${SOURCE_FASTA}" --out-root "${OUT_ROOT}" \
        --chunk-size "${CHUNK_SIZE}" --ranks "${ALLOCATION_WORKERS}" --per-gpu-batch 320)
    [[ -n "${EXPECTED_SOURCE_SHA256}" ]] && prepare_args+=(--expected-source-sha256 "${EXPECTED_SOURCE_SHA256}")
    timeout --signal=TERM --kill-after=30 1800 \
        "${GENOSARC_BIN}" prepare-cluster "${prepare_args[@]}" \
        > "${OUT_ROOT}/logs/prepare_cluster.log" 2>&1 \
        || abort_rank prepare_cluster_failed $?
    timeout --signal=TERM --kill-after=30 1800 \
        "${GENOSARC_BIN}" fingerprint-model --model "${MODEL}" \
        --output "${OUT_ROOT}/model_provenance.json" \
        > "${OUT_ROOT}/logs/model_fingerprint.log" 2>&1 \
        || abort_rank model_fingerprint_failed $?
    touch "${OUT_ROOT}/plan.ready"
else
    plan_wait=${SECONDS}
    while [[ ! -f "${OUT_ROOT}/plan.ready" ]]; do
        [[ -f "${GLOBAL_ABORT_FILE}" ]] && abort_rank global_abort_while_waiting_for_plan 99
        (( SECONDS - plan_wait < PREFLIGHT_BARRIER_TIMEOUT_SECONDS )) \
            || abort_rank plan_timeout 124
        sleep 2
    done
fi

worker_phase=preflight
timeout --signal=TERM --kill-after=30 "${PREFLIGHT_TIMEOUT_SECONDS}" \
    "${GENOSARC_BIN}" check-runtime --expected-gpus "${GPUS_PER_WORKER}" \
    --requirements "${RUNTIME_REQUIREMENTS}" \
    --output "${OUT_ROOT}/runtime_reports/rank${rank_tag}.json" \
    || abort_rank gpu_preflight_failed $?
preflight_tmp=${OUT_ROOT}/preflight_ok/.rank${rank_tag}.status.tmp.$$
echo "status=0" > "${preflight_tmp}"
mv "${preflight_tmp}" "${OUT_ROOT}/preflight_ok/rank${rank_tag}.status"

worker_phase=preflight_barrier
barrier_start=${SECONDS}
while true; do
    [[ -f "${GLOBAL_ABORT_FILE}" ]] && abort_rank global_abort_at_preflight_barrier 99
    count=$(find "${OUT_ROOT}/preflight_ok" -maxdepth 1 -name 'rank*.status' -type f | wc -l)
    (( count == ALLOCATION_WORKERS )) && break
    (( SECONDS - barrier_start < PREFLIGHT_BARRIER_TIMEOUT_SECONDS )) \
        || abort_rank preflight_barrier_timeout_${count}_of_${ALLOCATION_WORKERS} 124
    sleep 2
done
echo "[BARRIER PASS] ranks=${count}/${ALLOCATION_WORKERS}"

mapfile -t CHUNKS < <(
    awk -F '\t' -v rank="${NODE_RANK}" 'NR>1 && $1==rank {print $3}' \
        "${OUT_ROOT}/worker_assignment.tsv"
)
echo "[ASSIGNMENT] rank=${NODE_RANK} chunks=${CHUNKS[*]:-none}"
worker_phase=running_chunks
worker_status=0
failure_reason=none
for chunk_id in "${CHUNKS[@]}"; do
    if [[ -f "${GLOBAL_ABORT_FILE}" ]]; then
        worker_status=1
        failure_reason=global_abort_seen
        break
    fi
    CHUNK_ID=${chunk_id} OUT_ROOT=${OUT_ROOT} SOURCE_FASTA=${SOURCE_FASTA} MODEL=${MODEL} \
        GENOSARC_BIN=${GENOSARC_BIN} GPU_IDS=${GPU_IDS} WORKERS=${WORKERS} \
        GLOBAL_ABORT_FILE=${GLOBAL_ABORT_FILE} \
        "${SCRIPT_DIR}/run_one_chunk.sh" "${chunk_id}"
    chunk_status=$?
    if (( chunk_status != 0 )); then
        worker_status=1
        failure_reason=chunk_${chunk_id}_failed_${chunk_status}
        request_abort "${failure_reason}"
        break
    fi
done

worker_phase=chunks_finished
write_worker_status
if (( NODE_RANK != 0 )); then
    exit "${worker_status}"
fi

worker_phase=final_wait
wait_start=${SECONDS}
while true; do
    worker_count=$(find "${OUT_ROOT}/worker_status" -maxdepth 1 -name 'rank*.status' -type f | wc -l)
    echo "[FINAL WAIT] workers=${worker_count}/${ALLOCATION_WORKERS} elapsed=$((SECONDS - wait_start))s"
    [[ -f "${GLOBAL_ABORT_FILE}" ]] && break
    (( worker_count >= ALLOCATION_WORKERS )) && break
    (( SECONDS - wait_start < GLOBAL_TIMEOUT_SECONDS )) || {
        request_abort global_completion_timeout
        break
    }
    sleep "${FINAL_POLL_SECONDS}"
done

final_status=0
if [[ ! -f "${GLOBAL_ABORT_FILE}" ]] && (( worker_count == ALLOCATION_WORKERS )); then
    if sha256sum -c "${OUT_ROOT}/source_fasta.sha256" \
        > "${OUT_ROOT}/logs/source_fasta_final.log" 2>&1; then
        echo "status=PASS" > "${OUT_ROOT}/source_fasta_final_status.txt"
    else
        echo "status=FAIL" > "${OUT_ROOT}/source_fasta_final_status.txt"
        final_status=1
    fi
    timeout --signal=TERM --kill-after=30 1800 \
        "${GENOSARC_BIN}" fingerprint-model --model "${MODEL}" \
        --output "${OUT_ROOT}/model_provenance_final.json" \
        > "${OUT_ROOT}/logs/model_fingerprint_final.log" 2>&1 || final_status=$?
    "${GENOSARC_BIN}" build-global-index --out-root "${OUT_ROOT}" \
        > "${OUT_ROOT}/logs/build_global_index.log" 2>&1 || final_status=$?
    if (( final_status == 0 )); then
        "${GENOSARC_BIN}" validate-index "${OUT_ROOT}/whole_genome_coordinate_index.json" \
            > "${OUT_ROOT}/logs/validate_global_index.log" 2>&1 || final_status=$?
    fi
    if (( final_status == 0 )); then
        timeout --signal=TERM --kill-after=30 "${ASSEMBLY_TIMEOUT_SECONDS:-1800}" \
            "${GENOSARC_BIN}" assemble-fasta --layout "${OUT_ROOT}/source_layout.json" \
            --chunks-root "${OUT_ROOT}" --output "${OUT_ROOT}/whole_genome_restored.fa" \
            --report "${OUT_ROOT}/whole_file_assembly.json" --reference "${SOURCE_FASTA}" \
            > "${OUT_ROOT}/logs/whole_file_assembly.log" 2>&1 || final_status=$?
    fi
else
    final_status=1
fi
"${GENOSARC_BIN}" summarize-cluster --out-root "${OUT_ROOT}" \
    --expected-ranks "${ALLOCATION_WORKERS}" \
    > "${OUT_ROOT}/logs/summarize_cluster.log" 2>&1 || final_status=$?
cat "${OUT_ROOT}/completion_status.txt" 2>/dev/null || true
worker_status_written=1
exit "${final_status}"
