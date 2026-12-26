"""The optional reference for a private view must match an actual displayed overview."""

from collections import OrderedDict
from datetime import datetime
from threading import Lock

from pydantic import BaseModel

from .demo import DEMO_SOURCE
from .equity_outlook import EquityOutlook, EquitySignal
from .market import current_price_session
from .models import Overview, SnapshotId


class OpinionAnchor(BaseModel):
    snapshotId: SnapshotId
    source: str
    currency: str
    signal: EquitySignal


class OpinionReferences:
    """Per engine. Keep only the latest verified close, never whole articles, bars or notes."""

    def __init__(self):
        self._lock = Lock()
        self._latest: OrderedDict[str, OpinionAnchor] = OrderedDict()

    def remember(self, overview: Overview, outlook: EquityOutlook | None) -> None:
        if overview.instrument.assetClass != "equity":
            return
        instrument = overview.instrument.id
        signal = outlook.signal if outlook and outlook.status == "ready" else None
        last = overview.bars[-1] if overview.bars else None
        with self._lock:
            self._latest.pop(instrument, None)
            if (not signal or not last or overview.marketMeta.status != "fresh"
                    or signal.sessionDate != last.sessionDate or signal.close != last.close):
                return
            self._latest[instrument] = OpinionAnchor(
                snapshotId=overview.snapshotId, source=overview.marketMeta.source,
                currency=overview.instrument.currency, signal=signal,
            )
            if len(self._latest) > 128:
                self._latest.popitem(last=False)

    def resolve(self, instrument: str, snapshot: str, demo: bool, now: datetime) -> OpinionAnchor | None:
        with self._lock:
            anchor = self._latest.get(instrument)
        if not anchor or anchor.snapshotId != snapshot or (anchor.source == DEMO_SOURCE) != demo:
            return None
        if not demo and anchor.signal.sessionDate != current_price_session("equity", now, completed_equity=True):
            return None
        return anchor
