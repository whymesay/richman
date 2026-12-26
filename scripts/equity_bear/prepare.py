"""Keep raw files intact, isolating five no-volume splits years before index entry."""

import argparse
import csv
import shutil
from pathlib import Path

from scripts.equity_oos.panel import digest, write_json

from .collect import companies

SPLITS = {"ASTH": "2015-04-27", "IVT": "2021-08-06", "PARR": "2014-01-29",
          "RILY": "2014-06-03", "TGTX": "2011-07-14"}


def trim(src: Path, dst: Path, start: str, split: str) -> dict:
    with src.open(encoding="utf-8-sig", newline="") as f:
        data = list(csv.DictReader(f))
    gaps = [(i, r["Date"][:10]) for i, r in enumerate(data)
            if float(r["Stock Splits"]) and not float(r["Volume"] or 0)]
    if len(gaps) != 1 or gaps[0][1] != split or split >= start:
        raise ValueError("unexpected_split_gap")
    kept = gaps[0][0] + 1
    warmup = sum(float(r["Volume"] or 0) > 0 and r["Date"][:10] < start for r in data[kept:])
    lines = src.read_bytes().splitlines(keepends=True)
    if warmup < 1188 or len(lines) != len(data)+1:
        raise ValueError("insufficient_presample_tape")
    with dst.open("xb") as output:
        output.writelines([lines[0], *lines[kept+1:]])
    return {"split": split, "membership": start, "warmup": warmup,
            "excludedPriorRows": kept, "rawSha": digest(src), "trimmedSha": digest(dst)}


def prepare(small: Path, output: Path):
    issuers = companies(small)
    output.mkdir(mode=0o700, exist_ok=False, parents=True)
    (output / "market").mkdir(mode=0o700)
    for filename in ("pool.json", "identities.csv", "market/IJR.csv", "market/IJR.meta"):
        shutil.copyfile(small / filename, output / filename)
    shutil.copytree(small / "facts", output / "facts")
    audit = {}
    for r in issuers:
        symbol = r["symbol"]
        path = Path("market") / (symbol+".csv")
        source = small / path
        if not source.exists():
            continue
        if symbol in SPLITS:
            audit[symbol] = trim(source, output / path, r["membership"][0][0], SPLITS[symbol])
        else:
            shutil.copyfile(source, output / path)
        meta = path.with_suffix(".meta")
        shutil.copyfile(small / meta, output / meta)
    if set(audit) != set(SPLITS):
        raise ValueError("missing_raw_split")
    write_json(output / "input-changes.json", audit)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("small", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    prepare(args.small, args.output)
