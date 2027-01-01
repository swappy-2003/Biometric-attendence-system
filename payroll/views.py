import calendar
import datetime as dt
import io
import zipfile
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from attendance.engine import compute_attendance
from core.decorators import safe_next, staff_required
from core.excel import xlsx_response
from core.mailer import is_email_configured, send_portal_email
from core.models import ActivityLog
from employees.models import Employee

from .engine import (calculate_payslip_data, generate_payroll_for_run,
                     seed_default_components, seed_hospital_payslip_preset, seed_paycalc_preset)
from .forms import (EmployeeLoanForm, EmployeeSalaryForm, ExpenseClaimForm,
                    PayslipAdjustForm, SalaryComponentForm, SalaryStructureForm)
from .models import (ComponentRule, EmployeeLoan, EmployeeSalary, ExpenseClaim, PayrollRun, Payslip,
                     PayslipAdjustment, SalaryComponent, SalaryRevision, SalaryStructure, SalaryStructureItem)
from .payslip_pdf import amount_in_words, build_payslip_pdf_bytes, payslip_pdf_response, rounded_rupees


def _parse_month_str(raw):
    try:
        y, m = (raw or "").split("-")
        return dt.date(int(y), int(m), 1)
    except (ValueError, TypeError):
        return timezone.localdate().replace(day=1)


# ---------------------------------------------------------------- payroll runs
@staff_required
def run_list(request):
    if request.method == "POST":
        month = _parse_month_str(request.POST.get("month"))
        run, created = PayrollRun.objects.get_or_create(
            month=month,
            defaults={"created_by": request.user, "notes": request.POST.get("notes", "").strip()},
        )
        if created:
            count = generate_payroll_for_run(run)
            ActivityLog.log(request, "Payroll run created", f"{month:%B %Y}", f"{count} payslip(s)")
            messages.success(request, f"Created payroll for {month:%B %Y} ({count} employee(s)).")
        else:
            messages.info(request, f"Payroll for {month:%B %Y} already exists.")
        return redirect("payroll:run_detail", pk=run.pk)

    runs = PayrollRun.objects.annotate(
        total_net=Sum("payslips__net_pay"),
        total_gross=Sum("payslips__gross_earnings"),
    )
    return render(request, "payroll/run_list.html", {
        "runs": runs,
        "default_month": timezone.localdate().strftime("%Y-%m"),
        "assigned_count": EmployeeSalary.objects.filter(employee__status=Employee.STATUS_ACTIVE).count(),
    })


def _payslip_adjustment_summary(p):
    parts = []
    for code, ov in (p.component_overrides or {}).items():
        parts.append(f"{code}: {ov.get('original_amount', '')}->{ov.get('amount', '')}")
    for cl in (p.custom_lines or []):
        sign = "-" if cl.get("kind") == "deduction" else "+"
        parts.append(f"{sign}{cl.get('name', 'Custom')}: {cl.get('amount', '')}")
    return "; ".join(parts)


@staff_required
def run_detail(request, pk):
    run = get_object_or_404(PayrollRun, pk=pk)
    payslips = list(run.payslips.select_related("employee", "employee__department"))

    export = request.GET.get("export")
    if export == "xlsx":
        headers = [
            "Employee ID", "Name", "Department", "Total Days", "Present", "Paid Leave",
            "Off / Holiday", "LOP Days", "Payable Days", "OT (min)", "OT Pay",
            "Bonus", "Gross Earnings", "Deductions", "Other Ded.", "Net Pay", "Manual Adjustments", "Remarks",
        ]
        rows = [
            [
                p.employee.device_user_id, p.employee.name,
                p.employee.department.name if p.employee.department_id else "",
                p.total_days, float(p.present_days), float(p.paid_leave_days),
                float(p.off_days), float(p.lop_days), float(p.payable_days),
                p.overtime_minutes, float(p.overtime_pay), float(p.bonus),
                float(p.gross_earnings), float(p.total_deductions), float(p.other_deduction),
                float(p.net_pay), _payslip_adjustment_summary(p), p.remarks,
            ]
            for p in payslips
        ]
        return xlsx_response(
            f"payroll_{run.month:%Y_%m}", f"Payroll {run.month:%b %Y}", headers, rows,
            title=f"Payroll Register - {run.month:%B %Y} ({run.get_status_display()})",
            col_widths={2: 24, 3: 18, 17: 30, 18: 26},
        )
    if export == "bank_xlsx":
        headers = ["Employee ID", "Account Holder", "Bank Name", "Account Number", "IFSC / Routing", "Net Pay"]
        rows = [
            [
                p.employee.device_user_id, p.employee.name, p.employee.bank_name,
                p.employee.bank_account_number, p.employee.bank_ifsc, float(p.net_pay),
            ]
            for p in payslips if not p.is_on_hold
        ]
        return xlsx_response(
            f"bank_transfer_{run.month:%Y_%m}", "Bank Transfer", headers, rows,
            title=f"Bank Transfer Sheet - {run.month:%B %Y}",
            col_widths={2: 24, 3: 20, 4: 22, 5: 16},
        )
    if export in ("pf_xlsx", "pf_ecr", "esi_xlsx", "pt_xlsx", "tds_xlsx"):
        from django.http import HttpResponse

        def _line_amt(ps, keywords):
            total = Decimal("0.00")
            for item in (ps.line_items or []):
                label = f"{item.get('code', '')} {item.get('name', '')} {item.get('label', '')}".lower()
                if any(k in label for k in keywords):
                    try:
                        total += Decimal(str(item.get("amount", 0) or 0))
                    except Exception:
                        pass
            return total

        if export in ("pf_xlsx", "pf_ecr"):
            pf_rows = []
            ecr_lines = []
            for p in payslips:
                gross = int(round(p.gross_earnings))
                pf_wages = min(gross, 15000)
                emp_pf = _line_amt(p, ("pf", "epf", "provident"))
                ee_pf = int(round(emp_pf)) if emp_pf > 0 else int(round(pf_wages * 0.12))
                eps_amt = int(round(pf_wages * 0.0833))
                epf_diff = max(0, ee_pf - eps_amt)
                ncp = int(round(p.lop_days))
                pf_rows.append([
                    p.employee.device_user_id, p.employee.name, p.employee.uan_number, p.employee.tax_id,
                    gross, pf_wages, ee_pf, epf_diff, eps_amt, ncp,
                ])
                if p.employee.uan_number:
                    ecr_lines.append("#~#".join([
                        p.employee.uan_number.strip(), p.employee.name.strip(),
                        str(gross), str(pf_wages), str(pf_wages), str(pf_wages),
                        str(ee_pf), str(eps_amt), str(epf_diff), str(ncp), "0",
                    ]))
            if export == "pf_ecr":
                resp = HttpResponse("\n".join(ecr_lines), content_type="text/plain; charset=utf-8")
                resp["Content-Disposition"] = f'attachment; filename="pf_ecr_{run.month:%Y_%m}.txt"'
                return resp
            return xlsx_response(
                f"pf_summary_{run.month:%Y_%m}", "PF Summary",
                ["Employee ID", "Name", "UAN / PF No.", "PAN", "Gross Wages", "PF Wages",
                 "Employee PF", "Employer EPF (3.67%)", "Employer EPS (8.33%)", "NCP / LOP Days"],
                pf_rows,
                title=f"PF / UAN Contribution Summary - {run.month:%B %Y}",
                col_widths={2: 24, 3: 18, 4: 14},
            )

        if export == "esi_xlsx":
            esi_rows = []
            for p in payslips:
                gross = float(p.gross_earnings)
                emp_esi = _line_amt(p, ("esi", "esic"))
                ee_esi = float(emp_esi) if emp_esi > 0 else (round(gross * 0.0075, 2) if gross <= 21000 else 0.0)
                er_esi = round(gross * 0.0325, 2) if (emp_esi > 0 or gross <= 21000) else 0.0
                esi_rows.append([
                    p.employee.device_user_id, p.employee.name, p.employee.esi_number,
                    float(p.payable_days), gross, ee_esi, er_esi, round(ee_esi + er_esi, 2),
                ])
            return xlsx_response(
                f"esic_summary_{run.month:%Y_%m}", "ESIC Summary",
                ["Employee ID", "Name", "ESI No.", "Payable Days", "Gross Wages",
                 "Employee ESI (0.75%)", "Employer ESI (3.25%)", "Total ESI"],
                esi_rows,
                title=f"ESIC Contribution Summary - {run.month:%B %Y}",
                col_widths={2: 24, 3: 18},
            )

        if export == "pt_xlsx":
            pt_rows = []
            for p in payslips:
                pt_amt = _line_amt(p, ("pt", "prof tax", "professional tax"))
                pt_rows.append([
                    p.employee.device_user_id, p.employee.name,
                    p.employee.department.name if p.employee.department_id else "",
                    p.employee.tax_id, float(p.gross_earnings), float(pt_amt),
                ])
            return xlsx_response(
                f"pt_summary_{run.month:%Y_%m}", "Professional Tax",
                ["Employee ID", "Name", "Department", "PAN", "Gross Earnings", "Professional Tax"],
                pt_rows,
                title=f"Professional Tax Summary - {run.month:%B %Y}",
                col_widths={2: 24, 3: 18, 4: 14},
            )

        if export == "tds_xlsx":
            tds_rows = []
            for p in payslips:
                tds_amt = _line_amt(p, ("tds", "income tax"))
                tds_rows.append([
                    p.employee.device_user_id, p.employee.name,
                    p.employee.department.name if p.employee.department_id else "",
                    p.employee.tax_id, float(p.gross_earnings), float(tds_amt),
                ])
            return xlsx_response(
                f"tds_summary_{run.month:%Y_%m}", "TDS Summary",
                ["Employee ID", "Name", "Department", "PAN", "Gross Earnings", "TDS Deducted"],
                tds_rows,
                title=f"TDS / Income Tax Summary - {run.month:%B %Y}",
                col_widths={2: 24, 3: 18, 4: 14},
            )

    dept_map = {}
    for p in payslips:
        dname = p.employee.department.name if p.employee.department_id else "Unassigned"
        d = dept_map.setdefault(dname, {
            "name": dname, "count": 0, "gross": Decimal("0.00"),
            "deductions": Decimal("0.00"), "net": Decimal("0.00"), "hold_count": 0,
        })
        d["count"] += 1
        d["gross"] += p.gross_earnings
        d["deductions"] += p.total_deductions
        d["net"] += p.net_pay
        if p.is_on_hold:
            d["hold_count"] += 1
    dept_summary = sorted(dept_map.values(), key=lambda x: x["name"])

    if export == "dept_xlsx":
        return xlsx_response(
            f"dept_summary_{run.month:%Y_%m}", "Department Summary",
            ["Department", "Employees", "On Hold", "Gross Earnings", "Deductions", "Net Pay"],
            [[d["name"], d["count"], d["hold_count"], float(d["gross"]), float(d["deductions"]), float(d["net"])] for d in dept_summary],
            title=f"Department Payroll Summary - {run.month:%B %Y}",
            col_widths={1: 24, 4: 16, 5: 16, 6: 16},
        )

    prev_run = PayrollRun.objects.filter(month__lt=run.month).order_by("-month").first()
    prev_net = (
        dict(prev_run.payslips.values_list("employee_id", "net_pay"))
        if prev_run else {}
    )
    for p in payslips:
        pn = prev_net.get(p.employee_id)
        p.prev_net = pn
        p.net_diff = (p.net_pay - pn) if pn is not None else None

    hold_count = sum(1 for p in payslips if p.is_on_hold)
    totals = {
        "count": len(payslips),
        "hold_count": hold_count,
        "gross": sum((p.gross_earnings for p in payslips), Decimal("0.00")),
        "deductions": sum((p.total_deductions for p in payslips), Decimal("0.00")),
        "net": sum((p.net_pay for p in payslips), Decimal("0.00")),
    }
    from attendance.corrections import attendance_audit_logs_for_month

    attendance_edits = attendance_audit_logs_for_month(run.month, limit=50)
    return render(request, "payroll/run_detail.html", {
        "run": run, "payslips": payslips, "totals": totals, "prev_run": prev_run,
        "dept_summary": dept_summary, "attendance_edits": attendance_edits,
    })


@staff_required
@require_POST
def run_action(request, pk):
    run = get_object_or_404(PayrollRun, pk=pk)
    action = request.POST.get("action")
    if action == "recalculate":
        if not run.is_editable:
            messages.error(request, "Locked or paid payroll cannot be recalculated.")
        else:
            count = generate_payroll_for_run(run)
            ActivityLog.log(request, "Payroll recalculated", f"{run.month:%B %Y}", f"{count} payslip(s)")
            messages.success(request, f"Recalculated {count} payslip(s) from attendance.")
    elif action == "lock":
        if run.status == PayrollRun.STATUS_DRAFT:
            with transaction.atomic():
                first = run.month.replace(day=1)
                for p in run.payslips.select_related("employee"):
                    for loan in EmployeeLoan.objects.filter(
                        employee=p.employee, status=EmployeeLoan.STATUS_ACTIVE,
                        start_month__lte=first, remaining_amount__gt=0,
                    ):
                        emi = min(loan.monthly_emi, loan.remaining_amount)
                        loan.remaining_amount = max(Decimal("0.00"), loan.remaining_amount - emi)
                        if loan.remaining_amount <= 0:
                            loan.status = EmployeeLoan.STATUS_CLOSED
                        loan.save(update_fields=["remaining_amount", "status"])
                    ExpenseClaim.objects.filter(
                        employee=p.employee, status=ExpenseClaim.STATUS_APPROVED
                    ).update(status=ExpenseClaim.STATUS_PAID, paid_in_run=run)
                run.status = PayrollRun.STATUS_LOCKED
                run.locked_by = request.user
                run.locked_at = timezone.now()
                run.save(update_fields=["status", "locked_by", "locked_at"])
            ActivityLog.log(request, "Payroll locked", f"{run.month:%B %Y}")
            messages.success(request, f"Payroll for {run.month:%B %Y} is now locked.")
    elif action == "mark_paid":
        if run.status == PayrollRun.STATUS_LOCKED:
            run.status = PayrollRun.STATUS_PAID
            run.paid_at = timezone.now()
            run.save(update_fields=["status", "paid_at"])
            ActivityLog.log(request, "Payroll marked paid", f"{run.month:%B %Y}")
            messages.success(request, f"Payroll for {run.month:%B %Y} marked as paid.")
    return redirect("payroll:run_detail", pk=run.pk)


@staff_required
@require_POST
def payslip_toggle_hold(request, pk):
    payslip = get_object_or_404(Payslip.objects.select_related("run", "employee"), pk=pk)
    if not payslip.run.is_editable:
        messages.error(request, "Cannot change hold status on a locked or paid payslip.")
        return redirect("payroll:run_detail", pk=payslip.run_id)
    payslip.is_on_hold = not payslip.is_on_hold
    if payslip.is_on_hold:
        payslip.hold_reason = (request.POST.get("hold_reason") or "Held by HR/Payroll").strip()[:200]
    else:
        payslip.hold_reason = ""
    payslip.save(update_fields=["is_on_hold", "hold_reason"])
    state_lbl = "placed on hold" if payslip.is_on_hold else "released from hold"
    ActivityLog.log(request, f"Payslip {state_lbl}", payslip.employee, f"{payslip.run.month:%b %Y}")
    messages.success(request, f"{payslip.employee.name}'s payslip {state_lbl}.")
    return redirect("payroll:run_detail", pk=payslip.run_id)


@staff_required
def run_bulk_adjust(request, pk):
    run = get_object_or_404(PayrollRun, pk=pk)
    if not run.is_editable:
        messages.error(request, "Cannot bulk-adjust a locked or paid payroll run.")
        return redirect("payroll:run_detail", pk=run.pk)
    payslips = list(run.payslips.select_related("employee", "employee__department").order_by("employee__name"))
    top_level_codes = {"BONUS", "ARREARS", "OT", "OTHER_DED", "LSALARY"}

    comp_meta = {}
    for ps in payslips:
        for it in (ps.line_items or []):
            code = it.get("code")
            if code and code not in top_level_codes and not it.get("is_custom") and code not in comp_meta:
                comp_meta[code] = {"code": code, "name": it.get("name", code), "kind": it.get("kind", "earning")}
    structure_components = sorted(
        comp_meta.values(),
        key=lambda c: (0 if c["kind"] == "earning" else 1, c["name"].lower()),
    )

    if request.GET.get("template") == "xlsx":
        headers = [
            "Employee ID", "Name", "Manual OT Pay", "Bonus", "Arrears",
            "Other Deduction", "Leave Encashed Days",
        ] + [f"{c['name']} [{c['code']}]" for c in structure_components] + ["Remarks"]
        rows = []
        for p in payslips:
            by_code = {
                it["code"]: it.get("amount", "0.00")
                for it in (p.line_items or [])
                if it.get("code") and it["code"] not in top_level_codes and not it.get("is_custom")
            }
            comp_vals = [float(Decimal(str(by_code[c["code"]]))) if c["code"] in by_code else "" for c in structure_components]
            rows.append([
                p.employee.device_user_id, p.employee.name,
                float(p.overtime_pay_override) if p.overtime_pay_override is not None else "",
                float(p.bonus), float(p.arrears), float(p.other_deduction),
                float(p.leave_encashed_days), *comp_vals, p.remarks,
            ])
        col_widths = {1: 14, 2: 24, 3: 15, 4: 12, 5: 12, 6: 16, 7: 18}
        for idx in range(len(structure_components)):
            col_widths[8 + idx] = 18
        col_widths[8 + len(structure_components)] = 26
        return xlsx_response(
            f"bulk_adjust_{run.month:%Y_%m}", "Adjustments",
            headers,
            rows,
            title=f"Bulk Pay & Structure Adjustments - {run.month:%B %Y}",
            col_widths=col_widths,
        )
    if request.method == "POST":
        def _dec(val, default=Decimal("0.00")):
            s = str(val if val is not None else "").strip()
            if not s:
                return default
            try:
                return Decimal(s)
            except Exception:
                return default

        first = run.month.replace(day=1)
        last_day = calendar.monthrange(first.year, first.month)[1]
        last = first.replace(day=last_day)
        att_all = compute_attendance([p.employee for p in payslips], first, last, today=last)

        def _recalc_and_save(ps):
            assignment = getattr(ps.employee, "salary_profile", None)
            if assignment:
                recs = [att_all[ps.employee_id][first + dt.timedelta(days=i)] for i in range(last_day)]
                data = calculate_payslip_data(
                    assignment, recs, last_day,
                    bonus=ps.bonus, other_deduction=ps.other_deduction,
                    arrears=ps.arrears, run_month=first,
                    overtime_pay_override=ps.overtime_pay_override,
                    leave_encashed_days=ps.leave_encashed_days,
                    component_overrides=ps.component_overrides or {},
                    custom_lines=ps.custom_lines or [],
                )
                for k, v in data.items():
                    setattr(ps, k, v)
            ps.save()

        if request.POST.get("action") == "grid_save":
            selected_ids = {int(x) for x in request.POST.getlist("selected_ids") if x.isdigit()}
            if not selected_ids:
                messages.warning(request, "Select or edit at least one employee row to save.")
                return redirect("payroll:run_bulk_adjust", pk=run.pk)
            updated = 0
            pending_logs = []
            for ps in payslips:
                if ps.pk not in selected_ids:
                    continue
                ot_raw = (request.POST.get(f"ot_{ps.pk}") or "").strip()
                ps.overtime_pay_override = max(Decimal("0.00"), _dec(ot_raw, Decimal("0.00"))) if ot_raw else None
                ps.bonus = max(Decimal("0.00"), _dec(request.POST.get(f"bonus_{ps.pk}")))
                ps.arrears = max(Decimal("0.00"), _dec(request.POST.get(f"arrears_{ps.pk}")))
                ps.other_deduction = max(Decimal("0.00"), _dec(request.POST.get(f"other_ded_{ps.pk}")))
                ps.leave_encashed_days = max(Decimal("0.0"), _dec(request.POST.get(f"le_{ps.pk}"), Decimal("0.0")))
                ps.is_on_hold = bool(request.POST.get(f"hold_{ps.pk}"))
                if not ps.is_on_hold:
                    ps.hold_reason = ""
                ps.remarks = (request.POST.get(f"remarks_{ps.pk}") or "").strip()[:250]

                overrides = dict(ps.component_overrides or {})
                for it in (ps.line_items or []):
                    code = it.get("code")
                    if not code or code in top_level_codes or it.get("is_custom"):
                        continue
                    raw_comp = request.POST.get(f"comp_{ps.pk}_{code}")
                    if raw_comp is None or raw_comp.strip() == "":
                        continue
                    cur_amt = Decimal(str(it.get("amount", "0.00"))).quantize(Decimal("0.01"))
                    orig_amt = Decimal(str(it.get("original_amount", cur_amt))).quantize(Decimal("0.01"))
                    new_amt = max(Decimal("0.00"), _dec(raw_comp, cur_amt)).quantize(Decimal("0.01"))
                    if new_amt != cur_amt:
                        overrides[code] = {
                            "amount": str(new_amt),
                            "original_amount": str(orig_amt),
                            "name": it.get("name", code),
                            "kind": it.get("kind", ""),
                            "edited_by": request.user.get_username(),
                            "edited_at": timezone.localtime().isoformat(timespec="minutes"),
                            "note": "Bulk grid adjust",
                        }
                        pending_logs.append(PayslipAdjustment(
                            payslip=ps,
                            component_code=code,
                            component_name=it.get("name", code),
                            kind=it.get("kind", ""),
                            action=PayslipAdjustment.ACTION_OVERRIDE,
                            previous_amount=cur_amt,
                            new_amount=new_amt,
                            note="Bulk grid adjust",
                            edited_by=request.user,
                        ))
                ps.component_overrides = overrides
                _recalc_and_save(ps)
                updated += 1
            if pending_logs:
                PayslipAdjustment.objects.bulk_create(pending_logs)
            ActivityLog.log(request, "Bulk grid adjusted", f"{run.month:%B %Y}", f"{updated} payslip(s)")
            messages.success(request, f"Saved and recalculated {updated} selected payslip(s).")
            return redirect("payroll:run_bulk_adjust", pk=run.pk)

        f = request.FILES.get("file")
        if not f:
            messages.error(request, "Choose an Excel (.xlsx) or CSV file to upload.")
            return redirect("payroll:run_bulk_adjust", pk=run.pk)
        raw_rows = []
        fname = (f.name or "").lower()
        try:
            if fname.endswith(".csv"):
                import csv
                text = f.read().decode("utf-8-sig", errors="replace").splitlines()
                raw_rows = list(csv.reader(text))
            else:
                from openpyxl import load_workbook
                wb = load_workbook(f, data_only=True)
                ws = wb.active
                raw_rows = [list(r) for r in ws.iter_rows(values_only=True)]
        except Exception as exc:
            messages.error(request, f"Could not read file: {exc}")
            return redirect("payroll:run_bulk_adjust", pk=run.pk)

        hdr_idx = next((i for i, r in enumerate(raw_rows) if r and str(r[0] or "").strip().lower() == "employee id"), None)
        if hdr_idx is None:
            messages.error(request, "Invalid file: missing 'Employee ID' header column.")
            return redirect("payroll:run_bulk_adjust", pk=run.pk)

        hdr_row = [str(h or "").strip() for h in raw_rows[hdr_idx]]
        hdr_lower = {h.lower(): idx for idx, h in enumerate(hdr_row) if h}
        comp_col_idx = {}
        for c in structure_components:
            code_l = c["code"].lower()
            name_l = c["name"].lower()
            bracket_l = f"{name_l} [{code_l}]"
            if bracket_l in hdr_lower:
                comp_col_idx[c["code"]] = hdr_lower[bracket_l]
            elif code_l in hdr_lower:
                comp_col_idx[c["code"]] = hdr_lower[code_l]
            elif name_l in hdr_lower:
                comp_col_idx[c["code"]] = hdr_lower[name_l]

        def _cell(row, key, fallback_idx=None):
            idx = hdr_lower.get(key, fallback_idx)
            if idx is None or idx >= len(row):
                return None
            return row[idx]

        by_emp_id = {p.employee.device_user_id: p for p in payslips}
        updated = 0
        pending_logs = []
        for r in raw_rows[hdr_idx + 1:]:
            if not r or not str(r[0] or "").strip():
                continue
            ps = by_emp_id.get(str(r[0]).strip())
            if not ps:
                continue
            ot_val = _cell(r, "manual ot pay", 2)
            ot_raw = str(ot_val if ot_val is not None else "").strip()
            ps.overtime_pay_override = max(Decimal("0.00"), _dec(ot_raw, Decimal("0.00"))) if ot_raw else None
            ps.bonus = max(Decimal("0.00"), _dec(_cell(r, "bonus", 3)))
            ps.arrears = max(Decimal("0.00"), _dec(_cell(r, "arrears", 4)))
            ps.other_deduction = max(Decimal("0.00"), _dec(_cell(r, "other deduction", 5)))
            ps.leave_encashed_days = max(Decimal("0.0"), _dec(_cell(r, "leave encashed days", 6), Decimal("0.0")))
            rem_val = _cell(r, "remarks", 7 if not comp_col_idx else None)
            if rem_val is not None:
                ps.remarks = str(rem_val).strip()[:250]

            overrides = dict(ps.component_overrides or {})
            for it in (ps.line_items or []):
                code = it.get("code")
                if not code or code not in comp_col_idx:
                    continue
                raw_comp = r[comp_col_idx[code]] if comp_col_idx[code] < len(r) else None
                if raw_comp is None or str(raw_comp).strip() == "":
                    continue
                cur_amt = Decimal(str(it.get("amount", "0.00"))).quantize(Decimal("0.01"))
                orig_amt = Decimal(str(it.get("original_amount", cur_amt))).quantize(Decimal("0.01"))
                new_amt = max(Decimal("0.00"), _dec(raw_comp, cur_amt)).quantize(Decimal("0.01"))
                if new_amt != cur_amt:
                    overrides[code] = {
                        "amount": str(new_amt),
                        "original_amount": str(orig_amt),
                        "name": it.get("name", code),
                        "kind": it.get("kind", ""),
                        "edited_by": request.user.get_username(),
                        "edited_at": timezone.localtime().isoformat(timespec="minutes"),
                        "note": "Bulk sheet upload",
                    }
                    pending_logs.append(PayslipAdjustment(
                        payslip=ps,
                        component_code=code,
                        component_name=it.get("name", code),
                        kind=it.get("kind", ""),
                        action=PayslipAdjustment.ACTION_OVERRIDE,
                        previous_amount=cur_amt,
                        new_amount=new_amt,
                        note="Bulk sheet upload",
                        edited_by=request.user,
                    ))
            ps.component_overrides = overrides
            _recalc_and_save(ps)
            updated += 1
        if pending_logs:
            PayslipAdjustment.objects.bulk_create(pending_logs)
        ActivityLog.log(request, "Bulk payroll adjusted", f"{run.month:%B %Y}", f"{updated} payslip(s)")
        messages.success(request, f"Updated and recalculated {updated} payslip(s).")
        return redirect("payroll:run_detail", pk=run.pk)
    for ps in payslips:
        by_code = {
            it["code"]: {
                "code": it["code"],
                "name": it.get("name", it["code"]),
                "amount": it.get("amount", "0.00"),
                "is_overridden": it["code"] in (ps.component_overrides or {}),
            }
            for it in (ps.line_items or [])
            if it.get("code") and it["code"] not in top_level_codes and not it.get("is_custom")
        }
        ps.grid_components = [by_code.get(c["code"]) for c in structure_components]

    return render(request, "payroll/run_bulk_adjust.html", {
        "run": run,
        "count": len(payslips),
        "payslips": payslips,
        "structure_components": structure_components,
    })


@staff_required
def payslip_adjust(request, pk):
    payslip = get_object_or_404(Payslip.objects.select_related("run", "employee"), pk=pk)
    if not payslip.run.is_editable:
        messages.error(request, "Cannot adjust a locked or paid payslip.")
        return redirect("payroll:run_detail", pk=payslip.run_id)
    top_level_codes = {"BONUS", "ARREARS", "OT", "OTHER_DED", "LSALARY"}
    editable_items = [
        it for it in (payslip.line_items or [])
        if it.get("code") and it.get("code") not in top_level_codes and not it.get("is_custom")
    ]
    custom_lines = list(payslip.custom_lines or [])
    form = PayslipAdjustForm(request.POST or None, instance=payslip)
    if request.method == "POST" and form.is_valid():
        updated = form.save(commit=False)
        overrides = dict(payslip.component_overrides or {})
        pending_logs = []
        for item in editable_items:
            code = item["code"]
            cur_amt = Decimal(str(item.get("amount", "0.00"))).quantize(Decimal("0.01"))
            orig_amt = Decimal(str(item.get("original_amount", cur_amt))).quantize(Decimal("0.01"))
            note = request.POST.get(f"comp_note_{code}", "").strip()[:200]
            if request.POST.get(f"comp_reset_{code}") == "1" and code in overrides:
                overrides.pop(code, None)
                pending_logs.append(PayslipAdjustment(
                    payslip=payslip, component_code=code, component_name=item.get("name", code),
                    kind=item.get("kind", ""), action=PayslipAdjustment.ACTION_RESET,
                    previous_amount=cur_amt, new_amount=orig_amt, note=note, edited_by=request.user,
                ))
                continue
            raw_amt = request.POST.get(f"comp_amt_{code}")
            if raw_amt is None or raw_amt.strip() == "":
                continue
            try:
                new_amt = Decimal(raw_amt.strip()).quantize(Decimal("0.01"))
            except InvalidOperation:
                messages.error(request, f"Invalid amount for {item.get('name', code)}.")
                return redirect("payroll:payslip_adjust", pk=payslip.pk)
            if new_amt < 0:
                messages.error(request, f"Amount for {item.get('name', code)} cannot be negative.")
                return redirect("payroll:payslip_adjust", pk=payslip.pk)
            existing_ov = overrides.get(code)
            if new_amt != cur_amt or (existing_ov and note != existing_ov.get("note", "")):
                overrides[code] = {
                    "amount": str(new_amt),
                    "original_amount": str(orig_amt),
                    "name": item.get("name", code),
                    "kind": item.get("kind", ""),
                    "edited_by": request.user.get_username(),
                    "edited_at": timezone.localtime().isoformat(timespec="minutes"),
                    "note": note,
                }
                pending_logs.append(PayslipAdjustment(
                    payslip=payslip, component_code=code, component_name=item.get("name", code),
                    kind=item.get("kind", ""), action=PayslipAdjustment.ACTION_OVERRIDE,
                    previous_amount=cur_amt, new_amount=new_amt, note=note, edited_by=request.user,
                ))

        # Remove any checked custom one-off lines
        kept_custom = []
        for idx, cl in enumerate(custom_lines):
            cid = cl.get("id") or str(idx)
            if request.POST.get(f"remove_custom_{cid}") == "1":
                amt = Decimal(str(cl.get("amount", "0.00"))).quantize(Decimal("0.01"))
                pending_logs.append(PayslipAdjustment(
                    payslip=payslip, component_code=cl.get("code", "CUSTOM"),
                    component_name=cl.get("name", "Custom"), kind=cl.get("kind", ""),
                    action=PayslipAdjustment.ACTION_CUSTOM_REMOVE,
                    previous_amount=amt, new_amount=Decimal("0.00"),
                    note=cl.get("note", ""), edited_by=request.user,
                ))
            else:
                kept_custom.append(cl)

        # Add a new custom one-off line if provided
        c_name = request.POST.get("custom_name", "").strip()[:80]
        c_kind = request.POST.get("custom_kind", "earning").strip()
        c_raw_amt = request.POST.get("custom_amount", "").strip()
        c_note = request.POST.get("custom_note", "").strip()[:200]
        if c_name and c_raw_amt:
            try:
                c_amt = Decimal(c_raw_amt).quantize(Decimal("0.01"))
            except InvalidOperation:
                messages.error(request, f"Invalid amount for custom line '{c_name}'.")
                return redirect("payroll:payslip_adjust", pk=payslip.pk)
            if c_amt <= 0:
                messages.error(request, "Custom line amount must be greater than 0.")
                return redirect("payroll:payslip_adjust", pk=payslip.pk)
            if c_kind not in (SalaryComponent.KIND_EARNING, SalaryComponent.KIND_DEDUCTION):
                c_kind = SalaryComponent.KIND_EARNING
            next_num = len(kept_custom) + 1
            cid = f"{int(timezone.now().timestamp())}_{next_num}"
            code = f"CUSTOM_{next_num}"
            kept_custom.append({
                "id": cid, "code": code, "name": c_name, "kind": c_kind,
                "amount": str(c_amt), "added_by": request.user.get_username(), "note": c_note,
            })
            pending_logs.append(PayslipAdjustment(
                payslip=payslip, component_code=code, component_name=c_name,
                kind=c_kind, action=PayslipAdjustment.ACTION_CUSTOM_ADD,
                previous_amount=Decimal("0.00"), new_amount=c_amt,
                note=c_note, edited_by=request.user,
            ))

        updated.component_overrides = overrides
        updated.custom_lines = kept_custom
        assignment = getattr(payslip.employee, "salary_profile", None)
        if assignment:
            first = payslip.run.month.replace(day=1)
            last_day = calendar.monthrange(first.year, first.month)[1]
            last = first.replace(day=last_day)
            att = compute_attendance([payslip.employee], first, last, today=last)[payslip.employee_id]
            recs = [att[first + dt.timedelta(days=i)] for i in range(last_day)]
            data = calculate_payslip_data(
                assignment, recs, last_day,
                bonus=updated.bonus, other_deduction=updated.other_deduction,
                arrears=updated.arrears, run_month=first,
                overtime_pay_override=updated.overtime_pay_override,
                leave_encashed_days=updated.leave_encashed_days,
                component_overrides=overrides,
                custom_lines=kept_custom,
            )
            for k, v in data.items():
                setattr(updated, k, v)
        updated.save()
        if pending_logs:
            PayslipAdjustment.objects.bulk_create(pending_logs)
        detail = f"{payslip.run.month:%b %Y}"
        if pending_logs:
            detail += " (" + ", ".join(f"{l.component_code}: {l.previous_amount}->{l.new_amount}" for l in pending_logs) + ")"
        ActivityLog.log(request, "Payslip adjusted", payslip.employee, detail)
        messages.success(request, f"Updated payslip for {payslip.employee.name}.")
        return redirect("payroll:run_detail", pk=payslip.run_id)
    adjustment_logs = payslip.adjustment_logs.select_related("edited_by").all()
    return render(request, "payroll/payslip_adjust.html", {
        "payslip": payslip,
        "form": form,
        "editable_items": editable_items,
        "custom_lines": custom_lines,
        "adjustment_logs": adjustment_logs,
    })


@staff_required
def payslip_detail(request, pk):
    payslip = get_object_or_404(
        Payslip.objects.select_related("run", "employee", "employee__department", "employee__designation"), pk=pk
    )
    items = payslip.line_items or []
    earnings = [x for x in items if x.get("kind") == "earning"]
    deductions = [x for x in items if x.get("kind") == "deduction"]
    by_code = {x.get("code"): x.get("amount", "0.00") for x in items}
    lb = payslip.leave_breakdown or {}
    net_rounded = rounded_rupees(payslip.net_pay)

    # Financial Year YTD (Apr 1 - current payslip month)
    fy_start_year = payslip.run.month.year if payslip.run.month.month >= 4 else payslip.run.month.year - 1
    fy_start = dt.date(fy_start_year, 4, 1)
    fy_slips = Payslip.objects.filter(
        employee=payslip.employee,
        run__month__gte=fy_start,
        run__month__lte=payslip.run.month,
    )
    ytd = {"gross": Decimal("0.00"), "deductions": Decimal("0.00"), "net": Decimal("0.00"), "pf": Decimal("0.00"), "tds": Decimal("0.00")}
    for fs in fy_slips:
        ytd["gross"] += fs.gross_earnings
        ytd["deductions"] += fs.total_deductions
        ytd["net"] += fs.net_pay
        for it in (fs.line_items or []):
            code = (it.get("code") or "").upper()
            if code in ("PF", "EPF"):
                ytd["pf"] += Decimal(str(it.get("amount", 0) or 0))
            elif code == "TDS":
                ytd["tds"] += Decimal(str(it.get("amount", 0) or 0))

    return render(request, "payroll/payslip_detail.html", {
        "payslip": payslip,
        "earnings": earnings,
        "deductions": deductions,
        "basic_amt": by_code.get("BASIC", "0.00"),
        "da_amt": by_code.get("DA", "0.00"),
        "cl_days": lb.get("CL", 0),
        "sl_days": lb.get("SL", 0),
        "pl_days": lb.get("PL", 0),
        "ml_days": lb.get("ML", 0),
        "ot_hours": f"{payslip.overtime_minutes / 60:.2f}",
        "net_rounded": net_rounded,
        "net_in_words": amount_in_words(net_rounded),
        "ytd": ytd,
        "fy_label": f"FY {fy_start_year}-{str(fy_start_year + 1)[-2:]}",
    })


@staff_required
def payslip_pdf(request, pk):
    payslip = get_object_or_404(
        Payslip.objects.select_related("run", "employee", "employee__department", "employee__designation"), pk=pk
    )
    return payslip_pdf_response(payslip)


def _sample_payslip_obj():
    from types import SimpleNamespace
    month = timezone.localdate().replace(day=1)
    emp = SimpleNamespace(
        device_user_id="000",
        name="Elena Vance (Sample)",
        department=SimpleNamespace(name="Nursing"),
        department_id=1,
        designation=SimpleNamespace(name="Incharge Sister"),
        designation_id=1,
        join_date=dt.date(2020, 4, 1),
        bank_name="Sample Bank",
        bank_account_number="XXXX00001234",
        bank_ifsc="SAMP0000001",
        tax_id="XXXXX0000X",
        uan_number="000000000000",
    )
    run = SimpleNamespace(month=month, get_status_display=lambda: "Sample Preview")
    line_items = [
        {"code": "BASIC", "name": "BASIC", "kind": "earning", "amount": "22320.00"},
        {"code": "DA", "name": "D.A.", "kind": "earning", "amount": "1020.00"},
        {"code": "SP_DA", "name": "SP. DA", "kind": "earning", "amount": "4017.60"},
        {"code": "MED_ALLOW", "name": "MEDICAL ALLOW", "kind": "earning", "amount": "650.00"},
        {"code": "TEA_ALLOW", "name": "TEA ALLOW", "kind": "earning", "amount": "550.00"},
        {"code": "EXTRA_WORK", "name": "EXTRA WORK SAL", "kind": "earning", "amount": "0.00"},
        {"code": "SP_ALLOW", "name": "SPECIAL ALLOW", "kind": "earning", "amount": "0.00"},
        {"code": "HRA", "name": "HOUSE RENT", "kind": "earning", "amount": "7660.13"},
        {"code": "EXTRA_ALLOW", "name": "EXTRA ALLOW", "kind": "earning", "amount": "500.00"},
        {"code": "WASH_ALLOW", "name": "WASHING ALLOW", "kind": "earning", "amount": "300.00"},
        {"code": "NIGHTS", "name": "NIGHTS", "kind": "earning", "amount": "0.00"},
        {"code": "TRAVEL_ALLOW", "name": "TRAVELLING ALL", "kind": "earning", "amount": "650.00"},
        {"code": "DIFF", "name": "DIFFERENCE", "kind": "earning", "amount": "0.27"},
        {"code": "ADVANCE", "name": "ADVANCE", "kind": "deduction", "amount": "0.00"},
        {"code": "PF", "name": "PROV. FUND", "kind": "deduction", "amount": "3283.00"},
        {"code": "LIC", "name": "LIC PREMIUM", "kind": "deduction", "amount": "0.00"},
        {"code": "PT", "name": "PROF. TAX", "kind": "deduction", "amount": "200.00"},
        {"code": "SOCIETY", "name": "SOCIETY CONTRI.", "kind": "deduction", "amount": "1000.00"},
        {"code": "LOAN_DED", "name": "LOAN DEDUCT.", "kind": "deduction", "amount": "0.00"},
        {"code": "LWF", "name": "LABOUR WELFARE", "kind": "deduction", "amount": "0.00"},
    ]
    return SimpleNamespace(
        pk="sample",
        run_id=None,
        run=run,
        employee=emp,
        total_days=30,
        present_days=Decimal("25.0"),
        paid_leave_days=Decimal("1.0"),
        absent_days=Decimal("0.0"),
        leave_encashed_days=Decimal("0.0"),
        lop_days=Decimal("0.0"),
        off_days=Decimal("4.0"),
        payable_days=Decimal("29.0"),
        late_count=0,
        overtime_minutes=0,
        leave_breakdown={"CL": 1.0, "SL": 0.0, "PL": 0.0, "ML": 0.0},
        gross_earnings=Decimal("37668.00"),
        total_deductions=Decimal("4483.00"),
        net_pay=Decimal("33185.00"),
        line_items=line_items,
        remarks="Sample preview for accounts team verification.",
    )


@staff_required
def sample_payslip(request):
    if request.GET.get("format") == "pdf":
        return payslip_pdf_response(_sample_payslip_obj())
    payslip = _sample_payslip_obj()
    items = payslip.line_items
    earnings = [x for x in items if x.get("kind") == "earning"]
    deductions = [x for x in items if x.get("kind") == "deduction"]
    by_code = {x.get("code"): x.get("amount", "0.00") for x in items}
    lb = payslip.leave_breakdown
    net_rounded = rounded_rupees(payslip.net_pay)
    return render(request, "payroll/payslip_detail.html", {
        "payslip": payslip,
        "is_sample": True,
        "earnings": earnings,
        "deductions": deductions,
        "basic_amt": by_code.get("BASIC", "0.00"),
        "da_amt": by_code.get("DA", "0.00"),
        "cl_days": lb.get("CL", 0),
        "sl_days": lb.get("SL", 0),
        "pl_days": lb.get("PL", 0),
        "ml_days": lb.get("ML", 0),
        "ot_hours": "0.00",
        "net_rounded": net_rounded,
        "net_in_words": amount_in_words(net_rounded),
    })


@staff_required
def payslip_template(request):
    from core.models import SystemSetting
    from .forms import PayslipTemplateForm
    s = SystemSetting.get()
    form = PayslipTemplateForm(request.POST or None, instance=s)
    if request.method == "POST" and form.is_valid():
        form.save()
        ActivityLog.log(request, "Payslip template updated", s.payslip_style, s.payslip_title)
        messages.success(request, "Payslip template settings saved.")
        return redirect("payroll:payslip_template")
    return render(request, "payroll/payslip_template.html", {"form": form, "settings_obj": s})


@staff_required
def run_bulk_payslips_zip(request, pk):
    run = get_object_or_404(PayrollRun, pk=pk)
    payslips = list(run.payslips.select_related("employee", "employee__department", "employee__designation"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in payslips:
            fname = f"payslip_{p.employee.device_user_id}_{run.month:%Y_%m}.pdf"
            zf.writestr(fname, build_payslip_pdf_bytes(p))
    resp = HttpResponse(buf.getvalue(), content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="payslips_{run.month:%Y_%m}.zip"'
    return resp


@staff_required
@require_POST
def payslip_email(request, pk):
    payslip = get_object_or_404(
        Payslip.objects.select_related("run", "employee", "employee__department", "employee__designation"), pk=pk
    )
    back = safe_next(request, request.POST.get("next"), reverse("payroll:payslip_detail", args=[payslip.pk]))
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your Hostinger / SMTP settings in Settings.")
        return redirect(back)
    to = request.POST.get("to", "").strip() or payslip.employee.email
    if not to:
        messages.error(request, f"{payslip.employee.name} has no email address.")
        return redirect(back)
    fname = f"payslip_{payslip.employee.device_user_id}_{payslip.run.month:%Y_%m}.pdf"
    try:
        send_portal_email(
            subject=f"Payslip for {payslip.run.month:%B %Y}",
            body=f"Hi {payslip.employee.name},\n\nPlease find attached your payslip for {payslip.run.month:%B %Y}.",
            to=to,
            attachments=[(fname, build_payslip_pdf_bytes(payslip), "application/pdf")],
        )
        ActivityLog.log(request, "Payslip emailed", payslip.employee, to)
        messages.success(request, f"Emailed payslip to {to}.")
    except Exception as exc:
        messages.error(request, f"Could not send email: {exc}")
    return redirect(back)


@staff_required
@require_POST
def run_email_payslips(request, pk):
    run = get_object_or_404(PayrollRun, pk=pk)
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your Hostinger / SMTP settings in Settings.")
        return redirect("payroll:run_detail", pk=run.pk)
    payslips = list(run.payslips.select_related("employee", "employee__department", "employee__designation"))
    sent, skipped = 0, 0
    for p in payslips:
        if not p.employee.email:
            skipped += 1
            continue
        pdf_bytes = build_payslip_pdf_bytes(p)
        fname = f"payslip_{p.employee.device_user_id}_{run.month:%Y_%m}.pdf"
        send_portal_email(
            subject=f"Payslip for {run.month:%B %Y}",
            body=f"Hi {p.employee.name},\n\nPlease find attached your payslip for {run.month:%B %Y}.",
            to=[p.employee.email],
            attachments=[(fname, pdf_bytes, "application/pdf")],
        )
        sent += 1
    ActivityLog.log(request, "Payslips emailed", f"{run.month:%B %Y}", f"{sent} sent, {skipped} skipped")
    messages.success(request, f"Emailed {sent} payslip(s)" + (f" ({skipped} skipped without email)" if skipped else "."))
    return redirect("payroll:run_detail", pk=run.pk)


# ---------------------------------------------------------------- employee salaries
@staff_required
def salary_list(request):
    if request.method == "POST":
        action = request.POST.get("action")
        emp_ids = [int(x) for x in request.POST.getlist("employee_ids") if x.isdigit()]
        eff_raw = request.POST.get("effective_from")
        eff_date = dt.date.fromisoformat(eff_raw) if eff_raw else timezone.localdate()

        if action == "bulk_assign" and emp_ids:
            structure = get_object_or_404(SalaryStructure, pk=request.POST.get("structure_id"), is_active=True)
            emps = Employee.objects.filter(pk__in=emp_ids, status=Employee.STATUS_ACTIVE)
            created = 0
            for emp in emps:
                _, was_created = EmployeeSalary.objects.get_or_create(
                    employee=emp,
                    defaults={"structure": structure, "effective_from": eff_date},
                )
                if was_created:
                    created += 1
                    SalaryRevision.objects.create(
                        employee=emp, structure=structure, old_basic=None, new_basic=None,
                        effective_from=eff_date, reason="Bulk structure assignment", revised_by=request.user,
                    )
            ActivityLog.log(request, "Bulk salary assigned", f"{created} staff -> {structure.name}")
            messages.success(request, f"Assigned {structure.name} to {created} employee(s).")
            return redirect("payroll:salary_list")

        if action == "bulk_revise" and emp_ids:
            mode = request.POST.get("revise_mode", "pct")
            try:
                val = Decimal(request.POST.get("revise_value", "0"))
            except Exception:
                val = Decimal("0")
            if val != 0:
                profiles = EmployeeSalary.objects.filter(employee_id__in=emp_ids).select_related("structure", "employee")
                updated = 0
                for prof in profiles:
                    base = prof.basic_override
                    if base is None:
                        basic_item = prof.structure.items.filter(component__code="BASIC").first()
                        base = basic_item.amount if basic_item else Decimal("0")
                    new_basic = (base * (Decimal("1") + val / Decimal("100"))) if mode == "pct" else (base + val)
                    new_basic_q = max(Decimal("0.00"), new_basic.quantize(Decimal("0.01")))
                    SalaryRevision.objects.create(
                        employee=prof.employee, structure=prof.structure,
                        old_basic=base, new_basic=new_basic_q,
                        effective_from=eff_date,
                        reason=f"Bulk revision ({val}%)" if mode == "pct" else f"Bulk revision (+{val})",
                        revised_by=request.user,
                    )
                    prof.basic_override = new_basic_q
                    prof.effective_from = eff_date
                    prof.save(update_fields=["basic_override", "effective_from", "updated_at"])
                    updated += 1
                ActivityLog.log(request, "Bulk salary revised", f"{updated} staff ({mode}: {val})")
                messages.success(request, f"Revised Basic salary for {updated} employee(s).")
            return redirect("payroll:salary_list")

    assignments = (
        EmployeeSalary.objects
        .select_related("employee", "employee__department", "structure")
        .order_by("employee__name")
    )
    assigned_ids = set(assignments.values_list("employee_id", flat=True))
    unassigned = (
        Employee.objects
        .filter(status=Employee.STATUS_ACTIVE)
        .select_related("department")
        .exclude(pk__in=assigned_ids)
        .order_by("name")
    )
    structures = SalaryStructure.objects.filter(is_active=True).order_by("name")
    recent_revisions = SalaryRevision.objects.select_related("employee", "structure", "revised_by")[:15]
    return render(request, "payroll/salary_list.html", {
        "assignments": assignments, "unassigned": unassigned,
        "structures": structures, "today_iso": timezone.localdate().isoformat(),
        "recent_revisions": recent_revisions,
    })


@staff_required
def salary_assign(request, pk=None):
    instance = get_object_or_404(EmployeeSalary, pk=pk) if pk else None
    old_basic = instance.basic_override if instance else None
    old_struct_id = instance.structure_id if instance else None
    initial = {}
    if not instance and request.GET.get("employee"):
        initial["employee"] = request.GET["employee"]
    form = EmployeeSalaryForm(request.POST or None, instance=instance, initial=initial)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        if not instance or obj.basic_override != old_basic or obj.structure_id != old_struct_id:
            SalaryRevision.objects.create(
                employee=obj.employee, structure=obj.structure,
                old_basic=old_basic, new_basic=obj.basic_override,
                effective_from=obj.effective_from,
                reason="Initial assignment" if not instance else "Salary / structure updated",
                revised_by=request.user,
            )
        ActivityLog.log(request, "Employee salary updated", obj.employee, obj.structure.name)
        messages.success(request, f"Saved salary assignment for {obj.employee.name}.")
        return redirect("payroll:salary_list")
    revisions = instance.employee.salary_revisions.select_related("structure", "revised_by")[:10] if instance else []
    return render(request, "payroll/salary_form.html", {"form": form, "obj": instance, "revisions": revisions})


# ---------------------------------------------------------------- structures & components
@staff_required
def structure_list(request):
    structures = SalaryStructure.objects.prefetch_related("items__component")
    return render(request, "payroll/structure_list.html", {"structures": structures})


@staff_required
def structure_form(request, pk=None):
    obj = get_object_or_404(SalaryStructure, pk=pk) if pk else None
    components = list(SalaryComponent.objects.filter(is_active=True))
    existing = {it.component_id: it.amount for it in obj.items.all()} if obj else {}
    form = SalaryStructureForm(request.POST or None, instance=obj)

    if request.method == "POST" and form.is_valid():
        obj = form.save()
        obj.items.all().delete()
        for comp in components:
            if request.POST.get(f"use_{comp.pk}"):
                raw_amt = request.POST.get(f"amt_{comp.pk}", "").strip()
                try:
                    amt = Decimal(raw_amt) if raw_amt else comp.default_amount
                except Exception:
                    amt = comp.default_amount
                SalaryStructureItem.objects.create(structure=obj, component=comp, amount=amt)
        ActivityLog.log(request, "Salary structure saved", obj.name)
        messages.success(request, f"Saved salary structure '{obj.name}'.")
        return redirect("payroll:structure_list")

    comp_rows = [
        {
            "comp": c,
            "checked": (c.pk in existing) if obj else True,
            "amount": existing[c.pk] if c.pk in existing else c.default_amount,
        }
        for c in components
    ]
    return render(request, "payroll/structure_form.html", {
        "form": form, "obj": obj, "comp_rows": comp_rows,
    })


@staff_required
def component_list(request):
    if request.method == "POST":
        if request.POST.get("seed") == "paycalc":
            n = seed_paycalc_preset()
            messages.success(request, f"Loaded PAYCALC.PRG preset ({n} new component(s), 3 structures, and Extra Allowance rules).")
            return redirect("payroll:component_list")
        if request.POST.get("seed") == "hospital":
            n = seed_hospital_payslip_preset()
            messages.success(request, f"Added {n} hospital payslip component(s) and CL/SL/PL/ML leave types.")
            return redirect("payroll:component_list")
        if request.POST.get("seed"):
            n = seed_default_components()
            messages.success(request, f"Added {n} standard pay component(s)." if n else "Standard components already exist.")
            return redirect("payroll:component_list")
    return render(request, "payroll/component_list.html", {
        "components": SalaryComponent.objects.all(),
    })


@staff_required
def component_form(request, pk=None):
    obj = get_object_or_404(SalaryComponent, pk=pk) if pk else None
    form = SalaryComponentForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        ActivityLog.log(request, "Pay component saved", obj.code)
        messages.success(request, f"Saved pay component '{obj.name}'.")
        return redirect("payroll:component_list")
    return render(request, "payroll/component_form.html", {"form": form, "obj": obj})


# ---------------------------------------------------------------- loans & expenses
@staff_required
def loan_list(request):
    form = EmployeeLoanForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        loan = form.save(commit=False)
        loan.remaining_amount = loan.total_amount
        loan.created_by = request.user
        loan.save()
        ActivityLog.log(request, "Loan / advance added", loan.employee, f"{loan.title} ({loan.total_amount})")
        messages.success(request, f"Recorded '{loan.title}' for {loan.employee.name}.")
        return redirect("payroll:loan_list")
    return render(request, "payroll/loan_list.html", {
        "form": form,
        "loans": EmployeeLoan.objects.select_related("employee"),
    })


@staff_required
@require_POST
def loan_toggle(request, pk):
    loan = get_object_or_404(EmployeeLoan, pk=pk)
    if loan.status == EmployeeLoan.STATUS_ACTIVE:
        loan.status = EmployeeLoan.STATUS_PAUSED
    elif loan.status == EmployeeLoan.STATUS_PAUSED:
        loan.status = EmployeeLoan.STATUS_ACTIVE
    loan.save(update_fields=["status"])
    messages.success(request, f"{loan.title} is now {loan.get_status_display().lower()}.")
    return redirect("payroll:loan_list")


@staff_required
def expense_list(request):
    status = request.GET.get("status", "pending")
    qs = ExpenseClaim.objects.select_related("employee", "reviewed_by", "paid_in_run")
    if status != "all":
        qs = qs.filter(status=status)
    return render(request, "payroll/expense_list.html", {
        "claims": qs[:100], "status": status, "statuses": ExpenseClaim.STATUS_CHOICES,
    })


@staff_required
@require_POST
def expense_review(request, pk):
    claim = get_object_or_404(ExpenseClaim, pk=pk)
    decision = request.POST.get("decision")
    if claim.status == ExpenseClaim.STATUS_PENDING and decision in ("approve", "reject"):
        claim.status = ExpenseClaim.STATUS_APPROVED if decision == "approve" else ExpenseClaim.STATUS_REJECTED
        claim.reviewed_by = request.user
        claim.reviewed_at = timezone.now()
        claim.save(update_fields=["status", "reviewed_by", "reviewed_at"])
        ActivityLog.log(request, f"Expense {claim.status}", claim.employee, f"{claim.title} ({claim.amount})")
        messages.success(request, f"Expense claim {claim.get_status_display().lower()}.")
    return redirect("payroll:expense_list")


# ---------------------------------------------------------------- component eligibility rules
@staff_required
def rule_list(request):
    from .models import ComponentRule
    if request.method == "POST" and request.POST.get("seed_extra") == "1":
        comp = SalaryComponent.objects.filter(code="EXTRA_ALLOW").first()
        if not comp:
            messages.warning(request, "Create or load the EXTRA_ALLOW component first (under Pay components).")
        else:
            presets = [
                ("No Extra Allowance if Absent > 0", ComponentRule.COND_ABSENT_GT, 0),
                ("No Extra Allowance if Total Leaves > 12", ComponentRule.COND_LEAVE_GT, 12),
                ("No Extra Allowance if Emp ID > 5000", ComponentRule.COND_EMP_NO_GT, 5000),
            ]
            created = 0
            for r_name, cond, thresh in presets:
                _, was_new = ComponentRule.objects.get_or_create(
                    component=comp, condition_type=cond,
                    defaults={"name": r_name, "threshold": thresh, "action": ComponentRule.ACTION_ZERO, "is_active": True},
                )
                if was_new:
                    created += 1
            messages.success(request, f"Added {created} Extra Allowance rule(s).")
        return redirect("payroll:rule_list")
    return render(request, "payroll/rule_list.html", {
        "rules": ComponentRule.objects.select_related("component").all(),
    })


@staff_required
def rule_form(request, pk=None):
    from .forms import ComponentRuleForm
    from .models import ComponentRule
    obj = get_object_or_404(ComponentRule, pk=pk) if pk else None
    form = ComponentRuleForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        r = form.save()
        ActivityLog.log(request, "Component rule saved", r.component.code, r.name)
        messages.success(request, f"Saved rule '{r.name}'.")
        return redirect("payroll:rule_list")
    return render(request, "payroll/rule_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def rule_delete(request, pk):
    from .models import ComponentRule
    obj = get_object_or_404(ComponentRule, pk=pk)
    name = obj.name
    obj.delete()
    ActivityLog.log(request, "Component rule deleted", name)
    messages.success(request, f"Deleted rule '{name}'.")
    return redirect("payroll:rule_list")


@staff_required
def fnf_list(request):
    from employees.models import CompanyAsset
    exiting = list(
        Employee.objects.filter(exit_date__isnull=False)
        .select_related("department", "designation")
        .order_by("-exit_date", "name")
    )
    rows = []
    for emp in exiting:
        unreturned = emp.assets.filter(status=CompanyAsset.STATUS_ASSIGNED).count()
        loan_bal = sum((l.remaining_amount for l in emp.loans.filter(status=EmployeeLoan.STATUS_ACTIVE, remaining_amount__gt=0)), Decimal("0.00"))
        latest_ps = emp.payslips.select_related("run").order_by("-run__month").first()
        latest_net = latest_ps.net_pay if latest_ps else Decimal("0.00")
        est_fnf = latest_net - loan_bal
        rows.append({
            "employee": emp,
            "unreturned_assets": unreturned,
            "loan_balance": loan_bal,
            "latest_payslip": latest_ps,
            "latest_net": latest_net,
            "est_fnf": est_fnf,
        })
    if request.GET.get("export") == "xlsx":
        return xlsx_response(
            "fnf_settlements", "F&F Settlements",
            ["Employee ID", "Name", "Department", "Exit Date", "Latest Net Pay", "Open Loan Balance", "Est. Net F&F", "Unreturned Assets"],
            [
                [
                    r["employee"].device_user_id, r["employee"].name,
                    r["employee"].department.name if r["employee"].department_id else "",
                    r["employee"].exit_date, float(r["latest_net"]), float(r["loan_balance"]),
                    float(r["est_fnf"]), r["unreturned_assets"],
                ]
                for r in rows
            ],
            title="Full & Final (F&F) Settlement Summary",
            col_widths={2: 24, 3: 18, 4: 14, 5: 16, 6: 18, 7: 16, 8: 16},
        )
    return render(request, "payroll/fnf_list.html", {"rows": rows})
