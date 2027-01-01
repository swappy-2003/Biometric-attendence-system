"""Minimal, standards-compliant pure-Python QR Code generator (ISO/IEC 18004).

Supports Byte mode, Versions 1..6, Error Correction Levels M (default) and L.
Zero external dependencies; renders crisp SVG (for HTML/print) and PDF vector paths.
"""

# GF(256) with primitive polynomial 0x11d (x^8 + x^4 + x^3 + x^2 + 1)
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_gen_poly(degree):
    poly = [1]
    for i in range(degree):
        new = [0] * (len(poly) + 1)
        root = _EXP[i]
        for j, coef in enumerate(poly):
            new[j] ^= coef
            new[j + 1] ^= _gf_mul(coef, root)
        poly = new
    return poly


def _rs_remainder(data, ec_len):
    gen = _rs_gen_poly(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data):]


# (ec_codewords_per_block, group1_blocks, group1_data_cw, group2_blocks, group2_data_cw)
_BLOCK_SPEC_M = {
    1: (10, 1, 16, 0, 0),
    2: (16, 1, 28, 0, 0),
    3: (26, 1, 44, 0, 0),
    4: (18, 2, 32, 0, 0),
    5: (24, 2, 43, 0, 0),
    6: (16, 4, 27, 0, 0),
}
_BLOCK_SPEC_L = {
    1: (7, 1, 19, 0, 0),
    2: (10, 1, 34, 0, 0),
    3: (15, 1, 55, 0, 0),
    4: (20, 1, 80, 0, 0),
    5: (26, 1, 108, 0, 0),
    6: (18, 2, 68, 0, 0),
}
# Format level indicator bits: M -> 00, L -> 01
_EC_LEVEL_BITS = {"M": 0b00, "L": 0b01}

_ALIGNMENT_CENTERS = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
}


def _total_data_cw(spec):
    _, g1, d1, g2, d2 = spec
    return g1 * d1 + g2 * d2


def _choose_version(byte_len):
    # Byte mode overhead: 4 (mode) + 8 (length) = 12 bits; terminator <= 4 bits; max 16 bits = 2 bytes.
    # Try EC-M first (better damage resilience on physical badges), fallback to EC-L.
    needed_cw = (4 + 8 + byte_len * 8 + 7) // 8
    for ec_level, table in (("M", _BLOCK_SPEC_M), ("L", _BLOCK_SPEC_L)):
        for ver in range(1, 7):
            if needed_cw <= _total_data_cw(table[ver]):
                return ver, ec_level, table[ver]
    raise ValueError(f"QR payload too long ({byte_len} bytes; max 134 bytes).")


def _encode_data_bits(payload_bytes, total_data_cw):
    bits = []

    def push(val, length):
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload_bytes), 8)  # Length (Versions 1..9 use 8 bits)
    for b in payload_bytes:
        push(b, 8)

    cap_bits = total_data_cw * 8
    term_len = min(4, cap_bits - len(bits))
    bits.extend([0] * term_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    cw = []
    for i in range(0, len(bits), 8):
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i + j]
        cw.append(byte)

    pad_idx = 0
    while len(cw) < total_data_cw:
        cw.append(0xEC if pad_idx % 2 == 0 else 0x11)
        pad_idx += 1
    return cw


def _interleave_blocks(data_cw, spec):
    ec_len, g1, d1, g2, d2 = spec
    data_blocks = []
    ec_blocks = []
    pos = 0
    for _ in range(g1):
        blk = data_cw[pos: pos + d1]
        pos += d1
        data_blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_len))
    for _ in range(g2):
        blk = data_cw[pos: pos + d2]
        pos += d2
        data_blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_len))

    out = []
    max_d = max(d1, d2)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for ec in ec_blocks:
            out.append(ec[i])
    return out


def _format_bits(ec_level, mask):
    data = (_EC_LEVEL_BITS[ec_level] << 3) | mask
    rem = data << 10
    gen = 0b10100110111
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= gen << shift
    return ((data << 10) | rem) ^ 0b101010000010010


def _mask_bit(mask, r, c):
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _make_base_grid(version):
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r, c, dark):
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    def draw_finder(tr, tc):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = tr + dr, tc + dc
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = (
                        dr in (0, 6) or dc in (0, 6)
                        or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                else:
                    dark = False
                set_func(r, c, dark)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for cr in centers:
        for cc in centers:
            if (cr <= 8 and cc <= 8) or (cr <= 8 and cc >= size - 9) or (cr >= size - 9 and cc <= 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_func(cr + dr, cc + dc, dark)

    # Timing patterns
    for i in range(8, size - 8):
        dark = (i % 2 == 0)
        set_func(6, i, dark)
        set_func(i, 6, dark)

    # Reserve format info strips
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
        set_func(size - 1 - i, 8, False)

    # Dark module (always dark at row 4*version + 9, col 8)
    set_func(size - 8, 8, True)
    return size, modules, is_func


def _place_codewords(size, modules, is_func, codewords):
    bit_stream = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)
    idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    if idx < len(bit_stream):
                        modules[r][c] = bool(bit_stream[idx])
                        idx += 1
        col -= 2
        upward = not upward


def _apply_format(size, modules, ec_level, mask):
    bits = _format_bits(ec_level, mask)

    def b(i):
        return bool((bits >> i) & 1)

    # Top-left copy (LSB at (8, size-1) / (8, 0) per ISO 18004)
    for i in range(6):
        modules[i][8] = b(i)
    modules[7][8] = b(6)
    modules[8][8] = b(7)
    modules[8][7] = b(8)
    for i in range(9, 15):
        modules[8][14 - i] = b(i)

    # Top-right & bottom-left copies
    for i in range(8):
        modules[8][size - 1 - i] = b(i)
    for i in range(8, 15):
        modules[size - 15 + i][8] = b(i)


def _penalty(size, grid):
    score = 0
    # N1: runs of 5+ same-color modules
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            else:
                run = 1
    # N2: 2x2 blocks of same color
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # N3: finder-like patterns
    pat1 = (True, False, True, True, True, False, True, False, False, False, False)
    pat2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = tuple(row[c: c + 11])
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(grid[r + k][c] for k in range(11))
            if seg == pat1 or seg == pat2:
                score += 40
    # N4: dark module ratio balance
    dark = sum(1 for r in range(size) for c in range(size) if grid[r][c])
    pct = (dark * 100.0) / (size * size)
    score += int(abs(pct - 50.0) // 5) * 10
    return score


def qr_matrix(text):
    """Encode `text` as a QR matrix (list of rows of bool; True = dark module)."""
    payload = str(text or "").encode("utf-8")
    version, ec_level, spec = _choose_version(len(payload))
    data_cw = _encode_data_bits(payload, _total_data_cw(spec))
    all_cw = _interleave_blocks(data_cw, spec)

    size, base_mod, is_func = _make_base_grid(version)
    _place_codewords(size, base_mod, is_func, all_cw)

    best_grid = None
    best_score = None
    for mask in range(8):
        cand = [row[:] for row in base_mod]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _mask_bit(mask, r, c):
                    cand[r][c] = not cand[r][c]
        _apply_format(size, cand, ec_level, mask)
        sc = _penalty(size, cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_grid = cand
    return best_grid


def qr_svg(text, border=2):
    """Return a crisp, self-contained inline SVG string for `text` (safe empty string on overflow)."""
    try:
        mat = qr_matrix(text)
    except ValueError:
        return ""
    n = len(mat)
    total = n + border * 2
    parts = []
    for r, row in enumerate(mat):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f"M{start + border},{r + border}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="Verification QR code">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#000000"/></svg>'
    )


def draw_qr_pdf(cmds, text, box_x, box_y, size_pt, border=2, rgb=(0.0, 0.0, 0.0)):
    """Draw a vector QR code inside a square PDF box at `(box_x, box_y, size_pt, size_pt)`."""
    try:
        mat = qr_matrix(text)
    except ValueError:
        return False
    n = len(mat)
    total = n + border * 2
    mod = size_pt / float(total)
    # White quiet zone background
    cmds.append(f"1.000 1.000 1.000 rg {box_x:.2f} {box_y:.2f} {size_pt:.2f} {size_pt:.2f} re f")
    r_c, g_c, b_c = rgb
    cmds.append(f"{r_c:.3f} {g_c:.3f} {b_c:.3f} rg")
    for r, row in enumerate(mat):
        y = box_y + size_pt - (r + border + 1) * mod
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                x = box_x + (start + border) * mod
                w = (c - start) * mod
                cmds.append(f"{x:.2f} {y:.2f} {w:.2f} {mod:.2f} re f")
            else:
                c += 1
    return True
