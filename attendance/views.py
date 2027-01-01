import calendar
import datetime as dt

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.crud import SimpleCrud
from core.decorators import safe_next, staff_required
from core.pagination import paginate
from core.excel import csv_response, xlsx_response
from core.pdf import pdf_table_response
from core.models import ActivityLog, SystemSetting
from core.timefmt import fmt_time
from devices.models import Device
from employees.models import Department, Designation, Employee
from employees.services import removed_names

from .engine import STATUS_LABELS, compute_attendance, daterange, fmt_minutes, summarize
from .forms import (HolidayForm, LeaveRequestForm, LeaveTypeForm, ManualPunchForm, ReviewForm,
                    ScheduledReportForm, ShiftForm)
from .models import (AttendanceLog, EmployeeWeeklyOff, GeneratedReport, Holiday, LeaveRequest, LeaveType,
                     RegularizationRequest, ScheduledReport, Shift)


# ---------------------------------------------------------------- helpers
def parse_date(value, default):
    try:
        return dt.date.fromisoformat(value) if value else default
    except ValueError:
        return default


def parse_month(value):
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in value.split("-")) if value else (today.year, today.month)
        return dt.date(y, m, 1)
    except (ValueError, AttributeError):
        return today.replace(day=1)


def month_end(first):
    return first.replace(day=calendar.monthrange(first.year, first.month)[1])


def report_employees(request):
    qs = Employee.objects.filter(status="active").select_related("department", "designation", "shift")
    if request.GET.get("department", "").isdigit():
        qs = qs.filter(department_id=request.GET["department"])
    emp_type = request.GET.get("employment_type", "").strip()
    if emp_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        qs = qs.filter(employment_type=emp_type)
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(device_user_id__iexact=q))
    return list(qs.order_by("name"))


def fmt_t(value):
    return fmt_time(value)


def _send_report_email(request, subject, filename, xlsx_resp):
    from core.mailer import is_email_configured, parse_recipients, send_portal_email
    to_raw = request.POST.get("email_to", "").strip()
    recipients = parse_recipients(to_raw)
    if not recipients:
        messages.error(request, "Enter at least one recipient email address.")
        return redirect(request.get_full_path())
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your Hostinger / SMTP settings in Settings.")
        return redirect(request.get_full_path())
    try:
        send_portal_email(
            subject=subject,
            body=f"Please find attached: {subject}.",
            to=recipients,
            attachments=[(f"{filename}.xlsx", xlsx_resp.content,
                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")],
        )
        ActivityLog.log(request, "Report emailed", subject, ", ".join(recipients))
        messages.success(request, f"Emailed report to {', '.join(recipients)}.")
    except Exception as exc:
        messages.error(request, f"Could not send email: {exc}")
    return redirect(request.get_full_path())


# ---------------------------------------------------------------- punch logs
@staff_required
def log_list(request):
    today = timezone.localdate()
    date_from = parse_date(request.GET.get("from"), today - dt.timedelta(days=6))
    date_to = parse_date(request.GET.get("to"), today)
    tz = timezone.get_current_timezone()
    qs = AttendanceLog.objects.select_related("employee", "device", "employee__department").filter(
        punch_time__gte=timezone.make_aware(dt.datetime.combine(date_from, dt.time.min), tz),
        punch_time__lt=timezone.make_aware(dt.datetime.combine(date_to + dt.timedelta(days=1), dt.time.min), tz),
    )
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(employee__name__icontains=q) | Q(device_user_id__iexact=q))
    if request.GET.get("device", "").isdigit():
        qs = qs.filter(device_id=request.GET["device"])
    if request.GET.get("department", "").isdigit():
        qs = qs.filter(employee__department_id=request.GET["department"])
    if request.GET.get("source"):
        qs = qs.filter(source=request.GET["source"])
    if request.GET.get("unknown"):
        qs = qs.filter(employee__isnull=True)
    qs = qs.order_by("-punch_time")

    export = request.GET.get("export")
    if export in ("csv", "xlsx"):
        headers = ["Employee ID", "Name", "Department", "Employment type", "Date", "Time", "Device", "Verify", "State", "Source", "Note"]
        rows = []
        removed = removed_names()
        for log in qs.iterator(chunk_size=2000):
            local = timezone.localtime(log.punch_time)
            unknown = f"{removed[log.device_user_id]} (removed)" if log.device_user_id in removed else "(unknown)"
            rows.append([log.device_user_id, log.employee.name if log.employee else unknown,
                         log.employee.department.name if log.employee and log.employee.department else "",
                         log.employee.get_employment_type_display() if log.employee else "",
                         local.date().isoformat(), fmt_time(local, seconds=True), log.device.name if log.device else "",
                         log.verify_label, log.punch_label, log.get_source_display(), log.note])
        name = f"punches_{date_from}_{date_to}"
        if export == "csv":
            return csv_response(name, headers, rows)
        return xlsx_response(name, "Punches", headers, rows, title=f"Punch log {date_from} to {date_to}",
                             col_widths={2: 26, 3: 18, 4: 16, 7: 14})
    page = paginate(request, qs, 100)
    return render(request, "attendance/log_list.html", {
        "page": page, "date_from": date_from, "date_to": date_to, "q": q, "removed": removed_names(),
        "devices": Device.objects.all(), "departments": Department.objects.all(),
        "sources": AttendanceLog.SOURCE_CHOICES,
    })


@staff_required
def manual_punch(request):
    from .corrections import locked_payroll_run_for_date

    initial = {}
    if request.GET.get("employee"):
        initial["employee"] = request.GET["employee"]
    if request.GET.get("at"):
        initial["punch_time"] = request.GET["at"]
    if request.GET.get("state") in ("0", "1"):
        initial["punch_state"] = int(request.GET["state"])
        initial["note"] = "Missed OUT punch" if request.GET["state"] == "1" else "Missed IN punch"
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    form = ManualPunchForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        punch_dt = form.cleaned_data["punch_time"]
        punch_date = timezone.localdate(punch_dt)
        locked_run = locked_payroll_run_for_date(punch_date)
        if locked_run:
            form.add_error(
                "punch_time",
                f"Payroll for {punch_date:%B %Y} is {locked_run.get_status_display().lower()}. "
                "Manual punches for this month are blocked.",
            )
            return render(request, "attendance/manual_punch.html", {"form": form, "next": next_url})
        emp = form.cleaned_data["employee"]
        log = AttendanceLog.objects.create(
            employee=emp, device=None, device_user_id=emp.device_user_id,
            punch_time=punch_dt, punch_state=form.cleaned_data["punch_state"],
            verify_type=-1, source=AttendanceLog.SOURCE_MANUAL, note=form.cleaned_data["note"], created_by=request.user,
        )
        ActivityLog.log(request, "Manual punch added", emp, f"{timezone.localtime(log.punch_time):%Y-%m-%d %H:%M} - {log.note}")
        messages.success(request, "Manual punch added.")
        return redirect(safe_next(request, next_url, reverse("attendance:logs")))
    return render(request, "attendance/manual_punch.html", {"form": form, "next": next_url})


@staff_required
@require_POST
def delete_manual_punch(request, pk):
    from .corrections import locked_payroll_run_for_date

    log = get_object_or_404(AttendanceLog, pk=pk)
    if log.source == AttendanceLog.SOURCE_DEVICE:
        messages.error(request, "Punches downloaded from a device cannot be deleted.")
    else:
        punch_date = timezone.localdate(log.punch_time)
        locked_run = locked_payroll_run_for_date(punch_date)
        if locked_run:
            messages.error(
                request,
                f"Payroll for {punch_date:%B %Y} is {locked_run.get_status_display().lower()}. "
                "Deleting punches for this month is blocked.",
            )
            return redirect(safe_next(request, request.POST.get("next"), reverse("attendance:logs")))
        ActivityLog.log(request, "Manual punch deleted", log.employee or log.device_user_id,
                        f"{timezone.localtime(log.punch_time):%Y-%m-%d %H:%M} ({log.note})")
        log.delete()
        messages.success(request, "Manual punch deleted.")
    return redirect(safe_next(request, request.POST.get("next"), reverse("attendance:logs")))


# ---------------------------------------------------------------- attendance (main list)
ATTENDANCE_STATUSES = [
    ("present", "Present"), ("absent", "Absent"), ("late", "Late"), ("out_missing", "OUT missing"),
    ("in_office", "In office"), ("early", "Early leave"), ("half_day", "Half day"), ("leave", "Leave"),
    ("off", "Holiday / week off"), ("overtime", "Overtime"), ("short", "Short hours"), ("night_shift", "Night shift"),
]
PERIODS = [("today", "Today"), ("yesterday", "Yesterday"), ("this_week", "This week"), ("last_week", "Last week"),
           ("this_month", "This month"), ("last_month", "Last month")]
MAX_DAYS = 62


def _status_match(rec, status):
    return {
        "present": rec.has_punch, "absent": rec.status == "A", "late": rec.is_late, "out_missing": rec.out_missing,
        "in_office": rec.in_progress, "early": rec.is_early, "half_day": rec.status == "HD", "leave": rec.status == "L",
        "off": rec.status in ("H", "WO") or bool(rec.off_day), "overtime": bool(rec.overtime_minutes),
        "short": rec.short_hours, "night_shift": rec.is_night_shift,
    }.get(status, True)


def _period_range(period, today):
    if period == "yesterday":
        d = today - dt.timedelta(days=1)
        return d, d
    if period == "this_week":
        return today - dt.timedelta(days=today.weekday()), today
    if period == "last_week":
        start = today - dt.timedelta(days=today.weekday() + 7)
        return start, start + dt.timedelta(days=6)
    if period == "this_month":
        return today.replace(day=1), today
    if period == "last_month":
        last = today.replace(day=1) - dt.timedelta(days=1)
        return last.replace(day=1), last
    return today, today


@staff_required
def attendance_list(request):
    today = timezone.localdate()
    g = request.GET
    period = g.get("period", "")
    if g.get("from") or g.get("to"):
        period = "custom"
        date_from = parse_date(g.get("from"), today)
        date_to = parse_date(g.get("to"), date_from)
    else:
        period = period if period in dict(PERIODS) else "today"
        date_from, date_to = _period_range(period, today)
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    if (date_to - date_from).days >= MAX_DAYS:
        date_from = date_to - dt.timedelta(days=MAX_DAYS - 1)
        messages.info(request, f"Showing the last {MAX_DAYS} days of the selected range.")

    employees = Employee.objects.filter(status="active").select_related("department", "designation", "shift")
    q = g.get("q", "").strip()
    if q:
        employees = employees.filter(Q(name__icontains=q) | Q(device_user_id__iexact=q))
    for field in ("department", "designation", "shift"):
        if g.get(field, "").isdigit():
            employees = employees.filter(**{f"{field}_id": g[field]})
    emp_type = g.get("employment_type", "").strip()
    if emp_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        employees = employees.filter(employment_type=emp_type)
    employees = list(employees.order_by("name"))
    data = compute_attendance(employees, date_from, date_to)

    rows = [(e, rec) for e in employees for rec in data[e.pk].values() if rec.status]
    counts = {key: sum(1 for _, r in rows if _status_match(r, key)) for key, _ in ATTENDANCE_STATUSES}
    status = g.get("status", "")
    if status in dict(ATTENDANCE_STATUSES):
        rows = [row for row in rows if _status_match(row[1], status)]

    sort = g.get("sort", "date")
    sorters = {
        "date": lambda x: (-x[1].date.toordinal(), x[0].name.lower()),
        "name": lambda x: (x[0].name.lower(), -x[1].date.toordinal()),
        "in": lambda x: (x[1].first_in is None, x[1].first_in or dt.datetime.max),
        "late": lambda x: (-x[1].late_minutes, x[0].name.lower()),
        "worked": lambda x: (-x[1].worked_minutes, x[0].name.lower()),
    }
    rows.sort(key=sorters.get(sort, sorters["date"]))

    export = g.get("export")
    if export in ("xlsx", "csv") or (request.method == "POST" and "email_to" in request.POST):
        headers = ["Date", "Employee ID", "Name", "Department", "Employment type", "Shift", "Shift time", "IN", "OUT",
                   "Worked", "Late", "Early leave", "Overtime", "Status", "Remarks", "All punches"]
        out = []
        for e, r in rows:
            out_cell = fmt_t(r.last_out) or ("MISSING" if r.out_missing else ("In office" if r.in_progress else ""))
            remarks = ", ".join(x for x in [r.note, "Late" if r.is_late else "", "Short hours" if r.short_hours else "",
                                            r.holiday_name] if x)
            out.append([r.date, e.device_user_id, e.name, e.department.name if e.department_id else "",
                        e.get_employment_type_display(), r.shift_name, r.shift_window, fmt_t(r.first_in), out_cell,
                        r.worked, fmt_minutes(r.late_minutes) if r.is_late else "",
                        fmt_minutes(r.early_minutes) if r.is_early else "", r.overtime,
                        STATUS_LABELS.get(r.status, r.status), remarks, ", ".join(fmt_time(p) for p in r.punches)])
        name = f"attendance_{date_from}_{date_to}"
        if export == "csv":
            return csv_response(name, headers, out)
        resp = xlsx_response(name, "Attendance", headers, out, title=f"Attendance {date_from} to {date_to}",
                             col_widths={1: 12, 3: 26, 4: 18, 5: 16, 7: 13, 15: 30, 16: 30})
        if request.method == "POST" and "email_to" in request.POST:
            return _send_report_email(request, f"Attendance Report ({date_from} to {date_to})", name, resp)
        return resp

    # chips describing active filters, each with a link that removes just that filter
    lookups = {
        "department": dict(Department.objects.values_list("pk", "name")),
        "designation": dict(Designation.objects.values_list("pk", "name")),
        "shift": dict(Shift.objects.values_list("pk", "name")),
    }
    chips = []

    def without(*keys):
        params = g.copy()
        for k in keys + ("page",):
            params.pop(k, None)
        return "?" + params.urlencode()

    if period == "custom":
        chips.append((f"{date_from:%d %b} – {date_to:%d %b %Y}", without("from", "to")))
    elif period != "today":
        chips.append((dict(PERIODS)[period], without("period")))
    if q:
        chips.append((f'Search: "{q}"', without("q")))
    for field in ("department", "designation", "shift"):
        if g.get(field, "").isdigit():
            chips.append((f"{field.capitalize()}: {lookups[field].get(int(g[field]), '?')}", without(field)))
    if emp_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        chips.append((f"Type: {dict(Employee.EMPLOYMENT_TYPE_CHOICES)[emp_type]}", without("employment_type")))
    if status in dict(ATTENDANCE_STATUSES):
        chips.append((f"Status: {dict(ATTENDANCE_STATUSES)[status]}", without("status")))

    page = paginate(request, rows, 100)
    return render(request, "attendance/attendance_list.html", {
        "page": page, "date_from": date_from, "date_to": date_to, "period": period, "periods": PERIODS,
        "statuses": ATTENDANCE_STATUSES, "status": status, "counts": counts, "chips": chips, "q": q, "sort": sort,
        "departments": Department.objects.all(), "designations": Designation.objects.all(), "shifts": Shift.objects.all(),
        "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
        "total_rows": len(rows), "single_day": date_from == date_to,
    })


# ---------------------------------------------------------------- reports
@staff_required
def daily_report(request):
    day = parse_date(request.GET.get("date"), timezone.localdate())
    employees = report_employees(request)
    data = compute_attendance(employees, day, day)
    rows = [(e, data[e.pk][day]) for e in employees]
    status = request.GET.get("status", "")
    if status == "late":
        rows = [r for r in rows if r[1].is_late]
    elif status == "present":
        rows = [r for r in rows if r[1].has_punch]
    elif status == "out_missing":
        rows = [r for r in rows if r[1].out_missing]
    elif status:
        rows = [r for r in rows if r[1].status == status]
    summary = summarize(r[1] for r in rows)
    summary["off"] = summary.get("WO", 0) + summary.get("H", 0)
    if request.GET.get("export") == "xlsx" or (request.method == "POST" and "email_to" in request.POST):
        out = [(e.device_user_id, e.name, e.department.name if e.department else "", e.get_employment_type_display(),
                r.shift_name + (" (auto)" if r.shift_auto else ""),
                fmt_t(r.first_in), fmt_t(r.last_out), r.worked, fmt_minutes(r.late_minutes), fmt_minutes(r.early_minutes),
                r.overtime, r.label, len(r.punches)) for e, r in rows]
        resp = xlsx_response(f"daily_{day}", "Daily", ["Employee ID", "Name", "Department", "Employment type", "Shift",
                             "In", "Out", "Worked", "Late", "Early leave", "Overtime", "Status", "Punches"], out,
                             title=f"Daily attendance - {day:%d %b %Y}", col_widths={2: 26, 3: 18, 4: 16, 5: 22, 12: 18})
        if request.method == "POST" and "email_to" in request.POST:
            return _send_report_email(request, f"Daily Attendance - {day:%d %b %Y}", f"daily_{day}", resp)
        return resp
    return render(request, "attendance/daily_report.html", {
        "day": day, "rows": rows, "summary": summary, "departments": Department.objects.all(), "status": status,
        "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
        "prev_day": day - dt.timedelta(days=1), "next_day": day + dt.timedelta(days=1),
        "status_choices": [("present", "Present (any punch)"), ("A", "Absent"), ("late", "Late"), ("out_missing", "OUT punch missing"),
                           ("HD", "Half day"), ("L", "Leave")],
    })


def _monthly_summary_matrix(days, rows):
    headers = ["Employee ID", "Name", "Department", "Employment type"] + [d.strftime("%d") for d in days] + [
        "Present", "Absent", "Half day", "OUT missing", "Leave", "Holiday", "Weekly off", "Late", "Worked (h:m)", "Overtime (h:m)"]
    out = []
    for e, recs, s in rows:
        out.append([e.device_user_id, e.name, e.department.name if e.department else "",
                    e.get_employment_type_display()] + [r.code for r in recs] + [
            s["present_days"], s.get("A", 0), s.get("HD", 0), s.get("out_missing", 0), s.get("L", 0), s.get("H", 0),
            s.get("WO", 0), s["late"], s["worked"], s["overtime"]])
    widths = {2: 26, 3: 16, 4: 16}
    widths.update({i: 5 for i in range(5, 5 + len(days))})
    return headers, out, widths


def _monthly_inout_matrix(days, rows):
    summary_headers = [
        "Present", "Absent", "Half day", "OUT missing", "Leave", "Holiday",
        "Weekly off", "Late", "Worked (h:m)", "Overtime (h:m)",
    ]
    headers = ["Employee ID", "Name", "Department", "Employment type", "Row"] + [d.strftime("%d %a") for d in days] + summary_headers
    blank_summary = [""] * len(summary_headers)
    out = []
    for e, recs, s in rows:
        dept = e.department.name if e.department else ""
        emp_type = e.get_employment_type_display()
        out.append([e.device_user_id, e.name, dept, emp_type, "Status"] + [r.code for r in recs] + [
            s["present_days"], s.get("A", 0), s.get("HD", 0), s.get("out_missing", 0), s.get("L", 0),
            s.get("H", 0), s.get("WO", 0), s["late"], s["worked"], s["overtime"],
        ])
        out.append(["", "", "", "", "In"] + [fmt_t(r.first_in) for r in recs] + blank_summary)
        out.append(["", "", "", "", "Out"] + [
            fmt_t(r.last_out) or ("MISSING" if r.out_missing else "") for r in recs
        ] + blank_summary)
        out.append(["", "", "", "", "Hours"] + [r.worked for r in recs] + blank_summary)
    widths = {1: 12, 2: 24, 3: 16, 4: 16, 5: 8}
    widths.update({i: 10 for i in range(6, 6 + len(days))})
    return headers, out, widths


@staff_required
def monthly_register(request):
    first = parse_month(request.GET.get("month"))
    last = month_end(first)
    employees = report_employees(request)
    data = compute_attendance(employees, first, last)
    days = list(daterange(first, last))
    rows = []
    for e in employees:
        recs = [data[e.pk][d] for d in days]
        rows.append((e, recs, summarize(recs)))
    holidays = set(Holiday.objects.filter(date__range=(first, last)).values_list("date", flat=True))

    export = request.GET.get("export")
    is_email = request.method == "POST" and "email_to" in request.POST
    if export in ("xlsx", "xlsx_inout", "xlsx_daily", "csv", "csv_inout", "pdf") or is_email:
        fname = f"register_{first:%Y_%m}"
        sheet_title = first.strftime("%b %Y")
        if is_email or export == "xlsx":
            headers, out, widths = _monthly_summary_matrix(days, rows)
            resp = xlsx_response(fname, sheet_title, headers, out,
                                 title=f"Attendance register - {first:%B %Y}", col_widths=widths)
            if is_email:
                return _send_report_email(request, f"Monthly Register - {first:%B %Y}", fname, resp)
            return resp
        if export == "xlsx_inout":
            headers, out, widths = _monthly_inout_matrix(days, rows)
            return xlsx_response(f"{fname}_inout", sheet_title, headers, out,
                                 title=f"Attendance register (In / Out & Hours) - {first:%B %Y}", col_widths=widths)
        if export == "xlsx_daily":
            headers = ["Employee ID", "Name", "Department", "Employment type", "Date", "Day", "Shift",
                       "Status", "In", "Out", "Worked", "Late", "Early leave", "Overtime"]
            out = []
            for e, recs, _ in rows:
                dept = e.department.name if e.department else ""
                emp_type = e.get_employment_type_display()
                for r in recs:
                    out.append([
                        e.device_user_id, e.name, dept, emp_type,
                        r.date.isoformat(), r.date.strftime("%a"), r.shift_name,
                        r.label if r.status else "-",
                        fmt_t(r.first_in),
                        fmt_t(r.last_out) or ("MISSING" if r.out_missing else ""),
                        r.worked,
                        fmt_minutes(r.late_minutes) if r.is_late else "",
                        fmt_minutes(r.early_minutes) if r.is_early else "",
                        r.overtime,
                    ])
            return xlsx_response(f"{fname}_daily", sheet_title, headers, out,
                                 title=f"Daily In/Out Log - {first:%B %Y}",
                                 col_widths={1: 12, 2: 24, 3: 16, 4: 16, 5: 12, 7: 16, 8: 16})
        if export == "csv":
            headers, out, _ = _monthly_summary_matrix(days, rows)
            return csv_response(fname, headers, out)
        if export == "csv_inout":
            headers, out, _ = _monthly_inout_matrix(days, rows)
            return csv_response(f"{fname}_inout", headers, out)
        if export == "pdf":
            headers = ["ID", "Name", "Dept", "P", "A", "HD", "L", "H", "WO", "Late", "No OUT", "Hours", "OT"]
            out = [
                [e.device_user_id, e.name, e.department.name if e.department else "",
                 s["present_days"], s.get("A", 0), s.get("HD", 0), s.get("L", 0), s.get("H", 0),
                 s.get("WO", 0), s["late"], s.get("out_missing", 0), s["worked"], s["overtime"]]
                for e, _, s in rows
            ]
            return pdf_table_response(
                fname,
                f"Monthly Attendance Summary - {first:%B %Y}",
                f"{len(rows)} employee(s)",
                headers, out,
                col_widths=[10, 24, 18, 6, 6, 6, 6, 6, 6, 7, 8, 10, 10],
            )
    prev_month = (first - dt.timedelta(days=1)).replace(day=1)
    next_month = last + dt.timedelta(days=1)
    return render(request, "attendance/monthly_register.html", {
        "first": first, "days": days, "rows": rows, "holidays": holidays,
        "departments": Department.objects.all(), "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
        "prev_month": prev_month, "next_month": next_month,
        "legend": STATUS_LABELS,
    })


@staff_required
def late_report(request):
    today = timezone.localdate()
    date_from = parse_date(request.GET.get("from"), today.replace(day=1))
    date_to = parse_date(request.GET.get("to"), today)
    if (date_to - date_from).days > 92:
        date_to = date_from + dt.timedelta(days=92)
        messages.info(request, "Range limited to 3 months.")
    employees = report_employees(request)
    data = compute_attendance(employees, date_from, date_to)
    kind = request.GET.get("kind", "late")
    if kind not in ("all", "late", "early", "missed", "absent", "overtime"):
        kind = "late"
    try:
        min_minutes = max(0, int(request.GET.get("min_minutes") or 0))
    except ValueError:
        min_minutes = 0

    counts = {"all": 0, "late": 0, "early": 0, "missed": 0, "absent": 0, "overtime": 0}
    total_late_minutes = 0
    total_ot_minutes = 0
    rows = []
    by_emp = {}

    for e in employees:
        for d, r in sorted(data[e.pk].items()):
            is_late = r.is_late and r.late_minutes >= min_minutes
            is_early = r.is_early and r.early_minutes >= min_minutes
            is_missed = bool(r.out_missing)
            is_absent = r.status == "A"
            is_ot = r.overtime_minutes > 0 and r.overtime_minutes >= min_minutes
            any_exc = is_late or is_early or is_missed or is_absent or is_ot

            if is_late:
                counts["late"] += 1
                total_late_minutes += r.late_minutes
            if is_early:
                counts["early"] += 1
            if is_missed:
                counts["missed"] += 1
            if is_absent:
                counts["absent"] += 1
            if is_ot:
                counts["overtime"] += 1
                total_ot_minutes += r.overtime_minutes
            if any_exc:
                counts["all"] += 1

            matched = (
                (kind == "all" and any_exc)
                or (kind == "late" and is_late)
                or (kind == "early" and is_early)
                or (kind == "missed" and is_missed)
                or (kind == "absent" and is_absent)
                or (kind == "overtime" and is_ot)
            )
            if matched:
                rows.append((e, r))
                st = by_emp.setdefault(e.pk, {"employee": e, "count": 0, "late": 0, "early": 0, "ot": 0})
                st["count"] += 1
                st["late"] += r.late_minutes
                st["early"] += r.early_minutes
                st["ot"] += r.overtime_minutes

    rows.sort(key=lambda x: (x[1].date, x[0].name), reverse=True)
    top_employees = sorted(
        by_emp.values(),
        key=lambda x: (-x["count"], -(x["late"] + x["early"] + x["ot"]), x["employee"].name),
    )[:10]

    if request.GET.get("export") == "xlsx":
        out = [(r.date, e.device_user_id, e.name, e.department.name if e.department else "",
                e.get_employment_type_display(), fmt_t(r.first_in),
                fmt_t(r.last_out), fmt_minutes(r.late_minutes), fmt_minutes(r.early_minutes), r.overtime, r.label)
               for e, r in rows]
        return xlsx_response(f"{kind}_{date_from}_{date_to}", kind.capitalize(),
                             ["Date", "Employee ID", "Name", "Department", "Employment type", "In", "Out", "Late",
                              "Early leave", "Overtime", "Status"],
                             out, title=f"{kind.capitalize()} report {date_from} to {date_to}", col_widths={1: 12, 3: 26, 4: 18, 5: 16})

    yesterday = today - dt.timedelta(days=1)
    week_start = today - dt.timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    last_month_end = month_start - dt.timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    presets = [
        ("Today", today, today),
        ("Yesterday", yesterday, yesterday),
        ("This week", week_start, today),
        ("This month", month_start, today),
        ("Last month", last_month_start, last_month_end),
    ]
    kinds = [
        ("all", "All exceptions"),
        ("late", "Late arrivals"),
        ("early", "Early leaving"),
        ("missed", "OUT punch missing"),
        ("absent", "Absences"),
        ("overtime", "Overtime"),
    ]
    summary_cards = [
        {"key": k, "label": lbl, "count": counts[k]}
        for k, lbl in kinds
    ]
    return render(request, "attendance/exception_report.html", {
        "rows": rows, "date_from": date_from, "date_to": date_to, "kind": kind,
        "min_minutes": min_minutes,
        "departments": Department.objects.all(),
        "kinds": kinds,
        "summary_cards": summary_cards,
        "total_late_minutes": total_late_minutes,
        "total_ot_minutes": total_ot_minutes,
        "top_employees": top_employees,
        "presets": presets,
    })


@staff_required
def employee_card(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    first = parse_month(request.GET.get("month"))
    last = month_end(first)
    days = compute_attendance([employee], first, last)[employee.pk]
    recs = [days[d] for d in sorted(days)]
    summary = summarize(recs)

    export = request.GET.get("export")
    if export in ("csv", "xlsx", "pdf"):
        headers = ["Date", "Shift", "Status", "In", "Out", "Worked", "Late", "Early", "OT", "All punches"]
        rows = []
        for r in recs:
            rows.append([
                r.date.strftime("%a %d %b"),
                r.shift_name,
                r.label if r.status else "-",
                fmt_t(r.first_in),
                fmt_t(r.last_out) or ("MISSING" if r.out_missing else ("In office" if r.in_progress else "")),
                r.worked,
                fmt_minutes(r.late_minutes) if r.is_late else "",
                fmt_minutes(r.early_minutes) if r.is_early else "",
                r.overtime,
                ", ".join(fmt_time(p) for p in r.punches),
            ])
        fname = f"card_{employee.device_user_id}_{first:%Y_%m}"
        if export == "csv":
            return csv_response(fname, headers, rows)
        if export == "xlsx":
            return xlsx_response(
                fname, first.strftime("%b %Y"), headers, rows,
                title=f"{employee.name} (#{employee.device_user_id}) - {first:%B %Y}",
                col_widths={1: 14, 2: 18, 3: 18, 10: 28},
            )
        summary_line = (
            f"Present: {summary['present_days']} | Absent: {summary.get('A', 0)} | "
            f"Leave: {summary.get('L', 0)} | Late: {summary['late']} | "
            f"Worked: {summary['worked']} | OT: {summary['overtime']}"
        )
        return pdf_table_response(
            fname,
            f"{employee.name} (#{employee.device_user_id}) - Attendance Card",
            f"{first:%B %Y} | {employee.department or 'No department'} | Shift: {employee.shift_label}",
            headers, rows,
            col_widths=[14, 16, 16, 10, 10, 10, 8, 8, 8, 22],
            summary_line=summary_line,
        )

    return render(request, "attendance/employee_card.html", {
        "employee": employee, "first": first, "recs": recs, "summary": summary,
        "prev_month": (first - dt.timedelta(days=1)).replace(day=1), "next_month": last + dt.timedelta(days=1),
    })


# ---------------------------------------------------------------- leave & regularization (admin)
def leave_balances(employee, year=None):
    year = year or timezone.localdate().year
    y_start, y_end = dt.date(year, 1, 1), dt.date(year, 12, 31)
    approved = list(employee.leaves.filter(status="approved", start_date__lte=y_end, end_date__gte=y_start))
    pending = list(employee.leaves.filter(status="pending", start_date__lte=y_end, end_date__gte=y_start))

    def count_for(qs, lt_id):
        total = 0
        for lr in qs:
            if lr.leave_type_id == lt_id:
                s = max(lr.start_date, y_start)
                e = min(lr.end_date, y_end)
                total += (e - s).days + 1
        return total

    out = []
    for lt in LeaveType.objects.all():
        used = count_for(approved, lt.pk)
        pend = count_for(pending, lt.pk)
        out.append({
            "type": lt, "used": used, "pending": pend, "quota": lt.annual_quota,
            "left": max(0, lt.annual_quota - used) if lt.annual_quota else None,
        })
    return out


@staff_required
def leave_list(request):
    status = request.GET.get("status", "pending")
    qs = LeaveRequest.objects.select_related("employee", "leave_type", "reviewed_by")
    if status != "all":
        qs = qs.filter(status=status)
    page = paginate(request, qs, 50)
    return render(request, "attendance/leave_list.html", {"page": page, "status": status,
                                                          "statuses": LeaveRequest.STATUS_CHOICES})


@staff_required
def leave_create(request):
    from .corrections import locked_payroll_run_for_range

    form = LeaveRequestForm(request.POST or None, initial={"employee": request.GET.get("employee")})
    if request.method == "POST" and form.is_valid():
        lr = form.save(commit=False)
        locked_run = locked_payroll_run_for_range(lr.start_date, lr.end_date)
        if locked_run:
            form.add_error(
                None,
                f"Payroll for {locked_run.month:%B %Y} is {locked_run.get_status_display().lower()}. "
                "Leave entries for this month are blocked.",
            )
            return render(request, "attendance/leave_form.html", {"form": form})
        lr.status = LeaveRequest.STATUS_APPROVED
        lr.reviewed_by = request.user
        lr.reviewed_at = timezone.now()
        lr.review_note = "Added by administrator"
        lr.save()
        ActivityLog.log(request, "Leave added", lr.employee, f"{lr.leave_type} {lr.start_date} - {lr.end_date}")
        messages.success(request, "Leave recorded (approved).")
        return redirect("attendance:leaves")
    return render(request, "attendance/leave_form.html", {"form": form})


def _review(request, obj, on_approve=None):
    form = ReviewForm(request.POST)
    if not form.is_valid() or obj.status != "pending":
        messages.error(request, "This request was already handled." if obj.status != "pending" else "Invalid decision.")
        return False
    approve = form.cleaned_data["decision"] == "approve"
    obj.status = obj.STATUS_APPROVED if approve else obj.STATUS_REJECTED
    obj.reviewed_by = request.user
    obj.reviewed_at = timezone.now()
    obj.review_note = form.cleaned_data["note"]
    if approve and on_approve:
        on_approve(obj)
    obj.save()
    messages.success(request, f"Request {obj.get_status_display().lower()}.")
    return True


@staff_required
@require_POST
def leave_review(request, pk):
    from .corrections import locked_payroll_run_for_range

    lr = get_object_or_404(LeaveRequest, pk=pk)
    locked_run = locked_payroll_run_for_range(lr.start_date, lr.end_date)
    if locked_run:
        messages.error(
            request,
            f"Payroll for {locked_run.month:%B %Y} is {locked_run.get_status_display().lower()}. "
            "Leave approvals for this month are blocked.",
        )
        return redirect(safe_next(request, request.POST.get("next"), reverse("attendance:leaves")))
    if _review(request, lr):
        ActivityLog.log(request, f"Leave {lr.status}", lr.employee, f"{lr.start_date} - {lr.end_date}")
    return redirect(safe_next(request, request.POST.get("next"), reverse("attendance:leaves")))


@staff_required
def regularization_list(request):
    status = request.GET.get("status", "pending")
    qs = RegularizationRequest.objects.select_related("employee", "reviewed_by")
    if status != "all":
        qs = qs.filter(status=status)
    page = paginate(request, qs, 50)
    return render(request, "attendance/regularization_list.html", {"page": page, "status": status,
                                                                   "statuses": RegularizationRequest.STATUS_CHOICES})


@staff_required
@require_POST
def regularization_review(request, pk):
    from .corrections import locked_payroll_run_for_date

    reg = get_object_or_404(RegularizationRequest, pk=pk)
    locked_run = locked_payroll_run_for_date(reg.date)
    if locked_run:
        messages.error(
            request,
            f"Payroll for {reg.date:%B %Y} is {locked_run.get_status_display().lower()}. "
            "Regularization approvals for this month are blocked.",
        )
        return redirect("attendance:regularizations")

    def create_log(r):
        when = timezone.make_aware(dt.datetime.combine(r.date, r.time))
        r.created_log = AttendanceLog.objects.create(
            employee=r.employee, device=None, device_user_id=r.employee.device_user_id, punch_time=when,
            punch_state=r.punch_state, verify_type=-1, source=AttendanceLog.SOURCE_REGULARIZATION,
            note=f"Regularization: {r.reason[:150]}", created_by=request.user,
        )

    if _review(request, reg, on_approve=create_log):
        ActivityLog.log(request, f"Regularization {reg.status}", reg.employee, f"{reg.date} {reg.time}")
    return redirect("attendance:regularizations")


@staff_required
def corrections(request):
    from .corrections import apply_day_correction, attendance_audit_logs_for_month, locked_payroll_run_for_date
    from .models import LeaveType

    today = timezone.localdate()
    month_first = parse_month(request.GET.get("month") or request.POST.get("month"))
    if month_first > today.replace(day=1):
        month_first = today.replace(day=1)
    month_str = month_first.strftime("%Y-%m")
    locked_run = locked_payroll_run_for_date(month_first)

    employees = list(
        Employee.objects.filter(status=Employee.STATUS_ACTIVE)
        .select_related("department", "shift")
        .order_by("name")
    )
    emp_id = (request.GET.get("employee") or request.POST.get("employee") or "").strip()
    selected_employee = next((e for e in employees if str(e.pk) == emp_id), None)

    if request.method == "POST":
        form_kind = request.POST.get("form_kind", "").strip()
        target_emp = Employee.objects.filter(pk=request.POST.get("employee") or 0).first()
        redirect_url = f"{reverse('attendance:corrections')}?month={month_str}"
        if target_emp:
            redirect_url += f"&employee={target_emp.pk}"

        if not target_emp:
            messages.error(request, "Please select an employee.")
            return redirect(redirect_url)

        if form_kind == "day_action":
            try:
                target_date = dt.date.fromisoformat(request.POST.get("date", "").strip())
            except ValueError:
                messages.error(request, "Invalid date.")
                return redirect(redirect_url)
            action = request.POST.get("action", "").strip()
            lt_id = request.POST.get("leave_type", "").strip()
            lt = LeaveType.objects.filter(pk=lt_id).first() if lt_id.isdigit() else None
            reason = request.POST.get("reason", "").strip()
            ok, msg = apply_day_correction(
                request, target_emp, target_date, action, leave_type=lt, reason=reason
            )
            (messages.success if ok else messages.error)(request, msg)
            return redirect(redirect_url)

        if form_kind == "manual_punch":
            date_str = request.POST.get("date", "").strip()
            time_str = request.POST.get("time", "").strip()
            state_str = request.POST.get("punch_state", "0").strip()
            note = request.POST.get("note", "").strip()[:200]
            try:
                target_date = dt.date.fromisoformat(date_str)
                target_time = dt.time.fromisoformat(time_str)
            except ValueError:
                messages.error(request, "Please provide a valid date and time.")
                return redirect(redirect_url)
            if target_date > today:
                messages.error(request, "Future punches cannot be added.")
                return redirect(redirect_url)
            punch_locked = locked_payroll_run_for_date(target_date)
            if punch_locked:
                messages.error(
                    request,
                    f"Payroll for {target_date:%B %Y} is {punch_locked.get_status_display().lower()}. "
                    "Manual punches for this month are blocked.",
                )
                return redirect(redirect_url)
            if not note:
                messages.error(request, "Please enter a reason for accountability.")
                return redirect(redirect_url)
            punch_dt = timezone.make_aware(dt.datetime.combine(target_date, target_time))
            punch_state = 1 if state_str == "1" else 0
            log = AttendanceLog.objects.create(
                employee=target_emp,
                device=None,
                device_user_id=target_emp.device_user_id,
                punch_time=punch_dt,
                punch_state=punch_state,
                verify_type=-1,
                source=AttendanceLog.SOURCE_MANUAL,
                note=note,
                created_by=request.user,
            )
            ActivityLog.log(
                request,
                "Manual punch added",
                target_emp,
                f"{timezone.localtime(log.punch_time):%Y-%m-%d %H:%M} - {note}",
            )
            messages.success(request, f"Added manual punch for {target_emp.name} on {target_date:%d %b %Y}.")
            return redirect(redirect_url)

        messages.error(request, "Invalid correction action.")
        return redirect(redirect_url)

    month_days = []
    summary = None
    if selected_employee:
        range_end = min(month_end(month_first), today)
        days_map = compute_attendance([selected_employee], month_first, range_end)[selected_employee.pk]
        month_days = sorted(days_map.values(), key=lambda r: r.date, reverse=True)
        summary = summarize(days_map.values())

    return render(request, "attendance/corrections.html", {
        "month": month_first,
        "month_str": month_str,
        "today": today,
        "locked_run": locked_run,
        "employees": employees,
        "selected_employee": selected_employee,
        "month_days": month_days,
        "summary": summary,
        "leave_types": LeaveType.objects.order_by("name"),
        "audit_logs": attendance_audit_logs_for_month(month_first),
    })


@staff_required
def scheduled_reports(request):
    form = ScheduledReportForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        sched = form.save(commit=False)
        sched.created_by = request.user
        sched.save()
        ActivityLog.log(request, "Scheduled report created", sched.name, sched.get_frequency_display())
        messages.success(request, f"Scheduled report '{sched.name}' created.")
        return redirect("attendance:scheduled_reports")
    return render(request, "attendance/scheduled_reports.html", {
        "form": form,
        "schedules": ScheduledReport.objects.select_related("department"),
        "generated": GeneratedReport.objects.select_related("schedule")[:25],
    })


@staff_required
@require_POST
def scheduled_report_run(request, pk):
    from .reports import run_scheduled_report
    sched = get_object_or_404(ScheduledReport, pk=pk)
    gen = run_scheduled_report(sched)
    ActivityLog.log(request, "Scheduled report generated", sched.name, gen.status)
    messages.success(request, f"{sched.name}: {gen.status}.")
    return redirect("attendance:scheduled_reports")


@staff_required
@require_POST
def scheduled_report_toggle(request, pk):
    sched = get_object_or_404(ScheduledReport, pk=pk)
    sched.is_active = not sched.is_active
    sched.save(update_fields=["is_active"])
    messages.success(request, f"{sched.name} {'enabled' if sched.is_active else 'paused'}.")
    return redirect("attendance:scheduled_reports")


@staff_required
@require_POST
def scheduled_report_delete(request, pk):
    sched = get_object_or_404(ScheduledReport, pk=pk)
    name = sched.name
    sched.delete()
    ActivityLog.log(request, "Scheduled report deleted", name)
    messages.success(request, f"Deleted scheduled report '{name}'.")
    return redirect("attendance:scheduled_reports")


@staff_required
def generated_report_download(request, pk):
    gen = get_object_or_404(GeneratedReport, pk=pk)
    resp = HttpResponse(
        bytes(gen.file_data),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{gen.file_name}"'
    return resp


@staff_required
def shift_roster(request):
    """Visual weekly shift roster and ad-hoc weekly-off planner."""
    today = timezone.localdate()
    base_date = parse_date(request.GET.get("week") or request.POST.get("week"), today)
    week_start = base_date - dt.timedelta(days=base_date.weekday())  # Monday
    days = [week_start + dt.timedelta(days=i) for i in range(7)]

    if request.method == "POST":
        action = request.POST.get("action", "")
        qs_redirect = f"{reverse('attendance:roster')}?week={week_start.isoformat()}"
        dept_keep = request.POST.get("dept", "")
        if dept_keep:
            qs_redirect += f"&department={dept_keep}"

        if action == "toggle_wo":
            emp = get_object_or_404(Employee, pk=request.POST.get("employee_id"))
            d = parse_date(request.POST.get("date"), None)
            if d:
                existing = EmployeeWeeklyOff.objects.filter(employee=emp, date=d).first()
                if existing:
                    existing.delete()
                    messages.success(request, f"Removed extra weekly off for {emp.name} on {d:%d %b}.")
                else:
                    EmployeeWeeklyOff.objects.create(employee=emp, date=d, created_by=request.user)
                    messages.success(request, f"Marked extra weekly off for {emp.name} on {d:%d %b}.")
        elif action == "assign_shift":
            emp_ids = [int(x) for x in request.POST.getlist("employee_ids") if x.isdigit()]
            shift_id = request.POST.get("shift_id", "")
            shift_obj = Shift.objects.filter(pk=shift_id).first() if shift_id.isdigit() else None
            if emp_ids:
                Employee.objects.filter(pk__in=emp_ids).update(shift=shift_obj)
                label = shift_obj.name if shift_obj else "Default / Auto-detect"
                ActivityLog.log(request, "Roster shift assigned", f"{len(emp_ids)} staff -> {label}")
                messages.success(request, f"Assigned '{label}' to {len(emp_ids)} employee(s).")
            else:
                messages.warning(request, "Select at least one employee first.")
        elif action == "single_shift":
            emp = get_object_or_404(Employee, pk=request.POST.get("employee_id"))
            shift_id = request.POST.get("shift_id", "")
            shift_obj = Shift.objects.filter(pk=shift_id).first() if shift_id.isdigit() else None
            emp.shift = shift_obj
            emp.save(update_fields=["shift"])
            messages.success(request, f"Updated shift for {emp.name}.")
        return redirect(qs_redirect)

    employees = Employee.objects.filter(status="active").select_related("department", "shift", "location")
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        employees = employees.filter(location_id=int(active_loc))
    dept_id = request.GET.get("department", "").strip()
    if dept_id.isdigit():
        employees = employees.filter(department_id=int(dept_id))

    employees = list(employees.order_by("name"))
    wo_set = set()
    work_set = set()
    for emp_id, d, is_work in EmployeeWeeklyOff.objects.filter(
        employee__in=employees, date__range=(days[0], days[-1])
    ).values_list("employee_id", "date", "is_working_day"):
        if is_work:
            work_set.add((emp_id, d))
        else:
            wo_set.add((emp_id, d))
    default_shift = SystemSetting.get().default_shift
    roster_rows = []
    for e in employees:
        eff_shift = e.shift or default_shift
        shift_wos = eff_shift.weekly_off_set if eff_shift else set()
        cells = []
        for d in days:
            is_adhoc_wo = (e.pk, d) in wo_set
            is_work_override = (e.pk, d) in work_set
            is_shift_wo = d.weekday() in shift_wos and not is_work_override
            cells.append({
                "date": d,
                "is_adhoc_wo": is_adhoc_wo,
                "is_shift_wo": is_shift_wo,
                "is_wo": is_adhoc_wo or is_shift_wo,
            })
        roster_rows.append({"employee": e, "eff_shift": eff_shift, "cells": cells})

    return render(request, "attendance/roster.html", {
        "week_start": week_start,
        "week_end": days[-1],
        "prev_week": (week_start - dt.timedelta(days=7)).isoformat(),
        "next_week": (week_start + dt.timedelta(days=7)).isoformat(),
        "days": days,
        "today": today,
        "roster_rows": roster_rows,
        "shifts": Shift.objects.all(),
        "departments": Department.objects.all(),
        "filter_dept": dept_id,
    })


shift_crud = SimpleCrud(
    Shift, ShiftForm, "shift", "Shifts",
    [("Name", "name"), ("Start", lambda o: fmt_time(o.start_time)), ("End", lambda o: fmt_time(o.end_time)),
     ("Grace in/out", lambda o: f"{o.grace_in_minutes} / {o.grace_out_minutes} min"),
     ("Full / half day", lambda o: f"{fmt_minutes(o.full_day_minutes) or '-'} / {fmt_minutes(o.half_day_minutes) or '-'} h"),
     ("Weekly off", "weekly_off_labels"),
     ("Allowance/day", lambda o: o.shift_allowance or "—"),
     ("Auto-detect", lambda o: (fmt_time(dt.datetime.combine(dt.date.today(), o.start_time) - dt.timedelta(minutes=o.detect_before_minutes))
                                + "–" + fmt_time(dt.datetime.combine(dt.date.today(), o.start_time) + dt.timedelta(minutes=o.detect_after_minutes)))
      if o.auto_detect else "No"),
     ("Fixed employees", lambda o: o.employees.count())],
    help_text="Employees with a fixed shift always use it. Employees without one get, each day, the auto-detect "
              "shift whose window (Auto-detect column) contains their first punch – or the default shift when "
              "auto-detection is off in Settings. Weekly offs: 0=Mon ... 6=Sun.",
)
holiday_crud = SimpleCrud(Holiday, HolidayForm, "holiday", "Holidays",
                          [("Date", lambda o: o.date.strftime("%a, %d %b %Y")), ("Name", "name")],
                          ordering=["-date"])
leavetype_crud = SimpleCrud(LeaveType, LeaveTypeForm, "leavetype", "Leave types",
                            [("Name", "name"), ("Code", "code"),
                             ("Days / year", lambda o: o.annual_quota or "Unlimited"),
                             ("Max / month", lambda o: o.monthly_quota or "Unlimited"),
                             ("Paid", lambda o: "Yes" if o.is_paid else "No")])
