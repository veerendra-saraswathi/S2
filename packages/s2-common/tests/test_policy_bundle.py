import hashlib
import json
from pathlib import Path

import pytest

from s2_common.opa import bundle_revision
from s2_common.policy_bundle import body, build, revision


def test_the_revision_is_the_sources_not_their_names_or_order() -> None:
    a, b = "package a\nallow := true\n", "package b\nx := 1\n"
    expected = hashlib.sha256(json.dumps(sorted([a, b]), separators=(",", ":")).encode()).hexdigest()
    assert revision([a, b]) == revision([b, a]) == expected
    assert revision([a, b + " "]) != expected


def test_build_copies_rego_and_stamps_the_revision(tmp_path: Path) -> None:
    src, dst = tmp_path / "policies", tmp_path / "bundle"
    (src / "s2" / "actions").mkdir(parents=True)
    (src / "s2" / "actions" / "standard.rego").write_text("package s2.actions.standard\nallow := true\n")
    (src / "README.md").write_text("not policy")
    dst.mkdir()
    (dst / "stale.rego").write_text("package stale\n")

    rev = build(src, dst)
    assert rev == revision(["package s2.actions.standard\nallow := true\n"])
    assert json.loads((dst / ".manifest").read_text()) == {"revision": rev}
    assert sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file()) == [
        ".manifest",
        "s2/actions/standard.rego",
    ]


def test_a_data_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "data.json").write_text("{}")
    (tmp_path / "a.rego").write_text("package a\n")
    (tmp_path / ".DS_Store").write_bytes(b"\0")  # skipped, as OPA skips it
    with pytest.raises(SystemExit, match="data, which would change decisions"):
        build(tmp_path, tmp_path / "out")


def test_the_kept_body_names_its_revision() -> None:
    modules = {"b.rego": "package b\n", "a.rego": "package a\n"}
    doc = json.loads(body(modules))
    assert doc == {
        "modules": {"a.rego": "package a\n", "b.rego": "package b\n"},
        "revision": revision(modules.values()),
    }


def test_reads_the_revision_from_provenance() -> None:
    assert bundle_revision({"provenance": {"bundles": {"/bundle": {"revision": "r1"}}}}) == "r1"
    assert (
        bundle_revision({"provenance": {"bundles": {"b": {"revision": "2"}, "a": {"revision": "1"}}}})
        == "a=1;b=2"
    )
    assert bundle_revision({"provenance": {"bundles": {"/bundle": {"revision": ""}}}}) is None
    assert bundle_revision({"result": {}}) is None
