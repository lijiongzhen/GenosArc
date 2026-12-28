# Public Genos Models

**GenosArc does not include or upload model weights.** Genos is an independently
developed, publicly released genomic foundation-model project. Users obtain
the required pretrained checkpoint separately and pass its local directory
with `--model`.

- Official source, documentation and model links:
  [zhejianglab/Genos](https://github.com/zhejianglab/Genos).
- Public Genos-1.2B weights:
  [ZhejiangLab/Genos-1.2B](https://huggingface.co/ZhejiangLab/Genos-1.2B).
- Public original Genos-10B weights:
  [ZhejiangLab/Genos-10B](https://huggingface.co/ZhejiangLab/Genos-10B).

The official project and these two model cards identify Apache-2.0. Follow the
upstream license and cite Genos when using its models. GenosArc's software
license does not replace the separate upstream model license. The original
10B checkpoint is used here; **Genos-10B-v2 is not interchangeable**.

## Exact Compatible Revisions

The following public revisions match the asset manifests used by this W512
software:

| Profile | Public checkpoint | Revision | Required files |
| --- | --- | --- | ---: |
| `genos12b` | `ZhejiangLab/Genos-1.2B` | `8f9d7a05bc8b8397fc6b9c5867a1fbef3f771cfc` | 5 |
| `genos10b` | `ZhejiangLab/Genos-10B` | `4d4a5f119f451c11c7047d0012e1f0695e0dfd16` | 14 |

During preparation, all required sizes and SHA-256 identifiers were compared
against `src/genosarc_w512/models/*.json`. For large weights this used the
public hosting service's LFS SHA-256 metadata; small configuration/tokenizer
files were downloaded and hashed. Model weights were not downloaded into the
software repository. Both checkpoints were publicly accessible without a gate.
`genosarc-w512 check-model` still hashes all actual local files after download.

Older `BGI-HangzhouAI` hosting pages are historical sources. In the checked
revisions, their weights and tokenizer files matched, but `config.json` differed
from the W512 manifest. Prefer the exact ZhejiangLab revisions above instead of
editing configuration or disabling model checks.

## Download Separately

`huggingface_hub` is supplied through the Transformers dependency. The examples
below download only the required files. Choose a location with sufficient free
disk outside the software checkout; weights take several to tens of gigabytes.
Replace the example absolute paths with your own locations.

Genos-1.2B:

```bash
python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download(
    repo_id="ZhejiangLab/Genos-1.2B",
    revision="8f9d7a05bc8b8397fc6b9c5867a1fbef3f771cfc",
    local_dir="/path/to/models/Genos-1.2B",
    allow_patterns=["config.json", "model.safetensors", "special_tokens_map.json",
                    "tokenizer.json", "tokenizer_config.json"],
)
PY
genosarc-w512 check-model --profile genos12b --model /path/to/models/Genos-1.2B
```

Genos-10B v1:

```bash
python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download(
    repo_id="ZhejiangLab/Genos-10B",
    revision="4d4a5f119f451c11c7047d0012e1f0695e0dfd16",
    local_dir="/path/to/models/Genos-10B",
    allow_patterns=["config.json", "model-*-of-*.safetensors",
                    "model.safetensors.index.json", "special_tokens_map.json",
                    "tokenizer.json", "tokenizer_config.json"],
)
PY
genosarc-w512 check-model --profile genos10b --model /path/to/models/Genos-10B
```

Do not add extra top-level configuration or text files to a checkpoint folder:
the recorded asset set is checked as well as its hashes. Keep notes elsewhere.

## Reusing An Existing Model Copy

Matching model names or tensor files is insufficient: the complete configuration,
tokenizer and shard index must also match. The manuscript Genos-10B configuration
declares `max_position_embeddings=1048576`; older local copies may declare
`8192`. That copy will fail the configuration fingerprint, and its position limit
is also smaller than the manuscript's 16,384-base chains.

Prefer downloading the exact revision above. To reuse verified local weights,
create a separate model directory containing the exact fixed-revision metadata
and the matching weight files (or links to them), then run `check-model`.
Restore the known published configuration; do not invent a new context limit,
disable fingerprint checks or edit a shared upstream checkpoint in place.

## What The Software Repository Contains

The small JSON files in `src/genosarc_w512/models/` contain filenames, byte sizes,
SHA-256 values and runtime requirements. **They are manifests, not model
weights.** Neither the Git source nor the software wheel/sdist bundles Genos
weights, the pretrained-model directory or full-genome FASTA inputs. Model
weights remain an external shared dependency for both encoding and decoding.
