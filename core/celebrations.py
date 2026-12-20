"""Birthday and work-anniversary celebration helpers and automated wish emails."""
from html import escape
import logging

from django.utils import timezone

logger = logging.getLogger("core")


def _matches_month_day(base_date, target_date):
    """Return True if base_date's month/day falls on target_date (Feb 29 -> Feb 28 on non-leap years)."""
    if not base_date:
        return False
    try:
        return base_date.replace(year=target_date.year) == target_date
    except ValueError:
        return target_date.month == 2 and target_date.day == 28


def _build_celebration_card_html(employee_name, kind, company_name):
    """Return an HTML greeting card with colorful balloons and festive headline."""
    safe_name = escape(employee_name)
    safe_company = escape(company_name)
    if kind == "anniversary":
        headline = "Happy Work Anniversary!"
        subtitle = "Celebrating your dedication &amp; milestone"
        message = (
            f"Thank you for your dedication and wonderful contributions to <strong>{safe_company}</strong>. "
            "Wishing you continued success and happiness in the years ahead!"
        )
        accent = "#d97706"
        bg_grad = "linear-gradient(135deg, #fef3c7 0%, #ecfdf5 100%)"
        border_col = "#fcd34d"
    else:
        headline = "Happy Birthday!"
        subtitle = "Wishing you joy, health &amp; success"
        message = (
            "Wishing you a very <strong>Happy Birthday</strong> filled with happiness, "
            "good health, and a wonderful year ahead!"
        )
        accent = "#e11d48"
        bg_grad = "linear-gradient(135deg, #fff1f2 0%, #fffbeb 100%)"
        border_col = "#fda4af"

    balloons_svg = """
    <svg width="320" height="110" viewBox="0 0 320 110" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Celebration Balloons">
      <circle cx="28" cy="22" r="4" fill="#f59e0b"/>
      <circle cx="292" cy="26" r="4" fill="#10b981"/>
      <circle cx="62" cy="82" r="3" fill="#3b82f6"/>
      <circle cx="260" cy="84" r="3" fill="#ec4899"/>
      <circle cx="160" cy="14" r="3" fill="#8b5cf6"/>
      <!-- Left Balloon (Coral) -->
      <path d="M80 68 C78 86, 86 96, 82 108" stroke="#9ca3af" stroke-width="1.5" fill="none"/>
      <ellipse cx="80" cy="42" rx="22" ry="27" fill="#f43f5e"/>
      <ellipse cx="73" cy="33" rx="5" ry="9" fill="#fda4af" opacity="0.65"/>
      <polygon points="76,68 84,68 80,73" fill="#e11d48"/>
      <!-- Center-Left Balloon (Gold) -->
      <path d="M132 62 C134 82, 128 94, 132 108" stroke="#9ca3af" stroke-width="1.5" fill="none"/>
      <ellipse cx="132" cy="35" rx="23" ry="28" fill="#f59e0b"/>
      <ellipse cx="124" cy="26" rx="5" ry="9" fill="#fde68a" opacity="0.7"/>
      <polygon points="128,62 136,62 132,67" fill="#d97706"/>
      <!-- Center-Right Balloon (Sky Blue) -->
      <path d="M188 64 C186 84, 192 94, 188 108" stroke="#9ca3af" stroke-width="1.5" fill="none"/>
      <ellipse cx="188" cy="37" rx="23" ry="28" fill="#0ea5e9"/>
      <ellipse cx="180" cy="28" rx="5" ry="9" fill="#bae6fd" opacity="0.7"/>
      <polygon points="184,64 192,64 188,69" fill="#0284c7"/>
      <!-- Right Balloon (Emerald) -->
      <path d="M240 68 C242 86, 234 96, 238 108" stroke="#9ca3af" stroke-width="1.5" fill="none"/>
      <ellipse cx="240" cy="42" rx="22" ry="27" fill="#10b981"/>
      <ellipse cx="233" cy="33" rx="5" ry="9" fill="#a7f3d0" opacity="0.65"/>
      <polygon points="236,68 244,68 240,73" fill="#059669"/>
    </svg>
    """.strip()

    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
    <tr><td align="center">
      <table role="presentation" width="560" cellspacing="0" cellpadding="0" style="max-width:560px;width:100%;background:{bg_grad};border:2px solid {border_col};border-radius:18px;overflow:hidden;">
        <tr>
          <td align="center" style="padding:24px 20px 8px;">
            {balloons_svg}
          </td>
        </tr>
        <tr>
          <td style="padding:0 24px 24px;">
            <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#ffffff;border-radius:14px;border:1px solid {border_col};box-shadow:0 4px 14px rgba(15,23,42,0.06);">
              <tr>
                <td align="center" style="padding:28px 24px;">
                  <div style="font-size:12px;font-weight:700;letter-spacing:1.5px;text-transform:uppercase;color:{accent};margin-bottom:6px;">
                    {subtitle}
                  </div>
                  <h1 style="margin:0 0 14px;font-size:30px;line-height:1.2;color:{accent};font-weight:800;">
                    {headline}
                  </h1>
                  <p style="margin:0 0 14px;font-size:16px;line-height:1.6;color:#334155;">
                    Dear <strong>{safe_name}</strong>,
                  </p>
                  <p style="margin:0 0 20px;font-size:15px;line-height:1.6;color:#475569;">
                    {message}
                  </p>
                  <div style="display:inline-block;padding:10px 20px;border-radius:999px;background:{bg_grad};border:1px solid {border_col};font-size:14px;font-weight:600;color:#1e293b;">
                    Warm regards, {safe_company}
                  </div>
                </td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""


def build_wish_email(employee, kind, company_name):
    """Return (subject, text_body, html_body) for a birthday or work anniversary wish email."""
    if kind == "anniversary":
        subject = f"Happy Work Anniversary, {employee.name}!"
        text_body = (
            f"Dear {employee.name},\n\n"
            f"Thank you for your dedication and contributions to {company_name}. "
            f"Wishing you a wonderful work anniversary!\n\n"
            f"Warm regards,\n{company_name}"
        )
    else:
        subject = f"Happy Birthday, {employee.name}!"
        text_body = (
            f"Dear {employee.name},\n\n"
            f"Wishing you a very Happy Birthday and a wonderful year ahead!\n\n"
            f"Warm regards,\n{company_name}"
        )
    html_body = _build_celebration_card_html(employee.name, kind, company_name)
    return subject, text_body, html_body


def run_auto_celebration_wishes(today=None):
    """Send automated birthday & anniversary emails for `today` when enabled and SMTP is configured."""
    from employees.models import Employee
    from .mailer import is_email_configured, send_portal_email
    from .models import ActivityLog, SystemSetting

    today = today or timezone.localdate()
    s = SystemSetting.get()
    if not s.auto_send_celebration_wishes or not is_email_configured():
        return 0
    if s.last_celebration_wish_date == today:
        return 0

    sent = 0
    employees = Employee.objects.filter(status="active").exclude(email="")
    for emp in employees:
        checks = []
        if emp.birthday and _matches_month_day(emp.birthday, today):
            checks.append("birthday")
        if emp.join_date and emp.join_date < today and _matches_month_day(emp.join_date, today):
            if today.year - emp.join_date.year >= 1:
                checks.append("anniversary")

        for kind in checks:
            dedup_key = f"emp:{emp.pk}:{kind}:{today.isoformat()}"
            if ActivityLog.objects.filter(details=dedup_key).exists():
                continue
            subject, text_body, html_body = build_wish_email(emp, kind, s.company_name)
            try:
                send_portal_email(subject=subject, body=text_body, html_body=html_body, to=[emp.email])
                ActivityLog.objects.create(
                    action=f"Auto-sent {kind} wish",
                    target=f"{emp.name} ({emp.email})",
                    details=dedup_key,
                )
                sent += 1
            except Exception:
                logger.warning("Auto %s wish failed for %s", kind, emp.email, exc_info=True)

    SystemSetting.objects.filter(pk=1).update(last_celebration_wish_date=today)
    return sent
