import hashlib

import pytest

from s2_common.merkle import inclusion_proof, leaf_hash, node_hash, root, verify_inclusion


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
