"""Validation and enrichment of the published v1 raw formats."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

REQUIRED = {"pv", "grid", "battery_net", "soc_1", "soc_2"}
ROLES = REQUIRED | {"wallbox", "shelly_1", "shelly_2"}
TIMESTAMP = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:[0-5]\d(?:\.\d{1,6})?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)


class ReplayError(ValueError):
    """Only trusted context, codes and field pointers belong in this diagnostic."""


def object_from(data: bytes, where: str) -> dict[str, Any]:
    def members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate member")
        return result

    def reject(_: str) -> NoReturn:
        raise ValueError("non-JSON constant")

    try:
        obj = json.loads(
            data.decode("utf-8"), object_pairs_hook=members, parse_constant=reject
        )
    except (ValueError, RecursionError) as exc:
        raise ReplayError(f"{where} INVALID_JSON_OR_UTF8 /") from exc
    if not isinstance(obj, dict):
        raise ReplayError(f"{where} OBJECT_REQUIRED /")
    return obj


def instant(value: object, where: str) -> datetime:
    if (
        isinstance(value, str)
        and TIMESTAMP.fullmatch(value)
        and not value.endswith("-00:00")
    ):
        try:
            return datetime.fromisoformat(value).astimezone(UTC)
        except (OverflowError, ValueError):
            pass
    raise ReplayError(f"{where} INVALID_TIMESTAMP")


def canonical(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def identifier(value: object) -> bool:
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def read_config(path: Path, where: str) -> dict[str, Any]:
    try:
        return object_from(path.read_bytes(), where)
    except OSError as exc:
        raise ReplayError(f"{where} READ_FAILED /") from exc


def profile(path: Path, installation: str) -> set[str]:
    obj = read_config(path, "profile")
    if set(obj) != {"installation_id", "entities"}:
        raise ReplayError("profile FIELDS /")
    if not identifier(installation) or obj["installation_id"] != installation:
        raise ReplayError("profile INSTALLATION_MISMATCH /installation_id")
    entities = obj["entities"]
    if not isinstance(entities, dict) or not all(identifier(e) for e in entities):
        raise ReplayError("profile INVALID_ENTITIES /entities")
    roles = list(entities.values())
    if not all(isinstance(role, str) and role in ROLES for role in roles):
        raise ReplayError("profile UNKNOWN_ROLE /entities")
    if len(set(roles)) != len(roles):
        raise ReplayError("profile DUPLICATE_ROLE /entities")
    if not REQUIRED.issubset(roles):
        raise ReplayError("profile MISSING_ROLE /entities")
    return set(entities)


@dataclass(frozen=True)
class Metadata:
    lines: frozenset[int]
    boundary: datetime


def metadata(path: Path, start: datetime) -> Metadata:
    obj = read_config(path, "metadata")
    if set(obj) != {
        "schema_version",
        "snapshot_lines",
        "snapshot_valid_from",
        "remaining_measurement_kind",
    }:
        raise ReplayError("metadata FIELDS /")
    if type(obj["schema_version"]) is not int or obj["schema_version"] != 1:
        raise ReplayError("metadata VERSION /schema_version")
    if obj["remaining_measurement_kind"] != "change":
        raise ReplayError("metadata KIND /remaining_measurement_kind")
    lines = obj["snapshot_lines"]
    if (
        not isinstance(lines, list)
        or not all(type(n) is int and n >= 1 for n in lines)
        or len(set(lines)) != len(lines)
    ):
        raise ReplayError("metadata INVALID_LINES /snapshot_lines")
    boundary = instant(obj["snapshot_valid_from"], "metadata /snapshot_valid_from")
    if lines and boundary != start:
        raise ReplayError("metadata SNAPSHOT_BOUNDARY /snapshot_valid_from")
    return Metadata(frozenset(lines), boundary)


type Payload = dict[str, str | int]


def measurement(
    data: bytes,
    line: int,
    installation: str,
    entities: set[str],
    sidecar: Metadata | None,
) -> tuple[datetime, Payload]:
    where = f"line {line}"
    raw = object_from(data, where)
    fields = {"entity_id", "state", "ts"}
    listed = sidecar is not None and line in sidecar.lines
    if "measurement_kind" in raw:
        if listed:
            raise ReplayError(f"{where} REPLAY_EXPLICIT_LINE /snapshot_lines")
        kind = raw["measurement_kind"]
        fields.add("measurement_kind")
        if kind == "snapshot":
            fields.add("valid_from")
        elif kind != "change":
            raise ReplayError(f"{where} KIND /measurement_kind")
    else:
        if sidecar is None:
            raise ReplayError(f"{where} REPLAY_METADATA_REQUIRED /")
        kind = "snapshot" if listed else "change"
    if set(raw) != fields:
        raise ReplayError(f"{where} FIELDS /")
    entity = raw["entity_id"]
    if not identifier(entity) or entity not in entities:
        raise ReplayError(f"{where} UNKNOWN_ENTITY /entity_id")
    if not isinstance(raw["state"], str):
        raise ReplayError(f"{where} STATE_TYPE /state")
    source = instant(raw["ts"], f"{where} /ts")
    payload: Payload = dict(
        schema_version=1,
        installation_id=installation,
        event_type="measurement",
        entity_id=entity,
        state=raw["state"],
        measurement_kind=kind,
        ts=canonical(source),
    )
    effective = source
    if kind == "snapshot":
        effective = (
            sidecar.boundary
            if listed and sidecar is not None
            else instant(raw["valid_from"], f"{where} /valid_from")
        )
        if effective < source:
            raise ReplayError(f"{where} SNAPSHOT_BOUNDARY /valid_from")
        payload["valid_from"] = canonical(effective)
    return effective, payload
