"""Text fields shared between the local ledger and position CSV formats."""

import re


def unescape_text(value: str) -> str:
    """Reverse a single spreadsheet-safe prefix emitted by downloadCsv.ts."""
    if re.match(r"^'[\s\ufeff\u200b]*['=+\-@＝＋－＠]", value):
        return value[1:]
    return value
