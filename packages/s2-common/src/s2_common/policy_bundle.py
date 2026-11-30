"""The policies OPA serves, as one bundle named by its content.

    python -m s2_common.policy_bundle SOURCE_DIR BUNDLE_DIR

copies every `.rego` file under SOURCE_DIR (policies/) into BUNDLE_DIR and writes the
bundle's `.manifest` with `revision`: the SHA-256 of the modules' sources, sorted. OPA
serves BUNDLE_DIR with `-b` and reports that revision with every decision it is asked
for with `?provenance`, so S2 records which policies made each decision. The revision is
computed from the sources alone, not their paths (a module's package, not its file name,
places it), so anyone holding the modules can check it.

Only Rego is bundled: a data file would change decisions without changing the revision,
so one in SOURCE_DIR is refused. Anything OPA would not load (Markdown, .DS_Store) is skipped.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

# What OPA loads from a bundle besides Rego (data and compiled policy).
DATA_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".wasm"})


def revision(sources: Iterable[str]) -> str:
    """The revision of a set of modules: SHA-256 of their sources, sorted, as a compact JSON list."""
    listed = json.dumps(sorted(sources), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(listed.encode()).hexdigest()


def body(modules: Mapping[str, str]) -> bytes:
    """How a revision is kept and exported: its modules by path, and the revision they give."""
    doc = {"modules": dict(sorted(modules.items())), "revision": revision(modules.values())}
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def build(source: Path, target: Path) -> str:
    modules: dict[str, str] = {}
    for path in sorted(source.rglob("*")):
        if path.is_dir() or path.name == ".manifest":
            continue
        if path.suffix in DATA_SUFFIXES:
            raise SystemExit(f"{path}: data, which would change decisions without changing the revision")
        if path.suffix == ".rego":
            modules[str(path.relative_to(source))] = path.read_text()
    if not modules:
        raise SystemExit(f"no Rego under {source}")
    target.mkdir(parents=True, exist_ok=True)
    for child in target.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for name, raw in modules.items():
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(raw)
    rev = revision(modules.values())
    (target / ".manifest").write_text(json.dumps({"revision": rev}))
    return rev


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: python -m s2_common.policy_bundle SOURCE_DIR BUNDLE_DIR")
    rev = build(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"policy bundle revision {rev}")


if __name__ == "__main__":
    main()
