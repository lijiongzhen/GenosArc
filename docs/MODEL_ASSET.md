# Genos-1.2B dependency record

Checked on 2026-10-21:

- Genos source repository: <https://github.com/BGI-HangzhouAI/Genos>
- source repository revision checked: `ad57c866db1d25c6932a1980dc2c87b7ba0c8c34`
- source repository license: Apache License 2.0
- model repository: <https://huggingface.co/BGI-HangzhouAI/Genos-1.2B>
- model revision used for the release manifest: `7774c6bff2af54869436ffa02ef51e944ebbb8a8`
- model access: public and ungated
- Hugging Face model-card metadata: `license: mit`

The two upstream locations state different licenses: the Genos repository
states Apache-2.0, while the Genos-1.2B Hugging Face card declares MIT. The
project decision is to list both upstream statements explicitly and not infer
that one supersedes the other. GenosArc does not redistribute the model files.

Frozen experiment files:

| File | Bytes | SHA256 |
| --- | ---: | --- |
| `config.json` | 804 | `00489299f54387179d489e256f5ab65e7923b9e80e11986a63c329f49af7e0aa` |
| `model.safetensors` | 4,984,424,416 | `9a325f2cdf8071f2039f9a3b1073302cdd3d371b4a47722643c01cc8a54db211` |
| `special_tokens_map.json` | 220 | `55b06e258013887ea8f25b3ee2c56216d28785c875cfa2c16b78b89abc2c0a56` |
| `tokenizer.json` | 2,950 | `fc01d967ff1a8fd89a329e9bd565abe79743ab4c063ac82ce9ec3e73199e697e` |
| `tokenizer_config.json` | 1,764 | `d1da729e0b71e3ba18723f5d4191fb985cfd5db7f83126a7ac64ec0cd87fee91` |

The aggregate SHA256 is
`364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0`.
It is computed by sorting files by relative path, hashing each file, encoding
`{"path", "size", "sha256"}` records as canonical JSON, concatenating those
records, and hashing the result.

Suggested download command:

```bash
huggingface-cli download BGI-HangzhouAI/Genos-1.2B \
  --revision 7774c6bff2af54869436ffa02ef51e944ebbb8a8 \
  --local-dir Genos-1.2B
```
