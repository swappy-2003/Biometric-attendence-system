import re

from django.conf import settings
from django.urls import reverse

from .i18n import LANGUAGE_CHOICES, VALID_LANGUAGES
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
    sess = getattr(request, "session", None)
    lang = sess.get("lang", "en") if sess is not None else "en"
    if lang not in VALID_LANGUAGES:
        lang = "en"
    ctx["lang"] = lang
    ctx["lang_short"] = next((short for code, _, short in LANGUAGE_CHOICES if code == lang), "EN")
    ctx["language_choices"] = LANGUAGE_CHOICES
    try:
        s = SystemSetting.get()
    except Exception:  # database not migrated yet
        return ctx
    ctx["settings_obj"] = s
    ctx["company_name"] = s.company_name
    ctx["company_subtitle"] = s.company_subtitle
    ctx["signatory_title"] = s.signatory_title
    ctx["company_phone"] = s.company_phone
    ctx["company_email"] = s.company_email
    ctx["company_website"] = s.company_website
    ctx["company_address"] = s.company_address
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
        from .decorators import get_staff_role
        from .models import StaffProfile
        staff_role = get_staff_role(user)
        ctx["staff_role"] = staff_role
        ctx["is_readonly"] = staff_role == StaffProfile.ROLE_READONLY
        import datetime as dt
        from django.utils import timezone
        from attendance.models import LeaveRequest, RegularizationRequest
        from devices.models import Device, DeviceJob
        from employees.models import BackgroundCheck, Candidate, EmployeeIDCard, HelpdeskTicket, InsurancePolicy, LicenceVehicle, Location, Meeting, PerformanceReview
        from payroll.models import ExpenseClaim
        from .models import EmailContact

        pending_leaves = LeaveRequest.objects.filter(status="pending").count()
        pending_regs = RegularizationRequest.objects.filter(status="pending").count()
        offline_devices = Device.objects.filter(is_active=True, status="offline").count()
        pending_expenses = ExpenseClaim.objects.filter(status="pending").count()
        running_jobs = DeviceJob.objects.filter(status__in=["pending", "running"]).count()
        cutoff = timezone.localdate() + dt.timedelta(days=30)
        expiring_insurance = InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE, expiry_date__lte=cutoff).count()
        expiring_licences = LicenceVehicle.objects.filter(status=LicenceVehicle.STATUS_ACTIVE, expiry_date__isnull=False, expiry_date__lte=cutoff).count()
        expiring_id_cards = EmployeeIDCard.objects.filter(status=EmployeeIDCard.STATUS_ACTIVE, valid_until__isnull=False, valid_until__lte=cutoff).count()
        pending_bgv = BackgroundCheck.objects.filter(status__in=[BackgroundCheck.STATUS_PENDING, BackgroundCheck.STATUS_PROGRESS]).count()
        active_candidates = Candidate.objects.filter(stage__in=[Candidate.STAGE_INTERVIEW, Candidate.STAGE_OFFERED]).count()
        draft_reviews = PerformanceReview.objects.filter(status=PerformanceReview.STATUS_DRAFT).count()
        upcoming_meetings = Meeting.objects.filter(status=Meeting.STATUS_SCHEDULED, scheduled_at__gte=timezone.now()).count()
        open_tickets = HelpdeskTicket.objects.filter(status__in=[HelpdeskTicket.STATUS_OPEN, HelpdeskTicket.STATUS_PROGRESS]).count()

        ctx["nav_counts"] = {
            "leaves": pending_leaves,
            "regularizations": pending_regs,
            "offline_devices": offline_devices,
            "running_jobs": running_jobs,
            "expenses": pending_expenses,
        }
        notifs = []
        if pending_leaves:
            notifs.append({"title": "Pending leave requests", "count": pending_leaves, "url": reverse("attendance:leaves"), "icon": "bi-airplane", "variant": "warning"})
        if pending_regs:
            notifs.append({"title": "Missed punch requests", "count": pending_regs, "url": reverse("attendance:regularizations"), "icon": "bi-pencil-square", "variant": "warning"})
        if pending_expenses:
            notifs.append({"title": "Pending expense claims", "count": pending_expenses, "url": reverse("payroll:expense_list"), "icon": "bi-receipt", "variant": "info"})
        if offline_devices:
            notifs.append({"title": "Offline biometric devices", "count": offline_devices, "url": reverse("devices:list"), "icon": "bi-hdd-network", "variant": "danger"})
        if expiring_insurance:
            notifs.append({"title": "Expiring insurance policies", "count": expiring_insurance, "url": f"{reverse('employees:insurance_list')}?status=expiring", "icon": "bi-shield-plus", "variant": "warning"})
        if expiring_licences:
            notifs.append({"title": "Expiring licences & vehicles", "count": expiring_licences, "url": f"{reverse('employees:licence_vehicle_list')}?status=expiring", "icon": "bi-car-front", "variant": "warning"})
        if expiring_id_cards:
            notifs.append({"title": "Expiring employee ID cards", "count": expiring_id_cards, "url": f"{reverse('employees:id_card_hub')}?tab=issued&card_status=expiring", "icon": "bi-person-vcard", "variant": "warning"})
        if pending_bgv:
            notifs.append({"title": "Pending background checks", "count": pending_bgv, "url": f"{reverse('employees:bgv_list')}?status=pending", "icon": "bi-person-check", "variant": "info"})
        if active_candidates:
            notifs.append({"title": "Candidates in interview / offer", "count": active_candidates, "url": f"{reverse('employees:recruitment_list')}?stage=interview", "icon": "bi-briefcase", "variant": "primary"})
        if draft_reviews:
            notifs.append({"title": "Draft performance reviews", "count": draft_reviews, "url": reverse("employees:performance_list"), "icon": "bi-trophy", "variant": "info"})
        if upcoming_meetings:
            notifs.append({"title": "Upcoming scheduled meetings", "count": upcoming_meetings, "url": f"{reverse('employees:meetings_list')}?status=scheduled", "icon": "bi-calendar-event", "variant": "primary"})
        if open_tickets:
            notifs.append({"title": "Open helpdesk tickets", "count": open_tickets, "url": f"{reverse('employees:helpdesk_list')}?status=open", "icon": "bi-life-preserver", "variant": "warning"})
        ctx["notifications"] = notifs
        ctx["notification_count"] = sum(n["count"] for n in notifs)

        locations = list(Location.objects.filter(is_active=True))
        active_loc = str(request.session.get("active_location", "") or "")
        active_loc_obj = next((loc for loc in locations if str(loc.pk) == active_loc), None)
        ctx["all_locations"] = locations
        ctx["active_location_id"] = active_loc if active_loc_obj else ""
        ctx["active_location_name"] = active_loc_obj.name if active_loc_obj else "All Branches"

        ctx["worker_online"] = s.worker_online
        ctx["default_email_to"] = s.default_email_to
        ctx["email_contacts"] = list(EmailContact.objects.all())
    return ctx
