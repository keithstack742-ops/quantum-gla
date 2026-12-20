# QF v0.2 canonical serialization candidate

This repository contains an implementation candidate, not a normative QF
standard. The Python API is in `qf_v02_canonical.py`; the test suite includes
golden vectors and a separately written Node.js digest implementation.

## Canonical byte profile

The transport journal is UTF-8 JSON. Its JSON spelling is not hashed. Import
rejects duplicate keys, non-finite constants, unknown fields, invalid UTF-8,
and documents larger than 16 MiB. Identity hashes are recomputed from the
typed binary profile below. Metadata has an explicit supported-type set, so
this profile does not depend on RFC 8785 number formatting.

All text is Unicode NFC followed by UTF-8 and a 32-bit little-endian byte
length. Metadata uses one-byte type tags: `n` null, `f` false, `t` true, `d`
finite IEEE-754 binary64, `s` text, `a` array, and `o` object. JSON numbers
are encoded as binary64 regardless of whether their source spelling looks
integral; integer values must be within the interoperable safe-integer range
`[-(2^53-1), 2^53-1]`. Thus `1` and `1.0` have the same metadata identity.
Arrays and objects start with a 32-bit little-endian item count.
Object keys must be strings; they are NFC-normalized, sorted by UTF-8 byte
sequence, and rejected if normalization creates duplicate keys. Unsupported
types, nesting deeper than 64, or
more than 100,000 metadata values are rejected. Floating negative zero is
encoded as positive zero.

`FieldStateV2` content bytes, in fixed order:

1. `QF-CONTENT` followed by NUL.
2. Length-prefixed schema (`qf.v0.2`), record kind (`FieldStateV2`),
   normalization policy (`amplitude_l2_unit`), and dtype (`binary64-le`).
3. Amplitude dimension (u32 LE), payload length in bytes (u64 LE), then
   binary64 amplitude entries.
4. Phase dimension (u32 LE), payload length in bytes (u64 LE), then binary64
   phase entries.

Amplitude and phase are non-empty, equal-length arrays of finite numbers.
Amplitude is validated without normalization: square each binary64 amplitude,
add the squares sequentially in array order using binary64 operations, then
require the result to lie between `(1 - 1e-12)^2` and `(1 + 1e-12)^2`.
Non-finite intermediate sums are rejected. Phase reduction is `fmod(x, 2π)`, add `2π`
for a negative remainder, and map zero or a rounded `2π` to positive zero.
This explicitly chooses the Python/JavaScript remainder behavior for this
profile; implementations must use truncation-based remainder, not language
operators with different negative-value semantics.

The domain prefixes are ASCII `QF-CONTENT`, `QF-RECORD`, `QF-MEASUREMENT`,
and `QF-EVENT`, each followed by one NUL byte. `content_id` is SHA-256 of
those state bytes. It excludes acquisition time, source namespace, sequence,
and all measurements. `record_id` hashes, in order, its domain prefix,
schema text, the 32 raw content digest bytes, NFC source namespace text,
signed 64-bit UTC microseconds since the Unix epoch, and unsigned 64-bit
sequence. Timestamps require an explicit offset, are
canonicalized to UTC at microsecond precision, and reject leap seconds and
greater precision. The accepted text grammar requires `YYYY-MM-DDTHH:MM:SS`
with optional 1–6 fraction digits and an explicit `Z` or `±HH:MM` offset.
Arbitrary date/time separators and offset-second precision are rejected.
The namespace plus sequence/time forms the observation
identity scope; global uniqueness is not claimed.

`measurement_id` hashes, in order, its domain prefix, schema text, ordered
source content IDs (u32 count, then length-prefixed lowercase hex strings),
estimator text, estimator-version text, typed metadata value, and signed
64-bit canonical UTC microseconds. Measurement values are deeply immutable
after construction and cannot alter a `FieldStateV2`.

`event_id` hashes, in order, its domain prefix, schema text, operator text,
operator-version text, ordered input and output content-ID lists (each encoded
as above), typed parameters, one stochastic-flag byte, optional typed RNG
record, ordered parent event IDs, and signed 64-bit canonical UTC
microseconds. The importer recomputes every
identity, validates references and parent ancestry, rejects cycles and
multiple producers for one content ID, and replays only operators explicitly
provided in the caller's `(operator, version)` allow-list. A replay result is
accepted only when its output state content IDs match the event.

Event payloads also bind a `stochastic` flag and an optional RNG record. A
stochastic event must provide exactly `algorithm`, `state_before`, and
`state_after`; deterministic events must omit it. The allow-listed replay
operator receives this record and is responsible for consuming it
deterministically. RNG state is metadata under the same typed encoding. The
event encoding places this flag and, when true, the typed RNG record after
parameters and before parent IDs. The importer caps the journal at 16 MiB,
event-parent edges at 200,000, and aggregate ancestry traversal at 1,000,000
visits.

## Golden vectors

| State | Expected `content_id` |
|---|---|
| amplitude `[1.0]`, phase `[0.0]` | `1329d09fbaf7d89be59ba68741d4f572c52e507700f3e2613967e94e77110fc9` |
| amplitude `[0.6, 0.8]`, phase `[π, -0.125]` | `e1f0aacf8361b3f57892a3801c2cbaaaa1751fe480abab3399cf970f14837e08` |

| Invalid vector | Expected result |
|---|---|
| amplitude `[]`, phase `[]` | reject: state arrays must be non-empty |
| amplitude `[0.5]`, phase `[0.0]` | reject: amplitude is not unit L2 norm |
| amplitude `[1.0]`, phase `[NaN]` | reject: non-finite state value |
| amplitude `[1.0]`, phase `[0.0, 1.0]` | reject: dimension mismatch |

`tests/qf_v02_golden.js` independently reconstructs both vectors' bytes and
verifies their SHA-256 digests. The test corpus also covers invalid states,
timestamps, duplicate JSON keys, unknown fields, changed identities, missing
parents, cycles, and replay mismatches. The fixed-seed malformed-input test is
a bounded regression fuzzer, not coverage-guided fuzzing; production
conformance still needs a sustained coverage-guided fuzz campaign and a
broader independent implementation.

## Current scope and limitations

The prototype implements state, measurement, and event records; journal
transport; identity verification; graph validation; allow-listed replay; and
cross-language state-digest checks. It does not provide digital signatures,
global source-namespace registration, leap-second support, payload streaming,
or a persistent journal store. Schema evolution and a long-term normative
compatibility policy remain open.
