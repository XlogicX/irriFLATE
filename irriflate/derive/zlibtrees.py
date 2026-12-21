"""zlib's Huffman tree construction and code-length run encoding, ported.

When irriflate derives a dynamic block's header, it derives the header zlib
would send for the same tokens: the same code lengths (same heap, same
tie-breaking, same fix-up when a code would pass the length limit), the same
run-length ops, the same code-length code. That makes "derived" mean something
you can check against a real encoder, and the tests do.

Ported from zlib 1.3.1 trees.c: build_tree, gen_bitlen, scan_tree, send_tree,
build_bl_tree. Variable names follow zlib's so the two can be read side by side.
"""
from __future__ import annotations

from ..core.tables import CODE_LENGTH_ORDER

L_CODES = 286           # literal/length codes zlib builds a tree over
D_CODES = 30
BL_CODES = 19
REP_3_6, REPZ_3_10, REPZ_11_138 = 16, 17, 18


def build_lengths(freq: list[int], max_length: int) -> tuple[list[int], int]:
    """Code lengths for symbol frequencies, exactly as zlib's build_tree.

    Returns (lengths, max_code). max_code is the largest symbol with a code,
    after zlib's rule that a tree always has at least two codes: if fewer than
    two symbols occur, symbols 0 and 1 (or 0) are given frequency 1.
    """
    elems = len(freq)
    size = 2 * elems + 1
    f = list(freq) + [0] * (size - elems)
    dad = [0] * size
    length = [0] * size
    depth = [0] * size
    heap_size = 2 * elems + 1       # zlib: HEAP_SIZE (2*L_CODES+1), per-tree is fine
    heap = [0] * (heap_size + 1)
    heap_len = 0
    heap_max = heap_size
    max_code = -1

    for n in range(elems):
        if f[n]:
            heap_len += 1
            heap[heap_len] = max_code = n
            depth[n] = 0
        else:
            length[n] = 0

    # The pkzip format needs at least one distance code, and at least one bit
    # sent even for a single code: so force at least two codes.
    while heap_len < 2:
        if max_code < 2:
            max_code += 1
            node = max_code
        else:
            node = 0
        heap_len += 1
        heap[heap_len] = node
        f[node] = 1
        depth[node] = 0

    def smaller(n: int, m: int) -> bool:
        return f[n] < f[m] or (f[n] == f[m] and depth[n] <= depth[m])

    def pqdownheap(k: int) -> None:
        v = heap[k]
        j = k << 1
        while j <= heap_len:
            if j < heap_len and smaller(heap[j + 1], heap[j]):
                j += 1
            if smaller(v, heap[j]):
                break
            heap[k] = heap[j]
            k = j
            j <<= 1
        heap[k] = v

    for n in range(heap_len // 2, 0, -1):
        pqdownheap(n)

    node = elems
    while True:
        n = heap[1]                              # pqremove
        heap[1] = heap[heap_len]
        heap_len -= 1
        pqdownheap(1)
        m = heap[1]
        heap_max -= 1
        heap[heap_max] = n
        heap_max -= 1
        heap[heap_max] = m
        f[node] = f[n] + f[m]
        depth[node] = max(depth[n], depth[m]) + 1
        dad[n] = dad[m] = node
        heap[1] = node
        node += 1
        pqdownheap(1)
        if heap_len < 2:
            break
    heap_max -= 1
    heap[heap_max] = heap[1]

    # gen_bitlen
    bl_count = [0] * (max_length + 1)
    length[heap[heap_max]] = 0                   # root
    overflow = 0
    for h in range(heap_max + 1, heap_size):
        n = heap[h]
        bits = length[dad[n]] + 1
        if bits > max_length:
            bits = max_length
            overflow += 1
        length[n] = bits
        if n > max_code:
            continue                             # not a leaf
        bl_count[bits] += 1
    if overflow:
        while True:
            bits = max_length - 1
            while bl_count[bits] == 0:
                bits -= 1
            bl_count[bits] -= 1                  # move one leaf down the tree
            bl_count[bits + 1] += 2              # move one overflow item as its brother
            bl_count[max_length] -= 1
            overflow -= 2
            if overflow <= 0:
                break
        h = heap_size
        for bits in range(max_length, 0, -1):
            n = bl_count[bits]
            while n:
                h -= 1
                m = heap[h]
                if m > max_code:
                    continue
                length[m] = bits
                n -= 1

    return [length[i] if i <= max_code else 0 for i in range(elems)], max_code


def length_ops(lengths: list[int], max_code: int, prevlen: int = -1) -> list[tuple[str, int]]:
    """The ops zlib's send_tree writes for one tree's lengths 0..max_code.

    Ops are ('lens', length), ('repeat', count), ('zeros', count). `prevlen`
    is what came just before (-1: nothing, a tree's start): set, it encodes a
    stretch in the middle of a tree, after an anchored op, the way send_tree
    would have carried on.
    """
    ops: list[tuple[str, int]] = []
    nextlen = lengths[0] if max_code >= 0 else 0
    count = 0
    # send_tree's state after writing prevlen. With prevlen -1 (a tree's
    # start) this is its initial (138, 3) or (7, 4); carried on from a length
    # equal to the next one, a run may only repeat it 3..6 times.
    if nextlen == 0:
        max_count, min_count = 138, 3
    elif prevlen == nextlen:
        max_count, min_count = 6, 3
    else:
        max_count, min_count = 7, 4
    padded = list(lengths[:max_code + 1]) + [0xFFFF]
    for n in range(max_code + 1):
        curlen, nextlen = nextlen, padded[n + 1]
        count += 1
        if count < max_count and curlen == nextlen:
            continue
        if count < min_count:
            ops.extend(("lens", curlen) for _ in range(count))
        elif curlen != 0:
            if curlen != prevlen:
                ops.append(("lens", curlen))
                count -= 1
            ops.append(("repeat", count))
        else:
            ops.append(("zeros", count))     # 17 for 3..10, 18 for 11..138
        count = 0
        prevlen = curlen
        if nextlen == 0:
            max_count, min_count = 138, 3
        elif curlen == nextlen:
            max_count, min_count = 6, 3
        else:
            max_count, min_count = 7, 4
    return ops


def op_symbol(op: tuple[str, int]) -> int:
    kind, n = op
    if kind == "lens":
        return n
    if kind == "repeat":
        return REP_3_6
    return REPZ_3_10 if n <= 10 else REPZ_11_138


def clc_lengths(ops: list[tuple[str, int]]) -> tuple[list[int], int]:
    """zlib's build_bl_tree: code-length code lengths and HCLEN."""
    freq = [0] * BL_CODES
    for op in ops:
        freq[op_symbol(op)] += 1
    lengths, _ = build_lengths(freq, 7)
    max_blindex = BL_CODES - 1
    while max_blindex >= 3 and lengths[CODE_LENGTH_ORDER[max_blindex]] == 0:
        max_blindex -= 1
    return lengths, max_blindex + 1
