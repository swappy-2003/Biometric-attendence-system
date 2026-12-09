import datetime as dt
import io
import logging
from collections import defaultdict

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from core.excel import HEADER_FILL, safe_cell
from core.mailer import is_email_configured, send_portal_email
from core.timefmt import fmt_time
from employees.models import Employee, InsurancePolicy, LicenceVehicle

from .engine import STATUS_LABELS, compute_attendance, fmt_minutes, summarize
from .models import GeneratedReport, ScheduledReport

log = logging.getLogger("attendance")


def _write_sheet(ws, title, headers, rows, col_widths=None):
    start_row = 1
    if title:
        ws.cell(row=1, column=1, value=title).font = Font(bold=True, size=13)
        start_row = 3
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=start_row, column=col, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for r, row in enumerate(rows, start_row + 1):
        for col, value in enumerate(row, 1):
            ws.cell(row=r, column=col, value=safe_cell(value))
    for col, h in enumerate(headers, 1):
        width = (col_widths or {}).get(col) or max(10, min(36, len(str(h)) + 4))
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)


def _period_for(schedule, today):
    end = today - dt.timedelta(days=1)
    if schedule.frequency == ScheduledReport.FREQ_WEEKLY:
        start = end - dt.timedelta(days=6)
    else:
        start = end
    return start, end


def build_scheduled_report_xlsx(schedule, today=None):
    """Build a department-wise or employee-wise Excel workbook for `schedule`."""
    today = today or timezone.localdate()
    start, end = _period_for(schedule, today)

    qs = Employee.objects.filter(status="active").select_related("department", "shift")
    if schedule.department_id:
        qs = qs.filter(department_id=schedule.department_id)
    if schedule.employment_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        qs = qs.filter(employment_type=schedule.employment_type)
    employees = list(qs.order_by("department__name", "name"))

    if schedule.scope == ScheduledReport.SCOPE_HR_DIGEST:
        wb = Workbook()
        prob_rows, comp_rows, cel_rows = _hr_digest_data(employees, today)
        ws1 = wb.active
        ws1.title = "Probation Due (60d)"
        _write_sheet(ws1, f"Probation Due (Next 60 Days · {today:%d %b %Y})",
                     ["Employee ID", "Name", "Department", "Probation End Date"], prob_rows,
                     col_widths={2: 26, 3: 18, 4: 18})
        ws2 = wb.create_sheet("Expiring Compliance (60d)")
        _write_sheet(ws2, f"Expiring Insurance & Licences (Next 60 Days · {today:%d %b %Y})",
                     ["Type", "ID / Policy #", "Title / Provider", "Employee", "Expiry Date"], comp_rows,
                     col_widths={1: 18, 2: 20, 3: 26, 4: 24, 5: 16})
        ws3 = wb.create_sheet("Celebrations (30d)")
        _write_sheet(ws3, f"Birthdays & Work Anniversaries (Next 30 Days · {today:%d %b %Y})",
                     ["Employee ID", "Name", "Department", "Milestone", "Date"], cel_rows,
                     col_widths={2: 26, 3: 18, 4: 20, 5: 14})
        buf = io.BytesIO()
        wb.save(buf)
        slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in schedule.name.lower()).strip("_") or "hr_digest"
        return f"{slug}_{today:%Y%m%d}.xlsx", buf.getvalue(), today, today

    data = compute_attendance(employees, start, end, today=today)
    emp_summaries = []
    dept_buckets = defaultdict(list)
    for e in employees:
        recs = list(data[e.pk].values())
        s = summarize(recs)
        emp_summaries.append((e, recs, s))
        dname = e.department.name if e.department_id else "No department"
        dept_buckets[dname].append((e, recs, s))

    wb = Workbook()
    period_label = f"{start:%d %b %Y}" if start == end else f"{start:%d %b %Y} to {end:%d %b %Y}"

    emp_headers = [
        "Employee ID", "Name", "Department", "Employment type",
        "Present", "Half day", "Absent", "Leave", "Off / Holiday", "Late", "OUT missing", "Worked", "Overtime",
    ]
    emp_rows = [
        [
            e.device_user_id, e.name, e.department.name if e.department_id else "", e.get_employment_type_display(),
            s["present_days"], s.get("HD", 0), s.get("A", 0), s.get("L", 0),
            s.get("WO", 0) + s.get("H", 0), s["late"], s.get("out_missing", 0), s["worked"], s["overtime"],
        ]
        for e, _, s in emp_summaries
    ]

    if schedule.scope == ScheduledReport.SCOPE_DEPARTMENT:
        ws = wb.active
        ws.title = "Department Summary"
        dept_headers = [
            "Department", "Employees", "Present days", "Half days", "Absent", "Leave",
            "Off / Holiday", "Late", "OUT missing", "Worked", "Overtime",
        ]
        dept_rows = []
        for dname in sorted(dept_buckets):
            items = dept_buckets[dname]
            all_recs = [r for _, recs, _ in items for r in recs]
            ds = summarize(all_recs)
            dept_rows.append([
                dname, len(items), ds["present_days"], ds.get("HD", 0), ds.get("A", 0), ds.get("L", 0),
                ds.get("WO", 0) + ds.get("H", 0), ds["late"], ds.get("out_missing", 0), ds["worked"], ds["overtime"],
            ])
        _write_sheet(ws, f"{schedule.name} - Department Summary ({period_label})", dept_headers, dept_rows,
                     col_widths={1: 24})
        ws2 = wb.create_sheet("Employee Breakdown")
        _write_sheet(ws2, f"Employee Breakdown ({period_label})", emp_headers, emp_rows,
                     col_widths={2: 26, 3: 18, 4: 16})
    else:
        ws = wb.active
        ws.title = "Employee Summary"
        _write_sheet(ws, f"{schedule.name} - Employee Summary ({period_label})", emp_headers, emp_rows,
                     col_widths={2: 26, 3: 18, 4: 16})
        ws2 = wb.create_sheet("Daily Detail")
        detail_headers = [
            "Date", "Employee ID", "Name", "Department", "Shift", "IN", "OUT", "Worked", "Late", "Overtime", "Status",
        ]
        detail_rows = []
        for e, recs, _ in emp_summaries:
            for r in sorted(recs, key=lambda x: x.date):
                if not r.status:
                    continue
                detail_rows.append([
                    r.date.isoformat(), e.device_user_id, e.name, e.department.name if e.department_id else "",
                    r.shift_name, fmt_time(r.first_in), fmt_time(r.last_out), r.worked,
                    fmt_minutes(r.late_minutes) if r.is_late else "", r.overtime,
                    STATUS_LABELS.get(r.status, r.status),
                ])
        _write_sheet(ws2, f"Daily Detail ({period_label})", detail_headers, detail_rows,
                     col_widths={1: 12, 3: 26, 4: 18, 5: 18, 11: 18})

    buf = io.BytesIO()
    wb.save(buf)
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in schedule.name.lower()).strip("_") or "report"
    filename = f"{slug}_{start:%Y%m%d}_{end:%Y%m%d}.xlsx"
    return filename, buf.getvalue(), start, end


def _hr_digest_data(employees, today):
    in_60 = today + dt.timedelta(days=60)
    prob_rows = [
        [e.device_user_id, e.name, e.department.name if e.department_id else "", e.probation_end_date.isoformat()]
        for e in sorted(
            (e for e in employees if e.probation_end_date and today <= e.probation_end_date <= in_60),
            key=lambda x: x.probation_end_date,
        )
    ]
    comp_rows = []
    for p in InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE, expiry_date__lte=in_60).select_related("employee"):
        comp_rows.append(["Insurance", p.policy_number, p.provider, p.employee.name if p.employee else "Company / Group", p.expiry_date.isoformat()])
    for lv in LicenceVehicle.objects.filter(status=LicenceVehicle.STATUS_ACTIVE, expiry_date__isnull=False, expiry_date__lte=in_60).select_related("employee"):
        comp_rows.append([lv.get_record_type_display(), lv.identifier, lv.title, lv.employee.name if lv.employee else "—", lv.expiry_date.isoformat()])

    cel_rows = []
    for e in employees:
        for kind, src in (("Birthday", e.birthday), ("Work Anniversary", e.join_date)):
            if not src:
                continue
            try:
                nxt = src.replace(year=today.year)
            except ValueError:
                nxt = src.replace(year=today.year, day=28)
            if nxt < today:
                try:
                    nxt = src.replace(year=today.year + 1)
                except ValueError:
                    nxt = src.replace(year=today.year + 1, day=28)
            if 0 <= (nxt - today).days <= 30:
                cel_rows.append([e.device_user_id, e.name, e.department.name if e.department_id else "", kind, nxt.isoformat()])
    cel_rows.sort(key=lambda r: r[4])
    return prob_rows, comp_rows, cel_rows


def run_scheduled_report(schedule, today=None):
    """Generate and archive `schedule`, emailing it when recipients and EMAIL_HOST are configured."""
    filename, data, start, end = build_scheduled_report_xlsx(schedule, today=today)
    recipients = schedule.recipient_list()
    emailed_to = ""
    status = "Generated"

    if recipients:
        if is_email_configured():
            try:
                period = f"{start:%d %b %Y}" if start == end else f"{start:%d %b %Y} – {end:%d %b %Y}"
                body = f"Attached is the scheduled {schedule.get_scope_display().lower()} for {period}."
                if schedule.scope == ScheduledReport.SCOPE_HR_DIGEST:
                    emp_qs = Employee.objects.filter(status="active").select_related("department")
                    if schedule.department_id:
                        emp_qs = emp_qs.filter(department_id=schedule.department_id)
                    prob_rows, comp_rows, cel_rows = _hr_digest_data(list(emp_qs), start)
                    body = (
                        f"HR Digest Summary ({period}):\n"
                        f"- Probation due (next 60 days): {len(prob_rows)}\n"
                        f"- Expiring insurance & licences (next 60 days / overdue): {len(comp_rows)}\n"
                        f"- Birthdays & work anniversaries (next 30 days): {len(cel_rows)}\n\n"
                        f"Please see the attached Excel workbook for full details."
                    )
                send_portal_email(
                    subject=f"{schedule.name} ({period})",
                    body=body,
                    to=recipients,
                    attachments=[(filename, data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")],
                )
                emailed_to = ", ".join(recipients)
                status = f"Emailed to {len(recipients)} recipient(s)"
            except Exception as exc:
                log.exception("Failed to email scheduled report %s", schedule.pk)
                status = f"Generated (email failed: {str(exc)[:120]})"
        else:
            status = "Generated (configure Email/SMTP in Settings)"

    gen = GeneratedReport.objects.create(
        schedule=schedule,
        file_name=filename,
        file_data=data,
        period_start=start,
        period_end=end,
        emailed_to=emailed_to,
        status=status,
    )
    ScheduledReport.objects.filter(pk=schedule.pk).update(last_run_at=timezone.now(), last_status=status[:200])
    return gen


def run_due_scheduled_reports(now=None):
    """Run any active ScheduledReport whose run_time has arrived and has not run for this cycle."""
    local_now = timezone.localtime(now) if now else timezone.localtime()
    today = local_now.date()
    ran = []
    for sched in ScheduledReport.objects.filter(is_active=True):
        if local_now.time() < sched.run_time:
            continue
        if sched.frequency == ScheduledReport.FREQ_WEEKLY and local_now.weekday() != 0:
            continue
        if sched.last_run_at and timezone.localtime(sched.last_run_at).date() >= today:
            continue
        try:
            ran.append(run_scheduled_report(sched, today=today))
        except Exception:
            log.exception("Failed running scheduled report %s", sched.pk)
    return ran
