#!/usr/bin/env bash
set -eo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
direction="${1:-}"
shift || true
if [[ "${direction}" != encode && "${direction}" != decode ]]; then
    echo '[ERROR] expected encode or decode' >&2
    exit 2
fi
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
    echo "Usage: ${direction}.sh INPUT OUTPUT_DIRECTORY"
    echo 'encode INPUT: uncompressed FASTA; decode INPUT: full_fasta.gfra1'
    echo 'OUTPUT_DIRECTORY must not exist. Decode does not need the source FASTA.'
    echo 'Options via environment: MODEL, PYTHON, MAX_INPUT_BYTES; encode also PER_GPU_BATCH, DRY_RUN=1.'
    exit 0
fi
if [[ $# != 2 ]]; then
    echo "Usage: ${direction}.sh INPUT OUTPUT_DIRECTORY (see --help)" >&2
    exit 2
fi

# Preserve the environment used by the validated eight-C550 experiments.
LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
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
PYTHON="${PYTHON:-python3}"
MODEL="${MODEL:-/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B}"
PER_GPU_BATCH="${PER_GPU_BATCH:-4608}"
MAX_INPUT_BYTES="${MAX_INPUT_BYTES:-4294967296}"
DRY_RUN="${DRY_RUN:-0}"
[[ "${DRY_RUN}" == 0 || "${DRY_RUN}" == 1 ]] || { echo '[ERROR] DRY_RUN must be 0 or 1' >&2; exit 2; }
[[ "${PER_GPU_BATCH}" =~ ^[1-9][0-9]*$ ]] || { echo '[ERROR] PER_GPU_BATCH must be positive' >&2; exit 2; }
[[ "${MAX_INPUT_BYTES}" =~ ^[1-9][0-9]*$ ]] || { echo '[ERROR] MAX_INPUT_BYTES must be positive' >&2; exit 2; }
[[ "${ATTN_IMPLEMENTATION:-sdpa}" == sdpa ]] || { echo '[ERROR] requires SDPA' >&2; exit 2; }
[[ "${GPU_IDS:-0,1,2,3,4,5,6,7}" == 0,1,2,3,4,5,6,7 ]] || { echo '[ERROR] requires GPU_IDS=0,1,2,3,4,5,6,7' >&2; exit 2; }
if [[ "${DRY_RUN}" == 1 && "${direction}" != encode ]]; then
    echo '[ERROR] DRY_RUN=1 is only supported by encode.sh' >&2
    exit 2
fi
if [[ "${DRY_RUN}" == 0 && ! -d /opt/maca ]]; then
    echo '[ERROR] run on the Muxi node with the validated MACA environment' >&2
    exit 2
fi
[[ -f "$1" ]] || { echo "[ERROR] input file not found: $1" >&2; exit 2; }
[[ -f "${MODEL}/config.json" ]] || { echo "[ERROR] model config not found: ${MODEL}/config.json" >&2; exit 2; }
command -v "${PYTHON}" >/dev/null
command -v setsid >/dev/null
input="$(realpath -- "$1")"
output="$(realpath -m -- "$2")"
mkdir -p -- "$(dirname -- "${output}")"
mkdir -- "${output}"
exec > >(tee "${output}/${direction}.log") 2>&1
export ROLLING_RELEASE_ROOT="${SCRIPT_DIR}/lib/rolling"
export GENOSARC_RC5_SOURCE="${SCRIPT_DIR}/lib/rc5/src"
export PYTHONPATH="${ROLLING_RELEASE_ROOT}/compat/hf_transformers452_torch_lt25${PYTHONPATH:+:${PYTHONPATH}}"

active_pid=""
cleanup() {
    local status=$?
    trap - EXIT INT TERM
    if [[ -n "${active_pid}" ]]; then
        kill -TERM -- "-${active_pid}" 2>/dev/null || true
        wait "${active_pid}" 2>/dev/null || true
    fi
    printf 'exit_code=%s\naction=%s\ndry_run=%s\nfinished_at=%s\n' \
        "${status}" "${direction}" "${DRY_RUN}" "$(date -Is)" > "${output}/run_status.txt"
    exit "${status}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

command="${direction}"
[[ "${DRY_RUN}" == 0 ]] || command=preflight
args=("${SCRIPT_DIR}/codec.py" "${command}" --model "${MODEL}" --out-dir "${output}" \
    --workers 8 --per-gpu-batch "${PER_GPU_BATCH}" --kv-window 512 --block-size 512 \
    --warmup-bases 1024 --cdf-bits 12 --device cuda --dtype bf16 \
    --max-input-bytes "${MAX_INPUT_BYTES}" --trust-remote-code)
if [[ "${direction}" == encode ]]; then
    args+=(--fasta "${input}")
    [[ "${DRY_RUN}" == 0 ]] || args+=(--report "${output}/preflight.json")
else
    args+=(--archive "${input}")
fi
echo "[${direction}] input=${input} output=${output} model=${MODEL}"
setsid "${PYTHON}" -u "${args[@]}" &
active_pid=$!
status=0
wait "${active_pid}" || status=$?
if [[ "${status}" != 0 ]]; then
    kill -TERM -- "-${active_pid}" 2>/dev/null || true
    exit "${status}"
fi
active_pid=""
if [[ "${DRY_RUN}" == 1 ]]; then
    echo '[PREFLIGHT ONLY] input/chain checks passed; no GPU coding was performed'
elif [[ "${direction}" == encode ]]; then
    echo "[ENCODED] ${output}/full_fasta.gfra1; use decode.sh for independent verification"
else
    echo "[DECODED AND VERIFIED] ${output}/decoded.fa"
fi
