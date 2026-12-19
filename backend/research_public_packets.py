"""Fixed public-only projections shared by the read-only MCP and local diagnostics."""

from datetime import datetime
from hashlib import sha256
from typing import Literal

from .research_claude import MAX_PACKET_BYTES, Packet, focus_facts
from .research_cftc import position_windows
from .research_working_capital import SUBJECT as CAPITAL_SUBJECT, cached_coverage
from .research_eps import SUBJECT as EPS_SUBJECT, cached_eps
from .research_profit import ISSUERS, SUBJECT, cached_bridges
from .research_fomc import meeting_windows
from .research_public import FeedBatch, FeedReads, balance_facts, cached_feed, load_decisions, policy_facts, position_rate_facts
from .research_store import ResearchStore
from .research_etf import SUBJECT as ETF_SUBJECT
from .research_reserves import SUBJECT as RESERVE_SUBJECT
from .research_policy_path import SUBJECT as PATH_SUBJECT, policy_path
from .research_macro_brief import SUBJECT as MACRO_SUBJECT, macro_brief
from .research_real_rates import SUBJECT as REAL_SUBJECT, real_rate_study


Topic = Literal["etf", "reserves", "macroBrief", "curve", "realRates", "inflation", "policy", "policyPath", "flows", "positions", "positionRates", "profitBridge", "perShare", "workingCapital",
                "AAPL", "MSFT", "MU", "NVDA", "AAPL.cash", "MSFT.cash", "MU.cash", "NVDA.cash",
                "AAPL.balance", "MSFT.balance", "MU.balance", "NVDA.balance"]
TOPICS = {
    "etf": ("etf", ETF_SUBJECT, "etf"),
    "reserves": ("h41", RESERVE_SUBJECT, "reserves"),
    "realRates": ("tips", REAL_SUBJECT, "realRates"),
    "macroBrief": ("local", MACRO_SUBJECT, "macroBrief"),
    "curve": ("treasury", "美国国债", "curve"),
    "inflation": ("fred", "美国宏观", "inflation"),
    "policyPath": ("local", PATH_SUBJECT, "policyPath"),
    "policy": ("fomc", "美联储议息窗口", "policy"),
    "flows": ("tic", "美国跨境证券资金", "flows"),
    "positions": ("cftc", "金融期货持仓", "positions"),
    "positionRates": ("cftc", "美债收益率与期货净仓", "positionRates"),
    "workingCapital": ("local", CAPITAL_SUBJECT, "workingCapital"),
    "perShare": ("local", EPS_SUBJECT, "perShare"),
    "profitBridge": ("local", SUBJECT, "profitBridge"),
    **{instrument.split(":")[1] + suffix: (provider, instrument, focus)
       for instrument, provider in ISSUERS.items() for focus, suffix in (("quality", ""), ("cash", ".cash"), ("balance", ".balance"))},
}

Bundle = Literal["macro", "capital", "earnings", "all"]
_MACRO = ("macroBrief", "inflation", "curve", "realRates", "policy", "policyPath")
_CAPITAL = ("reserves", "etf", "flows", "positions", "positionRates")
BUNDLES = {
    "macro": _MACRO,
    "capital": _CAPITAL,
    "earnings": tuple(key for key in TOPICS if key not in _MACRO + _CAPITAL),
    "all": tuple(TOPICS),
}


def projection_version(prompt: str) -> str:
    return sha256(prompt.encode()).hexdigest()


def bundle_version(bundle: Bundle, versions: dict[str, str | None]) -> str:
    # Domain-separated from the individual prompt hashes. Fixed topic order
    # and explicit gaps prevent one missing topic from masking another.
    entries = [f"{topic}={versions[topic] or '-'}" for topic in sorted(BUNDLES[bundle])]
    return sha256("\n".join(["richman/public/v1", bundle, *entries]).encode()).hexdigest()


def public_packet(store: ResearchStore, topic: Topic, now: datetime,
                  batch: FeedBatch | None = None) -> tuple[str, Packet | None]:
    reads = FeedReads(now, batch)
    key, subject, focus = TOPICS[topic]
    if topic == "policyPath":
        facts, notes = policy_path(store, reads)
        state = "partial" if notes else "ok"
    elif topic == "macroBrief":
        facts, notes = macro_brief(store, reads)
        state = "partial" if notes else "ok"
    elif topic == "workingCapital":
        facts, missing, retained = cached_coverage(store, reads)
        state = "partial" if missing or retained else "ok"
    elif topic == "perShare":
        facts, missing, retained = cached_eps(store, reads)
        state = "partial" if missing or retained else "ok"
    elif key == "local":
        facts, missing, retained = cached_bridges(store, ISSUERS, now, reads=reads)
        state = "partial" if missing or retained else "ok"
    else:
        feed = cached_feed(store, key, reads=reads)
        if not feed.batch or not feed.fetchedAt or feed.fetchedAt > now:
            return "empty", None
        facts = balance_facts(feed.batch) if focus == "balance" else focus_facts(focus, feed.batch.facts)
        state = feed.state
    if topic in ("policy", "positionRates", "realRates"):
        rates = cached_feed(store, "treasury", reads=reads)
        if not rates.batch or not rates.fetchedAt or rates.fetchedAt > now:
            return "empty", None
        if topic == "realRates":
            _, facts = real_rate_study(rates.batch.rates or [], feed.batch.tips or [])
        elif topic == "positionRates":
            windows = position_windows(feed.batch.positions or [], rates.batch.rates or [])
            facts = position_rate_facts(windows, max((f.date for f in facts), default=None))
        else:
            events = meeting_windows(feed.batch.meetings or [], rates.batch.rates or [])
            load_decisions(store, events, now, reads=reads)
            facts = policy_facts(events)
        if rates.state != "ok":
            state = rates.state
    if not facts:
        return "empty", None
    packet = Packet(focus=focus, subject=subject, facts=facts, demo=False)
    if reads.refreshing or packet.evidence_issue(now) or len(packet.prompt().encode()) > MAX_PACKET_BYTES:
        return "ineligible", None
    return state, packet
