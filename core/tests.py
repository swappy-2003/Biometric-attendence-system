import datetime as dt

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceLog, Shift
from employees.models import Employee

from .models import SystemSetting
from .timefmt import fmt_datetime, fmt_time, reset_cache


def set_format(value):
    s = SystemSetting.get()
    s.time_format = value
    s.save()


class TimeFormatTests(TestCase):
    def tearDown(self):
        reset_cache()

    def test_24_hour_default(self):
        self.assertEqual(fmt_time(dt.time(18, 5)), "18:05")
        self.assertEqual(fmt_time(dt.datetime(2026, 10, 1, 9, 4, 7), seconds=True), "09:04:07")

    def test_12_hour(self):
        set_format("12")
        cases = {dt.time(0, 5): "12:05 AM", dt.time(9, 4): "9:04 AM", dt.time(12, 0): "12:00 PM", dt.time(18, 5): "6:05 PM"}
        for value, expected in cases.items():
            self.assertEqual(fmt_time(value), expected)
        self.assertEqual(fmt_time(dt.datetime(2026, 10, 1, 23, 59, 30), seconds=True), "11:59:30 PM")
        self.assertEqual(fmt_datetime(dt.datetime(2026, 10, 1, 18, 5), "d M Y"), "01 Oct 2026 6:05 PM")
        self.assertEqual(fmt_time(None), "")

    def test_pages_follow_setting(self):
        admin = get_user_model().objects.create_superuser("a", "", "pw123456")
        self.client.force_login(admin)
        shift = Shift.objects.create(name="Day", start_time=dt.time(9), end_time=dt.time(18), weekly_offs="")
        s = SystemSetting.get()
        s.default_shift = shift
        s.auto_shift_detection = False
        s.save()
        emp = Employee.objects.create(device_user_id="1", name="Asha", join_date=timezone.localdate() - dt.timedelta(days=3))
        AttendanceLog.objects.create(employee=emp, device_user_id="1", source="manual",
                                     punch_time=timezone.make_aware(dt.datetime.combine(timezone.localdate(), dt.time(14, 30))))
        page = self.client.get(reverse("attendance:list"))
        self.assertContains(page, ">14:30<")
        self.assertContains(page, "09:00–18:00")
        set_format("12")
        page = self.client.get(reverse("attendance:list"))
        self.assertContains(page, "2:30 PM")
        self.assertContains(page, "9:00 AM–6:00 PM")
        self.assertNotContains(page, ">14:30<")
        feed = self.client.get(reverse("live_feed")).json()
        self.assertEqual(feed["punches"][0]["time"], "2:30:00 PM")
        self.assertContains(self.client.get(reverse("shift_list")), "6:00 PM")
        self.assertContains(self.client.get(reverse("live_monitor")), 'data-12h="1"')

    def test_setting_saved_from_settings_page(self):
        admin = get_user_model().objects.create_superuser("a", "", "pw123456")
        self.client.force_login(admin)
        form = self.client.get(reverse("settings")).context["form"]
        data = {k: v for k, v in form.initial.items() if v is not None and not isinstance(v, bool)}
        data.update({k: "on" for k, v in form.initial.items() if v is True})
        data["time_format"] = "12"
        self.client.post(reverse("settings"), data)
        self.assertEqual(SystemSetting.get().time_format, "12")
        self.assertEqual(fmt_time(dt.time(13, 0)), "1:00 PM")

    def test_theme_color_and_company_logo_in_settings(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        admin = get_user_model().objects.create_superuser("a", "", "pw123456")
        self.client.force_login(admin)
        form = self.client.get(reverse("settings")).context["form"]
        data = {k: v for k, v in form.initial.items() if v is not None and not isinstance(v, bool)}
        data.update({k: "on" for k, v in form.initial.items() if v is True})
        data["theme_color"] = "#2563eb"
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        data["logo_upload"] = SimpleUploadedFile("logo.png", png_bytes, content_type="image/png")

        resp = self.client.post(reverse("settings"), data)
        self.assertRedirects(resp, reverse("settings"))
        s = SystemSetting.get()
        self.assertEqual(s.theme_color, "#2563eb")
        self.assertEqual(s.company_logo_type, "image/png")

        logo_resp = self.client.get(reverse("company_logo"))
        self.assertEqual(logo_resp.status_code, 200)
        self.assertEqual(logo_resp["Content-Type"], "image/png")
        self.assertEqual(logo_resp.content, png_bytes)

        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, "--brand:#2563eb")
        self.assertContains(dash, reverse("company_logo"))

        # Clear logo
        data.pop("logo_upload")
        data["clear_logo"] = "on"
        self.client.post(reverse("settings"), data)
        self.assertEqual(self.client.get(reverse("company_logo")).status_code, 404)

    def test_staff_roles_assignment(self):
        from .decorators import get_staff_role
        from .models import StaffProfile

        admin = get_user_model().objects.create_superuser("super1", "", "pw123456")
        hr_user = get_user_model().objects.create_user("hr1", "", "pw123456", is_staff=True)
        self.client.force_login(admin)
        resp = self.client.post(reverse("staff_roles"), {
            "user_id": hr_user.pk,
            "role": StaffProfile.ROLE_HR,
            "department": "",
        })
        self.assertRedirects(resp, reverse("staff_roles"))
        self.assertEqual(get_staff_role(hr_user), StaffProfile.ROLE_HR)

    def test_smtp_settings_preserve_password_and_test_email(self):
        from django.core import mail

        admin = get_user_model().objects.create_superuser("smtpadmin", "", "pw123456")
        self.client.force_login(admin)
        form = self.client.get(reverse("settings")).context["form"]
        data = {k: v for k, v in form.initial.items() if v is not None and not isinstance(v, bool)}
        data.update({k: "on" for k, v in form.initial.items() if v is True})
        data["smtp_host"] = "smtp.hostinger.com"
        data["smtp_port"] = 465
        data["smtp_security"] = SystemSetting.SMTP_SSL
        data["smtp_username"] = "hr@sanjivanihospital.com"
        data["smtp_password"] = "secret-pass"
        self.client.post(reverse("settings"), data)

        s = SystemSetting.get()
        self.assertEqual(s.smtp_host, "smtp.hostinger.com")
        self.assertEqual(s.smtp_password, "secret-pass")

        # Saving again with blank smtp_password keeps the saved password
        data["smtp_password"] = ""
        self.client.post(reverse("settings"), data)
        self.assertEqual(SystemSetting.get().smtp_password, "secret-pass")

        # Test email endpoint sends via outbox
        mail.outbox.clear()
        resp = self.client.post(reverse("settings_test_email"), {"test_to": "test@example.com"})
        self.assertRedirects(resp, reverse("settings"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["test@example.com"])

    def test_email_master_aliases_and_default_cc_bcc(self):
        from django.core import mail
        from .mailer import send_portal_email
        from .models import EmailContact

        admin = get_user_model().objects.create_superuser("aliasadmin", "", "pw123456")
        self.client.force_login(admin)

        self.client.post(reverse("email_master"), {"alias": "HR", "name": "HR Desk", "email": "hr@sanjivanihospital.com"})
        self.client.post(reverse("email_master"), {"alias": "director", "name": "Director", "email": "director@sanjivanihospital.com"})
        self.client.post(reverse("email_master"), {"alias": "audit", "name": "Audit", "email": "audit@sanjivanihospital.com"})
        self.assertTrue(EmailContact.objects.filter(alias="hr").exists())

        s = SystemSetting.get()
        s.default_email_to = "hr"
        s.default_email_cc = "director"
        s.default_email_bcc = "audit, backup@sanjivanihospital.com"
        s.save()

        mail.outbox.clear()
        send_portal_email("Daily Attendance", "Attached", to="hr")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["hr@sanjivanihospital.com"])
        self.assertEqual(mail.outbox[0].cc, ["director@sanjivanihospital.com"])
        self.assertEqual(mail.outbox[0].bcc, ["audit@sanjivanihospital.com", "backup@sanjivanihospital.com"])

    def test_branch_switcher_global_search_and_notifications(self):
        from employees.models import Location

        admin = get_user_model().objects.create_superuser("phase6admin", "", "pw123456")
        self.client.force_login(admin)

        virar = Location.objects.create(name="Virar Main")
        vasai = Location.objects.create(name="Vasai Clinic")
        Employee.objects.create(device_user_id="951", name="Virar Staff", location=virar)
        Employee.objects.create(device_user_id="952", name="Vasai Staff", location=vasai)

        # All branches -> 2 employees
        self.assertEqual(self.client.get(reverse("dashboard")).context["total_employees"], 2)

        # Switch to Virar -> dashboard & employee list show only Virar
        self.client.get(reverse("switch_branch"), {"location": virar.pk})
        self.assertEqual(self.client.get(reverse("dashboard")).context["total_employees"], 1)
        emp_list = self.client.get(reverse("employees:list"))
        self.assertContains(emp_list, "Virar Staff")
        self.assertNotContains(emp_list, "Vasai Staff")

        # Switch back to All Branches
        self.client.get(reverse("switch_branch"), {"location": ""})
        self.assertEqual(self.client.get(reverse("dashboard")).context["total_employees"], 2)

        # Global search finds employee and page
        res = self.client.get(reverse("global_search"), {"q": "Virar"}).json()
        titles = [r["title"] for r in res["results"]]
        self.assertIn("Virar Staff", titles)


class PerPageTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("a", "", "pw123456"))
        Employee.objects.bulk_create([Employee(device_user_id=str(1000 + i), name=f"Emp {i:03d}") for i in range(60)])

    def rows(self, **params):
        return len(self.client.get(reverse("employees:list"), params).context["page"].object_list)

    def test_default_choice_remembered_and_all(self):
        self.assertEqual(self.rows(), 50)
        page = self.client.get(reverse("employees:list"))
        self.assertContains(page, "per page")
        self.assertContains(page, "Showing <strong>1–50</strong> of <strong>60</strong>")
        self.assertEqual(self.rows(per_page=25), 25)
        self.assertEqual(self.rows(), 25)                 # remembered for this list
        self.assertEqual(self.rows(per_page="all"), 60)
        self.assertEqual(self.rows(per_page="7"), 60)     # invalid value ignored, keeps last choice
        self.assertEqual(len(self.client.get(reverse("devices:jobs")).context["page"].object_list), 0)

    def test_all_is_capped_for_huge_lists(self):
        emp = Employee.objects.first()
        now = timezone.now()
        AttendanceLog.objects.bulk_create([AttendanceLog(employee=emp, device_user_id=emp.device_user_id, source="manual",
                                                         punch_time=now - dt.timedelta(minutes=i)) for i in range(2100)])
        page = self.client.get(reverse("attendance:logs"), {"per_page": "all", "from": "2000-01-01"}).context["page"]
        self.assertEqual(len(page.object_list), 500)
        self.assertFalse(page.allow_all)

    def test_each_list_remembers_its_own_size(self):
        self.rows(per_page=25)
        page = self.client.get(reverse("attendance:list")).context["page"]
        self.assertEqual(page.per_page_value, 100)


class DesktopNavigationAndFaviconTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_superuser("a", "", "pw123456"))

    def test_back_and_refresh_only_in_the_local_desktop_window(self):
        from django.test import override_settings
        with override_settings(DESKTOP_MODE=True):
            page = self.client.get(reverse("dashboard"), REMOTE_ADDR="127.0.0.1")
            self.assertContains(page, 'data-nav="back"')
            self.assertContains(page, 'data-nav="reload"')
            remote = self.client.get(reverse("dashboard"), REMOTE_ADDR="192.168.1.50")  # another office PC with a normal browser
            self.assertNotContains(remote, 'data-nav="back"')


class DashboardCelebrationsTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("a", "", "pw123456"))

    def test_upcoming_birthdays_and_anniversaries(self):
        today = timezone.localdate()
        bday_today = Employee.objects.create(
            device_user_id="1", name="Asha Verma",
            birthday=today.replace(year=today.year - 28) if not (today.month == 2 and today.day == 29) else dt.date(1996, 2, 29),
        )
        soon = today + dt.timedelta(days=10)
        Employee.objects.create(
            device_user_id="2", name="Ravi Kumar",
            birthday=soon.replace(year=soon.year - 30) if not (soon.month == 2 and soon.day == 29) else dt.date(1996, 2, 29),
            join_date=soon.replace(year=soon.year - 3) if not (soon.month == 2 and soon.day == 29) else dt.date(2020, 2, 29),
        )
        far = today + dt.timedelta(days=45)
        Employee.objects.create(
            device_user_id="3", name="Far Away",
            birthday=far.replace(year=far.year - 25) if not (far.month == 2 and far.day == 29) else dt.date(1996, 2, 29),
        )
        # Joined today = 0 years, should not show as an anniversary
        Employee.objects.create(device_user_id="4", name="New Joiner", join_date=today)

        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, "Upcoming birthdays")
        self.assertContains(resp, "Work anniversaries")
        self.assertEqual([x["employee"] for x in resp.context["upcoming_birthdays"]], [bday_today, Employee.objects.get(device_user_id="2")])
        anniv = resp.context["upcoming_anniversaries"]
        self.assertEqual(len(anniv), 1)
        self.assertEqual(anniv[0]["employee"].name, "Ravi Kumar")
        self.assertEqual(anniv[0]["years"], 3)

    def test_dashboard_lists_unknown_ids_with_register_link(self):
        AttendanceLog.objects.create(employee=None, device_user_id="77", source="manual", punch_time=timezone.now())
        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, "Unlinked device IDs (1)")
        self.assertContains(resp, "ID 77")
        self.assertContains(resp, reverse("employees:create") + "?device_user_id=77")
        self.assertNotContains(self.client.get(reverse("dashboard"), REMOTE_ADDR="127.0.0.1"), 'data-nav="back"')  # server install

    def test_favicon(self):
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "img/favicon-32.png")
        self.assertNotContains(page, 'href="data:,"')
        r = self.client.get("/favicon.ico")
        self.assertEqual(r.status_code, 301)
        self.assertTrue(r["Location"].endswith("img/favicon-32.png"))

    def test_dashboard_filters_and_in_office_card(self):
        from employees.models import Department
        nur = Department.objects.create(name="Nursing")
        lab = Department.objects.create(name="Laboratory")
        e1 = Employee.objects.create(device_user_id="201", name="Nurse A", department=nur, employment_type="permanent")
        Employee.objects.create(device_user_id="202", name="Tech B", department=lab, employment_type="temporary")
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.context["total_employees"], 2)
        self.assertContains(resp, "In office now")
        self.assertContains(resp, "status=in_office")

        by_dept = self.client.get(reverse("dashboard"), {"department": nur.pk})
        self.assertEqual(by_dept.context["total_employees"], 1)
        self.assertContains(by_dept, f"status=in_office&department={nur.pk}")
        self.assertContains(by_dept, f'data-live-feed="{reverse("live_feed")}?department={nur.pk}"')

        by_type = self.client.get(reverse("dashboard"), {"employment_type": "temporary"})
        self.assertEqual(by_type.context["total_employees"], 1)
        self.assertContains(by_type, f'data-live-feed="{reverse("live_feed")}?employment_type=temporary"')

        feed_dept = self.client.get(reverse("live_feed"), {"department": nur.pk}).json()
        self.assertEqual(feed_dept["counts"]["total"], 1)
        feed_both = self.client.get(reverse("live_feed"), {"department": nur.pk, "employment_type": "temporary"}).json()
        self.assertEqual(feed_both["counts"]["total"], 0)

    def test_live_feed_debounces_repeat_punches(self):
        emp = Employee.objects.create(device_user_id="301", name="Double Tapper")
        today = timezone.localdate()
        t_in = timezone.make_aware(dt.datetime.combine(today, dt.time(9, 0, 0)))
        t_out1 = timezone.make_aware(dt.datetime.combine(today, dt.time(18, 0, 0)))
        t_out2 = timezone.make_aware(dt.datetime.combine(today, dt.time(18, 0, 5)))
        AttendanceLog.objects.create(employee=emp, device_user_id="301", source="live", punch_time=t_in)
        p_out1 = AttendanceLog.objects.create(employee=emp, device_user_id="301", source="live", punch_time=t_out1)

        feed1 = self.client.get(reverse("live_feed")).json()
        self.assertEqual(len(feed1["punches"]), 2)
        cursor = feed1["cursor"]
        self.assertEqual(cursor, p_out1.pk)

        # Double-tap 5 seconds later should be suppressed on incremental poll and initial load.
        p_out2 = AttendanceLog.objects.create(employee=emp, device_user_id="301", source="live", punch_time=t_out2)
        feed2 = self.client.get(reverse("live_feed"), {"after": cursor}).json()
        self.assertEqual(feed2["punches"], [])
        self.assertEqual(feed2["cursor"], p_out2.pk)

        feed_full = self.client.get(reverse("live_feed")).json()
        self.assertEqual(len(feed_full["punches"]), 2)

    def test_staff_roles_create_user(self):
        from django.contrib.auth import get_user_model
        from employees.models import Department
        from .models import StaffProfile

        User = get_user_model()
        dept = Department.objects.create(name="Accounts")
        resp = self.client.post(reverse("staff_roles"), {
            "action": "create_user",
            "username": "payroll_riya",
            "email": "riya@hospital.com",
            "password": "Pass12345",
            "role": StaffProfile.ROLE_PAYROLL,
            "department": dept.pk,
        }, follow=True)
        self.assertContains(resp, "payroll_riya")
        u = User.objects.get(username="payroll_riya")
        self.assertTrue(u.is_staff)
        self.assertFalse(u.is_superuser)
        self.assertEqual(u.staff_profile.role, StaffProfile.ROLE_PAYROLL)

    def test_readonly_role_can_view_and_export_reports_but_cannot_edit(self):
        from django.contrib.auth import get_user_model
        from .models import StaffProfile

        User = get_user_model()
        self.client.post(reverse("staff_roles"), {
            "action": "create_user",
            "username": "auditor_ro",
            "email": "auditor@hospital.com",
            "password": "Pass12345",
            "role": StaffProfile.ROLE_READONLY,
        })
        ro_user = User.objects.get(username="auditor_ro")
        self.client.force_login(ro_user)

        # Dashboard redirects straight to Reports Hub
        dash = self.client.get(reverse("dashboard"))
        self.assertRedirects(dash, reverse("employees:reports_hub"))

        # Can view reports and export Excel
        for url in (
            reverse("employees:reports_hub"),
            reverse("attendance:daily"),
            reverse("attendance:monthly"),
            reverse("attendance:exceptions"),
            reverse("employees:list"),
            reverse("payroll:run_list"),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        self.assertNotContains(self.client.get(reverse("employees:list")), "Register employee")
        self.assertNotContains(self.client.get(reverse("payroll:run_list")), "Generate monthly payroll")

        xlsx = self.client.get(reverse("employees:list") + "?export=xlsx")
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn("spreadsheetml", xlsx["Content-Type"])

        # Cannot access edit/create/settings/devices pages or POST changes
        for blocked in (
            reverse("employees:create"),
            reverse("settings"),
            reverse("devices:list"),
            reverse("payroll:payslip_template"),
        ):
            self.assertEqual(self.client.get(blocked).status_code, 403, blocked)
        self.assertEqual(self.client.post(reverse("employees:bulk_update"), {"ids": [1]}).status_code, 403)
        self.assertEqual(self.client.post(reverse("attendance:manual_punch"), {}).status_code, 403)

    def test_dashboard_multiple_days_and_custom_range(self):
        r14 = self.client.get(reverse("dashboard") + "?days=14")
        self.assertContains(r14, "Attendance – last 14 days")
        r30 = self.client.get(reverse("dashboard") + "?days=30")
        self.assertContains(r30, "Attendance – last 30 days")
        today = timezone.localdate()
        d_from = (today - dt.timedelta(days=9)).isoformat()
        d_to = today.isoformat()
        rc = self.client.get(reverse("dashboard") + f"?days=custom&from={d_from}&to={d_to}")
        self.assertEqual(rc.status_code, 200)
        self.assertContains(rc, "to")

    def test_user_guide_page(self):
        resp = self.client.get(reverse("user_guide"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Payroll")
        self.assertContains(resp, "Nursing Staff")
        self.assertContains(self.client.get(reverse("global_search") + "?q=User guide"), "User guide")

    def test_send_celebration_wish(self):
        from django.core import mail
        from django.test import override_settings

        emp = Employee.objects.create(device_user_id="399", name="Birthday Star", email="star@example.com")
        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            resp = self.client.post(reverse("send_celebration_wish"), {
                "employee_id": emp.pk, "kind": "birthday",
            }, follow=True)
            # Duplicate same-day wish is prevented
            resp2 = self.client.post(reverse("send_celebration_wish"), {
                "employee_id": emp.pk, "kind": "birthday",
            }, follow=True)
        self.assertContains(resp, "Sent birthday wish email")
        self.assertContains(resp2, "already sent")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Happy Birthday, Birthday Star!", mail.outbox[0].subject)
        self.assertEqual(len(mail.outbox[0].alternatives), 1)
        html_part, mime = mail.outbox[0].alternatives[0]
        self.assertEqual(mime, "text/html")
        self.assertIn("Happy Birthday!", html_part)
        self.assertIn("Celebration Balloons", html_part)
        self.assertNotIn("<svg", html_part)

    def test_celebrations_calendar_and_auto_wishes(self):
        from django.core import mail
        from django.test import override_settings
        from .celebrations import run_auto_celebration_wishes
        from .models import SystemSetting

        today = timezone.localdate()
        bday_with_email = Employee.objects.create(
            device_user_id="401", name="Ishita Bose", email="ishita@example.com",
            birthday=today.replace(year=1996),
        )
        Employee.objects.create(
            device_user_id="402", name="No Email Emp", email="",
            birthday=today.replace(year=1995),
        )
        anniv_emp = Employee.objects.create(
            device_user_id="403", name="Rohan Mehta", email="rohan@example.com",
            join_date=today.replace(year=today.year - 2),
        )

        # Dashboard shows Open all link to celebrations calendar
        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, reverse("celebrations_calendar"))
        self.assertContains(dash, "Open all")
        self.assertContains(dash, "Retirement (58 yrs)")

        from .templatetags.app_tags import wa_link
        self.assertEqual(wa_link("9876543210", "Hi!"), "https://wa.me/919876543210?text=Hi%21")

        # Celebrations calendar renders all & filtered views
        cal = self.client.get(reverse("celebrations_calendar"))
        self.assertEqual(cal.status_code, 200)
        self.assertContains(cal, bday_with_email.name)
        self.assertContains(cal, anniv_emp.name)
        self.assertContains(cal, "Celebrating Today")

        cal_anniv = self.client.get(reverse("celebrations_calendar") + f"?kind=anniversary&month={today.month}")
        self.assertContains(cal_anniv, anniv_emp.name)
        self.assertNotContains(cal_anniv, bday_with_email.name)

        # Promoted to Permanent appears in Anniversaries and Promotions filter + exports
        promo_emp = Employee.objects.create(
            device_user_id="405", name="Vikram Promoted",
            promoted_date=today.replace(year=today.year - 1),
        )
        cal_promo = self.client.get(reverse("celebrations_calendar") + f"?kind=promotion&month={today.month}")
        self.assertContains(cal_promo, promo_emp.name)
        self.assertContains(cal_promo, "Promoted")
        cal_anniv_with_promo = self.client.get(reverse("celebrations_calendar") + f"?kind=anniversary&month={today.month}")
        self.assertContains(cal_anniv_with_promo, promo_emp.name)
        promo_xlsx = self.client.get(reverse("celebrations_calendar") + f"?export=xlsx&kind=promotion&month={today.month}")
        self.assertEqual(promo_xlsx.status_code, 200)
        self.assertIn("spreadsheetml", promo_xlsx["Content-Type"])

        # Month-wise Excel, PDF, and Print export options
        import calendar as _cal
        import io
        from openpyxl import load_workbook

        self.assertContains(cal, "?export=xlsx")
        self.assertContains(cal, "?export=pdf")
        self.assertContains(cal, "window.print()")

        xlsx_resp = self.client.get(reverse("celebrations_calendar") + f"?export=xlsx&kind=birthday&month={today.month}")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])
        self.assertIn(f"birthdays_{_cal.month_abbr[today.month].lower()}.xlsx", xlsx_resp["Content-Disposition"])
        wb = load_workbook(io.BytesIO(xlsx_resp.content))
        ws = wb.active
        sheet_values = [cell.value for row in ws.iter_rows(values_only=False) for cell in row if cell.value is not None]
        self.assertIn(bday_with_email.name, sheet_values)
        self.assertNotIn(anniv_emp.name, sheet_values)

        pdf_resp = self.client.get(reverse("celebrations_calendar") + "?export=pdf&kind=birthday&month=all")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertIn("birthdays_all_months.pdf", pdf_resp["Content-Disposition"])
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-1.4"))
        self.assertIn(bday_with_email.name.encode("latin-1"), pdf_resp.content)
        self.assertNotIn(anniv_emp.name.encode("latin-1"), pdf_resp.content)

        # Automated wish emails send to employees with email and skip those without; deduplicated same day
        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            sent_first = run_auto_celebration_wishes(today=today)
            sent_second = run_auto_celebration_wishes(today=today)
        self.assertEqual(sent_first, 2)
        self.assertEqual(sent_second, 0)
        recipients = {m.to[0] for m in mail.outbox}
        self.assertEqual(recipients, {"ishita@example.com", "rohan@example.com"})

        # Calendar shows "Wished" state after wishes are sent and supports name search
        cal_after = self.client.get(reverse("celebrations_calendar"))
        self.assertContains(cal_after, "Wished")
        cal_search = self.client.get(reverse("celebrations_calendar") + "?q=Ishita")
        self.assertContains(cal_search, bday_with_email.name)
        self.assertNotContains(cal_search, anniv_emp.name)

        # Transient SMTP failure does not mark the day complete so retry succeeds
        from unittest.mock import patch
        tomorrow = today + dt.timedelta(days=1)
        Employee.objects.create(
            device_user_id="404", name="Retry Emp", email="retry@example.com",
            birthday=tomorrow.replace(year=1994),
        )
        cfg = SystemSetting.get()
        cfg.last_celebration_wish_date = None
        cfg.save()
        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            with patch("core.mailer.send_portal_email", side_effect=RuntimeError("SMTP down")):
                self.assertEqual(run_auto_celebration_wishes(today=tomorrow), 0)
            self.assertIsNone(SystemSetting.get().last_celebration_wish_date)
            self.assertEqual(run_auto_celebration_wishes(today=tomorrow), 1)
            self.assertEqual(SystemSetting.get().last_celebration_wish_date, tomorrow)

        # Respects auto_send_celebration_wishes=False
        cfg = SystemSetting.get()
        cfg.auto_send_celebration_wishes = False
        cfg.last_celebration_wish_date = None
        cfg.save()
        mail.outbox.clear()
        with override_settings(EMAIL_HOST="localhost", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.assertEqual(run_auto_celebration_wishes(today=today + dt.timedelta(days=2)), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_upcoming_retirements_58_years(self):
        today = timezone.localdate()
        # Already past 58 (e.g., 59 yrs old)
        past_58 = Employee.objects.create(
            device_user_id="411", name="Senior Due",
            birthday=today.replace(year=today.year - 59),
        )
        # Turning 58 in 20 days
        bday_soon = today + dt.timedelta(days=20)
        try:
            bday_soon_dob = bday_soon.replace(year=bday_soon.year - 58)
        except ValueError:
            bday_soon_dob = bday_soon.replace(year=bday_soon.year - 58, day=28)
        near_58 = Employee.objects.create(
            device_user_id="412", name="Nearing Retirement",
            birthday=bday_soon_dob,
        )
        # Young employee (30 yrs old) should NOT appear
        Employee.objects.create(
            device_user_id="413", name="Young Staff",
            birthday=today.replace(year=today.year - 30),
        )

        resp = self.client.get(reverse("dashboard"))
        retire_emps = [x["employee"] for x in resp.context["upcoming_retirements"]]
        self.assertEqual(retire_emps, [past_58, near_58])
        self.assertContains(resp, "Senior Due")
        self.assertContains(resp, "Nearing Retirement")

    def test_language_switcher_hindi_and_marathi(self):
        r_hi = self.client.get(reverse("switch_language") + "?lang=hi&next=/dashboard/", follow=True)
        self.assertEqual(r_hi.status_code, 200)
        self.assertContains(r_hi, "कर्मचारी")
        self.assertContains(r_hi, "Payroll")  # original English term preserved

        r_mr = self.client.get(reverse("switch_language") + "?lang=mr&next=/dashboard/", follow=True)
        self.assertEqual(r_mr.status_code, 200)
        self.assertContains(r_mr, "हजेरी")
        self.assertContains(r_mr, "Payroll")

        r_en = self.client.get(reverse("switch_language") + "?lang=en&next=/dashboard/", follow=True)
        self.assertContains(r_en, "Active employees")

    def test_punch_speaker_announcements_and_settings(self):
        from unittest import mock
        from attendance.models import AttendanceLog, Shift
        from .models import SystemSetting
        from .speaker import announce_punch, build_punch_announcement, clean_speaker_name

        self.assertEqual(clean_speaker_name("Dr. Priya-Nair!"), "Doctor Priya Nair")

        shift = Shift.objects.create(name="Morning", start_time=dt.time(9, 0), end_time=dt.time(18, 0), grace_in_minutes=15, weekly_offs="")
        emp = Employee.objects.create(device_user_id="410", name="Dr. Aarav Sharma", shift=shift)
        today = dt.date(2026, 10, 14)

        # On-time check-in
        on_time = timezone.make_aware(dt.datetime.combine(today, dt.time(9, 5)))
        AttendanceLog.objects.create(employee=emp, device_user_id="410", punch_time=on_time)
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=0), "Welcome, Doctor Aarav Sharma")

        # Check-out via explicit punch_state=1
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=1), "Goodbye, Doctor Aarav Sharma")

        # Check-out via second punch of the day even when device sends punch_state=0
        out_time = timezone.make_aware(dt.datetime.combine(today, dt.time(18, 5)))
        AttendanceLog.objects.create(employee=emp, device_user_id="410", punch_time=out_time, punch_state=0)
        self.assertEqual(build_punch_announcement(emp, out_time, punch_state=0), "Goodbye, Doctor Aarav Sharma")

        # Birthday check-in adds Happy Birthday greeting
        bday_emp = Employee.objects.create(
            device_user_id="419", name="Kiran Joshi", shift=shift,
            birthday=today.replace(year=1995),
        )
        AttendanceLog.objects.create(employee=bday_emp, device_user_id="419", punch_time=on_time)
        self.assertEqual(build_punch_announcement(bday_emp, on_time, punch_state=0), "Welcome, Kiran Joshi. Happy Birthday!")

        # Late check-in (fresh employee on same shift)
        emp2 = Employee.objects.create(device_user_id="411", name="Meera Pillai", shift=shift)
        late_time = timezone.make_aware(dt.datetime.combine(today, dt.time(9, 45)))
        AttendanceLog.objects.create(employee=emp2, device_user_id="411", punch_time=late_time)
        self.assertEqual(build_punch_announcement(emp2, late_time, punch_state=0), "Welcome, Meera Pillai. You are late.")

        # Backlog guard (>90s) and setting toggle
        cfg = SystemSetting.get()
        cfg.speak_on_punch = True
        cfg.save()
        with mock.patch("core.speaker.enqueue_speech", return_value=True) as mocked:
            self.assertFalse(announce_punch(emp2, timezone.now() - dt.timedelta(minutes=5)))
            self.assertTrue(announce_punch(emp2, timezone.now()))
            mocked.assert_called_once()

        # Hindi & Marathi default announcements
        cfg.speaker_language = "hi"
        cfg.save()
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=0, settings=cfg), "नमस्ते Doctor Aarav Sharma")
        self.assertEqual(build_punch_announcement(emp2, late_time, punch_state=0, settings=cfg), "नमस्ते Meera Pillai, आप देर से आए हैं।")
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=1, settings=cfg), "अलविदा Doctor Aarav Sharma")

        cfg.speaker_language = "mr"
        cfg.save()
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=0, settings=cfg), "नमस्कार Doctor Aarav Sharma")
        self.assertEqual(build_punch_announcement(emp2, late_time, punch_state=0, settings=cfg), "नमस्कार Meera Pillai, तुम्हाला उशीर झाला आहे.")
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=1, settings=cfg), "निरोप Doctor Aarav Sharma")

        # Custom templates override language defaults
        cfg.speaker_welcome_template = "सुस्वागतम {name}!"
        cfg.speaker_late_template = "Attention {name}, please report to HR."
        cfg.speaker_goodbye_template = "Dhanyawad {name}"
        cfg.save()
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=0, settings=cfg), "सुस्वागतम Doctor Aarav Sharma!")
        self.assertEqual(build_punch_announcement(emp2, late_time, punch_state=0, settings=cfg), "Attention Meera Pillai, please report to HR.")
        self.assertEqual(build_punch_announcement(emp, on_time, punch_state=1, settings=cfg), "Dhanyawad Doctor Aarav Sharma")

        # Test speaker button endpoint (configured template & custom message)
        with mock.patch("core.speaker.enqueue_speech", return_value=True) as mocked:
            resp = self.client.post(reverse("settings_test_speaker"), follow=True)
            self.assertContains(resp, "Queued on server speaker")
            mocked.assert_called_with("सुस्वागतम Priya Nair!", lang="mr")

            resp_custom = self.client.post(
                reverse("settings_test_speaker"),
                {"custom_message": "कृपया मीटिंग रूम में आएं"},
                follow=True,
            )
            self.assertContains(resp_custom, "Queued on server speaker")
            mocked.assert_called_with("कृपया मीटिंग रूम में आएं", lang="mr")

            resp_ajax = self.client.post(
                reverse("settings_test_speaker"),
                {"kind": "late", "lang": "hi", "custom_message": "नमस्ते {name}, आप late हैं"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(resp_ajax.status_code, 200)
            self.assertEqual(resp_ajax.json(), {"ok": True, "phrase": "नमस्ते Priya Nair, आप late हैं", "lang": "hi"})
            mocked.assert_called_with("नमस्ते Priya Nair, आप late हैं", lang="hi")

            cfg.speaker_goodbye_template = ""
            cfg.save()
            resp_ajax_default = self.client.post(
                reverse("settings_test_speaker"),
                {"kind": "goodbye", "lang": "mr", "custom_message": ""},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(resp_ajax_default.json(), {"ok": True, "phrase": "निरोप Priya Nair", "lang": "mr"})
            mocked.assert_called_with("निरोप Priya Nair", lang="mr")

        settings_page = self.client.get(reverse("settings"))
        self.assertContains(settings_page, "speaker-preset-btn")
        self.assertContains(settings_page, "speaker-test-btn")
        self.assertContains(settings_page, "Hinglish")

        # Special days & Holiday greetings on check-in
        from attendance.models import Holiday
        from .speaker import get_day_greeting

        self.assertEqual(get_day_greeting(dt.date(2027, 1, 1), "en"), "Happy New Year!")
        self.assertEqual(get_day_greeting(dt.date(2027, 5, 12), "en"), "Happy International Nurses Day!")
        self.assertEqual(get_day_greeting(dt.date(2027, 5, 12), "hi"), "अंतरराष्ट्रीय नर्स दिवस की हार्दिक शुभकामनाएं!")
        self.assertEqual(get_day_greeting(dt.date(2027, 5, 12), "mr"), "जागतिक परिचारिका दिनाच्या हार्दिक शुभेच्छा!")

        Holiday.objects.create(date=dt.date(2026, 11, 8), name="Diwali")
        self.assertEqual(get_day_greeting(dt.date(2026, 11, 8), "en"), "Happy Diwali!")
        self.assertEqual(get_day_greeting(dt.date(2026, 11, 8), "hi"), "दीपावली की हार्दिक शुभकामनाएं!")
        self.assertEqual(get_day_greeting(dt.date(2026, 11, 8), "mr"), "दिवाळीच्या हार्दिक शुभेच्छा!")

        Holiday.objects.create(date=dt.date(2026, 11, 15), name="Foundation Day")
        self.assertEqual(get_day_greeting(dt.date(2026, 11, 15), "en"), "Happy Foundation Day!")

        self.assertEqual(get_day_greeting(dt.date(2027, 2, 19), "mr"), "छत्रपती शिवाजी महाराज जयंतीनिमित्त विनम्र अभिवादन!")
        self.assertEqual(get_day_greeting(dt.date(2027, 5, 1), "mr"), "महाराष्ट्र दिन आणि कामगार दिनाच्या हार्दिक शुभेच्छा!")
        Holiday.objects.create(date=dt.date(2026, 7, 25), name="Ashadhi Ekadashi")
        self.assertEqual(get_day_greeting(dt.date(2026, 7, 25), "mr"), "आषाढी एकादशीच्या हार्दिक शुभेच्छा! विठ्ठल विठ्ठल!")

        nurses_emp = Employee.objects.create(device_user_id="420", name="Sita Verma", shift=shift)
        nurses_in = timezone.make_aware(dt.datetime(2027, 5, 12, 9, 0))
        AttendanceLog.objects.create(employee=nurses_emp, device_user_id="420", punch_time=nurses_in)
        cfg.speaker_welcome_template = ""
        cfg.speaker_language = "en"
        cfg.save()
        self.assertEqual(
            build_punch_announcement(nurses_emp, nurses_in, punch_state=0, settings=cfg),
            "Welcome, Sita Verma. Happy International Nurses Day!",
        )
        # Check-out does not repeat the special day greeting
        self.assertEqual(
            build_punch_announcement(nurses_emp, nurses_in, punch_state=1, settings=cfg),
            "Goodbye, Sita Verma",
        )

        from .speaker import _NEURAL_VOICE_MAP, _synthesize_neural_mp3, _windows_mp3_script, _windows_tts_script, speak_text
        ps_mr = _windows_tts_script("mr-IN")
        self.assertIn("Windows.Media.SpeechSynthesis.SpeechSynthesizer", ps_mr)
        self.assertIn("'mr-IN', 'hi-IN', 'en-IN'", ps_mr)
        self.assertIn("System.Speech.Synthesis.SpeechSynthesizer", ps_mr)

        self.assertEqual(_NEURAL_VOICE_MAP["en"], "en-IN-NeerjaNeural")
        self.assertEqual(_NEURAL_VOICE_MAP["hi"], "hi-IN-SwaraNeural")
        self.assertEqual(_NEURAL_VOICE_MAP["mr"], "mr-IN-AarohiNeural")
        self.assertIn("winmm.dll", _windows_mp3_script())
        self.assertIn("BIOATTEND_AUDIO_PATH", _windows_mp3_script())

        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmpdir, mock.patch("core.speaker._tts_cache_dir", return_value=Path(tmpdir)):
            def fake_save_sync(path):
                Path(path).write_bytes(b"FAKE_MP3")

            with mock.patch("edge_tts.Communicate") as mock_comm:
                mock_comm.return_value.save_sync.side_effect = fake_save_sync
                p1 = _synthesize_neural_mp3("नमस्ते Priya Nair", lang="hi")
                p2 = _synthesize_neural_mp3("नमस्ते Priya Nair", lang="hi")
                self.assertIsNotNone(p1)
                self.assertEqual(p1, p2)
                self.assertEqual(p1.read_bytes(), b"FAKE_MP3")
                mock_comm.assert_called_once_with("नमस्ते Priya Nair", "hi-IN-SwaraNeural")

            with mock.patch("core.speaker.sys.argv", ["manage.py", "runserver"]), \
                 mock.patch("core.speaker._synthesize_neural_mp3", return_value=None), \
                 mock.patch("core.speaker._speak_os_fallback", return_value=True) as mock_fb:
                self.assertTrue(speak_text("नमस्कार Priya Nair", lang="mr"))
                mock_fb.assert_called_once_with("नमस्कार Priya Nair", lang="mr")


class ActivityLogFilterTests(TestCase):
    def setUp(self):
        from .models import ActivityLog

        User = get_user_model()
        self.admin = User.objects.create_superuser("admin1", "", "pw123456")
        self.hr = User.objects.create_user("hr_riya", "", "pw123456", first_name="Riya", last_name="Sen", is_staff=True)
        self.client.force_login(self.admin)

        today = timezone.localdate()
        yesterday = today - dt.timedelta(days=1)

        self.log1 = ActivityLog.objects.create(
            user=self.hr,
            action="Employee updated",
            target="Asha Verma (101)",
            details="Changed department to Finance",
            ip_address="192.168.1.50",
        )
        self.log2 = ActivityLog.objects.create(
            user=self.admin,
            action="Leave approved",
            target="Rahul Nair (102)",
            details="Annual leave for 2 days",
            ip_address="10.0.0.15",
        )
        self.log3 = ActivityLog.objects.create(
            user=None,
            action="Auto birthday wish sent",
            target="Meera Pillai (103)",
            details="emp:3:birthday:2026-12-25",
            ip_address=None,
        )
        # Backdate log2 to yesterday
        ActivityLog.objects.filter(pk=self.log2.pk).update(
            created_at=timezone.make_aware(dt.datetime.combine(yesterday, dt.time(10, 0)))
        )
        self.today = today
        self.yesterday = yesterday

    def test_search_across_fields(self):
        url = reverse("activity_log")
        # Search by details
        resp = self.client.get(url, {"q": "Finance"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log1.pk])
        # Search by user first name
        resp = self.client.get(url, {"q": "Riya"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log1.pk])
        # Search by IP
        resp = self.client.get(url, {"q": "10.0.0.15"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log2.pk])

    def test_who_what_record_and_date_filters(self):
        url = reverse("activity_log")
        # Filter by user (who)
        resp = self.client.get(url, {"user": str(self.hr.pk)})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log1.pk])
        self.assertContains(resp, "Clear")

        # Filter by system user
        resp = self.client.get(url, {"user": "system"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log3.pk])

        # Filter by action (what)
        resp = self.client.get(url, {"action": "Leave approved"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log2.pk])

        # Filter by target (record)
        resp = self.client.get(url, {"target": "Meera"})
        self.assertEqual([a.pk for a in resp.context["page"]], [self.log3.pk])

        # Filter by date range
        resp = self.client.get(url, {"from": self.today.isoformat(), "to": self.today.isoformat()})
        self.assertEqual({a.pk for a in resp.context["page"]}, {self.log1.pk, self.log3.pk})

        # Invalid dates are safely ignored
        resp = self.client.get(url, {"from": "not-a-date", "to": "bad"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["page"]), 3)

    def test_searchable_employee_select_attr_on_forms(self):
        from employees.forms import CompanyAssetForm
        from payroll.forms import EmployeeLoanForm

        asset_form = CompanyAssetForm()
        self.assertEqual(asset_form.fields["assigned_to"].widget.attrs.get("data-searchable"), "true")
        loan_form = EmployeeLoanForm()
        self.assertEqual(loan_form.fields["employee"].widget.attrs.get("data-searchable"), "true")
