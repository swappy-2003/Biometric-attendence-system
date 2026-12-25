import calendar
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP

from attendance.engine import compute_attendance
from employees.models import Employee

from .models import EmployeeLoan, EmployeeSalary, ExpenseClaim, Payslip, SalaryComponent

TWO_DP = Decimal("0.01")
ONE_DP = Decimal("0.1")


def _q2(val):
    return Decimal(val).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _q1(val):
    return Decimal(val).quantize(ONE_DP, rounding=ROUND_HALF_UP)


def seed_default_components():
    """Create standard earning and deduction components if they do not exist yet."""
    defaults = [
        ("Basic Salary", "BASIC", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("15000.00"), True, 10),
        ("House Rent Allowance (HRA)", "HRA", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_PCT_BASIC, Decimal("40.00"), True, 20),
        ("Conveyance Allowance", "CONV", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("1600.00"), True, 30),
        ("Provident Fund (PF)", "PF", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_PCT_BASIC, Decimal("12.00"), False, 40),
        ("Professional Tax (PT)", "PT", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("200.00"), False, 50),
    ]
    created = 0
    for name, code, kind, calc_type, amt, pro_rata, order in defaults:
        _, was_created = SalaryComponent.objects.get_or_create(
            code=code,
            defaults={
                "name": name, "kind": kind, "calc_type": calc_type,
                "default_amount": amt, "is_pro_rata": pro_rata, "sort_order": order,
            },
        )
        if was_created:
            created += 1
    return created


def seed_hospital_payslip_preset():
    """Create the full hospital/enterprise payslip components & CL/SL/PL/ML leave types."""
    from attendance.models import LeaveType

    leave_defs = [
        ("Casual Leave", "CL", 12, True),
        ("Sick Leave", "SL", 7, True),
        ("Privilege Leave", "PL", 15, True),
        ("Maternity / Medical Leave", "ML", 0, True),
    ]
    for name, code, quota, is_paid in leave_defs:
        LeaveType.objects.get_or_create(code=code, defaults={"name": name, "annual_quota": quota, "is_paid": is_paid})

    comp_defs = [
        ("BASIC", "BASIC", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 10),
        ("D.A.", "DA", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 20),
        ("SP. DA", "SP_DA", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 30),
        ("MEDICAL ALLOW", "MED_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 40),
        ("TEA ALLOW", "TEA_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 50),
        ("EXTRA WORK SAL", "EXTRA_WORK", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 60),
        ("SPECIAL ALLOW", "SP_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 70),
        ("HOUSE RENT", "HRA", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_PCT_BASIC, Decimal("0.00"), True, 80),
        ("EXTRA ALLOW", "EXTRA_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 90),
        ("WASHING ALLOW", "WASH_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 100),
        ("NIGHTS", "NIGHTS", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 110),
        ("TRAVELLING ALL", "TRAVEL_ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 120),
        ("DIFFERENCE", "DIFF", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 130),
        ("ADVANCE", "ADVANCE", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 140),
        ("PROV. FUND", "PF", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_PCT_BASIC, Decimal("12.00"), False, 150),
        ("LIC PREMIUM", "LIC", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 160),
        ("PROF. TAX", "PT", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("200.00"), False, 170),
        ("SOCIETY CONTRI.", "SOCIETY", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 180),
        ("LOAN DEDUCT.", "LOAN_DED", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 190),
        ("LABOUR WELFARE", "LWF", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 200),
    ]
    created = 0
    for name, code, kind, calc_type, amt, pro_rata, order in comp_defs:
        _, was_created = SalaryComponent.objects.get_or_create(
            code=code,
            defaults={
                "name": name, "kind": kind, "calc_type": calc_type,
                "default_amount": amt, "is_pro_rata": pro_rata, "sort_order": order,
            },
        )
        if was_created:
            created += 1
    return created


def calculate_payslip_data(
    assignment, recs, total_days,
    bonus=Decimal("0.00"), other_deduction=Decimal("0.00"), arrears=Decimal("0.00"), run_month=None,
):
    """Compute attendance counts, line items, and totals for one employee's month."""
    present_days = Decimal("0.0")
    paid_leave_days = Decimal("0.0")
    absent_days = Decimal("0.0")
    off_days = Decimal("0.0")
    late_count = 0
    overtime_minutes = 0
    shift_allowance_pay = Decimal("0.00")
    leave_breakdown = {}

    emp = assignment.employee
    join_date = getattr(emp, "join_date", None)
    exit_date = getattr(emp, "exit_date", None)

    for r in recs:
        if not r.status:
            continue
        if join_date and r.date < join_date:
            continue
        if exit_date and r.date > exit_date:
            continue
        day_allow = Decimal(str(getattr(r, "shift_allowance", 0) or 0))
        if r.status == "P":
            present_days += Decimal("1.0")
            shift_allowance_pay += day_allow
        elif r.status == "HD":
            present_days += Decimal("0.5")
            shift_allowance_pay += day_allow * Decimal("0.5")
        elif r.status == "A":
            absent_days += Decimal("1.0")
        elif r.status == "L":
            code = (r.leave_code or "L").upper()
            leave_breakdown[code] = leave_breakdown.get(code, 0.0) + 1.0
            if r.leave_is_paid:
                paid_leave_days += Decimal("1.0")
        elif r.status in ("WO", "H"):
            off_days += Decimal("1.0")
        if r.is_late:
            late_count += 1
        overtime_minutes += r.overtime_minutes

    structure = assignment.structure
    late_penalty = Decimal("0.0")
    if structure.late_penalty_after > 0:
        late_penalty = Decimal(late_count // structure.late_penalty_after) * Decimal("0.5")

    payable_days = min(
        Decimal(total_days),
        max(Decimal("0.0"), present_days + paid_leave_days + off_days - late_penalty),
    )
    lop_days = max(Decimal("0.0"), Decimal(total_days) - payable_days)
    pro_rata = (payable_days / Decimal(total_days)) if total_days else Decimal("0")

    items = list(structure.items.select_related("component").all())
    earnings = []
    deductions = []
    basic_amount = Decimal("0.00")

    # Pass 1: resolve BASIC first so % of Basic components have the base amount
    for item in items:
        comp = item.component
        if not comp.is_active or comp.code != "BASIC":
            continue
        raw = assignment.basic_override if assignment.basic_override is not None else item.amount
        amt = _q2(raw * pro_rata) if comp.is_pro_rata else _q2(raw)
        basic_amount = amt
        earnings.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    # Pass 2: fixed & % of Basic earnings
    for item in items:
        comp = item.component
        if not comp.is_active or comp.kind != SalaryComponent.KIND_EARNING or comp.code == "BASIC":
            continue
        if comp.calc_type == SalaryComponent.CALC_FIXED:
            amt = _q2(item.amount * pro_rata) if comp.is_pro_rata else _q2(item.amount)
        elif comp.calc_type == SalaryComponent.CALC_PCT_BASIC:
            base = min(basic_amount, comp.wage_cap) if comp.wage_cap is not None else basic_amount
            amt = _q2(base * item.amount / Decimal("100"))
        else:
            amt = Decimal("0.00")
        earnings.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    shift_allowance_pay = _q2(shift_allowance_pay)
    if shift_allowance_pay > 0:
        earnings.append({"code": "SHIFT_ALLOW", "name": "Shift Allowance", "kind": "earning", "amount": str(shift_allowance_pay)})

    ot_rate = assignment.overtime_hourly_rate if assignment.overtime_hourly_rate is not None else structure.overtime_hourly_rate
    overtime_pay = _q2((Decimal(overtime_minutes) / Decimal("60")) * (ot_rate or Decimal("0")))
    if overtime_pay > 0:
        earnings.append({"code": "OT", "name": "Overtime Pay", "kind": "earning", "amount": str(overtime_pay)})

    arrears = _q2(arrears or 0)
    if arrears > 0:
        earnings.append({"code": "ARREARS", "name": "Arrears / Retro Pay", "kind": "earning", "amount": str(arrears)})

    bonus = _q2(bonus or 0)
    if bonus > 0:
        earnings.append({"code": "BONUS", "name": "Bonus / Incentive", "kind": "earning", "amount": str(bonus)})

    reimb_total = _q2(
        sum((c.amount for c in ExpenseClaim.objects.filter(employee=assignment.employee, status=ExpenseClaim.STATUS_APPROVED)), Decimal("0.00"))
    )
    if reimb_total > 0:
        earnings.append({"code": "REIMB", "name": "Expense Reimbursement", "kind": "earning", "amount": str(reimb_total)})

    gross_earnings = _q2(sum(Decimal(x["amount"]) for x in earnings))

    # Pass 3: deductions (fixed, % of Basic, % of Gross) with optional wage caps & gross thresholds
    for item in items:
        comp = item.component
        if not comp.is_active or comp.kind != SalaryComponent.KIND_DEDUCTION:
            continue
        if comp.min_gross is not None and gross_earnings < comp.min_gross:
            amt = Decimal("0.00")
        elif comp.gross_limit is not None and gross_earnings > comp.gross_limit:
            amt = Decimal("0.00")
        elif comp.calc_type == SalaryComponent.CALC_FIXED:
            amt = _q2(item.amount * pro_rata) if comp.is_pro_rata else _q2(item.amount)
        elif comp.calc_type == SalaryComponent.CALC_PCT_BASIC:
            base = min(basic_amount, comp.wage_cap) if comp.wage_cap is not None else basic_amount
            amt = _q2(base * item.amount / Decimal("100"))
        elif comp.calc_type == SalaryComponent.CALC_PCT_GROSS:
            base = min(gross_earnings, comp.wage_cap) if comp.wage_cap is not None else gross_earnings
            amt = _q2(base * item.amount / Decimal("100"))
        else:
            amt = Decimal("0.00")
        deductions.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    other_deduction = _q2(other_deduction or 0)
    if other_deduction > 0:
        deductions.append({"code": "OTHER_DED", "name": "Other Deduction", "kind": "deduction", "amount": str(other_deduction)})

    if run_month is not None:
        active_loans = EmployeeLoan.objects.filter(
            employee=assignment.employee,
            status=EmployeeLoan.STATUS_ACTIVE,
            start_month__lte=run_month,
            remaining_amount__gt=0,
        )
        for loan in active_loans:
            emi = _q2(min(loan.monthly_emi, loan.remaining_amount))
            if emi > 0:
                deductions.append({"code": "LOAN", "name": f"Loan EMI ({loan.title})", "kind": "deduction", "amount": str(emi)})

    total_deductions = _q2(sum(Decimal(x["amount"]) for x in deductions))
    net_pay = max(Decimal("0.00"), _q2(gross_earnings - total_deductions))

    return {
        "total_days": total_days,
        "present_days": _q1(present_days),
        "paid_leave_days": _q1(paid_leave_days),
        "absent_days": _q1(absent_days),
        "lop_days": _q1(lop_days),
        "off_days": _q1(off_days),
        "payable_days": _q1(payable_days),
        "late_count": late_count,
        "overtime_minutes": overtime_minutes,
        "leave_breakdown": leave_breakdown,
        "gross_earnings": gross_earnings,
        "total_deductions": total_deductions,
        "overtime_pay": overtime_pay,
        "arrears": arrears,
        "bonus": bonus,
        "other_deduction": other_deduction,
        "net_pay": net_pay,
        "line_items": earnings + deductions,
    }


def generate_payroll_for_run(run):
    """Create or refresh Draft payslips for all active employees with an assigned salary profile."""
    if not run.is_editable:
        raise ValueError("Locked or paid payroll runs cannot be recalculated.")
    first = run.month.replace(day=1)
    last_day = calendar.monthrange(first.year, first.month)[1]
    last = first.replace(day=last_day)
    total_days = last_day

    assignments = list(
        EmployeeSalary.objects.filter(employee__status=Employee.STATUS_ACTIVE)
        .select_related("employee", "structure", "employee__shift")
    )
    employees = [a.employee for a in assignments]
    att = compute_attendance(employees, first, last, today=last)

    existing = {p.employee_id: p for p in run.payslips.all()}
    kept_ids = set()
    for a in assignments:
        kept_ids.add(a.employee_id)
        prev = existing.get(a.employee_id)
        bonus = prev.bonus if prev else Decimal("0.00")
        arrears = prev.arrears if prev else Decimal("0.00")
        other_ded = prev.other_deduction if prev else Decimal("0.00")
        remarks = prev.remarks if prev else ""
        recs = [att[a.employee_id][first + dt.timedelta(days=i)] for i in range(total_days)]
        data = calculate_payslip_data(
            a, recs, total_days,
            bonus=bonus, other_deduction=other_ded, arrears=arrears, run_month=first,
        )
        data["remarks"] = remarks
        Payslip.objects.update_or_create(run=run, employee=a.employee, defaults=data)

    # Remove draft payslips for employees who no longer have an active salary profile
    run.payslips.exclude(employee_id__in=kept_ids).delete()
    return run.payslips.count()
