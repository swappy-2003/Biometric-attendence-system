"""Employee ID Card context builder and pure-Python CR80 PDF 1.4 generator."""

import calendar
import datetime as dt
import textwrap

from django.db import transaction
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone

from core.models import SystemSetting
from core.pdf import _pdf_escape, pdf_image_xobject
from payroll.payslip_pdf import _hex_to_rgb_floats

from .barcode import code128_svg, draw_code128_pdf
from .models import CompanyAsset, Employee, EmployeeIDCard, IDCardColorRule, IDCardSettings, LicenceVehicle
from .qr import draw_qr_pdf, qr_svg

# 1 mm = 72 / 25.4 PDF points
MM_TO_PT = 72.0 / 25.4
CR80_SHORT_MM = 53.98
CR80_LONG_MM = 85.60
A4_W_PT = 210.0 * MM_TO_PT
A4_H_PT = 297.0 * MM_TO_PT

VALID_ORIENTATIONS = (IDCardSettings.ORIENTATION_PORTRAIT, IDCardSettings.ORIENTATION_LANDSCAPE)
VALID_STYLES = (
    IDCardSettings.STYLE_CLASSIC,
    IDCardSettings.STYLE_MODERN,
    IDCardSettings.STYLE_LANYARD,
    IDCardSettings.STYLE_WAVE,
    IDCardSettings.STYLE_SIDEBAR,
    IDCardSettings.STYLE_GRADIENT,
    IDCardSettings.STYLE_GEOMETRIC,
    IDCardSettings.STYLE_BADGE_PILL,
    IDCardSettings.STYLE_CORNER_FRAME,
    IDCardSettings.STYLE_DARK_HERO,
)
VALID_LANGUAGES = (
    IDCardSettings.LANG_EN,
    IDCardSettings.LANG_MR,
    IDCardSettings.LANG_HI,
    IDCardSettings.LANG_CUSTOM,
)

COLOR_PRESETS = [
    ("Hospital Blue & Amber", "#1d4ed8", "#f59e0b"),
    ("Medical Emerald & Mint", "#0f766e", "#34d399"),
    ("Royal Crimson & Gold", "#991b1b", "#d97706"),
    ("Corporate Navy & Sky", "#1e3a8a", "#38bdf8"),
    ("Dark Obsidian & Cyan", "#0f172a", "#06b6d4"),
    ("Emerald Trust & Lime", "#15803d", "#84cc16"),
    ("Coral Modern & Slate", "#dc2626", "#334155"),
    ("Indigo Care & Violet", "#4338ca", "#a855f7"),
    ("Prestige Gold & Ink", "#18181b", "#ca8a04"),
    ("Warm Saffron & Maroon", "#7c2d12", "#f97316"),
]


def _is_latin1(text):
    try:
        str(text or "").encode("latin-1")
        return True
    except UnicodeEncodeError:
        return False


def add_months(base_date, months):
    """Add `months` calendar months to `base_date`, clamping day to month end."""
    total = (base_date.month - 1) + months
    year = base_date.year + total // 12
    month = total % 12 + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return dt.date(year, month, day)


def compute_valid_until(employee, cfg):
    """Return expiry date based on `cfg.validity_months`, or None if disabled."""
    months = int(getattr(cfg, "validity_months", 0) or 0)
    if months <= 0:
        return None
    base = employee.join_date or timezone.localdate()
    return add_months(base, months)


def initials_for(name):
    parts = [p for p in (name or "").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def employee_card_readiness(employee):
    """Return list of missing recommended fields for printing an ID card."""
    missing = []
    if not employee.photo or not employee.photo_type:
        missing.append("photo")
    if not employee.designation_id:
        missing.append("designation")
    if not employee.blood_group:
        missing.append("blood group")
    if not employee.emergency_contact_phone:
        missing.append("emergency phone")
    return missing


def resolve_card_options(cfg, orientation=None, style=None, show_both_sides=None):
    """Apply optional validated query overrides on top of saved IDCardSettings."""
    ori = orientation if orientation in VALID_ORIENTATIONS else cfg.orientation
    sty = style if style in VALID_STYLES else cfg.style
    both = cfg.show_both_sides if show_both_sides is None else bool(show_both_sides)
    return ori, sty, both


PRESET_FIELDS = (
    "card_title", "org_trust_name", "org_display_name", "org_tagline",
    "front_footer_text", "signatory_label", "orientation", "style", "card_language",
    "accent_color", "secondary_color", "validity_months", "show_stamp", "stamp_position",
    "label_name", "label_designation", "label_emp_id", "label_department", "label_branch",
    "label_blood_group", "label_phone", "label_join_date", "label_validity", "label_emergency",
    "show_logo", "show_department", "show_designation", "show_branch", "show_blood_group",
    "show_join_date", "show_phone", "show_validity_range", "show_signature_front",
    "show_front_footer", "show_emergency_contact", "show_address", "show_rfid_number",
    "show_signature", "show_both_sides", "show_temp_badge", "show_qr_code",
    "show_barcode", "barcode_position", "show_licence_no", "secondary_contact_number",
    "name_font_scale", "duplex_offset_x_mm", "duplex_offset_y_mm",
    "allow_self_service_view", "auto_create_asset", "back_note",
)


def snapshot_settings(cfg):
    return {f: getattr(cfg, f) for f in PRESET_FIELDS}


def apply_preset_to_settings(cfg, config_dict):
    for f in PRESET_FIELDS:
        if f in (config_dict or {}):
            setattr(cfg, f, config_dict[f])
    cfg.save()
    return cfg


def reset_settings_to_defaults(cfg):
    for f in PRESET_FIELDS:
        field = IDCardSettings._meta.get_field(f)
        default = field.default
        if callable(default):
            default = default()
        elif default is None:
            default = "" if field.get_internal_type() in ("CharField", "TextField") else 0
        setattr(cfg, f, default)
    cfg.save()
    return cfg


def resolve_colors_for_employee(employee, cfg, settings_obj=None, color_rules=None):
    """Return `(primary_hex, secondary_hex, rule_matched)` applying Department / Employment Type rules."""
    rules = list(color_rules) if color_rules is not None else list(IDCardColorRule.objects.all())
    best = None
    best_rank = 0
    for rule in rules:
        dept_ok = (rule.department_id is None) or (rule.department_id == employee.department_id)
        type_ok = (not rule.employment_type) or (rule.employment_type == employee.employment_type)
        if not (dept_ok and type_ok):
            continue
        rank = (2 if rule.department_id else 0) + (1 if rule.employment_type else 0)
        if rank > best_rank:
            best_rank = rank
            best = rule
    if best is not None:
        import re
        p = best.primary_color if re.match(r"^#[0-9a-fA-F]{6}$", best.primary_color or "") else cfg.resolved_color(settings_obj)
        s = best.secondary_color if re.match(r"^#[0-9a-fA-F]{6}$", best.secondary_color or "") else cfg.resolved_secondary_color()
        return p, s, True
    return cfg.resolved_color(settings_obj), cfg.resolved_secondary_color(), False


def record_card_print(cards_or_employees):
    """Bump `print_count` and `printed_at` on active EmployeeIDCard records for printed employees."""
    from django.db.models import F
    now = timezone.now()
    pks = []
    for item in cards_or_employees:
        if isinstance(item, EmployeeIDCard):
            pks.append(item.pk)
        elif hasattr(item, "id_cards"):
            cid = item.id_cards.filter(status=EmployeeIDCard.STATUS_ACTIVE).values_list("pk", flat=True).first()
            if cid:
                pks.append(cid)
    if pks:
        EmployeeIDCard.objects.filter(pk__in=pks).update(print_count=F("print_count") + 1, printed_at=now)


def build_id_card_context(
    employee, cfg, settings_obj=None, orientation=None, style=None, show_both_sides=None,
    card_record=None, request=None, accent_override=None, secondary_override=None, lang_override=None,
    color_rules=None,
):
    """Build normalized dict consumed by both HTML templates and PDF generator."""
    import re
    s = settings_obj or SystemSetting.get()
    ori, sty, both = resolve_card_options(cfg, orientation, style, show_both_sides)
    rule_p, rule_s, has_color_rule = resolve_colors_for_employee(employee, cfg, s, color_rules=color_rules)
    accent = accent_override if (accent_override and re.match(r"^#[0-9a-fA-F]{6}$", accent_override)) else rule_p
    secondary = secondary_override if (secondary_override and re.match(r"^#[0-9a-fA-F]{6}$", secondary_override)) else rule_s
    accent_rgb = _hex_to_rgb_floats(accent)
    secondary_rgb = _hex_to_rgb_floats(secondary)

    if lang_override in VALID_LANGUAGES:
        prev_lang = cfg.card_language
        cfg.card_language = lang_override
        labels = cfg.resolved_labels()
        cfg.card_language = prev_lang
    else:
        labels = cfg.resolved_labels()

    active_card = card_record
    if active_card is None:
        active_card = employee.id_cards.filter(status=EmployeeIDCard.STATUS_ACTIVE).order_by("-issued_date", "-id").first()

    validity_from = active_card.issued_date if active_card else (employee.join_date or timezone.localdate())
    valid_until = active_card.valid_until if (active_card and active_card.valid_until) else compute_valid_until(employee, cfg)
    if valid_until:
        if cfg.show_validity_range:
            validity_text = f"{validity_from:%d/%m/%Y} to {valid_until:%d/%m/%Y}"
        else:
            validity_text = f"{valid_until:%b %Y}"
    else:
        validity_text = ""

    verify_url = ""
    qr_svg_html = ""
    if cfg.show_qr_code and active_card and active_card.verify_token:
        path = reverse("verify_id_card", args=[active_card.verify_token])
        verify_url = request.build_absolute_uri(path) if request is not None else path
        qr_svg_html = qr_svg(verify_url)

    photo_mime = (employee.photo_type or "").lower()
    pdf_photo_unsupported = bool(employee.photo) and photo_mime not in ("image/png", "image/jpeg")

    company_logo_url = ""
    if s.company_logo and s.company_logo_type:
        ver = int(s.company_logo_updated_at.timestamp()) if s.company_logo_updated_at else 1
        company_logo_url = f"{reverse('company_logo')}?v={ver}"

    company_signature_url = ""
    if s.company_signature and s.company_signature_type:
        sver = int(s.company_signature_updated_at.timestamp()) if s.company_signature_updated_at else 1
        company_signature_url = f"{reverse('company_signature')}?v={sver}"

    org_name = (cfg.org_display_name or "").strip() or s.company_name
    org_tagline = (cfg.org_tagline or "").strip() or s.company_subtitle
    trust_name = (cfg.org_trust_name or "").strip()
    signatory_title = (cfg.signatory_label or "").strip() or (s.signatory_title or "Authorized Signatory")
    front_footer = (cfg.front_footer_text or "").strip()
    if not front_footer:
        parts = [p for p in [s.company_address, s.company_phone, s.company_email] if p]
        front_footer = " · ".join(p.replace("\n", ", ") for p in parts)

    contact_parts = [p for p in [s.company_phone, s.company_email] if p]
    sec_num = (cfg.secondary_contact_number or "").strip()
    phone_parts = [p for p in [employee.phone, sec_num] if p]
    phone_display = " / ".join(phone_parts)

    licence_no = ""
    if cfg.show_licence_no:
        lv = employee.licences_vehicles.filter(
            record_type=LicenceVehicle.RECORD_LICENCE, status=LicenceVehicle.STATUS_ACTIVE
        ).order_by("-issue_date", "-id").first()
        if lv:
            licence_no = lv.identifier

    barcode_svg_html = ""
    if cfg.show_barcode and employee.device_user_id:
        bar_col = "#ffffff" if sty == IDCardSettings.STYLE_DARK_HERO and cfg.barcode_position == "front" else "#111827"
        barcode_svg_html = code128_svg(employee.device_user_id, height=26, quiet=6, color=bar_col)

    name_scale = max(80, min(120, int(cfg.name_font_scale or 100)))

    has_non_latin = any(
        not _is_latin1(t)
        for t in (
            trust_name, org_name, org_tagline, cfg.card_title, signatory_title,
            front_footer, employee.name, *labels.values(),
        )
    )

    return {
        "employee": employee,
        "cfg": cfg,
        "labels": labels,
        "card_record": active_card,
        "card_serial": active_card.card_serial if active_card else "",
        "verify_url": verify_url,
        "qr_svg_html": qr_svg_html,
        "barcode_svg_html": barcode_svg_html,
        "barcode_position": cfg.barcode_position or "front",
        "licence_no": licence_no,
        "name_scale": name_scale,
        "has_color_rule": has_color_rule,
        "orientation": ori,
        "style": sty,
        "show_both_sides": both,
        "accent": accent,
        "accent_rgb": accent_rgb,
        "secondary": secondary,
        "secondary_rgb": secondary_rgb,
        "card_language": lang_override if lang_override in VALID_LANGUAGES else cfg.card_language,
        "card_title": (cfg.card_title or "EMPLOYEE ID CARD").strip(),
        "trust_name": trust_name,
        "company_name": org_name,
        "company_subtitle": org_tagline,
        "company_phone": s.company_phone,
        "company_email": s.company_email,
        "company_website": s.company_website,
        "company_address": s.company_address,
        "front_footer_text": front_footer,
        "company_contact_line": "  |  ".join(contact_parts),
        "signatory_title": signatory_title,
        "company_logo_url": company_logo_url,
        "company_signature_url": company_signature_url,
        "stamp_url": cfg.stamp_url if cfg.show_stamp else "",
        "stamp_position": cfg.stamp_position,
        "initials": initials_for(employee.name),
        "validity_from": validity_from,
        "valid_until": valid_until,
        "validity_text": validity_text,
        "phone_display": phone_display,
        "is_temp": employee.employment_type == Employee.TYPE_TEMPORARY,
        "show_temp_badge": bool(cfg.show_temp_badge and employee.employment_type == Employee.TYPE_TEMPORARY),
        "emergency_line": " · ".join(
            p for p in [employee.emergency_contact_name, employee.emergency_contact_phone] if p
        ),
        "back_note": (cfg.back_note or "").strip(),
        "pdf_photo_unsupported": pdf_photo_unsupported,
        "has_non_latin": has_non_latin,
        "missing_fields": employee_card_readiness(employee),
    }


@transaction.atomic
def issue_id_card(employee, user=None, *, valid_until=None, reissue_reason="", notes="", sync_asset=None, cfg=None):
    """Issue a new tracked EmployeeIDCard, replacing any prior active card and optionally syncing CompanyAsset."""
    settings_cfg = cfg or IDCardSettings.get()
    today = timezone.localdate()
    employee.id_cards.filter(status=EmployeeIDCard.STATUS_ACTIVE).update(
        status=EmployeeIDCard.STATUS_REPLACED, updated_at=timezone.now()
    )
    eff_valid = valid_until if valid_until is not None else compute_valid_until(employee, settings_cfg)
    serial = EmployeeIDCard.next_serial(today.year)
    card = EmployeeIDCard.objects.create(
        employee=employee,
        card_serial=serial,
        issued_date=today,
        valid_until=eff_valid,
        status=EmployeeIDCard.STATUS_ACTIVE,
        verify_token=EmployeeIDCard.generate_token(),
        reissue_reason=(reissue_reason or "").strip()[:160],
        notes=(notes or "").strip(),
        issued_by=user if (user is not None and getattr(user, "is_authenticated", False)) else None,
    )
    do_asset = settings_cfg.auto_create_asset if sync_asset is None else bool(sync_asset)
    if do_asset:
        asset, _ = CompanyAsset.objects.update_or_create(
            asset_tag=serial,
            defaults={
                "name": f"Employee ID Card ({employee.name})"[:120],
                "category": "id_card",
                "serial_number": str(employee.card_number or "")[:80],
                "assigned_to": employee,
                "assigned_date": today,
                "status": CompanyAsset.STATUS_ASSIGNED,
                "notes": (reissue_reason or "Issued via ID Cards module")[:500],
            },
        )
        card.asset = asset
        card.save(update_fields=["asset", "updated_at"])
    return card


@transaction.atomic
def update_id_card_status(card, new_status, note=""):
    """Mark an issued card as lost or revoked and retire its linked CompanyAsset if still assigned."""
    if new_status not in (EmployeeIDCard.STATUS_LOST, EmployeeIDCard.STATUS_REVOKED):
        raise ValueError("Invalid card status transition.")
    card.status = new_status
    if note:
        card.notes = (f"{card.notes}\n{note}" if card.notes else note).strip()
    card.save(update_fields=["status", "notes", "updated_at"])
    if card.asset_id and card.asset.status == CompanyAsset.STATUS_ASSIGNED:
        card.asset.status = CompanyAsset.STATUS_RETIRED
        suffix = f"ID card marked {new_status}" + (f": {note}" if note else "")
        card.asset.notes = (f"{card.asset.notes}\n{suffix}" if card.asset.notes else suffix).strip()
        card.asset.save(update_fields=["status", "notes", "updated_at"])
    return card


# ---------------------------------------------------------------- pure-Python PDF 1.4 drawing

def _char_width_pt(font_size, bold=False):
    return font_size * (0.56 if bold else 0.51)


def _fit_text(text, max_width_pt, font_size, bold=False):
    """Truncate text neatly to fit inside `max_width_pt`."""
    s = " ".join(str(text or "").split())
    if not s:
        return ""
    cw = _char_width_pt(font_size, bold=bold)
    max_chars = max(1, int(max_width_pt / cw))
    if len(s) <= max_chars:
        return s
    if max_chars <= 3:
        return s[:max_chars]
    return s[: max_chars - 1].rstrip() + "."


def _wrap_text(text, max_width_pt, font_size, max_lines=3, bold=False):
    s = " ".join(str(text or "").split())
    if not s:
        return []
    cw = _char_width_pt(font_size, bold=bold)
    width_chars = max(8, int(max_width_pt / cw))
    lines = textwrap.wrap(s, width=width_chars)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        if len(lines[-1]) > 2:
            lines[-1] = lines[-1][: max(1, width_chars - 1)].rstrip() + "."
    return lines


def _draw_text_left(cmds, x, y, text, font, size, rgb=(0.1, 0.12, 0.15)):
    r, g, b = rgb
    cmds.append(
        f"{r:.3f} {g:.3f} {b:.3f} rg BT /{font} {size:.2f} Tf {x:.2f} {y:.2f} Td ({_pdf_escape(text)}) Tj ET"
    )


def _draw_text_center(cmds, cx, y, text, font, size, rgb=(0.1, 0.12, 0.15)):
    est_w = len(str(text or "")) * _char_width_pt(size, bold=(font == "F2"))
    _draw_text_left(cmds, cx - est_w / 2.0, y, text, font, size, rgb)


def _rect_fill(cmds, x, y, w, h, rgb):
    r, g, b = rgb
    cmds.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")


def _rect_stroke(cmds, x, y, w, h, rgb=(0.78, 0.80, 0.82), line_w=0.5):
    r, g, b = rgb
    cmds.append(f"{r:.3f} {g:.3f} {b:.3f} RG {line_w:.2f} w {x:.2f} {y:.2f} {w:.2f} {h:.2f} re S")


def _draw_image_fit(cmds, img_name, xobj, box_x, box_y, box_w, box_h):
    """Draw an XObject centered inside `(box_x, box_y, box_w, box_h)` preserving aspect ratio."""
    iw, ih, _ = xobj
    if not iw or not ih:
        return
    scale = min(box_w / iw, box_h / ih)
    dw, dh = iw * scale, ih * scale
    dx = box_x + (box_w - dw) / 2.0
    dy = box_y + (box_h - dh) / 2.0
    cmds.append(f"q {dw:.2f} 0 0 {dh:.2f} {dx:.2f} {dy:.2f} cm /{img_name} Do Q")


def _draw_photo_box(cmds, x, y, w, h, photo_name, photo_xobj, initials, accent_rgb):
    _rect_fill(cmds, x, y, w, h, (0.94, 0.95, 0.96))
    if photo_xobj and photo_name:
        _draw_image_fit(cmds, photo_name, photo_xobj, x + 1, y + 1, w - 2, h - 2)
    else:
        _draw_text_center(cmds, x + w / 2.0, y + h / 2.0 - 6, initials, "F2", min(18, w * 0.34), accent_rgb)
    _rect_stroke(cmds, x, y, w, h, accent_rgb, line_w=0.9)


def _draw_card_front(cmds, ox, oy, cw, ch, ctx, logo_ref, photo_ref, sign_ref=None, stamp_ref=None):
    accent = ctx["accent_rgb"]
    secondary = ctx["secondary_rgb"]
    dark_text = (0.10, 0.13, 0.16)
    muted = (0.38, 0.42, 0.47)
    white = (1.0, 1.0, 1.0)
    emp = ctx["employee"]
    cfg = ctx["cfg"]
    labels = ctx["labels"]
    style = ctx["style"]
    is_portrait = ctx["orientation"] == IDCardSettings.ORIENTATION_PORTRAIT

    _rect_fill(cmds, ox, oy, cw, ch, white)
    _rect_stroke(cmds, ox, oy, cw, ch, (0.82, 0.84, 0.86), line_w=0.5)

    logo_name, logo_xobj = logo_ref if (logo_ref and cfg.show_logo) else (None, None)
    photo_name, photo_xobj = photo_ref if photo_ref else (None, None)
    sign_name, sign_xobj = sign_ref if (sign_ref and cfg.show_signature_front) else (None, None)
    stamp_name, stamp_xobj = stamp_ref if (stamp_ref and cfg.show_stamp) else (None, None)

    ftr_h = 16.0 if (cfg.show_front_footer and ctx["front_footer_text"]) else (11.0 if style in (IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_WAVE) else 7.0)
    hdr_is_dark = style in (
        IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_LANYARD, IDCardSettings.STYLE_WAVE,
        IDCardSettings.STYLE_GRADIENT, IDCardSettings.STYLE_GEOMETRIC, IDCardSettings.STYLE_BADGE_PILL,
        IDCardSettings.STYLE_DARK_HERO,
    )
    is_dark_card = style == IDCardSettings.STYLE_DARK_HERO
    body_text = white if is_dark_card else dark_text
    body_muted = (0.76, 0.80, 0.86) if is_dark_card else muted
    if is_dark_card:
        _rect_fill(cmds, ox, oy, cw, ch, accent)
        _rect_fill(cmds, ox, oy + ch - 4.0, cw, 4.0, secondary)
        _rect_fill(cmds, ox, oy, cw, 4.0, secondary)

    if is_portrait:
        hdr_h = 52.0 if ctx["trust_name"] else 46.0
        if style == IDCardSettings.STYLE_SIDEBAR:
            _rect_fill(cmds, ox, oy, 11.0, ch, accent)
            _rect_fill(cmds, ox + 11.0, oy, 2.5, ch, secondary)
            text_rgb, sub_rgb = dark_text, muted
            content_ox, content_w = ox + 16.0, cw - 20.0
            top_pad = 10.0
            hdr_h = 44.0
        else:
            content_ox, content_w = ox + 6.0, cw - 12.0
            if style == IDCardSettings.STYLE_MODERN:
                _rect_fill(cmds, ox, oy + ch - 5.5, cw, 5.5, accent)
                _rect_fill(cmds, ox, oy + ch - 7.5, cw, 2.0, secondary)
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, 0.7, (0.86, 0.88, 0.90))
                text_rgb, sub_rgb = dark_text, muted
                top_pad = 11.0
            elif style == IDCardSettings.STYLE_WAVE:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 3.0, cw, 3.0, secondary)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                _rect_fill(cmds, ox, oy + ftr_h, cw, 2.2, secondary)
                text_rgb, sub_rgb = white, (0.94, 0.96, 1.0)
                top_pad = 9.0
            elif style == IDCardSettings.STYLE_GRADIENT:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw / 2.0, hdr_h, accent)
                _rect_fill(cmds, ox + cw / 2.0, oy + ch - hdr_h, cw / 2.0, hdr_h, secondary)
                _rect_fill(cmds, ox, oy, cw, 5.0, accent)
                text_rgb, sub_rgb = white, (0.95, 0.97, 1.0)
                top_pad = 10.0
            elif style == IDCardSettings.STYLE_DARK_HERO:
                text_rgb, sub_rgb = white, (0.88, 0.91, 0.95)
                top_pad = 10.0
            elif style == IDCardSettings.STYLE_CORNER_FRAME:
                _rect_fill(cmds, ox, oy + ch - 3.5, cw * 0.55, 3.5, accent)
                _rect_fill(cmds, ox, oy + ch - ch * 0.30, 3.5, ch * 0.30, accent)
                _rect_fill(cmds, ox + cw - cw * 0.55, oy, cw * 0.55, 3.5, secondary)
                _rect_fill(cmds, ox + cw - 3.5, oy, 3.5, ch * 0.30, secondary)
                text_rgb, sub_rgb = dark_text, muted
                top_pad = 10.0
            elif style == IDCardSettings.STYLE_GEOMETRIC:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 3.5, cw * 0.65, 3.5, secondary)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                _rect_fill(cmds, ox + cw * 0.45, oy + ftr_h, cw * 0.55, 2.5, secondary)
                text_rgb, sub_rgb = white, (0.94, 0.96, 1.0)
                top_pad = 9.0
            elif style == IDCardSettings.STYLE_BADGE_PILL:
                _rect_fill(cmds, ox, oy + ch - (hdr_h + 28.0), cw, hdr_h + 28.0, accent)
                _rect_fill(cmds, ox, oy + ch - (hdr_h + 30.5), cw, 2.5, secondary)
                _rect_fill(cmds, ox, oy, cw, 5.5, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 1.0)
                top_pad = 9.0
            elif style == IDCardSettings.STYLE_LANYARD:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox + cw / 2 - 14, oy + ch - 10, 28, 4.5, white)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 2.0, cw, 2.0, secondary)
                _rect_fill(cmds, ox, oy, cw, 6.0, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 0.92)
                top_pad = 17.0
            else:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 0.92)
                top_pad = 10.0

        # Trust / Logo / Company name
        tx = content_ox + 2
        tw = content_w - 4
        if logo_xobj:
            _draw_image_fit(cmds, logo_name, logo_xobj, content_ox + 1, oy + ch - top_pad - 23, 21, 21)
            tx = content_ox + 25
            tw = content_w - 27
        ty = oy + ch - top_pad - 6.5
        if ctx["trust_name"]:
            _draw_text_left(cmds, tx, ty, _fit_text(ctx["trust_name"], tw, 5.0, True), "F2", 5.0, sub_rgb)
            ty -= 8.0
        _draw_text_left(cmds, tx, ty, _fit_text(ctx["company_name"], tw, 8.6, True), "F2", 8.6, text_rgb)
        ty -= 7.2
        if ctx["company_subtitle"]:
            _draw_text_left(cmds, tx, ty, _fit_text(ctx["company_subtitle"], tw, 5.2), "F1", 5.2, sub_rgb)
        _draw_text_center(
            cmds, content_ox + content_w / 2.0, oy + ch - hdr_h + 3.8,
            _fit_text(ctx["card_title"], content_w - 8, 5.5, True), "F2", 5.5,
            sub_rgb if hdr_is_dark else accent,
        )

        # Photo centered
        pw, ph = 52.0, 62.0
        px = content_ox + (content_w - pw) / 2.0
        py = oy + ch - hdr_h - 8.5 - ph
        _draw_photo_box(cmds, px, py, pw, ph, photo_name, photo_xobj, ctx["initials"], accent)
        if stamp_xobj and cfg.stamp_position == IDCardSettings.STAMP_PHOTO:
            _draw_image_fit(cmds, stamp_name, stamp_xobj, px + pw - 16, py - 5, 22, 22)

        y = py - 11.0
        if ctx["show_temp_badge"]:
            _rect_fill(cmds, content_ox + content_w / 2 - 24, y + 7.5, 48, 8.8, secondary)
            _draw_text_center(cmds, content_ox + content_w / 2.0, y + 9.6, labels["temp_pill"], "F2", 4.9, white)
            y -= 2.5

        _draw_text_center(cmds, content_ox + content_w / 2.0, y, _fit_text(emp.name, content_w - 8, 9.2, True), "F2", 9.2, body_text)
        y -= 9.5
        if cfg.show_designation and emp.designation_id:
            if style == IDCardSettings.STYLE_BADGE_PILL:
                pill_w = min(content_w - 16, max(44.0, len(emp.designation.name) * 4.2 + 12.0))
                _rect_fill(cmds, content_ox + (content_w - pill_w) / 2.0, y - 2.2, pill_w, 9.5, secondary)
                _draw_text_center(cmds, content_ox + content_w / 2.0, y + 0.5, _fit_text(emp.designation.name, pill_w - 6, 5.8, True), "F2", 5.8, white)
            else:
                _draw_text_center(cmds, content_ox + content_w / 2.0, y, _fit_text(emp.designation.name, content_w - 10, 6.5, True), "F2", 6.5, secondary if is_dark_card else accent)
            y -= 9.0

        _rect_fill(cmds, content_ox + 8, y + 2.5, content_w - 16, 0.5, (0.30, 0.36, 0.44) if is_dark_card else (0.86, 0.88, 0.90))
        y -= 5.8

        rows = [(labels["emp_id"], emp.device_user_id)]
        if cfg.show_department and emp.department_id:
            rows.append((labels["department"], emp.department.name))
        if cfg.show_branch and emp.location_id:
            rows.append((labels["branch"], emp.location.name))
        if cfg.show_blood_group and emp.blood_group:
            rows.append((labels["blood_group"], emp.blood_group))
        if cfg.show_phone and ctx["phone_display"]:
            rows.append((labels["phone"], ctx["phone_display"]))
        if cfg.show_join_date and emp.join_date:
            rows.append((labels["join_date"], emp.join_date.strftime("%d %b %Y")))
        if ctx["validity_text"]:
            rows.append((labels["validity"], ctx["validity_text"]))
        if ctx.get("licence_no"):
            rows.append(("Reg No.", ctx["licence_no"]))

        sig_reserve = 22.0 if sign_xobj else (14.0 if cfg.show_signature_front else 0.0)
        bar_reserve = 12.0 if (cfg.show_barcode and cfg.barcode_position == "front") else 0.0
        for label, val in rows:
            if y < oy + ftr_h + sig_reserve + bar_reserve + 3:
                break
            _draw_text_left(cmds, content_ox + 5, y, _fit_text(label, 38, 5.2, True), "F2", 5.2, body_muted)
            _draw_text_left(
                cmds, content_ox + 42, y,
                _fit_text(val, content_w - 46, 5.9, label == labels["emp_id"]),
                "F2" if label in (labels["emp_id"], labels["blood_group"]) else "F1", 5.9,
                (0.99, 0.45, 0.45) if (is_dark_card and label == labels["blood_group"]) else ((0.72, 0.11, 0.11) if label == labels["blood_group"] else body_text),
            )
            y -= 8.4

        if cfg.show_barcode and cfg.barcode_position == "front":
            draw_code128_pdf(
                cmds, emp.device_user_id, content_ox + 10, oy + ftr_h + sig_reserve + 2.0,
                content_w - 20, 10.0, rgb=white if is_dark_card else (0.08, 0.10, 0.12),
            )

        if cfg.show_signature_front:
            sy = oy + ftr_h + 4.0
            if sign_xobj:
                _draw_image_fit(cmds, sign_name, sign_xobj, content_ox + 5, sy + 6, 46, 13)
            _draw_text_left(cmds, content_ox + 5, sy, _fit_text(ctx["signatory_title"], content_w - 28, 4.8, True), "F2", 4.8, muted)
            if stamp_xobj and cfg.stamp_position == IDCardSettings.STAMP_SIGNATURE:
                _draw_image_fit(cmds, stamp_name, stamp_xobj, content_ox + content_w - 24, sy, 20, 20)

        if cfg.show_front_footer and ctx["front_footer_text"]:
            ft_bg = accent if style in (IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_WAVE) else (0.96, 0.97, 0.98)
            ft_fg = white if style in (IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_WAVE) else muted
            _rect_fill(cmds, ox + (13.5 if style == IDCardSettings.STYLE_SIDEBAR else 0), oy, cw - (13.5 if style == IDCardSettings.STYLE_SIDEBAR else 0), ftr_h, ft_bg)
            for idx, ln in enumerate(_wrap_text(ctx["front_footer_text"], content_w - 4, 4.4, max_lines=2)):
                _draw_text_center(cmds, content_ox + content_w / 2.0, oy + ftr_h - 6.5 - idx * 5.6, ln, "F1", 4.4, ft_fg)
    else:
        # LANDSCAPE (242.65 x 153.01 pt)
        hdr_h = 38.0 if ctx["trust_name"] else 34.0
        if style == IDCardSettings.STYLE_SIDEBAR:
            _rect_fill(cmds, ox, oy, 13.0, ch, accent)
            _rect_fill(cmds, ox + 13.0, oy, 2.5, ch, secondary)
            text_rgb, sub_rgb = dark_text, muted
            content_ox, content_w = ox + 18.0, cw - 22.0
            hdr_h = 34.0
        else:
            content_ox, content_w = ox + 6.0, cw - 12.0
            if style == IDCardSettings.STYLE_MODERN:
                _rect_fill(cmds, ox, oy + ch - 5.0, cw, 5.0, accent)
                _rect_fill(cmds, ox, oy + ch - 6.8, cw, 1.8, secondary)
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, 0.7, (0.86, 0.88, 0.90))
                text_rgb, sub_rgb = dark_text, muted
            elif style == IDCardSettings.STYLE_WAVE:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 2.5, cw, 2.5, secondary)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                _rect_fill(cmds, ox, oy + ftr_h, cw, 2.0, secondary)
                text_rgb, sub_rgb = white, (0.94, 0.96, 1.0)
            elif style == IDCardSettings.STYLE_GRADIENT:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw / 2.0, hdr_h, accent)
                _rect_fill(cmds, ox + cw / 2.0, oy + ch - hdr_h, cw / 2.0, hdr_h, secondary)
                _rect_fill(cmds, ox, oy, cw, 4.5, accent)
                text_rgb, sub_rgb = white, (0.95, 0.97, 1.0)
            elif style == IDCardSettings.STYLE_DARK_HERO:
                text_rgb, sub_rgb = white, (0.88, 0.91, 0.95)
            elif style == IDCardSettings.STYLE_CORNER_FRAME:
                _rect_fill(cmds, ox, oy + ch - 3.5, cw * 0.45, 3.5, accent)
                _rect_fill(cmds, ox, oy + ch - ch * 0.40, 3.5, ch * 0.40, accent)
                _rect_fill(cmds, ox + cw - cw * 0.45, oy, cw * 0.45, 3.5, secondary)
                _rect_fill(cmds, ox + cw - 3.5, oy, 3.5, ch * 0.40, secondary)
                text_rgb, sub_rgb = dark_text, muted
            elif style == IDCardSettings.STYLE_GEOMETRIC:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 2.5, cw * 0.65, 2.5, secondary)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                _rect_fill(cmds, ox + cw * 0.45, oy + ftr_h, cw * 0.55, 2.0, secondary)
                text_rgb, sub_rgb = white, (0.94, 0.96, 1.0)
            elif style == IDCardSettings.STYLE_BADGE_PILL:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 2.5, cw, 2.5, secondary)
                _rect_fill(cmds, ox, oy, cw, 5.0, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 1.0)
            elif style == IDCardSettings.STYLE_LANYARD:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox + cw / 2 - 14, oy + ch - 7.5, 28, 3.6, white)
                _rect_fill(cmds, ox, oy + ch - hdr_h - 2.0, cw, 2.0, secondary)
                _rect_fill(cmds, ox, oy, cw, 5.0, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 0.92)
            else:
                _rect_fill(cmds, ox, oy + ch - hdr_h, cw, hdr_h, accent)
                _rect_fill(cmds, ox, oy, cw, ftr_h, accent)
                text_rgb, sub_rgb = white, (0.92, 0.96, 0.92)

        tx = content_ox + 6
        tw = content_w - 76
        if logo_xobj:
            _draw_image_fit(cmds, logo_name, logo_xobj, content_ox + 4, oy + ch - hdr_h + 6, 22, 22)
            tx = content_ox + 30
            tw = content_w - 100
        ty = oy + ch - 11.0
        if ctx["trust_name"]:
            _draw_text_left(cmds, tx, ty, _fit_text(ctx["trust_name"], tw, 5.2, True), "F2", 5.2, sub_rgb)
            ty -= 9.0
        _draw_text_left(cmds, tx, ty, _fit_text(ctx["company_name"], tw, 9.8, True), "F2", 9.8, text_rgb)
        ty -= 7.8
        if ctx["company_subtitle"]:
            _draw_text_left(cmds, tx, ty, _fit_text(ctx["company_subtitle"], tw, 5.5), "F1", 5.5, sub_rgb)
        _draw_text_left(
            cmds, ox + cw - 70, oy + ch - hdr_h + 13,
            _fit_text(ctx["card_title"], 62, 5.4, True), "F2", 5.4,
            sub_rgb if hdr_is_dark else accent,
        )

        # Photo left
        pw, ph = 56.0, 68.0
        px, py = content_ox + 5.0, oy + ch - hdr_h - 10.0 - ph
        _draw_photo_box(cmds, px, py, pw, ph, photo_name, photo_xobj, ctx["initials"], accent)
        if stamp_xobj and cfg.stamp_position == IDCardSettings.STAMP_PHOTO:
            _draw_image_fit(cmds, stamp_name, stamp_xobj, px + pw - 16, py - 5, 22, 22)
        if ctx["show_temp_badge"]:
            _rect_fill(cmds, px, py - 10.5, pw, 8.8, secondary)
            _draw_text_center(cmds, px + pw / 2.0, py - 8.2, labels["temp_pill"], "F2", 4.8, white)

        # Details right
        rx = px + pw + 10.0
        rw = content_ox + content_w - rx - 4.0
        y = oy + ch - hdr_h - 15.0
        _draw_text_left(cmds, rx, y, _fit_text(emp.name, rw, 10.4, True), "F2", 10.4, body_text)
        y -= 9.8
        if cfg.show_designation and emp.designation_id:
            if style == IDCardSettings.STYLE_BADGE_PILL:
                pill_w = min(rw, max(44.0, len(emp.designation.name) * 4.2 + 12.0))
                _rect_fill(cmds, rx, y - 2.2, pill_w, 9.5, secondary)
                _draw_text_left(cmds, rx + 5, y + 0.5, _fit_text(emp.designation.name, pill_w - 8, 6.0, True), "F2", 6.0, white)
            else:
                _draw_text_left(cmds, rx, y, _fit_text(emp.designation.name, rw, 7.2, True), "F2", 7.2, secondary if is_dark_card else accent)
            y -= 9.2

        _rect_fill(cmds, rx, y + 2.8, rw, 0.5, (0.30, 0.36, 0.44) if is_dark_card else (0.86, 0.88, 0.90))
        y -= 5.8

        rows = [(labels["emp_id"], emp.device_user_id)]
        if cfg.show_department and emp.department_id:
            rows.append((labels["department"], emp.department.name))
        if cfg.show_branch and emp.location_id:
            rows.append((labels["branch"], emp.location.name))
        if cfg.show_blood_group and emp.blood_group:
            rows.append((labels["blood_group"], emp.blood_group))
        if cfg.show_phone and ctx["phone_display"]:
            rows.append((labels["phone"], ctx["phone_display"]))
        if cfg.show_join_date and emp.join_date:
            rows.append((labels["join_date"], emp.join_date.strftime("%d %b %Y")))
        if ctx["validity_text"]:
            rows.append((labels["validity"], ctx["validity_text"]))
        if ctx.get("licence_no"):
            rows.append(("Reg No.", ctx["licence_no"]))

        sig_reserve = 16.0 if cfg.show_signature_front else 0.0
        bar_reserve = 11.0 if (cfg.show_barcode and cfg.barcode_position == "front") else 0.0
        for label, val in rows:
            if y < oy + ftr_h + sig_reserve + bar_reserve + 2:
                break
            _draw_text_left(cmds, rx, y, _fit_text(label, 42, 5.4, True), "F2", 5.4, body_muted)
            _draw_text_left(
                cmds, rx + 42, y,
                _fit_text(val, rw - 42, 6.4, label == labels["emp_id"]),
                "F2" if label in (labels["emp_id"], labels["blood_group"]) else "F1", 6.4,
                (0.99, 0.45, 0.45) if (is_dark_card and label == labels["blood_group"]) else ((0.72, 0.11, 0.11) if label == labels["blood_group"] else body_text),
            )
            y -= 8.8

        if cfg.show_barcode and cfg.barcode_position == "front":
            draw_code128_pdf(
                cmds, emp.device_user_id, rx, oy + ftr_h + sig_reserve + 1.5,
                min(rw, 110.0), 9.0, rgb=white if is_dark_card else (0.08, 0.10, 0.12),
            )

        if cfg.show_signature_front:
            sy = oy + ftr_h + 3.5
            _draw_text_left(cmds, rx, sy + 1.0, _fit_text(f"{ctx['signatory_title']}:", 72, 5.0, True), "F2", 5.0, muted)
            if sign_xobj:
                _draw_image_fit(cmds, sign_name, sign_xobj, rx + 58, sy - 1, 52, 13)
            if stamp_xobj and cfg.stamp_position == IDCardSettings.STAMP_SIGNATURE:
                _draw_image_fit(cmds, stamp_name, stamp_xobj, ox + cw - 28, sy - 2, 20, 20)

        if cfg.show_front_footer and ctx["front_footer_text"]:
            ft_bg = accent if style in (IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_WAVE) else (0.96, 0.97, 0.98)
            ft_fg = white if style in (IDCardSettings.STYLE_CLASSIC, IDCardSettings.STYLE_WAVE) else muted
            _rect_fill(cmds, ox + (15.5 if style == IDCardSettings.STYLE_SIDEBAR else 0), oy, cw - (15.5 if style == IDCardSettings.STYLE_SIDEBAR else 0), ftr_h, ft_bg)
            for idx, ln in enumerate(_wrap_text(ctx["front_footer_text"], content_w - 8, 4.8, max_lines=2)):
                _draw_text_center(cmds, content_ox + content_w / 2.0, oy + ftr_h - 6.8 - idx * 5.8, ln, "F1", 4.8, ft_fg)


def _draw_card_back(cmds, ox, oy, cw, ch, ctx, sign_ref):
    accent = ctx["accent_rgb"]
    secondary = ctx["secondary_rgb"]
    style = ctx["style"]
    is_dark = style == IDCardSettings.STYLE_DARK_HERO
    dark_text = (1.0, 1.0, 1.0) if is_dark else (0.10, 0.13, 0.16)
    muted = (0.76, 0.80, 0.86) if is_dark else (0.38, 0.42, 0.47)
    lbl_rgb = secondary if is_dark else accent
    white = (1.0, 1.0, 1.0)
    emp = ctx["employee"]
    cfg = ctx["cfg"]
    is_portrait = ctx["orientation"] == IDCardSettings.ORIENTATION_PORTRAIT

    _rect_fill(cmds, ox, oy, cw, ch, accent if is_dark else white)
    _rect_stroke(cmds, ox, oy, cw, ch, (0.82, 0.84, 0.86), line_w=0.5)
    if style == IDCardSettings.STYLE_SIDEBAR:
        _rect_fill(cmds, ox, oy, 7.0, ch, accent)
        _rect_fill(cmds, ox + 7.0, oy, 2.0, ch, secondary)
    elif style == IDCardSettings.STYLE_CORNER_FRAME:
        _rect_fill(cmds, ox, oy + ch - 3.0, cw * 0.45, 3.0, accent)
        _rect_fill(cmds, ox, oy + ch - 18.0, 3.0, 18.0, accent)
        _rect_fill(cmds, ox + cw * 0.55, oy, cw * 0.45, 3.0, secondary)
        _rect_fill(cmds, ox + cw - 3.0, oy, 3.0, 18.0, secondary)
    elif style == IDCardSettings.STYLE_GRADIENT:
        _rect_fill(cmds, ox, oy + ch - 18, cw / 2.0, 18, accent)
        _rect_fill(cmds, ox + cw / 2.0, oy + ch - 18, cw / 2.0, 18, secondary)
    else:
        _rect_fill(cmds, ox, oy + ch - 18, cw, 18, (0.10, 0.14, 0.22) if is_dark else accent)
        _rect_fill(cmds, ox, oy + ch - 20.5, cw, 2.5, secondary)
    hdr_fg = accent if style == IDCardSettings.STYLE_CORNER_FRAME else white
    _draw_text_center(cmds, ox + cw / 2.0, oy + ch - 12, _fit_text(ctx["company_name"], cw - 16, 7.0, True), "F2", 7.0, hdr_fg)
    _rect_fill(cmds, ox, oy, cw, 4.5, secondary if is_dark else accent)

    pad = 13.0 if style == IDCardSettings.STYLE_SIDEBAR else 11.0
    w_in = cw - pad * 2
    y = oy + ch - 30.0
    line_h = 8.4 if is_portrait else 8.8
    fs = 6.2 if is_portrait else 6.6

    if cfg.show_emergency_contact and ctx["emergency_line"]:
        _draw_text_left(cmds, ox + pad, y, "EMERGENCY CONTACT", "F2", 5.4, lbl_rgb)
        y -= 8.0
        for ln in _wrap_text(ctx["emergency_line"], w_in, fs, max_lines=2, bold=True):
            _draw_text_left(cmds, ox + pad, y, ln, "F2", fs, dark_text)
            y -= line_h
        y -= 4.0

    if cfg.show_blood_group and emp.blood_group:
        _draw_text_left(cmds, ox + pad, y, "BLOOD GROUP", "F2", 5.4, lbl_rgb)
        _draw_text_left(cmds, ox + pad + 56, y, emp.blood_group, "F2", 7.2, (0.99, 0.45, 0.45) if is_dark else (0.72, 0.11, 0.11))
        y -= 11.0

    if cfg.show_rfid_number and emp.card_number:
        _draw_text_left(cmds, ox + pad, y, "CARD / RFID NO.", "F2", 5.4, lbl_rgb)
        _draw_text_left(cmds, ox + pad + 62, y, str(emp.card_number), "F1", fs, dark_text)
        y -= 11.0

    if cfg.show_address and emp.address:
        _draw_text_left(cmds, ox + pad, y, "EMPLOYEE ADDRESS", "F2", 5.4, lbl_rgb)
        y -= 7.8
        for ln in _wrap_text(emp.address, w_in, 5.8, max_lines=3 if is_portrait else 2):
            _draw_text_left(cmds, ox + pad, y, ln, "F1", 5.8, dark_text)
            y -= 7.4
        y -= 3.5

    if ctx["back_note"] and y > oy + 58:
        _rect_fill(cmds, ox + pad, y + 3, w_in, 0.5, (0.35, 0.40, 0.48) if is_dark else (0.86, 0.88, 0.90))
        y -= 6.5
        for ln in _wrap_text(ctx["back_note"], w_in, 5.4, max_lines=3 if is_portrait else 2):
            _draw_text_left(cmds, ox + pad, y, ln, "F1", 5.4, muted)
            y -= 6.8

    if cfg.show_barcode and cfg.barcode_position == "back":
        draw_code128_pdf(
            cmds, emp.device_user_id, ox + pad, oy + (66.0 if is_portrait else 56.0),
            w_in, 12.0, rgb=white if is_dark else (0.08, 0.10, 0.12),
        )

    # Authorized signature block near bottom (with QR verification code on right if enabled)
    has_qr = bool(cfg.show_qr_code and ctx.get("verify_url"))
    sign_y = oy + (34.0 if is_portrait else 26.0)
    sign_name, sign_xobj = sign_ref if (sign_ref and cfg.show_signature) else (None, None)
    sign_max_w = (w_in - 44.0) if has_qr else w_in
    if sign_xobj:
        _draw_image_fit(cmds, sign_name, sign_xobj, ox + pad, sign_y + 7, min(72, sign_max_w), 20)
    else:
        _rect_fill(cmds, ox + pad, sign_y + 8, min(64, sign_max_w), 0.5, (0.65, 0.68, 0.72))
    _draw_text_left(cmds, ox + pad, sign_y, _fit_text(ctx["signatory_title"], sign_max_w, 5.5, True), "F2", 5.5, dark_text)
    if ctx.get("card_serial"):
        _draw_text_left(cmds, ox + pad, sign_y - 6.8, _fit_text(ctx["card_serial"], sign_max_w, 4.6), "F1", 4.6, muted)

    if has_qr:
        qr_sz = 36.0 if is_portrait else 38.0
        qx = ox + cw - pad - qr_sz
        qy = oy + (26.0 if is_portrait else 22.0)
        draw_qr_pdf(cmds, ctx["verify_url"], qx, qy, qr_sz, border=2)
        _rect_stroke(cmds, qx, qy, qr_sz, qr_sz, (0.85, 0.87, 0.90), line_w=0.4)
        _draw_text_center(cmds, qx + qr_sz / 2.0, qy - 5.2, "SCAN TO VERIFY", "F2", 3.9, muted)

    # Organization footer contact
    org_y = oy + 18.0 if is_portrait else oy + 15.0
    if ctx["company_contact_line"]:
        _draw_text_left(cmds, ox + pad, org_y, _fit_text(ctx["company_contact_line"], w_in, 5.0), "F1", 5.0, muted)
        org_y -= 6.4
    if ctx["company_address"]:
        _draw_text_left(cmds, ox + pad, org_y, _fit_text(ctx["company_address"], w_in, 4.9), "F1", 4.9, muted)


def _draw_crop_marks(cmds, x, y, w, h, length=5.0, gap=2.0):
    cmds.append("0.65 0.67 0.70 RG 0.35 w")
    # Bottom-left
    cmds.append(f"{x - gap - length:.2f} {y:.2f} m {x - gap:.2f} {y:.2f} l S")
    cmds.append(f"{x:.2f} {y - gap - length:.2f} m {x:.2f} {y - gap:.2f} l S")
    # Bottom-right
    cmds.append(f"{x + w + gap:.2f} {y:.2f} m {x + w + gap + length:.2f} {y:.2f} l S")
    cmds.append(f"{x + w:.2f} {y - gap - length:.2f} m {x + w:.2f} {y - gap:.2f} l S")
    # Top-left
    cmds.append(f"{x - gap - length:.2f} {y + h:.2f} m {x - gap:.2f} {y + h:.2f} l S")
    cmds.append(f"{x:.2f} {y + h + gap:.2f} m {x:.2f} {y + h + gap + length:.2f} l S")
    # Top-right
    cmds.append(f"{x + w + gap:.2f} {y + h:.2f} m {x + w + gap + length:.2f} {y + h:.2f} l S")
    cmds.append(f"{x + w:.2f} {y + h + gap:.2f} m {x + w:.2f} {y + h + gap + length:.2f} l S")


def _assemble_pdf(pages_spec, extra_xobjs):
    """Assemble PDF 1.4 bytes. `pages_spec` is list of `(page_w, page_h, stream_str, used_img_dict)`."""
    objects = [None] * (4 + len(pages_spec) * 2)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    page_refs = " ".join(f"{5 + i * 2} 0 R" for i in range(len(pages_spec)))
    objects[1] = f"<< /Type /Pages /Kids [{page_refs}] /Count {len(pages_spec)} >>".encode("ascii")
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"

    next_id = 5 + len(pages_spec) * 2
    img_ids = {}
    extra_objs = []
    for name, (_, _, obj_bytes) in extra_xobjs.items():
        img_ids[name] = next_id
        extra_objs.append(obj_bytes)
        next_id += 1

    for i, (pw, ph, stream_str, used_imgs) in enumerate(pages_spec):
        page_num = 5 + i * 2
        content_num = page_num + 1
        stream_bytes = stream_str.encode("latin-1", "replace")
        xobj_refs = [f"/{n} {img_ids[n]} 0 R" for n in used_imgs if n in img_ids]
        xobj_dict = f"/XObject << {' '.join(xobj_refs)} >>" if xobj_refs else ""
        objects[page_num - 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pw:.2f} {ph:.2f}] "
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


def _card_dims_pt(orientation):
    if orientation == IDCardSettings.ORIENTATION_PORTRAIT:
        return CR80_SHORT_MM * MM_TO_PT, CR80_LONG_MM * MM_TO_PT
    return CR80_LONG_MM * MM_TO_PT, CR80_SHORT_MM * MM_TO_PT


def build_single_id_card_pdf(
    employee, cfg, settings_obj=None, orientation=None, style=None, show_both_sides=None,
    card_record=None, request=None, accent_override=None, secondary_override=None, lang_override=None,
):
    """Build a CR80-sized PDF 1.4 (1 page front-only, or 2 pages front + back) for one employee."""
    s = settings_obj or SystemSetting.get()
    ctx = build_id_card_context(
        employee, cfg, settings_obj=s, orientation=orientation, style=style, show_both_sides=show_both_sides,
        card_record=card_record, request=request, accent_override=accent_override,
        secondary_override=secondary_override, lang_override=lang_override,
    )
    cw, ch = _card_dims_pt(ctx["orientation"])

    all_xobjs = {}
    logo_ref = None
    if cfg.show_logo:
        logo_xobj = pdf_image_xobject(s.company_logo, s.company_logo_type)
        if logo_xobj:
            all_xobjs["ImLogo"] = logo_xobj
            logo_ref = ("ImLogo", logo_xobj)

    photo_ref = None
    photo_xobj = pdf_image_xobject(employee.photo, employee.photo_type)
    if photo_xobj:
        all_xobjs["ImP0"] = photo_xobj
        photo_ref = ("ImP0", photo_xobj)

    sign_ref = None
    if cfg.show_signature or cfg.show_signature_front:
        sign_xobj = pdf_image_xobject(s.company_signature, s.company_signature_type)
        if sign_xobj:
            all_xobjs["ImSign"] = sign_xobj
            sign_ref = ("ImSign", sign_xobj)

    stamp_ref = None
    if cfg.show_stamp:
        stamp_xobj = pdf_image_xobject(cfg.stamp_image, cfg.stamp_image_type)
        if stamp_xobj:
            all_xobjs["ImStamp"] = stamp_xobj
            stamp_ref = ("ImStamp", stamp_xobj)

    front_cmds = []
    _draw_card_front(front_cmds, 0, 0, cw, ch, ctx, logo_ref, photo_ref, sign_ref=sign_ref, stamp_ref=stamp_ref)
    front_used = [n for n in ("ImLogo", "ImP0", "ImSign", "ImStamp") if n in all_xobjs]
    pages = [(cw, ch, "\n".join(front_cmds), front_used)]

    if ctx["show_both_sides"]:
        back_cmds = []
        _draw_card_back(back_cmds, 0, 0, cw, ch, ctx, sign_ref)
        back_used = ["ImSign"] if "ImSign" in all_xobjs else []
        pages.append((cw, ch, "\n".join(back_cmds), back_used))

    return _assemble_pdf(pages, all_xobjs)


def build_bulk_id_cards_pdf(
    employees, cfg, settings_obj=None, orientation=None, style=None, show_both_sides=None, request=None,
):
    """Tile CR80 cards onto A4 pages with crop marks (duplex-mirrored back pages if enabled)."""
    s = settings_obj or SystemSetting.get()
    ori, sty, both = resolve_card_options(cfg, orientation, style, show_both_sides)
    cw, ch = _card_dims_pt(ori)

    if ori == IDCardSettings.ORIENTATION_PORTRAIT:
        cols, rows = 3, 3
        gap_x, gap_y = 14.0, 12.0
    else:
        cols, rows = 2, 4
        gap_x, gap_y = 18.0, 14.0

    per_page = cols * rows
    grid_w = cols * cw + (cols - 1) * gap_x
    grid_h = rows * ch + (rows - 1) * gap_y
    margin_x = (A4_W_PT - grid_w) / 2.0
    margin_y = (A4_H_PT - grid_h) / 2.0

    all_xobjs = {}
    logo_ref = None
    if cfg.show_logo:
        logo_xobj = pdf_image_xobject(s.company_logo, s.company_logo_type)
        if logo_xobj:
            all_xobjs["ImLogo"] = logo_xobj
            logo_ref = ("ImLogo", logo_xobj)

    sign_ref = None
    if cfg.show_signature or cfg.show_signature_front:
        sign_xobj = pdf_image_xobject(s.company_signature, s.company_signature_type)
        if sign_xobj:
            all_xobjs["ImSign"] = sign_xobj
            sign_ref = ("ImSign", sign_xobj)

    stamp_ref = None
    if cfg.show_stamp:
        stamp_xobj = pdf_image_xobject(cfg.stamp_image, cfg.stamp_image_type)
        if stamp_xobj:
            all_xobjs["ImStamp"] = stamp_xobj
            stamp_ref = ("ImStamp", stamp_xobj)

    employees = list(employees)
    pages = []
    for chunk_idx in range(0, len(employees), per_page):
        chunk = employees[chunk_idx: chunk_idx + per_page]
        front_cmds = []
        front_used = [n for n in ("ImLogo", "ImSign", "ImStamp") if n in all_xobjs]
        ctxs = []

        # Front sheet
        for i, emp in enumerate(chunk):
            r = i // cols
            c = i % cols
            ox = margin_x + c * (cw + gap_x)
            oy = A4_H_PT - margin_y - (r + 1) * ch - r * gap_y
            ctx = build_id_card_context(
                emp, cfg, settings_obj=s, orientation=ori, style=sty, show_both_sides=both, request=request
            )
            ctxs.append((r, c, ctx))
            photo_ref = None
            photo_xobj = pdf_image_xobject(emp.photo, emp.photo_type)
            if photo_xobj:
                pname = f"ImP{emp.pk}"
                if pname not in all_xobjs:
                    all_xobjs[pname] = photo_xobj
                photo_ref = (pname, photo_xobj)
                if pname not in front_used:
                    front_used.append(pname)
            _draw_card_front(front_cmds, ox, oy, cw, ch, ctx, logo_ref, photo_ref, sign_ref=sign_ref, stamp_ref=stamp_ref)
            _draw_crop_marks(front_cmds, ox, oy, cw, ch)

        pages.append((A4_W_PT, A4_H_PT, "\n".join(front_cmds), front_used))

        # Back sheet (mirrored columns for duplex flip on long edge + printer calibration offset)
        if both:
            back_cmds = []
            dx_pt = float(getattr(cfg, "duplex_offset_x_mm", 0.0) or 0.0) * MM_TO_PT
            dy_pt = float(getattr(cfg, "duplex_offset_y_mm", 0.0) or 0.0) * MM_TO_PT
            for r, c, ctx in ctxs:
                mc = (cols - 1) - c
                ox = margin_x + mc * (cw + gap_x) + dx_pt
                oy = A4_H_PT - margin_y - (r + 1) * ch - r * gap_y - dy_pt
                _draw_card_back(back_cmds, ox, oy, cw, ch, ctx, sign_ref)
                _draw_crop_marks(back_cmds, ox, oy, cw, ch)
            back_used = ["ImSign"] if "ImSign" in all_xobjs else []
            pages.append((A4_W_PT, A4_H_PT, "\n".join(back_cmds), back_used))

    return _assemble_pdf(pages, all_xobjs)


def single_id_card_pdf_response(
    employee, cfg, orientation=None, style=None, show_both_sides=None, card_record=None, request=None,
    accent_override=None, secondary_override=None, lang_override=None,
):
    data = build_single_id_card_pdf(
        employee, cfg, orientation=orientation, style=style, show_both_sides=show_both_sides,
        card_record=card_record, request=request, accent_override=accent_override,
        secondary_override=secondary_override, lang_override=lang_override,
    )
    safe_id = "".join(ch for ch in str(employee.device_user_id) if ch.isalnum() or ch in ("-", "_")) or str(employee.pk)
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="id_card_{safe_id}.pdf"'
    return resp


def bulk_id_cards_pdf_response(employees, cfg, orientation=None, style=None, show_both_sides=None, request=None):
    data = build_bulk_id_cards_pdf(
        employees, cfg, orientation=orientation, style=style, show_both_sides=show_both_sides, request=request,
    )
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = 'attachment; filename="employee_id_cards_a4.pdf"'
    return resp
