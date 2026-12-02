import hashlib

import pytest

from s2_common.merkle import (
    consistency_proof,
    inclusion_proof,
    leaf_hash,
    node_hash,
    root,
    verify_consistency,
    verify_inclusion,
)


def mth(leaves: list[bytes]) -> bytes:
    """RFC 6962's recursive definition, for comparison."""
    if len(leaves) == 1:
        return leaves[0]
    k = 1
    while k * 2 < len(leaves):
        k *= 2
    return node_hash(mth(leaves[:k]), mth(leaves[k:]))


def leaves(n: int) -> list[bytes]:
    return [leaf_hash(hashlib.sha256(str(i).encode()).digest()) for i in range(n)]


def test_root_is_the_rfc_tree_head() -> None:
    assert root([]) == hashlib.sha256(b"").digest()
    for n in range(1, 70):
        assert root(leaves(n)) == mth(leaves(n)), n


def test_leaf_and_node_hashes_are_domain_separated() -> None:
    x = b"\x11" * 32
    assert leaf_hash(x) == hashlib.sha256(b"\x00" + x).digest()
    assert node_hash(x, x) == hashlib.sha256(b"\x01" + x + x).digest()
    assert leaf_hash(x + x) != node_hash(x, x)


def test_every_leaf_proves_in_every_tree_size() -> None:
    for n in range(1, 40):
        ls = leaves(n)
        head = root(ls)
        for i in range(n):
            path = inclusion_proof(i, ls)
            assert len(path) <= n.bit_length()
            assert verify_inclusion(i, n, ls[i], path, head), (n, i)


def test_a_proof_proves_nothing_else() -> None:
    ls = leaves(13)
    head = root(ls)
    path = inclusion_proof(5, ls)
    assert not verify_inclusion(6, 13, ls[5], path, head)  # another position
    assert not verify_inclusion(5, 13, ls[6], path, head)  # another leaf
    # The size is bound by the root (an anchor publishes both), not by the path: leaf 5
    # has the same path shape in trees of 13 and 14, so the size alone is not checked here.
    assert not verify_inclusion(5, 13, ls[5], path[:-1], head)  # a short path
    assert not verify_inclusion(5, 13, ls[5], [*path, path[0]], head)  # a long one
    assert not verify_inclusion(5, 13, ls[5], path, root(leaves(12)))  # another tree
    with pytest.raises(ValueError):
        inclusion_proof(13, ls)


def test_every_prefix_is_consistent_with_every_larger_tree() -> None:
    for n in range(1, 40):
        ls = leaves(n)
        for m in range(1, n + 1):
            path = consistency_proof(m, ls)
            assert len(path) <= 2 * n.bit_length()
            assert verify_consistency(m, n, root(ls[:m]), root(ls), path), (m, n)


def test_a_consistency_proof_proves_nothing_else() -> None:
    ls = leaves(21)
    old, new = root(ls[:6]), root(ls)
    path = consistency_proof(6, ls)
    assert verify_consistency(6, 21, old, new, path)
    assert not verify_consistency(5, 21, old, new, path)  # another first size
    assert not verify_consistency(6, 21, root(ls[:5]), new, path)  # another first tree
    assert not verify_consistency(6, 21, old, root(leaves(20)), path)  # another second tree
    assert not verify_consistency(6, 21, old, new, path[:-1])  # a short proof
    assert not verify_consistency(6, 21, old, new, [*path, path[0]])  # a long one
    assert not verify_consistency(7, 6, old, new, path)  # shrinking is never consistent
    assert verify_consistency(6, 6, old, old, [])
    assert not verify_consistency(6, 6, old, new, [])


def test_a_rewritten_prefix_is_not_consistent() -> None:
    """The anchored history: entry 3 changed after a tree of 8 was anchored."""
    ls = leaves(30)
    anchored = root(ls[:8])
    rewritten = [*ls[:3], leaf_hash(b"rewritten"), *ls[4:]]
    for m in (8,):
        path = consistency_proof(m, rewritten)
        assert not verify_consistency(m, 30, anchored, root(rewritten), path)
    with pytest.raises(ValueError):
        consistency_proof(0, ls)
    with pytest.raises(ValueError):
        consistency_proof(31, ls)
