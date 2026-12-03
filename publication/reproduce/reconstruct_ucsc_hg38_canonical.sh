#!/usr/bin/env bash
set -euo pipefail

DATA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SOURCE_URL=https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/hg38.fa.gz
SOURCE_GZ=${DATA_DIR}/hg38.fa.gz
SOURCE_FA=${DATA_DIR}/hg38.fa
OUTPUT_FA=${DATA_DIR}/hg38_canonical_25_uppercase_60.fa
RESULT_TSV=${DATA_DIR}/reconstruction_result.tsv

EXPECTED_SOURCE_MD5=1c9dcaddfa41027f17cd8f7a82c7293b
EXPECTED_OUTPUT_SHA256=ed20dceeb315cffa2bc3de050d846eceefc552451fef741f0dd95b0149d10fce
EXPECTED_OUTPUT_BYTES=3139758018
EXPECTED_BASES=3088286401

CANONICAL=(
  chr1 chr2 chr3 chr4 chr5 chr6 chr7 chr8 chr9 chr10 chr11 chr12
  chr13 chr14 chr15 chr16 chr17 chr18 chr19 chr20 chr21 chr22 chrX chrY chrM
)

for command_name in md5sum sha256sum gzip samtools awk stat mv; do
  command -v "${command_name}" >/dev/null || {
    echo "[ERROR] required command not found: ${command_name}" >&2
    exit 1
  }
done

if [[ ! -f "${SOURCE_GZ}" ]]; then
  echo "[DOWNLOAD] ${SOURCE_URL}"
  if command -v aria2c >/dev/null; then
    aria2c --continue=true --max-connection-per-server=16 --split=16 \
      --min-split-size=1M --file-allocation=none --max-tries=5 \
      --retry-wait=5 --dir="${DATA_DIR}" --out="$(basename "${SOURCE_GZ}").partial" \
      "${SOURCE_URL}"
  else
    command -v curl >/dev/null || {
      echo "[ERROR] neither aria2c nor curl is available" >&2
      exit 1
    }
    curl --fail --location --retry 5 --retry-delay 5 --continue-at - \
      --output "${SOURCE_GZ}.partial" "${SOURCE_URL}"
  fi
  mv "${SOURCE_GZ}.partial" "${SOURCE_GZ}"
fi

printf '%s  %s\n' "${EXPECTED_SOURCE_MD5}" "${SOURCE_GZ}" | md5sum --check --status || {
  echo "[ERROR] source MD5 mismatch" >&2
  md5sum "${SOURCE_GZ}" >&2
  exit 1
}
echo "[OK] source MD5=${EXPECTED_SOURCE_MD5}"

gzip --test "${SOURCE_GZ}"
if [[ ! -f "${SOURCE_FA}" ]]; then
  echo "[DECOMPRESS] ${SOURCE_GZ}"
  gzip --decompress --stdout "${SOURCE_GZ}" > "${SOURCE_FA}.partial"
  mv "${SOURCE_FA}.partial" "${SOURCE_FA}"
fi

samtools faidx "${SOURCE_FA}"
for contig in "${CANONICAL[@]}"; do
  awk -v contig="${contig}" '$1 == contig { found=1 } END { exit(found ? 0 : 1) }' \
    "${SOURCE_FA}.fai" || {
      echo "[ERROR] canonical contig missing: ${contig}" >&2
      exit 1
    }
done

if [[ ! -f "${OUTPUT_FA}" ]]; then
  echo "[RECONSTRUCT] canonical=25 uppercase=true line_width=60"
  samtools faidx --length 60 "${SOURCE_FA}" "${CANONICAL[@]}" |
    awk '/^>/ { print ">" substr($1, 2); next } { print toupper($0) }' \
      > "${OUTPUT_FA}.partial"
  mv "${OUTPUT_FA}.partial" "${OUTPUT_FA}"
fi

samtools faidx "${OUTPUT_FA}"

SOURCE_MD5=$(md5sum "${SOURCE_GZ}" | awk '{print $1}')
OUTPUT_SHA256=$(sha256sum "${OUTPUT_FA}" | awk '{print $1}')
OUTPUT_BYTES=$(stat --format='%s' "${OUTPUT_FA}")
RECORDS=$(awk 'END {print NR}' "${OUTPUT_FA}.fai")
BASES=$(awk '{sum += $2} END {printf "%.0f", sum}' "${OUTPUT_FA}.fai")

{
  printf 'field\tvalue\n'
  printf 'source_url\t%s\n' "${SOURCE_URL}"
  printf 'source_md5\t%s\n' "${SOURCE_MD5}"
  printf 'canonical_records\t%s\n' "${RECORDS}"
  printf 'sequence_bases\t%s\n' "${BASES}"
  printf 'output_bytes\t%s\n' "${OUTPUT_BYTES}"
  printf 'output_sha256\t%s\n' "${OUTPUT_SHA256}"
  printf 'expected_output_sha256\t%s\n' "${EXPECTED_OUTPUT_SHA256}"
  printf 'sha256_match\t%s\n' "$([[ "${OUTPUT_SHA256}" == "${EXPECTED_OUTPUT_SHA256}" ]] && echo true || echo false)"
} > "${RESULT_TSV}"

cat "${RESULT_TSV}"

[[ "${RECORDS}" == 25 ]] || { echo "[ERROR] expected 25 records, found ${RECORDS}" >&2; exit 1; }
[[ "${BASES}" == "${EXPECTED_BASES}" ]] || { echo "[ERROR] base count mismatch" >&2; exit 1; }
[[ "${OUTPUT_BYTES}" == "${EXPECTED_OUTPUT_BYTES}" ]] || { echo "[ERROR] output byte count mismatch" >&2; exit 1; }
[[ "${OUTPUT_SHA256}" == "${EXPECTED_OUTPUT_SHA256}" ]] || { echo "[ERROR] output SHA256 mismatch" >&2; exit 1; }

echo "[PASS] UCSC hg38 canonical reconstruction matches the frozen experiment FASTA"
