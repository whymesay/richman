"""Read-only explanation of the same Treasury screens used by the worker."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .research_public import FeedBatch
from .research_public_packets import public_packet
from .research_radar_signals import offset_rates, rates
from .research_real_rates import validate_real_rates


class RateWatch(BaseModel):
    nominalDate: date | None
    realDate: date | None
    start: date | None = None
    nominalBp: FiniteFloat | None = None
    realBp: FiniteFloat | None = None
    compensationBp: FiniteFloat | None = None
    state: Literal["unavailable", "unpaired", "incomplete", "paired"]
    trigger: Literal["nominal", "offsetWatch", "offsetPriority"] | None = None


def rate_watch(store, db, now):
    batch = FeedBatch(store, db, now)

    def cutoff(key, attr):
        view = batch.get(store, key, now)[1]
        if not view.batch or not view.fetchedAt or view.fetchedAt > now:
            return None
        return max((p.sessionDate for p in getattr(view.batch, attr) or [] if p.sessionDate <= now.date()),
                   default=None)

    report = RateWatch(nominalDate=cutoff("treasury", "rates"), realDate=cutoff("tips", "tips"),
                       state="unavailable")
    nominal_state, nominal = public_packet(store, "curve", now, batch)
    if nominal_state != "ok" or not nominal:
        return report
    move = next((f for f in nominal.facts if f.label == "10 年期收益率变动" and f.start), None)
    if not move or move.date != report.nominalDate or not 5 <= (move.date - move.start).days <= 12:
        report.state = "incomplete"
        return report
    report.start, report.nominalBp = move.start, move.value
    if (alert := rates(nominal)) and alert.observedAt <= now < alert.expiresAt:
        report.trigger = "nominal"
    if report.nominalDate != report.realDate:
        report.state = "unpaired"
        return report
    state, paired = public_packet(store, "realRates", now, batch)
    if state != "ok" or not paired or not validate_real_rates(paired.facts):
        report.state = "incomplete"
        return report
    same, real, proxy = paired.facts[6:9]
    if (same.start, same.date, same.value) != (move.start, move.date, move.value):
        report.state = "incomplete"
        return report
    report.state = "paired"
    report.realBp, report.compensationBp = real.value, proxy.value
    if (alert := offset_rates(paired)) and alert.observedAt <= now < alert.expiresAt:
        report.trigger = "offsetPriority" if alert.level == "priority" else "offsetWatch"
    return report
