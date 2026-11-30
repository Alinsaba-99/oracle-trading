"""Trading's transport boundary uses the producer's actual wire types."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Final

from intel_contracts import (
    SIGNALS_STREAM,
    ContractError,
    ImpactedAsset,
    QuoteSnapshot,
    ShockSignal,
    canonical_bytes,
    decode_as,
    stream_by_name,
)

__all__ = ["ImpactedAsset", "QuoteSnapshot", "ShockSignal", "decode_shock_signal"]

INTEL_SHOCK_FILTER: Final = "intel.shock.*"
NEUTRAL_MULTIPLIER: Final = 1.0
_MAX_WIRE_BYTES = stream_by_name(SIGNALS_STREAM).max_msg_size
_MAX_BIGINT = 2**63 - 1


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("duplicate JSON object key")
        result[key] = value
    return result


def decode_shock_signal(payload: bytes | str) -> ShockSignal:
    """Reject ambiguous JSON before applying the shared producer invariants."""
    try:
        # The typed decoder alone accepts repeated keys, including in nested
        # objects. Don't normalize these away into an apparently valid revision.
        json.loads(payload, object_pairs_hook=_unique_object)
    except ContractError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ContractError("invalid ShockSignal JSON") from exc
    return decode_as(payload, ShockSignal)


@dataclass(frozen=True, slots=True)
class ReceivedSignal:
    """A validated signal paired with both its canonical encoding and wire digest."""

    signal: ShockSignal
    signal_json: str
    raw_sha256: str
    payload_head: bytes
    ts_received_ns: int
    quote_synthetic: bool | None

    @classmethod
    def decode(
        cls, payload: bytes, *, ts_received_ns: int, quote_synthetic: bool | None
    ) -> ReceivedSignal:
        if len(payload) > _MAX_WIRE_BYTES:
            raise ContractError("shock_payload_too_large")
        try:
            signal = decode_shock_signal(payload)
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            # Don't propagate wire content into the quarantine reason or service logs.
            raise ContractError("invalid_shock_payload") from exc
        for timestamp in (
            signal.ts_event_ns,
            signal.ts_ingest_ns,
            signal.ts_triaged_ns,
            signal.ts_published_ns,
            signal.expires_at_ns,
        ):
            if timestamp is not None and not 0 <= timestamp <= _MAX_BIGINT:
                raise ContractError("shock_timestamp_out_of_range")
        try:
            canonical = canonical_bytes(signal)
            # Ensure archival decode uses exactly the same validated signal. A
            # payload whose canonical projection loses data is poison, not a DB retry.
            if decode_shock_signal(canonical) != signal:
                raise ContractError("shock_projection_is_lossy")
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            raise ContractError("invalid_shock_projection") from exc
        return cls(
            signal,
            canonical.decode("utf-8"),
            sha256(payload).hexdigest(),
            payload[:512],
            ts_received_ns,
            quote_synthetic,
        )
