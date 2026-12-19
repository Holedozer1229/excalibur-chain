"""WZ cache-cap / TTL eviction policy (Epoch 4183.4 memo, S. K.).

Implements the Folded hot-path directives as explicit, testable policy:
  * cache_cap_bytes contracted 262144 -> 131072 on public-facing shards
  * unpinned slices older than ttl_epochs (4) are purged without waiting
    for Walker pool acknowledgment
  * eviction emits a c16 event; ring stays AMBER on evicted manifests
  * ring escalates to RED only on signature failure or BRK-04 mutation
    (tail_spend_cap_usd != 0.0 or rent_extraction_allowed is not False)
  * orientation_pinned is False in the hot path (D4 quotient equivalence)

Honest limits: this is an in-memory policy object, not a shard runtime.
Eviction here drops the slice from this cache only; canonical standing of
a c16 tail is a tribunal/enclave question this module does not decide.
Orientation disputes are recorded, not settled.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import List, Optional

DEFAULT_CACHE_CAP_BYTES = 131072  # contracted from 262144, epoch 4183.4
LEGACY_CACHE_CAP_BYTES = 262144
DEFAULT_TTL_EPOCHS = 4


@dataclass(frozen=True)
class CachePolicy:
    cache_cap_bytes: int = DEFAULT_CACHE_CAP_BYTES
    ttl_epochs: int = DEFAULT_TTL_EPOCHS
    orientation_pinned: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.cache_cap_bytes, int) or isinstance(
            self.cache_cap_bytes, bool
        ) or self.cache_cap_bytes <= 0:
            raise ValueError("cache_cap_bytes must be a positive int")
        if not isinstance(self.ttl_epochs, int) or isinstance(
            self.ttl_epochs, bool
        ) or self.ttl_epochs < 0:
            raise ValueError("ttl_epochs must be a non-negative int")


@dataclass(frozen=True)
class EvictionEvent:
    """A c16 emission: one slice left the cache."""

    key: str
    epoch: int
    size_bytes: int
    reason: str  # "ttl" | "cap"
    ring: str = "AMBER"
    evict_tag: str = "c16:active"


@dataclass
class _Slice:
    size_bytes: int
    epoch: int
    pinned: bool = False


@dataclass
class SliceCache:
    policy: CachePolicy = field(default_factory=CachePolicy)
    _slices: "OrderedDict[str, _Slice]" = field(default_factory=OrderedDict)
    _bytes: int = 0
    evictions: List[EvictionEvent] = field(default_factory=list)

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def __contains__(self, key: str) -> bool:
        return key in self._slices

    def __len__(self) -> int:
        return len(self._slices)

    def put(
        self, key: str, size_bytes: int, epoch: int, *, pinned: bool = False
    ) -> List[EvictionEvent]:
        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) \
                or size_bytes <= 0:
            raise ValueError("size_bytes must be a positive int")
        if size_bytes > self.policy.cache_cap_bytes and not pinned:
            raise ValueError("unpinned slice larger than cache cap")
        old = self._slices.pop(key, None)
        if old is not None:
            self._bytes -= old.size_bytes
        self._slices[key] = _Slice(size_bytes, epoch, pinned)
        self._bytes += size_bytes
        return self._enforce(epoch)

    def get(self, key: str) -> bool:
        """Touch a slice (LRU refresh). Returns True if present."""
        if key not in self._slices:
            return False
        self._slices.move_to_end(key)
        return True

    def purge_expired(self, epoch: int) -> List[EvictionEvent]:
        """Purge unpinned slices older than ttl_epochs. No Walker ack."""
        events = []
        for key, sl in list(self._slices.items()):
            if not sl.pinned and epoch - sl.epoch > self.policy.ttl_epochs:
                events.append(self._evict(key, epoch, "ttl"))
        return events

    def _enforce(self, epoch: int) -> List[EvictionEvent]:
        events = self.purge_expired(epoch)
        while self._bytes > self.policy.cache_cap_bytes:
            victim = next(
                (k for k, s in self._slices.items() if not s.pinned), None
            )
            if victim is None:
                break  # only pinned slices remain; cap yields to pins
            events.append(self._evict(victim, epoch, "cap"))
        return events

    def _evict(self, key: str, epoch: int, reason: str) -> EvictionEvent:
        sl = self._slices.pop(key)
        self._bytes -= sl.size_bytes
        event = EvictionEvent(
            key=key, epoch=epoch, size_bytes=sl.size_bytes, reason=reason
        )
        self.evictions.append(event)
        return event


def ring_signal(
    *,
    signature_ok: bool,
    tail_spend_cap_usd: float = 0.0,
    rent_extraction_allowed: bool = False,
) -> str:
    """AMBER on evicted manifests; RED only on sig failure / BRK-04 breach."""
    if not signature_ok:
        return "RED"
    if tail_spend_cap_usd != 0.0 or rent_extraction_allowed is not False:
        return "RED"
    return "AMBER"
