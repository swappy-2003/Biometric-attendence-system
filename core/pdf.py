import struct
import zlib

from django.http import HttpResponse


def _pdf_escape(text):
    s = str(text if text is not None else "")
    s = s.replace("–", "-").replace("—", "-").replace("·", "|")
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_pdf_bytes(title, subtitle, headers, rows, col_widths, summary_line=""):
    """Generate a minimal, standards-compliant A4 PDF 1.4 document with tabular data."""
    page_w, page_h = 595, 842
    margin = 32
    usable_w = page_w - margin * 2
    total_w = sum(col_widths) or 1
    widths = [w * usable_w / total_w for w in col_widths]

    def draw_header(cmds):
        y = page_h - 40
        cmds.append(f"BT /F2 14 Tf {margin} {y} Td ({_pdf_escape(title)}) Tj ET")
        y -= 16
        if subtitle:
            cmds.append(f"BT /F1 9 Tf {margin} {y} Td ({_pdf_escape(subtitle)}) Tj ET")
            y -= 14
        if summary_line:
            cmds.append(f"BT /F1 9 Tf {margin} {y} Td ({_pdf_escape(summary_line)}) Tj ET")
            y -= 14
        y -= 6
        # Table header bar
        cmds.append(f"0.18 0.49 0.20 rg {margin} {y - 4} {usable_w:.1f} 16 re f 0 0 0 rg")
        x = margin + 3
        for idx, h in enumerate(headers):
            max_chars = max(3, int(widths[idx] / 4.8))
            cmds.append(f"1 1 1 rg BT /F2 8 Tf {x:.1f} {y} Td ({_pdf_escape(str(h)[:max_chars])}) Tj ET 0 0 0 rg")
            x += widths[idx]
        return y - 16

    pages_cmds = []
    cmds = []
    y = draw_header(cmds)
    for row_idx, row in enumerate(rows):
        if y < 44:
            pages_cmds.append("\n".join(cmds))
            cmds = []
            y = draw_header(cmds)
        if row_idx % 2 == 1:
            cmds.append(f"0.96 0.97 0.95 rg {margin} {y - 3} {usable_w:.1f} 13 re f 0 0 0 rg")
        x = margin + 3
        for idx, val in enumerate(row):
            max_chars = max(3, int(widths[idx] / 4.5))
            cmds.append(f"BT /F1 8 Tf {x:.1f} {y} Td ({_pdf_escape(str(val)[:max_chars])}) Tj ET")
            x += widths[idx]
        y -= 14
    pages_cmds.append("\n".join(cmds))

    # Assemble PDF objects: 1=Catalog, 2=Pages, 3=FontRegular, 4=FontBold, then (Page, Content) pairs
    objects = [None] * (4 + len(pages_cmds) * 2)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    page_refs = " ".join(f"{5 + i * 2} 0 R" for i in range(len(pages_cmds)))
    objects[1] = f"<< /Type /Pages /Kids [{page_refs}] /Count {len(pages_cmds)} >>".encode("ascii")
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"

    for i, stream_str in enumerate(pages_cmds):
        page_num = 5 + i * 2
        content_num = page_num + 1
        stream_bytes = stream_str.encode("latin-1", "replace")
        objects[page_num - 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_num} 0 R >>"
        ).encode("ascii")
        objects[content_num - 1] = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def pdf_table_response(filename, title, subtitle, headers, rows, col_widths=None, summary_line=""):
    widths = col_widths or [1] * len(headers)
    data = _build_pdf_bytes(title, subtitle, headers, rows, widths, summary_line=summary_line)
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return resp


def _jpeg_size(data):
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        if marker in (0xD8, 0xD9):
            i += 2
        else:
            seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
            i += 2 + seg_len
    return None


def _png_to_rgb(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    w = h = bit_depth = color_type = 0
    idat = bytearray()
    palette = None
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"PLTE":
            palette = chunk
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if not w or not h or bit_depth != 8 or color_type not in (0, 2, 3, 6):
        return None
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
    raw = zlib.decompress(bytes(idat))
    stride = w * bpp
    recon = bytearray(h * stride)
    for y in range(h):
        ftype = raw[y * (stride + 1)]
        row_in = raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)]
        out_off = y * stride
        prev_off = (y - 1) * stride
        for x in range(stride):
            a = recon[out_off + x - bpp] if x >= bpp else 0
            b = recon[prev_off + x] if y > 0 else 0
            c = recon[prev_off + x - bpp] if (y > 0 and x >= bpp) else 0
            val = row_in[x]
            if ftype == 1:
                val = (val + a) & 0xFF
            elif ftype == 2:
                val = (val + b) & 0xFF
            elif ftype == 3:
                val = (val + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                val = (val + pr) & 0xFF
            recon[out_off + x] = val

    rgb = bytearray(w * h * 3)
    if color_type == 2:
        rgb[:] = recon
    elif color_type == 0:
        for i, g in enumerate(recon):
            rgb[i * 3:i * 3 + 3] = bytes((g, g, g))
    elif color_type == 3 and palette:
        for i, idx in enumerate(recon):
            rgb[i * 3:i * 3 + 3] = palette[idx * 3:idx * 3 + 3]
    elif color_type == 6:
        for i in range(w * h):
            r, g, b, a = recon[i * 4:i * 4 + 4]
            inv = 255 - a
            rgb[i * 3] = (r * a + 255 * inv) // 255
            rgb[i * 3 + 1] = (g * a + 255 * inv) // 255
            rgb[i * 3 + 2] = (b * a + 255 * inv) // 255
    else:
        return None
    return w, h, zlib.compress(bytes(rgb))


def pdf_image_xobject(raw_bytes, mime):
    """Return (width, height, pdf_xobject_bytes) for PNG/JPEG images, or None if unsupported."""
    if not raw_bytes:
        return None
    try:
        if mime == "image/jpeg":
            sz = _jpeg_size(bytes(raw_bytes))
            if not sz:
                return None
            w, h = sz
            img_bytes = bytes(raw_bytes)
            obj = (
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(img_bytes)} >>\nstream\n"
            ).encode("ascii") + img_bytes + b"\nendstream"
            return w, h, obj
        if mime == "image/png":
            res = _png_to_rgb(bytes(raw_bytes))
            if not res:
                return None
            w, h, comp = res
            obj = (
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n"
            ).encode("ascii") + comp + b"\nendstream"
            return w, h, obj
    except Exception:
        return None
    return None
