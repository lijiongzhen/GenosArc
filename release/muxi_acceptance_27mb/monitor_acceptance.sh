#!/bin/bash
set -uo pipefail

OUT_ROOT=${OUT_ROOT:?OUT_ROOT is required}
POLL_SECONDS=${POLL_SECONDS:-10}
LOG=${OUT_ROOT}/logs/launcher.log

[[ -d "${OUT_ROOT}" ]] || { echo "[FAIL] output directory not found: ${OUT_ROOT}"; exit 2; }
[[ "${POLL_SECONDS}" =~ ^[1-9][0-9]*$ ]] || { echo "[FAIL] POLL_SECONDS must be positive"; exit 2; }

tail_pid=""
cleanup() {
    [[ -n "${tail_pid}" ]] && kill "${tail_pid}" >/dev/null 2>&1 || true
    [[ -n "${tail_pid}" ]] && wait "${tail_pid}" >/dev/null 2>&1 || true
}
trap cleanup EXIT TERM INT

touch "${LOG}"
tail -n 80 -F "${LOG}" &
tail_pid=$!
while true; do
    if [[ -f "${OUT_ROOT}/launcher_finished.txt" ]]; then
        status=$(<"${OUT_ROOT}/launcher_exit_code.txt")
        echo "[MONITOR END] launcher_exit_code=${status}"
        exit "${status}"
    fi
    sleep "${POLL_SECONDS}"
done
