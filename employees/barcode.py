"""Pure-Python ISO/IEC 15417 Code 128 (Set B) barcode generator.

Zero external dependencies; renders crisp inline SVG and PDF vector rectangles.
"""

# Exact ISO/IEC 15417 bar/space width patterns for Code 128 symbols 0..106.
_PATTERNS = (
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
    "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
    "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
    "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
    "114131", "311141", "411131", "211412", "211214", "211232", "2331112",
)
_START_B = 104
_STOP = 106


def code128_bars(text):
    """Return list of `(x_modules, width_modules)` dark bars and total module width (incl. quiet zone=0)."""
    clean = "".join(ch for ch in str(text or "") if 32 <= ord(ch) <= 126)
    if not clean:
        return [], 0
    codes = [_START_B]
    checksum = _START_B
    for pos, ch in enumerate(clean, 1):
        val = ord(ch) - 32
        codes.append(val)
        checksum += val * pos
    codes.append(checksum % 103)
    codes.append(_STOP)

    bars = []
    x = 0
    for code in codes:
        pat = _PATTERNS[code]
        for idx, ch in enumerate(pat):
            w = int(ch)
            if idx % 2 == 0:
                bars.append((x, w))
            x += w
    return bars, x


def code128_svg(text, height=28, quiet=6, color="#111827"):
    """Return crisp inline SVG for Code 128B barcode."""
    import html
    bars, total = code128_bars(text)
    if not bars or not total:
        return ""
    vw = total + quiet * 2
    rects = "".join(f'<rect x="{x + quiet}" y="0" width="{w}" height="{height}"/>' for x, w in bars)
    safe_label = html.escape(str(text or ""), quote=True)
    safe_color = html.escape(str(color or "#111827"), quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {height}" '
        f'preserveAspectRatio="none" shape-rendering="crispEdges" role="img" aria-label="Barcode {safe_label}">'
        f'<g fill="{safe_color}">{rects}</g></svg>'
    )


def draw_code128_pdf(cmds, text, box_x, box_y, box_w, box_h, rgb=(0.08, 0.10, 0.12)):
    """Draw a vector Code 128B barcode inside `(box_x, box_y, box_w, box_h)`."""
    bars, total = code128_bars(text)
    if not bars or not total:
        return False
    quiet = 6
    mod_w = box_w / float(total + quiet * 2)
    r, g, b = rgb
    cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg")
    for x, w in bars:
        px = box_x + (x + quiet) * mod_w
        pw = w * mod_w
        cmds.append(f"{px:.2f} {box_y:.2f} {pw:.2f} {box_h:.2f} re f")
    return True
