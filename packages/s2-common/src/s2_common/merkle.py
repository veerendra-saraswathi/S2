"""A Merkle tree over the audit chain, as Certificate Transparency builds one (RFC 6962).

Standard library only. The leaves are the chain's entry hashes in `seq` order (leaf 0 is
seq 1). An anchor publishes the root of the first `n` leaves; an inclusion proof shows
that one entry hash is leaf `i` of that tree with about log2(n) hashes, so a single entry
can be checked against an anchor without the rest of the chain.

    leaf hash  = SHA-256(0x00 || entry_hash)
    node hash  = SHA-256(0x01 || left || right)
    MTH of n leaves splits at k, the largest power of two smaller than n.

A consistency proof shows that the tree of the first `m` leaves is a prefix of the tree of
the first `n`, again with about log2(n) hashes and without the leaves: the incremental proof
of Crosby and Wallach's history tree ("Efficient Data Structures for Tamper-Evident
Logging", USENIX Security 2009), of which this tree is one. Between two anchors it shows
that the later one only added entries to what the earlier one committed to.

Proof generation and verification follow RFC 9162, sections 2.1.3 (inclusion) and 2.1.4
(consistency). Copies kept elsewhere (an offline verifier) should be checked against this one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence


def leaf_hash(entry_hash: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + entry_hash).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split(n: int) -> int:
    """The largest power of two smaller than n (n >= 2)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def root(leaves: Sequence[bytes]) -> bytes:
    """The tree head of `leaves` (already leaf-hashed). The empty tree is SHA-256 of nothing."""
    if not leaves:
        return hashlib.sha256(b"").digest()
    level = list(leaves)
    # Bottom-up, pairing left to right and carrying an odd node up: the same tree as the
    # recursive definition, in linear time.
    while len(level) > 1:
        paired = [node_hash(level[i], level[i + 1]) for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            paired.append(level[-1])
        level = paired
    return level[0]


def inclusion_proof(index: int, leaves: Sequence[bytes]) -> list[bytes]:
    """The audit path for leaf `index` in the tree of `leaves`, leaf-most first."""
    n = len(leaves)
    if not 0 <= index < n:
        raise ValueError(f"leaf {index} is not in a tree of {n}")
    path: list[bytes] = []
    lo, hi = 0, n
    # Walk down from the root, collecting the sibling subtree's root at each split.
    while hi - lo > 1:
        k = _split(hi - lo)
        if index < lo + k:
            path.append(root(leaves[lo + k : hi]))
            hi = lo + k
        else:
            path.append(root(leaves[lo : lo + k]))
            lo = lo + k
    path.reverse()
    return path


def verify_inclusion(index: int, size: int, leaf: bytes, path: Sequence[bytes], expected_root: bytes) -> bool:
    """RFC 9162 2.1.3.2: whether `leaf` (leaf-hashed) is leaf `index` of the tree with `expected_root`."""
    if not 0 <= index < size:
        return False
    fn, sn = index, size - 1
    r = leaf
    for p in path:
        if sn == 0:
            return False
        if fn % 2 == 1 or fn == sn:
            r = node_hash(p, r)
            if fn % 2 == 0:
                while fn % 2 == 0 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == expected_root


def consistency_proof(m: int, leaves: Sequence[bytes]) -> list[bytes]:
    """RFC 9162 2.1.4.1: the proof that the tree of the first `m` leaves is a prefix of `leaves`.

    Empty when m equals the tree size (the two roots must then be equal).
    """
    n = len(leaves)
    if not 0 < m <= n:
        raise ValueError(f"no consistency proof from {m} leaves to a tree of {n}")

    def subproof(m: int, lo: int, hi: int, whole: bool) -> list[bytes]:
        # `whole`: the subtree [lo, lo+m) is one the verifier already holds the root of.
        if m == hi - lo:
            return [] if whole else [root(leaves[lo:hi])]
        k = _split(hi - lo)
        if m <= k:
            return [*subproof(m, lo, lo + k, whole), root(leaves[lo + k : hi])]
        return [*subproof(m - k, lo + k, hi, False), root(leaves[lo : lo + k])]

    return subproof(m, 0, n, True)


def verify_consistency(
    first: int, second: int, first_root: bytes, second_root: bytes, path: Sequence[bytes]
) -> bool:
    """RFC 9162 2.1.4.2: whether the tree of `first` leaves with `first_root` is a prefix of
    the tree of `second` leaves with `second_root`."""
    if not 0 < first <= second:
        return False
    if first == second:
        return not path and first_root == second_root
    if not path and first & (first - 1):
        return False
    proof = list(path)
    if first & (first - 1) == 0:  # a power of two: the first tree is a whole subtree
        proof.insert(0, first_root)
    fn, sn = first - 1, second - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = proof[0]
    for c in proof[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            fr = node_hash(c, fr)
            sr = node_hash(c, sr)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            sr = node_hash(sr, c)
        fn >>= 1
        sn >>= 1
    return sn == 0 and fr == first_root and sr == second_root
