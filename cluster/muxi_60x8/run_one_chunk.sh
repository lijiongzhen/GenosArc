#!/bin/bash
set -uo pipefail

GENOSARC_BIN=${GENOSARC_BIN:-genosarc}
OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required}
MODEL=${MODEL:?MODEL is required}
SOURCE_FASTA=${SOURCE_FASTA:?SOURCE_FASTA is required}
CHUNK_ID=${CHUNK_ID:-${1:-}}
GLOBAL_ABORT_FILE=${GLOBAL_ABORT_FILE:-${OUT_ROOT}/abort_requested.txt}
CHUNK_TIMEOUT_SECONDS=${CHUNK_TIMEOUT_SECONDS:-14400}
SLICE_TIMEOUT_SECONDS=${SLICE_TIMEOUT_SECONDS:-1800}
VERIFY_TIMEOUT_SECONDS=${VERIFY_TIMEOUT_SECONDS:-300}
INDEX_TIMEOUT_SECONDS=${INDEX_TIMEOUT_SECONDS:-300}
PHASE_STARTUP_TIMEOUT_SECONDS=${PHASE_STARTUP_TIMEOUT_SECONDS:-1800}
STALL_TIMEOUT_SECONDS=${STALL_TIMEOUT_SECONDS:-1800}
WATCHDOG_POLL_SECONDS=${WATCHDOG_POLL_SECONDS:-10}
KILL_GRACE_SECONDS=${KILL_GRACE_SECONDS:-30}
ABORT_KILL_GRACE_SECONDS=${ABORT_KILL_GRACE_SECONDS:-10}
GPU_IDS=${GPU_IDS:-0,1,2,3,4,5,6,7}
WORKERS=${WORKERS:-8}
SUPERVISOR_STATE_FILE=${SUPERVISOR_STATE_FILE:-}

[[ "${CHUNK_ID}" =~ ^[0-9]+$ ]] || { echo "[FAIL] integer CHUNK_ID required"; exit 2; }
manifest=${OUT_ROOT}/chunk_manifest.tsv
manifest_row=$(awk -F '\t' -v id="${CHUNK_ID}" 'NR>1 && $1==id {print; exit}' "${manifest}")
[[ -n "${manifest_row}" ]] || { echo "[FAIL] chunk ${CHUNK_ID} absent from manifest"; exit 2; }
IFS=$'\t' read -r _ CONTIG _ START0 END0 LENGTH REGION _ SOURCE_FAI CHUNK_FASTA_REL CASE_DIR_REL <<< "${manifest_row}"
CHUNK_FASTA=${OUT_ROOT}/${CHUNK_FASTA_REL}
CASE_DIR=${OUT_ROOT}/${CASE_DIR_REL}
ARCHIVE=${CASE_DIR}/sample.gfarcb
DECODED=${CASE_DIR}/decoded.fa
mkdir -p "${CASE_DIR}" "$(dirname "${CHUNK_FASTA}")"
LOG=${CASE_DIR}/run.log
: > "${LOG}"

request_abort() {
    local reason=$1
    ( set -o noclobber; {
        echo "requested_at=$(date '+%F %T %Z')"
        echo "rank=${NODE_RANK:-unknown}"
        echo "chunk_id=${CHUNK_ID}"
        echo "reason=${reason}"
    } > "${GLOBAL_ABORT_FILE}" ) 2>/dev/null || true
}

write_supervisor_state() {
    local phase=$1
    [[ -n "${SUPERVISOR_STATE_FILE}" ]] || return 0
    local temporary=${SUPERVISOR_STATE_FILE}.tmp.$$
    {
        echo "status=RUNNING"
        echo "phase=${phase}"
        echo "host=$(hostname)"
        echo "pid=$$"
        echo "chunk_id=${CHUNK_ID}"
        echo "updated_at=$(date '+%F %T %Z')"
    } > "${temporary}"
    mv "${temporary}" "${SUPERVISOR_STATE_FILE}"
}

run_pid=""
watchdog_pid=""
LAST_RUN_FAILURE=""
cleanup() {
    [[ -n "${watchdog_pid}" ]] && kill "${watchdog_pid}" >/dev/null 2>&1 || true
    if [[ -n "${run_pid}" ]] && kill -0 "${run_pid}" >/dev/null 2>&1; then
        kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
        sleep 2
        kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

run_watched() {
    local phase=$1
    local structured_heartbeat=0
    local heartbeat_dir=""
    local hard_timeout=${CHUNK_TIMEOUT_SECONDS}
    case "${phase}" in
        slice) hard_timeout=${SLICE_TIMEOUT_SECONDS} ;;
        compress|decompress)
            structured_heartbeat=1
            heartbeat_dir=${CASE_DIR}/heartbeats/${phase}
            if [[ -d "${heartbeat_dir}" ]] \
                && find "${heartbeat_dir}" -maxdepth 1 -name 'worker_*.json' -type f -print -quit \
                    | grep -q .; then
                LAST_RUN_FAILURE=stale_heartbeat_directory
                echo "[WATCHDOG] phase=${phase} stale_heartbeat_directory=${heartbeat_dir}" | tee -a "${LOG}"
                return 2
            fi
            mkdir -p "${heartbeat_dir}"
            ;;
        verify_structure) hard_timeout=${VERIFY_TIMEOUT_SECONDS} ;;
        build_index) hard_timeout=${INDEX_TIMEOUT_SECONDS} ;;
    esac
    local watchdog_reason_file=${CASE_DIR}/.${phase}.watchdog_reason
    rm -f "${watchdog_reason_file}"
    shift
    case "${phase}" in
        slice) write_supervisor_state PREPARING ;;
        compress) write_supervisor_state ENCODING ;;
        decompress) write_supervisor_state DECODING ;;
        verify_structure) write_supervisor_state VERIFYING ;;
        build_index) write_supervisor_state INDEXING ;;
    esac
    echo "[PHASE START] phase=${phase} chunk=${CHUNK_ID} time=$(date '+%F %T %Z')" | tee -a "${LOG}"
    if (( structured_heartbeat == 1 )); then
        setsid timeout --signal=TERM --kill-after="${KILL_GRACE_SECONDS}" \
            "${hard_timeout}" env GENOSARC_HEARTBEAT_DIR="${heartbeat_dir}" \
            "$@" >> "${LOG}" 2>&1 &
    else
        setsid timeout --signal=TERM --kill-after="${KILL_GRACE_SECONDS}" \
            "${hard_timeout}" "$@" >> "${LOG}" 2>&1 &
    fi
    run_pid=$!
    (
        declare -A heartbeat_signatures=()
        declare -A heartbeat_last_change=()
        declare -A heartbeat_completed=()
        signature=$(stat -c '%s:%Y' "${LOG}" 2>/dev/null || echo missing)
        last_progress=${SECONDS}
        phase_started=${SECONDS}
        ready=0
        for ((worker_id = 0; worker_id < WORKERS; worker_id++)); do
            heartbeat_last_change[${worker_id}]=${SECONDS}
            heartbeat_completed[${worker_id}]=0
        done
        while kill -0 "${run_pid}" >/dev/null 2>&1; do
            sleep "${WATCHDOG_POLL_SECONDS}"
            if [[ -f "${GLOBAL_ABORT_FILE}" ]]; then
                echo global_abort > "${watchdog_reason_file}"
                kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                sleep "${ABORT_KILL_GRACE_SECONDS}"
                kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                exit 99
            fi

            if (( structured_heartbeat == 1 )); then
                ready_count=0
                failed_worker=""
                stalled_worker=""
                for ((worker_id = 0; worker_id < WORKERS; worker_id++)); do
                    heartbeat_file=$(printf '%s/worker_%03d.json' "${heartbeat_dir}" "${worker_id}")
                    [[ -f "${heartbeat_file}" ]] || continue
                    current_signature=$(sha256sum "${heartbeat_file}" 2>/dev/null | awk '{print $1}')
                    if [[ -n "${current_signature}" \
                        && "${current_signature}" != "${heartbeat_signatures[${worker_id}]:-}" ]]; then
                        heartbeat_signatures[${worker_id}]=${current_signature}
                        heartbeat_last_change[${worker_id}]=${SECONDS}
                    fi
                    event=$(awk -F '"' '$2 == "event" {print $4; exit}' "${heartbeat_file}")
                    case "${event}" in
                        wave_complete|worker_complete) ((ready_count += 1)) ;;
                    esac
                    if [[ "${event}" == worker_complete ]]; then
                        heartbeat_completed[${worker_id}]=1
                    elif [[ "${event}" == worker_failed ]]; then
                        failed_worker=${worker_id}
                    elif (( ready == 1 \
                        && SECONDS - heartbeat_last_change[${worker_id}] >= STALL_TIMEOUT_SECONDS )); then
                        stalled_worker=${worker_id}
                    fi
                done
                if [[ -n "${failed_worker}" ]]; then
                    echo "worker_${failed_worker}_reported_failure" > "${watchdog_reason_file}"
                    echo "[WATCHDOG] phase=${phase} worker=${failed_worker} event=worker_failed" >> "${LOG}"
                    kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                    sleep "${KILL_GRACE_SECONDS}"
                    kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                    exit 1
                fi
                if (( ready == 0 && ready_count >= WORKERS )); then
                    ready=1
                    echo "[WATCHDOG READY] phase=${phase} heartbeats=${ready_count}/${WORKERS}" >> "${LOG}"
                elif (( ready == 0 && SECONDS - phase_started >= PHASE_STARTUP_TIMEOUT_SECONDS )); then
                    echo startup_timeout > "${watchdog_reason_file}"
                    echo "[WATCHDOG] phase=${phase} first_wave_timeout=${PHASE_STARTUP_TIMEOUT_SECONDS}s heartbeats=${ready_count}/${WORKERS}" >> "${LOG}"
                    kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                    sleep "${KILL_GRACE_SECONDS}"
                    kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                    exit 125
                fi
                if [[ -n "${stalled_worker}" ]]; then
                    echo "worker_${stalled_worker}_no_progress_timeout" > "${watchdog_reason_file}"
                    echo "[WATCHDOG] phase=${phase} worker=${stalled_worker} stalled=${STALL_TIMEOUT_SECONDS}s" >> "${LOG}"
                    kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                    sleep "${KILL_GRACE_SECONDS}"
                    kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                    exit 124
                fi
            else
                current=$(stat -c '%s:%Y' "${LOG}" 2>/dev/null || echo missing)
                if [[ "${current}" != "${signature}" ]]; then
                    signature=${current}
                    last_progress=${SECONDS}
                elif (( SECONDS - last_progress >= STALL_TIMEOUT_SECONDS )); then
                    echo no_progress_timeout > "${watchdog_reason_file}"
                    echo "[WATCHDOG] phase=${phase} stalled=${STALL_TIMEOUT_SECONDS}s" >> "${LOG}"
                    kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                    sleep "${KILL_GRACE_SECONDS}"
                    kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                    exit 124
                fi
            fi
        done
    ) &
    watchdog_pid=$!
    wait "${run_pid}"
    local status=$?
    kill "${watchdog_pid}" >/dev/null 2>&1 || true
    wait "${watchdog_pid}" >/dev/null 2>&1 || true
    run_pid=""
    watchdog_pid=""
    LAST_RUN_FAILURE=""
    if [[ -f "${watchdog_reason_file}" ]]; then
        LAST_RUN_FAILURE=$(<"${watchdog_reason_file}")
        rm -f "${watchdog_reason_file}"
        case "${LAST_RUN_FAILURE}" in
            global_abort) status=99 ;;
            worker_*_reported_failure) status=1 ;;
            *) status=124 ;;
        esac
    elif (( status == 124 )); then
        LAST_RUN_FAILURE=phase_hard_timeout
    fi
    echo "[PHASE END] phase=${phase} chunk=${CHUNK_ID} status=${status}" | tee -a "${LOG}"
    return "${status}"
}

status=0
reason=ok
if [[ -f "${GLOBAL_ABORT_FILE}" ]]; then
    status=99
    reason=global_abort_before_start
fi
if (( status == 0 )); then
    run_watched slice "${GENOSARC_BIN}" slice-fasta \
        --fasta "${SOURCE_FASTA}" --fai "${SOURCE_FAI}" --contig "${CONTIG}" \
        --start0 "${START0}" --end0 "${END0}" --output "${CHUNK_FASTA}"
    status=$?
    (( status == 0 )) || reason=${LAST_RUN_FAILURE:-slice_failed}
fi
if (( status == 0 )); then
    run_watched compress "${GENOSARC_BIN}" compress \
        --model "${MODEL}" --input "${CHUNK_FASTA}" --output "${ARCHIVE}" \
        --model-provenance "${OUT_ROOT}/model_provenance.json" \
        --workers "${WORKERS}" --gpu-ids "${GPU_IDS}" --per-gpu-batch 320 \
        --dtype bf16 --deterministic --strict-deterministic
    status=$?
    (( status == 0 )) || reason=${LAST_RUN_FAILURE:-compress_failed}
fi
if (( status == 0 )); then
    run_watched decompress "${GENOSARC_BIN}" decompress \
        --model "${MODEL}" --input "${ARCHIVE}" --output "${DECODED}" \
        --gpu-ids "${GPU_IDS}" --dtype bf16
    status=$?
    (( status == 0 )) || reason=${LAST_RUN_FAILURE:-decompress_failed}
fi
if (( status == 0 )) && ! cmp -s "${CHUNK_FASTA}" "${DECODED}"; then
    status=1
    reason=roundtrip_mismatch
fi
if (( status == 0 )); then
    run_watched verify_structure "${GENOSARC_BIN}" verify \
        --archive "${ARCHIVE}" --structural-only
    status=$?
    (( status == 0 )) || reason=${LAST_RUN_FAILURE:-archive_verify_failed}
fi
if (( status == 0 )); then
    run_watched build_index "${GENOSARC_BIN}" build-chunk-index \
        --archive "${ARCHIVE}" --chunk-fasta "${CHUNK_FASTA}" --contig "${CONTIG}" \
        --chunk-start0 "${START0}" --chunk-end0 "${END0}" --out-dir "${CASE_DIR}"
    status=$?
    (( status == 0 )) || reason=${LAST_RUN_FAILURE:-index_failed}
fi

if (( status == 0 )) && [[ -f "${GLOBAL_ABORT_FILE}" ]]; then
    status=99
    reason=global_abort_observed
fi
status_tmp=${CASE_DIR}/.case_status.txt.tmp.$$
{
    echo "status=${status}"
    echo "reason=${reason}"
    echo "roundtrip_ok=$([[ ${status} -eq 0 ]] && echo true || echo false)"
    echo "chunk_id=${CHUNK_ID}"
    echo "contig=${CONTIG}"
    echo "start0=${START0}"
    echo "end0=${END0}"
    echo "length=${LENGTH}"
    echo "ended_at=$(date '+%F %T %Z')"
} > "${status_tmp}"
mv "${status_tmp}" "${CASE_DIR}/case_status.txt"
if (( status != 0 )) && [[ "${reason}" != global_abort* ]]; then
    request_abort "chunk_${CHUNK_ID}_${reason}"
fi
echo "[CHUNK END] chunk=${CHUNK_ID} status=${status} reason=${reason}"
exit "${status}"
