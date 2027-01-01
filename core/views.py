import datetime as dt
from collections import Counter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from attendance.engine import compute_attendance
from attendance.models import AttendanceLog, LeaveRequest, RegularizationRequest
from devices.models import Device, DeviceJob
from employees.models import Department, Employee, RemovedDeviceUser
from employees.services import removed_names

from .decorators import get_staff_role, staff_required, superuser_required
from .pagination import paginate
from .forms import EmailContactForm, SystemSettingForm
from .models import ActivityLog, EmailContact, StaffProfile, SystemSetting
from .timefmt import fmt_time


@login_required
def home(request):
    if request.user.is_staff:
        return redirect("dashboard")
    if hasattr(request.user, "employee"):
        return redirect("selfservice:home")
    messages.error(request, "Your account has no access. Contact the administrator.")
    return redirect("logout_page")


def logout_page(request):
    """POST only, so other websites cannot sign users out."""
    if request.method != "POST":
        return redirect("home")
    from django.contrib.auth import logout
    logout(request)
    return redirect("login")


def _today_counts(employees, data, today):
    counts = Counter()
    for e in employees:
        rec = data[e.pk][today]
        key = "present" if rec.has_punch else {"A": "absent", "L": "leave", "H": "off", "WO": "off"}.get(rec.status, "absent")
        counts[key] += 1
        if rec.is_late:
            counts["late"] += 1
        if rec.in_progress:
            counts["in_office"] += 1
    counts["total"] = len(employees)
    return counts


def _live_status(device):
    live = getattr(device, "live", None)
    if not device.is_active or not device.live_enabled:
        return "off"
    if live is None or not live.is_fresh:
        return "waiting"
    return live.status


def _next_occurrence(base_date, today):
    """Next occurrence of `base_date`'s month/day on or after `today` (handles Feb 29 in non-leap years)."""
    for year in (today.year, today.year + 1):
        try:
            candidate = base_date.replace(year=year)
        except ValueError:
            candidate = base_date.replace(year=year, day=28)
        if candidate >= today:
            return candidate


def _upcoming_celebrations(employees, today, window_days=30):
    birthdays, anniversaries = [], []
    for e in employees:
        if e.birthday:
            nxt = _next_occurrence(e.birthday, today)
            delta = (nxt - today).days
            if 0 <= delta <= window_days:
                birthdays.append({"employee": e, "date": nxt, "days": delta})
        if e.join_date and e.join_date < today:
            nxt = _next_occurrence(e.join_date, today)
            delta = (nxt - today).days
            years = nxt.year - e.join_date.year
            if 0 <= delta <= window_days and years >= 1:
                anniversaries.append({"employee": e, "date": nxt, "days": delta, "years": years})
    birthdays.sort(key=lambda x: (x["days"], x["employee"].name))
    anniversaries.sort(key=lambda x: (x["days"], x["employee"].name))
    return birthdays, anniversaries


def _upcoming_retirements(employees, today, retirement_age=58, window_days=365):
    """Return active employees who have reached or are within `window_days` of `retirement_age`."""
    retirements = []
    for e in employees:
        if not e.birthday:
            continue
        try:
            retire_date = e.birthday.replace(year=e.birthday.year + retirement_age)
        except ValueError:
            retire_date = e.birthday.replace(year=e.birthday.year + retirement_age, day=28)
        days = (retire_date - today).days
        if days <= window_days:
            age = today.year - e.birthday.year - ((today.month, today.day) < (e.birthday.month, e.birthday.day))
            retirements.append({
                "employee": e,
                "date": retire_date,
                "days": days,
                "age": age,
                "due": days <= 0,
            })
    retirements.sort(key=lambda x: (x["days"], x["employee"].name))
    return retirements


def _filtered_active_employees(request):
    """Return (queryset, filter_dept, filter_emp_type) for active employees matching GET filters."""
    filter_dept = request.GET.get("department", "").strip()
    filter_emp_type = request.GET.get("employment_type", "").strip()
    qs = Employee.objects.filter(status="active").select_related("shift", "department", "location")
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        qs = qs.filter(location_id=int(active_loc))
    if filter_dept.isdigit():
        qs = qs.filter(department_id=int(filter_dept))
    else:
        filter_dept = ""
    if filter_emp_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        qs = qs.filter(employment_type=filter_emp_type)
    else:
        filter_emp_type = ""
    return qs, filter_dept, filter_emp_type


@staff_required
def dashboard(request):
    if get_staff_role(request.user) == StaffProfile.ROLE_READONLY:
        return redirect("employees:reports_hub")
    today = timezone.localdate()
    employees_qs, filter_dept, filter_emp_type = _filtered_active_employees(request)
    employees = list(employees_qs)

    raw_days = (request.GET.get("days") or "7").strip()
    raw_from = (request.GET.get("from") or "").strip()
    raw_to = (request.GET.get("to") or "").strip()
    trend_mode = "7"
    trend_end = today
    trend_start = today - dt.timedelta(days=6)
    if raw_days == "custom" and raw_from and raw_to:
        try:
            d_from = dt.date.fromisoformat(raw_from)
            d_to = dt.date.fromisoformat(raw_to)
            if d_from <= d_to:
                if (d_to - d_from).days > 89:
                    d_from = d_to - dt.timedelta(days=89)
                trend_start, trend_end = d_from, d_to
                trend_mode = "custom"
        except ValueError:
            pass
    elif raw_days.isdigit():
        n_days = max(2, min(90, int(raw_days)))
        trend_start = today - dt.timedelta(days=n_days - 1)
        trend_end = today
        trend_mode = str(n_days)

    num_days = (trend_end - trend_start).days + 1
    if trend_mode == "custom":
        trend_title = f"Attendance – {trend_start:%d %b} to {trend_end:%d %b}"
    else:
        trend_title = f"Attendance – last {num_days} days"

    compute_start = min(trend_start, today)
    compute_end = max(trend_end, today)
    data = compute_attendance(employees, compute_start, compute_end, today=today)

    today_counts = _today_counts(employees, data, today)
    dept_rows = {}
    late_list = []
    for e in employees:
        rec = data[e.pk][today]
        key = "present" if rec.has_punch else {"A": "absent", "L": "leave", "H": "off", "WO": "off"}.get(rec.status, "absent")
        if rec.is_late:
            late_list.append((e, rec))
        dname = e.department.name if e.department_id else "No department"
        row = dept_rows.setdefault(dname, Counter())
        row["total"] += 1
        row[key] += 1

    trend = []
    for i in range(num_days):
        d = trend_start + dt.timedelta(days=i)
        present = sum(1 for e in employees if data[e.pk][d].has_punch)
        late = sum(1 for e in employees if data[e.pk][d].is_late)
        label = d.strftime("%d %b") if num_days > 14 else d.strftime("%a %d")
        trend.append({"label": label, "present": present, "late": late})

    late_list.sort(key=lambda x: -x[1].late_minutes)
    upcoming_birthdays, upcoming_anniversaries = _upcoming_celebrations(employees, today)
    upcoming_retirements = _upcoming_retirements(employees, today)
    unknown_punches = list(
        AttendanceLog.objects.filter(employee__isnull=True)
        .exclude(device_user_id__in=RemovedDeviceUser.objects.values("device_user_id"))
        .values("device_user_id")
        .annotate(punches=Count("pk"), last_punch=Max("punch_time"))
        .order_by("-last_punch")
    )
    devices = list(Device.objects.select_related("live"))
    for d in devices:
        d.live_state = _live_status(d)
    context = {
        "today": today,
        "total_employees": len(employees),
        "counts": today_counts,
        "dept_rows": sorted(dept_rows.items()),
        "trend": trend,
        "trend_title": trend_title,
        "trend_mode": trend_mode,
        "trend_from": trend_start.isoformat(),
        "trend_to": trend_end.isoformat(),
        "late_list": late_list[:8],
        "devices": devices,
        "pending_leaves": LeaveRequest.objects.filter(status="pending").select_related("employee", "leave_type")[:5],
        "pending_regs": RegularizationRequest.objects.filter(status="pending").count(),
        "recent_jobs": DeviceJob.objects.select_related("device", "employee")[:6],
        "upcoming_birthdays": upcoming_birthdays[:8],
        "upcoming_anniversaries": upcoming_anniversaries[:8],
        "upcoming_retirements": upcoming_retirements[:8],
        "unknown_punch_ids": len(unknown_punches),
        "unknown_id_list": unknown_punches[:8],
        "departments": Department.objects.all(),
        "filter_dept": filter_dept,
        "filter_emp_type": filter_emp_type,
        "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
    }
    return render(request, "core/dashboard.html", context)


@staff_required
def live_monitor(request):
    return render(request, "core/live_monitor.html", {"today": timezone.localdate()})


def _initials(name):
    parts = [p for p in (name or "?").replace(".", " ").split() if p]
    return ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")) if parts else "?").upper()


def _debounce_live_rows(rows, min_minutes):
    """Collapse repeat punches for the same person within `min_minutes` (chronological order)."""
    if not rows or not min_minutes:
        return rows
    gap = dt.timedelta(minutes=min_minutes)
    last_seen = {}
    kept = []
    for r in rows:
        key = ("emp", r.employee_id) if r.employee_id else ("uid", r.device_user_id)
        prev = last_seen.get(key)
        if prev is None or (r.punch_time - prev) >= gap:
            kept.append(r)
            last_seen[key] = r.punch_time
    return kept


@staff_required
def live_feed(request):
    """New punches since `after` (an AttendanceLog id) + today's counters + device live status."""
    today = timezone.localdate()
    employees_qs, filter_dept, filter_emp_type = _filtered_active_employees(request)
    employees = list(employees_qs)
    day_start = timezone.make_aware(dt.datetime.combine(today, dt.time.min))
    todays = AttendanceLog.objects.filter(punch_time__gte=day_start).select_related(
        "employee", "employee__department", "employee__shift", "device")
    if filter_dept or filter_emp_type:
        todays = todays.filter(employee_id__in=[e.pk for e in employees])
    try:
        after = max(int(request.GET.get("after") or 0), 0)
    except ValueError:
        after = 0
    raw_limit = request.GET.get("limit", "")
    limit = min(max(int(raw_limit), 1), 50) if raw_limit.isdigit() else 15
    newest_id = AttendanceLog.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    debounce_minutes = SystemSetting.get().duplicate_punch_minutes
    if after:
        if not todays.filter(pk__gt=after).exists():
            rows = []
            cursor = newest_id
        else:
            kept = _debounce_live_rows(list(todays.order_by("punch_time", "pk")), debounce_minutes)
            rows = [r for r in kept if r.pk > after][:50]
            cursor = rows[-1].pk if len(rows) == 50 else newest_id
    else:
        kept = _debounce_live_rows(list(todays.order_by("punch_time", "pk")), debounce_minutes)
        rows = kept[-limit:]
        cursor = newest_id

    involved = {r.employee for r in rows if r.employee_id}
    data = compute_attendance(employees + [e for e in involved if not e.is_active], today, today, today=today)
    removed = removed_names() if any(not r.employee_id for r in rows) else {}
    punches = []
    for r in rows:
        local = timezone.localtime(r.punch_time)
        item = {
            "id": r.pk, "time": fmt_time(local, seconds=True), "ts": local.isoformat(),
            "user_id": r.device_user_id, "device": r.device.name if r.device_id else r.get_source_display(),
            "verify": r.verify_label, "kind": "", "late": False, "late_minutes": 0,
            "name": f"Unknown ID {r.device_user_id}", "initials": "?", "department": "", "url": "",
        }
        if not r.employee_id and r.device_user_id in removed:
            item.update(name=f"{removed[r.device_user_id]} (removed)", initials=_initials(removed[r.device_user_id]))
        if r.employee_id:
            e = r.employee
            item.update(name=e.name, initials=_initials(e.name), url=e.get_absolute_url(),
                        photo=e.photo_url,
                        department=e.department.name if e.department_id else "")
            rec = data.get(e.pk, {}).get(today)
            if rec is not None and rec.first_in is not None:
                is_in = rec.first_in == local.replace(tzinfo=None)
                item["kind"] = "in" if is_in else "out"
                if is_in and rec.is_late:
                    item.update(late=True, late_minutes=rec.late_minutes)
        punches.append(item)

    devices = []
    for d in Device.objects.select_related("live"):
        live = getattr(d, "live", None)
        devices.append({"name": d.name, "status": _live_status(d),
                        "last_event": fmt_time(live.last_event_at, seconds=True)
                        if live and live.last_event_at else ""})
    return JsonResponse({
        "cursor": cursor, "punches": punches,
        "counts": _today_counts(employees, data, today),
        "devices": devices, "server_time": fmt_time(timezone.localtime(), seconds=True),
    })


@staff_required
def settings_view(request):
    obj = SystemSetting.get()
    form = SystemSettingForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        if form.cleaned_data.get("clear_logo"):
            obj.company_logo = None
            obj.company_logo_type = ""
            obj.company_logo_updated_at = timezone.now()
        elif form.cleaned_data.get("logo_upload"):
            raw_bytes, mime = form.cleaned_data["logo_upload"]
            obj.company_logo = raw_bytes
            obj.company_logo_type = mime
            obj.company_logo_updated_at = timezone.now()
        if form.cleaned_data.get("clear_signature"):
            obj.company_signature = None
            obj.company_signature_type = ""
            obj.company_signature_updated_at = timezone.now()
        elif form.cleaned_data.get("signature_upload"):
            raw_bytes, mime = form.cleaned_data["signature_upload"]
            obj.company_signature = raw_bytes
            obj.company_signature_type = mime
            obj.company_signature_updated_at = timezone.now()
        obj.save()
        ActivityLog.log(request, "Settings updated")
        messages.success(request, "Settings saved.")
        return redirect("settings")
    return render(request, "core/settings.html", {"form": form, "obj": obj, "theme_presets": SystemSettingForm.THEME_PRESETS})


@staff_required
def settings_test_email(request):
    if request.method != "POST":
        return redirect("settings")
    to = request.POST.get("test_to", "").strip()
    if not to:
        messages.error(request, "Enter a recipient email address for the test email.")
        return redirect("settings")
    from .mailer import is_email_configured, send_portal_email
    if not is_email_configured():
        messages.error(request, "Save your SMTP host, email username, and password first.")
        return redirect("settings")
    try:
        s = SystemSetting.get()
        send_portal_email(
            subject=f"Test email from {s.company_name}",
            body=f"Your Hostinger / SMTP email configuration on {s.company_name} is working properly.",
            to=to,
        )
        messages.success(request, f"Test email sent to {to}.")
    except Exception as exc:
        messages.error(request, f"Could not send test email: {exc}")
    return redirect("settings")


def company_logo(request):
    """Serve the uploaded company logo stored on SystemSetting."""
    s = SystemSetting.get()
    if not s.company_logo or not s.company_logo_type:
        raise Http404("No company logo uploaded.")
    resp = HttpResponse(bytes(s.company_logo), content_type=s.company_logo_type)
    resp["Cache-Control"] = "public, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


def company_signature(request):
    """Serve the uploaded authorized signature / stamp stored on SystemSetting."""
    s = SystemSetting.get()
    if not s.company_signature or not s.company_signature_type:
        raise Http404("No signature uploaded.")
    resp = HttpResponse(bytes(s.company_signature), content_type=s.company_signature_type)
    resp["Cache-Control"] = "public, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@staff_required
def settings_test_speaker(request):
    from django.http import JsonResponse
    from .speaker import _NEURAL_VOICE_MAP, _format_speaker_phrase, enqueue_speech

    if request.method == "POST":
        settings = SystemSetting.get()
        posted_lang = (request.POST.get("lang") or "").strip()
        lang = posted_lang if posted_lang in _NEURAL_VOICE_MAP else (getattr(settings, "speaker_language", "en") or "en")
        kind = (request.POST.get("kind") or "welcome").strip()
        if kind not in ("welcome", "late", "goodbye"):
            kind = "welcome"
        custom_msg = (request.POST.get("custom_message") or "").strip()
        if custom_msg:
            phrase = custom_msg.replace("{name}", "Priya Nair")
        else:
            phrase = _format_speaker_phrase(kind, "Priya Nair", settings=settings, lang=lang)
        enqueue_speech(phrase, lang=lang)
        ActivityLog.log(request, f"Test speaker played: {phrase[:120]}")
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "phrase": phrase, "lang": lang})
        messages.success(request, f'Queued on server speaker: "{phrase}"')
    return redirect("settings")


@superuser_required
def staff_roles(request):
    from django.contrib.auth import get_user_model
    from employees.models import Department

    User = get_user_model()
    staff_users = list(User.objects.filter(is_staff=True).select_related("staff_profile", "staff_profile__department").order_by("username"))
    if request.method == "POST":
        if request.POST.get("action") == "create_user":
            username = (request.POST.get("username") or "").strip()
            email = (request.POST.get("email") or "").strip()
            password = request.POST.get("password") or ""
            role = (request.POST.get("role") or StaffProfile.ROLE_HR).strip()
            dept_id = (request.POST.get("department") or "").strip()
            if not username or not password:
                messages.error(request, "Username and password are required.")
            elif User.objects.filter(username__iexact=username).exists():
                messages.error(request, f"Username '{username}' already exists.")
            elif role not in dict(StaffProfile.ROLE_CHOICES):
                messages.error(request, "Invalid role selected.")
            else:
                new_user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=password,
                    is_staff=True,
                    is_superuser=(role == StaffProfile.ROLE_ADMIN),
                )
                dept = Department.objects.filter(pk=dept_id).first() if dept_id.isdigit() else None
                prof = StaffProfile.objects.create(
                    user=new_user,
                    role=role,
                    department=dept if role == StaffProfile.ROLE_MANAGER else None,
                )
                ActivityLog.log(request, "Staff user created", new_user.username, prof.get_role_display())
                messages.success(request, f"Created staff account '{new_user.username}' ({prof.get_role_display()}).")
            return redirect("staff_roles")

        uid = request.POST.get("user_id", "").strip()
        role = request.POST.get("role", "").strip()
        dept_id = request.POST.get("department", "").strip()
        target = get_object_or_404(User, pk=uid, is_staff=True)
        if role in dict(StaffProfile.ROLE_CHOICES):
            dept = Department.objects.filter(pk=dept_id).first() if dept_id.isdigit() else None
            prof, _ = StaffProfile.objects.get_or_create(user=target)
            prof.role = role
            prof.department = dept if role == StaffProfile.ROLE_MANAGER else None
            prof.save()
            ActivityLog.log(request, "Staff role updated", target.username, prof.get_role_display())
            messages.success(request, f"Updated role for {target.username} to {prof.get_role_display()}.")
        return redirect("staff_roles")

    return render(request, "core/staff_roles.html", {
        "staff_users": staff_users,
        "role_choices": StaffProfile.ROLE_CHOICES,
        "departments": Department.objects.all(),
    })


@staff_required
def email_master(request):
    form = EmailContactForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        c = form.save()
        ActivityLog.log(request, "Email alias added", c.alias, c.email)
        messages.success(request, f"Added Email Master alias '{c.alias}' → {c.email}.")
        return redirect("email_master")
    return render(request, "core/email_master.html", {
        "form": form,
        "contacts": EmailContact.objects.all(),
    })


@staff_required
def email_master_delete(request, pk):
    if request.method == "POST":
        c = get_object_or_404(EmailContact, pk=pk)
        alias = c.alias
        c.delete()
        ActivityLog.log(request, "Email alias deleted", alias)
        messages.success(request, f"Deleted alias '{alias}'.")
    return redirect("email_master")


@staff_required
def switch_branch(request):
    from employees.models import Location
    from .decorators import safe_next
    loc_id = (request.POST.get("location") or request.GET.get("location") or "").strip()
    if loc_id.isdigit() and Location.objects.filter(pk=int(loc_id), is_active=True).exists():
        request.session["active_location"] = str(int(loc_id))
    else:
        request.session.pop("active_location", None)
    next_url = request.POST.get("next") or request.GET.get("next") or request.META.get("HTTP_REFERER")
    return redirect(safe_next(request, next_url, "/dashboard/"))


def switch_language(request):
    from .decorators import safe_next
    from .i18n import VALID_LANGUAGES
    code = (request.POST.get("lang") or request.GET.get("lang") or "en").strip().lower()
    if code in VALID_LANGUAGES:
        request.session["lang"] = code
    next_url = request.POST.get("next") or request.GET.get("next") or request.META.get("HTTP_REFERER")
    return redirect(safe_next(request, next_url, "/"))


@staff_required
def global_search(request):
    from django.db.models import Q
    from django.urls import reverse
    from employees.models import (Announcement, Candidate, CompanyAsset, Department, HelpdeskTicket, InsurancePolicy,
                                 JobOpening, LicenceVehicle, Meeting, PerformanceGoal)

    q = (request.GET.get("q") or "").strip()
    results = []

    pages = [
        ("Dashboard", "Overview", reverse("dashboard"), "bi-speedometer2"),
        ("Live monitor", "Overview", reverse("live_monitor"), "bi-broadcast"),
        ("Employees", "People", reverse("employees:list"), "bi-people"),
        ("Locations / Branches", "Setup", reverse("location_list"), "bi-geo-alt"),
        ("Departments", "People", reverse("department_list"), "bi-diagram-3"),
        ("ID Cards", "People", reverse("employees:id_card_hub"), "bi-person-vcard"),
        ("Letters & templates", "People", reverse("employees:letter_templates"), "bi-file-earmark-richtext"),
        ("Company assets", "People", reverse("employees:asset_list"), "bi-laptop"),
        ("Insurance policies", "People", reverse("employees:insurance_list"), "bi-shield-plus"),
        ("Licences & vehicles", "People", reverse("employees:licence_vehicle_list"), "bi-car-front"),
        ("Background checks", "People", reverse("employees:bgv_list"), "bi-person-check"),
        ("Recruitment", "People", reverse("employees:recruitment_list"), "bi-briefcase"),
        ("Performance", "People", reverse("employees:performance_list"), "bi-trophy"),
        ("Meetings", "People", reverse("employees:meetings_list"), "bi-calendar-event"),
        ("Engagement & announcements", "People", reverse("employees:engagement_list"), "bi-megaphone"),
        ("HR & IT Helpdesk", "People", reverse("employees:helpdesk_list"), "bi-life-preserver"),
        ("Reports Hub", "Overview", reverse("employees:reports_hub"), "bi-bar-chart-line"),
        ("Attendance", "Attendance", reverse("attendance:list"), "bi-person-check"),
        ("Daily report", "Attendance", reverse("attendance:daily"), "bi-calendar-day"),
        ("Monthly register", "Attendance", reverse("attendance:monthly"), "bi-calendar3"),
        ("Scheduled reports", "Attendance", reverse("attendance:scheduled_reports"), "bi-envelope-paper"),
        ("Leave requests", "Attendance", reverse("attendance:leaves"), "bi-airplane"),
        ("Payroll runs", "Payroll", reverse("payroll:run_list"), "bi-cash-stack"),
        ("Sample payslip", "Payroll", reverse("payroll:sample_payslip"), "bi-file-earmark-pdf"),
        ("Employee salaries", "Payroll", reverse("payroll:salary_list"), "bi-wallet2"),
        ("Loans & advances", "Payroll", reverse("payroll:loan_list"), "bi-cash-coin"),
        ("Expense claims", "Payroll", reverse("payroll:expense_list"), "bi-receipt"),
        ("Settings", "Setup", reverse("settings"), "bi-gear"),
        ("Email master", "Setup", reverse("email_master"), "bi-person-lines-fill"),
        ("User guide & tutorials", "Help", reverse("user_guide"), "bi-question-circle"),
    ]
    ql = q.lower()
    for title, group, url, icon in pages:
        if not ql or ql in title.lower() or ql in group.lower():
            results.append({"title": title, "subtitle": group, "url": url, "icon": icon})
            if len(results) >= 6 and not ql:
                break

    if q:
        for e in Employee.objects.filter(
            Q(name__icontains=q) | Q(device_user_id__iexact=q)
        ).select_related("department", "location")[:8]:
            sub = " · ".join(x for x in [f"#{e.device_user_id}", e.department.name if e.department_id else "", e.location.name if e.location_id else ""] if x)
            results.append({"title": e.name, "subtitle": sub, "url": e.get_absolute_url(), "icon": "bi-person"})
        for d in Department.objects.filter(name__icontains=q)[:4]:
            results.append({"title": d.name, "subtitle": "Department", "url": f"{reverse('employees:list')}?department={d.pk}", "icon": "bi-diagram-3"})
        for a in CompanyAsset.objects.filter(Q(asset_tag__icontains=q) | Q(name__icontains=q))[:4]:
            results.append({"title": f"{a.asset_tag} - {a.name}", "subtitle": "Asset", "url": reverse("employees:asset_edit", args=[a.pk]), "icon": "bi-laptop"})
        for p in InsurancePolicy.objects.filter(Q(policy_number__icontains=q) | Q(provider__icontains=q))[:4]:
            results.append({"title": f"{p.policy_number} ({p.provider})", "subtitle": "Insurance", "url": reverse("employees:insurance_edit", args=[p.pk]), "icon": "bi-shield-plus"})
        for lv in LicenceVehicle.objects.filter(Q(title__icontains=q) | Q(identifier__icontains=q))[:4]:
            results.append({"title": f"{lv.title} ({lv.identifier})", "subtitle": lv.get_record_type_display(), "url": reverse("employees:licence_vehicle_edit", args=[lv.pk]), "icon": "bi-car-front"})
        for j in JobOpening.objects.filter(title__icontains=q)[:4]:
            results.append({"title": j.title, "subtitle": f"Job opening ({j.get_status_display()})", "url": reverse("employees:job_edit", args=[j.pk]), "icon": "bi-briefcase"})
        for c in Candidate.objects.filter(Q(name__icontains=q) | Q(email__icontains=q))[:4]:
            results.append({"title": c.name, "subtitle": f"Candidate · {c.job.title}", "url": reverse("employees:candidate_edit", args=[c.pk]), "icon": "bi-person-plus"})
        for g in PerformanceGoal.objects.filter(Q(title__icontains=q) | Q(cycle__icontains=q)).select_related("employee")[:4]:
            results.append({"title": g.title, "subtitle": f"Goal · {g.employee.name}", "url": reverse("employees:goal_edit", args=[g.pk]), "icon": "bi-trophy"})
        for m in Meeting.objects.filter(title__icontains=q)[:4]:
            results.append({"title": m.title, "subtitle": f"Meeting · {m.get_status_display()}", "url": reverse("employees:meeting_edit", args=[m.pk]), "icon": "bi-calendar-event"})
        for a in Announcement.objects.filter(title__icontains=q)[:4]:
            results.append({"title": a.title, "subtitle": "Announcement", "url": reverse("employees:announcement_edit", args=[a.pk]), "icon": "bi-megaphone"})
        for t in HelpdeskTicket.objects.filter(title__icontains=q)[:4]:
            results.append({"title": f"#{t.pk} {t.title}", "subtitle": f"Helpdesk · {t.get_status_display()}", "url": reverse("employees:helpdesk_edit", args=[t.pk]), "icon": "bi-life-preserver"})

    return JsonResponse({"results": results[:15]})


@staff_required
def user_guide(request):
    return render(request, "core/user_guide.html")


@staff_required
def celebrations_calendar(request):
    import calendar
    from urllib.parse import urlencode
    from .celebrations import wish_dedup_key, wished_today_keys
    from .mailer import is_email_configured

    today = timezone.localdate()
    employees, filter_dept, filter_emp_type = _filtered_active_employees(request)
    q = request.GET.get("q", "").strip()
    if q:
        employees = employees.filter(name__icontains=q)
    kind_filter = request.GET.get("kind", "all").strip()
    if kind_filter not in ("all", "birthday", "anniversary", "promotion"):
        kind_filter = "all"
    month_param = request.GET.get("month", "all").strip()
    selected_month = int(month_param) if month_param.isdigit() and 1 <= int(month_param) <= 12 else None
    wished_keys = wished_today_keys(today)

    all_events = []
    for e in employees:
        if e.birthday and kind_filter in ("all", "birthday"):
            nxt = _next_occurrence(e.birthday, today)
            delta = (nxt - today).days
            all_events.append({
                "employee": e,
                "kind": "birthday",
                "month": e.birthday.month,
                "day": e.birthday.day,
                "date": nxt,
                "days": delta,
                "years": nxt.year - e.birthday.year,
                "is_today": delta == 0,
                "wished_today": delta == 0 and wish_dedup_key(e.pk, "birthday", today) in wished_keys,
            })
        if e.join_date and e.join_date < today and kind_filter in ("all", "anniversary"):
            nxt = _next_occurrence(e.join_date, today)
            delta = (nxt - today).days
            years = nxt.year - e.join_date.year
            if years >= 1:
                all_events.append({
                    "employee": e,
                    "kind": "anniversary",
                    "month": e.join_date.month,
                    "day": e.join_date.day,
                    "date": nxt,
                    "days": delta,
                    "years": years,
                    "is_today": delta == 0,
                    "wished_today": delta == 0 and wish_dedup_key(e.pk, "anniversary", today) in wished_keys,
                })
        if e.promoted_date and e.promoted_date <= today and kind_filter in ("all", "anniversary", "promotion"):
            if e.promoted_date == today:
                nxt, delta, years = today, 0, 0
            else:
                nxt = _next_occurrence(e.promoted_date, today)
                delta = (nxt - today).days
                years = nxt.year - e.promoted_date.year
            all_events.append({
                "employee": e,
                "kind": "promotion",
                "month": e.promoted_date.month,
                "day": e.promoted_date.day,
                "date": nxt,
                "days": delta,
                "years": years,
                "is_today": delta == 0,
                "wished_today": False,
            })

    today_events = sorted([ev for ev in all_events if ev["is_today"]], key=lambda x: (x["kind"], x["employee"].name))
    month_buckets = {m: [] for m in range(1, 13)}
    for ev in all_events:
        month_buckets[ev["month"]].append(ev)
    for m in month_buckets:
        month_buckets[m].sort(key=lambda x: (x["day"], x["kind"], x["employee"].name))

    month_tabs = [
        {"num": m, "short": calendar.month_abbr[m], "name": calendar.month_name[m], "count": len(month_buckets[m])}
        for m in range(1, 13)
    ]
    visible_months = [
        {"num": m, "name": calendar.month_name[m], "events": month_buckets[m], "is_current": m == today.month}
        for m in range(1, 13)
        if selected_month is None or m == selected_month
    ]
    if selected_month is None:
        visible_months = [m for m in visible_months if m["events"]]

    filter_params = {}
    if filter_dept:
        filter_params["department"] = filter_dept
    if filter_emp_type:
        filter_params["employment_type"] = filter_emp_type
    if q:
        filter_params["q"] = q
    filter_qs = urlencode(filter_params)

    export = request.GET.get("export", "").strip().lower()
    if export in ("xlsx", "pdf"):
        kind_labels = {
            "all": "Celebrations",
            "birthday": "Birthdays",
            "anniversary": "Work Anniversaries",
            "promotion": "Promotions to Permanent",
        }
        kind_slugs = {
            "all": "celebrations",
            "birthday": "birthdays",
            "anniversary": "anniversaries",
            "promotion": "promotions",
        }
        month_label = calendar.month_name[selected_month] if selected_month else "All Months"
        month_slug = calendar.month_abbr[selected_month].lower() if selected_month else "all_months"
        filename = f"{kind_slugs[kind_filter]}_{month_slug}"
        report_title = f"{kind_labels[kind_filter]} - {month_label}"

        def _ev_label(ev):
            if ev["kind"] == "birthday":
                return "Birthday"
            if ev["kind"] == "promotion":
                pdate = f"{ev['employee'].promoted_date:%d %b %Y}"
                return f"Promoted to Permanent ({pdate})" if ev["years"] == 0 else f"{ev['years']} yr Permanent ({pdate})"
            return f"{ev['years']} yr Anniversary"

        flat_events = [(m["name"], ev) for m in visible_months for ev in m["events"]]
        if export == "xlsx":
            from .excel import xlsx_response
            headers = ["Month", "Date", "Employee ID", "Name", "Event", "Department", "Email", "Phone"]
            rows = [
                [
                    month_name,
                    ev["date"].strftime("%d %b"),
                    ev["employee"].device_user_id,
                    ev["employee"].name,
                    _ev_label(ev),
                    ev["employee"].department.name if ev["employee"].department else "-",
                    ev["employee"].email or "-",
                    ev["employee"].phone or "-",
                ]
                for month_name, ev in flat_events
            ]
            return xlsx_response(
                filename,
                kind_labels[kind_filter],
                headers,
                rows,
                title=report_title,
                col_widths={1: 14, 2: 10, 3: 13, 4: 26, 5: 28, 6: 20, 7: 28, 8: 16},
            )

        from .pdf import pdf_table_response
        headers = ["Month", "Date", "Emp ID", "Name", "Event", "Department"]
        rows = [
            [
                month_name,
                ev["date"].strftime("%d %b"),
                ev["employee"].device_user_id,
                ev["employee"].name,
                _ev_label(ev),
                ev["employee"].department.name if ev["employee"].department else "-",
            ]
            for month_name, ev in flat_events
        ]
        subtitle = f"Generated {today:%d %b %Y} | {len(rows)} event(s)"
        return pdf_table_response(
            filename,
            report_title,
            subtitle,
            headers,
            rows,
            col_widths=[14, 10, 11, 26, 19, 20],
        )

    s = SystemSetting.get()
    return render(request, "core/celebrations_calendar.html", {
        "today": today,
        "today_events": today_events,
        "month_tabs": month_tabs,
        "visible_months": visible_months,
        "selected_month": selected_month,
        "kind_filter": kind_filter,
        "total_events": len(all_events),
        "auto_wish_enabled": s.auto_send_celebration_wishes,
        "email_configured": is_email_configured(),
        "departments": Department.objects.order_by("name"),
        "filter_dept": filter_dept,
        "filter_emp_type": filter_emp_type,
        "q": q,
        "filter_qs": filter_qs,
    })


@staff_required
def send_celebration_wish(request):
    from django.utils.http import url_has_allowed_host_and_scheme
    from .celebrations import build_wish_email, wish_dedup_key
    from .mailer import is_email_configured, send_portal_email

    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = "dashboard"

    if request.method != "POST":
        return redirect(next_url)
    emp = get_object_or_404(Employee, pk=request.POST.get("employee_id"))
    kind = request.POST.get("kind", "birthday")
    if kind not in ("birthday", "anniversary"):
        kind = "birthday"
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your SMTP settings in Settings first.")
        return redirect(next_url)
    if not emp.email:
        messages.error(request, f"{emp.name} has no email address.")
        return redirect(next_url)

    today = timezone.localdate()
    dedup_key = wish_dedup_key(emp.pk, kind, today)
    if ActivityLog.objects.filter(details=dedup_key).exists() and request.POST.get("force") != "1":
        messages.info(request, f"A {kind} wish email was already sent to {emp.name} today.")
        return redirect(next_url)

    s = SystemSetting.get()
    subject, text_body, html_body = build_wish_email(emp, kind, s.company_name)
    try:
        send_portal_email(subject=subject, body=text_body, html_body=html_body, to=[emp.email])
        ActivityLog.log(request, f"Sent {kind} wish", f"{emp.name} ({emp.email})", dedup_key)
        messages.success(request, f"Sent {kind} wish email to {emp.name} ({emp.email}).")
    except Exception as exc:
        messages.error(request, f"Could not send email: {exc}")
    return redirect(next_url)


@staff_required
def activity_log(request):
    qs = ActivityLog.objects.select_related("user")
    q = request.GET.get("q", "").strip()
    user_filter = request.GET.get("user", "").strip()
    action_filter = request.GET.get("action", "").strip()
    target_filter = request.GET.get("target", "").strip()
    date_from = request.GET.get("from", "").strip()
    date_to = request.GET.get("to", "").strip()

    if q:
        qs = qs.filter(
            Q(action__icontains=q)
            | Q(target__icontains=q)
            | Q(details__icontains=q)
            | Q(user__username__icontains=q)
            | Q(user__first_name__icontains=q)
            | Q(user__last_name__icontains=q)
            | Q(ip_address__icontains=q)
        )
    if user_filter == "system":
        qs = qs.filter(user__isnull=True)
    elif user_filter.isdigit():
        qs = qs.filter(user_id=int(user_filter))
    if action_filter:
        qs = qs.filter(action=action_filter)
    if target_filter:
        qs = qs.filter(target__icontains=target_filter)
    if date_from:
        try:
            qs = qs.filter(created_at__date__gte=dt.date.fromisoformat(date_from))
        except ValueError:
            date_from = ""
    if date_to:
        try:
            qs = qs.filter(created_at__date__lte=dt.date.fromisoformat(date_to))
        except ValueError:
            date_to = ""

    users = (
        ActivityLog.objects.exclude(user__isnull=True)
        .values("user_id", "user__username", "user__first_name", "user__last_name")
        .distinct()
        .order_by("user__username")
    )
    actions = ActivityLog.objects.values_list("action", flat=True).distinct().order_by("action")
    has_filters = any([q, user_filter, action_filter, target_filter, date_from, date_to])

    page = paginate(request, qs, 50)
    return render(request, "core/activity_log.html", {
        "page": page,
        "q": q,
        "user_filter": user_filter,
        "action_filter": action_filter,
        "target_filter": target_filter,
        "date_from": date_from,
        "date_to": date_to,
        "users": users,
        "actions": actions,
        "has_filters": has_filters,
    })


def healthz(request):
    """Monitoring endpoint (no login, no personal data): 200 when the web app and database work.
    `worker` reports whether the background device worker has sent a heartbeat in the last minute."""
    from django.db import connection
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
        worker = SystemSetting.get().worker_online
    except Exception:
        import logging
        logging.getLogger("core").exception("Health check: database not reachable")
        resp = JsonResponse({"status": "error", "database": False}, status=503)
        resp._has_been_logged = True  # logged once above with the real cause
        return resp
    return JsonResponse({"status": "ok", "database": True, "worker": worker})


def first_run(request):
    """First-time setup page: create the main administrator (only while none exists)."""
    from django.contrib.auth import get_user_model, login
    from django.db import transaction

    from .firstrun import code_required, create_defaults, delete_setup_code, setup_needed
    from .forms import FirstRunForm
    if not setup_needed():
        return redirect("home")
    need_code = code_required(request)
    if need_code:
        from .firstrun import get_setup_code
        get_setup_code()  # make sure a code exists (and is logged) before the form is shown
    form = FirstRunForm(request.POST or None, code_required=need_code)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            if not setup_needed():  # someone else finished setup a moment ago
                return redirect("login")
            create_defaults(company=d["company_name"])
            user = get_user_model().objects.create_superuser(d["username"], d["email"], d["password1"])
        delete_setup_code()
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        ActivityLog.log(request, "First-time setup completed", user.username, f"email {user.email}")
        messages.success(request, f"Welcome, {user.username}! Next: add your devices (Devices → Add device), "
                                  "set your shifts and configure backups.")
        return redirect("dashboard")
    return render(request, "registration/first_run.html", {"form": form, "need_code": need_code})
