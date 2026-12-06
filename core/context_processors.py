import re

from django.conf import settings
from django.urls import reverse

from .models import SystemSetting

LOCAL_ADDRESSES = ("127.0.0.1", "::1")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _mix_hex(c1, c2, weight):
    """Mix two #RRGGBB colors: weight=1.0 -> c1, weight=0.0 -> c2."""
    r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
    r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
    r = round(r1 * weight + r2 * (1 - weight))
    g = round(g1 * weight + g2 * (1 - weight))
    b = round(b1 * weight + b2 * (1 - weight))
    return f"#{r:02x}{g:02x}{b:02x}"


def _theme_vars(hex_color):
    brand = hex_color if _HEX_RE.match(hex_color or "") else "#4f9a2c"
    r, g, b = int(brand[1:3], 16), int(brand[3:5], 16), int(brand[5:7], 16)
    return {
        "brand": brand,
        "brand_dark": _mix_hex(brand, "#000000", 0.78),
        "brand_darker": _mix_hex(brand, "#000000", 0.60),
        "brand_soft": _mix_hex(brand, "#ffffff", 0.12),
        "sidebar_bg": _mix_hex(brand, "#141a13", 0.16),
        "brand_rgb": f"{r}, {g}, {b}",
    }


def app_context(request):
    # Back / refresh buttons: only in the desktop app's own window (it has no browser toolbar). Other PCs that open
    # the portal over the network use a normal browser with its own buttons.
    ctx = {"settings_obj": None,
           "desktop_window": settings.DESKTOP_MODE and request.META.get("REMOTE_ADDR") in LOCAL_ADDRESSES}
    try:
        s = SystemSetting.get()
    except Exception:  # database not migrated yet
        return ctx
    ctx["settings_obj"] = s
    ctx["company_name"] = s.company_name
    ctx["company_subtitle"] = s.company_subtitle
    ctx["signatory_title"] = s.signatory_title
    ctx["time_12h"] = s.time_format == "12"
    ctx["theme"] = _theme_vars(s.theme_color)
    if s.company_logo and s.company_logo_type:
        ver = int(s.company_logo_updated_at.timestamp()) if s.company_logo_updated_at else 1
        ctx["company_logo_url"] = f"{reverse('company_logo')}?v={ver}"
    if s.company_signature and s.company_signature_type:
        sver = int(s.company_signature_updated_at.timestamp()) if s.company_signature_updated_at else 1
        ctx["company_signature_url"] = f"{reverse('company_signature')}?v={sver}"
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        from attendance.models import LeaveRequest, RegularizationRequest
        from devices.models import Device, DeviceJob
        from .models import EmailContact
        ctx["nav_counts"] = {
            "leaves": LeaveRequest.objects.filter(status="pending").count(),
            "regularizations": RegularizationRequest.objects.filter(status="pending").count(),
            "offline_devices": Device.objects.filter(is_active=True, status="offline").count(),
            "running_jobs": DeviceJob.objects.filter(status__in=["pending", "running"]).count(),
        }
        ctx["worker_online"] = s.worker_online
        ctx["default_email_to"] = s.default_email_to
        ctx["email_contacts"] = list(EmailContact.objects.all())
    return ctx
