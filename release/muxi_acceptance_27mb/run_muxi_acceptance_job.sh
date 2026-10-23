#!/bin/bash
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required and must be new}
ACCEPTANCE_CORE=${ACCEPTANCE_CORE:-${SCRIPT_DIR}/run_muxi_acceptance_27mb.sh}
ACCEPTANCE_TOTAL_TIMEOUT_SECONDS=${ACCEPTANCE_TOTAL_TIMEOUT_SECONDS:-10800}
TERMINATION_GRACE_SECONDS=${TERMINATION_GRACE_SECONDS:-30}
LAUNCHER_POLL_SECONDS=${LAUNCHER_POLL_SECONDS:-5}

[[ ! -e "${OUT_ROOT}" ]] || { echo "[FAIL] OUT_ROOT must be new: ${OUT_ROOT}"; exit 2; }
[[ -x "${ACCEPTANCE_CORE}" ]] || { echo "[FAIL] acceptance core is not executable: ${ACCEPTANCE_CORE}"; exit 2; }
for value in "${ACCEPTANCE_TOTAL_TIMEOUT_SECONDS}" "${TERMINATION_GRACE_SECONDS}" "${LAUNCHER_POLL_SECONDS}"; do
    [[ "${value}" =~ ^[1-9][0-9]*$ ]] || { echo "[FAIL] timeout values must be positive integers"; exit 2; }
done

mkdir -p "${OUT_ROOT}/logs"
exec > >(tee -a "${OUT_ROOT}/logs/launcher.log") 2>&1

atomic_value() {
    local path=$1
    local value=$2
    local temporary=${path}.tmp.$$
    printf '%s\n' "${value}" > "${temporary}"
    mv "${temporary}" "${path}"
}

launcher_started=${SECONDS}
touch "${OUT_ROOT}/launcher_started"
date +%s > "${OUT_ROOT}/launcher_started_epoch.txt"
atomic_value "${OUT_ROOT}/launcher_pid.txt" "$$"
atomic_value "${OUT_ROOT}/launcher_pgid.txt" "$(ps -o pgid= -p $$ | tr -d ' ')"
atomic_value "${OUT_ROOT}/launcher_state.txt" "STARTING"
echo "[LAUNCHER START] host=$(hostname) pid=$$ total_timeout=${ACCEPTANCE_TOTAL_TIMEOUT_SECONDS}s time=$(date '+%F %T %Z')"

child_pid=""
child_pgid=""
deadline_pid=""
reason_file=${OUT_ROOT}/.launcher_reason
process_group_reaped=unknown

terminate_child_group() {
    [[ -n "${child_pgid}" ]] || return 0
    if kill -0 -- "-${child_pgid}" >/dev/null 2>&1; then
        kill -TERM -- "-${child_pgid}" >/dev/null 2>&1 || true
        local deadline=$((SECONDS + TERMINATION_GRACE_SECONDS))
        while kill -0 -- "-${child_pgid}" >/dev/null 2>&1 && (( SECONDS < deadline )); do
            sleep 1
        done
        kill -KILL -- "-${child_pgid}" >/dev/null 2>&1 || true
    fi
    [[ -n "${child_pid}" ]] && wait "${child_pid}" >/dev/null 2>&1 || true
    if kill -0 -- "-${child_pgid}" >/dev/null 2>&1; then
        process_group_reaped=false
    else
        process_group_reaped=true
    fi
}

on_exit() {
    local status=$?
    trap - EXIT TERM INT
    [[ -n "${deadline_pid}" ]] && kill "${deadline_pid}" >/dev/null 2>&1 || true
    [[ -n "${deadline_pid}" ]] && wait "${deadline_pid}" >/dev/null 2>&1 || true
    terminate_child_group
    atomic_value "${OUT_ROOT}/launcher_exit_code.txt" "${status}"
    date '+%F %T %Z' > "${OUT_ROOT}/launcher_finished.txt"
    if (( status == 0 )); then
        atomic_value "${OUT_ROOT}/launcher_state.txt" "COMPLETE"
    else
        local reason=child_exit_${status}
        local phase=LAUNCHER
        local latest_heartbeat_file=none
        local latest_heartbeat_epoch=none
        [[ -f "${reason_file}" ]] && reason=$(<"${reason_file}")
        if [[ -f "${OUT_ROOT}/acceptance_state.txt" ]]; then
            observed_phase=$(awk -F= '$1 == "phase" {print $2; exit}' "${OUT_ROOT}/acceptance_state.txt")
            [[ -n "${observed_phase}" ]] && phase=${observed_phase}
        fi
        heartbeat_record=$(find "${OUT_ROOT}" -type f -path '*/heartbeats/*/worker_*.json' \
            -printf '%T@\t%p\n' 2>/dev/null | sort -n | tail -1)
        if [[ -n "${heartbeat_record}" ]]; then
            latest_heartbeat_epoch=${heartbeat_record%%$'\t'*}
            latest_heartbeat_file=${heartbeat_record#*$'\t'}
        fi
        atomic_value "${OUT_ROOT}/launcher_state.txt" "FAILED"
        failure_tmp=${OUT_ROOT}/.launcher_failure.txt.tmp.$$
        {
            echo "status=FAIL"
            echo "reason=${reason}"
            echo "exit_code=${status}"
            echo "host=$(hostname)"
            echo "pid=$$"
            echo "child_pgid=${child_pgid:-none}"
            echo "elapsed_seconds=$((SECONDS - launcher_started))"
            echo "ended_at=$(date '+%F %T %Z')"
        } > "${failure_tmp}"
        mv "${failure_tmp}" "${OUT_ROOT}/launcher_failure.txt"
        failure_json_tmp=${OUT_ROOT}/.failure_status.json.tmp.$$
        {
            echo '{'
            echo '  "format": "genosarc-failure-status-v1",'
            echo '  "status": "FAIL",'
            printf '  "reason": "%s",\n' "${reason}"
            printf '  "phase": "%s",\n' "${phase}"
            printf '  "exit_code": %d,\n' "${status}"
            printf '  "host": "%s",\n' "$(hostname)"
            printf '  "launcher_pid": %d,\n' "$$"
            printf '  "child_pgid": "%s",\n' "${child_pgid:-none}"
            printf '  "process_group_reaped": "%s",\n' "${process_group_reaped}"
            printf '  "last_heartbeat_file": "%s",\n' "${latest_heartbeat_file}"
            printf '  "last_heartbeat_epoch": "%s",\n' "${latest_heartbeat_epoch}"
            printf '  "elapsed_seconds": %d\n' "$((SECONDS - launcher_started))"
            echo '}'
        } > "${failure_json_tmp}"
        mv "${failure_json_tmp}" "${OUT_ROOT}/failure_status.json"
    fi
    echo "[LAUNCHER END] status=${status} elapsed=$((SECONDS - launcher_started))s time=$(date '+%F %T %Z')"
}
trap on_exit EXIT
trap 'atomic_value "${reason_file}" external_term; exit 143' TERM
trap 'atomic_value "${reason_file}" external_interrupt; exit 130' INT

setsid env GENOSARC_LAUNCHER_PREPARED=1 OUT_ROOT="${OUT_ROOT}" \
    "${ACCEPTANCE_CORE}" &
child_pid=$!
child_pgid=${child_pid}
atomic_value "${OUT_ROOT}/acceptance_process_group.txt" "${child_pgid}"
atomic_value "${OUT_ROOT}/launcher_state.txt" "RUNNING"

(
    while kill -0 "${child_pid}" >/dev/null 2>&1; do
        sleep "${LAUNCHER_POLL_SECONDS}"
        if (( SECONDS - launcher_started >= ACCEPTANCE_TOTAL_TIMEOUT_SECONDS )); then
            atomic_value "${reason_file}" total_timeout_${ACCEPTANCE_TOTAL_TIMEOUT_SECONDS}s
            echo "[LAUNCHER TIMEOUT] elapsed=$((SECONDS - launcher_started))s child_pgid=${child_pid}"
            kill -TERM -- "-${child_pid}" >/dev/null 2>&1 || true
            sleep "${TERMINATION_GRACE_SECONDS}"
            kill -KILL -- "-${child_pid}" >/dev/null 2>&1 || true
            exit 124
        fi
    done
) &
deadline_pid=$!

wait "${child_pid}"
status=$?
if [[ -f "${reason_file}" ]] && grep -q '^total_timeout_' "${reason_file}"; then
    wait "${deadline_pid}" >/dev/null 2>&1 || true
    status=124
else
    kill "${deadline_pid}" >/dev/null 2>&1 || true
    wait "${deadline_pid}" >/dev/null 2>&1 || true
fi
deadline_pid=""
exit "${status}"
