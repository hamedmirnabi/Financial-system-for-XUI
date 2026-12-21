from __future__ import annotations

import struct
import zlib

# Pure-Python ISO/IEC 18004 QR Code (Byte mode, ECC Level L, Versions 1..10) + PNG encoder.
# Zero external dependencies so Docker containers never need rebuilding.

# Capacity in bytes for ECC Level L (versions 1..10): (total_codewords, ec_codewords_per_block, blocks_g1, data_cw_g1, blocks_g2, data_cw_g2)
_VERSION_SPECS: dict[int, tuple[int, int, int, int, int, int]] = {
    1: (26, 7, 1, 19, 0, 0),
    2: (44, 10, 1, 34, 0, 0),
    3: (70, 15, 1, 55, 0, 0),
    4: (100, 20, 1, 80, 0, 0),
    5: (134, 26, 1, 108, 0, 0),
    6: (172, 18, 2, 68, 0, 0),
    7: (196, 20, 2, 78, 0, 0),
    8: (242, 24, 2, 97, 0, 0),
    9: (292, 30, 2, 116, 0, 0),
    10: (346, 18, 2, 68, 2, 69),
}

_ALIGNMENT_CENTERS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

# GF(256) tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_encode(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    res = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = res[i]
        if factor != 0:
            for j in range(len(gen)):
                res[i + j] ^= _gf_mul(gen[j], factor)
    return res[len(data):]


def _choose_version(data_len: int) -> int:
    for v in range(1, 11):
        _, _, b1, d1, b2, d2 = _VERSION_SPECS[v]
        total_data_cw = b1 * d1 + b2 * d2
        # 4-bit mode + (8 or 16)-bit length + payload + 4-bit terminator
        len_bits = 8 if v <= 9 else 16
        needed_bits = 4 + len_bits + data_len * 8
        if needed_bits <= total_data_cw * 8:
            return v
    raise ValueError("QR payload too long (max ~270 bytes).")


def _build_codewords(payload: bytes, version: int) -> list[int]:
    _, ec_len, b1, d1, b2, d2 = _VERSION_SPECS[version]
    total_data_cw = b1 * d1 + b2 * d2

    bits: list[int] = []

    def push_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode
    push_bits(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        push_bits(b, 8)

    # Terminator (up to 4 zeros)
    rem = total_data_cw * 8 - len(bits)
    push_bits(0, min(4, rem))
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = []
    for i in range(0, len(bits), 8):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i + j]
        data_cw.append(byte)

    pad_bytes = [0xEC, 0x11]
    idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[idx % 2])
        idx += 1

    # Split into blocks and compute RS error correction
    blocks_data: list[list[int]] = []
    blocks_ec: list[list[int]] = []
    pos = 0
    for _ in range(b1):
        blk = data_cw[pos : pos + d1]
        pos += d1
        blocks_data.append(blk)
        blocks_ec.append(_rs_encode(blk, ec_len))
    for _ in range(b2):
        blk = data_cw[pos : pos + d2]
        pos += d2
        blocks_data.append(blk)
        blocks_ec.append(_rs_encode(blk, ec_len))

    # Interleave data then EC codewords
    out: list[int] = []
    max_d = max(len(b) for b in blocks_data)
    for i in range(max_d):
        for blk in blocks_data:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for ec in blocks_ec:
            out.append(ec[i])
    return out


def _format_bits(mask: int) -> int:
    # ECC Level L = 01
    data = (0b01 << 3) | (mask & 0b111)
    rem = data << 10
    gen = 0b10100110111
    for i in range(4, -1, -1):
        if (rem >> (i + 10)) & 1:
            rem ^= gen << i
    return ((data << 10) | rem) ^ 0b101010000010010


def _version_bits(version: int) -> int:
    rem = version << 12
    gen = 0b1111100100101
    for i in range(5, -1, -1):
        if (rem >> (i + 12)) & 1:
            rem ^= gen << i
    return (version << 12) | rem


def encode_qr_matrix(text: str) -> list[list[bool]]:
    payload = text.encode("utf-8")
    version = _choose_version(len(payload))
    size = version * 4 + 17
    codewords = _build_codewords(payload, version)

    modules: list[list[bool]] = [[False] * size for _ in range(size)]
    is_func: list[list[bool]] = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = val
            is_func[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                else:
                    dark = False
                set_func(r, c, dark)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for r0 in centers:
        for c0 in centers:
            if is_func[r0][c0]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_func(r0 + dr, c0 + dc, dark)

    # Reserve format info areas & dark module
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
        set_func(size - 1 - i, 8, False)
    set_func(size - 8, 8, True)

    # Version info (v >= 7)
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # Place data bits (zigzag upward/downward)
    bit_stream: list[bool] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append(bool((cw >> shift) & 1))

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for row in row_range:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    bit = bit_stream[bit_idx] if bit_idx < len(bit_stream) else False
                    bit_idx += 1
                    # Apply Mask 0: (row + col) % 2 == 0
                    if (row + c) % 2 == 0:
                        bit = not bit
                    modules[row][c] = bit
        upward = not upward
        col -= 2

    # Write format info for Mask 0
    fbits = _format_bits(0)
    for i in range(6):
        set_func(8, i, bool((fbits >> (14 - i)) & 1))
    set_func(8, 7, bool((fbits >> 8) & 1))
    set_func(8, 8, bool((fbits >> 7) & 1))
    set_func(7, 8, bool((fbits >> 6) & 1))
    for i in range(6):
        set_func(5 - i, 8, bool((fbits >> (5 - i)) & 1))

    for i in range(8):
        set_func(8, size - 1 - i, bool((fbits >> i) & 1))
    for i in range(7):
        set_func(size - 1 - i, 8, bool((fbits >> (14 - i)) & 1))
    set_func(size - 8, 8, True)

    return modules


def generate_qr_png_bytes(text: str, scale: int = 8, border: int = 4) -> bytes:
    """Render text as a crisp black-on-white PNG QR code using Python stdlib only."""
    matrix = encode_qr_matrix(text)
    n = len(matrix)
    img_size = (n + border * 2) * scale

    white_row = b"\x00" + (b"\xff" * img_size)
    raw_rows: list[bytes] = []

    for _ in range(border * scale):
        raw_rows.append(white_row)

    for row in matrix:
        line = bytearray(1 + img_size)
        line[0] = 0  # PNG filter type 0 (None)
        offset = 1 + border * scale
        for cell in row:
            val = 0 if cell else 255
            for _ in range(scale):
                line[offset] = val
                offset += 1
        # Right border
        for x in range(1, 1 + border * scale):
            line[x] = 255
        for x in range(offset, 1 + img_size):
            line[x] = 255
        row_bytes = bytes(line)
        for _ in range(scale):
            raw_rows.append(row_bytes)

    for _ in range(border * scale):
        raw_rows.append(white_row)

    raw_data = b"".join(raw_rows)
    compressed = zlib.compress(raw_data, level=6)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    # Color type 0 = 8-bit grayscale
    ihdr = struct.pack("!IIBBBBB", img_size, img_size, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", compressed)
        + _chunk(b"IEND", b"")
    )
