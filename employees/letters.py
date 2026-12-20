import re
import textwrap

from django.http import HttpResponse
from django.utils import timezone

from core.models import SystemSetting
from core.pdf import _pdf_escape, pdf_image_xobject
from payroll.payslip_pdf import _hex_to_rgb_floats

from .models import LetterTemplate

LETTER_PLACEHOLDERS = [
    ("{{ employee.name }}", "Employee full name"),
    ("{{ employee.id }}", "Employee / Device ID"),
    ("{{ employee.designation }}", "Designation"),
    ("{{ employee.department }}", "Department"),
    ("{{ employee.join_date }}", "Join date"),
    ("{{ employee.exit_date }}", "Exit / leaving date"),
    ("{{ employee.email }}", "Email address"),
    ("{{ employee.phone }}", "Phone number"),
    ("{{ employee.address }}", "Address"),
    ("{{ employee.salary_structure }}", "Assigned salary structure"),
    ("{{ company_name }}", "Company name"),
    ("{{ today }}", "Current date"),
]

_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def render_letter_text(text, employee, extra=None):
    """Safely substitute known {{ placeholder }} tokens without template code execution."""
    s = SystemSetting.get()
    sal = getattr(employee, "salary_profile", None)
    mapping = {
        "employee.name": employee.name,
        "employee.id": employee.device_user_id,
        "employee.designation": employee.designation.name if employee.designation_id else "",
        "employee.department": employee.department.name if employee.department_id else "",
        "employee.join_date": employee.join_date.strftime("%d %b %Y") if employee.join_date else "",
        "employee.exit_date": employee.exit_date.strftime("%d %b %Y") if employee.exit_date else "",
        "employee.email": employee.email or "",
        "employee.phone": employee.phone or "",
        "employee.address": employee.address or "",
        "employee.salary_structure": sal.structure.name if sal else "",
        "company_name": s.company_name,
        "today": timezone.localdate().strftime("%d %b %Y"),
    }
    if extra:
        mapping.update(extra)
    return _TOKEN_RE.sub(lambda m: str(mapping.get(m.group(1), m.group(0))), text or "")


def seed_default_letter_templates():
    """Create starter HR letter templates if they do not exist."""
    starters = [
        (
            "Offer Letter", "offer",
            "Offer of Employment - {{ company_name }}",
            "Dear {{ employee.name }},\n\n"
            "We are pleased to offer you the position of {{ employee.designation }} in the {{ employee.department }} "
            "department at {{ company_name }}, effective {{ employee.join_date }}.\n\n"
            "Your compensation will be governed by the {{ employee.salary_structure }} structure and company policies.\n\n"
            "Please sign and return a copy of this letter as acceptance of this offer.\n\n"
            "Warm regards,",
        ),
        (
            "Appointment Letter", "appointment",
            "Appointment Letter - {{ employee.name }}",
            "Dear {{ employee.name }},\n\n"
            "With reference to your acceptance of our offer, we are pleased to appoint you as {{ employee.designation }} "
            "(Employee ID: {{ employee.id }}) in {{ employee.department }} at {{ company_name }} starting {{ employee.join_date }}.\n\n"
            "You will be on probation as per company policy and are expected to adhere to the organization's code of conduct.\n\n"
            "Sincerely,",
        ),
        (
            "Probation Confirmation Letter", "confirmation",
            "Confirmation of Employment - {{ employee.name }}",
            "Dear {{ employee.name }},\n\n"
            "Following the successful completion of your probation period, we are pleased to confirm your employment as "
            "{{ employee.designation }} in the {{ employee.department }} department at {{ company_name }} effective {{ today }}.\n\n"
            "We look forward to your continued contribution and growth with us.\n\n"
            "Best wishes,",
        ),
        (
            "Salary Increment Letter", "increment",
            "Salary Revision & Increment - {{ employee.name }}",
            "Dear {{ employee.name }},\n\n"
            "In recognition of your performance and contributions to {{ company_name }}, we are pleased to inform you that "
            "your compensation under {{ employee.salary_structure }} has been revised effective {{ today }}.\n\n"
            "All other terms and conditions of your employment remain unchanged.\n\n"
            "Congratulations and best regards,",
        ),
        (
            "Experience & Relieving Letter", "experience",
            "Experience & Relieving Certificate - {{ employee.name }}",
            "To Whom It May Concern,\n\n"
            "This is to certify that {{ employee.name }} (Employee ID: {{ employee.id }}) was employed with {{ company_name }} "
            "as {{ employee.designation }} in the {{ employee.department }} department from {{ employee.join_date }} to "
            "{{ employee.exit_date }}.\n\n"
            "During their tenure, their conduct and performance were found to be satisfactory. They are relieved from their "
            "duties effective {{ employee.exit_date }}.\n\n"
            "We wish them every success in their future endeavors.",
        ),
        (
            "Warning Notice", "warning",
            "Official Warning Notice - {{ employee.name }}",
            "Dear {{ employee.name }},\n\n"
            "This letter serves as a formal warning regarding attendance / workplace conduct recorded on {{ today }}.\n\n"
            "Please treat this matter with urgency and ensure immediate improvement. Further occurrences may lead to "
            "disciplinary action as per company policy.\n\n"
            "Sincerely,",
        ),
    ]
    created = 0
    for name, cat, subj, body in starters:
        _, was_created = LetterTemplate.objects.get_or_create(
            name=name, defaults={"category": cat, "subject": subj, "body": body}
        )
        if was_created:
            created += 1
    return created


def letter_footer_lines(letter, settings_obj=None):
    """Return list of contact lines (phone, email, website, address) for a letter's signature footer."""
    custom = (getattr(letter, "footer_contact", "") or "").strip()
    if custom:
        return [ln.strip() for ln in custom.splitlines() if ln.strip()]
    s = settings_obj or SystemSetting.get()
    lines = []
    parts = []
    if s.company_phone:
        parts.append(f"Phone: {s.company_phone}")
    if s.company_email:
        parts.append(f"Email: {s.company_email}")
    if s.company_website:
        parts.append(f"Web: {s.company_website}")
    if parts:
        lines.append("  |  ".join(parts))
    if s.company_address:
        for ln in s.company_address.splitlines():
            if ln.strip():
                lines.append(ln.strip())
    return lines


def build_letter_pdf_bytes(letter):
    """Render an IssuedLetter as a branded A4 PDF letterhead with logo and signature."""
    s = SystemSetting.get()
    r, g, b = _hex_to_rgb_floats(s.theme_color)
    page_w, page_h = 595, 842
    margin = 48
    usable_w = page_w - margin * 2

    logo_xobj = pdf_image_xobject(s.company_logo, s.company_logo_type) if letter.show_logo else None
    sign_xobj = pdf_image_xobject(s.company_signature, s.company_signature_type)

    lines = []
    for para in (letter.rendered_body or "").splitlines():
        if not para.strip():
            lines.append("")
        else:
            lines.extend(textwrap.wrap(para, width=82))

    pages_cmds = []

    def start_page(is_first):
        cmds = [f"{r:.3f} {g:.3f} {b:.3f} rg {margin} {page_h - 72} {usable_w} 5 re f 0 0 0 rg"]
        if is_first:
            tx = margin
            if logo_xobj:
                lw, lh, _ = logo_xobj
                scale = min(40 / lw, 40 / lh)
                dw, dh = lw * scale, lh * scale
                cmds.append(f"q {dw:.2f} 0 0 {dh:.2f} {margin:.2f} {page_h - 62:.2f} cm /ImLogo Do Q")
                tx = margin + 48
            cmds.append(f"BT /F2 14 Tf {tx} {page_h - 42} Td ({_pdf_escape(s.company_name)}) Tj ET")
            if s.company_subtitle:
                cmds.append(f"BT /F1 9 Tf {tx} {page_h - 56} Td ({_pdf_escape(s.company_subtitle)}) Tj ET")
            cmds.append(f"BT /F1 9 Tf {margin} {page_h - 92} Td ({_pdf_escape(f'Date: {letter.issued_date:%d %b %Y}   |   Ref: LTR-{letter.pk}')}) Tj ET")
            y_pos = page_h - 120
            if letter.subject:
                cmds.append(f"BT /F2 11 Tf {margin} {y_pos} Td ({_pdf_escape(letter.subject[:84])}) Tj ET")
                y_pos -= 24
            return cmds, y_pos
        return cmds, page_h - 96

    cmds, y = start_page(True)
    for line in lines:
        if y < 90:
            pages_cmds.append("\n".join(cmds))
            cmds, y = start_page(False)
        if line:
            cmds.append(f"BT /F1 10.5 Tf {margin} {y} Td ({_pdf_escape(line)}) Tj ET")
        y -= 15

    # Signatory block
    if y < 130:
        pages_cmds.append("\n".join(cmds))
        cmds, y = start_page(False)
    y -= 20
    cmds.append(f"BT /F2 10 Tf {margin} {y} Td ({_pdf_escape(f'For {s.company_name}')}) Tj ET")
    if sign_xobj:
        sw, sh, _ = sign_xobj
        scale = min(120 / sw, 38 / sh)
        dw, dh = sw * scale, sh * scale
        cmds.append(f"q {dw:.2f} 0 0 {dh:.2f} {margin:.2f} {y - 44:.2f} cm /ImSign Do Q")
        y -= 54
    else:
        y -= 28
    if letter.signatory_name:
        cmds.append(f"BT /F2 10 Tf {margin} {y} Td ({_pdf_escape(letter.signatory_name)}) Tj ET")
        y -= 14
    if letter.signatory_title:
        cmds.append(f"BT /F1 9.5 Tf {margin} {y} Td ({_pdf_escape(letter.signatory_title)}) Tj ET")
        y -= 14

    footer_lines = letter_footer_lines(letter, s)
    if footer_lines:
        if y < 60 + len(footer_lines) * 12:
            pages_cmds.append("\n".join(cmds))
            cmds, y = start_page(False)
        y -= 10
        cmds.append(f"0.85 0.85 0.85 RG {margin} {y} m {margin + usable_w} {y} l S 0 0 0 RG")
        y -= 14
        for fl in footer_lines:
            for wrapped in textwrap.wrap(fl, width=90):
                cmds.append(f"BT /F1 8.5 Tf {margin} {y} Td ({_pdf_escape(wrapped)}) Tj ET")
                y -= 12
    pages_cmds.append("\n".join(cmds))

    objects = [None] * (4 + len(pages_cmds) * 2)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    page_refs = " ".join(f"{5 + i * 2} 0 R" for i in range(len(pages_cmds)))
    objects[1] = f"<< /Type /Pages /Kids [{page_refs}] /Count {len(pages_cmds)} >>".encode("ascii")
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"

    xobj_refs = []
    extra_objs = []
    next_id = 5 + len(pages_cmds) * 2
    if logo_xobj:
        xobj_refs.append(f"/ImLogo {next_id} 0 R")
        extra_objs.append(logo_xobj[2])
        next_id += 1
    if sign_xobj:
        xobj_refs.append(f"/ImSign {next_id} 0 R")
        extra_objs.append(sign_xobj[2])
        next_id += 1
    xobj_dict = f"/XObject << {' '.join(xobj_refs)} >>" if xobj_refs else ""

    for i, stream_str in enumerate(pages_cmds):
        page_num = 5 + i * 2
        content_num = page_num + 1
        stream_bytes = stream_str.encode("latin-1", "replace")
        objects[page_num - 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> {xobj_dict} >> /Contents {content_num} 0 R >>"
        ).encode("ascii")
        objects[content_num - 1] = (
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


def letter_pdf_response(letter):
    data = build_letter_pdf_bytes(letter)
    fname = f"letter_{letter.employee.device_user_id}_{letter.pk}.pdf"
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{fname}"'
    return resp
