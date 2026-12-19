"""Extract a tightly scoped EIA-860M nuclear uprate observation from a verified release."""
from datetime import date, timedelta
from html.parser import HTMLParser
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .market import NEW_YORK
from .models import UtcDatetime
from .research_public import PublicFact


SUBJECT = "美国核电机组计划增容与 PJM 供给"
QUESTION = (
    "核对美国核电机组计划增容的时间、地域和项目集中程度。只讨论在役机组改造。"
    "全国合计是规划口径，PJM 份额为约数。两处项目已包含在区域和全国口径内。"
    "未纳入调查的购电协议不可叠加。不推断已投产、订单金额、当前用电或算力利用率。"
)
PAGE = re.compile(r"https://www\.eia\.gov/todayinenergy/detail\.php\?id=[1-9][0-9]{3,6}")
TITLE = re.compile(r"Operators plan to increase nuclear capacity by ([1-9][0-9]?) gigawatts? by (20[0-9]{2}) from planned uprates")
SOURCE = "eia_860m"
SOURCE_KEY = "eia:uprates"


class Uprates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publishedAt: UtcDatetime
    url: str
    through: int = Field(ge=2020, le=2100)
    megawatts: int = Field(gt=0, le=100_000)
    pjmShare: int = Field(gt=0, le=100)
    perry: int = Field(gt=0, le=2000)
    perryMonth: date
    salem: int = Field(gt=0, le=2000)

    @model_validator(mode="after")
    def reconcile(self):
        day = self.publishedAt.astimezone(NEW_YORK).date()
        if (not PAGE.fullmatch(self.url) or not day < self.perryMonth <= date(self.through, 12, 1)
                or self.perryMonth.day != 1 or self.through > day.year + 25
                or self.perry < self.salem
                or self.perry + self.salem > self.megawatts * (self.pjmShare + 0.5) / 100):
            raise ValueError("invalid_uprates")
        return self

    def matches(self, item):
        title = TITLE.fullmatch(item.title)
        return bool(title and item.url == self.url and item.at == self.publishedAt and not item.updatedOnly
                    and int(title[2]) == self.through and abs(self.megawatts - int(title[1])*1000) <= 500)

    def facts(self):
        day = self.publishedAt.astimezone(NEW_YORK).date()
        rows = [
            ("美国核电计划增容", self.megawatts, "MW", "已申报的在役核电改造计划合计约数"),
            ("计划截止年", self.through, "年", "已申报计划的截止年份"),
            ("PJM 占全国计划增容比重", self.pjmShare, "%", "占全国已申报计划的约数"),
            ("Perry 核电站计划增容", self.perry, "MW", "PJM 区域内项目，已包含在全国合计中"),
            ("Perry 计划增容年份", self.perryMonth.year, "年", "计划时间，非实际投产"),
            ("Perry 计划增容月份", self.perryMonth.month, "月", "计划时间，非实际投产"),
            ("Salem 二号机组计划增容", self.salem, "MW", "PJM 区域内项目，已包含在全国合计中"),
        ]
        return [PublicFact(label=label, value=v, unit=unit, date=day, source=SOURCE, url=self.url, basis=basis)
                for label, v, unit, basis in rows]


def valid(facts):
    from datetime import UTC, datetime, time
    if len(facts) != 7 or not all(f.value.is_integer() for f in facts):
        return False
    try:
        total, year, share, perry, y, m, salem = (int(f.value) for f in facts)
        item = Uprates(publishedAt=datetime.combine(facts[0].date, time(14), tzinfo=UTC), url=facts[0].url,
                       through=year, megawatts=total, pjmShare=share, perry=perry,
                       perryMonth=date(y, m, 1), salem=salem)
        return item.facts() == facts
    except (ValueError, TypeError, OverflowError):
        return False


class _Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.pages = []
        self.blocks = []
        self.tag = None
        self.articles = 0

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "meta" and fields.get("property") == "og:url":
            self.pages.append(fields.get("content"))
        if tag == "div":
            if "tie-article" in (fields.get("class") or "").split():
                self.articles += 1
                self.depth = 1
            elif self.depth:
                self.depth += 1
        if self.depth and (tag in ("h1", "p") or (tag == "span" and fields.get("class") == "date")):
            self.tag = tag
            self.content = []

    def handle_data(self, data):
        if self.tag:
            self.content.append(data)

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1
        if tag == self.tag:
            self.blocks.append((tag, " ".join("".join(self.content).split())))
            self.tag = None


def parse(body, item):
    from datetime import datetime
    if not PAGE.fullmatch(item.url) or not TITLE.fullmatch(item.title) or len(body) > 350_000:
        raise ValueError("invalid_eia_source")
    parser = _Article()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    def values(tag):
        return [s for k, s in parser.blocks if k == tag]

    if (parser.articles != 1 or parser.pages != [item.url] or values("h1") != [item.title]
            or values("span") != [item.at.astimezone(NEW_YORK).strftime("%B %d, %Y").replace(" 0", " ")]):
        raise ValueError("eia_mismatch")
    text = " ".join(values("p"))

    def one(pattern):
        matches = list(re.finditer(pattern, text))
        if len(matches) != 1:
            raise ValueError("missing_or_ambiguous_uprate")
        return matches[0]

    total = one(r"U\.S\. nuclear power plant operators plan to add about ([1-9][0-9]{0,2}(?:,[0-9]{3})?) "
                r"megawatts of nuclear capacity additions through planned uprates by (20[0-9]{2}), "
                r"according to reports filed to us in our latest Preliminary Monthly Electric Generator Inventory \(EIA-860M\)")
    share = one(r"About ([0-9]{1,3})% of planned nuclear uprates currently reported in the EIA-860M "
                r"are in the mid-Atlantic \(PJM\) region")
    perry = one(r"The uprate at Perry Nuclear Station in Ohio, planned for ([A-Z][a-z]+ 20[0-9]{2}), "
                r"is the largest uprate in the region with ([0-9]{1,4}) megawatts \(MW\) added")
    salem = one(r"PSEG plans to increase Salem Generating Station Unit 2 in New Jersey by ([0-9]{1,4}) MW,")
    one(r"Other announced uprates in PJM [^.]{1,300} are not yet reported in our EIA-860 survey data\.")
    data = Uprates(publishedAt=item.at, url=item.url, megawatts=int(total[1].replace(",", "")),
                   through=int(total[2]), pjmShare=int(share[1]), perry=int(perry[2]),
                   perryMonth=datetime.strptime(perry[1], "%B %Y").date(), salem=int(salem[1]))
    if not data.matches(item):
        raise ValueError("inconsistent_uprates")
    return data


def _load(db, now, event=None):
    """Only a validated, already published PJM study is eligible for a supply cross-check."""
    from .research_radar_signals import Lead
    rows = db.execute("""SELECT id,payload FROM radar_event e
                         WHERE family LIKE 'gridDemand/%' AND observed<=? AND opened<=?
                         AND (reason IS NULL OR reason IN ('expired','superseded','threshold','normal'))
                         AND ((? IS NULL AND closed IS NULL AND valid_until>?) OR e.id=?)
                         AND EXISTS(SELECT 1 FROM radar_agent_run a JOIN claude_research_call c ON c.id=a.id
                                    WHERE a.event=e.id AND a.published<=? AND c.state='ok')
                         ORDER BY opened DESC LIMIT 5""",
                      (now.isoformat(), now.isoformat(), event, now.isoformat(), event, now.isoformat()))
    for key, payload in rows:
        try:
            lead = Lead.model_validate_json(payload)
            if (lead.key() == key and lead.level == "priority" and lead.topic == "gridDemand" and lead.packet
                    and lead.packet.focus == "gridDemand" and not lead.packet.demo and not lead.packet.evidence_issue(now)):
                return lead
        except (ValueError, RecursionError):
            continue


def request(db, now, plan):
    from .research_radar_feeds import read_document
    from .research_public import _pauses
    if (not plan.flexibleLeft or (plan.flexibleLeft == 1 and (plan.weeklyFor or not plan.released))
            or "eia" in _pauses(db, now)):
        return
    feed = read_document(db, "eia", now)
    if not feed:
        return
    for item in feed.headlines:
        if (item.updatedOnly or not PAGE.fullmatch(item.url) or not TITLE.fullmatch(item.title)
                or not timedelta(0) <= now - item.at < timedelta(hours=72)):
            continue
        if db.execute("SELECT 1 FROM radar_uprates WHERE url=? OR attempted>?", (
                item.url, (now - timedelta(days=7)).isoformat())).fetchone():
            continue
        lead = _load(db, now)
        if lead and abs(item.at - lead.observedAt) <= timedelta(hours=36):
            return item, lead.key()


def verify(store, now, token, clock, transport=None):
    import httpx
    from .research_public import _Meter, _QuotaReached
    from .research_radar_feeds import _store, sources, request_plan
    from .research_radar_store import active, data_left, request_guard
    from .research_sources import _fetch

    def candidate(db):
        feeds = sources(db, now)
        plan = request_plan(db, now, data_left(db, now), feeds)
        return request(db, now, plan)

    with store.connect() as db:
        pair = candidate(db)
    if not pair:
        return
    item, event = pair

    def reserve(db):
        if candidate(db) != pair:
            raise _QuotaReached
        request_guard(token, now, SOURCE_KEY, clock)(db)
        db.execute("INSERT INTO radar_uprates(url,attempted,event) VALUES(?,?,?)",
                   (item.url, now.isoformat(), event))

    meter = _Meter(store, SOURCE_KEY, now, single_document=True, on_request=reserve)
    result = None
    try:
        with httpx.Client(transport=transport, follow_redirects=False,
                          event_hooks={"request": [meter.before_request], "response": [meter.after_response]}) as client:
            result = _fetch(client, item.url, lambda body: parse(body, item), max_bytes=350_000,
                            timeout=10, allow_gzip=True, headers={"User-Agent": "Richman/1.0 (personal research)"})
    except _QuotaReached:
        pass
    finally:
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meter.save_bytes(db)
            if meter.attempts and active(db, clock(), token):
                if result:
                    db.execute("UPDATE radar_uprates SET payload=? WHERE url=? AND attempted=?",
                               (result.model_dump_json(), item.url, now.isoformat()))
                _store(db, SOURCE_KEY, now, "ok" if result else "failed", timedelta(days=7))
    return SOURCE_KEY if meter.attempts else None


def context(db, item, now):
    row = db.execute("""SELECT payload,event FROM radar_uprates WHERE url=? AND attempted BETWEEN ? AND ?""",
                     (item.url, item.at.isoformat(), now.isoformat())).fetchone()
    if not row or not row[0]:
        return
    try:
        data = Uprates.model_validate_json(row[0])
        power = _load(db, now, row[1])
        if (data.matches(item) and power and abs(item.at - power.observedAt) <= timedelta(hours=36)
                and data.megawatts >= 500 and data.pjmShare >= 20):
            return data, power
    except (ValueError, RecursionError):
        return


def upgrade(db, headline, item, now):
    from .research_claude import Packet
    pair = context(db, item, now)
    if not pair:
        return headline
    data, _ = pair
    return headline.model_copy(update={
        "topic": "nuclearSupply", "level": "priority", "category": "grid",
        "title": "PJM 核电增容规划与短期用电异动",
        "observation": (f"美国在役核电机组计划至 {data.through} 年增容约 {data.megawatts:,} MW，"
                        f"PJM 约占 {data.pjmShare}%。其中 Perry 计划增加 {data.perry} MW，"
                        f"Salem 二号机组计划增加 {data.salem} MW。"),
        "chain": ["机组改造计划", "核对许可、融资与设备采购", "跟踪实施和回款"],
        "alternative": "长期供给规划与小时用电口径不同。未纳入调查的购电协议不可直接相加，天气也会改变实际负荷。",
        "invalidation": "若许可延后、资金未落实或设备采购没有确认，撤销订单改善假设。",
        "horizon": "未来披露与项目进度",
        "sourceName": "EIA · 在役核电计划增容",
        "packet": Packet(subject=SUBJECT, focus="nuclearSupply", purpose="radar", demo=False, facts=data.facts()),
    })


class SupplyContext(BaseModel):
    eventId: str
    through: UtcDatetime
    energyMwh: float
    medianMwh: float
    deviationPct: float
    weatherDelta: float


def linked_load(db, lead, now):
    """Rebuild the exact public PJM window selected before the one official page request."""
    if not lead or lead.topic != "nuclearSupply" or not lead.packet or lead.packet.evidence_issue(now):
        return
    row = db.execute("SELECT payload,event FROM radar_uprates WHERE url=? AND attempted BETWEEN ? AND ?",
                     (lead.sourceUrl, lead.observedAt.isoformat(), now.isoformat())).fetchone()
    if not row or not row[0]:
        return
    try:
        article = Uprates.model_validate_json(row[0])
    except (ValueError, RecursionError):
        return
    power = _load(db, now, row[1])
    if (not power or article.facts() != lead.packet.facts or article.publishedAt != lead.observedAt
            or abs(article.publishedAt - power.observedAt) > timedelta(hours=36)):
        return
    return power


def summary(db, lead, now):
    if power := linked_load(db, lead, now):
        facts = power.packet.facts
        return SupplyContext(eventId=power.key(), through=power.observedAt, energyMwh=facts[5].value,
                             medianMwh=facts[6].value, deviationPct=facts[7].value, weatherDelta=facts[13].value)


def load_evidence(db, lead, now):
    from .research_claude import Packet
    if not (power := linked_load(db, lead, now)):
        return
    return Packet(subject="公告附近的 PJM 历史六小时实测与气温", focus="gridDemand", demo=False,
                  facts=[power.packet.facts[i] for i in (0, 5, 6, 7, 13)])


def valid_load(packet, rows):
    if packet.focus != "nuclearSupply" or len(rows) != 5:
        return False
    hour, demand, median, change, weather = rows
    return (all(r.date == hour.date and not r.start and not r.filed for r in rows)
            and abs((hour.date - packet.facts[0].date).days) <= 2
            and all(r.source == "eia930:PJM" for r in rows[:4])
            and hour.label == "观测截止小时" and hour.basis == "UTC" and 0 <= hour.value < 24 and hour.value.is_integer()
            and demand.label == "实际用电量" and median.label == "历史同期用电中位数"
            and change.label == "较历史同期变化" and demand.unit == median.unit == "MWh" and change.unit == "%"
            and all(r.basis == "截至观测时点的 6 小时" for r in rows[1:4])
            and demand.value > 0 and median.value > 0
            and abs((demand.value / median.value - 1) * 100 - change.value) < .00051
            and weather.source == "NOAA:METAR" and weather.unit == "℃" and weather.label == "气温偏离变化中位数")
