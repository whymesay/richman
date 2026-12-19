"""Numeric TFF tool views. The primary packet and archived E references stay unchanged."""
from .research_cftc import CFTC_SOURCE, CONTRACTS, adjacent_reports
from .research_claude import Packet
from .research_public import PublicFact, _position_facts


SIDE_TOPICS = {"tff." + code: code for code in CONTRACTS}


def with_history(packet, series):
    """Expose older rows to trajectory without resurrecting an absent latest interval."""
    facts = list(packet.facts)
    wanted = {(f.source, f.label) for f in facts if f.label.endswith(("净持仓变化", "未平仓量"))}
    for contract in series:
        first = contract.observations[0]
        interest = next(f for f in packet.facts if f.source == "cftc:" + contract.contractCode
                        and f.label.endswith("未平仓量"))
        facts.append(interest.model_copy(update={"date": first.date, "value": first.openInterest}))
        for end in range(len(contract.observations) - 1, 1, -1):
            pair = contract.model_copy(update={"observations": contract.observations[end-2:end]})
            facts.extend(f for f in _position_facts([pair]) if (f.source, f.label) in wanted)
    return packet.model_copy(update={"facts": facts})


def breakdown(topic, series):
    code = SIDE_TOPICS[topic]
    contract = next(s for s in series if s.contractCode == code)
    points = contract.observations
    if not points[-1].sides:
        return None
    facts = []
    for index in range(len(points) - 1, -1, -1):
        point = points[index]
        if point.sides is None:
            continue
        prior = points[index - 1] if index else None
        for field, category in (("managers", "资管机构"), ("leveraged", "杠杆资金")):
            for side, name in (("Long", "多头"), ("Short", "空头")):
                count = getattr(point.sides, field + side)
                label = f"{contract.name} · {category}{name}"
                fact = PublicFact(label=label, source="cftc:" + code, date=point.date, value=count,
                                  unit="张", url=CFTC_SOURCE, basis="TFF 仅期货 · 分方向持仓")
                facts.append(fact)
                if index == len(points) - 1 and prior and prior.sides and adjacent_reports(prior.date, point.date):
                    facts.append(fact.model_copy(update={
                        "label": label + "变化", "start": prior.date, "basis": "TFF 仅期货 · 相对上期",
                        "value": count - getattr(prior.sides, field + side),
                    }))
    return Packet(subject=contract.name + " · 资管与杠杆资金多空明细", focus="positions", facts=facts, demo=False)
