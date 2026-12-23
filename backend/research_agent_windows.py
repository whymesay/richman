"""Keep the latest close and multi-session performance distinct in new findings."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
import re
from unicodedata import normalize

from .research_agent_calculations import RETURN_FORMULA, SPREAD_FORMULA
from .research_models import EvidenceItem, Reading


@dataclass(frozen=True)
class Move:
    ref: str
    periods: int
    symbol: str
    own: float
    peer: str = ""
    spread: float | None = None
    daily: tuple[tuple[float, float], ...] = ()
    dates: tuple[date, ...] = ()

    def description(self) -> str:
        period = "单日" if self.periods == 1 else f"近{self.periods}期"
        change = "上涨" if self.own > 0 else "下跌" if self.own < 0 else "持平"
        label = f"{self.symbol} {period}{change}"
        if self.spread is not None:
            relative = "跑赢" if self.spread > 0 else "跑输" if self.spread < 0 else "持平于"
            label += f"，{relative} {self.peer}"
        return label


def _ticker(asset: str) -> str:
    return asset.rpartition(":")[2].removesuffix("-USD")


def price_moves(evidence: Iterable[EvidenceItem], topic: str) -> list[Move]:
    """Only use traceable observations. A spread contains the aligned daily samples itself."""
    by_id = {item.id: item for item in evidence}
    moves = []
    for item in by_id.values():
        trace = item.calculation
        if not trace or item.value is None or item.instruments[:1] != [topic]:
            continue
        symbol = _ticker(topic)
        if trace.formula == RETURN_FORMULA:
            if match := re.search(r"连续 (1|5|20|60) 期收盘收益率$", item.title):
                moves.append(Move(item.id, int(match[1]), symbol, item.value))
        elif trace.formula == SPREAD_FORMULA and trace.window and len(item.instruments) == 2:
            window = trace.window
            pairs = window.pairedReturns
            if (not pairs or len(pairs) != window.sampleCount or pairs[-1].sessionDate != window.endDate
                    or len(trace.inputEvidenceIds) != 2):
                continue
            peer = _ticker(item.instruments[1])
            last = pairs[-1]
            moves.append(Move(item.id, 1, symbol, last.leftReturn * 100, peer,
                              (last.leftReturn - last.rightReturn) * 100))
            if window.sampleCount > 1:
                # The two verified input returns are the authority for the
                # interval. Avoid recomputing their signs from rounded samples.
                own = by_id.get(trace.inputEvidenceIds[0])
                if own and own.value is not None and own.instruments == [topic]:
                    daily = tuple((p.leftReturn, p.rightReturn) for p in pairs)
                    moves.append(Move(item.id, window.sampleCount, symbol, own.value, peer, item.value,
                                      daily, tuple(p.sessionDate for p in pairs)))
    return moves


_RECENT_DAY = r"(?:最新|最近)(?:一日|(?:一个?)?(?:完整)?(?:交易日|收盘日?|日线))"
_DAILY = rf"(?:当日|单日|当天|当期收盘日|{_RECENT_DAY}|最后(?:一天|一个交易日))"
_VAGUE_SPAN = re.compile(
    r"(?:近|过去|最近|上|本)(?:[一二两三四五六七八九十\d]+个?)?(?:交易)?(?:周|月)"
    r"|近期|短期|短线|较长窗口|(?:短|长)窗口|一周|整周"
)
_IMPLICIT_DAY = re.compile(rf"(?:{_DAILY}|随后|接着)(?:仍|继续|再度|则|小幅|大幅|股价|收盘价?){{0,3}}")
_SPAN = r"(\d{1,3}|六十|二十|[一二两三四五六七八九十])(?:个)?(?:交易日|期(?!货|权)|日|天)"
_PERIOD = re.compile(rf"{_DAILY}|(?<![.\d零一二两三四五六七八九十]){_SPAN}")
_STREAK = re.compile(rf"(?:最后|过去|近|最近|末){_SPAN}(?:连续|逐日|每天|每期|(?:均|都)单日)|连续{_SPAN}(?!累计|内|收盘收益率)")
_FIRST_DAYS = re.compile(rf"(?:近|过去){_SPAN}(?:的|内的?)?(?:前|最初){_SPAN}(?:均|都|逐日|每天|连续)")
_HISTORICAL = re.compile(r"曾(?:经|出现)?|部分交易日|个别交易日|窗口(?:内|首)|区间内.{0,5}多[个日天]")
_PREVIOUS = re.compile(r"(?:上|前)一(?:个)?(?:交易日|收盘日|日|天)|倒数第二(?:个)?(?:交易日|日|天|期)")
_LATEST = re.compile(rf"当日|当天|最新|{_RECENT_DAY}|最后一|本次|本期")
_CALENDAR_DATE = re.compile(r"(?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2}日?")
_NUMBER = {**dict(zip("一二三四五六七八九十", range(1, 11))), "两": 2, "二十": 20, "六十": 60}
_LEAD = ("跑赢", "领先", "强于", "优于", "胜过")
_LAG = ("跑输", "落后", "弱于", "逊于")
_RELATIVE = re.compile("(?:" + "|".join((*_LEAD, *_LAG, "持平于")) + r")(?!优势|幅度|局面|状态|集中)")
_CHANGE_SIDES = re.compile(
    rf"(?:(?:较|相比|由|从)?(?:{_PREVIOUS.pattern})(?:由|从)?|(?:单日|当日)(?:由|从))"
    rf"({_RELATIVE.pattern}[A-Z0-9./-]*)转为(?:单日)?(?={_RELATIVE.pattern})"
)
_MISSED_TIE_OR_MOVE = re.compile(
    r"未(?:达到|满足|实现|达成)(?:(?:上次|前次|上轮|上期)(?:核查|核验|核对|复测|登记|设定)的?)?"
    r"(?:追平|持平)或(跑赢|跑输)"
)
_ASSERTED_LEAD = re.compile(r"跑[赢输]|持平于|相对走[强弱]|(?:领先|落后|强于|弱于)(?:于)?[A-Z]")
_NAMED_PEER = re.compile(r"(?:^|和|及|与|以及)([A-Za-z][A-Za-z0-9.-]*)(?:/USD)?")
_UP = ("上涨", "反弹", "收涨", "走高", "收高", "大涨")
_DOWN = ("下跌", "回落", "收跌", "走低", "收低", "大跌")
_CHANGE = re.compile("|".join((*_UP, *_DOWN, r"[涨跌]$")))
_UNCERTAIN = re.compile(r"如果|若|能否|是否|尚未|无法|并未|未能|未必|假设|不代表|不支持|不能|预期|预计|可能|待确认|待验证"
                        r"|(?:上次|前次|原先|此前).{0,10}(?:要求|条件|预设|假设|设定|检查项)")
_NON_PRICE = re.compile(r"波动|回撤|成交量|收入|营收|出货|利润|毛利|订单|份额|利率|收益率曲线")
_BUSINESS_RANK = re.compile(
    r"(?:需求|成交量|交易量|活跃度|关注度|收入|营收|利润|份额|人气|出货量|订单量|资金净?流[入出]额?|净申购额?)"
    r"(?:方面|排名|表现|仍|保持|暂时|明显|相对|继续){0,3}(?:领先|落后|强于|弱于|优于|逊于)"
)
_AMBIGUOUS = ("价格涨跌或相对强弱须写明区间。请按 priceWindows 分别写“单日”“近5期”等，"
              "不要仅用“近期”“短线”“一周”。同一句引用对应区间的计算编号。")
_NO_SPREAD = "缺少同条引用的收益差。请补查 relative_window 并引用对应编号，或仅说明来源和证据缺口。"
_WRONG_PERIOD = "所述区间缺少对应引用。核对 priceWindows 的标的、对照和期数，按各自的编号分开引用。"
_WRONG_DIRECTION = "所述方向与该观察窗口相反。请按 priceWindows 分开核对单日和多期的涨跌与相对表现。"
_NO_SWITCH = ("不同长度窗口的方向相反不能证明当日刚刚反转。只有前一日方向不同，"
              "才能写“转为”。否则请并列陈述单日与累计表现。")


def _period_count(token: str | None) -> int:
    return 1 if not token else _NUMBER.get(token) or int(token)


def periods_in(text: str) -> list[int]:
    # “12月21日” is an attribution date, not a 21-session window.
    text = _CALENDAR_DATE.sub("", text)
    return [_period_count(match[1]) for match in _PERIOD.finditer(text)]


def session_date_in(text: str) -> tuple[int, ...] | None:
    """An article dateline is not a date for a close-to-close price comparison."""
    match = _CALENDAR_DATE.search(text)
    if not match or re.search(r"报道|消息|盘前|盘后|盘中|期货|发布|披露|公告", text):
        return None
    return tuple(int(part) for part in re.findall(r"\d+", match[0]))


def _mentions(symbol: str, text: str) -> bool:
    return bool(re.search(rf"(?<![A-Z0-9]){re.escape(symbol)}(?![A-Z0-9])", text, re.I))


def _relative_issue(clause: str, match: re.Match, window: list[Move]) -> str | None:
    candidates = [row for row in window if row.spread is not None]
    if not candidates:
        return _WRONG_PERIOD
    # Resolve both sides before checking the sign. A named benchmark
    # cannot borrow a favourable sign from a different comparison.
    right = clause[match.end():].removeprefix("于").removeprefix("了")
    right = _RELATIVE.split(right, maxsplit=1)[0]
    named = [row for row in candidates if _mentions(row.peer, right)]
    reverse = _mentions(candidates[0].symbol, right) and not named
    if reverse:
        named = [row for row in candidates if _mentions(row.peer, clause[:match.start()])]
    known = {row.peer.upper() for row in candidates} | {candidates[0].symbol.upper()}
    if any(code.upper().removesuffix("-USD") not in known for code in _NAMED_PEER.findall(right)):
        return _WRONG_PERIOD
    if reverse and not named:
        return _WRONG_PERIOD
    if not named and re.match(r"(?:大盘|科技股|科技板块|整个行业|全市场|市场整体|半导体板块|板块|行业整体)", right):
        return "只引用 ETF 收益时，须写明对照代码，不能把一只基金的表现外推到整个市场或行业。"
    values = [row.spread for row in named or candidates]
    peers = {row.peer for row in candidates}
    collective = len(peers) == 2 and re.match(r"两者|二者|两只|两个(?:基准|对照)", right)
    if not named and len(peers) > 1 and not collective:
        return "该窗口有多个对照，请在每个跑赢或跑输后写明具体代码，分别引用对应收益差。"
    if match[0] == "持平于":
        return _WRONG_DIRECTION if any(value != 0 for value in values) else None
    positive = (match[0] in _LEAD) != reverse
    if any(value <= 0 if positive else value >= 0 for value in values):
        return _WRONG_DIRECTION
    return None


def _daily_window(rows: list[Move], length: int, offset: int = 0) -> list[Move]:
    """A claim about consecutive days needs every one of those daily comparisons."""
    return [Move(row.ref, 1, row.symbol, left * 100, row.peer, (left - right) * 100)
            for row in rows if length > 0 and len(row.daily) >= length + offset
            for left, right in row.daily[-length - offset:-offset or None]]


def _past_run(clause: str, follow: str, rows: list[Move], length: int) -> bool:
    """Verify a historical relative streak and, when stated, the immediately following daily move."""
    relative = list(_RELATIVE.finditer(clause))
    after = list(_RELATIVE.finditer(follow))
    spans = periods_in(clause)
    periods = spans[0] if len(spans) > 1 else None
    for row in rows:
        if not row.daily or periods and row.periods != periods:
            continue
        for offset in range(int(bool(after)), len(row.daily) - length + 1):
            run = _daily_window([row], length, offset)
            if any(_relative_issue(clause, match, run) for match in relative):
                continue
            if after and any(_relative_issue(follow, match, _daily_window([row], 1, offset - 1))
                             for match in after):
                continue
            return True
    return False


def _issue(text: str, rows: list[Move], *, headline: bool, risk: bool = False) -> str | None:
    text = re.sub(r"\s+", "", normalize("NFKC", text))
    # Compare each side of a switch to its own day.
    text = _CHANGE_SIDES.sub(r"上一交易日\1，最新交易日转为", text)
    # Failing to tie or beat a peer asserts a loss. Verify that assertion
    # instead of checking the embedded target as if it were the result.
    text = _MISSED_TIE_OR_MOVE.sub(lambda match: "跑输" if match[1] == "跑赢" else "跑赢", text)
    for sentence in re.split(r"[。！？；;]", text):
        mentioned = []
        vague = False
        offset = 0
        clauses = re.split(r"[,，、]|但|而(?=近|单日|最新|当日)", sentence)
        for index, clause in enumerate(clauses):
            if not clause or _UNCERTAIN.search(clause):
                continue
            # Sales or product demand leading a ranking is not a claim
            # about stock returns. Keep any separate price comparisons.
            clause = _BUSINESS_RANK.sub("", clause)
            relative = list(_RELATIVE.finditer(clause))
            if not relative and _NON_PRICE.search(clause):
                continue
            periods = periods_in(clause)
            # A switch to an unspecified horizon must not borrow a previous
            # daily observation. A calendar week has no fixed session count.
            own = _CHANGE.search(clause)
            action = min((m.start() for m in [*relative, own] if m), default=len(clause))
            if (periods and _VAGUE_SPAN.search(clause[:action]) and not periods_in(clause[:action])
                    and not session_date_in(clause)):
                # In “短期累计领先与单日表现相反” the later "单日"
                # describes the comparator, not the earlier lead.
                return _AMBIGUOUS
            if periods:
                vague = False
            elif _VAGUE_SPAN.search(clause):
                vague = True
                mentioned.clear()
                offset = 0
            streak = _STREAK.search(clause)
            first = _FIRST_DAYS.search(clause)
            day = session_date_in(clause)
            if day and not streak and not any(p > 1 for p in periods) and any(row.dates for row in rows):
                matching = {n for row in rows for n, stamp in enumerate(reversed(row.dates))
                            if (stamp.year, stamp.month, stamp.day)[-len(day):] == day}
                if len(matching) != 1:
                    if relative or _CHANGE.search(clause):
                        return _WRONG_PERIOD
                    continue
                offset, = matching
                periods = [1]
            elif _PREVIOUS.search(clause):
                offset = 1
                periods = [1]
            elif offset and clause.startswith(("转为", "转而", "转至")):
                offset = 0
                periods = [1]
            elif _LATEST.search(clause) or any(value > 1 for value in periods):
                offset = 0
            if first:
                full, count = _period_count(first[1]), _period_count(first[2])
                periods = [count]
                offset = 0
            elif streak:
                # "近5期的最后3期逐日…" and "连续3期单日…" both refer to
                # the last three samples, not a comparison of two windows.
                periods = periods_in(streak[0])
                if re.search(r"(?:结束|终结|中断|打破)(?:了)?(?:此前)?连续", clause):
                    offset = 1
                if relative and _HISTORICAL.search(clause) and periods:
                    follow = clauses[index + 1] if index + 1 < len(clauses) else ""
                    if not re.match(r"(?:随后|紧接着|次日|下一(?:期|交易日))", follow) or _UNCERTAIN.search(follow):
                        follow = ""
                    if not _past_run(clause, follow, rows, periods[0]):
                        return "所述连续表现或随后单日表现与同一段逐日数据不符，请按 dailyReturns 逐日核对。"
                    if follow and _RELATIVE.search(follow):
                        clauses[index + 1] = ""
                    continue
            elif risk and (not periods or _HISTORICAL.search(clause)):
                # A risk can describe an occurrence inside the window. Do
                # not attribute an unspecified earlier day to the last one.
                continue
            mentioned.extend(periods)
            if not relative and not own:
                continue
            if not mentioned:
                if (headline or relative or vague
                        or own and _mentions(rows[0].symbol, clause[:own.start()])
                        and not re.search(r"报道|公告|盘中|期货|盘前|盘后|新闻|此前|曾经|正文", clause)
                        and not re.match(r"(?:新增|此前)?(?:新闻)?正文显示", sentence)):
                    return _AMBIGUOUS
                continue
            shared = re.search(r"均(?!量|价|值)|都|(?:和|与|及)近\d+期", clause)
            if len(set(periods)) > 1 and not relative and own and not shared:
                # In "单日反弹后仍低于近5期峰值", the peak belongs to
                # a different window than the price move.
                periods = periods_in(clause[:own.start()]) or periods
            if len(set(periods)) > 1 and not shared:
                return _AMBIGUOUS
            scopes = set(periods or mentioned) if shared else {(periods or mentioned)[-1]}
            for period in scopes:
                if first:
                    source = [row for row in rows if row.periods == full]
                    window = _daily_window(source, count, full - count) if 0 < count <= full else []
                elif streak or offset:
                    window = _daily_window(rows, period, offset)
                else:
                    window = [row for row in rows if row.periods == period]
                if not window and (headline or relative or _mentions(rows[0].symbol, clause)):
                    return f"未引用 {period} 期价格对照。" + _WRONG_PERIOD
                for match in relative:
                    if issue := _relative_issue(clause, match, window):
                        return issue
                    if period == 1 and clause[:match.start()].endswith(("转为", "转而", "转至")):
                        peers = {row.peer for row in window if row.peer}
                        named = {peer for peer in peers if _mentions(peer, clause[match.end():])}
                        # Compare two *daily* spreads. A positive cumulative
                        # spread can coexist with several losing days.
                        earlier = [row for row in rows if len(row.daily) >= 2 and row.peer in (named or peers)]
                        if {row.peer for row in earlier} != (named or peers) or any(
                            (previous[0] - previous[1]) * (last[0] - last[1]) >= 0
                            for previous, last in (row.daily[-2:] for row in earlier)
                        ):
                            return _NO_SWITCH
                if own and window:
                    prefix = clause[:own.start()]
                    peers = [row for row in window if row.peer and _mentions(row.peer, prefix)]
                    own_named = _mentions(rows[0].symbol, prefix)
                    values = [row.own - row.spread for row in peers]
                    if peers and own_named and not shared:
                        continue  # Ambiguous subject. Leave it to the challenge pass.
                    if own_named or (not peers and (streak or headline or _IMPLICIT_DAY.fullmatch(prefix))):
                        values.extend(row.own for row in window)
                    if any(value <= 0 if own[0] in (*_UP, "涨") else value >= 0 for value in values):
                        return _WRONG_DIRECTION
    return None


@dataclass(frozen=True)
class WindowIssue:
    location: str
    reason: str
    references: tuple[int, ...]

    @property
    def missing_spread(self) -> bool:
        return self.reason == _NO_SPREAD

    def notice(self) -> str:
        label = self.location
        if self.references:
            label += "（" + "、".join(f"E{n}" for n in self.references) + "）"
        if self.reason == _AMBIGUOUS:
            return f"{label}没有明确区间。请分别核对单日与多期收益。"
        if self.missing_spread:
            return f"{label}的相对强弱缺少同口径收益差引用。"
        if self.reason == _WRONG_DIRECTION:
            return f"{label}的涨跌或相对方向与所引区间不符，请核对逐日及累计收益。"
        if self.reason == _NO_SWITCH:
            return f"{label}缺少相邻两日方向反转的依据，请核对前一日和当日收益差。"
        if _WRONG_PERIOD in self.reason:
            return f"{label}缺少对应日期、期数或基准的价格对照，请核对所引数据。"
        return label + "需复核。" + self.reason.replace("dailyReturns", "逐日收益表")


def _missing_spread(text: str, moves: list[Move], *, news: bool = False) -> bool:
    if any(move.peer for move in moves):
        return False
    for sentence in re.split(r"[。;；！？]", re.sub(r"\s+", "", normalize("NFKC", text))):
        if news and re.match(r"(?:新增|此前|本次)?(?:报道|新闻|正文)(?:称|显示|指出|提及)",
                             _CALENDAR_DATE.sub("", sentence)):
            continue
        for part in re.split(r"[,，]|但", sentence):
            if (re.search(r"盘中|期货|盘前|盘后|未来|下次", part)
                    or news and re.search(r"报道|新闻称|公告|披露", part)):
                continue
            if _ASSERTED_LEAD.search(_BUSINESS_RANK.sub("", _UNCERTAIN.split(part, maxsplit=1)[0])):
                return True
    return False


def window_issues(reading: Reading, evidence: Iterable[EvidenceItem], topic: str) -> Iterator[WindowIssue]:
    """Check each claim independently and keep the original archive's evidence numbering."""
    evidence = list(evidence)
    moves = price_moves(evidence, topic)
    if not moves and not any(item.kind == "price" and item.instruments[:1] == [topic] for item in evidence):
        return

    def numbers(ids: set[str]) -> tuple[int, ...]:
        return tuple(n for n, item in enumerate(evidence, 1) if item.id in ids)

    refs = {ref for claim in reading.summary for ref in claim.evidenceIds}
    news = {item.id for item in evidence if item.kind == "news"}
    cited = [move for move in moves if move.ref in refs]
    if _missing_spread(reading.headline, cited, news=bool(news & refs)):
        yield WindowIssue("标题", _NO_SPREAD, numbers(refs))
    elif cited and (issue := _issue(reading.headline, cited, headline=True)):
        yield WindowIssue("标题", issue, numbers({m.ref for m in cited}))
    for label, claims, risk in (("关键依据", reading.summary, False), ("风险与反例", reading.risks, True)):
        for index, claim in enumerate(claims, 1):
            rows = [move for move in moves if move.ref in claim.evidenceIds]
            if _missing_spread(claim.text, rows, news=bool(news.intersection(claim.evidenceIds))):
                yield WindowIssue(f"{label}第 {index} 条", _NO_SPREAD, numbers(set(claim.evidenceIds)))
                continue
            if rows and (issue := _issue(claim.text, rows, headline=False, risk=risk)):
                yield WindowIssue(f"{label}第 {index} 条", issue, numbers({m.ref for m in rows}))


def window_issue(reading: Reading, evidence: Iterable[EvidenceItem], topic: str) -> str | None:
    """Report all affected claims in one repair turn without exposing internal IDs."""
    issues: dict[str, list[str]] = {}
    for issue in window_issues(reading, evidence, topic):
        refs = "、".join(f"E{n}" for n in issue.references)
        location = f"{issue.location}（{refs}）" if refs else issue.location
        issues.setdefault(issue.reason, []).append(location)
    return "".join("、".join(locations) + "需修订。" + reason for reason, locations in issues.items()) or None
