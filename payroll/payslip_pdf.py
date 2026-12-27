from decimal import Decimal, ROUND_HALF_UP

from django.http import HttpResponse

from core.models import SystemSetting
from core.pdf import _pdf_escape, pdf_image_xobject

_ONES = (
    "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
    "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen",
)
_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _int_to_words(n):
    if n == 0:
        return "Zero"
    parts = []
    for scale, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        if n >= scale:
            parts.append(f"{_int_to_words(n // scale)} {name}")
            n %= scale
    if n >= 20:
        parts.append(_TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else ""))
    elif n > 0:
        parts.append(_ONES[n])
    return " ".join(parts)


def amount_in_words(amount):
    val = Decimal(amount).quantize(Decimal("0.01"))
    whole = int(val)
    frac = int((val - whole) * 100)
    words = _int_to_words(whole)
    if frac:
        return f"{words} and {_int_to_words(frac)} Paise Only"
    return f"{words} Only"


def rounded_rupees(amount):
    return Decimal(amount).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _hex_to_rgb_floats(hex_color):
    h = (hex_color or "").strip()
    if len(h) == 7 and h.startswith("#"):
        try:
            return int(h[1:3], 16) / 255.0, int(h[3:5], 16) / 255.0, int(h[5:7], 16) / 255.0
        except ValueError:
            pass
    return 0.31, 0.60, 0.17


def _item_amount(line_items, code):
    for x in line_items:
        if x.get("code") == code:
            return x.get("amount", "0.00")
    return "0.00"


def build_payslip_pdf_bytes(payslip):
    """Build a structured, branded A4 PDF payslip respecting SystemSetting template options."""
    s = SystemSetting.get()
    style = getattr(s, "payslip_style", "classic") or "classic"
    if style == "compact":
        r, g, b = 0.18, 0.18, 0.18
    else:
        r, g, b = _hex_to_rgb_floats(s.payslip_accent_color or s.theme_color)
    emp = payslip.employee
    run = payslip.run
    page_w, page_h = 595, 842
    margin = 34
    usable_w = page_w - margin * 2

    logo_xobj = pdf_image_xobject(s.company_logo, s.company_logo_type) if s.show_logo_on_payslip else None
    sign_xobj = pdf_image_xobject(s.company_signature, s.company_signature_type) if s.payslip_show_signature else None

    cmds = []
    # Top brand header box
    header_h = 62
    header_y = page_h - 32 - header_h
    title_text = (s.payslip_title or "PAY SLIP").strip().upper()
    header_sub = f"{title_text}  |  {run.month:%B %Y}".upper()

    if style == "classic":
        cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg {margin} {header_y} {usable_w} {header_h} re f 0 0 0 rg")
        hdr_fg = "1 1 1 rg"
    elif style == "modern":
        cmds.append(f"0.98 0.99 0.98 rg {margin} {header_y} {usable_w} {header_h} re f 0.85 0.87 0.85 RG 0.6 w {margin} {header_y} {usable_w} {header_h} re S 0 0 0 RG")
        cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg {margin} {header_y + header_h - 4} {usable_w} 4 re f 0 0 0 rg")
        hdr_fg = "0.10 0.12 0.10 rg"
    else:  # compact
        cmds.append(f"1 1 1 rg {margin} {header_y} {usable_w} {header_h} re f 0.25 0.25 0.25 RG 0.8 w {margin} {header_y} {usable_w} {header_h} re S 0 0 0 RG")
        hdr_fg = "0.10 0.10 0.10 rg"

    text_x = margin + 14
    if logo_xobj:
        lw, lh, _ = logo_xobj
        box = 44
        scale = min(box / lw, box / lh)
        dw, dh = lw * scale, lh * scale
        ix = margin + 10 + (box - dw) / 2
        iy = header_y + (header_h - dh) / 2
        cmds.append(f"1 1 1 rg {margin + 8} {header_y + 7} {box + 4} {box + 4} re f 0 0 0 rg")
        cmds.append(f"q {dw:.2f} 0 0 {dh:.2f} {ix:.2f} {iy:.2f} cm /ImLogo Do Q")
        text_x = margin + 64

    cmds.append(f"{hdr_fg} BT /F2 13.5 Tf {text_x} {header_y + 40} Td ({_pdf_escape(s.company_name.upper())}) Tj ET 0 0 0 rg")
    if s.company_subtitle:
        cmds.append(f"{hdr_fg} BT /F1 9.5 Tf {text_x} {header_y + 25} Td ({_pdf_escape(s.company_subtitle)}) Tj ET 0 0 0 rg")
    cmds.append(f"{hdr_fg} BT /F2 9.5 Tf {text_x} {header_y + 10} Td ({_pdf_escape(header_sub)}) Tj ET 0 0 0 rg")

    # Employee info bar
    y = header_y - 12
    info_h = 58 if s.payslip_show_bank_details else 42
    bg_info = "1 1 1 rg" if style == "compact" else "0.95 0.96 0.94 rg"
    cmds.append(f"{bg_info} {margin} {y - info_h} {usable_w} {info_h} re f 0.80 0.83 0.79 RG 0.6 w {margin} {y - info_h} {usable_w} {info_h} re S 0 0 0 rg 0 0 0 RG")
    desig = emp.designation.name if emp.designation_id else "-"
    dept = emp.department.name if emp.department_id else "-"
    cmds.append(f"BT /F2 8.5 Tf {margin + 10} {y - 16} Td (EMPLOYEE NO:) Tj ET")
    cmds.append(f"BT /F1 9 Tf {margin + 86} {y - 16} Td ({_pdf_escape(emp.device_user_id)}) Tj ET")
    cmds.append(f"BT /F2 8.5 Tf {margin + 170} {y - 16} Td (NAME:) Tj ET")
    cmds.append(f"BT /F2 9.5 Tf {margin + 206} {y - 16} Td ({_pdf_escape(emp.name.upper()[:34])}) Tj ET")
    cmds.append(f"BT /F2 8.5 Tf {margin + 10} {y - 33} Td (DESIGNATION:) Tj ET")
    cmds.append(f"BT /F1 9 Tf {margin + 86} {y - 33} Td ({_pdf_escape(desig[:26])}) Tj ET")
    cmds.append(f"BT /F2 8.5 Tf {margin + 260} {y - 33} Td (DEPARTMENT:) Tj ET")
    cmds.append(f"BT /F1 9 Tf {margin + 332} {y - 33} Td ({_pdf_escape(dept[:24])}) Tj ET")
    if s.payslip_show_bank_details:
        bank_str = f"{emp.bank_name or '-'} {emp.bank_account_number or ''}".strip()
        pf_pan = f"{emp.uan_number or '-'} / {emp.tax_id or '-'}"
        cmds.append(f"BT /F2 8.5 Tf {margin + 10} {y - 49} Td (BANK:) Tj ET")
        cmds.append(f"BT /F1 8.5 Tf {margin + 86} {y - 49} Td ({_pdf_escape(bank_str[:28])}) Tj ET")
        cmds.append(f"BT /F2 8.5 Tf {margin + 260} {y - 49} Td (PF / PAN:) Tj ET")
        cmds.append(f"BT /F1 8.5 Tf {margin + 332} {y - 49} Td ({_pdf_escape(pf_pan[:26])}) Tj ET")

    # Attendance & Leave Breakdown grid
    y -= (info_h + 10)
    if s.payslip_show_leave_summary:
        lb = payslip.leave_breakdown or {}
        basic_val = _item_amount(payslip.line_items or [], "BASIC")
        da_val = _item_amount(payslip.line_items or [], "DA")
        ot_hrs = f"{payslip.overtime_minutes / 60:.2f}"
        grid_cols = [
            ("BASIC", basic_val),
            ("D.A.", da_val),
            ("WORKED", str(payslip.payable_days)),
            ("CL", f"{lb.get('CL', 0):.1f}"),
            ("SL", f"{lb.get('SL', 0):.1f}"),
            ("PL", f"{lb.get('PL', 0):.1f}"),
            ("ML", f"{lb.get('ML', 0):.1f}"),
            ("ENCASHED", str(payslip.leave_encashed_days)),
            ("ABSENT", str(payslip.absent_days)),
            ("EXTRA HRS", ot_hrs),
        ]
        if getattr(payslip, "suspended_days", 0):
            grid_cols.append(("SUSPENDED", str(payslip.suspended_days)))
        cmds.append(f"0.98 0.99 0.98 rg {margin} {y - 34} {usable_w} 34 re f 0.80 0.83 0.79 RG 0.6 w {margin} {y - 34} {usable_w} 34 re S 0 0 0 rg 0 0 0 RG")
        col_w = usable_w / len(grid_cols)
        for idx, (lbl, val) in enumerate(grid_cols):
            cx = margin + idx * col_w + 5
            cmds.append(f"BT /F2 7 Tf {cx:.1f} {y - 12} Td ({_pdf_escape(lbl)}) Tj ET")
            cmds.append(f"BT /F1 8.5 Tf {cx:.1f} {y - 27} Td ({_pdf_escape(val)}) Tj ET")
        y -= 48

    # Earnings & Deductions 2-column table
    if style == "compact":
        cmds.append(f"0.90 0.90 0.90 rg {margin} {y - 20} {usable_w} 20 re f 0 0 0 rg")
        tbl_hdr_fg = "0.10 0.10 0.10 rg"
    else:
        cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg {margin} {y - 20} {usable_w} 20 re f 0 0 0 rg")
        tbl_hdr_fg = "1 1 1 rg"
    cmds.append(f"{tbl_hdr_fg} BT /F2 9 Tf {margin + 10} {y - 14} Td (EARNINGS) Tj ET 0 0 0 rg")
    cmds.append(f"{tbl_hdr_fg} BT /F2 9 Tf {margin + 205} {y - 14} Td (AMOUNT) Tj ET 0 0 0 rg")
    cmds.append(f"{tbl_hdr_fg} BT /F2 9 Tf {margin + 275} {y - 14} Td (DEDUCTIONS) Tj ET 0 0 0 rg")
    cmds.append(f"{tbl_hdr_fg} BT /F2 9 Tf {margin + 465} {y - 14} Td (AMOUNT) Tj ET 0 0 0 rg")

    earnings = [x for x in (payslip.line_items or []) if x.get("kind") == "earning"]
    deductions = [x for x in (payslip.line_items or []) if x.get("kind") == "deduction"]
    rows_n = max(len(earnings), len(deductions), 1)
    row_h = 17
    table_top = y - 20
    y = table_top - 13
    for i in range(rows_n):
        if i % 2 == 1:
            cmds.append(f"0.97 0.98 0.96 rg {margin} {y - 4} {usable_w} {row_h} re f 0 0 0 rg")
        if i < len(earnings):
            cmds.append(f"BT /F1 8.5 Tf {margin + 10} {y} Td ({_pdf_escape(str(earnings[i]['name'])[:30])}) Tj ET")
            cmds.append(f"BT /F1 8.5 Tf {margin + 205} {y} Td ({_pdf_escape(earnings[i]['amount'])}) Tj ET")
        if i < len(deductions):
            cmds.append(f"BT /F1 8.5 Tf {margin + 275} {y} Td ({_pdf_escape(str(deductions[i]['name'])[:30])}) Tj ET")
            cmds.append(f"BT /F1 8.5 Tf {margin + 465} {y} Td ({_pdf_escape(deductions[i]['amount'])}) Tj ET")
        y -= row_h

    # Totals row
    y -= 2
    cmds.append(f"0.91 0.93 0.90 rg {margin} {y - 4} {usable_w} 20 re f 0 0 0 rg")
    cmds.append(f"BT /F2 9 Tf {margin + 10} {y + 2} Td (TOTAL EARNING) Tj ET")
    cmds.append(f"BT /F2 9 Tf {margin + 205} {y + 2} Td ({_pdf_escape(f'{payslip.gross_earnings:.2f}')}) Tj ET")
    cmds.append(f"BT /F2 9 Tf {margin + 275} {y + 2} Td (TOTAL DEDUCTION) Tj ET")
    cmds.append(f"BT /F2 9 Tf {margin + 465} {y + 2} Td ({_pdf_escape(f'{payslip.total_deductions:.2f}')}) Tj ET")

    # Vertical center divider for table
    mid_x = margin + usable_w / 2
    cmds.append(f"0.80 0.83 0.79 RG 0.6 w {mid_x:.1f} {table_top} m {mid_x:.1f} {y - 4} l S 0 0 0 RG")

    # Net Pay & Rounded Pay box
    y -= 22
    net_rounded = rounded_rupees(payslip.net_pay)
    curr = (s.payslip_currency_label or "RS.").strip()
    net_h = 40 if s.payslip_show_amount_in_words else 26
    if style == "classic":
        cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg {margin} {y - net_h + 4} {usable_w} {net_h} re f 0 0 0 rg")
        net_fg = "1 1 1 rg"
    elif style == "modern":
        cmds.append(f"0.95 0.97 0.95 rg {margin} {y - net_h + 4} {usable_w} {net_h} re f {r:.3f} {g:.3f} {b:.3f} RG 1.0 w {margin} {y - net_h + 4} {usable_w} {net_h} re S 0 0 0 rg 0 0 0 RG")
        net_fg = "0.10 0.12 0.10 rg"
    else:  # compact
        cmds.append(f"0.94 0.94 0.94 rg {margin} {y - net_h + 4} {usable_w} {net_h} re f 0.25 0.25 0.25 RG 0.8 w {margin} {y - net_h + 4} {usable_w} {net_h} re S 0 0 0 rg 0 0 0 RG")
        net_fg = "0.10 0.10 0.10 rg"
    cmds.append(f"{net_fg} BT /F2 11 Tf {margin + 12} {y - 12} Td ({_pdf_escape(f'NET PAY: {payslip.net_pay:,.2f}')}) Tj ET 0 0 0 rg")
    cmds.append(f"{net_fg} BT /F2 11 Tf {margin + 275} {y - 12} Td ({_pdf_escape(f'PAY ROUNDED {curr}  *{net_rounded:,.2f}')}) Tj ET 0 0 0 rg")
    if s.payslip_show_amount_in_words:
        cmds.append(f"{net_fg} BT /F1 8.5 Tf {margin + 12} {y - 28} Td ({_pdf_escape('In words: ' + amount_in_words(net_rounded))}) Tj ET 0 0 0 rg")

    if payslip.remarks:
        y -= (net_h + 12)
        cmds.append(f"BT /F1 8.5 Tf {margin} {y} Td ({_pdf_escape('Remarks: ' + payslip.remarks)}) Tj ET")

    # Bottom-right Signature block
    if s.payslip_show_signature:
        sig_y = max(72, y - 92)
        sig_x = page_w - margin - 180
        if sign_xobj:
            sw, sh, _ = sign_xobj
            scale = min(120 / sw, 38 / sh)
            dw, dh = sw * scale, sh * scale
            cmds.append(f"q {dw:.2f} 0 0 {dh:.2f} {sig_x:.2f} {sig_y + 26:.2f} cm /ImSign Do Q")
        if s.signatory_title:
            cmds.append(f"BT /F2 9.5 Tf {sig_x} {sig_y + 12} Td ({_pdf_escape(s.signatory_title)}) Tj ET")
        cmds.append(f"BT /F2 8.5 Tf {sig_x} {sig_y} Td ({_pdf_escape(s.company_name)}) Tj ET")
        if s.company_subtitle:
            cmds.append(f"BT /F1 8 Tf {sig_x} {sig_y - 11} Td ({_pdf_escape(s.company_subtitle)}) Tj ET")

    if s.payslip_footer_note:
        cmds.append(f"0.40 0.42 0.40 rg BT /F1 8 Tf {margin} 28 Td ({_pdf_escape(s.payslip_footer_note[:110])}) Tj ET 0 0 0 rg")

    stream_bytes = "\n".join(cmds).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [5 0 R] /Count 1 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    xobj_refs = []
    extra_objs = []
    next_id = 7
    if logo_xobj:
        xobj_refs.append(f"/ImLogo {next_id} 0 R")
        extra_objs.append(logo_xobj[2])
        next_id += 1
    if sign_xobj:
        xobj_refs.append(f"/ImSign {next_id} 0 R")
        extra_objs.append(sign_xobj[2])
        next_id += 1

    xobj_dict = f"/XObject << {' '.join(xobj_refs)} >>" if xobj_refs else ""
    objects.append(
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
        f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> {xobj_dict} >> /Contents 6 0 R >>".encode("ascii")
    )
    objects.append(
        f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream"
    )
    objects.extend(extra_objs)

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


def payslip_pdf_response(payslip):
    data = build_payslip_pdf_bytes(payslip)
    fname = f"payslip_{payslip.employee.device_user_id}_{payslip.run.month:%Y_%m}.pdf"
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{fname}"'
    return resp
