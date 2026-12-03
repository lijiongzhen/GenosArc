#!/usr/bin/env bash
set -euo pipefail
DATA_DIR=${1:?Usage: bash fetch_yao.sh NEW_DATA_DIRECTORY}
[[ ! -e "${DATA_DIR}" ]]
mkdir -p "${DATA_DIR}"
for entry in \
  'pat GWHGEYB00000000.1 688ea274536a44c24839d9cd92a728e60a8600441d7c8a120faa6c1e6403a502 03ccd659da910f3202d0e986aa3603f5a4b3bc29951c9e35fc46f84d8afd9b3f' \
  'mat GWHGEYC00000000.1 f92c83bf4945769899c8ed57cc804f92773733a317c0ca036d828a828dbf2bd9 0eea3f8d6939a9be43cdaa92d49e3db17cc36d21fa1d892e177a6056eff45ea0'; do
    read -r hap accession compressed_sha fasta_sha <<< "${entry}"
    gz=${DATA_DIR}/${accession}.genome.fasta.gz
    curl --fail --location --retry 3 \
      "https://download.cncb.ac.cn/gwh/Animals/Homo_sapiens_T2T_YAO_v2_${hap}_${accession}/${accession}.genome.fasta.gz" \
      --output "${gz}.partial"
    printf '%s  %s\n' "${compressed_sha}" "${gz}.partial" | sha256sum -c -
    mv "${gz}.partial" "${gz}"
    gzip -dc "${gz}" > "${gz%.gz}.partial"
    printf '%s  %s\n' "${fasta_sha}" "${gz%.gz}.partial" | sha256sum -c -
    mv "${gz%.gz}.partial" "${gz%.gz}"
done
