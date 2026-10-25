# Transformers 4.52.4 advisory triage

Assessment date: 2026-10-25.

## Decision

The private `v1.0.0-rc4` candidate retains Transformers 4.52.4. This is the
version used by the successful Muxi acceptance and recorded in the Genos model
configuration. GenosArc does not interpret this decision as a claim that the
whole Transformers distribution is vulnerability free. It narrows the support
boundary to a pinned, local Genos-1.2B asset set used for Mixtral causal
inference only.

## Enforced boundary

- Remote model identifiers are rejected before Transformers is imported.
- `local_files_only=True` and the frozen model revision are passed to every
  `from_pretrained` call.
- `config.json`, `tokenizer.json`, `tokenizer_config.json`, and
  `special_tokens_map.json` must match their frozen SHA256 values.
- Publication jobs fingerprint all five model files, including the single
  `model.safetensors` weight file, before compression.
- GenosArc does not call Trainer, checkpoint conversion, `save_pretrained`,
  `load_custom_generate`, or model-serving pipelines.

The frozen `config.json` identifies `MixtralForCausalLM` and contains none of
`_attn_implementation_internal`, `auto_map`, `custom_generate`, or
`chat_template`.

## Advisory groups

`pip-audit 2.10.1` reported 17 unique advisory identifiers for Transformers
4.52.4. They were classified against the GenosArc call graph as follows:

| Group | Advisory identifiers | GenosArc disposition |
| --- | --- | --- |
| Unrelated model/checkpoint converters | PYSEC-2025-211 through PYSEC-2025-218 | Perceiver, Transformer-XL, Megatron-GPT2, SEW/SEW-D, HuBERT, X-CLIP, and GLM4 paths are not imported or called. |
| Unrelated regex paths | PYSEC-2026-1980, 1981, 1983, 1988 | AdamWeightDecay, MarianTokenizer, EnglishNormalizer, and TensorFlow-weight conversion are not called. |
| Trainer checkpoint loading | PYSEC-2026-2288 | GenosArc performs inference directly and never instantiates Trainer. |
| Configuration-directed remote kernel | PYSEC-2026-2289 | The API family is relevant, but the triggering configuration field is absent; local-only loading and frozen metadata hashes prevent substituted configuration. |
| LightGlue nested model loading | PYSEC-2026-2290 | GenosArc loads Mixtral, not LightGlue. |
| Tokenizer/processor saving | PYSEC-2026-3929 | GenosArc never calls `save_pretrained`. |
| Custom generation download | PYSEC-2026-4174 | GenosArc never calls `load_custom_generate`. |

This is an accepted-risk decision for a private release candidate. It must be
reviewed again before public `v1.0.0`, after the exact rc4 Muxi runtime report
and model fingerprint are available. A future Transformers change requires a
new release candidate and a fresh roundtrip acceptance; it must not be applied
silently to rc4.
