import datetime as dt

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import SystemSetting
from employees.models import Employee

from .engine import compute_attendance
from .models import AttendanceLog, Holiday, LeaveRequest, LeaveType, RegularizationRequest, Shift


def punch(emp, d, hh, mm):
    return AttendanceLog.objects.create(
        employee=emp, device_user_id=emp.device_user_id, source="manual",
        punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(hh, mm))),
    )


class EngineTests(TestCase):
    def setUp(self):
        self.shift = Shift.objects.create(name="Day", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="6")
        s = SystemSetting.get()
        s.default_shift = self.shift
        s.save()
        self.emp = Employee.objects.create(device_user_id="1", name="Alice", join_date=dt.date(2026, 1, 1))
        self.mon = dt.date(2026, 9, 7)  # a Monday

    def day(self, d, today=None):
        return compute_attendance([self.emp], d, d, today=today or dt.date(2026, 12, 31))[self.emp.pk][d]

    def test_present_late_overtime(self):
        punch(self.emp, self.mon, 9, 40)
        punch(self.emp, self.mon, 12, 0)
        punch(self.emp, self.mon, 19, 30)
        r = self.day(self.mon)
        self.assertEqual(r.status, "P")
        self.assertTrue(r.is_late)
        self.assertEqual(r.late_minutes, 40)
        self.assertEqual(r.worked_minutes, 590)
        self.assertEqual(r.overtime_minutes, 50)

    def test_first_punch_present_last_punch_out(self):
        punch(self.emp, self.mon, 9, 5)
        punch(self.emp, self.mon, 13, 0)
        punch(self.emp, self.mon, 17, 30)
        r = self.day(self.mon)
        self.assertEqual((r.status, r.first_in.time(), r.last_out.time()), ("P", dt.time(9, 5), dt.time(17, 30)))
        self.assertFalse(r.out_missing)
        self.assertTrue(r.is_early)

    def test_single_punch_in_office_then_out_missing(self):
        punch(self.emp, self.mon, 9, 0)
        during = compute_attendance([self.emp], self.mon, self.mon, today=self.mon,
                                    now=dt.datetime.combine(self.mon, dt.time(12, 0)))[self.emp.pk][self.mon]
        self.assertEqual(during.status, "P")
        self.assertTrue(during.in_progress)
        self.assertFalse(during.out_missing)
        after = compute_attendance([self.emp], self.mon, self.mon, today=self.mon,
                                   now=dt.datetime.combine(self.mon, dt.time(18, 30)))[self.emp.pk][self.mon]
        self.assertEqual(after.status, "P")  # still present - first punch counts
        self.assertTrue(after.out_missing)
        self.assertEqual(after.expected_out, dt.datetime.combine(self.mon, dt.time(18)))
        self.assertIn("OUT missing", after.label)
        self.assertTrue(self.day(self.mon).out_missing)  # past day

    def test_half_day_short_hours_absent(self):
        punch(self.emp, self.mon, 9, 0)
        punch(self.emp, self.mon, 12, 0)
        self.assertEqual(self.day(self.mon).status, "HD")
        tue = self.mon + dt.timedelta(days=1)
        punch(self.emp, tue, 9, 0)
        punch(self.emp, tue, 15, 0)
        r = self.day(tue)
        self.assertEqual(r.status, "P")
        self.assertTrue(r.short_hours)
        self.assertEqual(self.day(self.mon + dt.timedelta(days=2)).status, "A")

    def test_weekly_off_holiday_leave(self):
        self.assertEqual(self.day(self.mon - dt.timedelta(days=1)).status, "WO")
        Holiday.objects.create(date=self.mon, name="Festival")
        self.assertEqual(self.day(self.mon).status, "H")
        tue = self.mon + dt.timedelta(days=1)
        lt = LeaveType.objects.create(name="Casual", code="CL", annual_quota=12)
        LeaveRequest.objects.create(employee=self.emp, leave_type=lt, start_date=tue, end_date=tue, status="approved")
        r = self.day(tue)
        self.assertEqual(r.status, "L")
        self.assertEqual(r.code, "CL")

    def test_night_shift_crosses_midnight(self):
        night = Shift.objects.create(name="Night", start_time=dt.time(22), end_time=dt.time(6), weekly_offs="")
        self.emp.shift = night
        self.emp.save()
        punch(self.emp, self.mon, 21, 55)
        punch(self.emp, self.mon + dt.timedelta(days=1), 6, 5)
        r = self.day(self.mon)
        self.assertEqual(r.status, "P")
        self.assertEqual(r.worked_minutes, 490)
        self.assertFalse(r.is_late)

    def test_before_join_date_not_counted(self):
        d = dt.date(2025, 12, 30)
        self.assertEqual(self.day(d).status, "")

    def test_duplicate_punch_debouncing(self):
        # Default duplicate_punch_minutes=3: double-tap at 09:00 and 09:02 is not an IN+OUT pair.
        punch(self.emp, self.mon, 9, 0)
        punch(self.emp, self.mon, 9, 2)
        r = self.day(self.mon)
        self.assertEqual(r.status, "P")
        self.assertEqual(len(r.punches), 1)
        self.assertEqual(r.first_in.time(), dt.time(9, 0))
        self.assertIsNone(r.last_out)
        self.assertEqual(r.worked_minutes, 0)
        self.assertTrue(r.out_missing)

        # Double-tap at OUT (18:00 and 18:01) collapses to 18:00.
        punch(self.emp, self.mon, 18, 0)
        punch(self.emp, self.mon, 18, 1)
        r = self.day(self.mon)
        self.assertEqual(len(r.punches), 2)
        self.assertEqual((r.first_in.time(), r.last_out.time()), (dt.time(9, 0), dt.time(18, 0)))
        self.assertEqual(r.worked_minutes, 540)

    def test_duplicate_punch_configurable_gap_and_off(self):
        s = SystemSetting.get()
        s.duplicate_punch_minutes = 5
        s.save()
        punch(self.emp, self.mon, 9, 0)
        punch(self.emp, self.mon, 9, 4)  # < 5 min: ignored
        r = self.day(self.mon)
        self.assertIsNone(r.last_out)
        self.assertTrue(r.out_missing)

        punch(self.emp, self.mon, 9, 5)  # 5 min after 09:00: kept as OUT
        r = self.day(self.mon)
        self.assertEqual(r.last_out.time(), dt.time(9, 5))
        self.assertEqual(r.worked_minutes, 5)

        # Setting 0 disables debouncing (beyond the 1-minute IN/OUT floor).
        s.duplicate_punch_minutes = 0
        s.save()
        r = self.day(self.mon)
        self.assertEqual([p.time() for p in r.punches], [dt.time(9, 0), dt.time(9, 4), dt.time(9, 5)])


class PageTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser("admin", "", "pass12345")
        self.client.force_login(self.admin)
        self.shift = Shift.objects.create(name="Day")
        self.emp = Employee.objects.create(device_user_id="5", name="Eve")
        punch(self.emp, timezone.localdate(), 9, 0)
        from devices.models import Device
        self.device = Device.objects.create(name="D1", ip_address="sim", driver="simulator")

    def test_admin_pages_render(self):
        urls = [
            reverse("dashboard"), reverse("settings"), reverse("activity_log"),
            reverse("employees:list"), reverse("employees:create"), reverse("employees:detail", args=[self.emp.pk]),
            reverse("employees:edit", args=[self.emp.pk]), reverse("employees:login", args=[self.emp.pk]),
            reverse("devices:list"), reverse("devices:create"), reverse("devices:detail", args=[self.device.pk]),
            reverse("devices:edit", args=[self.device.pk]), reverse("devices:sync_center"), reverse("devices:jobs"),
            reverse("attendance:logs"), reverse("attendance:manual_punch"), reverse("attendance:daily"),
            reverse("attendance:list"), reverse("attendance:list") + "?period=last_month&status=late",
            reverse("attendance:monthly"), reverse("attendance:exceptions"),
            reverse("attendance:employee_card", args=[self.emp.pk]), reverse("attendance:leaves"),
            reverse("attendance:leave_create"), reverse("attendance:regularizations"),
            reverse("shift_list"), reverse("shift_create"), reverse("holiday_list"), reverse("leavetype_list"),
            reverse("department_list"), reverse("designation_list"), reverse("password_change"),
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)

    def test_exports(self):
        for url in [reverse("attendance:list") + "?export=xlsx", reverse("attendance:list") + "?export=csv",reverse("attendance:daily") + "?export=xlsx", reverse("attendance:monthly") + "?export=xlsx",
                    reverse("attendance:logs") + "?export=csv", reverse("attendance:logs") + "?export=xlsx",
                    reverse("attendance:exceptions") + "?export=xlsx", reverse("employees:list") + "?export=xlsx"]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertIn("attachment", resp["Content-Disposition"])

    def test_create_employee_queues_push_job(self):
        resp = self.client.post(reverse("employees:create"), {
            "device_user_id": "42", "name": "New  Person", "status": "active", "privilege": 0,
            "sync_to_all_devices": "on", "card_number": "",
        })
        self.assertEqual(resp.status_code, 302, getattr(resp, "context", None) and resp.context["form"].errors)
        emp = Employee.objects.get(device_user_id="42")
        self.assertEqual(emp.name, "New Person")
        from devices.models import DeviceJob
        self.assertTrue(DeviceJob.objects.filter(job_type="push_employee", employee=emp).exists())

    def test_edit_employee_with_legacy_device_id(self):
        emp = Employee.objects.create(device_user_id="10187\n", name="Legacy")
        resp = self.client.post(reverse("employees:edit", args=[emp.pk]), {
            "device_user_id": "x", "name": "Legacy Renamed", "status": "active", "privilege": 0, "card_number": "",
        })
        self.assertEqual(resp.status_code, 302)
        emp.refresh_from_db()
        self.assertEqual((emp.device_user_id, emp.name), ("10187\n", "Legacy Renamed"))
        bad = self.client.post(reverse("employees:create"), {"device_user_id": "12 3", "name": "X", "status": "active", "privilege": 0})
        self.assertEqual(bad.status_code, 200)

    def test_deactivate_stale(self):
        old = Employee.objects.create(device_user_id="77", name="Old")
        AttendanceLog.objects.create(employee=old, device_user_id="77", source="manual",
                                     punch_time=timezone.now() - dt.timedelta(days=200))
        self.client.post(reverse("employees:deactivate_stale"), {"days": 60})
        old.refresh_from_db()
        self.emp.refresh_from_db()
        self.assertEqual(old.status, "inactive")
        self.assertEqual(self.emp.status, "active")

    def test_device_punches_cannot_be_deleted(self):
        log = AttendanceLog.objects.create(employee=self.emp, device=self.device, device_user_id="5",
                                           punch_time=timezone.now(), source="device")
        self.client.post(reverse("attendance:delete_punch", args=[log.pk]))
        self.assertTrue(AttendanceLog.objects.filter(pk=log.pk).exists())

    def test_self_service_flow(self):
        User = get_user_model()
        u = User.objects.create_user("eve", password="pass12345")
        self.emp.user = u
        self.emp.save()
        self.client.logout()
        self.client.force_login(u)
        for name in ("selfservice:home", "selfservice:attendance", "selfservice:leaves", "selfservice:regularizations"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)  # staff only
        d = timezone.localdate() - dt.timedelta(days=1)
        self.client.post(reverse("selfservice:regularizations"),
                         {"date": d.isoformat(), "time": "18:05", "punch_state": 1, "reason": "Forgot"})
        reg = RegularizationRequest.objects.get(employee=self.emp)
        self.client.force_login(self.admin)
        self.client.post(reverse("attendance:regularization_review", args=[reg.pk]), {"decision": "approve"})
        reg.refresh_from_db()
        self.assertEqual(reg.status, "approved")
        self.assertTrue(AttendanceLog.objects.filter(employee=self.emp, source="regularization").exists())

    def test_self_service_profile_photo_and_documents(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from employees.models import EmployeeDocument

        User = get_user_model()
        u1 = User.objects.create_user("emp_one", password="pass12345")
        self.emp.user = u1
        self.emp.save()

        u2 = User.objects.create_user("emp_two", password="pass12345")
        other_emp = Employee.objects.create(device_user_id="99", name="Other Emp", user=u2)

        self.client.force_login(u1)
        resp = self.client.get(reverse("selfservice:profile"))
        self.assertEqual(resp.status_code, 200)

        # Update personal info + upload photo
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        self.client.post(reverse("selfservice:profile"), {
            "action": "update_profile",
            "email": "eve@example.com",
            "phone": "9876543210",
            "address": "123 Main St",
            "emergency_contact_name": "Bob",
            "emergency_contact_phone": "9999999999",
            "photo_upload": SimpleUploadedFile("me.png", png_bytes, content_type="image/png"),
        })
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.email, "eve@example.com")
        self.assertEqual(self.emp.phone, "9876543210")
        self.assertEqual(self.emp.photo_type, "image/png")
        self.assertEqual(bytes(self.emp.photo), png_bytes)

        # Clear photo
        self.client.post(reverse("selfservice:profile"), {
            "action": "update_profile",
            "email": "eve@example.com",
            "clear_photo": "on",
        })
        self.emp.refresh_from_db()
        self.assertFalse(self.emp.photo)
        self.assertEqual(self.emp.photo_type, "")

        # Upload document
        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
        self.client.post(reverse("selfservice:profile"), {
            "action": "upload_document",
            "title": "Aadhaar Card",
            "doc_type": "id",
            "upload": SimpleUploadedFile("aadhaar.pdf", pdf_bytes, content_type="application/pdf"),
        })
        doc = EmployeeDocument.objects.get(employee=self.emp, title="Aadhaar Card")
        dl = self.client.get(reverse("selfservice:document_download", args=[doc.pk]))
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl["Content-Type"], "application/pdf")
        self.assertEqual(dl.content, pdf_bytes)

        # Another employee cannot download or delete this document
        self.client.force_login(u2)
        self.assertEqual(self.client.get(reverse("selfservice:document_download", args=[doc.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("selfservice:document_delete", args=[doc.pk])).status_code, 404)
        self.assertTrue(EmployeeDocument.objects.filter(pk=doc.pk).exists())

        # Owner can delete
        self.client.force_login(u1)
        self.client.post(reverse("selfservice:document_delete", args=[doc.pk]))
        self.assertFalse(EmployeeDocument.objects.filter(pk=doc.pk).exists())
        self.assertTrue(other_emp.is_active)

        # Change password in self-service
        self.client.post(reverse("selfservice:profile"), {
            "action": "change_password",
            "old_password": "pass12345",
            "new_password1": "StrongPass#2026",
            "new_password2": "StrongPass#2026",
        })
        u1.refresh_from_db()
        self.assertTrue(u1.check_password("StrongPass#2026"))


class AttendancePageTests(TestCase):
    def setUp(self):
        from employees.models import Department
        self.client.force_login(get_user_model().objects.create_superuser("adm", "", "pw123456"))
        shift = Shift.objects.create(name="Day", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="")
        s = SystemSetting.get()
        s.default_shift = shift
        s.save()
        self.sales = Department.objects.create(name="Sales")
        self.ops = Department.objects.create(name="Ops")
        self.today = timezone.localdate()
        self.y = self.today - dt.timedelta(days=1)
        self.a = Employee.objects.create(device_user_id="1", name="Asha", department=self.sales, join_date=self.y)
        self.b = Employee.objects.create(device_user_id="2", name="Bimal", department=self.ops, join_date=self.y)
        self.c = Employee.objects.create(device_user_id="3", name="Chitra", department=self.ops, join_date=self.y)
        punch(self.a, self.y, 9, 30)                      # late, OUT missing
        punch(self.b, self.y, 8, 55)
        punch(self.b, self.y, 18, 10)                     # complete day
        # Chitra: absent yesterday

    def get(self, **params):
        return self.client.get(reverse("attendance:list"), {"period": "yesterday", **params})

    def test_counts_and_rows(self):
        r = self.get()
        counts = r.context["counts"]
        self.assertEqual((counts["present"], counts["absent"], counts["late"], counts["out_missing"]), (2, 1, 1, 1))
        self.assertContains(r, "OUT missing")
        self.assertContains(r, "shift ends 18:00")
        self.assertContains(r, "+ Add OUT")

    def test_filters_chips_and_clear(self):
        r = self.get(status="out_missing", department=self.sales.pk)
        names = [e.name for e, _ in r.context["page"]]
        self.assertEqual(names, ["Asha"])
        chip_labels = [c[0] for c in r.context["chips"]]
        self.assertIn("Department: Sales", chip_labels)
        self.assertIn("Status: OUT missing", chip_labels)
        self.assertIn("Yesterday", chip_labels)
        # removing one chip keeps the others
        remove_status = dict(r.context["chips"])["Status: OUT missing"]
        self.assertNotIn("status=", remove_status)
        self.assertIn("department=", remove_status)
        self.assertContains(r, "Clear all filters")
        # cleared page = today, no filters
        cleared = self.client.get(reverse("attendance:list"))
        self.assertEqual(cleared.context["chips"], [])
        self.assertEqual(cleared.context["date_from"], self.today)

    def test_search_and_custom_range(self):
        r = self.client.get(reverse("attendance:list"), {"from": self.y.isoformat(), "to": self.y.isoformat(), "q": "bim"})
        self.assertEqual([e.name for e, _ in r.context["page"]], ["Bimal"])
        self.assertEqual(r.context["period"], "custom")

    def test_add_out_prefills_manual_punch(self):
        url = reverse("attendance:manual_punch") + f"?employee={self.a.pk}&at={self.y}T18:00&state=1&next=/attendance/"
        form = self.client.get(url).context["form"]
        self.assertEqual(form.initial["punch_state"], 1)
        self.assertEqual(form.initial["note"], "Missed OUT punch")
        resp = self.client.post(url, {"employee": self.a.pk, "punch_time": f"{self.y}T18:00", "punch_state": 1,
                                      "note": "Missed OUT punch", "next": "/attendance/?period=yesterday"})
        self.assertRedirects(resp, "/attendance/?period=yesterday")
        after = self.get().context["counts"]
        self.assertEqual(after["out_missing"], 0)


class AutoShiftTests(TestCase):
    def setUp(self):
        self.general = Shift.objects.create(name="General", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="")
        self.morning = Shift.objects.create(name="Morning", start_time=dt.time(6), end_time=dt.time(14), weekly_offs="")
        self.evening = Shift.objects.create(name="Evening", start_time=dt.time(14), end_time=dt.time(22), weekly_offs="")
        self.night = Shift.objects.create(name="Night", start_time=dt.time(22), end_time=dt.time(6), weekly_offs="")
        s = SystemSetting.get()
        s.default_shift = self.general
        s.auto_shift_detection = True
        s.save()
        self.emp = Employee.objects.create(device_user_id="1", name="Auto", join_date=dt.date(2026, 1, 1))
        self.d = dt.date(2026, 9, 7)

    def day(self, d=None, emp=None):
        d = d or self.d
        emp = emp or self.emp
        return compute_attendance([emp], d, d, today=dt.date(2026, 12, 31))[emp.pk][d]

    def test_each_punch_picks_its_shift(self):
        cases = [((6, 10), (14, 5), "Morning", False), ((9, 20), (18, 0), "General", True),
                 ((13, 50), (22, 10), "Evening", False)]
        for i, (inp, outp, name, late) in enumerate(cases):
            d = self.d + dt.timedelta(days=i)
            punch(self.emp, d, *inp)
            punch(self.emp, d, *outp)
            r = self.day(d)
            self.assertEqual((r.shift_name, r.shift_auto, r.is_late, r.out_missing), (name, True, late, False), name)

    def test_night_shift_across_midnight_is_one_day(self):
        punch(self.emp, self.d, 21, 55)
        punch(self.emp, self.d + dt.timedelta(days=1), 6, 5)
        r = self.day()
        self.assertEqual((r.shift_name, r.worked_minutes, r.is_late), ("Night", 490, False))
        self.assertEqual(r.last_out, dt.datetime.combine(self.d + dt.timedelta(days=1), dt.time(6, 5)))
        nxt = self.day(self.d + dt.timedelta(days=1))
        self.assertEqual(nxt.punches, [])  # the 06:05 OUT does not start a new day

    def test_detection_windows_decide_borderline_punches(self):
        punch(self.emp, self.d, 11, 45)       # within General's window (until 12:00) -> late for General
        r = self.day()
        self.assertEqual((r.shift_name, r.late_minutes), ("General", 165))
        d2 = self.d + dt.timedelta(days=1)
        punch(self.emp, d2, 12, 30)           # Evening window opens 12:00 -> early for Evening
        r2 = self.day(d2)
        self.assertEqual((r2.shift_name, r2.is_late), ("Evening", False))

    def test_out_missing_uses_detected_shift_end(self):
        punch(self.emp, self.d, 6, 0)
        r = compute_attendance([self.emp], self.d, self.d, today=self.d,
                               now=dt.datetime.combine(self.d, dt.time(15, 0)))[self.emp.pk][self.d]
        self.assertEqual(r.shift_name, "Morning")
        self.assertTrue(r.out_missing)  # Morning ended at 14:00

    def test_fixed_shift_and_switch_off(self):
        fixed = Employee.objects.create(device_user_id="2", name="Fixed", shift=self.general, join_date=dt.date(2026, 1, 1))
        punch(fixed, self.d, 13, 50)
        r = self.day(emp=fixed)
        self.assertEqual((r.shift_name, r.shift_auto, r.is_late), ("General", False, True))
        s = SystemSetting.get()
        s.auto_shift_detection = False
        s.save()
        punch(self.emp, self.d, 13, 50)
        self.assertEqual((self.day().shift_name, self.day().shift_auto), ("General", False))

    def test_shift_excluded_from_detection(self):
        self.evening.auto_detect = False
        self.evening.save()
        punch(self.emp, self.d, 13, 50)
        self.assertNotEqual(self.day().shift_name, "Evening")


class ScheduledReportAndFilterTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from employees.models import Department
        self.admin = get_user_model().objects.create_superuser("admin", "", "pw123456")
        self.client.force_login(self.admin)
        self.dept = Department.objects.create(name="Production")
        self.perm = Employee.objects.create(
            device_user_id="801", name="Perm Worker", department=self.dept, employment_type="permanent"
        )
        self.temp = Employee.objects.create(
            device_user_id="802", name="Temp Worker", department=self.dept, employment_type="temporary"
        )

    def test_employment_type_filter_across_reports(self):
        for url_name in ("attendance:list", "attendance:daily", "attendance:monthly"):
            resp = self.client.get(reverse(url_name), {"employment_type": "temporary"})
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Temp Worker")
            self.assertNotContains(resp, "Perm Worker")

            xlsx_resp = self.client.get(reverse(url_name), {"employment_type": "temporary", "export": "xlsx"})
            self.assertEqual(xlsx_resp.status_code, 200)
            self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])

    def test_scheduled_report_create_run_download_and_due_check(self):
        from .models import GeneratedReport, ScheduledReport
        from .reports import run_due_scheduled_reports

        resp = self.client.post(reverse("attendance:scheduled_reports"), {
            "name": "Daily Production Summary",
            "scope": ScheduledReport.SCOPE_DEPARTMENT,
            "frequency": ScheduledReport.FREQ_DAILY,
            "run_time": "09:00",
            "department": self.dept.pk,
            "employment_type": "permanent",
            "recipients": "",
            "is_active": "on",
        })
        self.assertRedirects(resp, reverse("attendance:scheduled_reports"))
        sched = ScheduledReport.objects.get(name="Daily Production Summary")

        # Run via UI button
        run_resp = self.client.post(reverse("attendance:scheduled_report_run", args=[sched.pk]))
        self.assertRedirects(run_resp, reverse("attendance:scheduled_reports"))
        gen = GeneratedReport.objects.get(schedule=sched)
        self.assertTrue(gen.file_name.endswith(".xlsx"))

        dl_resp = self.client.get(reverse("attendance:generated_report_download", args=[gen.pk]))
        self.assertEqual(dl_resp.status_code, 200)
        self.assertIn("spreadsheetml", dl_resp["Content-Type"])

        # Already ran today -> run_due_scheduled_reports should not duplicate
        now_after = timezone.make_aware(dt.datetime.combine(timezone.localdate(), dt.time(10, 0)))
        self.assertEqual(run_due_scheduled_reports(now=now_after), [])

        # Employee-wise weekly schedule should run on Monday after run_time
        emp_sched = ScheduledReport.objects.create(
            name="Weekly Staff", scope=ScheduledReport.SCOPE_EMPLOYEE,
            frequency=ScheduledReport.FREQ_WEEKLY, run_time=dt.time(8, 0), is_active=True,
        )
        monday = dt.date(2026, 12, 7)
        ran = run_due_scheduled_reports(now=timezone.make_aware(dt.datetime.combine(monday, dt.time(8, 30))))
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0].schedule_id, emp_sched.pk)

    def test_employee_card_csv_xlsx_pdf_exports(self):
        url = reverse("attendance:employee_card", args=[self.perm.pk])
        csv_resp = self.client.get(url, {"export": "csv"})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp["Content-Type"])

        xlsx_resp = self.client.get(url, {"export": "xlsx"})
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])

        pdf_resp = self.client.get(url, {"export": "pdf"})
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))

    def test_leave_balances_cross_year_and_quota_enforcement(self):
        from .forms import LeaveRequestForm
        from .views import leave_balances

        lt = LeaveType.objects.create(name="Sick Leave", code="SL", annual_quota=2, is_paid=False)
        # Cross-year leave: Dec 31, 2026 to Jan 2, 2027 (1 day in 2026, 2 days in 2027)
        LeaveRequest.objects.create(
            employee=self.perm, leave_type=lt,
            start_date=dt.date(2026, 12, 31), end_date=dt.date(2027, 1, 2),
            status=LeaveRequest.STATUS_APPROVED,
        )
        bal_2026 = next(b for b in leave_balances(self.perm, 2026) if b["type"].pk == lt.pk)
        bal_2027 = next(b for b in leave_balances(self.perm, 2027) if b["type"].pk == lt.pk)
        self.assertEqual((bal_2026["used"], bal_2026["left"]), (1, 1))
        self.assertEqual((bal_2027["used"], bal_2027["left"]), (2, 0))

        # DayRecord reflects is_paid=False
        rec = compute_attendance([self.perm], dt.date(2026, 12, 31), dt.date(2026, 12, 31))[self.perm.pk][dt.date(2026, 12, 31)]
        self.assertEqual((rec.status, rec.leave_is_paid), ("L", False))

        # Requesting 2 more days in 2026 (only 1 left) fails when enforce_quota=True
        form = LeaveRequestForm({
            "leave_type": lt.pk,
            "start_date": "2026-11-10",
            "end_date": "2026-11-11",
            "reason": "Fever",
        }, employee=self.perm, enforce_quota=True)
        self.assertFalse(form.is_valid())

    def test_monthly_leave_quota_enforcement(self):
        from .forms import LeaveRequestForm

        lt = LeaveType.objects.create(name="Casual Leave", code="CL", annual_quota=12, monthly_quota=2)
        # 1 approved day in March 2026
        LeaveRequest.objects.create(
            employee=self.perm, leave_type=lt,
            start_date=dt.date(2026, 3, 5), end_date=dt.date(2026, 3, 5),
            status=LeaveRequest.STATUS_APPROVED,
        )
        # Requesting 2 more days in March 2026 (total 3 > 2) fails
        bad = LeaveRequestForm({
            "leave_type": lt.pk,
            "start_date": "2026-03-10",
            "end_date": "2026-03-11",
            "reason": "Personal",
        }, employee=self.perm, enforce_quota=True)
        self.assertFalse(bad.is_valid())

        # Cross-month request: Mar 31 (1 day in Mar, total 2) + Apr 1-2 (2 days in Apr, total 2) succeeds
        cross = LeaveRequestForm({
            "leave_type": lt.pk,
            "start_date": "2026-03-31",
            "end_date": "2026-04-02",
            "reason": "Trip",
        }, employee=self.perm, enforce_quota=True)
        self.assertTrue(cross.is_valid(), cross.errors)

    def test_email_daily_report_to_multiple_recipients(self):
        from django.core import mail

        mail.outbox.clear()
        resp = self.client.post(reverse("attendance:daily"), {
            "email_to": "hr@example.com, director@example.com",
        })
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["hr@example.com", "director@example.com"])
        self.assertEqual(len(mail.outbox[0].attachments), 1)
        self.assertTrue(mail.outbox[0].attachments[0][0].endswith(".xlsx"))

    def test_scheduled_hr_digest_report(self):
        from django.core import mail
        from django.test import override_settings
        from employees.models import InsurancePolicy
        from .models import ScheduledReport
        from .reports import run_scheduled_report

        today = timezone.localdate()
        self.perm.probation_end_date = today + dt.timedelta(days=15)
        self.perm.save()
        InsurancePolicy.objects.create(
            policy_number="DIG-1", provider="Star", policy_type="health",
            expiry_date=today + dt.timedelta(days=10), status=InsurancePolicy.STATUS_ACTIVE,
        )
        sched = ScheduledReport.objects.create(
            name="HR Weekly Digest",
            scope=ScheduledReport.SCOPE_HR_DIGEST,
            frequency=ScheduledReport.FREQ_WEEKLY,
            recipients="hr@example.com",
        )
        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            gen = run_scheduled_report(sched, today=today)
        self.assertIn("Emailed to 1 recipient", gen.status)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Probation due (next 60 days): 1", mail.outbox[0].body)
        self.assertIn("Expiring insurance & licences", mail.outbox[0].body)

    def test_shift_auto_calculates_full_and_half_day_minutes(self):
        from .forms import ShiftForm
        from .models import Shift

        s_default = Shift.objects.create(name="Default 9-6")
        self.assertEqual(s_default.full_day_minutes, 540)
        self.assertEqual(s_default.half_day_minutes, 270)

        form_auto = ShiftForm({
            "name": "Morning 8-4",
            "start_time": "08:00",
            "end_time": "16:00",
            "grace_in_minutes": 15,
            "grace_out_minutes": 15,
            "overtime_after_minutes": 30,
            "weekly_offs": "6",
            "detect_before_minutes": 120,
            "detect_after_minutes": 180,
        })
        self.assertTrue(form_auto.is_valid(), form_auto.errors)
        s_auto = form_auto.save()
        self.assertEqual(s_auto.full_day_minutes, 480)
        self.assertEqual(s_auto.half_day_minutes, 240)

        form_custom = ShiftForm({
            "name": "Custom 8-4",
            "start_time": "08:00",
            "end_time": "16:00",
            "grace_in_minutes": 15,
            "grace_out_minutes": 15,
            "full_day_minutes": 450,
            "half_day_minutes": 210,
            "overtime_after_minutes": 30,
            "weekly_offs": "6",
            "detect_before_minutes": 120,
            "detect_after_minutes": 180,
        })
        self.assertTrue(form_custom.is_valid(), form_custom.errors)
        s_custom = form_custom.save()
        self.assertEqual(s_custom.full_day_minutes, 450)
        self.assertEqual(s_custom.half_day_minutes, 210)

    def test_shift_roster_and_weekly_off_toggle(self):
        from attendance.models import EmployeeWeeklyOff
        emp = Employee.objects.create(device_user_id="910", name="Roster Nurse")
        s_night = Shift.objects.create(name="Night", start_time=dt.time(21, 0), end_time=dt.time(6, 0))
        today = timezone.localdate()

        resp = self.client.get(reverse("attendance:roster"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Roster Nurse")

        # Toggle ad-hoc weekly off
        self.client.post(reverse("attendance:roster"), {
            "action": "toggle_wo",
            "employee_id": emp.pk,
            "date": today.isoformat(),
        })
        self.assertTrue(EmployeeWeeklyOff.objects.filter(employee=emp, date=today).exists())

        # Bulk assign shift
        self.client.post(reverse("attendance:roster"), {
            "action": "assign_shift",
            "employee_ids": [emp.pk],
            "shift_id": s_night.pk,
        })
        emp.refresh_from_db()
        self.assertEqual(emp.shift, s_night)

    def test_monthly_register_exports(self):
        from io import BytesIO
        from openpyxl import load_workbook

        shift = Shift.objects.create(name="Day", start_time=dt.time(9, 0), end_time=dt.time(18, 0))
        emp = Employee.objects.create(device_user_id="920", name="Export Tester", shift=shift)
        d = dt.date(2026, 12, 10)
        AttendanceLog.objects.create(
            employee=emp, device_user_id=emp.device_user_id,
            punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(9, 5))),
            source="manual",
        )
        AttendanceLog.objects.create(
            employee=emp, device_user_id=emp.device_user_id,
            punch_time=timezone.make_aware(dt.datetime.combine(d, dt.time(18, 15))),
            source="manual",
        )

        base_url = reverse("attendance:monthly") + "?month=2026-12"
        page = self.client.get(base_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "export=xlsx_inout")
        self.assertContains(page, "export=xlsx_daily")
        self.assertContains(page, "export=csv_inout")
        self.assertContains(page, "export=pdf")

        # Excel with In/Out & Hours
        resp_inout = self.client.get(base_url + "&export=xlsx_inout")
        self.assertEqual(resp_inout.status_code, 200)
        self.assertIn("spreadsheetml", resp_inout["Content-Type"])
        wb = load_workbook(BytesIO(resp_inout.content))
        ws = wb.active
        self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual(ws.page_setup.fitToWidth, 1)
        self.assertEqual(ws.page_setup.orientation, ws.ORIENTATION_LANDSCAPE)
        all_vals = [str(cell.value or "") for row in ws.iter_rows() for cell in row]
        self.assertIn("09:05", all_vals)
        self.assertIn("18:15", all_vals)
        self.assertIn("9:10", all_vals)

        # Excel daily log
        resp_daily = self.client.get(base_url + "&export=xlsx_daily")
        self.assertEqual(resp_daily.status_code, 200)
        wb_daily = load_workbook(BytesIO(resp_daily.content))
        ws_daily = wb_daily.active
        daily_vals = [str(cell.value or "") for row in ws_daily.iter_rows() for cell in row]
        self.assertIn("09:05", daily_vals)
        self.assertIn("18:15", daily_vals)

        # CSV summary & CSV In/Out
        resp_csv = self.client.get(base_url + "&export=csv")
        self.assertEqual(resp_csv.status_code, 200)
        self.assertIn("text/csv", resp_csv["Content-Type"])
        self.assertIn("Export Tester", resp_csv.content.decode())

        resp_csv_io = self.client.get(base_url + "&export=csv_inout")
        self.assertEqual(resp_csv_io.status_code, 200)
        csv_text = resp_csv_io.content.decode()
        self.assertIn("09:05", csv_text)
        self.assertIn("18:15", csv_text)

        # PDF summary
        resp_pdf = self.client.get(base_url + "&export=pdf")
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf["Content-Type"], "application/pdf")
        self.assertTrue(resp_pdf.content.startswith(b"%PDF-"))

    def test_exception_report_summary_and_filters(self):
        day = dt.date(2026, 5, 4)
        shift = Shift.objects.create(name="Day", start_time=dt.time(9, 0), end_time=dt.time(18, 0), weekly_offs="")
        emp = Employee.objects.create(device_user_id="880", name="Late Tester", shift=shift, join_date=day)
        AttendanceLog.objects.create(employee=emp, device_user_id="880", punch_time=timezone.make_aware(dt.datetime.combine(day, dt.time(9, 25))), punch_state=0, source="manual")
        AttendanceLog.objects.create(employee=emp, device_user_id="880", punch_time=timezone.make_aware(dt.datetime.combine(day, dt.time(18, 0))), punch_state=1, source="manual")

        url = reverse("attendance:exceptions")
        r_all = self.client.get(url, {"kind": "all", "from": day.isoformat(), "to": day.isoformat()})
        self.assertEqual(r_all.status_code, 200)
        self.assertContains(r_all, "Late Tester")
        self.assertContains(r_all, "Most frequent")

        # min_minutes=30 filters out 25-min late arrival
        r_min = self.client.get(url, {"kind": "late", "from": day.isoformat(), "to": day.isoformat(), "min_minutes": 30})
        self.assertNotContains(r_min, "Late Tester")

        # Excel export works for kind=all
        xlsx = self.client.get(url, {"kind": "all", "from": day.isoformat(), "to": day.isoformat(), "export": "xlsx"})
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn("spreadsheetml", xlsx["Content-Type"])

    def test_corrections_audit_month_switch_and_payroll_lock(self):
        from attendance.models import EmployeeWeeklyOff
        from core.models import ActivityLog
        from payroll.models import PayrollRun

        today = timezone.localdate()
        prev_month_end = today.replace(day=1) - dt.timedelta(days=1)
        prev_month = prev_month_end.replace(day=1)
        target_day = prev_month + dt.timedelta(days=2)
        month_str = prev_month.strftime("%Y-%m")

        shift = Shift.objects.create(name="Day", start_time=dt.time(9, 0), end_time=dt.time(18, 0), weekly_offs="6")
        emp = Employee.objects.create(
            device_user_id="890", name="Audit Emp", shift=shift, join_date=prev_month - dt.timedelta(days=10)
        )
        lt = LeaveType.objects.create(name="Casual Leave", code="CL")

        # Employee detail supports switching to previous month
        detail_resp = self.client.get(reverse("employees:detail", args=[emp.pk]) + f"?month={month_str}")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, prev_month.strftime("%B %Y"))

        # Day corrections work without a reason (optional)
        corr_url = reverse("attendance:corrections")
        opt_day = prev_month + dt.timedelta(days=1)
        opt_resp = self.client.post(corr_url, {
            "form_kind": "day_action",
            "month": month_str,
            "employee": emp.pk,
            "date": opt_day.isoformat(),
            "action": "weekly_off",
            "reason": "",
        })
        self.assertEqual(opt_resp.status_code, 302)
        self.assertTrue(EmployeeWeeklyOff.objects.filter(employee=emp, date=opt_day).exists())
        self.assertTrue(ActivityLog.objects.filter(action="Weekly off added", details__contains=opt_day.isoformat()).exists())

        # Valid leave correction & manual punch are recorded in ActivityLog and shown in Corrections & PayrollRun
        self.client.post(corr_url, {
            "form_kind": "day_action",
            "month": month_str,
            "employee": emp.pk,
            "date": target_day.isoformat(),
            "action": "leave",
            "leave_type": lt.pk,
            "reason": "Medical appointment",
        })
        self.assertTrue(LeaveRequest.objects.filter(employee=emp, start_date=target_day, status="approved").exists())
        self.assertTrue(ActivityLog.objects.filter(action="Leave added", details__contains="Medical appointment").exists())

        punch_day = prev_month + dt.timedelta(days=3)
        self.client.post(corr_url, {
            "form_kind": "manual_punch",
            "month": month_str,
            "employee": emp.pk,
            "date": punch_day.isoformat(),
            "time": "09:05",
            "punch_state": "0",
            "note": "Forgot ID card",
        })
        self.assertTrue(AttendanceLog.objects.filter(employee=emp, note="Forgot ID card").exists())

        corr_page = self.client.get(corr_url + f"?month={month_str}&employee={emp.pk}")
        self.assertEqual(corr_page.status_code, 200)
        self.assertContains(corr_page, "Medical appointment")
        self.assertContains(corr_page, "Forgot ID card")

        run = PayrollRun.objects.create(month=prev_month, status=PayrollRun.STATUS_DRAFT)
        run_page = self.client.get(reverse("payroll:run_detail", args=[run.pk]))
        self.assertContains(run_page, "Attendance Edits Audit")
        self.assertContains(run_page, "Medical appointment")

        # Locking payroll blocks further edits for that month
        run.status = PayrollRun.STATUS_LOCKED
        run.save(update_fields=["status"])

        wo_day = prev_month + dt.timedelta(days=4)
        self.client.post(corr_url, {
            "form_kind": "day_action",
            "month": month_str,
            "employee": emp.pk,
            "date": wo_day.isoformat(),
            "action": "weekly_off",
            "reason": "Should be blocked",
        })
        self.assertFalse(EmployeeWeeklyOff.objects.filter(employee=emp, date=wo_day).exists())

        self.client.post(reverse("employees:mark_day", args=[emp.pk]), {
            "date": wo_day.isoformat(),
            "action": "weekly_off",
            "note": "Should be blocked",
        })
        self.assertFalse(EmployeeWeeklyOff.objects.filter(employee=emp, date=wo_day).exists())

        log = AttendanceLog.objects.get(employee=emp, note="Forgot ID card")
        self.client.post(reverse("attendance:delete_punch", args=[log.pk]))
        self.assertTrue(AttendanceLog.objects.filter(pk=log.pk).exists())

    def test_night_shift_filter_and_row_highlight(self):
        day = timezone.localdate()
        day_shift = Shift.objects.create(name="General", start_time=dt.time(9, 0), end_time=dt.time(18, 0), weekly_offs="")
        night_shift = Shift.objects.create(name="Night Shift", start_time=dt.time(21, 0), end_time=dt.time(6, 0), weekly_offs="")
        e_day = Employee.objects.create(device_user_id="891", name="Day Worker", shift=day_shift, join_date=day)
        e_night = Employee.objects.create(device_user_id="892", name="Night Worker", shift=night_shift, join_date=day)

        all_resp = self.client.get(reverse("attendance:list"))
        self.assertEqual(all_resp.status_code, 200)
        self.assertContains(all_resp, "Night shift")
        self.assertContains(all_resp, "row-night-shift")
        self.assertContains(all_resp, "bi-moon-stars-fill")

        night_resp = self.client.get(reverse("attendance:list") + "?status=night_shift")
        self.assertEqual(night_resp.status_code, 200)
        self.assertContains(night_resp, e_night.name)
        self.assertNotContains(night_resp, e_day.name)
