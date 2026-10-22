#!/bin/bash
set -uo pipefail

GENOSARC_BIN=${GENOSARC_BIN:-genosarc}
OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required}
MODEL=${MODEL:?MODEL is required}
SOURCE_FASTA=${SOURCE_FASTA:?SOURCE_FASTA is required}
CHUNK_ID=${CHUNK_ID:-${1:-}}
GLOBAL_ABORT_FILE=${GLOBAL_ABORT_FILE:-${OUT_ROOT}/abort_requested.txt}
CHUNK_TIMEOUT_SECONDS=${CHUNK_TIMEOUT_SECONDS:-14400}
PHASE_STARTUP_TIMEOUT_SECONDS=${PHASE_STARTUP_TIMEOUT_SECONDS:-1800}
STALL_TIMEOUT_SECONDS=${STALL_TIMEOUT_SECONDS:-1800}
WATCHDOG_POLL_SECONDS=${WATCHDOG_POLL_SECONDS:-10}
KILL_GRACE_SECONDS=${KILL_GRACE_SECONDS:-60}
ABORT_KILL_GRACE_SECONDS=${ABORT_KILL_GRACE_SECONDS:-10}
GPU_IDS=${GPU_IDS:-0,1,2,3,4,5,6,7}
WORKERS=${WORKERS:-8}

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
    local readiness_pattern=""
    case "${phase}" in
        compress) readiness_pattern="[MGPU_ENCODE_WAVE]" ;;
        decompress) readiness_pattern="[MGPU_DECODE_WAVE]" ;;
    esac
    local watchdog_reason_file=${CASE_DIR}/.${phase}.watchdog_reason
    rm -f "${watchdog_reason_file}"
    shift
    echo "[PHASE START] phase=${phase} chunk=${CHUNK_ID} time=$(date '+%F %T %Z')" | tee -a "${LOG}"
    setsid timeout --signal=TERM --kill-after="${KILL_GRACE_SECONDS}" \
        "${CHUNK_TIMEOUT_SECONDS}" "$@" >> "${LOG}" 2>&1 &
    run_pid=$!
    (
        signature=$(stat -c '%s:%Y' "${LOG}" 2>/dev/null || echo missing)
        last_progress=${SECONDS}
        phase_started=${SECONDS}
        ready=0
        while kill -0 "${run_pid}" >/dev/null 2>&1; do
            sleep "${WATCHDOG_POLL_SECONDS}"
            if [[ -f "${GLOBAL_ABORT_FILE}" ]]; then
                echo global_abort > "${watchdog_reason_file}"
                kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                sleep "${ABORT_KILL_GRACE_SECONDS}"
                kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                exit 99
            fi
            if [[ -n "${readiness_pattern}" && ${ready} -eq 0 ]]; then
                if grep -Fq "${readiness_pattern}" "${LOG}"; then
                    ready=1
                    echo "[WATCHDOG READY] phase=${phase} marker=${readiness_pattern}" >> "${LOG}"
                elif (( SECONDS - phase_started >= PHASE_STARTUP_TIMEOUT_SECONDS )); then
                    echo startup_timeout > "${watchdog_reason_file}"
                    echo "[WATCHDOG] phase=${phase} first_wave_timeout=${PHASE_STARTUP_TIMEOUT_SECONDS}s" >> "${LOG}"
                    kill -TERM -- "-${run_pid}" >/dev/null 2>&1 || true
                    sleep "${KILL_GRACE_SECONDS}"
                    kill -KILL -- "-${run_pid}" >/dev/null 2>&1 || true
                    exit 125
                fi
            fi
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
        status=124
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
