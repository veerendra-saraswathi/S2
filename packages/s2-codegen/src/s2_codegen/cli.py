"""s2-codegen: write a typed client from ontology packs, or check one is up to date.

    s2-codegen python     --pack ontologies/core-fleet/pack.yaml -o client.py
    s2-codegen typescript --pack ontologies/core-fleet/pack.yaml -o client.ts
    s2-codegen python     --pack ... -o client.py --check     # exit 1 if client.py is stale

Give packs in dependency order: a pack's `requires` must come before it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import python, typescript
from .model import PackError, load

GENERATORS = {"python": python.generate, "typescript": typescript.generate}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="s2-codegen", description=__doc__.split("\n")[0])
    parser.add_argument("language", choices=sorted(GENERATORS))
    parser.add_argument(
        "--pack", action="append", required=True, help="a pack file; repeat, in dependency order"
    )
    parser.add_argument("-o", "--out", required=True, help="the file to write")
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if the file differs")
    args = parser.parse_args(argv)

    try:
        code = GENERATORS[args.language](load(args.pack))
    except (PackError, OSError) as e:
        print(f"s2-codegen: {e}", file=sys.stderr)
        return 2

    out = Path(args.out)
    if args.check:
        current = out.read_text() if out.exists() else None
        if current != code:
            packs = " ".join(f"--pack {p}" for p in args.pack)
            print(
                f"s2-codegen: {out} is not what the packs generate. Regenerate it:\n"
                f"  s2-codegen {args.language} {packs} -o {out}",
                file=sys.stderr,
            )
            return 1
        print(f"{out}: up to date")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(code)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
