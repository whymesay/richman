"""Create a public data panel, freeze on development data only, or audit the later sample."""

import argparse
from pathlib import Path

from .evaluate import evaluate, freeze
from .panel import build
from .publish import publish


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    for name, args in (("build", ["root"]), ("freeze", ["development"]), ("evaluate", ["panel", "frozen"]),
                       ("publish", ["panel", "frozen", "result"])):
        command = commands.add_parser(name)
        for arg in args:
            command.add_argument(arg, type=Path)
        command.add_argument("output", type=Path, help="A new directory, never an existing one")
    args = cli.parse_args()
    if args.output.exists():
        cli.error("Choose a new output directory")
    if args.action == "build":
        build(args.root, args.output)
    elif args.action == "freeze":
        freeze(args.development, args.output)
    elif args.action == "evaluate":
        evaluate(args.panel, args.frozen, args.output)
    else:
        publish(args.panel, args.frozen, args.result, args.output)


if __name__ == "__main__":
    main()
