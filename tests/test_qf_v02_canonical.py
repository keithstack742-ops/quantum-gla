import json
import random
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from qf_v02_canonical import (
    CanonicalizationError,
    EventRecordV2,
    FieldStateRecordV2,
    FieldStateV2,
    MeasurementResultV2,
    _topological_order,
    encode_journal,
    import_and_replay,
)


ROOT = Path(__file__).resolve().parents[1]


class TestQFCanonicalV2(unittest.TestCase):
    def setUp(self):
        self.state = FieldStateV2([1.0], [0.0])

    def test_golden_content_digest(self):
        self.assertEqual(
            self.state.content_id,
            "1329d09fbaf7d89be59ba68741d4f572c52e507700f3e2613967e94e77110fc9",
        )
        self.assertEqual(
            FieldStateV2([0.6, 0.8], [3.141592653589793, -0.125]).content_id,
            "e1f0aacf8361b3f57892a3801c2cbaaaa1751fe480abab3399cf970f14837e08",
        )

    def test_independent_node_digest(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js is not installed")
        result = subprocess.run(
            [node, str(ROOT / "tests" / "qf_v02_golden.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        expected = "\n".join(
            (
                self.state.content_id,
                FieldStateV2([0.6, 0.8], [3.141592653589793, -0.125]).content_id,
            )
        )
        self.assertEqual(result.stdout.strip(), expected)

    def test_content_and_record_identity_separation(self):
        first = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor-a", 7)
        same_instant = FieldStateRecordV2(
            self.state, "2026-12-17T07:00:00-05:00", "sensor-a", 7
        )
        later = FieldStateRecordV2(self.state, "2026-12-17T12:00:01Z", "sensor-a", 7)
        next_sequence = FieldStateRecordV2(
            self.state, "2026-12-17T12:00:00Z", "sensor-a", 8
        )
        self.assertEqual(first.content_id, later.content_id)
        self.assertEqual(first.record_id, same_instant.record_id)
        self.assertNotEqual(first.record_id, later.record_id)
        self.assertNotEqual(first.record_id, next_sequence.record_id)

    def test_phase_periodicity_and_signed_zero(self):
        left = FieldStateV2([1.0], [-0.0])
        right = FieldStateV2([1.0], [2.0 * 3.141592653589793])
        periodic = FieldStateV2([1.0], [2.0 * 3.141592653589793])
        self.assertEqual(left.phase, (0.0,))
        self.assertEqual(left.content_id, right.content_id)
        self.assertEqual(right.content_id, periodic.content_id)

    def test_rejects_invalid_states_and_timestamps(self):
        with self.assertRaises(CanonicalizationError):
            FieldStateV2([0.5], [0.0])
        with self.assertRaises(CanonicalizationError):
            FieldStateV2([1.0], [0.0, 1.0])
        with self.assertRaises(CanonicalizationError):
            FieldStateV2([float("nan")], [0.0])
        with self.assertRaises(CanonicalizationError):
            FieldStateV2([10**10000], [0.0])
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(self.state, "2026-12-17T12:00:00", "sensor-a", 1)
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(self.state, "2026-12-17T12:00:60Z", "sensor-a", 1)
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(self.state, "2026-12-17T12:00:00.1234567Z", "sensor-a", 1)
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(self.state, "2026-12-17X12:00:00Z", "sensor-a", 1)
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(
                self.state, "2026-12-17T12:00:00+00:00:30", "sensor-a", 1
            )
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(
                self.state,
                datetime(2026, 12, 17, 12, tzinfo=timezone(timedelta(seconds=30))),
                "sensor-a",
                1,
            )
        with self.assertRaises(CanonicalizationError):
            FieldStateRecordV2(
                self.state, "0001-01-01T00:00:00+23:59", "sensor-a", 1
            )

    def test_rejects_surrogate_metadata_keys_as_canonicalization_error(self):
        record = FieldStateRecordV2(
            self.state, "2026-12-17T12:00:00Z", "sensor-a", 1
        )
        with self.assertRaises(CanonicalizationError):
            MeasurementResultV2(
                (record.content_id,), "estimator", "1",
                {"\ud800": 1}, "2026-12-17T12:01:00Z",
            )

    def test_measurement_isolation_and_identity(self):
        record = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor-a", 1)
        baseline_content = record.content_id
        first = MeasurementResultV2(
            (record.content_id,), "entropy", "1.0", {"value": 0.25},
            "2026-12-17T12:01:00Z",
        )
        changed_estimator = MeasurementResultV2(
            (record.content_id,), "entropy", "1.1", {"value": 0.25},
            "2026-12-17T12:01:00Z",
        )
        changed_sources = MeasurementResultV2(
            ("0" * 64,), "entropy", "1.0", {"value": 0.25},
            "2026-12-17T12:01:00Z",
        )
        self.assertEqual(record.content_id, baseline_content)
        self.assertNotEqual(first.measurement_id, changed_estimator.measurement_id)
        self.assertNotEqual(first.measurement_id, changed_sources.measurement_id)
        integer_value = MeasurementResultV2(
            (record.content_id,), "count", "1", 1, "2026-12-17T12:01:00Z"
        )
        float_value = MeasurementResultV2(
            (record.content_id,), "count", "1", 1.0, "2026-12-17T12:01:00Z"
        )
        self.assertEqual(integer_value.measurement_id, float_value.measurement_id)
        with self.assertRaises(CanonicalizationError):
            MeasurementResultV2(
                (record.content_id,), "count", "1", 2**53,
                "2026-12-17T12:01:00Z",
            )

    def test_measurement_metadata_is_immutable(self):
        record = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor", 1)
        input_value = {"nested": [1, "e\u0301"]}
        measurement = MeasurementResultV2(
            (record.content_id,), "estimator", "1", input_value,
            "2026-12-17T12:01:00Z",
        )
        input_value["nested"].append(2)
        self.assertEqual(measurement.value["nested"], (1, "é"))
        with self.assertRaises(TypeError):
            measurement.value["new"] = "value"

    def test_import_replay_round_trip(self):
        input_record = FieldStateRecordV2(
            FieldStateV2([1.0], [0.0]), "2026-12-17T12:00:00Z", "sensor", 1
        )
        output_state = FieldStateV2([0.6, 0.8], [0.25, 1.5])
        output_record = FieldStateRecordV2(
            output_state, "2026-12-17T12:00:01Z", "processor", 1
        )
        measurement = MeasurementResultV2(
            (input_record.content_id,), "norm", "2", 1.0, "2026-12-17T12:00:02Z"
        )
        event = EventRecordV2(
            "fixture-transform", "1",
            (input_record.content_id,), (output_record.content_id,),
            {"target": "v2"}, (), "2026-12-17T12:00:01Z",
        )
        journal = encode_journal([input_record, output_record], [measurement], [event])
        states, measurements, events = import_and_replay(
            journal,
            {
                ("fixture-transform", "1"): lambda inputs, params, rng: (output_state,)
            },
        )
        self.assertEqual(len(states), 2)
        self.assertEqual(measurements[0].measurement_id, measurement.measurement_id)
        self.assertEqual(events[0].event_id, event.event_id)

    def test_import_rejects_tampering_missing_parent_and_unknown_operator(self):
        source = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor", 1)
        output = FieldStateRecordV2(
            FieldStateV2([0.6, 0.8], [0.2, 0.3]),
            "2026-12-17T12:00:01Z", "processor", 1,
        )
        event = EventRecordV2(
            "fixture-transform", "1", (source.content_id,), (output.content_id,),
            {}, (), "2026-12-17T12:00:01Z",
        )
        data = json.loads(encode_journal([source, output], events=[event]))
        data["events"][0]["parameters"]["changed"] = True
        with self.assertRaises(CanonicalizationError):
            import_and_replay(json.dumps(data), {})

        missing_parent = EventRecordV2(
            "fixture-transform", "1", (source.content_id,), (output.content_id,),
            {}, ("f" * 64,), "2026-12-17T12:00:01Z",
        )
        with self.assertRaises(CanonicalizationError):
            import_and_replay(
                encode_journal([source, output], events=[missing_parent]),
                {("fixture-transform", "1"): lambda _inputs, _params, _rng: (output.state,)},
            )
        with self.assertRaises(CanonicalizationError):
            import_and_replay(encode_journal([source, output], events=[event]), {})

    def test_import_rejects_cycles_duplicate_keys_and_invalid_state(self):
        a = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor", 1)
        with self.assertRaises(CanonicalizationError):
            _topological_order({"event-a": {"event-b"}, "event-b": {"event-a"}})
        with self.assertRaises(CanonicalizationError):
            _topological_order({"event-a": {"missing"}})
        with self.assertRaises(CanonicalizationError):
            import_and_replay('{"schema":"qf.v0.2","schema":"qf.v0.2"}', {})
        invalid = json.loads(encode_journal([a]))
        invalid["unexpected"] = True
        with self.assertRaises(CanonicalizationError):
            import_and_replay(json.dumps(invalid), {})

    def test_event_id_binds_all_event_fields_and_replay_output(self):
        source_id = self.state.content_id
        output = FieldStateV2([0.6, 0.8], [0.2, 0.3])
        output_id = output.content_id
        baseline = EventRecordV2(
            "fixture", "1", (source_id,), (output_id,), {"x": 1}, (),
            "2026-12-17T12:00:00Z",
        )
        variants = (
            EventRecordV2("other", "1", (source_id,), (output_id,), {"x": 1}, (), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "2", (source_id,), (output_id,), {"x": 1}, (), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "1", ("1" * 64,), (output_id,), {"x": 1}, (), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "1", (source_id,), ("2" * 64,), {"x": 1}, (), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "1", (source_id,), (output_id,), {"x": 2}, (), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "1", (source_id,), (output_id,), {"x": 1}, ("3" * 64,), "2026-12-17T12:00:00Z"),
            EventRecordV2("fixture", "1", (source_id,), (output_id,), {"x": 1}, (), "2026-12-17T12:00:01Z"),
            EventRecordV2(
                "fixture", "1", (source_id,), (output_id,), {"x": 1}, (),
                "2026-12-17T12:00:00Z", stochastic=True,
                rng_record={"algorithm": "pcg64", "state_before": "a", "state_after": "b"},
            ),
        )
        self.assertTrue(all(item.event_id != baseline.event_id for item in variants))

        source = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor", 1)
        result = FieldStateRecordV2(output, "2026-12-17T12:00:01Z", "processor", 1)
        with self.assertRaises(CanonicalizationError):
            import_and_replay(
                encode_journal([source, result], events=[baseline]),
                {("fixture", "1"): lambda _inputs, _params, _rng: (self.state,)},
            )

    def test_stochastic_event_requires_and_replays_rng_record(self):
        source = FieldStateRecordV2(self.state, "2026-12-17T12:00:00Z", "sensor", 1)
        output_state = FieldStateV2([0.6, 0.8], [0.2, 0.3])
        output = FieldStateRecordV2(
            output_state, "2026-12-17T12:00:01Z", "processor", 1
        )
        with self.assertRaises(CanonicalizationError):
            EventRecordV2(
                "sample", "1", (source.content_id,), (output.content_id,), {},
                (), "2026-12-17T12:00:01Z", stochastic=True,
            )
        rng = {
            "algorithm": "pcg64",
            "state_before": {"seed": 12, "counter": 0},
            "state_after": {"seed": 12, "counter": 1},
        }
        event = EventRecordV2(
            "sample", "1", (source.content_id,), (output.content_id,), {},
            (), "2026-12-17T12:00:01Z", stochastic=True, rng_record=rng,
        )
        seen_rng = []
        imported = import_and_replay(
            encode_journal([source, output], events=[event]),
            {("sample", "1"): lambda _inputs, _params, record: (seen_rng.append(record) or output_state,)},
        )
        self.assertEqual(imported[2][0].event_id, event.event_id)
        self.assertEqual(seen_rng, [rng])

    def test_fixed_seed_malformed_input_fuzz(self):
        rng = random.Random(20261217)
        allowlist = {}
        payloads = [b"", b"\xff", b'{"schema":"qf.v0.2","states":']
        payloads.extend(bytes(rng.randrange(256) for _ in range(rng.randrange(1, 128))) for _ in range(250))
        payloads.extend(
            json.dumps({"schema": "qf.v0.2", "states": value, "measurements": [], "events": []}).encode()
            for value in (None, {}, "states", [None], [rng.randrange(10**30)])
        )
        for payload in payloads:
            with self.subTest(payload=payload[:20]):
                with self.assertRaises(CanonicalizationError):
                    import_and_replay(payload, allowlist)
        for _ in range(100):
            dimension = rng.randrange(1, 16)
            amplitude = [rng.uniform(-10.0, 10.0) for _ in range(dimension)]
            amplitude[0] = 10.0
            phase = [rng.uniform(-100.0, 100.0) for _ in range(dimension)]
            with self.assertRaises(CanonicalizationError):
                FieldStateV2(amplitude, phase)
            with self.assertRaises(CanonicalizationError):
                FieldStateRecordV2(
                    self.state, f"invalid-{rng.randrange(10**9)}", "fuzz", 1
                )
        for index in range(100):
            left, right = f"cycle-{index}-a", f"cycle-{index}-b"
            with self.assertRaises(CanonicalizationError):
                _topological_order({left: {right}, right: {left}})


if __name__ == "__main__":
    unittest.main()
