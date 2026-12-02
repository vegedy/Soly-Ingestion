import gzip
import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from confluent_kafka import Consumer, KafkaError, TopicPartition, admin

from soly_ingestion import replay
from soly_ingestion.raw import (
    Payload,
    ReplayError,
    instant,
    measurement,
    metadata,
    profile,
)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/replay"
PROFILE = ROOT / "contracts/v1/examples/sensor-profile.json"
START = instant("2026-10-06T11:00:00Z", "test")
END = START + timedelta(seconds=20)
WINDOW = replay.Window(START, END, 2)
INSTALLATION = "demo_001"
PROFILE_IDS = profile(PROFILE, INSTALLATION)
SIDE = metadata(DEMO / "metadata.json", START)
RAW = {"ts": "2026-10-06T13:00:00+02:00", "entity_id": "sensor.demo_pv", "state": "0"}
BASE = {"schema_version": 1, "installation_id": INSTALLATION}
M: Payload = {
    "schema_version": 1,
    "installation_id": INSTALLATION,
    "event_type": "measurement",
}
T = {**BASE, "event_type": "tick"}
EXPECTED = [
    {
        **M,
        "entity_id": "sensor.demo_pv",
        "state": "2.629",
        "ts": "2026-10-06T10:59:57.918502Z",
        "measurement_kind": "snapshot",
        "valid_from": "2026-10-06T11:00:00.000000Z",
    },
    {**T, "ts": "2026-10-06T11:00:00.000000Z"},
    {
        **M,
        "entity_id": "sensor.demo_grid",
        "state": "-0.0100",
        "ts": "2026-10-06T11:00:10.000000Z",
        "measurement_kind": "change",
    },
    {**T, "ts": "2026-10-06T11:00:10.000000Z"},
    {
        **M,
        "entity_id": "sensor.demo_soc_1",
        "state": "unknown",
        "ts": "2026-10-06T11:00:10.000001Z",
        "measurement_kind": "change",
    },
    {**T, "ts": "2026-10-06T11:00:20.000000Z"},
    {**T, "ts": "2026-10-06T11:00:30.000000Z"},
]


def cli_args(topic: str, broker: str) -> list[str]:
    return [
        "--input",
        str(DEMO / "events.jsonl"),
        "--metadata",
        str(DEMO / "metadata.json"),
        "--profile",
        str(PROFILE),
        "--installation-id",
        INSTALLATION,
        "--broker",
        broker,
        "--topic",
        topic,
        "--start",
        "2026-10-06T13:00:00+02:00",
        "--end",
        "2026-10-06T11:00:20Z",
        "--drain-ticks",
        "2",
    ]


def test_gzip_and_schedule(tmp_path: Path) -> None:
    path = tmp_path / "demo.gz"
    path.write_bytes(gzip.compress((DEMO / "events.jsonl").read_bytes()))
    events = replay.records(path, INSTALLATION, PROFILE_IDS, SIDE)
    assert [v for _, v in replay.schedule(events, WINDOW, INSTALLATION)] == EXPECTED


@pytest.mark.parametrize(
    "at",
    [
        "2026-01-01",
        "2026-01-01T10:00:00",
        "2026-01-01T10:00:00-00:00",
        "2026-01-01T10:00:60Z",
        "2026-01-01T10:00:00.1234567Z",
        "2026-01-01T10:00:00+01:60",
        "2026-02-29T00:00:00Z",
        "0001-01-01T00:00:00+01:00",
    ],
)
def test_invalid_times(at: str) -> None:
    with pytest.raises(ReplayError, match="INVALID_TIMESTAMP"):
        instant(at, "line 2 /ts")


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ({"installation_id": "forged"}, "FIELDS"),
        ({"event_type": "tick"}, "FIELDS"),
        ({"schema_version": 1}, "FIELDS"),
        ({"valid_from": RAW["ts"]}, "FIELDS"),
        ({"state": 0}, "STATE_TYPE"),
        ({"measurement_kind": "snapshot"}, "FIELDS"),
        ({"measurement_kind": None}, "KIND"),
        ({"entity_id": "sensor.unknown"}, "UNKNOWN_ENTITY"),
        (
            {"measurement_kind": "snapshot", "valid_from": "2026-01-01T00:00:00Z"},
            "SNAPSHOT_BOUNDARY",
        ),
    ],
)
def test_bad_event(extra: dict[str, object], code: str) -> None:
    with pytest.raises(ReplayError, match=code):
        measurement(
            json.dumps(RAW | extra).encode(), 2, INSTALLATION, PROFILE_IDS, SIDE
        )


def test_explicit_and_legacy_snapshots() -> None:
    fields = {
        "measurement_kind": "snapshot",
        "valid_from": "2026-10-06T11:00:00.000001Z",
    }
    data = json.dumps(RAW | fields).encode()
    at, payload = measurement(data, 2, INSTALLATION, PROFILE_IDS, None)
    assert at == START + timedelta(microseconds=1)
    assert payload["valid_from"] == fields["valid_from"]
    with pytest.raises(ReplayError, match="REPLAY_EXPLICIT_LINE"):
        measurement(data, 1, INSTALLATION, PROFILE_IDS, SIDE)
    with pytest.raises(ReplayError, match="REPLAY_METADATA_REQUIRED"):
        measurement(json.dumps(RAW).encode(), 2, INSTALLATION, PROFILE_IDS, None)


@pytest.mark.parametrize(
    "data", [b"\n", b"\xff", b'{"a":0,"a":1}', b'{"x":NaN}', b"null", b"{"]
)
def test_bad_physical_line(data: bytes, tmp_path: Path) -> None:
    path = tmp_path / "records"
    path.write_bytes(json.dumps(RAW).encode() + b"\n" + data)
    with pytest.raises(ReplayError, match="line 2"):
        list(replay.records(path, INSTALLATION, PROFILE_IDS, SIDE))


@pytest.mark.parametrize("lines", [[0], [1, 1], [True], "1", [1.5]])
def test_bad_metadata_config(lines: object, tmp_path: Path) -> None:
    config = json.loads((DEMO / "metadata.json").read_bytes())
    config["snapshot_lines"] = lines
    path = tmp_path / "sidecar"
    path.write_text(json.dumps(config))
    with pytest.raises(ReplayError, match="snapshot_lines"):
        metadata(path, START)


def test_missing_line_fails_after_ack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "sidecar"
    config = json.loads((DEMO / "metadata.json").read_bytes())
    config["snapshot_lines"] = [1, 5]
    path.write_text(json.dumps(config))
    producer = Mock()
    callbacks = []

    def queue(
        topic: str, *, key: bytes, value: bytes, on_delivery: replay.Callback
    ) -> None:
        callbacks.append(on_delivery)

    def flush(timeout: float) -> int:
        for callback in callbacks:
            callback(None, Mock())
        return 0

    producer.produce.side_effect = queue
    producer.flush.side_effect = flush
    with patch.object(replay, "Producer", return_value=producer):
        assert replay.main(cli_args("topic", "broker") + ["--metadata", str(path)]) == 1
    output = capsys.readouterr()
    assert "REPLAY_LINE_RANGE" in output.err and "confirmed=5" in output.err
    assert "No rollback" in output.err and not output.out


@pytest.mark.parametrize(
    "mode", ["error", "flush-timeout", "missing-callback", "queue-full"]
)
def test_delivery_failure(mode: str, capsys: pytest.CaptureFixture[str]) -> None:
    sender = Mock()
    sender.flush.return_value = int(mode == "flush-timeout")

    def queue(
        topic: str, *, key: bytes, value: bytes, on_delivery: replay.Callback
    ) -> None:
        if mode == "error":
            on_delivery(KafkaError(KafkaError._MSG_TIMED_OUT), Mock())
        if mode == "queue-full":
            raise BufferError

    sender.produce.side_effect = queue
    with patch.object(replay, "Producer", return_value=sender):
        assert replay.main(cli_args("topic", "broker") + ["--timeout", "0.001"]) == 1
    assert "KAFKA_" in capsys.readouterr().err
    sender.flush.assert_called_once()


def test_tick_limits_and_fractional_bounds() -> None:
    window = replay.Window(
        START + timedelta(microseconds=1), END + timedelta(microseconds=1), 0
    )
    assert [at for at, _ in replay.schedule([], window, INSTALLATION)] == [
        START + timedelta(seconds=10),
        END,
    ]
    for count in [-1, 361]:
        with pytest.raises(ReplayError):
            replay.Window(START, END, count)

    drain = replay.Window(
        START + timedelta(microseconds=1), END + timedelta(microseconds=1), 2
    )
    assert [at - START for at, _ in replay.schedule([], drain, INSTALLATION)] == [
        timedelta(seconds=seconds) for seconds in (10, 20, 30, 40)
    ]


def test_disordered_input_keeps_measurement_order_and_unique_ticks() -> None:
    event_time = START + timedelta(seconds=15)
    events: list[replay.Event] = [(event_time, M), (START, M)]
    scheduled = list(replay.schedule(events, WINDOW, INSTALLATION))
    assert [at for at, event in scheduled if event["event_type"] == "measurement"] == [
        event_time,
        START,
    ]
    assert [at - START for at, event in scheduled if event["event_type"] == "tick"] == [
        timedelta(seconds=seconds) for seconds in (0, 10, 20, 30)
    ]


def test_real_broker_replay() -> None:
    broker = os.environ.get("SOLY_REPLAY_TEST_BROKER")
    if not broker:
        pytest.skip("set SOLY_REPLAY_TEST_BROKER to a disposable Kafka broker")
    client = admin.AdminClient({"bootstrap.servers": broker})
    received = []
    for speed in ("0", "50"):
        topic = f"soly20-replay-{uuid4().hex}"
        # NewTopic is re-exported by the runtime but missing from the typed exports.
        spec = admin.NewTopic(topic, 1, 1)  # type: ignore[attr-defined]
        client.create_topics([spec], request_timeout=15)[topic].result(20)
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "soly_ingestion.replay",
                *cli_args(topic, broker),
                "--speed",
                speed,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=ROOT,
        )
        assert "queued=7 confirmed=7 failed=0 pending=0" in run.stdout
        consumer = Consumer(
            {
                "bootstrap.servers": broker,
                "group.id": f"{topic}-verification",
                "enable.auto.commit": False,
            }
        )
        try:
            partition = TopicPartition(topic, 0, 0)
            assert consumer.get_watermark_offsets(partition, timeout=10) == (0, 7)
            consumer.assign([partition])
            records: list[tuple[bytes | None, bytes]] = []
            deadline = time.monotonic() + 15
            while len(records) < 7 and time.monotonic() < deadline:
                message = consumer.poll(0.5)
                if message is None:
                    continue
                assert message.error() is None
                value = message.value()
                assert value is not None
                records.append((message.key(), value))
            assert [key for key, _ in records] == [INSTALLATION.encode()] * 7
            assert [json.loads(value) for _, value in records] == EXPECTED
            received.append(records)
        finally:
            consumer.close()
    assert received[0] == received[1]
