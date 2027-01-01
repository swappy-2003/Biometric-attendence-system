import ast
import calendar
import datetime as dt
import operator
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q

from attendance.engine import compute_attendance
from employees.models import Employee, EmployeeSuspension

from .models import (ComponentRule, EmployeeLoan, EmployeeSalary, ExpenseClaim, Payslip,
                     SalaryComponent, SalaryStructure, SalaryStructureItem)

TWO_DP = Decimal("0.01")
ONE_DP = Decimal("0.1")


def _q2(val):
    return Decimal(val).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _q1(val):
    return Decimal(val).quantize(ONE_DP, rounding=ROUND_HALF_UP)


_AST_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_AST_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def eval_component_formula(expr, values_by_code):
    """Safely evaluate an arithmetic formula of component codes (+, -, *, /, parentheses)."""
    expr = (expr or "").strip()
    if not expr:
        return Decimal("0.00")
    tree = ast.parse(expr, mode="eval")

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name):
            code = node.id.upper()
            if code not in values_by_code:
                raise ValueError(f"Unknown component code: {node.id}")
            return Decimal(values_by_code[code])
        if isinstance(node, ast.BinOp) and type(node.op) in _AST_BIN_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Div):
                return (left / right) if right else Decimal("0.00")
            return _AST_BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _AST_UNARY_OPS:
            return _AST_UNARY_OPS[type(node.op)](_eval(node.operand))
        raise ValueError("Only component codes, numbers, parentheses, and +, -, *, / are allowed.")

    return _q2(_eval(tree))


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


def seed_paycalc_preset():
    """Seed components, 3 salary structures (<259, 259-4999, 5000+), and Extra Allowance rules from PAYCALC.PRG."""
    comp_defs = [
        ("BASIC", "BASIC", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("15000.00"), True, 10, ""),
        ("DA", "D.A.", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("1020.00"), True, 20, ""),
        ("SP_DA", "SP. DA", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_PCT_BASIC, Decimal("18.00"), False, 30, ""),
        ("HRA", "HOUSE RENT", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_PCT_CUSTOM, Decimal("28.00"), False, 40, "BASIC + DA + SP_DA"),
        ("WASH_ALL", "WASHING ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 50, ""),
        ("SP_ALL", "SPECIAL ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 60, ""),
        ("TEA_A", "TEA ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 70, ""),
        ("TRA_ALL", "TRAVELLING ALL", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 80, ""),
        ("MEDI_A", "MEDICAL ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), True, 90, ""),
        ("NIGHTS", "NIGHTS", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 100, ""),
        ("EXTRA_ALLOW", "EXTRA ALLOW", SalaryComponent.KIND_EARNING, SalaryComponent.CALC_FIXED, Decimal("500.00"), False, 110, ""),
        ("PF", "PROV. FUND", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_PCT_CUSTOM, Decimal("12.00"), False, 120, "BASIC + DA + SP_DA"),
        ("PT", "PROF. TAX", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_PT_MH, Decimal("200.00"), False, 130, ""),
        ("ADV", "ADVANCE", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 140, ""),
        ("INST", "INSTALLMENT", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 150, ""),
        ("LIC", "LIC PREMIUM", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 160, ""),
        ("MEDICINE", "MEDICINE", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 170, ""),
        ("INST_B", "INSTALLMENT B", SalaryComponent.KIND_DEDUCTION, SalaryComponent.CALC_FIXED, Decimal("0.00"), False, 180, ""),
    ]
    comps = {}
    created = 0
    for code, name, kind, calc_type, amt, pro_rata, order, formula in comp_defs:
        c = SalaryComponent.objects.filter(Q(code=code) | Q(name=name)).first()
        was_new = c is None
        if was_new:
            c = SalaryComponent.objects.create(
                code=code, name=name, kind=kind, calc_type=calc_type,
                default_amount=amt, is_pro_rata=pro_rata, sort_order=order, formula=formula,
            )
        elif code in ("DA", "SP_DA", "HRA", "PF", "PT", "EXTRA_ALLOW"):
            c.calc_type = calc_type
            c.default_amount = amt
            c.is_pro_rata = pro_rata
            c.formula = formula
            c.save(update_fields=["calc_type", "default_amount", "is_pro_rata", "formula"])
        comps[code] = c
        if was_new:
            created += 1

    # 3 structures matching PAYCALC.PRG tiers
    perm_low, _ = SalaryStructure.objects.get_or_create(
        name="PAYCALC Permanent (< 259)",
        defaults={"description": "Regular staff ID < 259 (Extra Allow 500, DA, SP_DA 18%, HRA 28%, PF 12%, PT)"},
    )
    perm_mid, _ = SalaryStructure.objects.get_or_create(
        name="PAYCALC Permanent (259-4999)",
        defaults={"description": "Regular staff ID 259-4999 (Extra Allow 400, DA, SP_DA 18%, HRA 28%, PF 12%, PT)"},
    )
    temp_high, _ = SalaryStructure.objects.get_or_create(
        name="PAYCALC Staff (5000+)",
        defaults={"description": "Staff ID >= 5000 (no DA, SP_DA, HRA, PF, or Extra Allow)"},
    )

    perm_codes = [
        "BASIC", "DA", "SP_DA", "HRA", "WASH_ALL", "SP_ALL", "TEA_A", "TRA_ALL", "MEDI_A",
        "NIGHTS", "EXTRA_ALLOW", "PF", "PT", "ADV", "INST", "LIC", "MEDICINE", "INST_B",
    ]
    for struct, extra_amt in ((perm_low, Decimal("500.00")), (perm_mid, Decimal("400.00"))):
        for code in perm_codes:
            amt = extra_amt if code == "EXTRA_ALLOW" else comps[code].default_amount
            SalaryStructureItem.objects.get_or_create(structure=struct, component=comps[code], defaults={"amount": amt})

    high_codes = [
        "BASIC", "WASH_ALL", "SP_ALL", "TEA_A", "TRA_ALL", "MEDI_A",
        "NIGHTS", "PT", "ADV", "INST", "LIC", "MEDICINE", "INST_B",
    ]
    for code in high_codes:
        SalaryStructureItem.objects.get_or_create(
            structure=temp_high, component=comps[code], defaults={"amount": comps[code].default_amount}
        )

    # Extra Allowance rules
    extra_c = comps["EXTRA_ALLOW"]
    for r_name, cond, thresh in (
        ("No Extra Allowance if Absent > 0", ComponentRule.COND_ABSENT_GT, 0),
        ("No Extra Allowance if Total Leaves > 12", ComponentRule.COND_LEAVE_GT, 12),
        ("No Extra Allowance if Emp ID > 5000", ComponentRule.COND_EMP_NO_GT, 5000),
    ):
        ComponentRule.objects.get_or_create(
            component=extra_c, condition_type=cond,
            defaults={"name": r_name, "threshold": thresh, "action": ComponentRule.ACTION_ZERO, "is_active": True},
        )
    return created


def _apply_component_overrides(items, overrides):
    if not overrides:
        return
    for item in items:
        ov = overrides.get(item.get("code"))
        if not ov or "amount" not in ov:
            continue
        item["original_amount"] = item["amount"]
        item["amount"] = str(_q2(Decimal(str(ov["amount"]))))
        item["is_overridden"] = True
        if ov.get("edited_by"):
            item["edited_by"] = ov["edited_by"]
        if ov.get("edited_at"):
            item["edited_at"] = ov["edited_at"]
        if ov.get("note"):
            item["override_note"] = ov["note"]


def calculate_payslip_data(
    assignment, recs, total_days,
    bonus=Decimal("0.00"), other_deduction=Decimal("0.00"), arrears=Decimal("0.00"), run_month=None,
    overtime_pay_override=None, leave_encashed_days=0, component_overrides=None, custom_lines=None,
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

    suspensions = []
    period_start = recs[0].date if recs else run_month
    period_end = recs[-1].date if recs else (run_month.replace(day=total_days) if run_month else None)
    if period_start and period_end and emp.pk:
        suspensions = list(
            EmployeeSuspension.objects.filter(employee=emp)
            .exclude(status=EmployeeSuspension.STATUS_CANCELLED)
            .filter(start_date__lte=period_end)
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=period_start))
            .order_by("start_date", "id")
        )
    suspended_days = Decimal("0.0")
    susp_day_counts = {}

    for r in recs:
        if not r.status:
            continue
        if join_date and r.date < join_date:
            continue
        if exit_date and r.date > exit_date:
            continue
        matched_susp = None
        for s in suspensions:
            if s.start_date <= r.date <= (s.end_date or period_end):
                matched_susp = s
                break
        if matched_susp is not None:
            suspended_days += Decimal("1.0")
            susp_day_counts[matched_susp.pk] = susp_day_counts.get(matched_susp.pk, Decimal("0.0")) + Decimal("1.0")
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

    items = list(structure.items.select_related("component").prefetch_related("component__base_components").all())
    comp_ids = [it.component_id for it in items]
    rules_by_comp = {}
    for rule in ComponentRule.objects.filter(is_active=True, component_id__in=comp_ids):
        rules_by_comp.setdefault(rule.component_id, []).append(rule)

    total_leave = sum((Decimal(str(v)) for v in leave_breakdown.values()), Decimal("0.0")) + Decimal(str(leave_encashed_days or 0))
    emp_id_str = (emp.device_user_id or "").strip()
    emp_num = Decimal(emp_id_str) if emp_id_str.isdigit() else None
    rule_ctx = {
        "absent_days": absent_days,
        "total_leave": total_leave,
        "emp_num": emp_num,
        "payable_days": payable_days,
        "late_count": Decimal(late_count),
    }

    def _apply_rules(comp_id, amount):
        for r_obj in rules_by_comp.get(comp_id, ()):
            if r_obj.matches(rule_ctx):
                if r_obj.action == ComponentRule.ACTION_ZERO:
                    return Decimal("0.00")
                if r_obj.action == ComponentRule.ACTION_HALF:
                    amount = _q2(amount * Decimal("0.5"))
        return amount

    earnings = []
    deductions = []
    basic_amount = Decimal("0.00")
    comp_amt_by_id = {}
    comp_amt_by_code = {}

    # Pass 1: resolve BASIC first so % of Basic components have the base amount
    for item in items:
        comp = item.component
        if not comp.is_active or comp.code != "BASIC":
            continue
        raw = assignment.basic_override if assignment.basic_override is not None else item.amount
        amt = _q2(raw * pro_rata) if comp.is_pro_rata else _q2(raw)
        amt = _apply_rules(comp.pk, amt)
        basic_amount = amt
        comp_amt_by_id[comp.pk] = amt
        comp_amt_by_code[comp.code.upper()] = amt
        earnings.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    # Pass 2a: fixed & % of Basic earnings
    for item in items:
        comp = item.component
        if not comp.is_active or comp.kind != SalaryComponent.KIND_EARNING or comp.code == "BASIC":
            continue
        if comp.calc_type == SalaryComponent.CALC_PCT_CUSTOM:
            continue
        if comp.calc_type == SalaryComponent.CALC_FIXED:
            amt = _q2(item.amount * pro_rata) if comp.is_pro_rata else _q2(item.amount)
        elif comp.calc_type == SalaryComponent.CALC_PCT_BASIC:
            base = min(basic_amount, comp.wage_cap) if comp.wage_cap is not None else basic_amount
            amt = _q2(base * item.amount / Decimal("100"))
        else:
            amt = Decimal("0.00")
        amt = _apply_rules(comp.pk, amt)
        comp_amt_by_id[comp.pk] = amt
        comp_amt_by_code[comp.code.upper()] = amt
        earnings.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    # Pass 2b: % of custom formula / selected components earnings
    for item in items:
        comp = item.component
        if not comp.is_active or comp.kind != SalaryComponent.KIND_EARNING or comp.calc_type != SalaryComponent.CALC_PCT_CUSTOM:
            continue
        if comp.formula:
            f_vals = {c.code.upper(): comp_amt_by_code.get(c.code.upper(), Decimal("0.00")) for c in SalaryComponent.objects.only("code")}
            base = eval_component_formula(comp.formula, f_vals)
        else:
            base = sum((comp_amt_by_id.get(bc.pk, Decimal("0.00")) for bc in comp.base_components.all()), Decimal("0.00"))
        if comp.wage_cap is not None:
            base = min(base, comp.wage_cap)
        amt = _apply_rules(comp.pk, _q2(base * item.amount / Decimal("100")))
        comp_amt_by_id[comp.pk] = amt
        comp_amt_by_code[comp.code.upper()] = amt
        earnings.append({"code": comp.code, "name": comp.name, "kind": comp.kind, "amount": str(amt)})

    shift_allowance_pay = _q2(shift_allowance_pay)
    if shift_allowance_pay > 0:
        nights_row = next((e for e in earnings if e.get("code") == "NIGHTS"), None)
        if nights_row is not None:
            nights_row["amount"] = str(_q2(Decimal(nights_row["amount"]) + shift_allowance_pay))
        else:
            earnings.append({"code": "SHIFT_ALLOW", "name": "Shift Allowance", "kind": "earning", "amount": str(shift_allowance_pay)})

    ot_rate = assignment.overtime_hourly_rate if assignment.overtime_hourly_rate is not None else structure.overtime_hourly_rate
    if overtime_pay_override is not None:
        overtime_pay = max(Decimal("0.00"), _q2(overtime_pay_override))
    else:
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

    # Leave encashment (LSALARY): ((BASIC_RATE + DA_RATE) / total_days) * leave_encashed_days
    le_days_dec = Decimal(str(leave_encashed_days or 0))
    if le_days_dec > 0 and total_days:
        b_rate = Decimal("0.00")
        da_rate = Decimal("0.00")
        for it in items:
            if it.component.is_active and it.component.code == "BASIC":
                b_rate = Decimal(assignment.basic_override if assignment.basic_override is not None else it.amount)
            elif it.component.is_active and it.component.code == "DA" and it.component.calc_type == SalaryComponent.CALC_FIXED:
                da_rate = Decimal(it.amount)
        lsalary = _q2(((b_rate + da_rate) / Decimal(total_days)) * le_days_dec)
        if lsalary > 0:
            earnings.append({"code": "LSALARY", "name": "Leave Encashment", "kind": "earning", "amount": str(lsalary)})

    # Suspension / subsistence allowance calculated separately per suspension event's configured rule
    suspension_allowance = Decimal("0.00")
    if susp_day_counts and total_days:
        full_basic = Decimal("0.00")
        for item in items:
            if item.component.is_active and item.component.code == "BASIC":
                full_basic = Decimal(assignment.basic_override if assignment.basic_override is not None else item.amount)
                break
        full_gross = full_basic
        for item in items:
            comp = item.component
            if not comp.is_active or comp.kind != SalaryComponent.KIND_EARNING or comp.code == "BASIC":
                continue
            if comp.calc_type == SalaryComponent.CALC_FIXED:
                full_gross += Decimal(item.amount)
            elif comp.calc_type == SalaryComponent.CALC_PCT_BASIC:
                base = min(full_basic, comp.wage_cap) if comp.wage_cap is not None else full_basic
                full_gross += _q2(base * item.amount / Decimal("100"))

        susp_by_id = {s.pk: s for s in suspensions}
        for sid, s_days in susp_day_counts.items():
            s_obj = susp_by_id[sid]
            rate = Decimal(s_obj.allowance_rate or 0)
            s_ratio = s_days / Decimal(total_days)
            if s_obj.allowance_mode == EmployeeSuspension.MODE_PCT_BASIC:
                suspension_allowance += _q2(full_basic * (rate / Decimal("100")) * s_ratio)
            elif s_obj.allowance_mode == EmployeeSuspension.MODE_PCT_GROSS:
                suspension_allowance += _q2(full_gross * (rate / Decimal("100")) * s_ratio)
            elif s_obj.allowance_mode == EmployeeSuspension.MODE_FIXED_DAILY:
                suspension_allowance += _q2(rate * s_days)
            elif s_obj.allowance_mode == EmployeeSuspension.MODE_FIXED_MONTHLY:
                suspension_allowance += _q2(rate * s_ratio)
        suspension_allowance = _q2(suspension_allowance)
        if suspension_allowance > 0:
            earnings.append({"code": "SUSP_ALLOW", "name": "Suspension Allowance", "kind": "earning", "amount": str(suspension_allowance)})

    for cl in (custom_lines or []):
        if cl.get("kind") == SalaryComponent.KIND_EARNING:
            amt = _q2(Decimal(str(cl.get("amount", "0"))))
            if amt > 0:
                earnings.append({
                    "code": cl.get("code", "CUSTOM"),
                    "name": cl.get("name", "Custom Earning"),
                    "kind": SalaryComponent.KIND_EARNING,
                    "amount": str(amt),
                    "is_custom": True,
                    "added_by": cl.get("added_by", ""),
                    "note": cl.get("note", ""),
                })
    _apply_component_overrides(earnings, component_overrides)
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
        elif comp.calc_type == SalaryComponent.CALC_PCT_CUSTOM:
            if comp.formula:
                f_vals = {c.code.upper(): comp_amt_by_code.get(c.code.upper(), Decimal("0.00")) for c in SalaryComponent.objects.only("code")}
                base = eval_component_formula(comp.formula, f_vals)
            else:
                base = sum((comp_amt_by_id.get(bc.pk, Decimal("0.00")) for bc in comp.base_components.all()), Decimal("0.00"))
            if comp.wage_cap is not None:
                base = min(base, comp.wage_cap)
            amt = _q2(base * item.amount / Decimal("100"))
        elif comp.calc_type == SalaryComponent.CALC_PT_MH:
            if getattr(emp, "gender", "") == "female" and gross_earnings <= Decimal("25000.00"):
                amt = Decimal("0.00")
            elif gross_earnings > Decimal("10000.00"):
                amt = Decimal("200.00")
            elif gross_earnings > Decimal("7500.00"):
                amt = Decimal("175.00")
            else:
                amt = Decimal("0.00")
        else:
            amt = Decimal("0.00")
        amt = _apply_rules(comp.pk, amt)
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

    for cl in (custom_lines or []):
        if cl.get("kind") == SalaryComponent.KIND_DEDUCTION:
            amt = _q2(Decimal(str(cl.get("amount", "0"))))
            if amt > 0:
                deductions.append({
                    "code": cl.get("code", "CUSTOM"),
                    "name": cl.get("name", "Custom Deduction"),
                    "kind": SalaryComponent.KIND_DEDUCTION,
                    "amount": str(amt),
                    "is_custom": True,
                    "added_by": cl.get("added_by", ""),
                    "note": cl.get("note", ""),
                })
    _apply_component_overrides(deductions, component_overrides)
    total_deductions = _q2(sum(Decimal(x["amount"]) for x in deductions))
    net_pay = max(Decimal("0.00"), _q2(gross_earnings - total_deductions))

    return {
        "total_days": total_days,
        "present_days": _q1(present_days),
        "paid_leave_days": _q1(paid_leave_days),
        "absent_days": _q1(absent_days),
        "lop_days": _q1(lop_days),
        "suspended_days": _q1(suspended_days),
        "off_days": _q1(off_days),
        "payable_days": _q1(payable_days),
        "late_count": late_count,
        "overtime_minutes": overtime_minutes,
        "leave_breakdown": leave_breakdown,
        "gross_earnings": gross_earnings,
        "suspension_allowance": suspension_allowance,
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
        ot_override = prev.overtime_pay_override if prev else None
        le_days = prev.leave_encashed_days if prev else 0
        remarks = prev.remarks if prev else ""
        comp_overrides = prev.component_overrides if prev else {}
        c_lines = prev.custom_lines if prev else []
        recs = [att[a.employee_id][first + dt.timedelta(days=i)] for i in range(total_days)]
        data = calculate_payslip_data(
            a, recs, total_days,
            bonus=bonus, other_deduction=other_ded, arrears=arrears, run_month=first,
            overtime_pay_override=ot_override, leave_encashed_days=le_days,
            component_overrides=comp_overrides, custom_lines=c_lines,
        )
        data["remarks"] = remarks
        Payslip.objects.update_or_create(run=run, employee=a.employee, defaults=data)

    # Remove draft payslips for employees who no longer have an active salary profile
    run.payslips.exclude(employee_id__in=kept_ids).delete()
    return run.payslips.count()
