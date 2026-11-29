"""Command-line interface for Checkout Capsule."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from zipfile import BadZipFile

from . import __version__, archive
from .git import CapsuleError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="checkout-capsule",
        description="Carry a Git commit, its pinned submodules, and its LFS files in one verifiable offline capsule.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("pack", help="capture and test-restore a locally available commit")
    pack.add_argument("source", type=Path, help="root of the source Git repository")
    pack.add_argument("capsule", type=Path, help="new capsule file")
    pack.add_argument("--ref", default="HEAD", help="commit, tag, or ref to capture (default: HEAD)")
    inspect = commands.add_parser("inspect", help="list capsule contents from its manifest")
    inspect.add_argument("capsule", type=Path)
    verify = commands.add_parser("verify", help="perform an offline restore into disposable scratch space")
    verify.add_argument("capsule", type=Path)
    unpack = commands.add_parser("unpack", help="restore offline into a new directory")
    unpack.add_argument("capsule", type=Path)
    unpack.add_argument("destination", type=Path)
    for command in (pack, inspect, verify, unpack):
        command.add_argument("--json", action="store_true", help="print a machine-readable result")
    for command in (verify, unpack):
        command.add_argument("--expect-commit", help="require this independently known full root commit ID")

    args = parser.parse_args(argv)
    capsule = args.capsule.absolute()
    try:
        match args.command:
            case "pack":
                inventory = archive.pack(args.source.resolve(), args.ref, capsule)
                summary = f"Packed and test-restored {capsule}"
            case "inspect":
                inventory = archive.inspect(capsule)
                summary = f"Recorded contents of {capsule}"
            case "verify":
                inventory = archive.verify(capsule, args.expect_commit)
                summary = f"Verified by offline checkout of {capsule}"
            case "unpack":
                destination = args.destination.absolute()
                inventory = archive.unpack(capsule, destination, args.expect_commit)
                summary = f"Restored {destination}"
    except (CapsuleError, OSError, BadZipFile) as error:
        print(f"checkout-capsule: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("checkout-capsule: interrupted", file=sys.stderr)
        return 130

    if args.json:
        result = inventory.to_dict()
        result["verified"] = args.command != "inspect"
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(summary)
        repository_count = len(inventory.repositories)
        asset_count = len(inventory.assets)
        repository_label = "repository" if repository_count == 1 else "repositories"
        asset_label = "object" if asset_count == 1 else "objects"
        print(f"  {repository_count} {repository_label} | {asset_count} unique LFS {asset_label}")
        for path, repo in zip(inventory.locations(), inventory.repositories):
            lfs = f" | {len(repo.lfs)} LFS" if repo.lfs else ""
            print(f"  {repo.commit[:12]}  {path}{lfs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
