"""Reconcile TIC transactions by investor sector before following a monthly reversal."""
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field, StrictInt, computed_field

from .models import UtcDatetime
from .research_public import PublicFact, _flow_facts
from .research_tic import CATEGORIES, TIC_URL, valid_history


class SectorMonth(BaseModel):
    month: date
    # Same sequence as Treasury Table 1, grand total followed by the four asset classes.
    total: list[StrictInt] = Field(min_length=5, max_length=5)
    official: list[StrictInt] = Field(min_length=5, max_length=5)

    def other(self):
        return self.total[0] - self.official[0]


class FlowSplit(BaseModel):
    retrievedAt: UtcDatetime
    months: list[SectorMonth] = Field(min_length=4, max_length=4)

    def valid(self, lead, opened, now):
        packet = lead.packet
        if (not packet or packet.demo or packet.focus != "flows" or packet.purpose != "radar"
                or len(packet.facts) != 20 or packet.evidence_issue(opened)
                or not self.retrievedAt <= opened <= now
                or self.months[0].month >= self.retrievedAt.date().replace(day=1)
                or self.months[0].month != lead.observedAt.date()):
            return False
        for i, row in enumerate(self.months):
            if (row.month.day != 1 or (i and row.month != (
                    self.months[i-1].month - timedelta(days=1)).replace(day=1))
                    or any(abs(v[0] - sum(v[1:])) > 2 for v in (row.total, row.official))):
                return False
        for i, category in enumerate(CATEGORIES.values()):
            current, rolling = packet.facts[4*i], packet.facts[4*i+3]
            if (current.label != category + " · 境外净买入" or current.date != self.months[0].month
                    or current.value != self.months[0].total[i] or rolling.start != self.months[2].month
                    or rolling.label != category + " · 近三月境外净买入" or rolling.date != current.date
                    or rolling.value != sum(r.total[i] for r in self.months[:3])):
                return False
        return True

    @computed_field
    @property
    def reversal(self) -> bool:
        current, *prior = self.months
        value = current.total[0]
        return (abs(value) >= 25_000 and all(r.total[0] * value < 0 for r in prior)
                and sum(x * value > 0 for x in current.total[1:]) >= 3
                and current.other() * value > 0 and abs(current.other()) > 2 * abs(current.official[0])
                and sum(r.other() for r in prior) * value < 0)

    def facts(self):
        item, *prior = self.months
        previous = sum(r.total[0] for r in prior)
        previous_official = sum(r.official[0] for r in prior)
        return _facts(item.month, item.total[0], item.official[0], previous, previous_official)


def _facts(month, total, official, previous, previous_official):
    end = (month - timedelta(days=1)).replace(day=1)
    start = (end - timedelta(days=1)).replace(day=1)
    start = (start - timedelta(days=1)).replace(day=1)
    rows = []
    for current, gross, gov in ((True, total, official), (False, previous, previous_official)):
        for label, value in (("境外合计", gross), ("境外官方机构", gov), ("其余境外投资者", gross - gov)):
            rows.append(PublicFact(label=label + " · 长期证券净买入", value=value, unit="百万美元",
                                   source="treasury_tic", url=TIC_URL, start=None if current else start,
                                   date=month if current else end,
                                   basis=("当月" if current else "不含当月的前三个月合计") +
                                   (" · 境外合计减官方机构" if label == "其余境外投资者" else " · 净交易")))
    return rows


def valid_facts(packet, facts):
    if (packet.focus != "flows" or packet.demo or len(packet.facts) != 20 or len(facts) != 6
            or packet.facts[0].label != "美国长期证券合计 · 境外净买入"):
        return False
    anchor = packet.facts[0]
    return facts == _facts(anchor.date, anchor.value, facts[1].value, facts[3].value, facts[4].value)


def read(db, lead, opened, now):
    if lead.topic != "flows":
        return None
    row = db.execute("SELECT payload FROM radar_flow_split WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            split = FlowSplit.model_validate_json(row[0])
            if split.valid(lead, opened, now):
                return split
        except (ValueError, RecursionError):
            pass
    return None


def capture(db, batch, leads, now):
    for lead in leads:
        if lead.topic != "flows" or not lead.packet:
            continue
        event = lead.key()
        found = db.execute("""SELECT opened FROM radar_event WHERE id=? AND closed IS NULL
                              AND NOT EXISTS(SELECT 1 FROM radar_flow_split WHERE event=?)""",
                           (event, event)).fetchone()
        if not found:
            continue
        opened = datetime.fromisoformat(found[0])
        view = batch.get(batch.store, "tic", now)[1]
        feed = view.batch
        if (view.state != "ok" or not feed or not view.fetchedAt or view.fetchedAt > opened
                or feed.historicalImport or feed.historicalExtract or not feed.flows or len(feed.flows) < 4
                or not valid_history(feed.flows, view.fetchedAt.date()) or lead.packet.facts != _flow_facts(feed.flows)):
            continue
        months = []
        for item in feed.flows[:4]:
            official = next((s for s in item.segments if s.code == "99990"), None)
            if not official:
                break
            months.append(SectorMonth(month=item.month, total=[c.netPurchases for c in item.categories],
                                      official=[c.netPurchases for c in official.categories]))
        if len(months) == 4:
            split = FlowSplit(retrievedAt=view.fetchedAt, months=months)
            if split.valid(lead, opened, now):
                db.execute("INSERT INTO radar_flow_split(event,payload) VALUES(?,?)",
                           (event, split.model_dump_json(exclude_computed_fields=True)))


def context(db, lead, now):
    from .research_claude import Packet
    row = db.execute("SELECT opened FROM radar_event WHERE id=?", (lead.key(),)).fetchone()
    split = read(db, lead, datetime.fromisoformat(row[0]), now) if row else None
    if split and split.reversal and now - split.retrievedAt <= timedelta(days=7):
        return Packet(subject="美国长期证券 · 官方机构与其余境外投资者", focus="flows",
                      demo=False, facts=split.facts())
