"""Archive contract for a bounded Claude Code investigation. No raw tool transcripts."""
from datetime import date
import re
from typing import Literal, get_args

from pydantic import Field, FiniteFloat, field_validator, model_validator

from .models import UtcDatetime
from .research_agent_series import SeriesComparison, compare
from .research_capex import SYMBOLS
from .research_cftc import CONTRACTS
from .research_profit import ISSUERS
from .research_models import Input
from .research_micron import CashColumn
from .research_public import PublicFact
from .research_load_shape import LoadShape, TOPIC as SHAPE_TOPIC
from .research_rate_history import RateHistory, TOPIC as HISTORY_TOPIC


# Bound execution and archive size independently of the model's token policy.
MAX_AGENT_TURNS = 10
MAX_AGENT_STEPS = 12
MAX_AGENT_FACTS = 72


class Assessment(Input):
    text: str = Field(min_length=1, max_length=350)
    refs: list[str] = Field(min_length=1, max_length=6)


class ClaudeReading(Input):
    observation: Assessment
    counterpoint: Assessment
    nextCheck: Assessment


OpportunityGap = Literal["timing", "conflict", "mechanism", "unmeasurable"]
Confirmation = Literal["crossZero", "outsideRange"]
ScreenGap = Literal[OpportunityGap, "unsupportedTest", "excluded", "tradeTerms", "quantified", "sameExplanation", "ideaFormat"]


def _idea_issue(hypothesis, alternative) -> ScreenGap | None:
    for message in (hypothesis, alternative):
        if re.search(r"稳赚|必涨|必跌|保本|保证收益|(?<!净)(?:买入|卖出)|加仓|减仓|做多|做空|止损|止盈", message):
            return "tradeTerms"
        if re.search(r"\d|[%％$]|https?://", message, re.I):
            return "quantified"
    if hypothesis == alternative:
        return "sameExplanation"
    return None


class Opportunity(Input):
    """A test of a business mechanism using the cited comparison, never a price target."""
    confirmation: Confirmation | None = Field(default=None, exclude_if=lambda value: value is None)
    hypothesis: str = Field(min_length=1, max_length=180)
    expected: Literal["increase", "decrease"]
    alternative: str = Field(min_length=1, max_length=180)

    @model_validator(mode="after")
    def qualitative_only(self):
        if issue := _idea_issue(self.hypothesis, self.alternative):
            raise ValueError(issue)
        return self


class CrossWatch(Input):
    ref: str = Field(pattern="^X[1-9][0-9]?$")
    trigger: Literal["increase", "decrease"]


class AgentDecision(Input):
    crossWatch: CrossWatch | None = Field(default=None, exclude_if=lambda v: v is None)
    opportunity: Opportunity | None = Field(default=None, exclude_if=lambda v: v is None)
    comparison: Assessment
    verdict: Literal["supports", "challenges", "unresolved"]
    watchRef: str = Field(pattern="^X[1-9][0-9]?$")
    trigger: Literal["increase", "decrease", "change"]


class _AgentFields(ClaudeReading, AgentDecision):
    @field_validator("crossWatch", mode="before")
    @classmethod
    def optional_cross_watch(cls, value):
        try:
            return CrossWatch.model_validate(value) if value is not None else None
        except ValueError:
            return None

    pursueRef: str | None = Field(default=None, pattern=r"^X[1-9][0-9]?$")


def opportunity_gap(choice) -> ScreenGap | None:
    """Only return local enum values, never retain rejected fields or validation text."""
    if choice is None:
        return None
    if isinstance(choice, str) and choice in get_args(OpportunityGap):
        return choice
    if isinstance(choice, dict):
        a, b = choice.get("hypothesis"), choice.get("alternative")
        if isinstance(a, str) and isinstance(b, str):
            if issue := _idea_issue(a.strip(), b.strip()):
                return issue
    return "ideaFormat"


class AgentAnswer(_AgentFields):
    @field_validator("opportunity", mode="before")
    @classmethod
    def validate_optional_idea(cls, value):
        # The optional idea never drives a tool call. Drop it as a whole if it
        # fails validation. The rest of the answer and archived traces stay strict.
        if value is not None:
            try:
                return Opportunity.model_validate(value)
            except ValueError:
                return None
        return None


class AgentForm(_AgentFields):
    """Require an explicit choice in the CLI form, keeping old reports readable."""
    opportunity: Opportunity | OpportunityGap = Field(...)


# A proposal can only promote an existing public observation. Topic names for
# cash-flow tools differ from those of the issuer's full quality report.
PROPOSALS = {
    "positions": ("positions", "flows"), "flows": ("flows", "flows"), "etf": ("etf", "flows"),
    "realRates": ("realRates", "rates"),
    **{symbol + ".cash": (symbol, "earnings") for symbol in SYMBOLS},
}


def proposal_fact(topic, fact, target):
    if PROPOSALS.get(topic) != (target.topic, target.category) or not target.packet:
        return False
    facts = target.packet.facts
    if fact not in facts or fact.date != max(f.date for f in facts):
        return False
    if topic.endswith(".cash"):
        return (target.packet.focus == "quality" and fact.source == ISSUERS["XNAS:" + target.topic]
                and "单季" in fact.basis and "非 GAAP" not in fact.basis and fact.filed == target.observedAt.date()
                and fact.label in {"营业收入", "净利润", "经营现金流", "净利率"})
    return topic != "realRates" or (target.packet.focus == topic and fact.start is not None
                                    and fact in facts[6:9])


class AgentEvidence(Input):
    ref: str = Field(pattern="^X[1-9][0-9]?$")
    topic: str = Field(pattern=r"^[A-Za-z0-9.]{2,32}$")
    fact: PublicFact


SENSITIVITY_TOPICS = frozenset({SHAPE_TOPIC, "pjmPeers", "pjmBounds", "collectionStress", "ticPace"})
GRID_REVIEWS = {"pjmAfter6": 6, "pjmAfter24": 24}
CONTEXT_TOPICS = SENSITIVITY_TOPICS | GRID_REVIEWS.keys() | {
    HISTORY_TOPIC, "supplyLoad", "ticSectors", "policyBridge", "positionBackdrop", "muQuarter", "muCash", "pjmEarly", "rateBridge", "reserveFunding", "chipRates", "sofrOrigin", "cloudNotice", "pjmForecast", "pjmRegion", "pjmWindow", "pjmPersistence", "pjmPartial", "computeCash",
}
Tool = Literal["evidence", "previous", "web_fetch", "WebFetch", "trajectory", "sensitivity", "precedents"]
Outcome = Literal["snapshot", "refreshed", "unchanged", "unavailable", "limited", "consulted", "queued"]


class AgentStep(Input):
    tool: Tool
    topic: str = Field(pattern=r"^[A-Za-z0-9.]{2,32}$")
    outcome: Outcome
    refs: list[str] = Field(max_length=10)
    series: SeriesComparison | None = Field(default=None, exclude_if=lambda value: value is None)
    officialDate: date | None = Field(default=None, exclude_if=lambda value: value is None)
    cashColumn: CashColumn | None = Field(default=None, exclude_if=lambda value: value is None)
    loadShape: LoadShape | None = Field(default=None, exclude_if=lambda value: value is None)
    rateHistory: RateHistory | None = Field(default=None, exclude_if=lambda value: value is None)


class FirstUpdate(Input):
    date: date
    value: FiniteFloat


class WatchRange(Input):
    registeredAt: UtcDatetime | None = Field(default=None, exclude_if=lambda v: v is None)
    points: list[FirstUpdate] = Field(min_length=4, max_length=10)
    low: FiniteFloat
    high: FiniteFloat

    @model_validator(mode="after")
    def valid_bounds(self):
        dates = [p.date for p in self.points]
        if (dates != sorted(set(dates), reverse=True) or self.low != min(p.value for p in self.points)
                or self.high != max(p.value for p in self.points)):
            raise ValueError("invalid_watch_range")
        return self

    @classmethod
    def from_facts(cls, rows):
        if len(rows) < 4 or not compare(rows):
            return None
        return cls(points=[FirstUpdate(date=f.date, value=f.value) for f in rows],
                   low=min(f.value for f in rows), high=max(f.value for f in rows))

    def locate(self, value):
        return "above" if value > self.high else "below" if value < self.low else "within"


def test_options(fact, span):
    """Closed choices derived exclusively from public, pre-observation values."""
    result = {}
    if fact.value and (fact.unit == "bp" or "净买入" in fact.label or "变化" in fact.label
                       or "利差" in fact.label or "净持仓" in fact.label or "净发行" in fact.label
                       or fact.basis.startswith("月度净买入")):
        result["crossZero"] = "increase" if fact.value < 0 else "decrease"
    if span and span.low < span.high:
        result["outsideRange"] = {"low": span.low, "high": span.high}
    return result


def test_boundary(confirmation, expected, span):
    if confirmation == "crossZero":
        return 0
    if confirmation == "outsideRange" and span and span.high > span.low:
        return span.high if expected == "increase" else span.low
    return None


def test_hit(confirmation, expected, span, value):
    boundary = test_boundary(confirmation, expected, span)
    if boundary is None:
        return None
    return value > boundary if expected == "increase" else value < boundary


def valid_test(idea, fact, span):
    if not idea or not idea.confirmation:
        return True
    options = test_options(fact, span)
    return (idea.confirmation in options
            and (idea.confirmation != "crossZero" or options["crossZero"] == idea.expected))


class CrossUpdate(CrossWatch):
    baseline: FirstUpdate


# Only these built-in feeds have a fixed provider and validated newer snapshots.
CROSS_TOPICS = frozenset({
    "curve", "realRates", "reserves", "positions", "flows", "etf", "funding", "sofrBand", "ticResidual",
    *("tff." + code for code in CONTRACTS),
    *(instrument.split(":")[1] + ext for instrument in ISSUERS for ext in (".balance", ".cash")),
    *(symbol + ".conversion" for symbol in SYMBOLS),
})


def watch_source(topic):
    # A recombination of the same release cannot independently corroborate it.
    if topic.startswith("tff."):
        return "positions"
    if topic.endswith((".balance", ".cash", ".conversion")):
        return topic.split(".")[0]
    return {"realRates": "curve", "sofrBand": "funding", "ticResidual": "flows"}.get(topic, topic)


def supports_cross(primary, secondary):
    return (secondary.topic in CROSS_TOPICS and secondary.fact.source != primary.fact.source
            and watch_source(primary.topic) != watch_source(secondary.topic))


class PriorPoint(FirstUpdate):
    verdict: Literal["supports", "challenges", "unresolved"]
    trigger: Literal["increase", "decrease", "change"]


class PendingEvidence(Input):
    topic: str = Field(pattern=r"^[A-Za-z0-9.]{2,32}$")
    requestedAt: UtcDatetime


class AgentTrace(AgentDecision):
    opportunityGap: ScreenGap | None = Field(default=None, exclude_if=lambda v: v is None)
    watchRange: WatchRange | None = Field(default=None, exclude_if=lambda v: v is None)
    priorRange: WatchRange | None = Field(default=None, exclude_if=lambda v: v is None)
    crossUpdate: CrossUpdate | None = Field(default=None, exclude_if=lambda v: v is None)
    recoveryOf: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$", exclude_if=lambda v: v is None)
    carried: list[PendingEvidence] = Field(default_factory=list, max_length=12, exclude_if=lambda v: not v)
    firstUpdate: FirstUpdate | None = Field(default=None, exclude_if=lambda v: v is None)
    priorSeries: list[PriorPoint] = Field(default_factory=list, max_length=4, exclude_if=lambda v: not v)
    pursueRef: str | None = Field(default=None, pattern=r"^X[1-9][0-9]?$", exclude_if=lambda v: v is None)
    pursueEvent: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$", exclude_if=lambda v: v is None)
    proposedBy: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$", exclude_if=lambda v: v is None)
    steps: list[AgentStep] = Field(min_length=1, max_length=MAX_AGENT_STEPS)
    evidence: list[AgentEvidence] = Field(min_length=1, max_length=MAX_AGENT_FACTS)
    # The CLI counts the terminal handoff. ACP does not require providers to report internal model turns.
    turns: int | None = Field(ge=1, le=MAX_AGENT_TURNS + 1)
    previousId: str | None = Field(pattern=r"^[a-f0-9]{32}$")
    priorDate: date | None
    priorConfirmation: Confirmation | None = Field(default=None, exclude_if=lambda v: v is None)
    priorExpectation: Literal["increase", "decrease"] | None = Field(default=None, exclude_if=lambda v: v is None)
    pendingGrid: Literal["pjmForecast", "pjmRegion", "pjmWindow"] | None = Field(default=None, exclude_if=lambda v: v is None)
    recoveredTopic: str | None = Field(default=None, pattern=r"^[A-Za-z0-9.]{2,32}$", exclude_if=lambda v: v is None)

    def frozen_range(self):
        if self.watchRange:
            return self.watchRange
        # A pre-feature archive may already contain a full trajectory of this exact watched item.
        for step in self.steps:
            if step.tool == "trajectory" and step.refs[:1] == [self.watchRef]:
                return WatchRange.from_facts([self.evidence[int(ref[1:]) - 1].fact for ref in step.refs])

    def validate_comparison(self, packet):
        if self.opportunityGap and self.opportunity:
            raise ValueError("conflicting_opportunity")
        primary_count = len(packet.facts)
        primary = {f"E{i+1}" for i in range(primary_count)}
        refs = set(self.comparison.refs)
        if packet.focus == "inflation" and packet.purpose == "radar":
            # The two levels must be observed on the same day, independently of the reference month.
            real = {item.fact.date for item in self.evidence if item.ref in refs and item.topic == "realRates"
                    and item.fact.source == "treasury_tips" and item.fact.label == "10 年期实际收益率"}
            comp = {item.fact.date for item in self.evidence if item.ref in refs and item.topic == "realRates"
                    and item.fact.source == "treasury_spread" and item.fact.label == "10 年期通胀补偿代理"
                    and item.ref == self.watchRef}
            if not {"E2", "E6"} <= refs or not real & comp:
                raise ValueError("missing_macro_comparison")
        if self.carried and (not self.previousId or len({item.topic for item in self.carried}) != len(self.carried)
                             or self.recoveredTopic in {item.topic for item in self.carried}):
            raise ValueError("invalid_carried_requests")
        if self.crossWatch:
            second = next((r for r in self.evidence if r.ref == self.crossWatch.ref and r.ref in refs), None)
            main = next((r for r in self.evidence if r.ref == self.watchRef), None)
            if not main or not second or not supports_cross(main, second):
                raise ValueError("invalid_cross_watch")
        if update := self.crossUpdate:
            observed = next((r for r in self.evidence if r.ref == update.ref and r.ref in refs), None)
            if (not observed or not self.previousId or observed.topic != self.recoveredTopic
                    or observed.topic not in CROSS_TOPICS or observed.fact.date <= update.baseline.date
                    or observed.fact.value == update.baseline.value
                    or (observed.fact.value > update.baseline.value) != (update.trigger == "increase")):
                raise ValueError("invalid_cross_update")
        if self.firstUpdate:
            prior = next((step.refs[0] for step in self.steps if step.tool == "previous" and step.refs), None)
            current = next((item.fact for item in self.evidence if item.ref == prior), None)
            if (not current or not self.previousId or not self.priorDate
                    or not self.priorDate < self.firstUpdate.date <= current.date
                    or (self.firstUpdate.date == current.date and self.firstUpdate.value == current.value)):
                raise ValueError("invalid_first_update")
        if self.priorSeries:
            days = [p.date for p in self.priorSeries]
            if (not self.previousId or days[0] != self.priorDate or days != sorted(set(days), reverse=True)
                    or not any(s.tool == "previous" and s.refs for s in self.steps)):
                raise ValueError("invalid_prior_series")
        if self.priorRange and (not self.previousId or self.priorRange.points[0].date != self.priorDate):
            raise ValueError("invalid_prior_range")
        if self.priorConfirmation and (not self.priorExpectation or
                test_boundary(self.priorConfirmation, self.priorExpectation, self.priorRange) is None):
            raise ValueError("invalid_prior_test")
        if self.priorExpectation and (not self.priorDate or not self.previousId):
            raise ValueError("missing_previous_baseline")
        if bool(self.pursueRef) != bool(self.pursueEvent) or (self.pursueRef and not any(
                row.ref == self.pursueRef and row.ref in refs and row.topic in PROPOSALS
                for row in self.evidence)):
            raise ValueError("invalid_research_proposal")
        if self.recoveredTopic and (not self.priorDate or not any(
                item.topic == self.recoveredTopic and item.ref in refs for item in self.evidence)):
            raise ValueError("missing_recovered_topic")
        for step in self.steps:
            if step.topic == "etfOfficial" and (packet.focus != "etf" or packet.purpose != "radar"
                                                 or packet.demo or packet.evidence_issue()):
                raise ValueError("invalid_etf_source")
            if step.loadShape:
                if (not step.loadShape.matches(packet) or
                        set(step.refs) & refs and not {"E6", *step.refs} <= refs):
                    raise ValueError("invalid_shape_comparison")
        if packet.focus == "nuclearSupply" or any(item.topic == "supplyLoad" for item in self.evidence):
            from .research_uprates import valid_load
            load = [item for item in self.evidence if item.topic == "supplyLoad"]
            if (not valid_load(packet, [item.fact for item in load])
                    or not {"E3", load[3].ref, load[4].ref} <= refs):
                raise ValueError("invalid_uprate_comparison")
        sector = [item for item in self.evidence if item.topic == "ticSectors"]
        if sector:
            from .research_flow_split import valid_facts
            if (not valid_facts(packet, [item.fact for item in sector])
                    or not {"E1", sector[1].ref, sector[2].ref, sector[5].ref} <= refs):
                raise ValueError("invalid_tic_sectors")
        policy = [item for item in self.evidence if item.topic == "policyBridge"]
        if policy:
            if (packet.focus != "policyPath" or len(policy) != 4 or len(packet.facts) != 12
                    or not all(item.ref in refs and item.fact.start == packet.facts[0].date
                               and item.fact.date == packet.facts[4].date and item.fact.unit == "bp" for item in policy)
                    or "E8" not in refs or round(policy[1].fact.value - policy[2].fact.value, 6) != policy[3].fact.value):
                raise ValueError("invalid_policy_bridge")
        pace = [item for item in self.evidence if item.topic == "ticPace"]
        if pace:
            from .research_rotation import valid_scenarios
            if not valid_scenarios(packet, [item.fact for item in pace]):
                raise ValueError("invalid_tic_scenario")
            for i, (actual, gap) in enumerate(zip(pace[::2], pace[1::2])):
                if gap.ref in refs and (actual.ref not in refs or f"E{i+3}" not in refs
                                        or not re.search("试算|门槛|假设", self.comparison.text)):
                    raise ValueError("incomplete_tic_scenario")
        scenario = [item for item in self.evidence if item.topic == "collectionStress"]
        if any(x.ref in refs for x in scenario):
            if (len(scenario) % 2 or not re.search("情景|假设|试算|模拟", self.comparison.text)
                    or any((a.ref in refs) != (b.ref in refs) for a, b in zip(scenario[::2], scenario[1::2]))):
                raise ValueError("incomplete_stress_comparison")
        market = [row for row in self.evidence if row.topic == "chipTape"]
        for item in market:
            if item.fact.unit == "个百分点" and (item.ref == self.watchRef or item.ref in refs and
                    len({r.fact.label for r in market if r.ref in refs and r.fact.date == item.fact.date
                         and r.fact.unit == "%"}) != 2):
                raise ValueError("missing_market_pair")
        context = [v for v in self.evidence if v.topic == "positionBackdrop"]
        if context or self.recoveryOf:
            cited = [v for v in self.evidence if v.topic == "tff.13874A" and v.ref in refs]
            changes = {v.fact.label.split(" · ")[-1] for v in cited if v.fact.start}
            if (len(context) != 2 or not all(v.ref in refs for v in context) or "E7" not in refs
                    or not {"杠杆资金多头变化", "杠杆资金空头变化"} <= changes
                    or not any(v.ref == self.watchRef and not v.fact.start for v in cited)
                    or any(v.fact.date != context[0].fact.date for v in cited + context)
                    or any(v.fact.start != context[0].fact.start for v in cited + context if v.fact.start)
                    or (self.recoveryOf and (self.previousId or self.priorDate))):
                raise ValueError("invalid_position_backdrop")
        if packet.focus == "ticDivergence":
            from .research_tic_divergence import validate_month
            step = next((s for s in self.steps if s.topic == "ticResidual" and s.tool == "evidence"), None)
            month = [item for ref in step.refs for item in self.evidence if item.ref == ref and item.topic == "ticResidual"] if step else []
            if (not validate_month([item.fact for item in month]) or "E3" not in refs
                    or not all(x.ref in refs for x in month[:3]) or self.watchRef != month[2].ref):
                raise ValueError("invalid_sector_watch")
        cash = [item for item in self.evidence if item.topic == "muCash"]
        detail = [s for s in self.steps if s.topic == "muCash" or s.cashColumn]
        if cash or detail or self.recoveredTopic == "muCash":
            from .research_micron_timing import cash_facts
            tracked = next((v for v in self.evidence if v.ref == self.watchRef), None)
            if (len(detail) != 1 or not detail[0].cashColumn or detail[0].topic != "muCash"
                    or detail[0].tool != "evidence" or detail[0].refs != [x.ref for x in cash]
                    or self.recoveredTopic != "muCash" or not self.previousId
                    or not tracked or tracked.topic != "MU.balance" or tracked.fact.label != "应收款项"
                    or not any(s.tool == "previous" and tracked.ref in s.refs for s in self.steps)
                    or tracked.fact.date != self.priorDate or tracked.fact.date != detail[0].cashColumn.end
                    or tracked.fact.unit != "USD" or tracked.fact.source != "micron_ir"
                    or [x.fact for x in cash] != cash_facts(detail[0].cashColumn, packet)
                    or tracked.fact.url != cash[0].fact.url or tracked.fact.filed != cash[0].fact.filed
                    or refs != {"E4", "E5", tracked.ref, *(x.ref for x in cash)}):
                raise ValueError("invalid_cash_review")
        timing = [item for item in self.evidence if item.topic == "muQuarter"]
        if timing:
            tracked = next((v for v in self.evidence if v.ref == self.watchRef), None)
            if (not self.previousId or "E28" not in refs or len(timing) != 3 or not all(v.ref in refs for v in timing)
                    or not tracked or tracked.topic != "MU.conversion" or tracked.fact.unit != "个百分点"
                    or tracked.fact.date != timing[0].fact.date):
                raise ValueError("missing_collection_comparison")
        joint = [item for item in self.evidence if item.topic == "rateBridge"]
        if joint and ("E8" not in refs or len(joint) != 4 or not all(item.ref in refs for item in joint)):
            raise ValueError("missing_cross_study_evidence")
        for name, required in (("chipRates", 2), ("reserveFunding", 3)):
            referenced = [item for item in self.evidence if item.topic == name and item.ref in refs]
            if referenced and sum(bool(item.fact.start) for item in referenced) < required:
                raise ValueError("missing_rate_comparison")
        tail = {item.fact.label for item in self.evidence if item.topic == "sofrOrigin" and item.ref in refs}
        if tail and not {"原高端利差", "原整体利差"} <= tail:
            raise ValueError("missing_tail_comparison")
        bounds = [item for item in self.evidence if item.topic == "pjmBounds"]
        if bounds:
            if ([item.fact.label for item in bounds] != ["原窗口缺预测", "偏高小时数上限", "偏低小时数上限", "同向至少需要"]
                    or any(item.fact.unit != "小时" or item.fact.source != "eia930:PJM" for item in bounds)):
                raise ValueError("invalid_forecast_bounds")
            missing, high, low, required = (item.fact.value for item in bounds)
            if (any(int(n) != n for n in (missing, high, low)) or not 1 <= missing <= 5
                    or min(high, low) < missing or high + low > 6 + missing or required != 5):
                raise ValueError("invalid_forecast_bounds")
            group = {item.ref for item in bounds}
            if refs & group and not group <= refs:
                raise ValueError("incomplete_forecast_bounds")
        partial = {item.fact.label for item in self.evidence if item.topic == "pjmPartial" and item.ref in refs}
        if partial and "配对小时数" not in partial:
            raise ValueError("missing_coverage")
        if self.recoveredTopic in GRID_REVIEWS:
            review = [item for item in self.evidence if item.topic == self.recoveredTopic]
            if "E7" not in refs or len(review) != 4 or not all(item.ref in refs for item in review):
                raise ValueError("missing_window_comparison")
        if self.recoveredTopic == "pjmEarly":
            early = [item for item in self.evidence if item.topic == "pjmEarly"]
            if len(early) not in (4, 5) or not all(item.ref in refs for item in early[:2] + early[4:]):
                raise ValueError("missing_early_comparison")
        if self.recoveredTopic in ("pjmRegion", "pjmWindow"):
            regions = {row.fact.label for row in self.evidence if row.ref in refs and row.topic == self.recoveredTopic}
            if not {"Dominion 分区变化", "其余 PJM 变化"} <= regions:
                raise ValueError("missing_region_citations")
        if self.recoveredTopic in ("pjmForecast", "pjmWindow"):
            cited = {item.fact.label for item in self.evidence if item.ref in refs
                     and item.topic == self.recoveredTopic and item.fact.basis == "截至观测时点的 6 小时"}
            if not {"日前预测电量", "相对预测偏差"} <= cited:
                raise ValueError("missing_forecast_citations")
        if (not refs.intersection(primary) or not refs <= primary | {row.ref for row in self.evidence}
                or len(refs) != len(self.comparison.refs) or self.watchRef not in refs
                or re.search(r"\d|[%％$]|https?://", self.comparison.text, re.I)
                or (self.priorDate and not any(step.tool == "previous" and step.refs and step.refs[0] in refs
                                               for step in self.steps))):
            raise ValueError("invalid_agent_comparison")

    @model_validator(mode="after")
    def valid_refs(self):
        labels = {f"X{i + 1}" for i in range(len(self.evidence))}
        if ([row.ref for row in self.evidence] != [f"X{i + 1}" for i in range(len(labels))]
                or self.watchRef not in labels
                or {ref for step in self.steps for ref in step.refs} != labels
                or not labels.intersection(self.comparison.refs)):
            raise ValueError("invalid_agent_refs")
        if not valid_test(self.opportunity, self.evidence[int(self.watchRef[1:]) - 1].fact, self.watchRange):
            raise ValueError("unsupported_confirmation")
        if self.watchRange:
            anchor = self.evidence[int(self.watchRef[1:]) - 1].fact
            if self.watchRange.registeredAt or self.watchRange.points[0] != FirstUpdate(date=anchor.date, value=anchor.value):
                raise ValueError("mismatched_range_anchor")
        if any(row.topic in CONTEXT_TOPICS and row.ref == self.watchRef for row in self.evidence):
            raise ValueError("invalid_watch_topic")
        if sum(step.topic == SHAPE_TOPIC for step in self.steps) > 1:
            raise ValueError("duplicate_shape")
        if sum(step.tool == "precedents" for step in self.steps) > 1:
            raise ValueError("duplicate_precedents")
        for step in self.steps:
            if step.topic == "etfOfficial" and (step.tool != "WebFetch" or step.refs
                    or step.outcome not in ("consulted", "limited", "unavailable")):
                raise ValueError("invalid_etf_check")
            if step.topic in ("tipsOfficial", "yieldOfficial"):
                if (not step.officialDate or step.officialDate.weekday() >= 5 or step.tool != "WebFetch"
                        or step.outcome not in ("consulted", "limited", "unavailable") or step.refs):
                    raise ValueError("invalid_treasury_check")
            elif step.officialDate:
                raise ValueError("unexpected_official_date")
            if bool(step.loadShape) != (step.topic == SHAPE_TOPIC):
                raise ValueError("invalid_shape")
            if step.loadShape:
                rows = [item for item in self.evidence if item.topic == SHAPE_TOPIC]
                if (step.outcome != "snapshot" or step.refs != [item.ref for item in rows]
                        or [item.fact for item in rows] != step.loadShape.facts()):
                    raise ValueError("invalid_shape_facts")
            if (step.tool == "precedents") != (step.topic == HISTORY_TOPIC) or bool(step.rateHistory) != (step.tool == "precedents"):
                raise ValueError("invalid_precedents")
            if step.rateHistory:
                rows = [item for item in self.evidence if item.topic == HISTORY_TOPIC]
                if (not rows or step.outcome != "snapshot" or step.refs != [item.ref for item in rows]
                        or [item.fact for item in rows] != step.rateHistory.facts()):
                    raise ValueError("invalid_history_facts")
                for i in range(0, len(rows), 5):
                    group = step.refs[i:i+5]
                    if set(group).intersection(self.comparison.refs) and group[0] not in self.comparison.refs:
                        raise ValueError("missing_history_count")
            if any(self.evidence[int(ref[1:]) - 1].topic != step.topic for ref in step.refs):
                raise ValueError("invalid_agent_topic")
            if (step.tool == "sensitivity") != (step.topic in SENSITIVITY_TOPICS):
                raise ValueError("invalid_sensitivity")
            if step.tool == "trajectory":
                rows = [self.evidence[int(ref[1:]) - 1].fact for ref in step.refs]
                if not step.series or step.series != compare(rows):
                    raise ValueError("invalid_series")
            elif step.series:
                raise ValueError("unexpected_series")
        return self
