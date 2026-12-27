"""Seed realistic mock data for ALL HRMS & Payroll modules (manual only, never auto-run).

Usage:
    .venv/bin/python manage.py demo_hrms

Safe to run multiple times (uses get_or_create). Works alongside `demo_data` employees.
"""
import datetime as dt
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from attendance.models import AttendanceLog, Shift

from employees.models import (
    Announcement, BackgroundCheck, Candidate, CompanyAsset, Department, Designation,
    Employee, HelpdeskTicket, InsuranceClaim, InsuranceEnrollment, InsurancePolicy,
    IssuedLetter, JobOpening, LetterTemplate, LicenceVehicle, Location, Meeting,
    PerformanceGoal, PerformanceReview,
)
from payroll.engine import generate_payroll_for_run
from payroll.models import (
    EmployeeLoan, EmployeeSalary, ExpenseClaim, PayrollRun, SalaryComponent,
    SalaryStructure, SalaryStructureItem,
)


class Command(BaseCommand):
    help = "Populate mock HRMS & Payroll data (manual only, safe to re-run)."

    @transaction.atomic
    def handle(self, *args, **options):
        today = timezone.localdate()
        this_month = today.replace(day=1)

        # 1. Locations / Branches
        main_loc, _ = Location.objects.get_or_create(
            code="MAIN", defaults={"name": "Main Office", "address": "12 MG Road, Pune", "geofence_radius_m": 150}
        )
        north_loc, _ = Location.objects.get_or_create(
            code="NORTH", defaults={"name": "North Clinic", "address": "45 Station Road, Thane", "geofence_radius_m": 120}
        )
        east_loc, _ = Location.objects.get_or_create(
            code="EAST", defaults={"name": "East Warehouse", "address": "Plot 8, MIDC Nashik", "geofence_radius_m": 200}
        )
        locs = [main_loc, north_loc, east_loc]

        # Ensure we have employees
        emps = list(Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("id"))
        if not emps:
            dept, _ = Department.objects.get_or_create(name="General")
            desig, _ = Designation.objects.get_or_create(name="Staff")
            for i, nm in enumerate(["Aarav Sharma", "Priya Nair", "Rohan Mehta", "Ananya Iyer", "Vikram Rao", "Sneha Kulkarni"], 1):
                emps.append(Employee.objects.create(
                    device_user_id=f"90{i}", name=nm, department=dept, designation=desig, location=locs[i % 3],
                ))

        # Enrich employees with realistic fictional profiles
        for i, e in enumerate(emps):
            changed = []
            if not e.location_id:
                e.location = locs[i % len(locs)]
                changed.append("location")
            if not e.email:
                slug = e.name.lower().replace(" ", ".").replace("..", ".")
                e.email = f"{slug}@example.com"
                changed.append("email")
            if not e.phone:
                e.phone = f"98765001{i:02d}"
                changed.append("phone")
            if not e.birthday:
                e.birthday = (today + dt.timedelta(days=(i * 4) % 28)).replace(year=1992 + (i % 8))
                changed.append("birthday")
            if not e.join_date:
                e.join_date = today - dt.timedelta(days=365 * (1 + (i % 4)) - ((i * 5) % 20))
                changed.append("join_date")
            if i < 2 and not e.probation_end_date:
                e.probation_end_date = today + dt.timedelta(days=12 + i * 18)
                changed.append("probation_end_date")
            if not e.bank_name:
                e.bank_name = "Sample Bank"
                e.bank_account_number = f"XXXX0000{1000 + i}"
                e.bank_ifsc = "SAMP0000123"
                e.tax_id = f"DEMO{1000 + i}X"
                e.uan_number = f"10000000{1000 + i}"
                changed += ["bank_name", "bank_account_number", "bank_ifsc", "tax_id", "uan_number"]
            if changed:
                e.save(update_fields=changed)

        # 2. Payroll components, structures, salaries, loans, expenses, draft run
        night_shift, _ = Shift.objects.get_or_create(
            name="Night Shift",
            defaults={
                "start_time": dt.time(22, 0),
                "end_time": dt.time(6, 0),
                "shift_allowance": Decimal("50.00"),
                "weekly_offs": "6",
            },
        )
        if not night_shift.shift_allowance:
            night_shift.shift_allowance = Decimal("50.00")
            night_shift.save(update_fields=["shift_allowance"])

        comp_defs = [
            ("BASIC", "Basic Salary", "earning", "fixed", Decimal("18000"), True, 1),
            ("HRA", "House Rent Allowance", "earning", "pct_basic", Decimal("40"), True, 2),
            ("DA", "Dearness Allowance", "earning", "pct_basic", Decimal("10"), True, 3),
            ("CONV", "Conveyance Allowance", "earning", "fixed", Decimal("1600"), True, 4),
            ("NIGHTS", "NIGHTS", "earning", "fixed", Decimal("0"), False, 5),
            ("PF", "Provident Fund", "deduction", "pct_basic", Decimal("12"), False, 1),
            ("PT", "Professional Tax", "deduction", "fixed", Decimal("200"), False, 2),
        ]
        comps = {}
        for code, name, kind, calc, amt, pro_rata, order in comp_defs:
            comps[code], _ = SalaryComponent.objects.get_or_create(
                code=code,
                defaults={
                    "name": name, "kind": kind, "calc_type": calc,
                    "default_amount": amt, "is_pro_rata": pro_rata, "sort_order": order,
                },
            )

        staff_struct, _ = SalaryStructure.objects.get_or_create(
            name="Staff Standard",
            defaults={"description": "Default structure for office & floor staff", "overtime_hourly_rate": Decimal("120"), "late_penalty_after": 3},
        )
        sup_struct, _ = SalaryStructure.objects.get_or_create(
            name="Supervisory Grade",
            defaults={"description": "Supervisors & managers", "overtime_hourly_rate": Decimal("200"), "late_penalty_after": 4},
        )
        for struct, basic_amt in ((staff_struct, Decimal("18000")), (sup_struct, Decimal("28000"))):
            SalaryStructureItem.objects.get_or_create(structure=struct, component=comps["BASIC"], defaults={"amount": basic_amt})
            for code in ("HRA", "DA", "CONV", "NIGHTS", "PF", "PT"):
                SalaryStructureItem.objects.get_or_create(structure=struct, component=comps[code], defaults={"amount": comps[code].default_amount})

        if len(emps) >= 3:
            night_emp = emps[2]
            if night_emp.shift_id != night_shift.pk:
                night_emp.shift = night_shift
                night_emp.save(update_fields=["shift"])
            if not AttendanceLog.objects.filter(employee=night_emp, punch_time__date__gte=this_month).exists():
                for offset in range(min(4, max(1, today.day - 1))):
                    d = this_month + dt.timedelta(days=offset)
                    AttendanceLog.objects.create(
                        employee=night_emp, device_user_id=night_emp.device_user_id,
                        punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(22, 0))), punch_state=0, source="manual",
                    )
                    AttendanceLog.objects.create(
                        employee=night_emp, device_user_id=night_emp.device_user_id,
                        punch_time=timezone.make_aware(dt.datetime.combine(d + dt.timedelta(days=1), dt.time(6, 0))), punch_state=1, source="manual",
                    )

        for i, e in enumerate(emps):
            st = sup_struct if i % 4 == 0 else staff_struct
            override = Decimal("22000") if i == 1 else (Decimal("32000") if i == 0 else None)
            EmployeeSalary.objects.get_or_create(
                employee=e, defaults={"structure": st, "basic_override": override, "effective_from": this_month - dt.timedelta(days=90)}
            )

        if len(emps) >= 3:
            EmployeeLoan.objects.get_or_create(
                employee=emps[0], title="Festival Advance",
                defaults={"total_amount": Decimal("10000"), "monthly_emi": Decimal("2000"), "remaining_amount": Decimal("6000"), "start_month": this_month, "status": EmployeeLoan.STATUS_ACTIVE},
            )
            EmployeeLoan.objects.get_or_create(
                employee=emps[1], title="Medical Loan",
                defaults={"total_amount": Decimal("15000"), "monthly_emi": Decimal("2500"), "remaining_amount": Decimal("12500"), "start_month": this_month, "status": EmployeeLoan.STATUS_ACTIVE},
            )
            EmployeeLoan.objects.get_or_create(
                employee=emps[2], title="Emergency Advance",
                defaults={"total_amount": Decimal("4000"), "monthly_emi": Decimal("2000"), "remaining_amount": Decimal("0"), "start_month": this_month - dt.timedelta(days=90), "status": EmployeeLoan.STATUS_CLOSED},
            )

            ExpenseClaim.objects.get_or_create(
                employee=emps[0], title="Client visit cab fare",
                defaults={"category": "travel", "amount": Decimal("850"), "expense_date": today - dt.timedelta(days=3), "status": ExpenseClaim.STATUS_APPROVED},
            )
            ExpenseClaim.objects.get_or_create(
                employee=emps[1], title="Team lunch meeting",
                defaults={"category": "meals", "amount": Decimal("1450"), "expense_date": today - dt.timedelta(days=2), "status": ExpenseClaim.STATUS_PENDING},
            )
            ExpenseClaim.objects.get_or_create(
                employee=emps[2], title="Printer toner & stationery",
                defaults={"category": "supplies", "amount": Decimal("620"), "expense_date": today - dt.timedelta(days=1), "status": ExpenseClaim.STATUS_APPROVED},
            )

        run, _ = PayrollRun.objects.get_or_create(month=this_month, defaults={"status": PayrollRun.STATUS_DRAFT})
        if run.status == PayrollRun.STATUS_DRAFT:
            generate_payroll_for_run(run)

        # 3. Letter Templates & Issued Letters
        offer_tpl, _ = LetterTemplate.objects.get_or_create(
            name="Offer Letter",
            defaults={
                "category": "offer", "subject": "Offer of Employment - {{ employee.name }}",
                "body": "Dear {{ employee.name }},\n\nWe are pleased to offer you the position of {{ employee.designation }} at {{ company_name }}.\n\nSincerely,\nHR Team",
            },
        )
        LetterTemplate.objects.get_or_create(
            name="Experience & Relieving Letter",
            defaults={
                "category": "experience", "subject": "Experience & Relieving Certificate",
                "body": "This certifies that {{ employee.name }} worked with {{ company_name }} as {{ employee.designation }}. We wish them success.",
            },
        )
        if emps:
            IssuedLetter.objects.get_or_create(
                employee=emps[0], title="Offer Letter",
                defaults={"template": offer_tpl, "subject": f"Offer of Employment - {emps[0].name}", "rendered_body": f"Dear {emps[0].name},\n\nWe are pleased to welcome you to our team.", "signatory_name": "HR Manager", "signatory_title": "Human Resources"},
            )

        # 4. Company Assets
        asset_defs = [
            ("LAP-101", "Dell Latitude 5430", "laptop", "SN-DL-101", emps[0] if len(emps) > 0 else None, CompanyAsset.STATUS_ASSIGNED),
            ("LAP-102", "MacBook Air M2", "laptop", "SN-MB-102", emps[1] if len(emps) > 1 else None, CompanyAsset.STATUS_ASSIGNED),
            ("ID-201", "RFID Access Badge", "id_card", "RF-201", emps[2] if len(emps) > 2 else None, CompanyAsset.STATUS_ASSIGNED),
            ("PHN-301", "Samsung Galaxy A54", "phone", "IMEI-301", None, CompanyAsset.STATUS_AVAILABLE),
            ("SIM-401", "Airtel Corporate SIM", "sim", "SIM-9901", None, CompanyAsset.STATUS_MAINT),
        ]
        for tag, name, cat, sn, emp, status in asset_defs:
            CompanyAsset.objects.get_or_create(
                asset_tag=tag,
                defaults={"name": name, "category": cat, "serial_number": sn, "assigned_to": emp, "assigned_date": today - dt.timedelta(days=30) if emp else None, "status": status},
            )

        # 5. Insurance Policies, Enrollments & Claims
        grp_pol, _ = InsurancePolicy.objects.get_or_create(
            policy_number="GRP-HLTH-2026",
            defaults={"provider": "Star Health", "policy_type": "health", "coverage_amount": Decimal("500000"), "premium_amount": Decimal("185000"), "start_date": today - dt.timedelta(days=200), "expiry_date": today + dt.timedelta(days=165), "status": InsurancePolicy.STATUS_ACTIVE},
        )
        InsurancePolicy.objects.get_or_create(
            policy_number="VEH-AMB-2026",
            defaults={"provider": "HDFC ERGO", "policy_type": "vehicle", "coverage_amount": Decimal("800000"), "premium_amount": Decimal("24000"), "start_date": today - dt.timedelta(days=345), "expiry_date": today + dt.timedelta(days=20), "status": InsurancePolicy.STATUS_ACTIVE},
        )
        for i, e in enumerate(emps[:4]):
            InsuranceEnrollment.objects.get_or_create(
                policy=grp_pol, employee=e,
                defaults={"member_id": f"MEM-{1001 + i}", "employee_premium_monthly": Decimal("450"), "dependents": "Spouse" if i % 2 == 0 else "Parents", "nominees": "Spouse (100%)" if i % 2 == 0 else "Mother (100%)"},
            )
        if len(emps) >= 2:
            InsuranceClaim.objects.get_or_create(
                policy=grp_pol, employee=emps[0], reason="OPD Dental Treatment",
                defaults={"claim_amount": Decimal("4500"), "approved_amount": Decimal("3800"), "status": InsuranceClaim.STATUS_APPROVED},
            )
            InsuranceClaim.objects.get_or_create(
                policy=grp_pol, employee=emps[1], reason="Diagnostic Blood Panel",
                defaults={"claim_amount": Decimal("2800"), "approved_amount": Decimal("0"), "status": InsuranceClaim.STATUS_SUBMITTED},
            )

        # 6. Licences & Vehicles
        LicenceVehicle.objects.get_or_create(
            identifier="MH-12-AB-4567",
            defaults={"record_type": LicenceVehicle.RECORD_VEHICLE, "title": "Company Van / Ambulance", "employee": emps[0] if emps else None, "issuing_authority": "RTO Pune", "expiry_date": today + dt.timedelta(days=18), "insurance_expiry": today + dt.timedelta(days=20), "status": LicenceVehicle.STATUS_ACTIVE},
        )
        LicenceVehicle.objects.get_or_create(
            identifier="DL-MH12-2026009",
            defaults={"record_type": LicenceVehicle.RECORD_LICENCE, "title": "Commercial Driving Licence", "employee": emps[2] if len(emps) > 2 else None, "issuing_authority": "RTO Pune", "expiry_date": today + dt.timedelta(days=240), "status": LicenceVehicle.STATUS_ACTIVE},
        )

        # 7. Background Checks
        if len(emps) >= 3:
            BackgroundCheck.objects.get_or_create(employee=emps[0], check_type="identity", defaults={"agency": "AuthBridge", "reference_no": "BGV-1001", "status": BackgroundCheck.STATUS_VERIFIED, "completed_date": today - dt.timedelta(days=10)})
            BackgroundCheck.objects.get_or_create(employee=emps[1], check_type="employment", defaults={"agency": "Internal HR", "reference_no": "BGV-1002", "status": BackgroundCheck.STATUS_PROGRESS})
            BackgroundCheck.objects.get_or_create(employee=emps[2], check_type="criminal", defaults={"agency": "VerifyNow", "reference_no": "BGV-1003", "status": BackgroundCheck.STATUS_PENDING})

        # 8. Recruitment
        dept_default = emps[0].department if emps and emps[0].department_id else None
        job1, _ = JobOpening.objects.get_or_create(title="Accounts Executive", defaults={"department": dept_default, "location": main_loc, "openings_count": 2, "status": JobOpening.STATUS_OPEN, "description": "Handle monthly payroll, GST, and vendor reconciliation."})
        job2, _ = JobOpening.objects.get_or_create(title="Field Supervisor", defaults={"department": dept_default, "location": north_loc, "openings_count": 1, "status": JobOpening.STATUS_OPEN, "description": "Oversee daily shift operations and safety compliance."})
        Candidate.objects.get_or_create(job=job1, name="Kavita Joshi", defaults={"email": "kavita.joshi@example.com", "phone": "9811122233", "source": "LinkedIn", "stage": Candidate.STAGE_INTERVIEW, "interview_date": today + dt.timedelta(days=2)})
        Candidate.objects.get_or_create(job=job1, name="Siddharth Kale", defaults={"email": "siddharth@example.com", "phone": "9822233344", "source": "Referral", "stage": Candidate.STAGE_OFFERED})
        Candidate.objects.get_or_create(job=job2, name="Manoj Tiwari", defaults={"email": "manoj.t@example.com", "phone": "9833344455", "source": "Walk-in", "stage": Candidate.STAGE_SCREENING})

        # 9. Performance
        if len(emps) >= 2:
            PerformanceGoal.objects.get_or_create(employee=emps[0], title="Close monthly payroll by 3rd of every month", defaults={"cycle": "2026 Q4", "due_date": today + dt.timedelta(days=25), "progress": 75, "status": PerformanceGoal.STATUS_IN_PROGRESS})
            PerformanceGoal.objects.get_or_create(employee=emps[1], title="Zero safety incidents on floor", defaults={"cycle": "2026 Q4", "due_date": today + dt.timedelta(days=25), "progress": 100, "status": PerformanceGoal.STATUS_COMPLETED})
            PerformanceReview.objects.get_or_create(employee=emps[0], cycle="Annual 2026", defaults={"reviewer": emps[1], "review_date": today, "rating": 4, "strengths": "Reliable and proactive", "improvements": "Delegate routine reporting", "status": PerformanceReview.STATUS_SUBMITTED})

        # 10. Meetings
        m1, created = Meeting.objects.get_or_create(
            title="Monthly Operations & Safety Briefing",
            defaults={"meeting_type": "team", "location": main_loc, "organizer": emps[0] if emps else None, "scheduled_at": timezone.now() + dt.timedelta(days=1, hours=2), "duration_minutes": 45, "room_or_link": "Conference Room A", "status": Meeting.STATUS_SCHEDULED},
        )
        if created and emps:
            m1.attendees.set(emps[:4])
        m2, created2 = Meeting.objects.get_or_create(
            title="Payroll Review & Closing",
            defaults={"meeting_type": "review", "location": main_loc, "organizer": emps[1] if len(emps) > 1 else None, "scheduled_at": timezone.now() - dt.timedelta(days=2), "duration_minutes": 30, "room_or_link": "Accounts Cabin", "minutes": "1. Verified OT rates.\n2. Pending 2 expense claims approved.\n3. Target lock date: 28th.", "status": Meeting.STATUS_COMPLETED},
        )
        if created2 and emps:
            m2.attendees.set(emps[:3])

        # 11. Engagement / Announcements
        Announcement.objects.get_or_create(
            title="Annual Health Checkup Camp",
            defaults={"category": "event", "location": None, "message": "Free health checkup for all staff this Saturday from 9 AM to 2 PM at Main Office.", "pinned": True, "is_active": True},
        )
        Announcement.objects.get_or_create(
            title="Updated Leave Carry-Forward Policy",
            defaults={"category": "policy", "location": main_loc, "message": "Up to 10 earned leaves can now be carried forward to 2027. Check My workspace for balances.", "pinned": False, "is_active": True},
        )

        # 12. HR & IT Helpdesk
        if len(emps) >= 3:
            HelpdeskTicket.objects.get_or_create(employee=emps[0], title="Need replacement ID lanyard", defaults={"category": "facilities", "priority": "low", "status": HelpdeskTicket.STATUS_OPEN})
            HelpdeskTicket.objects.get_or_create(employee=emps[1], title="Biometric finger re-scan requested", defaults={"category": "it", "priority": "medium", "status": HelpdeskTicket.STATUS_PROGRESS})
            HelpdeskTicket.objects.get_or_create(employee=emps[2], title="Clarification on PF deduction", defaults={"category": "payroll", "priority": "high", "status": HelpdeskTicket.STATUS_RESOLVED, "resolution_notes": "Shared breakdown over email."})

        self.stdout.write(self.style.SUCCESS(
            f"Demo HRMS & Payroll data ready! "
            f"(Locations: {Location.objects.count()}, Employees: {len(emps)}, Payroll runs: {PayrollRun.objects.count()}, "
            f"Assets: {CompanyAsset.objects.count()}, Insurance: {InsurancePolicy.objects.count()}, "
            f"Jobs: {JobOpening.objects.count()}, Meetings: {Meeting.objects.count()}, Tickets: {HelpdeskTicket.objects.count()})"
        ))
