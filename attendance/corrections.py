"""Shared helpers for attendance corrections, payroll-lock guards, and audit trail."""

import datetime as dt

from django.utils import timezone

from core.models import ActivityLog

ATTENDANCE_AUDIT_ACTIONS = (
    "Manual punch added",
    "Manual punch deleted",
    "Leave added",
    "Leave approved",
    "Leave rejected",
    "Regularization approved",
    "Regularization rejected",
    "Weekly off added",
    "Weekly off updated",
    "Marked normal working day",
)


def locked_payroll_run_for_date(target_date):
    """Return the locked/paid PayrollRun covering target_date's month, or None."""
    from payroll.models import PayrollRun

    if not target_date:
        return None
    month_first = target_date.replace(day=1)
    return PayrollRun.objects.filter(
        month=month_first,
        status__in=(PayrollRun.STATUS_LOCKED, PayrollRun.STATUS_PAID),
    ).first()


def locked_payroll_run_for_range(start_date, end_date):
    """Return the first locked/paid PayrollRun overlapping [start_date, end_date], or None."""
    from payroll.models import PayrollRun

    if not start_date or not end_date:
        return None
    if end_date < start_date:
        start_date, end_date = end_date, start_date
    months = []
    cur = start_date.replace(day=1)
    end_first = end_date.replace(day=1)
    while cur <= end_first:
        months.append(cur)
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)
    return PayrollRun.objects.filter(
        month__in=months,
        status__in=(PayrollRun.STATUS_LOCKED, PayrollRun.STATUS_PAID),
    ).order_by("month").first()


def apply_day_correction(request, employee, target_date, action, *, leave_type=None, reason=""):
    """Apply a leave, weekly-off, or working-day correction with payroll lock & audit logging."""
    from attendance.models import EmployeeWeeklyOff, LeaveRequest
    from core.models import SystemSetting

    today = timezone.localdate()
    if target_date > today:
        return False, "Future dates cannot be marked from here."

    locked_run = locked_payroll_run_for_date(target_date)
    if locked_run:
        return False, (
            f"Payroll for {target_date:%B %Y} is {locked_run.get_status_display().lower()}. "
            "Attendance edits for this month are blocked."
        )

    clean_reason = (reason or "").strip()[:200]
    reason_suffix = f" | Reason: {clean_reason}" if clean_reason else ""

    if action == "leave":
        if not leave_type:
            return False, "Please select a leave type."
        if LeaveRequest.objects.filter(
            employee=employee,
            status__in=(LeaveRequest.STATUS_PENDING, LeaveRequest.STATUS_APPROVED),
            start_date__lte=target_date,
            end_date__gte=target_date,
        ).exists():
            return False, f"A leave request already exists for {target_date:%d %b %Y}."
        LeaveRequest.objects.create(
            employee=employee,
            leave_type=leave_type,
            start_date=target_date,
            end_date=target_date,
            reason=clean_reason,
            status=LeaveRequest.STATUS_APPROVED,
            reviewed_by=request.user,
            reviewed_at=timezone.now(),
            review_note="Added by administrator",
        )
        EmployeeWeeklyOff.objects.filter(employee=employee, date=target_date, is_working_day=False).delete()
        ActivityLog.log(request, "Leave added", employee, f"{leave_type.code} {target_date}{reason_suffix}")
        return True, f"Marked {employee.name} on {target_date:%d %b %Y} as {leave_type.name}."

    if action == "weekly_off":
        _, created = EmployeeWeeklyOff.objects.update_or_create(
            employee=employee,
            date=target_date,
            defaults={"is_working_day": False, "note": clean_reason, "created_by": request.user},
        )
        act = "Weekly off added" if created else "Weekly off updated"
        ActivityLog.log(request, act, employee, f"{target_date}{reason_suffix}")
        return True, f"Marked {employee.name} on {target_date:%d %b %Y} as Weekly off."

    if action == "working_day":
        eff_shift = employee.shift or SystemSetting.get().default_shift
        shift_wos = eff_shift.weekly_off_set if eff_shift else set()
        if target_date.weekday() in shift_wos:
            EmployeeWeeklyOff.objects.update_or_create(
                employee=employee,
                date=target_date,
                defaults={"is_working_day": True, "note": clean_reason, "created_by": request.user},
            )
        else:
            EmployeeWeeklyOff.objects.filter(employee=employee, date=target_date).delete()
        ActivityLog.log(request, "Marked normal working day", employee, f"{target_date}{reason_suffix}")
        return True, f"Marked {employee.name} on {target_date:%d %b %Y} as a normal working day."

    return False, "Invalid action."


def attendance_audit_logs_for_month(month_first, limit=150):
    """Return recent ActivityLog entries for attendance edits affecting month_first."""
    month_prefix = month_first.strftime("%Y-%m-")
    return list(
        ActivityLog.objects.filter(
            action__in=ATTENDANCE_AUDIT_ACTIONS,
            details__contains=month_prefix,
        )
        .select_related("user")
        .order_by("-created_at")[:limit]
    )
