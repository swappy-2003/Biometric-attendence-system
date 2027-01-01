import datetime as dt
import json
import os
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceLog
from devices import sync
from devices.drivers import SimulatorSession
from devices.jobs import run_pending_jobs
from devices.models import Device, DeviceJob, DeviceUserLink

from .models import Department, Designation, Employee, FingerprintTemplate, RemovedDeviceUser


def quiet(*a, **k):
    pass


class DeleteEmployeeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.override = override_settings(SIMULATOR_DIR=self.tmp)
        self.override.enable()
        self.admin = get_user_model().objects.create_superuser("admin", "", "pw123456")
        self.client.force_login(self.admin)
        self.device = Device.objects.create(name="906", ip_address="sim", driver=Device.DRIVER_SIMULATOR)
        s = SimulatorSession(self.device).open()
        s.data["users"] = [dict(uid=1, user_id="10", name="Ravi Kumar", privilege=0, password="", group_id="", card=0),
                           dict(uid=2, user_id="11", name="Mina Das", privilege=0, password="", group_id="", card=0)]
        import base64
        s.data["templates"] = [{"uid": 1, "fid": 6, "valid": 1, "template": base64.b64encode(b"ravi").decode()}]
        s.data["attendance"] = [{"user_id": "10", "timestamp": "2026-09-30T09:00:00", "status": 1, "punch": 0}]
        s._save()
        sync.pull_users(self.device, quiet)
        self.ravi = Employee.objects.get(device_user_id="10")
        self.ravi.user = get_user_model().objects.create_user("ravi", password="pw123456")
        self.ravi.save()
        AttendanceLog.objects.create(employee=self.ravi, device=self.device, device_user_id="10", punch_time=timezone.now())

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def device_state(self):
        with open(os.path.join(self.tmp, f"device_{self.device.pk}.json")) as fh:
            return json.load(fh)

    def test_wrong_confirmation_keeps_employee(self):
        self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "nope"})
        self.assertTrue(Employee.objects.filter(pk=self.ravi.pk).exists())

    def test_delete_is_portal_only_and_not_reimported(self):
        before = self.device_state()
        self.assertContains(self.client.get(reverse("employees:delete", args=[self.ravi.pk])), "Kept")
        resp = self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "10", "scope": "portal"})
        self.assertRedirects(resp, reverse("employees:list"))
        self.assertFalse(Employee.objects.filter(device_user_id="10").exists())
        self.assertTrue(RemovedDeviceUser.objects.filter(device_user_id="10", name="Ravi Kumar").exists())
        self.assertFalse(FingerprintTemplate.objects.filter(employee_id=self.ravi.pk).exists())
        self.assertFalse(DeviceUserLink.objects.filter(employee_id=self.ravi.pk).exists())
        self.assertFalse(get_user_model().objects.filter(username="ravi").exists())
        log = AttendanceLog.objects.get(device_user_id="10")
        self.assertIsNone(log.employee)
        self.assertEqual(self.device_state(), before)  # device untouched
        # A full sync must neither re-import nor modify the device.
        stats = sync.pull_users(self.device, quiet)
        self.assertEqual(stats["skipped_removed"], 1)
        self.assertFalse(Employee.objects.filter(device_user_id="10").exists())
        sync.sync_all_devices(quiet)
        self.assertEqual(self.device_state(), before)
        # Their punches are labelled by name.
        self.assertContains(self.client.get(reverse("attendance:logs")), "Ravi Kumar")
        feed = self.client.get(reverse("live_feed")).json()
        self.assertIn("Ravi Kumar (removed)", [p["name"] for p in feed["punches"]])

    def test_bulk_delete_needs_confirmation(self):
        ids = list(Employee.objects.values_list("pk", flat=True))
        page = self.client.post(reverse("employees:bulk_delete"), {"ids": ids})
        self.assertContains(page, "Type <code>DELETE</code>")
        self.assertEqual(Employee.objects.count(), 2)
        self.client.post(reverse("employees:bulk_delete"), {"ids": ids, "confirm": "DELETE"})
        self.assertEqual(Employee.objects.count(), 0)
        self.assertEqual(RemovedDeviceUser.objects.count(), 2)

    def test_restore_reimports_with_fingerprint(self):
        self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "10"})
        removed = RemovedDeviceUser.objects.get(device_user_id="10")
        self.client.post(reverse("employees:restore", args=[removed.pk]))
        run_pending_jobs()
        ravi = Employee.objects.get(device_user_id="10")
        self.assertTrue(ravi.fingerprints.filter(finger_index=6).exists())
        self.assertEqual(AttendanceLog.objects.get(device_user_id="10").employee, ravi)

    def test_registering_same_id_again_clears_removed_record(self):
        self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "10"})
        self.client.post(reverse("employees:create"), {"device_user_id": "10", "name": "Ravi Kumar", "status": "active",
                                                       "privilege": 0, "sync_to_all_devices": "on"})
        self.assertTrue(Employee.objects.filter(device_user_id="10").exists())
        self.assertFalse(RemovedDeviceUser.objects.exists())

    def test_running_enrollment_blocks_delete(self):
        DeviceJob.objects.create(job_type=DeviceJob.TYPE_ENROLL, device=self.device, employee=self.ravi, status="running")
        self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "10"})
        self.assertTrue(Employee.objects.filter(pk=self.ravi.pk).exists())

    def test_list_has_bulk_controls(self):
        page = self.client.get(reverse("employees:list"))
        self.assertContains(page, 'id="selectAll"')
        self.assertContains(self.client.get(reverse("employees:removed")), "No removed employees")

    def test_birthday_on_register_detail_and_restore(self):
        form_page = self.client.get(reverse("employees:create"))
        self.assertContains(form_page, 'name="birthday"')
        self.client.post(reverse("employees:create"), {
            "device_user_id": "99", "name": "Asha Verma", "birthday": "1995-08-15",
            "status": "active", "privilege": 0, "sync_to_all_devices": "on",
        })
        emp = Employee.objects.get(device_user_id="99")
        self.assertEqual(emp.birthday.isoformat(), "1995-08-15")
        self.assertContains(self.client.get(emp.get_absolute_url()), "15 Aug 1995")
        self.client.post(reverse("employees:delete", args=[emp.pk]), {"confirm": "99", "scope": "portal"})
        removed = RemovedDeviceUser.objects.get(device_user_id="99")
        self.client.post(reverse("employees:restore", args=[removed.pk]))
        self.assertEqual(Employee.objects.get(device_user_id="99").birthday.isoformat(), "1995-08-15")

    def test_employment_type_on_register_filter_export_and_restore(self):
        import io
        from openpyxl import load_workbook

        form_page = self.client.get(reverse("employees:create"))
        self.assertContains(form_page, 'name="employment_type"')
        self.client.post(reverse("employees:create"), {
            "device_user_id": "100", "name": "Dr. Meera Nair", "employment_type": Employee.TYPE_TEMPORARY,
            "status": "active", "privilege": 0, "sync_to_all_devices": "on",
        })
        emp = Employee.objects.get(device_user_id="100")
        self.assertEqual(emp.employment_type, Employee.TYPE_TEMPORARY)
        self.assertContains(self.client.get(emp.get_absolute_url()), "Temporary")

        filtered = self.client.get(reverse("employees:list"), {"employment_type": "temporary"})
        self.assertContains(filtered, "Dr. Meera Nair")
        self.assertNotContains(filtered, "Ravi Kumar")

        xlsx = self.client.get(reverse("employees:list"), {"export": "xlsx"})
        wb = load_workbook(io.BytesIO(xlsx.content))
        rows = list(wb.active.iter_rows(values_only=True))
        self.assertIn("Employment type", rows[0])
        col_idx = rows[0].index("Employment type")
        by_id = {r[0]: r[col_idx] for r in rows[1:]}
        self.assertEqual(by_id["100"], "Temporary")
        self.assertEqual(by_id["10"], "Permanent")

        self.client.post(reverse("employees:delete", args=[emp.pk]), {"confirm": "100", "scope": "portal"})
        removed = RemovedDeviceUser.objects.get(device_user_id="100")
        self.client.post(reverse("employees:restore", args=[removed.pk]))
        self.assertEqual(Employee.objects.get(device_user_id="100").employment_type, Employee.TYPE_TEMPORARY)

    def test_registering_employee_links_existing_orphan_punches(self):
        form_page = self.client.get(reverse("employees:create"))
        self.assertFalse(form_page.context["form"].fields["sync_to_all_devices"].initial)
        prefilled = self.client.get(reverse("employees:create"), {"device_user_id": "55"})
        self.assertEqual(prefilled.context["form"].initial.get("device_user_id"), "55")
        orphan = AttendanceLog.objects.create(
            employee=None, device=self.device, device_user_id="55", punch_time=timezone.now()
        )
        self.client.post(reverse("employees:create"), {
            "device_user_id": "55", "name": "Suresh Kumar",
            "status": "active", "privilege": 0, "sync_to_all_devices": "on",
        })
        emp = Employee.objects.get(device_user_id="55")
        orphan.refresh_from_db()
        self.assertEqual(orphan.employee, emp)


class DeleteFromDevicesTests(DeleteEmployeeTests):
    """Deleting with "portal and all devices"."""

    def delete_ravi(self):
        return self.client.post(reverse("employees:delete", args=[self.ravi.pk]), {"confirm": "10", "scope": "devices"})

    def test_removes_only_that_person_and_keeps_device_attendance(self):
        resp = self.delete_ravi()
        job = DeviceJob.objects.get(job_type=DeviceJob.TYPE_REMOVE_USERS)
        self.assertRedirects(resp, job.get_absolute_url(), fetch_redirect_response=False)
        run_pending_jobs()
        job.refresh_from_db()
        self.assertEqual(job.status, "success", job.log)
        state = self.device_state()
        self.assertEqual([u["user_id"] for u in state["users"]], ["11"])       # Mina kept
        self.assertEqual([t for t in state["templates"] if t["uid"] == 1], [])  # Ravi's fingerprints gone
        self.assertEqual(len(state["attendance"]), 1)                           # device attendance untouched
        removal = RemovedDeviceUser.objects.get(device_user_id="10").removals.get()
        self.assertEqual(removal.status, "done")
        self.assertTrue(AttendanceLog.objects.filter(device_user_id="10").exists())  # portal punches kept

    def test_other_person_with_same_id_is_not_deleted(self):
        self.delete_ravi()
        s = SimulatorSession(self.device).open()
        s.data["users"][0]["name"] = "Someone Else"  # ID 10 re-used on the device before the job ran
        s._save()
        run_pending_jobs()
        self.assertIn("10", [u["user_id"] for u in self.device_state()["users"]])
        self.assertEqual(RemovedDeviceUser.objects.get(device_user_id="10").removals.get().status, "skipped")

    def test_write_protected_device_untouched(self):
        self.device.read_only = True
        self.device.save()
        before = self.device_state()
        self.delete_ravi()
        run_pending_jobs()
        self.assertEqual(self.device_state(), before)
        self.assertEqual(RemovedDeviceUser.objects.get(device_user_id="10").removals.get().status, "skipped")

    def test_offline_device_is_retried_later(self):
        self.device.ip_address = "offline"
        self.device.save()
        self.delete_ravi()
        run_pending_jobs()
        removal = RemovedDeviceUser.objects.get(device_user_id="10").removals.get()
        self.assertEqual(removal.status, "failed")
        self.device.ip_address = "sim"
        self.device.save()
        sync.sync_all_devices(quiet)
        removal.refresh_from_db()
        self.assertEqual(removal.status, "done")
        self.assertNotIn("10", [u["user_id"] for u in self.device_state()["users"]])

    def test_restore_puts_person_back_on_devices(self):
        self.delete_ravi()
        run_pending_jobs()
        self.assertNotIn("10", [u["user_id"] for u in self.device_state()["users"]])
        removed = RemovedDeviceUser.objects.get(device_user_id="10")
        self.client.post(reverse("employees:restore", args=[removed.pk]))
        run_pending_jobs()
        ravi = Employee.objects.get(device_user_id="10")
        self.assertEqual(list(ravi.fingerprints.values_list("finger_index", flat=True)), [6])
        user = next(u for u in self.device_state()["users"] if u["user_id"] == "10")
        self.assertEqual(user["name"], "Ravi Kumar")
        self.assertEqual([t["fid"] for t in self.device_state()["templates"] if t["uid"] == user["uid"]], [6])
        self.assertEqual(AttendanceLog.objects.get(device_user_id="10").employee, ravi)

    def test_bulk_delete_from_devices(self):
        ids = list(Employee.objects.values_list("pk", flat=True))
        self.client.post(reverse("employees:bulk_delete"), {"ids": ids, "confirm": "DELETE", "scope": "devices"})
        run_pending_jobs()
        self.assertEqual(self.device_state()["users"], [])
        self.assertEqual(len(self.device_state()["attendance"]), 1)


class DeviceRemovalGuardTests(DeleteEmployeeTests):
    def test_placeholder_names_and_device_admins_not_removed(self):
        s = SimulatorSession(self.device).open()
        s.data["users"].append(dict(uid=3, user_id="12", name="", privilege=0, password="", group_id="", card=0))
        s.data["users"].append(dict(uid=4, user_id="13", name="Dev Admin", privilege=14, password="", group_id="", card=0))
        s._save()
        sync.pull_users(self.device, quiet)
        hr = get_user_model().objects.create_user("hr", password="Hr-pass-1234", is_staff=True)
        self.client.force_login(hr)
        for uid in ("12", "13"):
            emp = Employee.objects.get(device_user_id=uid)
            self.client.post(reverse("employees:delete", args=[emp.pk]), {"confirm": uid, "scope": "devices"})
        run_pending_jobs()
        users = {u["user_id"] for u in self.device_state()["users"]}
        self.assertTrue({"12", "13"} <= users)  # placeholder name + device admin (deleted by non-superuser) kept
        statuses = {r.removed.device_user_id: r.status for r in
                    __import__("devices.models", fromlist=["DeviceRemoval"]).DeviceRemoval.objects.select_related("removed")}
        self.assertEqual(statuses, {"12": "skipped", "13": "skipped"})


class LookupSuggestionTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", "", "pw123456"))

    def test_department_suggestions_filter_existing_and_add_another(self):
        Department.objects.create(name="human resources", code="HR")
        resp = self.client.get(reverse("department_create"))
        self.assertEqual(resp.status_code, 200)
        names = [s["name"] for s in resp.context["suggestions"]]
        self.assertIn("Administration", names)
        self.assertNotIn("Human Resources", names)
        self.assertContains(resp, 'data-suggest-code="ADMIN"')

        post = self.client.post(reverse("department_create"), {
            "name": "Administration", "code": "ADMIN", "description": "", "_add_another": "1",
        })
        self.assertRedirects(post, reverse("department_create"))
        dept = Department.objects.get(name="Administration")
        edit = self.client.get(reverse("department_edit", args=[dept.pk]))
        self.assertEqual(edit.context["suggestions"], [])

    def test_designation_suggestions(self):
        Designation.objects.create(name="Staff Nurse")
        resp = self.client.get(reverse("designation_create"))
        self.assertEqual(resp.status_code, 200)
        names = [s["name"] for s in resp.context["suggestions"]]
        self.assertIn("Manager", names)
        self.assertNotIn("Staff Nurse", names)


class BulkImportAndUpdateTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", "", "pw123456"))

    def test_bulk_update_department_shift_and_type(self):
        from attendance.models import Shift
        from .models import Designation
        dept = Department.objects.create(name="OPD")
        desig = Designation.objects.create(name="Supervisor")
        shift = Shift.objects.create(name="Morning")
        e1 = Employee.objects.create(device_user_id="301", name="One")
        e2 = Employee.objects.create(device_user_id="302", name="Two")

        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk, e2.pk], "bulk_action": "department", "bulk_department": str(dept.pk),
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk, e2.pk], "bulk_action": "designation", "bulk_designation": str(desig.pk),
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk], "bulk_action": "shift", "bulk_shift": str(shift.pk),
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e2.pk], "bulk_action": "employment_type", "bulk_employment_type": "temporary",
        })
        e1.refresh_from_db()
        e2.refresh_from_db()
        self.assertEqual(e1.department, dept)
        self.assertEqual(e1.designation, desig)
        self.assertEqual(e1.shift, shift)
        self.assertEqual(e2.department, dept)
        self.assertEqual(e2.designation, desig)
        self.assertEqual(e2.employment_type, "temporary")

        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk], "bulk_action": "department", "bulk_department": "__clear__",
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk], "bulk_action": "designation", "bulk_designation": "__clear__",
        })
        e1.refresh_from_db()
        self.assertIsNone(e1.department)
        self.assertIsNone(e1.designation)

        # Branch, reporting manager (self-excluded), status, and designation filter
        from .models import EmployeeDocument, Location
        loc = Location.objects.create(name="North Wing")
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk, e2.pk], "bulk_action": "location", "bulk_location": str(loc.pk),
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk, e2.pk], "bulk_action": "reporting_manager", "bulk_manager": str(e1.pk),
        })
        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e2.pk], "bulk_action": "status", "bulk_status": "inactive",
        })
        e1.refresh_from_db()
        e2.refresh_from_db()
        self.assertEqual(e1.location, loc)
        self.assertIsNone(e1.reporting_manager)
        self.assertEqual(e2.reporting_manager, e1)
        self.assertEqual(e2.status, Employee.STATUS_INACTIVE)

        self.client.post(reverse("employees:bulk_update"), {
            "ids": [e1.pk], "bulk_action": "designation", "bulk_designation": str(desig.pk),
        })
        filtered = self.client.get(reverse("employees:list"), {"designation": desig.pk})
        self.assertContains(filtered, "One")
        self.assertNotContains(filtered, "Two")

        # Quick photo upload & clear
        from django.core.files.uploadedfile import SimpleUploadedFile
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        self.client.post(reverse("employees:quick_photo", args=[e1.pk]), {
            "photo_upload": SimpleUploadedFile("q.png", png_bytes, content_type="image/png"),
        })
        e1.refresh_from_db()
        self.assertEqual(bytes(e1.photo), png_bytes)
        self.client.post(reverse("employees:quick_photo", args=[e1.pk]), {"clear_photo": "1"})
        e1.refresh_from_db()
        self.assertFalse(e1.photo)

        # Document verification review
        doc = EmployeeDocument.objects.create(
            employee=e1, title="ID", doc_type="id", file_name="id.pdf", content_type="application/pdf", file_data=b"%PDF-1.4"
        )
        self.client.post(reverse("employees:document_review", args=[doc.pk]), {
            "status": "verified", "review_note": "Checked original",
        })
        doc.refresh_from_db()
        self.assertEqual(doc.status, "verified")
        self.assertEqual(doc.review_note, "Checked original")

    def test_stale_punch_suggestions_and_deactivate(self):
        old_emp = Employee.objects.create(
            device_user_id="310", name="Stale Old", join_date=timezone.localdate() - dt.timedelta(days=90),
        )
        AttendanceLog.objects.create(
            employee=old_emp, device_user_id="310",
            punch_time=timezone.now() - dt.timedelta(days=75), source="manual",
        )
        never_emp = Employee.objects.create(device_user_id="311", name="Never Punched")
        recent_emp = Employee.objects.create(device_user_id="312", name="Recent Punch")
        AttendanceLog.objects.create(
            employee=recent_emp, device_user_id="312",
            punch_time=timezone.now() - dt.timedelta(days=1), source="manual",
        )

        # Employee detail page shows days-since-punch suggestion
        detail_old = self.client.get(reverse("employees:detail", args=[old_emp.pk]))
        self.assertContains(detail_old, "Do you want to mark them inactive?")
        detail_never = self.client.get(reverse("employees:detail", args=[never_emp.pk]))
        self.assertContains(detail_never, "never punched")

        # Employees list shows stale suggestion
        lst = self.client.get(reverse("employees:list"))
        self.assertContains(lst, "Stale Old")
        self.assertContains(lst, "do you want to mark them inactive?")

        # Deactivate stale with include_never marks old_emp & never_emp inactive, keeps recent_emp active
        self.client.post(reverse("employees:deactivate_stale"), {"days": 60, "include_never": "1"})
        old_emp.refresh_from_db()
        never_emp.refresh_from_db()
        recent_emp.refresh_from_db()
        self.assertEqual(old_emp.status, Employee.STATUS_INACTIVE)
        self.assertEqual(never_emp.status, Employee.STATUS_INACTIVE)
        self.assertEqual(recent_emp.status, Employee.STATUS_ACTIVE)

    def test_suspension_lifecycle_and_history(self):
        from .models import EmployeeSuspension

        emp = Employee.objects.create(device_user_id="320", name="Susp Emp")
        # Create first suspension
        resp = self.client.post(reverse("employees:suspension_create"), {
            "employee": emp.pk,
            "start_date": "2026-06-01",
            "reason": "Pending disciplinary inquiry",
            "order_reference": "ORD-2026-10",
            "authorized_by": "HR Director",
            "allowance_mode": EmployeeSuspension.MODE_PCT_BASIC,
            "allowance_rate": "50.00",
        })
        self.assertEqual(resp.status_code, 302)
        s1 = EmployeeSuspension.objects.get(employee=emp)
        self.assertEqual(s1.status, EmployeeSuspension.STATUS_ACTIVE)

        # Cannot create a second active suspension while one is open
        dup = self.client.post(reverse("employees:suspension_create"), {
            "employee": emp.pk,
            "start_date": "2026-06-05",
            "reason": "Duplicate",
            "allowance_mode": EmployeeSuspension.MODE_NONE,
            "allowance_rate": "0.00",
        })
        self.assertEqual(dup.status_code, 200)
        self.assertEqual(EmployeeSuspension.objects.filter(employee=emp).count(), 1)

        # Reinstate closes first record
        self.client.post(reverse("employees:suspension_reinstate", args=[s1.pk]), {
            "reinstatement_date": "2026-06-15",
            "reinstatement_notes": "Cleared after inquiry",
        })
        s1.refresh_from_db()
        self.assertEqual(s1.status, EmployeeSuspension.STATUS_REINSTATED)
        self.assertEqual(s1.end_date, dt.date(2026, 6, 15))

        # Can record a second suspension later, keeping full history
        self.client.post(reverse("employees:suspension_create"), {
            "employee": emp.pk,
            "start_date": "2026-07-01",
            "reason": "Second incident",
            "allowance_mode": EmployeeSuspension.MODE_FIXED_DAILY,
            "allowance_rate": "300.00",
        })
        self.assertEqual(EmployeeSuspension.objects.filter(employee=emp).count(), 2)
        detail = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(detail, "Suspended")
        self.assertContains(detail, "Pending disciplinary inquiry")
        self.assertContains(detail, "Second incident")

    def test_import_template_and_csv_upload(self):
        tpl = self.client.get(reverse("employees:import") + "?template=xlsx")
        self.assertEqual(tpl.status_code, 200)
        self.assertIn("employee_import_template.xlsx", tpl["Content-Disposition"])

        orphan = AttendanceLog.objects.create(employee=None, device_user_id="401", source="manual", punch_time=timezone.now())
        csv_bytes = (
            b"Employee ID,Name,Branch,Department,Designation,Employment type,Gender,Birthday,Join date,Probation end date,"
            b"Address,Emergency contact,Emergency phone,Aadhaar,PAN,Bank name,Bank account,IFSC,PF / UAN,ESI,Status\n"
            b"401,Asha Sharma,Main Branch,Nursing,Staff Nurse,Temporary,Female,1994-05-12,2026-01-15,2026-07-15,"
            b"12 MG Road,Ramesh Sharma,9876500001,123456789012,ABCDE1234F,HDFC Bank,50100123456789,HDFC0001234,100123456789,3112345678,Active\n"
            b"bad id!,Broken Row,,OPD,Doctor,Permanent,,,,,,,,,,,,,,,\n"
        )
        from django.core.files.uploadedfile import SimpleUploadedFile
        upload = SimpleUploadedFile("staff.csv", csv_bytes, content_type="text/csv")
        resp = self.client.post(reverse("employees:import"), {"file": upload})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["summary"]["created"], 1)
        self.assertEqual(resp.context["summary"]["skipped"], 1)
        emp = Employee.objects.get(device_user_id="401")
        self.assertEqual(emp.location.name, "Main Branch")
        self.assertEqual(emp.department.name, "Nursing")
        self.assertEqual(emp.designation.name, "Staff Nurse")
        self.assertEqual(emp.employment_type, "temporary")
        self.assertEqual(emp.gender, "female")
        self.assertEqual(emp.birthday, dt.date(1994, 5, 12))
        self.assertEqual(emp.probation_end_date, dt.date(2026, 7, 15))
        self.assertEqual(emp.address, "12 MG Road")
        self.assertEqual(emp.emergency_contact_name, "Ramesh Sharma")
        self.assertEqual(emp.emergency_contact_phone, "9876500001")
        self.assertEqual(emp.aadhaar_number, "123456789012")
        self.assertEqual(emp.tax_id, "ABCDE1234F")
        self.assertEqual(emp.bank_name, "HDFC Bank")
        self.assertEqual(emp.bank_account_number, "50100123456789")
        self.assertEqual(emp.bank_ifsc, "HDFC0001234")
        self.assertEqual(emp.uan_number, "100123456789")
        self.assertEqual(emp.esi_number, "3112345678")

        # Full Employee Excel Export includes the new fields
        exp = self.client.get(reverse("employees:list") + "?export=xlsx")
        self.assertEqual(exp.status_code, 200)
        self.assertIn("spreadsheetml", exp["Content-Type"])
        orphan.refresh_from_db()
        self.assertEqual(orphan.employee, emp)

    def test_import_xlsx_update_existing(self):
        import io
        from openpyxl import Workbook
        from django.core.files.uploadedfile import SimpleUploadedFile

        Employee.objects.create(device_user_id="501", name="Old Name", phone="9876543210")
        wb = Workbook()
        ws = wb.active
        ws.append(["Employee ID", "Name", "Department", "Employment type", "Phone", "Address"])
        ws.append(["501", "New Name", "Pharmacy", "Temporary", "", "12 MG Road"])
        ws.append(["502", "Fresh User", "Pharmacy", "Permanent", "9111122222", ""])
        buf = io.BytesIO()
        wb.save(buf)
        upload = SimpleUploadedFile("staff.xlsx", buf.getvalue(),
                                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp = self.client.post(reverse("employees:import"), {"file": upload, "update_existing": "on"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["summary"]["created"], 1)
        self.assertEqual(resp.context["summary"]["updated"], 1)
        e501 = Employee.objects.get(device_user_id="501")
        self.assertEqual(e501.name, "New Name")
        self.assertEqual(e501.phone, "9876543210")  # blank Phone cell did NOT erase existing phone
        self.assertEqual(e501.address, "12 MG Road")
        self.assertEqual(Employee.objects.get(device_user_id="502").department.name, "Pharmacy")

    def test_mark_absent_day_as_leave_and_weekly_off(self):
        from attendance.models import EmployeeWeeklyOff, LeaveRequest, LeaveType, Shift

        shift = Shift.objects.create(name="General", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="")
        today = timezone.localdate()
        # Ensure we have at least 2 days in the current month (fallback to 1st if today is day 1)
        day1 = today.replace(day=1)
        day2 = today if today.day > 1 else today
        emp = Employee.objects.create(
            device_user_id="601", name="Aarav", shift=shift, join_date=day1 - dt.timedelta(days=5)
        )
        lt = LeaveType.objects.create(name="Casual Leave", code="CL")

        page = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(page, "mark-day-btn")

        # Mark day1 as Leave with a reason
        resp = self.client.post(reverse("employees:mark_day", args=[emp.pk]), {
            "date": day1.isoformat(),
            "action": "leave",
            "leave_type": lt.pk,
            "reason": "Family function",
        })
        self.assertRedirects(resp, reverse("employees:detail", args=[emp.pk]))
        self.assertTrue(LeaveRequest.objects.filter(
            employee=emp, start_date=day1, end_date=day1, status=LeaveRequest.STATUS_APPROVED, reason="Family function"
        ).exists())

        page_after_leave = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(page_after_leave, "Casual Leave: Family function")

        # Mark another day as Weekly Off (use day2 if different, else create a second employee)
        target_emp = emp if day2 != day1 else Employee.objects.create(
            device_user_id="602", name="Meera", shift=shift, join_date=day1 - dt.timedelta(days=5)
        )
        resp2 = self.client.post(reverse("employees:mark_day", args=[target_emp.pk]), {
            "date": day2.isoformat(),
            "action": "weekly_off",
            "note": "Compensatory off",
        })
        self.assertRedirects(resp2, reverse("employees:detail", args=[target_emp.pk]))
        self.assertTrue(EmployeeWeeklyOff.objects.filter(employee=target_emp, date=day2).exists())
        page_wo = self.client.get(reverse("employees:detail", args=[target_emp.pk]))
        self.assertContains(page_wo, "Weekly off")

    def test_edit_weekly_off_to_leave_and_working_day(self):
        from attendance.engine import compute_attendance
        from attendance.models import AttendanceLog, EmployeeWeeklyOff, LeaveRequest, LeaveType, Shift

        # Shift with Sunday (weekday 6) as regular weekly off
        shift = Shift.objects.create(name="General", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="6")
        today = timezone.localdate()
        # Find two Sundays in the past/current range (so they aren't future dates)
        days_since_sun = (today.weekday() - 6) % 7
        sun1 = today - dt.timedelta(days=days_since_sun)
        sun2 = sun1 - dt.timedelta(days=7)
        emp = Employee.objects.create(
            device_user_id="603", name="Kiran", shift=shift, join_date=sun2 - dt.timedelta(days=5)
        )
        lt = LeaveType.objects.create(name="Sick Leave", code="SL")

        # Punch on sun1 (weekly off day with punches is treated as a normal working day)
        tz = timezone.get_current_timezone()
        AttendanceLog.objects.create(
            employee=emp, punch_time=timezone.make_aware(dt.datetime.combine(sun1, dt.time(9, 0)), tz)
        )
        AttendanceLog.objects.create(
            employee=emp, punch_time=timezone.make_aware(dt.datetime.combine(sun1, dt.time(18, 0)), tz)
        )
        before = compute_attendance([emp], sun2, sun1, today=today)[emp.pk]
        self.assertEqual(before[sun2].status, "WO")
        self.assertEqual(before[sun1].status, "P")
        self.assertEqual(before[sun1].off_day, "")
        self.assertEqual(before[sun1].overtime_minutes, 0)

        # Edit sun2 (Weekly Off) -> Leave
        resp = self.client.post(reverse("employees:mark_day", args=[emp.pk]), {
            "date": sun2.isoformat(),
            "action": "leave",
            "leave_type": lt.pk,
            "reason": "Shifted weekly off",
        })
        self.assertRedirects(resp, reverse("employees:detail", args=[emp.pk]))
        self.assertTrue(LeaveRequest.objects.filter(employee=emp, start_date=sun2, status="approved").exists())

        after = compute_attendance([emp], sun2, sun1, today=today)[emp.pk]
        self.assertEqual(after[sun2].status, "L")
        self.assertEqual(after[sun2].code, "SL")
        self.assertEqual(after[sun1].status, "P")
        self.assertEqual(after[sun1].off_day, "")
        self.assertEqual(after[sun1].overtime_minutes, 0)

    def test_employee_photo_upload_display_and_clear(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        emp = Employee.objects.create(device_user_id="701", name="Photo User")
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        resp = self.client.post(reverse("employees:edit", args=[emp.pk]), {
            "name": emp.name,
            "status": emp.status,
            "privilege": emp.privilege,
            "card_number": 0,
            "photo_upload": SimpleUploadedFile("avatar.png", png_bytes, content_type="image/png"),
        })
        self.assertRedirects(resp, reverse("employees:detail", args=[emp.pk]))
        emp.refresh_from_db()
        self.assertEqual(emp.photo_type, "image/png")

        photo_resp = self.client.get(reverse("employees:photo", args=[emp.pk]))
        self.assertEqual(photo_resp.status_code, 200)
        self.assertEqual(photo_resp["Content-Type"], "image/png")
        self.assertEqual(photo_resp.content, png_bytes)

        detail_page = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(detail_page, reverse("employees:photo", args=[emp.pk]))
        list_page = self.client.get(reverse("employees:list"))
        self.assertContains(list_page, reverse("employees:photo", args=[emp.pk]))

        # Clear photo
        self.client.post(reverse("employees:edit", args=[emp.pk]), {
            "name": emp.name,
            "status": emp.status,
            "privilege": emp.privilege,
            "card_number": 0,
            "clear_photo": "on",
        })
        self.assertEqual(self.client.get(reverse("employees:photo", args=[emp.pk])).status_code, 404)

    def test_hr_profile_fields_and_leave_balances_on_detail(self):
        from attendance.models import LeaveRequest, LeaveType

        mgr = Employee.objects.create(device_user_id="710", name="Manager One")
        emp = Employee.objects.create(device_user_id="711", name="Staff One")
        lt = LeaveType.objects.create(name="Casual Leave", code="CL", annual_quota=12, is_paid=True)
        today = timezone.localdate()
        LeaveRequest.objects.create(
            employee=emp, leave_type=lt, start_date=today, end_date=today + dt.timedelta(days=1),
            status=LeaveRequest.STATUS_APPROVED,
        )

        resp = self.client.post(reverse("employees:edit", args=[emp.pk]), {
            "name": emp.name,
            "status": emp.status,
            "privilege": emp.privilege,
            "card_number": 0,
            "reporting_manager": mgr.pk,
            "bank_name": "State Bank",
            "bank_account_number": "1234567890",
            "bank_ifsc": "SBIN0001234",
            "tax_id": "ABCDE1234F",
            "uan_number": "100200300400",
        })
        self.assertRedirects(resp, reverse("employees:detail", args=[emp.pk]))
        detail = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(detail, "Manager One")
        self.assertContains(detail, "State Bank")
        self.assertContains(detail, "ABCDE1234F")
        self.assertContains(detail, f"Leave balances ({today.year})")
        self.assertContains(detail, "Casual Leave")

    def test_letter_templates_issue_pdf_and_document_vault(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Department, Designation, EmployeeDocument, IssuedLetter, LetterTemplate

        dept = Department.objects.create(name="HR")
        desig = Designation.objects.create(name="Coordinator")
        emp = Employee.objects.create(
            device_user_id="720", name="Kavita Rao", department=dept, designation=desig,
            join_date=dt.date(2026, 2, 1),
        )

        # Save Hospital / Organization contact details from Letters & templates hub
        self.client.post(reverse("employees:letter_templates"), {
            "save_letterhead": "1",
            "company_phone": "+91 22 9988 7766",
            "company_email": "hr@sanjivani.org",
            "company_website": "www.sanjivani.org",
            "company_address": "101 Main Road, Virar",
            "signatory_title": "Medical Director",
        })

        # Seed starter templates
        self.client.post(reverse("employees:letter_templates"), {"seed": "1"})
        tpl = LetterTemplate.objects.get(name="Offer Letter")

        # Load issue form with template and submit
        issue_url = reverse("employees:issue_letter", args=[emp.pk])
        form_page = self.client.get(issue_url, {"template": tpl.pk})
        self.assertContains(form_page, "Kavita Rao")

        post_resp = self.client.post(issue_url, {
            "template": tpl.pk,
            "title": "Offer Letter",
            "subject": "Offer - {{ employee.name }}",
            "rendered_body": "Welcome {{ employee.name }} as {{ employee.designation }}.",
            "signatory_name": "Admin",
            "signatory_title": "Director",
            "issued_date": "2026-12-06",
        })
        letter = IssuedLetter.objects.get(employee=emp)
        self.assertRedirects(post_resp, reverse("employees:letter_detail", args=[letter.pk]))
        self.assertEqual(letter.rendered_body, "Welcome Kavita Rao as Coordinator.")

        detail_resp = self.client.get(reverse("employees:letter_detail", args=[letter.pk]))
        self.assertContains(detail_resp, "+91 22 9988 7766")
        self.assertContains(detail_resp, "hr@sanjivani.org")
        self.assertContains(detail_resp, "www.sanjivani.org")
        self.assertContains(detail_resp, "101 Main Road, Virar")

        pdf_resp = self.client.get(reverse("employees:letter_pdf", args=[letter.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
        self.assertIn(b"www.sanjivani.org", pdf_resp.content)

        # Document vault upload, download, delete
        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        self.client.post(reverse("employees:document_upload", args=[emp.pk]), {
            "title": "PAN Card",
            "doc_type": "tax",
            "upload": SimpleUploadedFile("pan.pdf", pdf_bytes, content_type="application/pdf"),
        })
        doc = EmployeeDocument.objects.get(employee=emp, title="PAN Card")
        dl = self.client.get(reverse("employees:document_download", args=[doc.pk]))
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.content, pdf_bytes)

        self.client.post(reverse("employees:document_delete", args=[doc.pk]))
        self.assertFalse(EmployeeDocument.objects.filter(pk=doc.pk).exists())

    def test_company_asset_assignment_and_display(self):
        from .models import CompanyAsset

        emp = Employee.objects.create(device_user_id="730", name="Asset Holder")
        self.client.post(reverse("employees:asset_create"), {
            "asset_tag": "LAP-014",
            "name": "MacBook Air M2",
            "category": "laptop",
            "serial_number": "SN12345",
            "assigned_to": emp.pk,
            "status": CompanyAsset.STATUS_AVAILABLE,
        })
        asset = CompanyAsset.objects.get(asset_tag="LAP-014")
        self.assertEqual(asset.status, CompanyAsset.STATUS_ASSIGNED)

        detail = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(detail, "LAP-014")
        self.assertContains(detail, "MacBook Air M2")

        self.client.post(reverse("employees:asset_delete", args=[asset.pk]))
        self.assertFalse(CompanyAsset.objects.filter(pk=asset.pk).exists())

    def test_insurance_licences_vehicles_and_bgv_crud(self):
        import datetime as dt
        from django.utils import timezone
        from .models import BackgroundCheck, InsurancePolicy, LicenceVehicle

        emp = Employee.objects.create(device_user_id="740", name="Compliance Staff")
        soon = (timezone.localdate() + dt.timedelta(days=10)).isoformat()

        # Insurance create, list, edit, delete
        self.client.post(reverse("employees:insurance_create"), {
            "policy_number": "POL-2026-99",
            "provider": "Star Health",
            "policy_type": "health",
            "employee": emp.pk,
            "coverage_amount": "500000",
            "premium_amount": "12000",
            "expiry_date": soon,
            "status": InsurancePolicy.STATUS_ACTIVE,
        })
        pol = InsurancePolicy.objects.get(policy_number="POL-2026-99")
        self.assertTrue(pol.is_expiring_soon)
        ins_list = self.client.get(reverse("employees:insurance_list") + "?status=expiring")
        self.assertContains(ins_list, "POL-2026-99")
        self.assertContains(ins_list, "Expiring soon")

        # Licence / Vehicle create & filter
        self.client.post(reverse("employees:licence_vehicle_create"), {
            "record_type": LicenceVehicle.RECORD_VEHICLE,
            "title": "Ambulance Van",
            "identifier": "MH-12-AB-1234",
            "employee": emp.pk,
            "issuing_authority": "RTO Pune",
            "expiry_date": soon,
            "status": LicenceVehicle.STATUS_ACTIVE,
        })
        lv = LicenceVehicle.objects.get(identifier="MH-12-AB-1234")
        lv_list = self.client.get(reverse("employees:licence_vehicle_list") + "?type=vehicle")
        self.assertContains(lv_list, "Ambulance Van")

        # Background check create & auto completed_date on verified
        self.client.post(reverse("employees:bgv_create"), {
            "employee": emp.pk,
            "check_type": "criminal",
            "agency": "AuthBridge",
            "reference_no": "BGV-88",
            "requested_date": timezone.localdate().isoformat(),
            "status": BackgroundCheck.STATUS_PENDING,
        })
        chk = BackgroundCheck.objects.get(reference_no="BGV-88")
        self.client.post(reverse("employees:bgv_edit", args=[chk.pk]), {
            "employee": emp.pk,
            "check_type": "criminal",
            "agency": "AuthBridge",
            "reference_no": "BGV-88",
            "requested_date": timezone.localdate().isoformat(),
            "status": BackgroundCheck.STATUS_VERIFIED,
        })
        chk.refresh_from_db()
        self.assertEqual(chk.status, BackgroundCheck.STATUS_VERIFIED)
        self.assertIsNotNone(chk.completed_date)

        # Global search finds insurance & vehicle
        search_resp = self.client.get(reverse("global_search") + "?q=POL-2026-99")
        self.assertContains(search_resp, "POL-2026-99")
        search_resp2 = self.client.get(reverse("global_search") + "?q=MH-12-AB-1234")
        self.assertContains(search_resp2, "Ambulance Van")

        # Email master page renders cleanly
        em_resp = self.client.get(reverse("email_master"))
        self.assertEqual(em_resp.status_code, 200)

        # Deletes
        self.client.post(reverse("employees:insurance_delete", args=[pol.pk]))
        self.client.post(reverse("employees:licence_vehicle_delete", args=[lv.pk]))
        self.client.post(reverse("employees:bgv_delete", args=[chk.pk]))
        self.assertFalse(InsurancePolicy.objects.filter(pk=pol.pk).exists())
        self.assertFalse(LicenceVehicle.objects.filter(pk=lv.pk).exists())
        self.assertFalse(BackgroundCheck.objects.filter(pk=chk.pk).exists())

    def test_recruitment_pipeline_and_hire_to_employee(self):
        from .models import Candidate, JobOpening, Location

        dept = Department.objects.create(name="Nursing")
        loc = Location.objects.create(name="Main Hospital", code="MAIN")

        # Create job opening
        self.client.post(reverse("employees:job_create"), {
            "title": "Staff Nurse",
            "department": dept.pk,
            "location": loc.pk,
            "employment_type": Employee.TYPE_PERMANENT,
            "openings_count": 2,
            "status": JobOpening.STATUS_OPEN,
        })
        job = JobOpening.objects.get(title="Staff Nurse")

        # Add candidate
        self.client.post(reverse("employees:candidate_create"), {
            "job": job.pk,
            "name": "Ananya Verma",
            "email": "ananya@example.com",
            "phone": "9876543210",
            "source": "Referral",
            "stage": Candidate.STAGE_APPLIED,
        })
        cand = Candidate.objects.get(name="Ananya Verma")

        # Move stage to interview
        self.client.post(reverse("employees:candidate_stage", args=[cand.pk]), {
            "stage": Candidate.STAGE_INTERVIEW,
        })
        cand.refresh_from_db()
        self.assertEqual(cand.stage, Candidate.STAGE_INTERVIEW)

        # Global search finds job & candidate
        self.assertContains(self.client.get(reverse("global_search") + "?q=Staff Nurse"), "Staff Nurse")
        self.assertContains(self.client.get(reverse("global_search") + "?q=Ananya"), "Ananya Verma")

        # Hire -> creates Employee and links hired_employee
        hire_resp = self.client.post(reverse("employees:candidate_hire", args=[cand.pk]))
        cand.refresh_from_db()
        self.assertEqual(cand.stage, Candidate.STAGE_HIRED)
        self.assertIsNotNone(cand.hired_employee)
        self.assertEqual(cand.hired_employee.department, dept)
        self.assertEqual(cand.hired_employee.location, loc)
        self.assertRedirects(hire_resp, reverse("employees:edit", args=[cand.hired_employee.pk]))

        # Recruitment list renders help text
        rec_list = self.client.get(reverse("employees:recruitment_list"))
        self.assertContains(rec_list, "How it works:")

        # Clean up candidate & job
        self.client.post(reverse("employees:candidate_delete", args=[cand.pk]))
        self.client.post(reverse("employees:job_delete", args=[job.pk]))
        self.assertFalse(JobOpening.objects.filter(pk=job.pk).exists())

    def test_performance_goals_and_reviews_crud(self):
        from django.utils import timezone
        from .models import PerformanceGoal, PerformanceReview

        emp = Employee.objects.create(device_user_id="760", name="Reviewee")
        mgr = Employee.objects.create(device_user_id="761", name="Reviewer")

        # Goal create (progress=100 auto-completes)
        self.client.post(reverse("employees:goal_create"), {
            "employee": emp.pk,
            "title": "Zero Audit Findings",
            "cycle": "2026 Q4",
            "progress": 100,
            "status": PerformanceGoal.STATUS_IN_PROGRESS,
        })
        goal = PerformanceGoal.objects.get(title="Zero Audit Findings")
        self.assertEqual(goal.status, PerformanceGoal.STATUS_COMPLETED)

        # Review create
        self.client.post(reverse("employees:review_create"), {
            "employee": emp.pk,
            "reviewer": mgr.pk,
            "cycle": "Annual 2026",
            "review_date": timezone.localdate().isoformat(),
            "rating": 5,
            "strengths": "Consistent accuracy",
            "status": PerformanceReview.STATUS_SUBMITTED,
        })
        rev = PerformanceReview.objects.get(employee=emp, cycle="Annual 2026")

        # List & global search
        perf_resp = self.client.get(reverse("employees:performance_list"))
        self.assertContains(perf_resp, "Zero Audit Findings")
        self.assertContains(perf_resp, "How it works:")
        self.assertContains(self.client.get(reverse("global_search") + "?q=Zero Audit"), "Zero Audit Findings")

        # Delete
        self.client.post(reverse("employees:goal_delete", args=[goal.pk]))
        self.client.post(reverse("employees:review_delete", args=[rev.pk]))
        self.assertFalse(PerformanceGoal.objects.filter(pk=goal.pk).exists())
        self.assertFalse(PerformanceReview.objects.filter(pk=rev.pk).exists())

    def test_meetings_and_engagement_crud(self):
        import datetime as dt
        from django.utils import timezone
        from .models import Announcement, Location, Meeting

        loc = Location.objects.create(name="City Clinic", code="CITY")
        emp = Employee.objects.create(device_user_id="770", name="Organizer", location=loc)

        # Schedule meeting
        when = (timezone.now() + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        self.client.post(reverse("employees:meeting_create"), {
            "title": "Monthly Safety Briefing",
            "meeting_type": "training",
            "location": loc.pk,
            "organizer": emp.pk,
            "attendees": [emp.pk],
            "scheduled_at": when,
            "duration_minutes": 45,
            "room_or_link": "Hall B",
            "status": Meeting.STATUS_SCHEDULED,
        })
        m = Meeting.objects.get(title="Monthly Safety Briefing")

        # Publish announcement
        self.client.post(reverse("employees:announcement_create"), {
            "title": "Annual Health Camp",
            "category": "event",
            "location": loc.pk,
            "publish_date": timezone.localdate().isoformat(),
            "message": "Free checkup for staff this Saturday.",
            "pinned": True,
            "is_active": True,
        })
        a = Announcement.objects.get(title="Annual Health Camp")

        # Help text & search
        m_list = self.client.get(reverse("employees:meetings_list"))
        self.assertContains(m_list, "Monthly Safety Briefing")
        self.assertContains(m_list, "How it works:")

        e_list = self.client.get(reverse("employees:engagement_list"))
        self.assertContains(e_list, "Annual Health Camp")
        self.assertContains(e_list, "How it works:")

        self.assertContains(self.client.get(reverse("global_search") + "?q=Safety Briefing"), "Monthly Safety Briefing")
        self.assertContains(self.client.get(reverse("global_search") + "?q=Health Camp"), "Annual Health Camp")

        # Delete
        self.client.post(reverse("employees:meeting_delete", args=[m.pk]))
        self.client.post(reverse("employees:announcement_delete", args=[a.pk]))
        self.assertFalse(Meeting.objects.filter(pk=m.pk).exists())
        self.assertFalse(Announcement.objects.filter(pk=a.pk).exists())

    def test_meeting_attendees_and_email_schedule_or_minutes(self):
        import datetime as dt
        from django.core import mail
        from django.test import override_settings
        from django.utils import timezone
        from .models import Meeting

        e1 = Employee.objects.create(device_user_id="810", name="Dr. Rao", email="rao@example.com")
        e2 = Employee.objects.create(device_user_id="811", name="Nurse Meera", email="")
        when = (timezone.now() + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")

        form_page = self.client.get(reverse("employees:meeting_create"))
        self.assertContains(form_page, "Dr. Rao")
        self.assertContains(form_page, "No email")

        self.client.post(reverse("employees:meeting_create"), {
            "title": "Ward Review",
            "meeting_type": "review",
            "organizer": e1.pk,
            "attendees": [e1.pk, e2.pk],
            "scheduled_at": when,
            "duration_minutes": 30,
            "room_or_link": "Conference Room A",
            "minutes": "Action: update night shift roster.",
            "status": Meeting.STATUS_SCHEDULED,
        })
        m = Meeting.objects.get(title="Ward Review")
        self.assertEqual(m.attendees.count(), 2)

        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            r1 = self.client.post(reverse("employees:meeting_email", args=[m.pk]), {"kind": "schedule"}, follow=True)
            self.assertContains(r1, "Emailed meeting schedule to 1 attendee(s)")
            self.assertIn("Meeting Invite: Ward Review", mail.outbox[0].subject)
            self.assertEqual(mail.outbox[0].to, ["rao@example.com"])

            r2 = self.client.post(reverse("employees:meeting_email", args=[m.pk]), {"kind": "minutes"}, follow=True)
            self.assertContains(r2, "Emailed meeting minutes to 1 attendee(s)")
            self.assertIn("Meeting Minutes: Ward Review", mail.outbox[1].subject)
            self.assertIn("update night shift roster", mail.outbox[1].body)

    def test_offboarding_onboarding_reports_helpdesk_and_selfservice(self):
        from django.contrib.auth import get_user_model
        from payroll.models import EmployeeLoan
        from .models import CompanyAsset, HelpdeskTicket, IssuedLetter

        User = get_user_model()
        emp_user = User.objects.create_user("staff_emp", "", "Pass12345", is_staff=False)
        emp = Employee.objects.create(
            device_user_id="780", name="Exit Staff",
            status=Employee.STATUS_INACTIVE, bank_account_number="123456", tax_id="ABCDE1234F",
        )
        CompanyAsset.objects.create(asset_tag="ID-780", name="Badge", assigned_to=emp, status=CompanyAsset.STATUS_ASSIGNED)
        EmployeeLoan.objects.create(employee=emp, title="Advance", total_amount=5000, monthly_emi=1000, remaining_amount=3000, start_month=timezone.localdate().replace(day=1))

        # Detail shows Onboarding checklist & Offboarding F&F clearance flags
        detail = self.client.get(reverse("employees:detail", args=[emp.pk]))
        self.assertContains(detail, "Offboarding &amp; F&amp;F Clearance")
        self.assertContains(detail, "ID-780")
        self.assertContains(detail, "Onboarding checklist")

        # Reports Hub + Excel export
        rep = self.client.get(reverse("employees:reports_hub"))
        self.assertContains(rep, "Headcount by Branch")
        self.assertContains(rep, "How it works:")
        xlsx_resp = self.client.get(reverse("employees:reports_hub") + "?export=headcount")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])

        # Helpdesk CRUD (staff)
        emp_active = Employee.objects.create(device_user_id="781", name="Active Requester", user=emp_user, status=Employee.STATUS_ACTIVE)
        CompanyAsset.objects.create(asset_tag="LAP-781", name="Laptop", assigned_to=emp_active, status=CompanyAsset.STATUS_ASSIGNED)
        letter = IssuedLetter.objects.create(employee=emp_active, title="Offer Letter", rendered_body="Welcome")
        self.client.post(reverse("employees:helpdesk_create"), {
            "employee": emp_active.pk, "title": "ID Card Replacement", "category": "facilities", "priority": "high", "status": "open",
        })
        HelpdeskTicket.objects.get(title="ID Card Replacement")
        self.assertContains(self.client.get(reverse("employees:helpdesk_list")), "ID Card Replacement")
        self.assertContains(self.client.get(reverse("global_search") + "?q=ID Card"), "ID Card Replacement")

        # Employee self-service records, letter PDF, and helpdesk
        self.client.force_login(emp_user)
        rec_resp = self.client.get(reverse("selfservice:records"))
        self.assertContains(rec_resp, "Offer Letter")
        self.assertContains(rec_resp, "LAP-781")
        pdf_resp = self.client.get(reverse("selfservice:letter_pdf", args=[letter.pk]))
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.client.post(reverse("selfservice:helpdesk"), {
            "title": "Payslip Query", "category": "payroll", "priority": "medium", "description": "Need May copy",
        })
        hd_resp = self.client.get(reverse("selfservice:helpdesk"))
        self.assertContains(hd_resp, "Payslip Query")

    def test_insurance_hub_enrollments_claims_and_settings(self):
        import datetime as dt
        from django.contrib.auth import get_user_model
        from .models import InsuranceClaim, InsuranceEnrollment, InsurancePolicy, InsuranceSettings

        User = get_user_model()
        emp_user = User.objects.create_user("ins_emp", "", "Pass12345", is_staff=False)
        emp = Employee.objects.create(device_user_id="790", name="Insured Staff", user=emp_user, status=Employee.STATUS_ACTIVE)
        pol = InsurancePolicy.objects.create(
            policy_number="GRP-2026-1", provider="HDFC ERGO", policy_type="health",
            expiry_date=timezone.localdate() + dt.timedelta(days=120), status=InsurancePolicy.STATUS_ACTIVE,
        )

        # Save Insurance Settings
        self.client.post(reverse("employees:insurance_list") + "?tab=settings", {
            "employees_view_documents": "on",
            "employees_manage_dependents": "on",
            "employees_manage_nominees": "on",
            "employees_submit_claims": "on",
            "payroll_deduction_name": "Health Cover",
        })
        cfg = InsuranceSettings.get()
        self.assertTrue(cfg.employees_manage_dependents)
        self.assertEqual(cfg.payroll_deduction_name, "Health Cover")

        # Enroll employee & add claim
        self.client.post(reverse("employees:enrollment_create"), {
            "policy": pol.pk, "employee": emp.pk, "member_id": "MEM-790",
            "enrolled_date": timezone.localdate().isoformat(), "employee_premium_monthly": "450.00",
            "dependents": "Spouse", "nominees": "Spouse 100%", "status": InsuranceEnrollment.STATUS_ACTIVE,
        })
        self.assertTrue(InsuranceEnrollment.objects.filter(policy=pol, employee=emp).exists())

        for t in ("dashboard", "policies", "enrollments", "claims", "premiums", "renewals", "reports", "settings"):
            resp = self.client.get(reverse("employees:insurance_list") + f"?tab={t}")
            self.assertEqual(resp.status_code, 200)

        xlsx = self.client.get(reverse("employees:insurance_list") + "?tab=reports&export=xlsx")
        self.assertIn("spreadsheetml", xlsx["Content-Type"])

        # Self-service claim submission
        self.client.force_login(emp_user)
        self.client.post(reverse("selfservice:records"), {
            "action": "submit_claim", "policy": pol.pk,
            "claim_date": timezone.localdate().isoformat(), "claim_amount": "15000.00", "reason": "Hospitalization",
        })
        self.assertTrue(InsuranceClaim.objects.filter(employee=emp, reason="Hospitalization").exists())

    def test_migrate_employee_device_id(self):
        from attendance.models import AttendanceLog, LeaveRequest, LeaveType
        from core.models import ActivityLog
        from devices.models import Device, DeviceJob, DeviceRemoval
        from .models import FingerprintTemplate, RemovedDeviceUser

        temp_dev = Device.objects.create(name="Temp Gate", ip_address="10.0.0.10", port=4370)
        perm_dev = Device.objects.create(name="Perm Gate", ip_address="10.0.0.11", port=4370)

        temp_emp = Employee.objects.create(
            device_user_id="105", name="Aarav Temp", employment_type=Employee.TYPE_TEMPORARY
        )
        old_punch = AttendanceLog.objects.create(
            employee=temp_emp, device=temp_dev, device_user_id="105",
            punch_time=timezone.now() - dt.timedelta(days=5), punch_state=0,
        )

        # Auto-imported placeholder on Permanent machine with new ID 505
        placeholder = Employee.objects.create(device_user_id="505", name="505")
        new_punch = AttendanceLog.objects.create(
            employee=placeholder, device=perm_dev, device_user_id="505",
            punch_time=timezone.now() - dt.timedelta(hours=2), punch_state=0,
        )
        FingerprintTemplate.objects.create(
            employee=placeholder, finger_index=1, valid=1, template=b"tpl505", size=6, source_device=perm_dev
        )

        # Another real employee with leave history cannot be overwritten
        real_other = Employee.objects.create(device_user_id="999", name="Real Staff")
        lt = LeaveType.objects.create(name="CL", code="CL")
        LeaveRequest.objects.create(
            employee=real_other, leave_type=lt,
            start_date=timezone.localdate(), end_date=timezone.localdate(),
            status=LeaveRequest.STATUS_APPROVED,
        )
        self.client.post(reverse("employees:migrate_id", args=[temp_emp.pk]), {
            "new_device_user_id": "999",
            "employment_type": Employee.TYPE_PERMANENT,
        })
        temp_emp.refresh_from_db()
        self.assertEqual(temp_emp.device_user_id, "105")

        # Valid migration merges placeholder punches & fingerprints, updates type & devices, queues removal
        resp = self.client.post(reverse("employees:migrate_id", args=[temp_emp.pk]), {
            "new_device_user_id": "505",
            "employment_type": Employee.TYPE_PERMANENT,
            "target_devices": [perm_dev.pk],
            "remove_from_devices": [temp_dev.pk],
        })
        self.assertRedirects(resp, reverse("employees:detail", args=[temp_emp.pk]))

        temp_emp.refresh_from_db()
        self.assertEqual(temp_emp.device_user_id, "505")
        self.assertEqual(temp_emp.employment_type, Employee.TYPE_PERMANENT)
        self.assertEqual(temp_emp.promoted_date, timezone.localdate())
        self.assertFalse(temp_emp.sync_to_all_devices)
        self.assertEqual(list(temp_emp.devices.values_list("pk", flat=True)), [perm_dev.pk])
        self.assertFalse(Employee.objects.filter(pk=placeholder.pk).exists())

        old_punch.refresh_from_db()
        new_punch.refresh_from_db()
        self.assertEqual(old_punch.employee_id, temp_emp.pk)
        self.assertEqual(new_punch.employee_id, temp_emp.pk)
        self.assertTrue(temp_emp.fingerprints.filter(finger_index=1).exists())

        rem = RemovedDeviceUser.objects.get(device_user_id="105")
        self.assertTrue(DeviceRemoval.objects.filter(removed=rem, device=temp_dev, status="pending").exists())
        self.assertTrue(DeviceJob.objects.filter(job_type=DeviceJob.TYPE_REMOVE_USERS).exists())
        self.assertTrue(DeviceJob.objects.filter(job_type=DeviceJob.TYPE_PUSH_EMPLOYEE, employee=temp_emp).exists())
        self.assertTrue(ActivityLog.objects.filter(action="Employee device ID migrated", details__contains="105 -> 505").exists())

    def test_employee_detail_prev_next_by_id_and_fullscreen(self):
        e2 = Employee.objects.create(device_user_id="2", name="Emp Two")
        e10 = Employee.objects.create(device_user_id="10", name="Emp Ten")
        e1 = Employee.objects.create(device_user_id="1", name="Emp One")

        resp = self.client.get(reverse("employees:detail", args=[e2.pk]) + "?month=2026-12")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "monthFullscreenBtn")
        self.assertContains(resp, f"{reverse('employees:detail', args=[e1.pk])}?month=2026-12")
        self.assertContains(resp, f"{reverse('employees:detail', args=[e10.pk])}?month=2026-12")
