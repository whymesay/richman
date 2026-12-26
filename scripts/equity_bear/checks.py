"""Check local research snapshots against the corresponding source files and both input bundles."""

import argparse
from hashlib import file_digest
from pathlib import Path

ARCHIVE = (
    "analysis", "forecast", "gap", "inputs", "outcome", "plan", "prepare", "rep-code", "rep-forward-plan",
    "rep-next-code", "rep-plan", "rep-reading", "risk-note",
)
SUPPLEMENT = ("fitted", "forecast", "issuer-inputs", "next-positions", "next", "positions", "results", "source")


def lookup(lock: str, relative: str, archive: Path, sources: Path) -> Path:
    prefix = relative.split("/")[0]
    base = archive
    if lock.startswith("external/"):
        base = (sources if prefix in {"interest", "market", "facts", "pool", "sources"} else archive) / "external"
    elif lock in {"rep-plan", "rep-code"}:
        base = archive / "checks" / ("preserved" if lock == "rep-plan" else "preparse")
    elif prefix in {"si", "small", "large", "roster"}:
        base = sources
        if prefix == "roster":
            relative = "small/" + relative.split("/", 1)[1]
    path = base / relative
    if not path.resolve().is_relative_to(base.resolve()) or not path.is_file():
        raise ValueError("missing_input " + relative)
    return path


def verify(sources: Path, archive: Path):
    counts = {}
    for name in (*ARCHIVE, *("external/" + s for s in SUPPLEMENT)):
        lock = archive / "checks" / (name + ".lock")
        lines = lock.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError("empty_check " + name)
        seen = set()
        for item in lines:
            expected, relative = item.split("  ", 1)
            path = lookup(name, relative, archive, sources)
            with path.open("rb") as data:
                if path in seen or file_digest(data, "sha256").hexdigest() != expected:
                    raise ValueError("changed_or_repeated " + name + " " + relative)
            seen.add(path)
        counts[name] = len(seen)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    checked = verify(args.sources, args.archive)
    print("Verified", sum(checked.values()), "hashes in", len(checked), "records. No external timestamp.")
