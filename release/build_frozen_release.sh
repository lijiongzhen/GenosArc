#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN=${PYTHON_BIN:-/usr/bin/python3}
MODEL=${MODEL:?MODEL is required}
OUTPUT_ROOT=${OUTPUT_ROOT:?OUTPUT_ROOT is required and must be new}
RELEASE_TAG=${RELEASE_TAG:-v1.0.0-rc5}
VERSION=${VERSION:-1.0.0rc5}
RELEASE=${RELEASE:-1.0.0-rc5}

[[ -d "${REPO_ROOT}/.git" ]] || { echo "[FAIL] ${REPO_ROOT} is not an independent Git repository"; exit 2; }
[[ -d "${MODEL}" ]] || { echo "[FAIL] model directory not found: ${MODEL}"; exit 2; }
[[ -x "${PYTHON_BIN}" ]] || { echo "[FAIL] Python not executable: ${PYTHON_BIN}"; exit 2; }
"${PYTHON_BIN}" - "${REPO_ROOT}/release/build-requirements.txt" <<'PY'
import importlib.metadata
import pathlib
import sys

requirements = pathlib.Path(sys.argv[1])
for raw in requirements.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    name, expected = line.split("==", 1)
    observed = importlib.metadata.version(name)
    if observed != expected:
        raise SystemExit(f"[FAIL] build tool {name}=={expected} required, observed {observed}")
PY
[[ -z "$(git -C "${REPO_ROOT}" status --porcelain=v1 --untracked-files=all)" ]] || {
    echo "[FAIL] worktree must be clean before a frozen release build"; exit 2;
}
observed_tag=$(git -C "${REPO_ROOT}" describe --tags --exact-match HEAD 2>/dev/null || true)
[[ "${observed_tag}" == "${RELEASE_TAG}" ]] || {
    echo "[FAIL] HEAD must have exact tag ${RELEASE_TAG}; observed ${observed_tag:-none}"; exit 2;
}
[[ ! -e "${OUTPUT_ROOT}" ]] || { echo "[FAIL] release output already exists: ${OUTPUT_ROOT}"; exit 2; }

temporary=$(mktemp -d "${TMPDIR:-/tmp}/genosarc-release.XXXXXXXX")
cleanup() { rm -rf "${temporary}"; }
trap cleanup EXIT
mkdir -p "${OUTPUT_ROOT}/artifacts" "${OUTPUT_ROOT}/logs" "${temporary}/source"
commit=$(git -C "${REPO_ROOT}" rev-parse HEAD)
source_epoch=$(git -C "${REPO_ROOT}" show -s --format=%ct HEAD)
export SOURCE_DATE_EPOCH=${source_epoch}

echo "[1/6] export exact commit ${commit}"
git -C "${REPO_ROOT}" archive --format=tar HEAD | tar -xf - -C "${temporary}/source"

echo "[2/6] run unit tests from exported source"
PYTHONPATH="${temporary}/source/src" "${PYTHON_BIN}" -m unittest discover \
    -s "${temporary}/source/tests" -v > "${OUTPUT_ROOT}/logs/unit_tests.log" 2>&1

echo "[3/6] build wheel from exported source"
"${PYTHON_BIN}" -m pip wheel --no-deps --no-build-isolation \
    --wheel-dir "${OUTPUT_ROOT}/artifacts" "${temporary}/source" \
    > "${OUTPUT_ROOT}/logs/wheel_build.log" 2>&1
wheel=$(find "${OUTPUT_ROOT}/artifacts" -maxdepth 1 -type f -name "genosarc-${VERSION}-*.whl" -print -quit)
[[ -n "${wheel}" ]] || { echo "[FAIL] expected wheel was not built"; exit 1; }

echo "[4/6] export source archive and fingerprint model"
source_archive=${OUTPUT_ROOT}/artifacts/genosarc-${RELEASE}.tar.gz
git -C "${REPO_ROOT}" archive --format=tar.gz --prefix="genosarc-${RELEASE}/" \
    -o "${source_archive}" HEAD
PYTHONPATH="${temporary}/source/src" "${PYTHON_BIN}" -m genosarc.cli fingerprint-model \
    --model "${MODEL}" --redact-path \
    --output "${OUTPUT_ROOT}/model_provenance.json" \
    > "${OUTPUT_ROOT}/logs/model_fingerprint.log" 2>&1

echo "[5/6] create and verify release manifest"
"${PYTHON_BIN}" "${REPO_ROOT}/release/make_release_manifest.py" \
    --repo "${REPO_ROOT}" --wheel "${wheel}" --source-archive "${source_archive}" \
    --model-provenance "${OUTPUT_ROOT}/model_provenance.json" \
    --expected-tag "${RELEASE_TAG}" --expected-version "${VERSION}" \
    --expected-release "${RELEASE}" --output "${OUTPUT_ROOT}/release_manifest.json" \
    > "${OUTPUT_ROOT}/logs/release_manifest.log" 2>&1

echo "[6/6] clean-install smoke test and checksums"
"${PYTHON_BIN}" -m venv --system-site-packages "${temporary}/venv"
"${temporary}/venv/bin/python" -m pip install --no-deps "${wheel}" \
    > "${OUTPUT_ROOT}/logs/install_smoke.log" 2>&1
"${temporary}/venv/bin/genosarc" --version | tee -a "${OUTPUT_ROOT}/logs/install_smoke.log"
"${temporary}/venv/bin/genosarc" --help >> "${OUTPUT_ROOT}/logs/install_smoke.log"
(
    cd "${OUTPUT_ROOT}"
    sha256sum artifacts/* model_provenance.json release_manifest.json > SHA256SUMS
)
wheel_sha=$(sha256sum "${wheel}" | awk '{print $1}')
echo "${wheel_sha}  $(basename "${wheel}")" > "${wheel}.sha256"
cp "${REPO_ROOT}/schemas/SCHEMA_LOCK.json" "${OUTPUT_ROOT}/SCHEMA_LOCK.json"
{
    echo "status=PASS"
    echo "release=${RELEASE}"
    echo "git_commit=${commit}"
    echo "git_tag=${RELEASE_TAG}"
    echo "wheel=${wheel}"
    echo "wheel_sha256=${wheel_sha}"
    echo "release_manifest=${OUTPUT_ROOT}/release_manifest.json"
} > "${OUTPUT_ROOT}/release_status.txt"
cat "${OUTPUT_ROOT}/release_status.txt"
