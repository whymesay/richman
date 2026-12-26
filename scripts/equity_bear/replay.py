"""Recreate the signed-off historical ledgers from extracted input bundles in a new directory.

Run from the project root, or from the code in the review package. No downloads or database I/O.
"""

import argparse
import json
import shutil
from pathlib import Path

from scripts.equity_oos.panel import digest


def inputs(root: Path, name: str):
    manifest = root / name
    found = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        signature, rel = line.split("  ", 1)
        file = root / rel
        if (file in found or not file.resolve().is_relative_to(root.resolve()) or not file.is_file()
                or digest(file) != signature):
            raise ValueError("changed_input "+rel)
        found.add(file)
    if not found:
        raise ValueError("empty_input_digest")
    print("Checked", len(found), "source files", flush=True)


def compare(left: Path, right: Path):
    def index(path):
        if not path.is_dir():
            raise ValueError("missing_archive_directory "+path.name)
        return {f.relative_to(path).as_posix(): digest(f) for f in path.rglob("*") if f.is_file()}

    a, b = index(left), index(right)
    if a != b or not a:
        changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        raise ValueError(f"output_mismatch {right.name} {changed!r}")
    print("Reproduced", right.name, len(a), "files", flush=True)


def check_audit(data: dict, output: Path, archive: Path):
    with output.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    if digest(output) != digest(archive):
        raise ValueError("independent_audit_differs")


def primary(root: Path, reference: Path, out: Path, development: bool):
    from .audit import audit
    from .diagnosis import legacy
    from .panel import build
    from .population import roster
    from .prepare import prepare
    from .publish import publish
    from .settle import evaluate

    for name in ("large", "mid", "small", "si"):
        (out / name).symlink_to((root / name).resolve(), target_is_directory=True)
    large, mid, small, interest = out/"large", out/"mid", out/"small", out/"si"
    roster(large, mid, small, out/"roster")
    for file in ("identities.csv", "pool.json"):
        if digest(out/"roster"/file) != digest(small/file):
            raise ValueError("roster_mismatch")
    prepare(small, out/"prepared")
    if development:
        build(large, mid, small, interest, out/"pilot2", True)
        compare(out/"pilot2", reference/"pilot2")
        evaluate(large, small, interest, out/"pilot2", out/"dev-report", True)
        compare(out/"dev-report", reference/"dev-report")
    else:
        (out/"dev-report").mkdir()
        shutil.copyfile(reference/"dev-report/report.json", out/"dev-report/report.json")
    build(large, mid, out/"prepared", interest, out/"ledger", False)
    compare(out/"ledger", reference/"ledger")
    evaluate(large, out/"prepared", interest, out/"ledger", out/"results")
    compare(out/"results", reference/"results")
    check_audit(audit(out), out/"audit.json", reference/"audit.json")
    legacy(reference/"prior", out/"old-cases.json")
    if digest(out/"old-cases.json") != digest(reference/"old-cases.json"):
        raise ValueError("changed_prior_diagnostics")
    publish(out, out/"web")
    compare(out/"web", reference/"web")


def supplementary(root: Path, reference: Path, out: Path):
    from scripts.equity_external.audit import audit
    from scripts.equity_external.panel import panel, training
    from scripts.equity_external.publish import publish
    from scripts.equity_external.roster import build
    from scripts.equity_external.settle import evaluate
    from scripts.equity_external.snapshot import freeze

    x = out/"external"
    src = root/"external"
    ref = reference/"external"
    x.mkdir(mode=0o700)
    for name in ("sources", "interest", "facts", "market"):
        (x / name).symlink_to((src / name).resolve(), target_is_directory=True)
    large, small = out/"large", out/"small"
    build(large, out/"mid", small, x/"sources", x/"pool")
    compare(x/"pool", src/"pool")
    training(large, x, x/"train")
    compare(x/"train", ref/"train")
    panel(large, small, x, x/"train", x/"ledger")
    compare(x/"ledger", ref/"ledger")
    freeze(large, small, x, x/"train", x/"next")
    compare(x/"next", ref/"next")
    evaluate(large, small, x, x/"train", x/"ledger", x/"results")
    compare(x/"results", ref/"results")
    check_audit(audit(out), x/"audit.json", ref/"audit.json")
    publish(x, x/"web")
    compare(x/"web", ref/"web")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="Directory containing the extracted public inputs")
    parser.add_argument("archive", type=Path, help="Extracted research result bundle")
    parser.add_argument("output", type=Path, help="Non-existing folder for an independent replay")
    parser.add_argument("--primary-only", action="store_true", help="Run the main test with just breadth-public-inputs.zip")
    args = parser.parse_args()
    inputs(args.inputs, "input-sha256.txt")
    if not args.primary_only:
        inputs(args.inputs, "iwm-input-sha256.txt")
    args.output.mkdir(mode=0o700, exist_ok=False, parents=True)
    primary(args.inputs, args.archive, args.output, not args.primary_only)
    if not args.primary_only:
        supplementary(args.inputs, args.archive, args.output)
        from .agreement import build as agreement
        from .dispersion import project
        from .tables import export
        from .watchlist import build
        project(args.inputs, args.output, args.output/"diagnostics")
        compare(args.output/"diagnostics", args.archive/"diagnostics")
        build(args.inputs, args.output, args.output/"watchlist")
        agreement(args.output, args.output/"watchlist")
        compare(args.output/"watchlist", args.archive/"watchlist")
        export(args.output, args.output/"tables")
        compare(args.output/"tables", args.archive/"tables")
    print("All forecasts, settlements, verification reports and browser data reproduced.")
