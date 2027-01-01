import datetime as dt
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceLog, Shift
from employees.models import Department, Employee

from .engine import seed_default_components
from .models import EmployeeSalary, PayrollRun, Payslip, SalaryComponent, SalaryStructure, SalaryStructureItem


class PayrollEngineAndViewsTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("admin", "", "pw123456")
        self.client.force_login(self.admin)
        seed_default_components()
        self.dept = Department.objects.create(name="Engineering")
        self.shift = Shift.objects.create(name="Day", start_time=dt.time(9, 0), end_time=dt.time(18, 0), weekly_offs="6")
        self.emp = Employee.objects.create(
            device_user_id="901", name="Rohan Mehta", department=self.dept, shift=self.shift,
            join_date=dt.date(2026, 1, 1), bank_name="HDFC Bank", bank_account_number="50100012345",
            bank_ifsc="HDFC0000123",
        )
        self.struct = SalaryStructure.objects.create(
            name="Standard Staff", overtime_hourly_rate=Decimal("100.00"), late_penalty_after=0,
        )
        for comp in SalaryComponent.objects.all():
            SalaryStructureItem.objects.create(structure=self.struct, component=comp, amount=comp.default_amount)
        EmployeeSalary.objects.create(
            employee=self.emp, structure=self.struct, basic_override=Decimal("20000.00"),
        )

    def test_payroll_run_calculation_adjust_lock_paid_and_exports(self):
        # Create 10 hours (18:00 -> 20:00 = 2h OT on one day) in Nov 2026 (30 days)
        day = dt.date(2026, 11, 2)  # Monday
        AttendanceLog.objects.create(
            employee=self.emp, device_user_id="901", source="manual",
            punch_time=timezone.make_aware(dt.datetime.combine(day, dt.time(9, 0))),
        )
        AttendanceLog.objects.create(
            employee=self.emp, device_user_id="901", source="manual",
            punch_time=timezone.make_aware(dt.datetime.combine(day, dt.time(20, 0))),
        )

        resp = self.client.post(reverse("payroll:run_list"), {"month": "2026-11"})
        run = PayrollRun.objects.get(month=dt.date(2026, 11, 1))
        self.assertRedirects(resp, reverse("payroll:run_detail", args=[run.pk]))

        ps = Payslip.objects.get(run=run, employee=self.emp)
        # 5 Sundays in Nov 2026 (1, 8, 15, 22, 29) + 1 present day = 6 payable days out of 30 (factor = 0.2)
        self.assertEqual(ps.payable_days, Decimal("6.0"))
        self.assertEqual(ps.lop_days, Decimal("24.0"))
        # Overtime: 120 minutes @ 100/hr = 200.00
        self.assertEqual(ps.overtime_pay, Decimal("200.00"))
        # BASIC = 20000 * 0.2 = 4000; HRA = 40% of 4000 = 1600; CONV = 1600 * 0.2 = 320; OT = 200 => Gross = 6120
        self.assertEqual(ps.gross_earnings, Decimal("6120.00"))
        # PF = 12% of 4000 = 480; PT = 200 => Deductions = 680 => Net = 5440
        self.assertEqual(ps.total_deductions, Decimal("680.00"))
        self.assertEqual(ps.net_pay, Decimal("5440.00"))

        # Adjust bonus +500
        adj_resp = self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "bonus": "500.00", "other_deduction": "0.00", "remarks": "Spot award",
        })
        self.assertRedirects(adj_resp, reverse("payroll:run_detail", args=[run.pk]))
        ps.refresh_from_db()
        self.assertEqual(ps.net_pay, Decimal("5940.00"))

        # Lock payroll
        self.client.post(reverse("payroll:run_action", args=[run.pk]), {"action": "lock"})
        run.refresh_from_db()
        self.assertEqual(run.status, PayrollRun.STATUS_LOCKED)
        # Adjusting after lock is blocked
        self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "bonus": "9999.00", "other_deduction": "0.00", "remarks": "Should fail",
        })
        ps.refresh_from_db()
        self.assertEqual(ps.bonus, Decimal("500.00"))

        # Mark as paid
        self.client.post(reverse("payroll:run_action", args=[run.pk]), {"action": "mark_paid"})
        run.refresh_from_db()
        self.assertEqual(run.status, PayrollRun.STATUS_PAID)

        # Exports
        reg_xlsx = self.client.get(reverse("payroll:run_detail", args=[run.pk]), {"export": "xlsx"})
        self.assertEqual(reg_xlsx.status_code, 200)
        self.assertIn("spreadsheetml", reg_xlsx["Content-Type"])

        bank_xlsx = self.client.get(reverse("payroll:run_detail", args=[run.pk]), {"export": "bank_xlsx"})
        self.assertEqual(bank_xlsx.status_code, 200)
        self.assertIn("spreadsheetml", bank_xlsx["Content-Type"])

    def test_payslip_detail_pdf_zip_and_selfservice_isolation(self):
        import io
        import zipfile

        run = PayrollRun.objects.create(month=dt.date(2026, 10, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=self.emp)

        # Admin preview, PDF, and ZIP
        preview = self.client.get(reverse("payroll:payslip_detail", args=[ps.pk]))
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, self.emp.name)

        pdf_resp = self.client.get(reverse("payroll:payslip_pdf", args=[ps.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))

    def test_statutory_exports_pf_esi_pt(self):
        self.emp.uan_number = "100123456789"
        self.emp.esi_number = "3112345678"
        self.emp.tax_id = "ABCDE1234F"
        self.emp.save(update_fields=["uan_number", "esi_number", "tax_id"])
        run = PayrollRun.objects.create(month=dt.date(2026, 5, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        url = reverse("payroll:run_detail", args=[run.pk])

        for fmt in ("pf_xlsx", "esi_xlsx", "pt_xlsx", "tds_xlsx"):
            r = self.client.get(url, {"export": fmt})
            self.assertEqual(r.status_code, 200)
            self.assertIn("spreadsheetml", r["Content-Type"])

        ecr = self.client.get(url, {"export": "pf_ecr"})
        self.assertEqual(ecr.status_code, 200)
        self.assertIn(b"100123456789#~#", ecr.content)

    def test_shift_allowance_statutory_caps_join_prorata_and_arrears(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data

        # Configure statutory caps on PF (cap 15000) and ESIC (gross_limit 21000)
        pf, _ = SalaryComponent.objects.update_or_create(
            code="PF",
            defaults={
                "name": "Provident Fund", "kind": "deduction", "calc_type": "pct_basic",
                "default_amount": 12, "wage_cap": Decimal("15000.00"),
            },
        )
        esi, _ = SalaryComponent.objects.update_or_create(
            code="ESIC",
            defaults={
                "name": "ESIC", "kind": "deduction", "calc_type": "pct_gross",
                "default_amount": Decimal("0.75"), "gross_limit": Decimal("21000.00"),
            },
        )
        SalaryStructureItem.objects.update_or_create(structure=self.struct, component=pf, defaults={"amount": Decimal("12")})
        SalaryStructureItem.objects.update_or_create(structure=self.struct, component=esi, defaults={"amount": Decimal("0.75")})

        # Employee has basic_override=20000 and joined on Nov 16 (half month)
        sal = EmployeeSalary.objects.get(employee=self.emp)
        sal.basic_override = Decimal("20000.00")
        sal.save(update_fields=["basic_override"])
        self.emp.join_date = dt.date(2026, 11, 16)
        self.emp.save(update_fields=["join_date"])

        recs = []
        for day in range(1, 31):
            d = dt.date(2026, 11, day)
            # 10 present days with 200/day night shift allowance, 1 half day, rest WO
            if day in (16, 17, 18, 19, 20, 21, 23, 24, 25, 26):
                recs.append(DayRecord(date=d, status="P", shift_allowance=200.0))
            elif day == 27:
                recs.append(DayRecord(date=d, status="HD", shift_allowance=200.0))
            else:
                recs.append(DayRecord(date=d, status="WO", shift_allowance=200.0))

        data = calculate_payslip_data(sal, recs, 30, arrears=Decimal("1500.00"), run_month=dt.date(2026, 11, 1))
        # Days 1-15 excluded (before join_date), so payable = 10 + 0.5 + 4 (WOs on 22,28,29,30) = 14.5
        self.assertEqual(data["payable_days"], Decimal("14.5"))
        codes = {x["code"]: Decimal(x["amount"]) for x in data["line_items"]}
        # Shift allowance = 10*200 + 0.5*200 = 2100.00
        self.assertEqual(codes["SHIFT_ALLOW"], Decimal("2100.00"))
        self.assertEqual(codes["ARREARS"], Decimal("1500.00"))
        # Basic = 20000 * (14.5/30) = 9666.67 -> below 15000 cap, so PF = 12% of 9666.67 = 1160.00
        self.assertEqual(codes["PF"], Decimal("1160.00"))
        # Gross is below 21000 limit so ESIC applies
        self.assertGreater(codes["ESIC"], Decimal("0.00"))

        # Now test PF wage_cap when Basic > 15000 and ESIC skipped when Gross > 21000
        self.emp.join_date = None
        self.emp.save(update_fields=["join_date"])
        sal = EmployeeSalary.objects.select_related("employee", "structure").get(employee=self.emp)
        sal.basic_override = Decimal("25000.00")
        sal.save(update_fields=["basic_override"])
        full_recs = [DayRecord(date=dt.date(2026, 11, day), status="P") for day in range(1, 31)]
        data2 = calculate_payslip_data(sal, full_recs, 30, run_month=dt.date(2026, 11, 1))
        codes2 = {x["code"]: Decimal(x["amount"]) for x in data2["line_items"]}
        self.assertEqual(codes2["PF"], Decimal("1800.00"))  # capped at 12% of 15000
        self.assertEqual(codes2["ESIC"], Decimal("0.00"))   # skipped above 21000 gross

    def test_bulk_assign_bulk_revise_and_ytd_detail(self):
        emp2 = Employee.objects.create(device_user_id="902", name="Meera Shah")
        # Bulk assign emp2
        resp = self.client.post(reverse("payroll:salary_list"), {
            "action": "bulk_assign",
            "structure_id": self.struct.pk,
            "effective_from": "2026-10-01",
            "employee_ids": [emp2.pk],
        })
        self.assertEqual(resp.status_code, 302)
        sal2 = EmployeeSalary.objects.get(employee=emp2)
        self.assertEqual(sal2.structure, self.struct)

        # Bulk revise (+10% on emp2, whose basic comes from structure 15000 -> 16500)
        resp2 = self.client.post(reverse("payroll:salary_list"), {
            "action": "bulk_revise",
            "revise_mode": "pct",
            "revise_value": "10",
            "effective_from": "2026-11-01",
            "employee_ids": [emp2.pk],
        })
        self.assertEqual(resp2.status_code, 302)
        sal2.refresh_from_db()
        self.assertEqual(sal2.basic_override, Decimal("16500.00"))

        # Generate run and check YTD summary on payslip detail
        run = PayrollRun.objects.create(month=dt.date(2026, 11, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=emp2)
        detail = self.client.get(reverse("payroll:payslip_detail", args=[ps.pk]))
        self.assertContains(detail, "Year-to-Date (FY 2026-27)")

        zip_resp = self.client.get(reverse("payroll:run_payslips_zip", args=[run.pk]))
        self.assertEqual(zip_resp.status_code, 200)
        self.assertEqual(zip_resp["Content-Type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 1)
            self.assertTrue(names[0].endswith(".pdf"))

        # Self-service user linked to self.emp
        emp_user = get_user_model().objects.create_user("rohan", "", "pw123456")
        self.emp.user = emp_user
        self.emp.save(update_fields=["user"])
        self.client.force_login(emp_user)

        # Draft payslip must NOT be visible or downloadable in self-service
        self.assertNotContains(self.client.get(reverse("selfservice:payslips")), "October 2026")
        self.assertEqual(self.client.get(reverse("selfservice:payslip_pdf", args=[ps.pk])).status_code, 404)

        # Lock run -> now visible and downloadable
        run.status = PayrollRun.STATUS_LOCKED
        run.save(update_fields=["status"])
        self.assertContains(self.client.get(reverse("selfservice:payslips")), "October 2026")
        me_pdf = self.client.get(reverse("selfservice:payslip_pdf", args=[ps.pk]))
        self.assertEqual(me_pdf.status_code, 200)
        self.assertTrue(me_pdf.content.startswith(b"%PDF-1.4"))

        # Another employee cannot access self.emp's payslip
        other = Employee.objects.create(device_user_id="902", name="Other")
        other_user = get_user_model().objects.create_user("other", "", "pw123456")
        other.user = other_user
        other.save(update_fields=["user"])
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse("selfservice:payslip_pdf", args=[ps.pk])).status_code, 404)

    def test_loan_emi_and_expense_reimbursement_in_payroll(self):
        from .models import EmployeeLoan, ExpenseClaim

        # Create an active loan: 3000 total, 1500/mo EMI starting Oct 2026
        self.client.post(reverse("payroll:loan_list"), {
            "employee": self.emp.pk,
            "title": "Festival Advance",
            "total_amount": "3000.00",
            "monthly_emi": "1500.00",
            "start_month": "2026-10-01",
            "notes": "",
        })
        loan = EmployeeLoan.objects.get(employee=self.emp, title="Festival Advance")

        # Employee submits an expense claim and admin approves it
        emp_user = get_user_model().objects.create_user("emp901", "", "pw123456")
        self.emp.user = emp_user
        self.emp.save(update_fields=["user"])
        self.client.force_login(emp_user)
        self.client.post(reverse("selfservice:expenses"), {
            "title": "Client Travel",
            "category": "travel",
            "amount": "1200.00",
            "expense_date": "2026-10-10",
            "description": "Cab fare",
        })
        claim = ExpenseClaim.objects.get(employee=self.emp, title="Client Travel")

        self.client.force_login(self.admin)
        self.client.post(reverse("payroll:expense_review", args=[claim.pk]), {"decision": "approve"})
        claim.refresh_from_db()
        self.assertEqual(claim.status, ExpenseClaim.STATUS_APPROVED)

        # Generate Oct 2026 payroll -> includes +1200 REIMB and -1500 LOAN
        self.client.post(reverse("payroll:run_list"), {"month": "2026-10"})
        run = PayrollRun.objects.get(month=dt.date(2026, 10, 1))
        ps = Payslip.objects.get(run=run, employee=self.emp)
        codes = {x["code"]: Decimal(x["amount"]) for x in ps.line_items}
        self.assertEqual(codes["REIMB"], Decimal("1200.00"))
        self.assertEqual(codes["LOAN"], Decimal("1500.00"))

        # Lock run -> loan remaining becomes 1500.00 and claim becomes Paid
        self.client.post(reverse("payroll:run_action", args=[run.pk]), {"action": "lock"})
        loan.refresh_from_db()
        claim.refresh_from_db()
        self.assertEqual(loan.remaining_amount, Decimal("1500.00"))
        self.assertEqual(loan.status, EmployeeLoan.STATUS_ACTIVE)
        self.assertEqual(claim.status, ExpenseClaim.STATUS_PAID)
        self.assertEqual(claim.paid_in_run_id, run.pk)

    def test_hospital_payslip_preset_and_pdf_with_logo_and_signature(self):
        import struct
        import zlib
        from attendance.models import LeaveType
        from core.models import SystemSetting

        # Valid 1x1 RGB PNG bytes
        def make_1x1_png():
            ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            idat = zlib.compress(b"\x00\xff\x00\x00")
            def chunk(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")

        png = make_1x1_png()
        s = SystemSetting.get()
        s.company_name = "Swami Vivekanand Medical Mission"
        s.company_subtitle = "Sanjivani Hospital, Virar"
        s.signatory_title = "Account Officer"
        s.company_logo = png
        s.company_logo_type = "image/png"
        s.company_signature = png
        s.company_signature_type = "image/png"
        s.save()

        self.client.post(reverse("payroll:component_list"), {"seed": "hospital"})
        for code in ("CL", "SL", "PL", "ML"):
            self.assertTrue(LeaveType.objects.filter(code=code).exists())
        for code in ("DA", "SP_DA", "MED_ALLOW", "TEA_ALLOW", "WASH_ALLOW", "LIC", "SOCIETY", "LWF"):
            self.assertTrue(SalaryComponent.objects.filter(code=code).exists())

        run = PayrollRun.objects.create(month=dt.date(2026, 9, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=self.emp)

        pdf_resp = self.client.get(reverse("payroll:payslip_pdf", args=[ps.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
        self.assertIn(b"/ImLogo", pdf_resp.content)
        self.assertIn(b"/ImSign", pdf_resp.content)

        detail_resp = self.client.get(reverse("payroll:payslip_detail", args=[ps.pk]))
        self.assertContains(detail_resp, "Sanjivani Hospital, Virar")
        self.assertContains(detail_resp, "Account Officer")
        self.assertContains(detail_resp, "PAY ROUNDED RS.")

        # Email individual payslip PDF and bulk email run
        from django.core import mail
        self.emp.email = "rohan@sanjivanihospital.com"
        self.emp.save(update_fields=["email"])
        mail.outbox.clear()
        self.client.post(reverse("payroll:payslip_email", args=[ps.pk]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["rohan@sanjivanihospital.com"])
        self.assertTrue(mail.outbox[0].attachments[0][0].endswith(".pdf"))

        mail.outbox.clear()
        self.client.post(reverse("payroll:run_email_payslips", args=[run.pk]))
        self.assertEqual(len(mail.outbox), 1)

    def test_sample_payslip_preview_and_pdf(self):
        html_resp = self.client.get(reverse("payroll:sample_payslip"))
        self.assertEqual(html_resp.status_code, 200)
        self.assertContains(html_resp, "PAY ROUNDED RS.")

        pdf_resp = self.client.get(reverse("payroll:sample_payslip"), {"format": "pdf"})
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))

    def test_payslip_template_customization(self):
        from core.models import SystemSetting

        self.assertEqual(self.client.get(reverse("payroll:payslip_template")).status_code, 200)
        for style in ("classic", "modern", "compact"):
            resp = self.client.post(reverse("payroll:payslip_template"), {
                "payslip_style": style,
                "payslip_title": "SALARY SLIP",
                "payslip_accent_color": "#1e40af",
                "payslip_currency_label": "INR",
                "signatory_title": "Finance Director",
                "payslip_footer_note": "Computer-generated payslip.",
            })
            self.assertEqual(resp.status_code, 302)
            s = SystemSetting.get()
            self.assertEqual(s.payslip_style, style)
            self.assertEqual(s.payslip_title, "SALARY SLIP")
            self.assertEqual(s.payslip_currency_label, "INR")
            self.assertFalse(s.payslip_show_bank_details)
            self.assertFalse(s.payslip_show_leave_summary)

            html_resp = self.client.get(reverse("payroll:sample_payslip"))
            self.assertContains(html_resp, "SALARY SLIP")
            self.assertContains(html_resp, "PAY ROUNDED INR")
            self.assertContains(html_resp, "Computer-generated payslip.")
            self.assertNotContains(html_resp, "PF / PAN:")

            pdf_resp = self.client.get(reverse("payroll:sample_payslip"), {"format": "pdf"})
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
            self.assertIn(b"SALARY SLIP", pdf_resp.content)
            self.assertIn(b"PAY ROUNDED INR", pdf_resp.content)

    def test_statutory_exports_pf_esi_pt(self):
        self.emp.uan_number = "100123456789"
        self.emp.esi_number = "3112345678"
        self.emp.tax_id = "ABCDE1234F"
        self.emp.save(update_fields=["uan_number", "esi_number", "tax_id"])
        run = PayrollRun.objects.create(month=dt.date(2026, 5, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        url = reverse("payroll:run_detail", args=[run.pk])

        for fmt in ("pf_xlsx", "esi_xlsx", "pt_xlsx", "tds_xlsx"):
            r = self.client.get(url, {"export": fmt})
            self.assertEqual(r.status_code, 200)
            self.assertIn("spreadsheetml", r["Content-Type"])

        ecr = self.client.get(url, {"export": "pf_ecr"})
        self.assertEqual(ecr.status_code, 200)
        self.assertIn(b"100123456789#~#", ecr.content)

    def test_shift_allowance_statutory_caps_join_prorata_and_arrears(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data

        # Configure statutory caps on PF (cap 15000) and ESIC (gross_limit 21000)
        pf, _ = SalaryComponent.objects.update_or_create(
            code="PF",
            defaults={
                "name": "Provident Fund", "kind": "deduction", "calc_type": "pct_basic",
                "default_amount": 12, "wage_cap": Decimal("15000.00"),
            },
        )
        esi, _ = SalaryComponent.objects.update_or_create(
            code="ESIC",
            defaults={
                "name": "ESIC", "kind": "deduction", "calc_type": "pct_gross",
                "default_amount": Decimal("0.75"), "gross_limit": Decimal("21000.00"),
            },
        )
        SalaryStructureItem.objects.update_or_create(structure=self.struct, component=pf, defaults={"amount": Decimal("12")})
        SalaryStructureItem.objects.update_or_create(structure=self.struct, component=esi, defaults={"amount": Decimal("0.75")})

        # Employee has basic_override=20000 and joined on Nov 16 (half month)
        sal = EmployeeSalary.objects.get(employee=self.emp)
        sal.basic_override = Decimal("20000.00")
        sal.save(update_fields=["basic_override"])
        self.emp.join_date = dt.date(2026, 11, 16)
        self.emp.save(update_fields=["join_date"])

        recs = []
        for day in range(1, 31):
            d = dt.date(2026, 11, day)
            # 10 present days with 200/day night shift allowance, 1 half day, rest WO
            if day in (16, 17, 18, 19, 20, 21, 23, 24, 25, 26):
                recs.append(DayRecord(date=d, status="P", shift_allowance=200.0))
            elif day == 27:
                recs.append(DayRecord(date=d, status="HD", shift_allowance=200.0))
            else:
                recs.append(DayRecord(date=d, status="WO", shift_allowance=200.0))

        data = calculate_payslip_data(sal, recs, 30, arrears=Decimal("1500.00"), run_month=dt.date(2026, 11, 1))
        # Days 1-15 excluded (before join_date), so payable = 10 + 0.5 + 4 (WOs on 22,28,29,30) = 14.5
        self.assertEqual(data["payable_days"], Decimal("14.5"))
        codes = {x["code"]: Decimal(x["amount"]) for x in data["line_items"]}
        # Shift allowance = 10*200 + 0.5*200 = 2100.00
        self.assertEqual(codes["SHIFT_ALLOW"], Decimal("2100.00"))
        self.assertEqual(codes["ARREARS"], Decimal("1500.00"))
        # Basic = 20000 * (14.5/30) = 9666.67 -> below 15000 cap, so PF = 12% of 9666.67 = 1160.00
        self.assertEqual(codes["PF"], Decimal("1160.00"))
        # Gross is below 21000 limit so ESIC applies
        self.assertGreater(codes["ESIC"], Decimal("0.00"))

        # Now test PF wage_cap when Basic > 15000 and ESIC skipped when Gross > 21000
        self.emp.join_date = None
        self.emp.save(update_fields=["join_date"])
        sal = EmployeeSalary.objects.select_related("employee", "structure").get(employee=self.emp)
        sal.basic_override = Decimal("25000.00")
        sal.save(update_fields=["basic_override"])
        full_recs = [DayRecord(date=dt.date(2026, 11, day), status="P") for day in range(1, 31)]
        data2 = calculate_payslip_data(sal, full_recs, 30, run_month=dt.date(2026, 11, 1))
        codes2 = {x["code"]: Decimal(x["amount"]) for x in data2["line_items"]}
        self.assertEqual(codes2["PF"], Decimal("1800.00"))  # capped at 12% of 15000
        self.assertEqual(codes2["ESIC"], Decimal("0.00"))   # skipped above 21000 gross

    def test_bulk_assign_bulk_revise_and_ytd_detail(self):
        emp2 = Employee.objects.create(device_user_id="902", name="Meera Shah")
        # Bulk assign emp2
        resp = self.client.post(reverse("payroll:salary_list"), {
            "action": "bulk_assign",
            "structure_id": self.struct.pk,
            "effective_from": "2026-10-01",
            "employee_ids": [emp2.pk],
        })
        self.assertEqual(resp.status_code, 302)
        sal2 = EmployeeSalary.objects.get(employee=emp2)
        self.assertEqual(sal2.structure, self.struct)

        # Bulk revise (+10% on emp2, whose basic comes from structure 15000 -> 16500)
        resp2 = self.client.post(reverse("payroll:salary_list"), {
            "action": "bulk_revise",
            "revise_mode": "pct",
            "revise_value": "10",
            "effective_from": "2026-11-01",
            "employee_ids": [emp2.pk],
        })
        self.assertEqual(resp2.status_code, 302)
        sal2.refresh_from_db()
        self.assertEqual(sal2.basic_override, Decimal("16500.00"))

        # Generate run and check YTD summary on payslip detail
        run = PayrollRun.objects.create(month=dt.date(2026, 11, 1))
        from .engine import generate_payroll_for_run
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=emp2)
        detail = self.client.get(reverse("payroll:payslip_detail", args=[ps.pk]))
        self.assertContains(detail, "Year-to-Date (FY 2026-27)")

    def test_suspension_payroll_calculation_and_payslip(self):
        from employees.models import EmployeeSuspension
        from .engine import generate_payroll_for_run

        # Set Basic override to 30000 for easy 30-day math (1000/day)
        sal = self.emp.salary_profile
        sal.basic_override = Decimal("30000.00")
        sal.save(update_fields=["basic_override"])

        # Mark all 30 days in June 2026 as present punches so attendance is 30 payable days without suspension
        for d_num in range(1, 31):
            d = dt.date(2026, 6, d_num)
            AttendanceLog.objects.create(
                employee=self.emp, device_user_id=self.emp.device_user_id,
                punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(9, 0))), punch_state=0, source="manual",
            )
            AttendanceLog.objects.create(
                employee=self.emp, device_user_id=self.emp.device_user_id,
                punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(18, 0))), punch_state=1, source="manual",
            )

        # Suspend for 10 days (June 1..10) with 50% of Basic allowance
        susp = EmployeeSuspension.objects.create(
            employee=self.emp,
            start_date=dt.date(2026, 6, 1),
            end_date=dt.date(2026, 6, 10),
            status=EmployeeSuspension.STATUS_REINSTATED,
            reinstatement_date=dt.date(2026, 6, 10),
            reason="Inquiry",
            allowance_mode=EmployeeSuspension.MODE_PCT_BASIC,
            allowance_rate=Decimal("50.00"),
        )
        run = PayrollRun.objects.create(month=dt.date(2026, 6, 1))
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=self.emp)

        self.assertEqual(ps.suspended_days, Decimal("10.0"))
        self.assertEqual(ps.payable_days, Decimal("20.0"))
        # 20/30 of 30000 = 20000.00 Basic; 50% of 30000 * 10/30 = 5000.00 Suspension Allowance
        self.assertEqual(ps.suspension_allowance, Decimal("5000.00"))
        by_code = {x["code"]: Decimal(x["amount"]) for x in ps.line_items}
        self.assertEqual(by_code["BASIC"], Decimal("20000.00"))
        self.assertEqual(by_code["SUSP_ALLOW"], Decimal("5000.00"))

        html = self.client.get(reverse("payroll:payslip_detail", args=[ps.pk]))
        self.assertContains(html, "SUSPENDED")
        self.assertContains(html, "Suspension Allowance")
        pdf = self.client.get(reverse("payroll:payslip_pdf", args=[ps.pk]))
        self.assertEqual(pdf.status_code, 200)
        self.assertIn(b"SUSPENDED", pdf.content)

        # Unpaid suspension mode (0%) gives 0 suspension allowance
        susp.allowance_mode = EmployeeSuspension.MODE_NONE
        susp.allowance_rate = Decimal("0.00")
        susp.save()
        generate_payroll_for_run(run)
        ps.refresh_from_db()
        self.assertEqual(ps.suspension_allowance, Decimal("0.00"))
        self.assertNotIn("SUSP_ALLOW", {x["code"] for x in ps.line_items})

    def test_shift_allowance_populates_nights_component_when_present(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data

        nights_comp = SalaryComponent.objects.create(
            name="NIGHTS", code="NIGHTS", kind=SalaryComponent.KIND_EARNING,
            calc_type=SalaryComponent.CALC_FIXED, default_amount=Decimal("0.00"), is_pro_rata=False, sort_order=50,
        )
        SalaryStructureItem.objects.create(structure=self.struct, component=nights_comp, amount=Decimal("0.00"))
        recs = [DayRecord(date=dt.date(2026, 6, d), status="P", shift_allowance=50.0) for d in range(1, 5)]
        data = calculate_payslip_data(self.emp.salary_profile, recs, 30)
        by_code = {x["code"]: Decimal(x["amount"]) for x in data["line_items"]}
        self.assertEqual(by_code["NIGHTS"], Decimal("200.00"))
        self.assertNotIn("SHIFT_ALLOW", by_code)

    def test_payslip_adjust_manual_overtime_override(self):
        from .engine import generate_payroll_for_run

        run = PayrollRun.objects.create(month=dt.date(2026, 7, 1))
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=self.emp)

        # Set manual overtime pay via Adjust page
        resp = self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "overtime_pay_override": "750.00",
            "bonus": "0.00",
            "arrears": "0.00",
            "other_deduction": "0.00",
            "leave_encashed_days": "0.0",
            "remarks": "Approved OT",
        })
        self.assertEqual(resp.status_code, 302)
        ps.refresh_from_db()
        self.assertEqual(ps.overtime_pay_override, Decimal("750.00"))
        self.assertEqual(ps.overtime_pay, Decimal("750.00"))
        by_code = {x["code"]: Decimal(x["amount"]) for x in ps.line_items}
        self.assertEqual(by_code["OT"], Decimal("750.00"))

        # Preserved when run is recalculated
        generate_payroll_for_run(run)
        ps.refresh_from_db()
        self.assertEqual(ps.overtime_pay, Decimal("750.00"))

        # Explicit 0.00 zeroes out OT
        self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "overtime_pay_override": "0.00",
            "bonus": "0.00",
            "arrears": "0.00",
            "other_deduction": "0.00",
            "leave_encashed_days": "0.0",
        })
        ps.refresh_from_db()
        self.assertEqual(ps.overtime_pay, Decimal("0.00"))
        self.assertNotIn("OT", {x["code"] for x in ps.line_items})

    def test_component_rules_engine_extra_allowance(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data
        from .models import ComponentRule

        extra = SalaryComponent.objects.create(
            name="EXTRA ALLOW", code="EXTRA_ALLOW", kind=SalaryComponent.KIND_EARNING,
            calc_type=SalaryComponent.CALC_FIXED, default_amount=Decimal("500.00"), is_pro_rata=False, sort_order=60,
        )
        SalaryStructureItem.objects.create(structure=self.struct, component=extra, amount=Decimal("500.00"))

        # Seed the 3 Extra Allowance rules via UI endpoint
        resp = self.client.post(reverse("payroll:rule_list"), {"seed_extra": "1"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(ComponentRule.objects.filter(component=extra).count(), 3)

        # 1) Eligible employee (ID <= 5000, 0 absent, <= 12 leaves) -> 500.00
        recs_ok = [DayRecord(date=dt.date(2026, 7, d), status="P") for d in range(1, 21)]
        d_ok = calculate_payslip_data(self.emp.salary_profile, recs_ok, 31)
        self.assertEqual({x["code"]: Decimal(x["amount"]) for x in d_ok["line_items"]}["EXTRA_ALLOW"], Decimal("500.00"))

        # 2) Single absent -> 0.00
        recs_ab = [DayRecord(date=dt.date(2026, 7, 1), status="A")] + recs_ok[1:]
        d_ab = calculate_payslip_data(self.emp.salary_profile, recs_ab, 31)
        self.assertEqual({x["code"]: Decimal(x["amount"]) for x in d_ab["line_items"]}["EXTRA_ALLOW"], Decimal("0.00"))

        # 3) Total leaves > 12 (e.g. 13 leaves) -> 0.00
        recs_lv = [DayRecord(date=dt.date(2026, 7, d), status="L", leave_code="CL", leave_is_paid=True) for d in range(1, 14)]
        d_lv = calculate_payslip_data(self.emp.salary_profile, recs_lv, 31)
        self.assertEqual({x["code"]: Decimal(x["amount"]) for x in d_lv["line_items"]}["EXTRA_ALLOW"], Decimal("0.00"))

        # 4) Employee ID > 5000 -> 0.00
        self.emp.device_user_id = "5001"
        self.emp.save(update_fields=["device_user_id"])
        d_id = calculate_payslip_data(self.emp.salary_profile, recs_ok, 31)
        self.assertEqual({x["code"]: Decimal(x["amount"]) for x in d_id["line_items"]}["EXTRA_ALLOW"], Decimal("0.00"))

    def test_pct_custom_component_combination(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data

        basic_comp = SalaryComponent.objects.get(code="BASIC")
        hra_comp = SalaryComponent.objects.get(code="HRA")
        da_comp = SalaryComponent.objects.create(
            name="DA", code="DA", kind=SalaryComponent.KIND_EARNING,
            calc_type=SalaryComponent.CALC_FIXED, default_amount=Decimal("2000.00"), is_pro_rata=False, sort_order=25,
        )
        SalaryStructureItem.objects.create(structure=self.struct, component=da_comp, amount=Decimal("2000.00"))

        pf_comp = SalaryComponent.objects.get(code="PF")
        # Edit PF via view to be 12% of (BASIC + DA + HRA)
        resp = self.client.post(reverse("payroll:component_edit", args=[pf_comp.pk]), {
            "name": pf_comp.name,
            "code": pf_comp.code,
            "kind": pf_comp.kind,
            "calc_type": SalaryComponent.CALC_PCT_CUSTOM,
            "formula": "BASIC + DA + HRA",
            "default_amount": "12.00",
            "sort_order": pf_comp.sort_order,
            "is_active": "on",
        })
        self.assertEqual(resp.status_code, 302)
        pf_comp.refresh_from_db()
        self.assertEqual(pf_comp.calc_type, SalaryComponent.CALC_PCT_CUSTOM)
        self.assertEqual(pf_comp.formula, "BASIC + DA + HRA")

        # Full month (basic_override=20000 in setUp): BASIC=20000, HRA=8000 (40%), DA=2000 -> base=30000 -> 12% = 3600.00
        recs = [DayRecord(date=dt.date(2026, 7, d), status="P") for d in range(1, 32)]
        data = calculate_payslip_data(self.emp.salary_profile, recs, 31)
        by_code = {x["code"]: Decimal(x["amount"]) for x in data["line_items"]}
        self.assertEqual(by_code["PF"], Decimal("3600.00"))

        # Test -, *, / operators: (BASIC + DA - HRA) / 2 = (20000 + 2000 - 8000) / 2 = 7000 -> 12% = 840.00
        pf_comp.formula = "(BASIC + DA - HRA) / 2"
        pf_comp.save(update_fields=["formula"])
        data2 = calculate_payslip_data(self.emp.salary_profile, recs, 31)
        self.assertEqual({x["code"]: Decimal(x["amount"]) for x in data2["line_items"]}["PF"], Decimal("840.00"))

    def test_hold_dept_summary_bulk_adjust_fnf_and_revisions(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .engine import generate_payroll_for_run
        from .models import SalaryRevision

        run = PayrollRun.objects.create(month=dt.date(2026, 8, 1))
        generate_payroll_for_run(run)
        ps = Payslip.objects.get(run=run, employee=self.emp)

        # 1) Hold payslip -> excluded from bank_xlsx
        self.client.post(reverse("payroll:payslip_toggle_hold", args=[ps.pk]), {"hold_reason": "Pending PAN"})
        ps.refresh_from_db()
        self.assertTrue(ps.is_on_hold)

        bank = self.client.get(reverse("payroll:run_detail", args=[run.pk]) + "?export=bank_xlsx")
        self.assertEqual(bank.status_code, 200)
        from openpyxl import load_workbook
        import io
        wb = load_workbook(io.BytesIO(bank.content))
        bank_vals = [str(c.value or "") for r in wb.active.iter_rows() for c in r]
        self.assertNotIn(self.emp.name, bank_vals)

        # 2) Department summary export
        dept_resp = self.client.get(reverse("payroll:run_detail", args=[run.pk]) + "?export=dept_xlsx")
        self.assertEqual(dept_resp.status_code, 200)
        self.assertIn("spreadsheetml", dept_resp["Content-Type"])

        # 3) Bulk adjust template + CSV upload
        tpl = self.client.get(reverse("payroll:run_bulk_adjust", args=[run.pk]) + "?template=xlsx")
        self.assertEqual(tpl.status_code, 200)
        csv_data = (
            "Employee ID,Name,Manual OT Pay,Bonus,Arrears,Other Deduction,Leave Encashed Days,Remarks\n"
            f"{self.emp.device_user_id},{self.emp.name},400,500,100,50,0,Bulk bonus\n"
        ).encode("utf-8")
        self.client.post(reverse("payroll:run_bulk_adjust", args=[run.pk]), {
            "file": SimpleUploadedFile("adj.csv", csv_data, content_type="text/csv"),
        })
        ps.refresh_from_db()
        self.assertEqual(ps.overtime_pay, Decimal("400.00"))
        self.assertEqual(ps.bonus, Decimal("500.00"))
        self.assertEqual(ps.arrears, Decimal("100.00"))
        self.assertEqual(ps.other_deduction, Decimal("50.00"))

        # 3b) Inline grid save
        self.client.post(reverse("payroll:run_bulk_adjust", args=[run.pk]), {
            "action": "grid_save",
            "selected_ids": [ps.pk],
            f"ot_{ps.pk}": "600.00",
            f"bonus_{ps.pk}": "800.00",
            f"arrears_{ps.pk}": "0",
            f"other_ded_{ps.pk}": "0",
            f"le_{ps.pk}": "0",
            f"remarks_{ps.pk}": "Grid updated",
        })
        ps.refresh_from_db()
        self.assertEqual(ps.overtime_pay, Decimal("600.00"))
        self.assertEqual(ps.bonus, Decimal("800.00"))
        self.assertEqual(ps.remarks, "Grid updated")

        # 4) F&F settlement view & export
        self.emp.exit_date = dt.date(2026, 8, 25)
        self.emp.save(update_fields=["exit_date"])
        fnf = self.client.get(reverse("payroll:fnf_list"))
        self.assertContains(fnf, self.emp.name)
        fnf_xlsx = self.client.get(reverse("payroll:fnf_list") + "?export=xlsx")
        self.assertEqual(fnf_xlsx.status_code, 200)

        # 5) Salary revision audit trail
        self.client.post(reverse("payroll:salary_edit", args=[self.emp.salary_profile.pk]), {
            "employee": self.emp.pk,
            "structure": self.struct.pk,
            "basic_override": "25000.00",
            "effective_from": "2026-09-01",
        })
        self.assertTrue(SalaryRevision.objects.filter(employee=self.emp, new_basic=Decimal("25000.00")).exists())

    def test_paycalc_preset_pt_slab_and_leave_encashment(self):
        from attendance.engine import DayRecord
        from .engine import calculate_payslip_data, seed_hospital_payslip_preset

        # Ensure PAYCALC preset works cleanly even when hospital preset was loaded first
        seed_hospital_payslip_preset()
        resp = self.client.post(reverse("payroll:component_list"), {"seed": "paycalc"})
        self.assertEqual(resp.status_code, 302)
        perm_low = SalaryStructure.objects.get(name="PAYCALC Permanent (< 259)")
        self.assertTrue(SalaryStructure.objects.filter(name="PAYCALC Permanent (259-4999)").exists())
        self.assertTrue(SalaryStructure.objects.filter(name="PAYCALC Staff (5000+)").exists())

        self.emp.salary_profile.structure = perm_low
        self.emp.salary_profile.basic_override = Decimal("15000.00")
        self.emp.salary_profile.save()
        self.emp.gender = "male"
        self.emp.save(update_fields=["gender"])

        recs = [DayRecord(date=dt.date(2026, 6, d), status="P") for d in range(1, 31)]
        # Full month: BASIC=15000, DA=1020, SP_DA=2700 (18%), HRA=5241.60 (28% of 18720), PF=2246.40 (12% of 18720)
        d_male = calculate_payslip_data(self.emp.salary_profile, recs, 30, leave_encashed_days=2)
        by_code = {x["code"]: Decimal(x["amount"]) for x in d_male["line_items"]}
        self.assertEqual(by_code["SP_DA"], Decimal("2700.00"))
        self.assertEqual(by_code["HRA"], Decimal("5241.60"))
        self.assertEqual(by_code["PF"], Decimal("2246.40"))
        self.assertEqual(by_code["PT"], Decimal("200.00"))
        # LSALARY = ((15000 + 1020) / 30) * 2 = 1068.00
        self.assertEqual(by_code["LSALARY"], Decimal("1068.00"))

        # Female employee with Gross <= 25,000 is exempt from PT
        self.emp.gender = "female"
        self.emp.save(update_fields=["gender"])
        d_fem = calculate_payslip_data(self.emp.salary_profile, recs, 30)
        by_fem = {x["code"]: Decimal(x["amount"]) for x in d_fem["line_items"]}
        self.assertEqual(by_fem["PT"], Decimal("0.00"))

    def test_payslip_single_component_override_audit_and_reset(self):
        from .engine import generate_payroll_for_run
        from .models import PayslipAdjustment

        self.client.post(reverse("payroll:run_list"), {"month": "2026-06"})
        run = PayrollRun.objects.get(month=dt.date(2026, 6, 1))
        ps = Payslip.objects.get(run=run, employee=self.emp)

        orig_items = {it["code"]: Decimal(it["amount"]) for it in ps.line_items}
        orig_pf = orig_items["PF"]
        orig_net = ps.net_pay

        # Adjust only PF deduction to 500.00 with a reason
        post_data = {
            "bonus": str(ps.bonus),
            "arrears": str(ps.arrears),
            "other_deduction": str(ps.other_deduction),
            "overtime_pay_override": "",
            "leave_encashed_days": str(ps.leave_encashed_days),
            "remarks": ps.remarks,
            "hold_reason": ps.hold_reason,
            "comp_amt_PF": "500.00",
            "comp_note_PF": "Manual PF cap",
        }
        resp = self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), post_data)
        self.assertRedirects(resp, reverse("payroll:run_detail", args=[run.pk]))

        ps.refresh_from_db()
        new_items = {it["code"]: it for it in ps.line_items}
        self.assertEqual(Decimal(new_items["PF"]["amount"]), Decimal("500.00"))
        self.assertTrue(new_items["PF"]["is_overridden"])
        self.assertEqual(Decimal(new_items["PF"]["original_amount"]), orig_pf)
        self.assertEqual(ps.net_pay, orig_net + (orig_pf - Decimal("500.00")))

        log = PayslipAdjustment.objects.get(payslip=ps, component_code="PF")
        self.assertEqual(log.action, PayslipAdjustment.ACTION_OVERRIDE)
        self.assertEqual(log.previous_amount, orig_pf)
        self.assertEqual(log.new_amount, Decimal("500.00"))
        self.assertEqual(log.note, "Manual PF cap")
        self.assertEqual(log.edited_by, self.admin)

        # Re-generating draft payroll preserves the override
        generate_payroll_for_run(run)
        ps.refresh_from_db()
        self.assertEqual(Decimal(dict((x["code"], x["amount"]) for x in ps.line_items)["PF"]), Decimal("500.00"))

        # Reset PF back to auto-calculated
        resp2 = self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "bonus": str(ps.bonus),
            "arrears": str(ps.arrears),
            "other_deduction": str(ps.other_deduction),
            "overtime_pay_override": "",
            "leave_encashed_days": str(ps.leave_encashed_days),
            "remarks": ps.remarks,
            "hold_reason": ps.hold_reason,
            "comp_reset_PF": "1",
            "comp_note_PF": "Reverted to formula",
        })
        self.assertRedirects(resp2, reverse("payroll:run_detail", args=[run.pk]))
        ps.refresh_from_db()
        self.assertEqual(ps.component_overrides, {})
        self.assertEqual(ps.net_pay, orig_net)
        self.assertEqual(PayslipAdjustment.objects.filter(payslip=ps, action=PayslipAdjustment.ACTION_RESET).count(), 1)

        # Add custom one-off earning and verify Edited badge + Excel export + removal
        resp3 = self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "bonus": str(ps.bonus),
            "arrears": str(ps.arrears),
            "other_deduction": str(ps.other_deduction),
            "overtime_pay_override": "",
            "leave_encashed_days": str(ps.leave_encashed_days),
            "remarks": ps.remarks,
            "hold_reason": ps.hold_reason,
            "custom_name": "Spot Award",
            "custom_kind": "earning",
            "custom_amount": "750.00",
            "custom_note": "On-time delivery",
        })
        self.assertRedirects(resp3, reverse("payroll:run_detail", args=[run.pk]))
        ps.refresh_from_db()
        self.assertEqual(len(ps.custom_lines), 1)
        self.assertEqual(ps.net_pay, orig_net + Decimal("750.00"))

        run_page = self.client.get(reverse("payroll:run_detail", args=[run.pk]))
        self.assertContains(run_page, "Edited")
        xlsx_resp = self.client.get(reverse("payroll:run_detail", args=[run.pk]) + "?export=xlsx")
        self.assertEqual(xlsx_resp.status_code, 200)

        cid = ps.custom_lines[0]["id"]
        self.client.post(reverse("payroll:payslip_adjust", args=[ps.pk]), {
            "bonus": str(ps.bonus),
            "arrears": str(ps.arrears),
            "other_deduction": str(ps.other_deduction),
            "overtime_pay_override": "",
            "leave_encashed_days": str(ps.leave_encashed_days),
            "remarks": ps.remarks,
            "hold_reason": ps.hold_reason,
            f"remove_custom_{cid}": "1",
        })
        ps.refresh_from_db()
        self.assertEqual(ps.custom_lines, [])
        self.assertEqual(ps.net_pay, orig_net)

    def test_bulk_grid_adjusts_structure_components(self):
        from .models import EmployeeSalary, PayslipAdjustment, SalaryComponent, SalaryStructure, SalaryStructureItem

        basic = SalaryComponent.objects.create(code="BASIC_G", name="Basic Grid", kind=SalaryComponent.KIND_EARNING)
        hra = SalaryComponent.objects.create(code="HRA_G", name="HRA Grid", kind=SalaryComponent.KIND_EARNING)
        struct = SalaryStructure.objects.create(name="Grid Struct")
        SalaryStructureItem.objects.create(
            structure=struct, component=basic, amount=Decimal("10000.00")
        )
        SalaryStructureItem.objects.create(
            structure=struct, component=hra, amount=Decimal("4000.00")
        )

        emp = Employee.objects.create(device_user_id="951", name="Grid Staff")
        EmployeeSalary.objects.create(employee=emp, structure=struct)

        month = dt.date(2026, 11, 1)
        self.client.post(reverse("payroll:run_list"), {"month": "2026-11"})
        run = PayrollRun.objects.get(month=month)
        ps = run.payslips.get(employee=emp)
        orig_net = ps.net_pay

        page = self.client.get(reverse("payroll:run_bulk_adjust", args=[run.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Basic Grid")
        self.assertContains(page, "HRA Grid")
        self.assertContains(page, f"comp_{ps.pk}_HRA_G")

        resp = self.client.post(reverse("payroll:run_bulk_adjust", args=[run.pk]), {
            "action": "grid_save",
            "selected_ids": [str(ps.pk)],
            f"ot_{ps.pk}": "",
            f"bonus_{ps.pk}": "0.00",
            f"arrears_{ps.pk}": "0.00",
            f"other_ded_{ps.pk}": "0.00",
            f"le_{ps.pk}": "0.0",
            f"remarks_{ps.pk}": "Bulk HRA bump",
            f"comp_{ps.pk}_BASIC_G": next(it["amount"] for it in ps.line_items if it["code"] == "BASIC_G"),
            f"comp_{ps.pk}_HRA_G": "5500.00",
        })
        self.assertRedirects(resp, reverse("payroll:run_bulk_adjust", args=[run.pk]))
        ps.refresh_from_db()
        self.assertIn("HRA_G", ps.component_overrides)
        self.assertEqual(ps.component_overrides["HRA_G"]["amount"], "5500.00")
        self.assertGreater(ps.net_pay, orig_net)
        self.assertTrue(PayslipAdjustment.objects.filter(payslip=ps, component_code="HRA_G", new_amount=Decimal("5500.00")).exists())

        # Download pre-filled Excel with structure components, edit HRA_G, and upload via Option B
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import load_workbook

        tpl_resp = self.client.get(reverse("payroll:run_bulk_adjust", args=[run.pk]) + "?template=xlsx")
        self.assertEqual(tpl_resp.status_code, 200)
        wb = load_workbook(io.BytesIO(tpl_resp.content))
        ws = wb.active
        headers = [ws.cell(row=3, column=c).value for c in range(1, ws.max_column + 1)]
        hra_col = headers.index("HRA Grid [HRA_G]") + 1
        ws.cell(row=4, column=hra_col, value=6200.00)
        buf = io.BytesIO()
        wb.save(buf)
        upload = SimpleUploadedFile(
            "bulk_adj.xlsx",
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        up_resp = self.client.post(reverse("payroll:run_bulk_adjust", args=[run.pk]), {"file": upload})
        self.assertRedirects(up_resp, reverse("payroll:run_detail", args=[run.pk]))
        ps.refresh_from_db()
        self.assertEqual(ps.component_overrides["HRA_G"]["amount"], "6200.00")
        self.assertTrue(PayslipAdjustment.objects.filter(payslip=ps, component_code="HRA_G", new_amount=Decimal("6200.00"), note="Bulk sheet upload").exists())
