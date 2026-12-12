"""Optional, read-only snapshots supplied by an authorized local publisher."""
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter

from .research_macro_events import Provider, Release
from .research_macro_import import _manual
from .research_macro_sync import ExpectationObservation, ExpectationProvider


_MAX_BYTES = 256 * 1024


def _regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_size <= _MAX_BYTES


def _open_readonly(path: str, flags: int) -> int:
    # A publisher may replace the file between lstat and open. Never follow
    # replacement symlinks or block the scheduler on a replacement FIFO.
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _read(path: Path) -> bytes:
    if not _regular(path.lstat()):
        raise ValueError("invalid_forecast_file")
    with open(path, "rb", opener=_open_readonly) as source:
        before = os.fstat(source.fileno())
        if not _regular(before):
            raise ValueError("invalid_forecast_file")
        body = source.read(_MAX_BYTES + 1)
        after = os.fstat(source.fileno())
    if len(body) != before.st_size or after.st_size != before.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise ValueError("unstable_forecast_file")
    return body


@dataclass(frozen=True)
class _LocalProvider:
    name: str
    path: Path
    clock: Callable[[], datetime]
    authorized: bool = True

    def observe(self, event: Release) -> list[ExpectationObservation]:
        if event.status != "scheduled" or event.scheduled_at is None:
            return []
        body = _read(self.path)
        checked = self.clock()
        digest = sha256(body).hexdigest()
        result = []
        for line in body.decode("utf-8-sig").splitlines():
            # Reuse the reviewed JSONL validator. Only source facts cross this
            # boundary. CpiSync stamps quality, visibility and final receipt.
            row = _manual(line, {event.reference_month: event}, True, checked, digest)
            if (row.provider != self.name or row.time_precision != "instant" or row.known_at is None
                    or row.known_at >= checked):
                raise ValueError("invalid_live_forecast")
            result.append(ExpectationObservation(
                reference_month=event.reference_month, metric=row.metric, kind=row.kind, value_pp=row.value_pp,
                published_at=row.published_at, source_url=row.source_url, raw_hash=row.raw_hash,
                source_record_id=row.source_record_id, evidence_note=row.evidence_note, raw_record=row.raw_record,
            ))
        return result


def configured_provider(clock: Callable[[], datetime]) -> ExpectationProvider | None:
    """Only local process configuration can authorize a file. Never accept a path via the API."""
    filename = os.getenv("RICHMAN_CPI_LIVE_FILE")
    provider = os.getenv("RICHMAN_CPI_LIVE_PROVIDER")
    if os.getenv("RICHMAN_CPI_LIVE_AUTHORIZED") != "1" or not filename or not provider:
        return None
    try:
        name = TypeAdapter(Provider).validate_python(provider)
        path = Path(filename)
        if not path.is_absolute() or not _regular(path.lstat()):
            return None
    except (OSError, ValueError):
        return None
    return _LocalProvider(name, path, clock)
