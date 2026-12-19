"""HTML table extraction shared by fixed-origin issuer releases."""

from html.parser import HTMLParser
import re


MONTHS = "January February March April May June July August September October November December".split()


class StatementTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.tables = []
        self.row = None
        self.cell = None
        self.skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True
        elif tag == "table":
            self.tables.append((len(self.text), [], []))
        elif tag == "tr" and self.tables:
            self.row = []
            if not self.tables[-1][1]:
                self.tables[-1][2].append(len(self.text))
            self.tables[-1][1].append(self.row)
        elif tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)
            if self.cell is not None:
                self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False
        elif tag in ("th", "td") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr":
            self.row = self.cell = None


def dollars(cell: str) -> int:
    cell = cell.replace(" ", "").removeprefix("$")
    negative = cell.startswith("(") and cell.endswith(")")
    if negative:
        cell = cell[1:-1].removeprefix("$")
    if not re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,9})", cell):
        raise ValueError("invalid_amount")
    return int(cell.replace(",", "")) * (-1000000 if negative else 1000000)
