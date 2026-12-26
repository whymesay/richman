"""Reconcile adjacent SEC year-to-date statements without altering reported quarter fields."""

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .research_sources import _sec_archive

type PurchaseBasis = Literal["capex", "productivePurchases"]


class ReportedYtd(BaseModel):
    """A direct 6M/9M column. Never use this as a standalone quarter."""
    quarter: Literal[2, 3]
    start: date
    revenue: FiniteFloat
    operating: FiniteFloat | None
    cash: FiniteFloat | None
    capex: FiniteFloat | None
    productivePurchases: FiniteFloat | None


class CumulativeAmounts(BaseModel):
    """Original USD amounts in millions, just like the corresponding Filing."""
    revenue: FiniteFloat
    gross: FiniteFloat | None
    operating: FiniteFloat
    net: FiniteFloat
    cash: FiniteFloat
    capex: FiniteFloat


class CashProof(BaseModel):
    purchaseBasis: PurchaseBasis = "capex"
    quarter: Literal[2, 3]
    start: date
    previousEnd: date
    previousFiled: date
    previousUrl: str
    cumulative: CumulativeAmounts
    previous: CumulativeAmounts
    cash: FiniteFloat
    capex: FiniteFloat


_INCOME = ("revenue", "gross", "operating", "net")
_ALL = (*_INCOME, "cash", "capex", "productivePurchases")
type _Period = tuple[date, date]
type _Values = dict[str, set[float]]
type _Totals = dict[_Period, _Values]
type _Document = tuple[date, str, str]
type _Statement = tuple[str, date, date]


def _period_length(days: int) -> int | None:
    if 75 <= days <= 105:
        return 1
    if 165 <= days <= 200:
        return 2
    if 255 <= days <= 290:
        return 3
    return None


def _unique(values: _Values, names: tuple[str, ...]) -> dict[str, int] | None:
    if any(len(values.get(name, ())) != 1 for name in names):
        return None
    return {name: int(next(iter(values[name]))) for name in names}


def _amounts(values: dict[str, int], purchase: PurchaseBasis) -> CumulativeAmounts:
    return CumulativeAmounts(
        revenue=values["revenue"] / 1e6, operating=values["operating"] / 1e6, net=values["net"] / 1e6,
        gross=values["gross"] / 1e6 if "gross" in values else None, cash=values["cash"] / 1e6,
        capex=values[purchase] / 1e6,
    )


def _comparative_periods(data: _Totals, quarter: int) -> list[_Period]:
    periods = sorted((start, end) for start, end in data if _period_length((end - start).days + 1) == quarter)
    if (len(periods) != 2 or any(not 350 <= (b - a).days <= 380 for a, b in zip(*periods))
            or abs((periods[1][1] - periods[1][0]) - (periods[0][1] - periods[0][0])) > timedelta(days=7)):
        return []
    return periods


def _reported_ytd(quarter: int, document: _Document, data: _Totals) -> dict[_Statement, ReportedYtd]:
    """Directly reported totals are independent of the availability of adjacent releases."""
    if document[2] != "10-Q":
        return {}
    result = {}
    for start, end in _comparative_periods(data, quarter):
        singles = [d for d, last in data if last == end and _period_length((last - d).days + 1) == 1]
        if len(singles) != 1 or _period_length((singles[0] - start).days) != quarter - 1:
            return {}
        raw = data[start, end]
        values = {name: next(iter(items)) / 1e6 for name, items in raw.items() if len(items) == 1}
        if values.get("revenue", 0) <= 0:
            return {}
        purchase = "capex" if "capex" in raw else "productivePurchases"
        if values.get(purchase, 0) < 0:
            values.pop(purchase)
        result[document[1], singles[0], end] = ReportedYtd(
            start=start, quarter=quarter, revenue=values["revenue"], operating=values.get("operating"),
            cash=values.get("cash"), capex=values.get("capex"),
            productivePurchases=values.get("productivePurchases") if purchase == "productivePurchases" else None,
        )
    return result


def _pair(cik: str, quarter: int, document: _Document, earlier: _Document, data: _Totals,
          base: _Totals) -> dict[_Statement, CashProof]:
    filed, accession, form = document
    old_filed, before, old_form = earlier
    if form != "10-Q" or old_form != "10-Q" or old_filed >= filed:
        return {}
    # Require the two comparative columns from the same two releases. A
    # retrospective change to even one income line invalidates the whole pair.
    periods = _comparative_periods(data, quarter)
    # A missing gross-profit line is acceptable only when absent throughout
    # both filings. A partial or conflicting column still invalidates the pair.
    fields = {name for source in (data, base) for amounts in source.values() for name in amounts}
    required = _INCOME if "gross" in fields else ("revenue", "operating", "net")
    purchase: PurchaseBasis = "capex" if "capex" in fields else "productivePurchases"
    totals = (*required, "cash", purchase)
    result = {}
    for start, end in periods:
        singles = [day for day, last in data if last == end and _period_length((last - day).days + 1) == 1]
        if len(singles) != 1:
            return {}
        single, = singles
        prior_end = single - timedelta(days=1)
        if _period_length((single - start).days) != quarter - 1:
            return {}
        direct = data[single, end]
        if "cash" in direct or "capex" in direct or "productivePurchases" in direct:
            return {}
        income = _unique(direct, required)
        cumulative = _unique(data[start, end], totals)
        previous = _unique(base.get((start, prior_end), {}), totals)
        if (not income or not cumulative or not previous or min(income["revenue"], previous["revenue"]) <= 0
                or any(cumulative[key] - previous[key] != income[key] for key in required)
                or not 0 <= previous[purchase] <= cumulative[purchase]):
            return {}
        result[accession, single, end] = CashProof(
            quarter=quarter, start=start, previousEnd=prior_end, previousFiled=old_filed,
            previousUrl=f"{_sec_archive(cik, before)}{before}-index.htm",
            purchaseBasis=purchase, cumulative=_amounts(cumulative, purchase), previous=_amounts(previous, purchase),
            cash=(cumulative["cash"] - previous["cash"]) / 1_000_000,
            capex=(cumulative[purchase] - previous[purchase]) / 1_000_000,
        )
    return result


class CashReconciliation:
    """Index the USD contexts already read by the companyfacts collector."""

    def __init__(self):
        self._rows: dict[tuple[int, int], dict[_Document, _Totals]] = defaultdict(dict)
        self._metadata: dict[str, set[tuple[int, int, date, str]]] = defaultdict(set)
        self._invalid: set[str] = set()

    def observe(self, row: dict, name: str, filed: date, start: date, end: date) -> None:
        year, period = row.get("fy"), row.get("fp")
        if (name not in _ALL or row["form"] not in ("10-Q", "10-Q/A") or type(year) is not int
                or period not in ("Q1", "Q2", "Q3") or not _period_length((end - start).days + 1)):
            return
        quarter = int(period[1])
        document = filed, row["accn"], row["form"]
        self._metadata[row["accn"]].add((year, quarter, filed, row["form"]))
        fields = self._rows[year, quarter].setdefault(document, {}).setdefault((start, end), {})
        values = fields.setdefault(name, set())
        amount = row["val"]
        if amount != int(amount) or abs(amount) > 10**15:
            # Fractions of a dollar and out-of-range figures cannot participate
            # in exact integer reconciliation, even alongside duplicate values.
            self._invalid.add(row["accn"])
        else:
            values.add(amount)

    def cumulative(self) -> dict[_Statement, ReportedYtd]:
        results = {}
        for (_, quarter), releases in self._rows.items():
            if quarter == 1:
                continue
            # A later amendment cannot erase the directly reported 6M/9M
            # column from an earlier accession. Cross-document subtractions
            # in proofs() still require an unambiguous pair of releases.
            for document, values in releases.items():
                if document[1] not in self._invalid and len(self._metadata[document[1]]) == 1:
                    results.update(_reported_ytd(quarter, document, values))
        return results

    def proofs(self, cik: str) -> dict[_Statement, CashProof]:
        results = {}
        for (year, quarter), releases in self._rows.items():
            prior = self._rows.get((year, quarter - 1))
            if quarter == 1 or len(releases) != 1 or not prior or len(prior) != 1:
                continue
            document, = releases
            earlier, = prior
            if any(item[1] in self._invalid or len(self._metadata[item[1]]) != 1 for item in (document, earlier)):
                continue
            results.update(_pair(cik, quarter, document, earlier, releases[document], prior[earlier]))
        return results
