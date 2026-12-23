"""Deterministic, read-only corrections derived from a full verified task."""

from collections import defaultdict

from .research_agent_text import drawdown_conflicts
from .research_agent_windows import Move, price_moves, window_issues
from .research_models import AgentArchiveCorrection, AgentTaskResult, EvidenceItem


def _price_text(moves: list[Move], rows: dict[str, EvidenceItem]) -> str:
    # A five-session spread can contain a daily result with the opposite
    # sign. State both results. Never guess which one the writer intended.
    lines = []
    for move in sorted(moves, key=lambda m: (m.periods, m.peer)):
        item = rows[move.ref]
        if not item.eventDate:
            continue
        dates = item.eventDate.isoformat()
        if move.periods > 1:
            trace = item.calculation
            start = trace.window.startDate if trace.window else rows[trace.inputEvidenceIds[0]].eventDate
            if not start:
                continue
            dates = f"{start} 至 {dates}"
        line = f"{dates}，{move.description()}。"
        if line not in lines:
            lines.append(line)
    return "".join(lines)


def archive_corrections(task: AgentTaskResult) -> list[AgentArchiveCorrection]:
    """Only used after read_agent_result has checked the calculations, dates and references."""
    if not task.origin or task.status != "completed" or not task.reading or task.evidenceNumbers:
        return []
    rows = {row.id: row for row in task.evidence}
    moves = price_moves(task.evidence, task.origin.topic)
    grouped = defaultdict(list)
    for issue in window_issues(task.reading, task.evidence, task.origin.topic):
        ids = tuple(task.evidence[n - 1].id for n in issue.references)
        if ids:
            grouped[ids, issue.missing_spread].append(issue.location)
    corrections = []
    for (ids, missing_spread), locations in grouped.items():
        if missing_spread:
            message = ("原引用含新闻材料。" if any(rows[ref].kind == "news" for ref in ids) else "")
            corrections.append(AgentArchiveCorrection(
                kind="insufficient", locations=locations, evidenceIds=list(ids),
                text=message + "本条缺少标的与基准同一窗口的收益差，暂不判断相对强弱。",
            ))
            continue
        cited = [m for m in moves if m.ref in ids]
        # Prefer a spread to a duplicate absolute return for the same close.
        paired = {(rows[m.ref].eventDate, m.periods) for m in cited if m.peer}
        selected = [m for m in cited if m.peer or (rows[m.ref].eventDate, m.periods) not in paired]
        if text := _price_text(selected, rows):
            corrections.append(AgentArchiveCorrection(
                kind="price_window", locations=locations, text=text,
                evidenceIds=list(dict.fromkeys(m.ref for m in selected)),
            ))
    for index, ref, _, earliest in drawdown_conflicts(task.reading, rows):
        item = rows[ref]
        sessions = len(item.calculation.inputEvidenceIds) - 1
        text = (f"以 {item.eventDate} 为基准，下一次收盘复算滚动 {sessions} 期最大回撤，"
                "核对是否加深或维持不变。")
        if earliest is not None:
            text += f"至少再取得 {earliest} 个新收盘价后，才可检验该窗口的最大回撤是否变浅。"
        corrections.append(AgentArchiveCorrection(
            kind="drawdown", locations=[f"下一步核查第 {index} 条"], text=text, evidenceIds=[ref],
        ))
    return corrections
