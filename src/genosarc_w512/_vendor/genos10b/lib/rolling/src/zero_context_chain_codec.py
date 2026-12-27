"""Core primitives for the zero-context chain V2 experiments.

This module is deliberately independent from the historical baseline and the V1
Stateful KV prototype.  In particular, :class:`RingKVCache` never shifts or
clones a complete window during steady-state single-token decoding.
"""
from __future__ import annotations

import math

from transformers.cache_utils import Cache


def _cdf_from_values(values, temperature: float, cdf_bits: int, tie_eps: float):
    total = 1 << cdf_bits
    values = [float(value) / temperature for value in values]
    top = max(values)
    exps = [math.exp(value - top) for value in values]
    denom = sum(exps)
    probs = [value / denom for value in exps]
    scaled = [prob * total for prob in probs]
    counts = [max(int(math.floor(value)), 1) for value in scaled]
    diff = total - sum(counts)
    remainders = [value - math.floor(value) for value in scaled]

    if diff > 0:
        ordered = sorted(range(4), key=lambda idx: -remainders[idx])
        if tie_eps > 0:
            stable = []
            group = []
            group_top = None
            for idx in ordered:
                if group_top is None or group_top - remainders[idx] <= tie_eps:
                    group.append(idx)
                    if group_top is None:
                        group_top = remainders[idx]
                else:
                    stable.extend(sorted(group))
                    group = [idx]
                    group_top = remainders[idx]
            stable.extend(sorted(group))
            ordered = stable
        else:
            ordered = sorted(range(4), key=lambda idx: (-remainders[idx], idx))
        for idx in range(diff):
            counts[ordered[idx % 4]] += 1
    elif diff < 0:
        ordered = sorted(range(4), key=lambda idx: (-counts[idx], idx))
        need = -diff
        idx = 0
        while need:
            target = ordered[idx % 4]
            if counts[target] > 1:
                counts[target] -= 1
                need -= 1
            idx += 1
    return counts, probs


def batched_cdfs(logits, alphabet_ids, temperature: float, cdf_bits: int, tie_eps: float = 0.0):
    """Build all row CDFs after one device-to-host transfer.

    The allocation rule is byte-for-byte compatible with
    ``stable_cdf_from_logits``.  Avoiding one ``.cpu()`` synchronization per row
    is important for the very large batches used by the C550 experiments.
    """
    values = logits.index_select(dim=-1, index=alphabet_ids).float().cpu().tolist()
    return [_cdf_from_values(row, temperature, cdf_bits, tie_eps) for row in values]


class RingKVCache(Cache):
    """Fixed-capacity, in-place KV cache for single-token causal attention.

    K/V tensors are RoPE-encoded before entering the cache.  Once full, their
    physical order can be circular: a single query attends to the same set of
    key/value pairs and attention is invariant to applying the same permutation
    to K and V.  No chronological reordering or full-window copy is required.
    """

    is_compileable = False
    is_sliding = True

    def __init__(self, window: int):
        super().__init__()
        if window <= 0:
            raise ValueError("ring window must be positive")
        self.window = window
        self.key_cache = []
        self.value_cache = []
        self._length = 0
        self._pending_slot = None
        self._pending_new_length = None
        self._step_active = False
        self._seen_tokens = 0

    def begin_step(self):
        if self._step_active:
            raise RuntimeError("ring step already active")
        self._pending_slot = self._seen_tokens % self.window
        self._pending_new_length = min(self._length + 1, self.window)
        self._step_active = True

    def finish_step(self):
        if not self._step_active:
            raise RuntimeError("ring step is not active")
        self._length = self._pending_new_length
        self._seen_tokens += 1
        self._step_active = False

    def update(self, key_states, value_states, layer_idx: int, cache_kwargs=None):
        import torch

        if not self._step_active or key_states.shape[-2] != 1:
            raise ValueError("RingKVCache accepts exactly one token inside begin_step/finish_step")
        while len(self.key_cache) <= layer_idx:
            self.key_cache.append(None)
            self.value_cache.append(None)
        if self.key_cache[layer_idx] is None:
            shape = list(key_states.shape)
            shape[-2] = self.window
            self.key_cache[layer_idx] = torch.empty(shape, dtype=key_states.dtype, device=key_states.device)
            self.value_cache[layer_idx] = torch.empty(shape, dtype=value_states.dtype, device=value_states.device)
        key = self.key_cache[layer_idx]
        value = self.value_cache[layer_idx]
        key[..., self._pending_slot : self._pending_slot + 1, :].copy_(key_states)
        value[..., self._pending_slot : self._pending_slot + 1, :].copy_(value_states)
        length = self._pending_new_length
        # Before the ring fills, valid slots are the contiguous prefix.  Once it
        # fills, return the full preallocated tensors in physical ring order.
        return key[..., :length, :], value[..., :length, :]

    def get_seq_length(self, layer_idx=0):
        return self._length

    def get_max_cache_shape(self):
        # This is intentionally not a Transformers StaticCache: the Mixtral mask
        # should describe only valid entries while the ring is warming up.
        return None

    def get_usable_length(self, new_seq_length: int, layer_idx=0):
        return min(self._length, self.window - new_seq_length)

    def reorder_cache(self, beam_idx):
        raise NotImplementedError("beam search is outside the compression codec")

    def reset(self):
        self._length = 0
        self._seen_tokens = 0
        self._step_active = False

class RingState:
    def __init__(self, model, device: str, base_to_id, window: int):
        self.model = model
        self.device = device
        self.base_to_id = base_to_id
        self.window = window
        self.cache = RingKVCache(window)
        self.next_position = 0
        self.logits = None
        self.max_cache_len = 0
        config = model.config
        if getattr(config, "sliding_window", None) is not None:
            raise ValueError("model-native sliding_window must be disabled for the explicit ring policy")
        rope = getattr(config, "rope_scaling", None)
        if rope and rope.get("rope_type", rope.get("type", "default")) != "default":
            raise ValueError("scaled/dynamic RoPE is not validated by the ring adapter")

    def consume_ids(self, token_ids):
        import torch

        if len(token_ids) == 0:
            raise ValueError("empty ring batch")
        limit = getattr(self.model.config, "max_position_embeddings", None)
        if limit and self.next_position + 1 > limit:
            raise ValueError("chain exceeds model position limit")
        ids = torch.tensor(token_ids, dtype=torch.long, device=self.device).view(-1, 1)
        position_ids = torch.full((1, 1), self.next_position, dtype=torch.long, device=self.device)
        cache_position = torch.full((1,), self.next_position, dtype=torch.long, device=self.device)
        self.cache.begin_step()
        try:
            with torch.inference_mode():
                result = self.model(
                    input_ids=ids,
                    past_key_values=self.cache,
                    position_ids=position_ids,
                    cache_position=cache_position,
                    use_cache=True,
                    logits_to_keep=1,
                )
        except Exception:
            self.cache._step_active = False
            raise
        self.cache.finish_step()
        self.logits = result.logits[:, -1, :]
        self.next_position += 1
        self.max_cache_len = max(self.max_cache_len, self.cache.get_seq_length())
        return self.logits

    def consume_bases(self, bases):
        return self.consume_ids([self.base_to_id[chr(value)] for value in bases])

    def release(self):
        """Drop the preallocated ring and its model reference."""
        self.logits = None
        self.cache = None
        self.model = None


def verify_batched_cdf_equivalence(logits, alphabet_ids, temperature, cdf_bits, tie_eps=0.0):
    """Test helper used to guard the optimized batched CDF path."""
    batched = batched_cdfs(logits, alphabet_ids, temperature, cdf_bits, tie_eps)
    scalar = [stable_cdf_from_logits(row, alphabet_ids, temperature, cdf_bits, tie_eps) for row in logits]
    return batched == scalar
