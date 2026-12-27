#!/usr/bin/env bash
set -eo pipefail

# Canonical Muxi baseline: copied verbatim from the project's AGENTS.md.
export MACA_PATH=/opt/maca
export MACA_CLANG_PATH=${MACA_PATH}/mxgpu_llvm/bin
export MACA_CLANG=${MACA_PATH}/mxgpu_llvm
export DEVINFO_ROOT=${MACA_PATH}
export CUCC_PATH=${MACA_PATH}/tools/cu-bridge
export CUDA_PATH=${CUCC_PATH}
export PATH=${CUCC_PATH}:${MACA_PATH}/bin:${MACA_CLANG}/bin:${PATH}
export LD_LIBRARY_PATH=${MACA_PATH}/lib:${MACA_PATH}/mxgpu_llvm/lib:${LD_LIBRARY_PATH}
export LD_LIBRARY_PATH=${MACA_PATH}/lib:${MACA_PATH}/ompi/lib:$LD_LIBRARY_PATH

export CUDA_DEVICE_MAX_CONNECTIONS=1
export MACA_SMALL_PAGESIZE_ENABLE=1
export SET_DEVICE_NUMA_PREFERRED=1
export MAX_JOBS=20
export NVTE_FLASH_ATTN=1
export NVTE_FUSED_ATTN=0
export NCCL_ASYNC_ERROR_HANDLING=3
export MCCL_SOCKET_IFNAME=bond0
export GLOO_SOCKET_IFNAME=bond0
export MCCL_IB_HCA=mlx5_bond_2,mlx5_bond_3,mlx5_bond_4,mlx5_bond_5
export CUDA_VISIBLE_DEVICES=0,1,2,3,4,5,6,7
export MACA_DIRECT_DISPATCH=1

# export PYTORCH_ENABLE_SAME_RAND_CONF=multiprocessosr_count:132,maxthreads_per_multiprocessor:2048

export PYTORCH_ENABLE_SAME_RAND_CONF=multiprocessor_count:132,maxthreads_per_multiprocessor:2048

export TORCH_ALLOW_TF32_CUBLAS_OVERRIDE=0
#export PYTORCH_DEFAULT_NCHW=1

export MCCL_MAX_NCHANNELS=16
export TORCH_NCCL_AVOID_RECORD_STREAMS=1
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export MALLOC_THRESHOLD=99

set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"
MODEL="${MODEL:-/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B}"
ROLLING_RELEASE_ROOT="${ROLLING_RELEASE_ROOT:-/mnt/genos100-new/peixunban/foolpepper/04.Genos_compression/release/rolling_assigned_v1}"
RUN_TAG="${RUN_TAG:-$(date +%Y%m%d_%H%M%S)_$$}"
OUT_ROOT="${OUT_ROOT:-/mnt/genos100-new/peixunban/lijiongzhen/yasuo/output/20261211_muxi8_genos12b_full_fasta_p4/${RUN_TAG}}"
DRY_RUN="${DRY_RUN:-0}"
P4_BASES="${P4_BASES:-100663296}"
P4_CONTIG="${P4_CONTIG:-chr12}"
P4_START_1BASED="${P4_START_1BASED:-30000001}"
PER_GPU_BATCH="${PER_GPU_BATCH:-3072}"
MAX_INPUT_BYTES="${MAX_INPUT_BYTES:-268435456}"
GPU_MONITOR_INTERVAL="${GPU_MONITOR_INTERVAL:-10}"

if [[ "${DRY_RUN}" != 0 && "${DRY_RUN}" != 1 ]]; then
    echo '[ERROR] DRY_RUN must be 0 or 1' >&2
    exit 2
fi
for variable in P4_BASES P4_START_1BASED PER_GPU_BATCH MAX_INPUT_BYTES GPU_MONITOR_INTERVAL; do
    if ! [[ "${!variable}" =~ ^[1-9][0-9]*$ ]]; then
        echo "[ERROR] ${variable} must be a positive integer" >&2
        exit 2
    fi
done
if [[ "${ATTN_IMPLEMENTATION:-sdpa}" != sdpa ]]; then
    echo '[ERROR] P4 requires ATTN_IMPLEMENTATION=sdpa or unset; no environment override applied' >&2
    exit 2
fi
if [[ "${DRY_RUN}" == 0 && ! -d /opt/maca ]]; then
    echo '[ERROR] run this script on the Muxi node with /opt/maca; use DRY_RUN=1 for CPU checks' >&2
    exit 2
fi
if [[ -e "${OUT_ROOT}" ]]; then
    echo "[ERROR] output already exists: ${OUT_ROOT}" >&2
    exit 2
fi
mkdir -p "$(dirname "${OUT_ROOT}")"
mkdir "${OUT_ROOT}"
OUT_ROOT="$(cd "${OUT_ROOT}" && pwd)"
exec > >(tee "${OUT_ROOT}/run.log") 2>&1

# Same HF compatibility shim as the original release; no numerical policy changes.
export PYTHONPATH="${ROLLING_RELEASE_ROOT}/compat/hf_transformers452_torch_lt25${PYTHONPATH:+:${PYTHONPATH}}"
export ROLLING_RELEASE_ROOT

monitor_pid=""
active_pid=""
on_signal() {
    trap - INT TERM
    if [[ -n "${active_pid}" ]]; then
        # Each codec process owns a session containing all eight worker processes.
        kill -TERM -- "-${active_pid}" 2>/dev/null || true
        wait "${active_pid}" 2>/dev/null || true
        active_pid=""
    fi
    exit 130
}
cleanup() {
    local status=$?
    if [[ -n "${monitor_pid}" ]]; then
        kill "${monitor_pid}" 2>/dev/null || true
        wait "${monitor_pid}" 2>/dev/null || true
    fi
    if [[ -n "${active_pid}" ]]; then
        kill -TERM -- "-${active_pid}" 2>/dev/null || true
        wait "${active_pid}" 2>/dev/null || true
    fi
    printf 'exit_code=%s\nfinished_at=%s\n' "${status}" "$(date -Is)" > "${OUT_ROOT}/case_status.txt"
    if [[ "${status}" != 0 ]]; then
        echo "[FAILED] inspect ${OUT_ROOT}/run.log"
    fi
}
trap cleanup EXIT
trap on_signal INT TERM

echo "[P4] output=${OUT_ROOT} dry_run=${DRY_RUN}"
if [[ -z "${FASTA:-}" ]]; then
    if [[ -z "${SOURCE_FASTA:-}" ]]; then
        for candidate in /mnt/zzbnew/peixunban/lijiongzhen/RNASeqCovTrackPred_demo/RNASeqCovTrackPred_demo/data/hg38_cleaned.fa \
                         /mnt/zzb_new/peixunban/lijiongzhen/RNASeqCovTrackPred_demo/RNASeqCovTrackPred_demo/data/hg38_cleaned.fa; do
            if [[ -f "${candidate}" ]]; then
                SOURCE_FASTA="${candidate}"
                break
            fi
        done
    fi
    if [[ -z "${SOURCE_FASTA:-}" ]]; then
        echo '[ERROR] source hg38 not found; set SOURCE_FASTA=/absolute/path/to/hg38.fa[.gz]' >&2
        exit 2
    fi
    FASTA="${OUT_ROOT}/p4_input.fa"
    "${PYTHON}" "${SCRIPT_DIR}/prepare_p4_input.py" \
        --source "${SOURCE_FASTA}" --output "${FASTA}" \
        --bases "${P4_BASES}" --contig "${P4_CONTIG}" --start "${P4_START_1BASED}"
fi
FASTA="$(realpath "${FASTA}")"

common=(--model "${MODEL}" --out-dir "${OUT_ROOT}" --workers 8 \
    --per-gpu-batch "${PER_GPU_BATCH}" --kv-window 512 --block-size 512 \
    --warmup-bases 1024 --cdf-bits 12 --device cuda --dtype bf16 \
    --max-input-bytes "${MAX_INPUT_BYTES}" --trust-remote-code)
preflight=("${PYTHON}" -u "${SCRIPT_DIR}/full_fasta_p4.py" preflight \
    "${common[@]}" --fasta "${FASTA}" --report "${OUT_ROOT}/preflight.json")
if [[ "${DRY_RUN}" == 0 ]]; then
    preflight+=(--check-runtime)
fi
"${preflight[@]}"
if [[ "${DRY_RUN}" == 1 ]]; then
    echo "[DRY_RUN PASS] input parsed and chain plan checked; no model/GPU encoding was run"
    echo "[OUTPUT] ${OUT_ROOT}"
    exit 0
fi

command -v setsid >/dev/null
(
    while true; do
        date -Is
        if command -v mx-smi >/dev/null; then mx-smi || true; fi
        sleep "${GPU_MONITOR_INTERVAL}"
    done
) > "${OUT_ROOT}/gpu_monitor.log" 2>&1 &
monitor_pid=$!

run_codec() {
    setsid "${PYTHON}" -u "${SCRIPT_DIR}/full_fasta_p4.py" "$@" &
    active_pid=$!
    local status=0
    wait "${active_pid}" || status=$?
    active_pid=""
    return "${status}"
}

run_codec encode "${common[@]}" --fasta "${FASTA}"
# A separate process receives the archive and model, without the original FASTA.
run_codec decode "${common[@]}" --archive "${OUT_ROOT}/full_fasta.gfra1"
"${PYTHON}" -u "${SCRIPT_DIR}/full_fasta_p4.py" verify "${common[@]}" --fasta "${FASTA}"
echo "[DONE] ${OUT_ROOT}/p4_summary.json"
