"""Run a finite JSONL replay against Kafka with python -m soly_ingestion.replay."""

import argparse
import gzip
import json
import logging
import math
import sys
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from confluent_kafka import KafkaError, KafkaException, Message, Producer

from .raw import (
    Metadata,
    Payload,
    ReplayError,
    canonical,
    instant,
    measurement,
    metadata,
    profile,
)

STEP = timedelta(seconds=10)
ORIGIN = datetime.min.replace(tzinfo=UTC)
type Event = tuple[datetime, Payload]


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    drain_ticks: int

    def __post_init__(self) -> None:
        if self.end <= self.start or not 0 <= self.drain_ticks <= 360:
            raise ReplayError("config INVALID_WINDOW_OR_DRAIN")
        # Use integer coordinates so even the last representable UTC date works.
        if (
            self.drain_ticks
            and self.first_drain + self.drain_ticks - 1
            > (datetime.max.replace(tzinfo=UTC) - ORIGIN) // STEP
        ):
            raise ReplayError("config DRAIN_TIME_RANGE")

    @property
    def first_drain(self) -> int:
        return ceil_tick(self.end)


def ceil_tick(at: datetime) -> int:
    index, remainder = divmod(at - ORIGIN, STEP)
    return index + bool(remainder)


def records(
    path: Path, installation: str, entities: set[str], sidecar: Metadata | None
) -> Iterator[Event]:
    number = 0
    try:
        with (
            gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")
        ) as source:
            for number, line in enumerate(source, 1):
                yield measurement(line, number, installation, entities, sidecar)
    except (OSError, EOFError, zlib.error) as exc:
        raise ReplayError(f"input READ_FAILED after line {number}") from exc
    if sidecar and sidecar.lines and max(sidecar.lines) > number:
        raise ReplayError(
            f"metadata REPLAY_LINE_RANGE /snapshot_lines after line {number}"
        )


def schedule(
    events: Iterable[Event], window: Window, installation: str
) -> Iterator[Event]:
    cursor = ceil_tick(window.start)

    def ticks_before(stop: int) -> Iterator[Event]:
        nonlocal cursor
        while cursor < stop:
            at = ORIGIN + cursor * STEP
            cursor += 1
            yield (
                at,
                {
                    "schema_version": 1,
                    "event_type": "tick",
                    "installation_id": installation,
                    "ts": canonical(at),
                },
            )

    for at, payload in events:
        if window.start <= at < window.end:
            # For ascending input, measurements on a grid point precede its tick.
            yield from ticks_before(ceil_tick(at))
            yield at, payload
    yield from ticks_before(window.first_drain + window.drain_ticks)


type Callback = Callable[[KafkaError | None, Message], None]


class Sender(Protocol):
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...
    def produce(
        self, topic: str, *, key: bytes, value: bytes, on_delivery: Callback
    ) -> None: ...


@dataclass
class Delivery:
    queued: int = 0
    confirmed: int = 0
    failed: int = 0
    first_error: int | None = None

    def callback(self, error: KafkaError | None, _message: Message) -> None:
        if error is None:
            self.confirmed += 1
        else:
            self.failed += 1
            if self.first_error is None:
                self.first_error = error.code()

    def check(self) -> None:
        if self.failed:
            raise ReplayError(f"KAFKA_DELIVERY error_code={self.first_error}")

    def summary(self) -> str:
        pending = self.queued - self.confirmed - self.failed
        return (
            f"queued={self.queued} confirmed={self.confirmed} "
            f"failed={self.failed} pending={pending}"
        )


def publish(
    sender: Sender,
    events: Iterable[Event],
    installation: str,
    topic: str,
    start: datetime,
    speed: float,
    timeout: float,
    delivery: Delivery,
) -> None:
    origin = time.monotonic()
    key = installation.encode("utf-8")
    try:
        for at, event in events:
            if speed:
                due = origin + (at - start).total_seconds() / speed
                while (remaining := due - time.monotonic()) > 0:
                    sender.poll(min(remaining, 0.25))
                    delivery.check()
            value = json.dumps(event, separators=(",", ":")).encode("utf-8")
            deadline = time.monotonic() + timeout
            while True:
                sender.poll(0)
                delivery.check()
                try:
                    sender.produce(
                        topic, key=key, value=value, on_delivery=delivery.callback
                    )
                    delivery.queued += 1
                    break
                except BufferError as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ReplayError("KAFKA_QUEUE_TIMEOUT") from exc
                    sender.poll(min(remaining, 0.25))
    finally:
        # A later input or delivery failure can leave accepted records in flight.
        outstanding = sender.flush(timeout)
    delivery.check()
    if outstanding or delivery.queued != delivery.confirmed:
        raise ReplayError("KAFKA_CONFIRMATION_TIMEOUT")


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--metadata", type=Path, help="v1 sidecar for legacy records")
    parser.add_argument("--broker", required=True)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--start", required=True, help="inclusive event-time boundary")
    parser.add_argument("--end", required=True, help="exclusive event-time boundary")
    parser.add_argument(
        "--speed", type=float, default=0, help="0 = unpaced, 1 = real time"
    )
    parser.add_argument(
        "--drain-ticks", type=int, default=0, help="0..360 extra grid ticks"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10,
        help="delivery timeout in seconds (0.001..300)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = arguments(argv)
    delivery = Delivery()
    try:
        if not math.isfinite(args.speed) or args.speed < 0:
            raise ReplayError("config INVALID_SPEED")
        if (
            not 0.001 <= args.timeout <= 300
            or not args.broker.strip()
            or not args.topic.strip()
        ):
            raise ReplayError("config INVALID_TRANSPORT")
        window = Window(
            instant(args.start, "config /start"),
            instant(args.end, "config /end"),
            args.drain_ticks,
        )
        if args.speed and not math.isfinite(
            (window.end - window.start + window.drain_ticks * STEP).total_seconds()
            / args.speed
        ):
            raise ReplayError("config INVALID_SPEED")
        entities = profile(args.profile, args.installation_id)
        sidecar = metadata(args.metadata, window.start) if args.metadata else None
        events = records(args.input, args.installation_id, entities, sidecar)
        # Native logs may include broker addresses. Surface only our bounded diagnostics.
        logger = logging.Logger("kafka-replay")
        logger.addHandler(logging.NullHandler())
        sender = Producer(
            {
                "bootstrap.servers": args.broker,
                "acks": "all",
                "enable.idempotence": True,
                "message.timeout.ms": int(args.timeout * 1000),
            },
            logger=logger,
        )
        publish(
            sender,
            schedule(events, window, args.installation_id),
            args.installation_id,
            args.topic,
            window.start,
            args.speed,
            args.timeout,
            delivery,
        )
    except (KafkaException, ReplayError, ValueError, KeyboardInterrupt) as exc:
        if isinstance(exc, ReplayError):
            reason = str(exc)
        elif (
            isinstance(exc, KafkaException)
            and exc.args
            and isinstance(exc.args[0], KafkaError)
        ):
            reason = f"KAFKA_CLIENT error_code={exc.args[0].code()}"
        elif isinstance(exc, KeyboardInterrupt):
            reason = "INTERRUPTED"
        else:
            reason = "KAFKA_OR_CONFIG_ERROR"
        print(
            f"Replay failed: {reason}; {delivery.summary()}. No rollback.",
            file=sys.stderr,
        )
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    print(f"Replay complete: {delivery.summary()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
