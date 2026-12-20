"""Canonical serialization candidate for QF v0.2.

The binary profile is deliberately independent of JSON formatting. JSON is only
the transport for journals; identities are recomputed from the typed encoding
defined here.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import re
import struct
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence


SCHEMA_VERSION = "qf.v0.2"
NORMALIZATION_POLICY = "amplitude_l2_unit"
MAX_JOURNAL_BYTES = 16 * 1024 * 1024
MAX_ARRAY_ITEMS = 1_000_000
MAX_METADATA_DEPTH = 64
MAX_METADATA_ITEMS = 100_000
MAX_GRAPH_EDGES = 200_000
MAX_ANCESTRY_VISITS = 1_000_000
_TWO_PI = 2.0 * math.pi
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T"
    r"\d{2}:\d{2}:\d{2}"
    r"(?:\.\d{1,6})?"
    r"(?:Z|[+-]\d{2}:\d{2})$"
)


class CanonicalizationError(ValueError):
    """Raised when an input is outside the canonical profile."""


def _text(value: str) -> bytes:
    if not isinstance(value, str):
        raise CanonicalizationError("text fields must be strings")
    normalized = unicodedata.normalize("NFC", value)
    try:
        encoded = normalized.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalizationError("text contains invalid Unicode") from exc
    if len(encoded) > MAX_JOURNAL_BYTES:
        raise CanonicalizationError("text field exceeds size limit")
    return struct.pack("<I", len(encoded)) + encoded


def _float64(value: float) -> bytes:
    if not math.isfinite(value):
        raise CanonicalizationError("non-finite numbers are not supported")
    if value == 0.0:
        value = 0.0
    return struct.pack("<d", value)


def _encode_metadata(value: Any, depth: int, count: list[int]) -> bytes:
    count[0] += 1
    if count[0] > MAX_METADATA_ITEMS:
        raise CanonicalizationError("metadata item limit exceeded")
    if depth > MAX_METADATA_DEPTH:
        raise CanonicalizationError("metadata nesting limit exceeded")

    if value is None:
        return b"n"
    if value is False:
        return b"f"
    if value is True:
        return b"t"
    if isinstance(value, int):
        if not -(1 << 53) < value < (1 << 53):
            raise CanonicalizationError("metadata integer exceeds the interoperable safe-integer range")
        return b"d" + _float64(float(value))
    if isinstance(value, float):
        return b"d" + _float64(value)
    if isinstance(value, str):
        return b"s" + _text(value)
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_METADATA_ITEMS:
            raise CanonicalizationError("metadata array exceeds item limit")
        parts = [b"a", struct.pack("<I", len(value))]
        parts.extend(_encode_metadata(item, depth + 1, count) for item in value)
        return b"".join(parts)
    if isinstance(value, Mapping):
        if len(value) > MAX_METADATA_ITEMS:
            raise CanonicalizationError("metadata object exceeds item limit")
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError("metadata object keys must be strings")
            canonical_key = unicodedata.normalize("NFC", key)
            if canonical_key in normalized:
                raise CanonicalizationError("metadata keys collide after NFC normalization")
            normalized[canonical_key] = item
        encoded_keys: dict[str, bytes] = {}
        for key in normalized:
            try:
                encoded_keys[key] = key.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise CanonicalizationError("metadata key contains invalid Unicode") from exc
        keys = sorted(normalized, key=lambda key: encoded_keys[key])
        parts = [b"o", struct.pack("<I", len(keys))]
        for key in keys:
            parts.append(_text(key))
            parts.append(_encode_metadata(normalized[key], depth + 1, count))
        return b"".join(parts)
    raise CanonicalizationError(f"unsupported metadata type: {type(value).__name__}")


def _metadata(value: Any) -> bytes:
    """Encode restricted metadata and enforce the total encoded-size limit."""
    encoded = _encode_metadata(value, 0, [0])
    if len(encoded) > MAX_JOURNAL_BYTES:
        raise CanonicalizationError("metadata payload exceeds size limit")
    return encoded


def _freeze_metadata(value: Any) -> Any:
    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError("metadata object keys must be strings")
            key = unicodedata.normalize("NFC", key)
            if key in frozen:
                raise CanonicalizationError("metadata keys collide after NFC normalization")
            frozen[key] = _freeze_metadata(item)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_metadata(item) for item in value)
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    return value


def _thaw_metadata(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_metadata(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_metadata(item) for item in value]
    return value


def _float_array(values: Sequence[float], name: str) -> tuple[float, ...]:
    if not isinstance(values, (list, tuple)) or not values:
        raise CanonicalizationError(f"{name} must be a non-empty array")
    if len(values) > MAX_ARRAY_ITEMS:
        raise CanonicalizationError(f"{name} exceeds item limit")
    result: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CanonicalizationError(f"{name} values must be numeric")
        try:
            value = float(value)
        except OverflowError as exc:
            raise CanonicalizationError(f"{name} values must be finite") from exc
        if not math.isfinite(value):
            raise CanonicalizationError(f"{name} values must be finite")
        result.append(0.0 if value == 0.0 else value)
    return tuple(result)


def _canonical_phase(value: float) -> float:
    reduced = math.fmod(value, _TWO_PI)
    if reduced < 0.0:
        reduced += _TWO_PI
    if reduced >= _TWO_PI or reduced == 0.0:
        return 0.0
    return reduced


def _timestamp(value: str | datetime) -> tuple[datetime, int, str]:
    if isinstance(value, str):
        try:
            encoded_timestamp = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CanonicalizationError("timestamp contains invalid Unicode") from exc
        if len(encoded_timestamp) > 64:
            raise CanonicalizationError("timestamp exceeds size limit")
        if not _ISO_TIMESTAMP_RE.fullmatch(value):
            raise CanonicalizationError("timestamp must use canonical ISO-8601 form")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CanonicalizationError("timestamp must be valid ISO-8601") from exc
        if "." in value:
            fraction = value.split(".", 1)[1].split("+", 1)[0].split("-", 1)[0]
            if fraction.endswith("Z"):
                fraction = fraction[:-1]
            if len(fraction) > 6:
                raise CanonicalizationError("timestamp precision is limited to microseconds")
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise CanonicalizationError("timestamp must be an aware datetime or ISO-8601 string")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CanonicalizationError("timestamp must include a timezone")
    offset = parsed.utcoffset()
    if offset.microseconds or offset.total_seconds() % 60:
        raise CanonicalizationError("timestamp offset must use minute precision")
    try:
        utc = parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise CanonicalizationError("timestamp UTC conversion is outside the supported range") from exc
    delta = utc - _EPOCH
    micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    canonical = utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
    return utc, micros, canonical


def _digest(data: bytes) -> str:
    if len(data) > MAX_JOURNAL_BYTES:
        raise CanonicalizationError("canonical payload exceeds size limit")
    return hashlib.sha256(data).hexdigest()


def _digest_bytes(value: str) -> bytes:
    if not isinstance(value, str) or len(value) != 64:
        raise CanonicalizationError("digest must be a 32-byte lowercase SHA-256 hex value")
    try:
        result = bytes.fromhex(value)
    except ValueError as exc:
        raise CanonicalizationError("invalid SHA-256 digest") from exc
    if value != value.lower() or len(result) != 32:
        raise CanonicalizationError("digest must be a 32-byte lowercase SHA-256 hex value")
    return result


def _pack_strings(values: Sequence[str]) -> bytes:
    if len(values) > MAX_ARRAY_ITEMS:
        raise CanonicalizationError("string list exceeds item limit")
    encoded = [struct.pack("<I", len(values))]
    total = 4
    for value in values:
        item = _text(value)
        total += len(item)
        if total > MAX_JOURNAL_BYTES:
            raise CanonicalizationError("string list exceeds payload size limit")
        encoded.append(item)
    return b"".join(encoded)


@dataclass(frozen=True)
class FieldStateV2:
    amplitude: tuple[float, ...]
    phase: tuple[float, ...]
    schema: str = SCHEMA_VERSION
    normalization_policy: str = NORMALIZATION_POLICY

    def __init__(
        self,
        amplitude: Sequence[float],
        phase: Sequence[float],
        schema: str = SCHEMA_VERSION,
        normalization_policy: str = NORMALIZATION_POLICY,
    ):
        if schema != SCHEMA_VERSION:
            raise CanonicalizationError(f"unsupported schema: {schema!r}")
        if normalization_policy != NORMALIZATION_POLICY:
            raise CanonicalizationError(f"unsupported normalization policy: {normalization_policy!r}")
        amplitudes = _float_array(amplitude, "amplitude")
        phases = _float_array(phase, "phase")
        if len(amplitudes) != len(phases):
            raise CanonicalizationError("amplitude and phase dimensions must match")
        if 16 * len(amplitudes) > MAX_JOURNAL_BYTES:
            raise CanonicalizationError("state numeric payload exceeds size limit")
        squared_norm = 0.0
        for value in amplitudes:
            squared_norm += value * value
            if not math.isfinite(squared_norm):
                raise CanonicalizationError("amplitude norm is not finite")
        lower = (1.0 - 1e-12) ** 2
        upper = (1.0 + 1e-12) ** 2
        if not lower <= squared_norm <= upper:
            raise CanonicalizationError("amplitude must have unit L2 norm")
        object.__setattr__(self, "amplitude", amplitudes)
        object.__setattr__(self, "phase", tuple(_canonical_phase(value) for value in phases))
        object.__setattr__(self, "schema", schema)
        object.__setattr__(self, "normalization_policy", normalization_policy)

    def canonical_bytes(self) -> bytes:
        amplitude = b"".join(_float64(value) for value in self.amplitude)
        phase = b"".join(_float64(value) for value in self.phase)
        return (
            b"QF-CONTENT\x00"
            + _text(self.schema)
            + _text("FieldStateV2")
            + _text(self.normalization_policy)
            + _text("binary64-le")
            + struct.pack("<I", len(self.amplitude))
            + struct.pack("<Q", len(amplitude))
            + amplitude
            + struct.pack("<I", len(self.phase))
            + struct.pack("<Q", len(phase))
            + phase
        )

    @property
    def content_id(self) -> str:
        return _digest(self.canonical_bytes())


@dataclass(frozen=True)
class FieldStateRecordV2:
    state: FieldStateV2
    acquired_at: str | datetime
    source_namespace: str
    sequence: int

    def __post_init__(self) -> None:
        if not isinstance(self.state, FieldStateV2):
            raise CanonicalizationError("record state must be a FieldStateV2")
        _, _, canonical = _timestamp(self.acquired_at)
        object.__setattr__(self, "acquired_at", canonical)
        if not isinstance(self.source_namespace, str):
            raise CanonicalizationError("source namespace must be a string")
        object.__setattr__(self, "source_namespace", unicodedata.normalize("NFC", self.source_namespace))
        if not self.source_namespace:
            raise CanonicalizationError("source namespace must not be empty")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or not 0 <= self.sequence < (1 << 64):
            raise CanonicalizationError("sequence must be an unsigned 64-bit integer")

    @property
    def content_id(self) -> str:
        return self.state.content_id

    @property
    def record_id(self) -> str:
        _, micros, _ = _timestamp(self.acquired_at)
        payload = (
            b"QF-RECORD\x00"
            + _text(self.schema)
            + _digest_bytes(self.content_id)
            + _text(self.source_namespace)
            + struct.pack("<q", micros)
            + struct.pack("<Q", self.sequence)
        )
        return _digest(payload)

    @property
    def schema(self) -> str:
        return self.state.schema

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "amplitude": list(self.state.amplitude),
            "phase": list(self.state.phase),
            "normalization_policy": self.state.normalization_policy,
            "content_id": self.content_id,
            "record_id": self.record_id,
            "acquired_at": self.acquired_at,
            "source_namespace": self.source_namespace,
            "sequence": self.sequence,
        }


@dataclass(frozen=True)
class MeasurementResultV2:
    source_content_ids: tuple[str, ...]
    estimator: str
    estimator_version: str
    value: Any
    measured_at: str | datetime
    schema: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema != SCHEMA_VERSION:
            raise CanonicalizationError(f"unsupported schema: {self.schema!r}")
        if not isinstance(self.source_content_ids, (list, tuple)):
            raise CanonicalizationError("measurement source IDs must be an array")
        object.__setattr__(self, "source_content_ids", tuple(self.source_content_ids))
        if not self.source_content_ids:
            raise CanonicalizationError("measurement requires at least one source content ID")
        for item in self.source_content_ids:
            _digest_bytes(item)
        if not isinstance(self.estimator, str) or not isinstance(self.estimator_version, str):
            raise CanonicalizationError("estimator and estimator version must be strings")
        object.__setattr__(self, "estimator", unicodedata.normalize("NFC", self.estimator))
        object.__setattr__(self, "estimator_version", unicodedata.normalize("NFC", self.estimator_version))
        if not self.estimator or not self.estimator_version:
            raise CanonicalizationError("estimator and estimator version must not be empty")
        _, _, canonical = _timestamp(self.measured_at)
        object.__setattr__(self, "measured_at", canonical)
        _metadata(self.value)
        object.__setattr__(self, "value", _freeze_metadata(self.value))

    @property
    def measurement_id(self) -> str:
        _, micros, _ = _timestamp(self.measured_at)
        return _digest(
            b"QF-MEASUREMENT\x00"
            + _text(self.schema)
            + _pack_strings(self.source_content_ids)
            + _text(self.estimator)
            + _text(self.estimator_version)
            + _metadata(self.value)
            + struct.pack("<q", micros)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "source_content_ids": list(self.source_content_ids),
            "estimator": self.estimator,
            "estimator_version": self.estimator_version,
            "value": _thaw_metadata(self.value),
            "measured_at": self.measured_at,
            "measurement_id": self.measurement_id,
        }


@dataclass(frozen=True)
class EventRecordV2:
    operator: str
    operator_version: str
    input_content_ids: tuple[str, ...]
    output_content_ids: tuple[str, ...]
    parameters: Mapping[str, Any]
    parent_event_ids: tuple[str, ...]
    event_time: str | datetime
    schema: str = SCHEMA_VERSION
    stochastic: bool = False
    rng_record: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.schema != SCHEMA_VERSION:
            raise CanonicalizationError(f"unsupported schema: {self.schema!r}")
        if not all(
            isinstance(value, (list, tuple))
            for value in (self.input_content_ids, self.output_content_ids, self.parent_event_ids)
        ):
            raise CanonicalizationError("event identity lists must be arrays")
        object.__setattr__(self, "input_content_ids", tuple(self.input_content_ids))
        object.__setattr__(self, "output_content_ids", tuple(self.output_content_ids))
        object.__setattr__(self, "parent_event_ids", tuple(self.parent_event_ids))
        if not isinstance(self.operator, str) or not isinstance(self.operator_version, str):
            raise CanonicalizationError("operator and version must be strings")
        if not self.operator or not self.operator_version:
            raise CanonicalizationError("operator and version must not be empty")
        object.__setattr__(self, "operator", unicodedata.normalize("NFC", self.operator))
        object.__setattr__(self, "operator_version", unicodedata.normalize("NFC", self.operator_version))
        if not self.output_content_ids:
            raise CanonicalizationError("event requires at least one output content ID")
        for item in (*self.input_content_ids, *self.output_content_ids, *self.parent_event_ids):
            _digest_bytes(item)
        if len(set(self.output_content_ids)) != len(self.output_content_ids):
            raise CanonicalizationError("event output content IDs must be unique")
        if len(set(self.parent_event_ids)) != len(self.parent_event_ids):
            raise CanonicalizationError("event parent IDs must be unique")
        _, _, canonical = _timestamp(self.event_time)
        object.__setattr__(self, "event_time", canonical)
        if not isinstance(self.parameters, Mapping):
            raise CanonicalizationError("event parameters must be an object")
        if not isinstance(self.stochastic, bool):
            raise CanonicalizationError("stochastic must be a boolean")
        object.__setattr__(self, "parameters", dict(self.parameters))
        _metadata(self.parameters)
        object.__setattr__(self, "parameters", _freeze_metadata(self.parameters))
        if self.stochastic:
            if not isinstance(self.rng_record, Mapping):
                raise CanonicalizationError("stochastic events require an RNG record")
            if set(self.rng_record) != {"algorithm", "state_before", "state_after"}:
                raise CanonicalizationError(
                    "RNG record must contain algorithm, state_before, and state_after"
                )
            if not isinstance(self.rng_record["algorithm"], str) or not self.rng_record["algorithm"]:
                raise CanonicalizationError("RNG algorithm must be a non-empty string")
            if self.rng_record["state_before"] is None or self.rng_record["state_after"] is None:
                raise CanonicalizationError("RNG state_before and state_after must be present")
            _metadata(self.rng_record)
            object.__setattr__(self, "rng_record", _freeze_metadata(self.rng_record))
        elif self.rng_record is not None:
            raise CanonicalizationError("deterministic events must not include an RNG record")

    @property
    def event_id(self) -> str:
        _, micros, _ = _timestamp(self.event_time)
        return _digest(
            b"QF-EVENT\x00"
            + _text(self.schema)
            + _text(self.operator)
            + _text(self.operator_version)
            + _pack_strings(self.input_content_ids)
            + _pack_strings(self.output_content_ids)
            + _metadata(self.parameters)
            + (b"\x01" if self.stochastic else b"\x00")
            + (_metadata(self.rng_record) if self.rng_record is not None else b"")
            + _pack_strings(self.parent_event_ids)
            + struct.pack("<q", micros)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "operator": self.operator,
            "operator_version": self.operator_version,
            "input_content_ids": list(self.input_content_ids),
            "output_content_ids": list(self.output_content_ids),
            "parameters": _thaw_metadata(self.parameters),
            "parent_event_ids": list(self.parent_event_ids),
            "event_time": self.event_time,
            "stochastic": self.stochastic,
            "rng_record": _thaw_metadata(self.rng_record),
            "event_id": self.event_id,
        }


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CanonicalizationError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise CanonicalizationError(f"non-finite JSON number: {value}")


def _strict_object(value: Any, required: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CanonicalizationError(f"{label} must be an object")
    missing = required - value.keys()
    unknown = value.keys() - required
    if missing:
        raise CanonicalizationError(f"{label} missing required fields: {sorted(missing)}")
    if unknown:
        raise CanonicalizationError(f"{label} has unknown fields: {sorted(unknown)}")
    return value


def _from_state_record(data: Any) -> FieldStateRecordV2:
    fields = {
        "schema", "amplitude", "phase", "normalization_policy", "content_id",
        "record_id", "acquired_at", "source_namespace", "sequence",
    }
    obj = _strict_object(data, fields, "state record")
    state = FieldStateV2(obj["amplitude"], obj["phase"], obj["schema"], obj["normalization_policy"])
    record = FieldStateRecordV2(state, obj["acquired_at"], obj["source_namespace"], obj["sequence"])
    if record.content_id != obj["content_id"] or record.record_id != obj["record_id"]:
        raise CanonicalizationError("state record identity verification failed")
    return record


def _from_measurement(data: Any) -> MeasurementResultV2:
    fields = {
        "schema", "source_content_ids", "estimator", "estimator_version",
        "value", "measured_at", "measurement_id",
    }
    obj = _strict_object(data, fields, "measurement")
    if not isinstance(obj["source_content_ids"], list):
        raise CanonicalizationError("measurement source IDs must be an array")
    measurement = MeasurementResultV2(
        tuple(obj["source_content_ids"]), obj["estimator"], obj["estimator_version"],
        obj["value"], obj["measured_at"], obj["schema"],
    )
    if measurement.measurement_id != obj["measurement_id"]:
        raise CanonicalizationError("measurement identity verification failed")
    return measurement


def _from_event(data: Any) -> EventRecordV2:
    fields = {
        "schema", "operator", "operator_version", "input_content_ids",
        "output_content_ids", "parameters", "parent_event_ids", "event_time",
        "stochastic", "rng_record", "event_id",
    }
    obj = _strict_object(data, fields, "event")
    if not all(isinstance(obj[key], list) for key in ("input_content_ids", "output_content_ids", "parent_event_ids")):
        raise CanonicalizationError("event identity lists must be arrays")
    event = EventRecordV2(
        obj["operator"], obj["operator_version"], tuple(obj["input_content_ids"]),
        tuple(obj["output_content_ids"]), obj["parameters"], tuple(obj["parent_event_ids"]),
        obj["event_time"], obj["schema"], obj["stochastic"], obj["rng_record"],
    )
    if event.event_id != obj["event_id"]:
        raise CanonicalizationError("event identity verification failed")
    return event


def _topological_order(parents: Mapping[str, set[str]]) -> list[str]:
    if sum(len(items) for items in parents.values()) > MAX_GRAPH_EDGES:
        raise CanonicalizationError("event graph exceeds edge limit")
    dependents: dict[str, list[str]] = {event_id: [] for event_id in parents}
    remaining: dict[str, int] = {}
    for event_id, parent_ids in parents.items():
        remaining[event_id] = len(parent_ids)
        for parent_id in parent_ids:
            if parent_id not in parents:
                raise CanonicalizationError("event references missing parent")
            dependents[parent_id].append(event_id)
    ready = [event_id for event_id, count in remaining.items() if count == 0]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        event_id = heapq.heappop(ready)
        ordered.append(event_id)
        for dependent in dependents[event_id]:
            remaining[dependent] -= 1
            if remaining[dependent] == 0:
                heapq.heappush(ready, dependent)
    if len(ordered) != len(parents):
        raise CanonicalizationError("event ancestry contains a cycle")
    return ordered


ReplayOperator = Callable[
    [tuple[FieldStateV2, ...], Mapping[str, Any], Mapping[str, Any] | None],
    Sequence[FieldStateV2],
]


def import_and_replay(
    payload: str | bytes,
    operator_allowlist: Mapping[tuple[str, str], ReplayOperator],
) -> tuple[tuple[FieldStateRecordV2, ...], tuple[MeasurementResultV2, ...], tuple[EventRecordV2, ...]]:
    """Validate a journal, then replay each event using explicitly allow-listed operators."""
    if isinstance(payload, str):
        try:
            raw = payload.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise CanonicalizationError("journal contains invalid Unicode") from exc
    elif isinstance(payload, bytes):
        raw = payload
    else:
        raise CanonicalizationError("journal must be UTF-8 text or bytes")
    if len(raw) > MAX_JOURNAL_BYTES:
        raise CanonicalizationError("journal exceeds size limit")
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise CanonicalizationError("invalid or excessively nested journal JSON") from exc
    root = _strict_object(data, {"schema", "states", "measurements", "events"}, "journal")
    if root["schema"] != SCHEMA_VERSION:
        raise CanonicalizationError(f"unsupported journal schema: {root['schema']!r}")
    if not all(isinstance(root[key], list) for key in ("states", "measurements", "events")):
        raise CanonicalizationError("journal states, measurements, and events must be arrays")
    if any(len(root[key]) > MAX_ARRAY_ITEMS for key in ("states", "measurements", "events")):
        raise CanonicalizationError("journal record count exceeds item limit")

    states = tuple(_from_state_record(item) for item in root["states"])
    measurements = tuple(_from_measurement(item) for item in root["measurements"])
    events = tuple(_from_event(item) for item in root["events"])
    records_by_id = {record.record_id: record for record in states}
    contents: dict[str, FieldStateV2] = {}
    for record in states:
        existing = contents.get(record.content_id)
        if existing is not None and existing != record.state:
            raise CanonicalizationError("content ID collision with different state")
        contents[record.content_id] = record.state
    if len(records_by_id) != len(states):
        raise CanonicalizationError("duplicate record IDs")
    measurement_ids = [item.measurement_id for item in measurements]
    if len(set(measurement_ids)) != len(measurements):
        raise CanonicalizationError("duplicate measurement IDs")
    for item in measurements:
        if any(content_id not in contents for content_id in item.source_content_ids):
            raise CanonicalizationError("measurement references missing source content")

    events_by_id: dict[str, EventRecordV2] = {}
    producer: dict[str, str] = {}
    for event in events:
        if event.event_id in events_by_id:
            raise CanonicalizationError("duplicate event IDs")
        events_by_id[event.event_id] = event
        for output in event.output_content_ids:
            if output not in contents:
                raise CanonicalizationError("event references missing output content")
            if output in producer:
                raise CanonicalizationError("content has multiple producing events")
            producer[output] = event.event_id
        if any(item not in contents for item in event.input_content_ids):
            raise CanonicalizationError("event references missing input content")

    parents: dict[str, set[str]] = {}
    for event in events:
        if any(parent not in events_by_id for parent in event.parent_event_ids):
            raise CanonicalizationError("event references missing parent")
        if len(set(event.parent_event_ids)) != len(event.parent_event_ids):
            raise CanonicalizationError("event has duplicate parents")
        parents[event.event_id] = set(event.parent_event_ids)

    ordered_ids = _topological_order(parents)
    ordered = [events_by_id[event_id] for event_id in ordered_ids]
    ancestry_visits = 0
    for event in ordered:
        required = {
            producer[content_id]
            for content_id in event.input_content_ids
            if content_id in producer
        }
        if not required:
            continue
        stack = list(parents[event.event_id])
        seen: set[str] = set()
        while stack and required:
            parent_id = stack.pop()
            if parent_id in seen:
                continue
            seen.add(parent_id)
            ancestry_visits += 1
            if ancestry_visits > MAX_ANCESTRY_VISITS:
                raise CanonicalizationError("event ancestry validation budget exceeded")
            required.discard(parent_id)
            stack.extend(parents[parent_id] - seen)
        if required:
            raise CanonicalizationError("event input producer is not in its parent ancestry")

    replayed: dict[str, FieldStateV2] = {
        record.content_id: record.state
        for record in states
        if record.content_id not in producer
    }
    for event in ordered:
        operation = operator_allowlist.get((event.operator, event.operator_version))
        if operation is None:
            raise CanonicalizationError(
                f"operator is not allow-listed: {event.operator}@{event.operator_version}"
            )
        try:
            input_states = tuple(replayed[item] for item in event.input_content_ids)
        except KeyError as exc:
            raise CanonicalizationError("event input is unavailable at replay time") from exc
        outputs = tuple(
            operation(input_states, event.parameters, _thaw_metadata(event.rng_record))
        )
        if len(outputs) != len(event.output_content_ids):
            raise CanonicalizationError("replay output count does not match event")
        for expected_id, output in zip(event.output_content_ids, outputs):
            if not isinstance(output, FieldStateV2) or output.content_id != expected_id:
                raise CanonicalizationError("replay output content ID mismatch")
            replayed[expected_id] = output
    return states, measurements, events


def encode_journal(
    states: Iterable[FieldStateRecordV2],
    measurements: Iterable[MeasurementResultV2] = (),
    events: Iterable[EventRecordV2] = (),
) -> str:
    """Serialize a journal transport document; identity uses canonical binary encoding."""
    document = {
        "schema": SCHEMA_VERSION,
        "states": [item.to_dict() for item in states],
        "measurements": [item.to_dict() for item in measurements],
        "events": [item.to_dict() for item in events],
    }
    try:
        encoded = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise CanonicalizationError("journal contains values not representable as JSON") from exc
    try:
        encoded_bytes = encoded.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalizationError("journal contains invalid Unicode") from exc
    if len(encoded_bytes) > MAX_JOURNAL_BYTES:
        raise CanonicalizationError("journal exceeds size limit")
    return encoded
