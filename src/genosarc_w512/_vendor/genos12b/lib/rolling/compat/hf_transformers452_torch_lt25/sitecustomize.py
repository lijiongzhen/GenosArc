"""Narrow compatibility shim for Transformers 4.52.4 with torch 2.3/2.4.

Transformers 4.52.4 gives MixtralConfig a default tensor-parallel plan, but
its tensor-parallel style registry is ``None`` when torch is older than 2.5.
PreTrainedModel.post_init() nevertheless iterates that registry on torch 2.3+
and model construction fails before checkpoint weights are loaded.

This project uses one complete model replica per GPU process, not Hugging Face
tensor parallelism. Disable only Mixtral's unused default TP plan for the
affected version combination. No model parameter or inference operation is
changed.
"""

from __future__ import annotations

import os
import re
from importlib.metadata import PackageNotFoundError, version


def _release(package: str) -> tuple[int, int, int] | None:
    try:
        raw = version(package)
    except PackageNotFoundError:
        return None
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", raw)
    if match is None:
        return None
    return tuple(int(part) for part in match.groups())


torch_release = _release("torch")
transformers_release = _release("transformers")

if (
    os.environ.get("GENOS_DISABLE_HF_TP_PLAN_COMPAT") != "1"
    and transformers_release == (4, 52, 4)
    and torch_release is not None
    and (2, 3, 0) <= torch_release < (2, 5, 0)
):
    from transformers.models.mixtral.configuration_mixtral import MixtralConfig

    if MixtralConfig.base_model_tp_plan:
        MixtralConfig.base_model_tp_plan = None
        os.environ["GENOS_HF_TP_PLAN_COMPAT_APPLIED"] = "1"
