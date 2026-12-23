import json
import re
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from io import BytesIO
from itertools import islice
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

from pydantic import BaseModel, Field, FiniteFloat, HttpUrl
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .models import ArticleReference


class MaterialExcerpt(BaseModel):
    label: str
    text: str
    url: HttpUrl | None = None
    # Preserve fingerprints of previously saved, non-archive research material.
    archive: ArticleReference | None = Field(default=None, exclude_if=lambda ref: ref is None)


class FinancialMetric(BaseModel):
    label: str
    value: FiniteFloat
    unit: str
    start: date | None
    end: date
    previousValue: FiniteFloat | None
    previousStart: date | None
    previousEnd: date | None
    url: HttpUrl

    def direction_statement(self) -> str | None:
        if self.previousValue is None or self.value == self.previousValue:
            return None
        comparison = "较报表对照日" if self.start is None else "同比"
        return f"{self.label}{comparison}{'上升' if self.value > self.previousValue else '下降'}"


class GuidanceRange(BaseModel):
    label: str
    basis: str
    low: FiniteFloat
    high: FiniteFloat
    unit: str
    approximate: bool = False


class EarningsOutlook(BaseModel):
    period: str
    comparisonPeriod: str | None
    url: HttpUrl
    ranges: list[GuidanceRange]


class ResearchMaterial(BaseModel):
    accession: str | None = None
    form: str | None = None
    filed: date | None = None
    reportDate: date | None = None
    financials: list[FinancialMetric] = Field(default_factory=list)
    outlook: EarningsOutlook | None = None
    excerpts: list[MaterialExcerpt] = Field(default_factory=list)
    reportedFrom: str | None = None
    reportedFromUrl: HttpUrl | None = None

    @property
    def has_content(self) -> bool:
        return bool(self.financials or self.outlook or self.excerpts or self.reportedFrom or self.reportedFromUrl)

    @property
    def has_original_detail(self) -> bool:
        return bool(self.financials or self.outlook or any(item.url for item in self.excerpts))


class NoDoctype(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("Source contains a DTD")


_XBRL = "{http://www.xbrl.org/2003/instance}"
_IX = "{http://www.xbrl.org/2013/inlineXBRL}"
_REVENUE = "RevenueFromContractWithCustomerExcludingAssessedTax"
_GROSS = "GrossProfit"
_INVENTORY = "InventoryNet"
_CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"
_OPERATING_CASH = "NetCashProvidedByUsedInOperatingActivities"
_USD_FIELDS = {
    _REVENUE: "营业收入", _GROSS: "GAAP 毛利率", _INVENTORY: "期末库存", _CAPEX: "购置固定资产支出",
    "OperatingIncomeLoss": "营业利润", "NetIncomeLoss": "净利润", _OPERATING_CASH: "经营活动现金流量净额",
}
_XML_NUMBER = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", re.ASCII)
_MEMORY_TOPICS = (
    re.compile(r"\b(?:capacity|production|manufactur\w*|packaging|supply)\b|产能|产量|供给", re.I),
    re.compile(r"\b(?:HBM\w*|DRAM|NAND|DDR\w*|SSD\w*)\b|产品", re.I),
    re.compile(r"\b(?:demand|customer\w*|orders)\b|客户|需求|订单", re.I),
)


def filing_financials(body: bytes, base: str, report_date: date, *, annual: bool,
                      expected_cik: str | None = None) -> list[FinancialMetric]:
    root = ET.fromstring(body, parser=ET.XMLParser(target=NoDoctype()))
    contexts = {}
    seen = set()
    for context in root.iter(f"{_XBRL}context"):
        identifier = context.get("id")
        if not identifier or identifier in seen:
            contexts.pop(identifier, None)
            continue
        seen.add(identifier)
        if expected_cik:
            company = (context.findtext(f"{_XBRL}entity/{_XBRL}identifier") or "").strip()
            if not re.fullmatch(r"[0-9]{1,10}", company) or company.zfill(10) != expected_cik:
                continue
        if context.find(f".//{_XBRL}segment") is not None or context.find(f"{_XBRL}scenario") is not None:
            continue
        period = context.find(f"{_XBRL}period")
        if period is None:
            continue
        try:
            start = period.findtext(f"{_XBRL}startDate")
            end = period.findtext(f"{_XBRL}endDate") or period.findtext(f"{_XBRL}instant")
            if end:
                contexts[identifier] = (date.fromisoformat(start) if start else None, date.fromisoformat(end))
        except ValueError:
            continue
    usd = {unit.get("id") for unit in root.iter(f"{_XBRL}unit") if unit.get("id")
           and len(unit) == 1 and unit.findtext(f"{_XBRL}measure") == "iso4217:USD"}
    facts = {field: {} for field in _USD_FIELDS}
    conflicts = set()
    for table_index, table in enumerate(root.iter("{http://www.w3.org/1999/xhtml}table")):
        for node in table.iter(f"{_IX}nonFraction"):
            field = node.get("name", "")
            if not field.startswith("us-gaap:"):
                continue
            field = field.removeprefix("us-gaap:")
            period = contexts.get(node.get("contextRef"))
            scale = node.get("scale", "0")
            if (field not in facts or period is None or node.get("unitRef") not in usd
                    or node.get("sign") not in (None, "-") or (field, period) in conflicts
                    or scale not in ("0", "3", "6", "9") or node.get("format") not in (None, "ixt:num-dot-decimal")):
                continue
            text = "".join(node.itertext()).strip()
            if not _XML_NUMBER.fullmatch(text) or len(text) > 32:
                continue
            value = Decimal(text.replace(",", "")).scaleb(int(scale))
            if node.get("sign") == "-":
                value = -value
            if prior := facts[field].get(period):
                if prior[0] != value:
                    conflicts.add((field, period))
                    del facts[field][period]
                else:
                    prior[2].add(table_index)
            else:
                facts[field][period] = (value, node.get("id"), {table_index})

    def periods(field: str):
        rows = facts[field]
        if field == _INVENTORY:
            current = (None, report_date)
            tables = rows[current][2] if current in rows else set()
            previous = max((period for period, fact in rows.items() if fact[2] & tables and period[0] is None
                            and 0 < (report_date - period[1]).days <= 380), key=lambda period: period[1], default=None)
            return current, previous
        bounds = [(350, 380)] if annual else [(75, 105)]
        if not annual and field in (_CAPEX, _OPERATING_CASH):
            bounds.extend([(165, 200), (255, 290)])
        starts = [start for start, end in rows if end == report_date and start is not None
                  and any(low <= (end - start).days <= high for low, high in bounds)]
        if not starts:
            return None, None
        start = min(starts)
        duration = (report_date - start).days
        tables = rows[(start, report_date)][2]
        previous = [period for period, fact in rows.items() if period[0] is not None and fact[2] & tables
                    and period[1] < start and 350 <= (report_date - period[1]).days <= 380
                    and abs((period[1] - period[0]).days - duration) <= 7]
        return (start, report_date), previous[0] if len(previous) == 1 else None

    financials = []
    for field, label in _USD_FIELDS.items():
        current, previous = periods(_REVENUE if field == _GROSS else field)
        if current not in facts[field]:
            continue
        value, anchor, _ = facts[field][current]
        prior = facts[field].get(previous)
        if prior and not prior[2] & facts[field][current][2]:
            prior = None
        previous_value = prior[0] if prior else None
        if field == _GROSS:
            revenue = facts[_REVENUE][current][0]
            if revenue <= 0:
                continue
            value = value / revenue * 100
            prior_revenue = facts[_REVENUE].get(previous)
            previous_value = previous_value / prior_revenue[0] * 100 if prior and prior_revenue and prior_revenue[0] > 0 else None
        financials.append(FinancialMetric(label=label, value=value, unit="%" if field == _GROSS else "USD",
                                          start=current[0], end=current[1], previousValue=previous_value,
                                          previousStart=previous[0] if previous_value is not None else None,
                                          previousEnd=previous[1] if previous_value is not None else None,
                                          url=f"{base}#{quote(anchor, safe='')}" if anchor else base))
    return financials


class MaterialHTML(HTMLParser):
    def __init__(self, html: str, *, body_class: str | None = None):
        super().__init__()
        self.body_class = body_class
        self.divs = 0
        self.hidden = None
        self.parts: list[str] = []
        self.tables: list[list[tuple[list[str], list[str]]]] = []
        self.row: tuple[list[str], list[str]] | None = None
        self.cell: list[str] | None = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        tag = tag.rsplit(":", 1)[-1]
        if self.hidden:
            return
        if tag in ("script", "style", "template"):
            self.hidden = tag
            return
        if self.body_class and tag == "div" and (self.divs or self.body_class in (dict(attrs).get("class") or "").split()):
            self.divs += 1
        if self.body_class and not self.divs:
            return
        if tag in ("p", "div", "li", "br", "tr", "h2", "h3"):
            self.parts.append("\n")
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = ([], [])
        elif self.row is not None:
            if tag in ("td", "th"):
                self.cell = []
            elif tag == "a" and (href := dict(attrs).get("href")):
                self.row[1].append(href)

    def handle_endtag(self, tag):
        tag = tag.rsplit(":", 1)[-1]
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
            return
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            if text := " ".join("".join(self.cell).split()):
                self.row[0].append(text)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.tables[-1].append(self.row)
            self.row = None
        if tag in ("p", "div", "li", "tr", "h2", "h3"):
            self.parts.append("\n")
        if self.body_class and tag == "div" and self.divs:
            self.divs -= 1

    def handle_data(self, data):
        if self.hidden or (self.body_class and not self.divs):
            return
        self.parts.append(data)
        if self.cell is not None:
            self.cell.append(data)

    def lines(self) -> list[str]:
        return [text for line in "".join(self.parts).splitlines()
                if (text := " ".join("".join(char for char in line if char.isprintable() or char.isspace()).split()))]


def memory_excerpts(lines: list[str]) -> list[MaterialExcerpt]:
    excerpts = {}
    for pattern, label in zip(_MEMORY_TOPICS, ("产能与供给", "产品", "客户与需求")):
        if text := next((line for line in lines if len(line) >= 45 and pattern.search(line)), None):
            excerpts[text] = f"{excerpts[text]}、{label}" if text in excerpts else label
    return [MaterialExcerpt(label=label, text=text[:440]) for text, label in excerpts.items()]


def earnings_exhibit(body: bytes, directory: str) -> str | None:
    index = MaterialHTML(body.decode("utf-8", errors="replace"))
    pathname = urlsplit(directory).path + "/"
    for table in index.tables:
        for cells, links in table:
            if "EX-99.1" not in cells:
                continue
            for link in links:
                filename = link.removeprefix(pathname)
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,195}\.html?", filename):
                    return f"{directory}/{filename}"
    return None


_GUIDANCE_LABELS = {"revenue": "营业收入", "gross margin": "毛利率", "operating expenses": "营业费用",
                    "diluted earnings per share": "摊薄每股收益"}
_QUARTER = re.compile(r"FQ[1-4]-[0-9]{2,4}", re.I)
_AMOUNT = r"\$?\s*(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,19})(?:\.[0-9]{1,9})?\s*(?:billion|million|%)?"
_RANGE = re.compile(rf"\s*({_AMOUNT})\s*(?:±|\+/-)\s*({_AMOUNT})\s*", re.I)
_POINT = re.compile(rf"\s*approximately\s+({_AMOUNT})\s*", re.I)


def _guidance_amount(text: str) -> tuple[Decimal, str]:
    parts = text.replace("$", "").replace(",", "").replace("%", " %").split()
    unit = parts[1].lower() if len(parts) == 2 else ""
    return Decimal(parts[0]).scaleb({"million": 6, "billion": 9}.get(unit, 0)), "%" if unit == "%" else "USD"


def earnings_outlook(body: bytes, url: str) -> tuple[EarningsOutlook | None, list[MaterialExcerpt]]:
    document = MaterialHTML(body.decode("utf-8", errors="replace"))
    comparison = None
    outlook = None
    for table in document.tables:
        for index, (row, _) in enumerate(table):
            if len(row) < 3 or not _QUARTER.fullmatch(row[0]):
                continue
            if _QUARTER.fullmatch(row[1]):
                comparison = comparison or row[0]
            if "GAAP" not in row[1] or "Non-GAAP" not in row[2] or "Outlook" not in row[1]:
                continue
            ranges = []
            for cells, _ in table[index + 1:]:
                if len(cells) < 3 or (label := _GUIDANCE_LABELS.get(cells[0].lower())) is None:
                    continue
                for basis, text in zip(("GAAP", "Non-GAAP"), cells[1:]):
                    interval = _RANGE.fullmatch(text)
                    point = _POINT.fullmatch(text)
                    if not (match := interval or point):
                        continue
                    value, unit = _guidance_amount(match[1])
                    tolerance, tolerance_unit = _guidance_amount(interval[2]) if interval else (Decimal(0), unit)
                    if unit == tolerance_unit:
                        ranges.append(GuidanceRange(label=label, basis=basis, low=value - tolerance, high=value + tolerance,
                                                    unit="USD/股" if label == "摊薄每股收益" else unit, approximate=point is not None))
            if ranges:
                outlook = EarningsOutlook(period=row[0], comparisonPeriod=comparison, url=url, ranges=ranges)
            break
        if outlook:
            break
    context = [line for line in document.lines() if len(line) >= 60 and re.search(r"outlook|guidance", line, re.I)
               and re.search(r"demand|supply|driven|pricing|due to|favorable mix|cost|customer", line, re.I)
               and not re.search(r"forward-looking|reconcil|risk factors", line, re.I)]
    excerpts = [MaterialExcerpt(label="管理层对展望的说明", text=text[:650], url=url) for text in dict.fromkeys(context[:2])]
    return outlook, excerpts


def remarks_pdf_url(body: bytes, quarter: str) -> str | None:
    match = _QUARTER.fullmatch(quarter)
    if match is None:
        return None
    number, year = quarter[2:].split("-")
    year = int(year) + (2000 if len(year) == 2 else 0)
    _, marker, data = body.decode("utf-8", errors="replace").partition("documentCategoryData:")
    if not marker:
        return None
    groups, _ = json.JSONDecoder().raw_decode(data.lstrip())
    if not isinstance(groups, list):
        return None
    allowed = re.compile(rf"//s25\.q4cdn\.com/621799436/files/doc_financials/{year}/q{number}/"
                         r"[A-Za-z0-9_.-]*prepared[-_ ]remarks[A-Za-z0-9_.-]*\.pdf", re.I)
    for group in groups:
        if not isinstance(group, dict) or group.get("category") != "Prepared remarks" or not isinstance(group.get("data"), list):
            continue
        for period in group["data"]:
            if not isinstance(period, dict) or period.get("year") != year or not isinstance(period.get("documents"), list):
                continue
            for document in period["documents"]:
                if not isinstance(document, dict) or document.get("text") != f"Q{number}" or not isinstance(document.get("link"), str):
                    continue
                link = document["link"].removeprefix("https:")
                if allowed.fullmatch(link):
                    return f"https:{link}"
    return None


_OUTLOOK_HEADING = re.compile(r"^ *(?:(?:financial|business|non-GAAP) )?(?:outlook|guidance) *$", re.I | re.M)
_DRIVERS = re.compile(r"\b(?:contribut\w* to|due to|driven by|reflects?|primarily (?:from|support)|impact|offset|as a result)\b", re.I)
_FORECAST_METRIC = re.compile(r"\b(?:gross margin|revenue|price|cost|operating expense|capital spend|capital exp|capex|eps)", re.I)
_CAPEX_REVISION = re.compile(r"\b(?:capex|capital spending)\b.*\b(?:prior estimate|prior outlook|previous guidance)\b", re.I)


def prepared_remarks(body: bytes, url: str) -> list[MaterialExcerpt]:
    try:
        document = PdfReader(BytesIO(body))
        if document.is_encrypted:
            return []
        reasons, spending = {}, {}
        for number, page in enumerate(islice(document.pages, 20), 1):
            text = page.extract_text(extraction_mode="layout")
            anchor = f"{url}#page={number}"
            for block in re.split(r"\n[ \t]*\n", text):
                paragraph = " ".join(block.split())
                if _CAPEX_REVISION.search(paragraph) and _DRIVERS.search(paragraph):
                    spending.setdefault(paragraph[:550], anchor)
            heading = _OUTLOOK_HEADING.search(text)
            if heading:
                outlook = re.split(r"^ *Closing *$", text[heading.end():], maxsplit=1, flags=re.I | re.M)[0]
                for block in re.split(r"\n[ \t]*\n", outlook):
                    paragraph = " ".join(block.split())
                    if _FORECAST_METRIC.search(paragraph) and _DRIVERS.search(paragraph):
                        reasons.setdefault(paragraph[:550], anchor)
        return ([MaterialExcerpt(label="管理层指引变动原因", text=text, url=anchor) for text, anchor in islice(reasons.items(), 2)]
                + [MaterialExcerpt(label="资本开支指引调整", text=text, url=anchor) for text, anchor in islice(spending.items(), 1)])
    except (PdfReadError, NotImplementedError) as error:
        raise ValueError("Unreadable management remarks") from error
