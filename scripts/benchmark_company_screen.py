"""Compare local screening paths on the same public statements in a temporary archive."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from backend.company_financials import parse_facts, screen_filings
from backend.company_index import QualityIndex
from backend.company_quality import QualityRow, company_quality
from backend.research_store import ResearchStore

CUTOFF = datetime(2025, 5, 7, 15, tzinfo=UTC)
CIK = "0000320193"


def benchmark(path: Path, companies: int, repeats: int) -> dict:
    """Use copies for load only. They are not independent financial observations."""
    sample = parse_facts(path.read_bytes(), CIK, CUTOFF.date(), CUTOFF)
    if not company_quality("sample", sample, CUTOFF, False).rolling:
        raise ValueError("The supplied AAPL archive lacks the 2025 Q2 comparison")
    keys = {f"XNAS:TEST{i}": CIK for i in range(companies)}
    stamp = CUTOFF.isoformat()
    values = [row.model_dump_json() for row in sample]
    with TemporaryDirectory() as folder:
        store = ResearchStore(Path(folder) / "bench.sqlite")
        try:
            with store.connect() as db:
                db.executemany("INSERT INTO company_sync VALUES (?,?,?,?)", ((k, CIK, stamp, stamp) for k in keys))
                db.executemany("INSERT INTO company_filing VALUES (?,?,?,?,?)",
                               ((k, CIK, str(i), stamp, value) for i, value in enumerate(values) for k in keys))

            def complete():
                rows = screen_filings(store, store, keys, CUTOFF, False, history=True)
                return [QualityRow.from_company(company_quality(k, rows[k], CUTOFF, False)) for k in keys]

            expected = complete()

            def measure(read):
                start = perf_counter_ns()
                result = read()
                elapsed = (perf_counter_ns() - start) / 1e6
                if expected != result:
                    raise AssertionError("The screened metrics differ from a full archive read")
                return elapsed

            index = QualityIndex()

            def indexed():
                return index.read(store, store, keys, CUTOFF, False, {})

            cold = [measure(lambda: QualityIndex().read(store, store, keys, CUTOFF, False, {})) for _ in range(repeats)]
            indexed()
            unfiltered, cached, changed = [], [], []
            for i in range(repeats):
                unfiltered.append(measure(complete))
                cached.append(measure(indexed))
                with store.connect() as db:
                    db.execute("INSERT INTO company_filing VALUES (?,?,?,?,?)",
                               (next(iter(keys)), CIK, f"extra{i}", stamp, values[0]))
                changed.append(measure(indexed))
            return {
                "companies": len(keys), "initialRows": len(keys) * len(sample), "repeats": repeats,
                "medianMs": {key: round(median(series), 2) for key, series in (
                    ("full", unfiltered), ("newIndex", cold), ("unchanged", cached), ("oneUpdated", changed),
                )},
            }
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("facts", type=Path, help="Local SEC Company Facts, CIK0000320193.json")
    parser.add_argument("--companies", type=int, default=100)
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.companies <= 500 or not 1 <= args.repeats <= 100:
        parser.error("Choose 1–500 copies and 1–100 repetitions")
    print(json.dumps(benchmark(args.facts, args.companies, args.repeats), indent=2))
