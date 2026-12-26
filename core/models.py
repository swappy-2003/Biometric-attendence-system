from django.conf import settings
from django.db import models
from django.utils import timezone


class SystemSetting(models.Model):
    """Singleton row (pk=1) holding portal-wide settings."""

    company_name = models.CharField(max_length=120, default="My Company")
    company_subtitle = models.CharField("Company subtitle / branch", max_length=160, blank=True,
                                        help_text="Shown below company name on payslips and letters (e.g. Sanjivani Hospital, Virar).")
    signatory_title = models.CharField("Default signatory title", max_length=120, blank=True, default="Account Officer",
                                       help_text="Shown below the signature on payslips (e.g. Account Officer, HR Manager).")
    company_phone = models.CharField("Hospital / Company phone", max_length=60, blank=True,
                                     help_text="Phone number shown in letter signature / letterhead footer.")
    company_email = models.EmailField("Hospital / Company email", blank=True,
                                      help_text="Official contact email shown in letter signature / letterhead footer.")
    company_website = models.CharField("Hospital / Company website", max_length=160, blank=True,
                                       help_text="Website URL shown in letter signature / letterhead footer.")
    company_address = models.TextField("Hospital / Company address", blank=True,
                                       help_text="Full address shown in letter signature / letterhead footer.")
    theme_color = models.CharField("Theme color", max_length=7, default="#4f9a2c",
                                   help_text="Primary accent color for buttons, links, and sidebar.")
    company_logo = models.BinaryField(null=True, blank=True, editable=False)
    company_logo_type = models.CharField(max_length=50, blank=True, editable=False)
    company_logo_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    show_logo_on_payslip = models.BooleanField(
        "Show company logo on payslips", default=True,
        help_text="Print the uploaded company logo in payslip headers and PDFs.",
    )
    PAYSLIP_STYLE_CLASSIC = "classic"
    PAYSLIP_STYLE_MODERN = "modern"
    PAYSLIP_STYLE_COMPACT = "compact"
    PAYSLIP_STYLE_CHOICES = [
        (PAYSLIP_STYLE_CLASSIC, "Classic Branded (Filled accent header & net pay banner)"),
        (PAYSLIP_STYLE_MODERN, "Modern Clean (White header with accent bar & subtle net pay box)"),
        (PAYSLIP_STYLE_COMPACT, "Compact Monochrome (Ink-friendly black & white layout)"),
    ]
    payslip_style = models.CharField(
        "Payslip layout style", max_length=16, choices=PAYSLIP_STYLE_CHOICES, default=PAYSLIP_STYLE_CLASSIC,
    )
    payslip_title = models.CharField(
        "Payslip heading", max_length=60, default="PAY SLIP",
        help_text="Heading printed in the payslip header (e.g. PAY SLIP, SALARY SLIP).",
    )
    payslip_accent_color = models.CharField(
        "Payslip accent color", max_length=7, blank=True, default="",
        help_text="Optional hex color (e.g. #1e40af). Leave blank to use the portal theme color.",
    )
    payslip_currency_label = models.CharField(
        "Currency label", max_length=10, default="RS.",
        help_text="Prefix shown on rounded net pay (e.g. RS., INR, USD).",
    )
    payslip_show_bank_details = models.BooleanField(
        "Show bank, PF & PAN details", default=True,
        help_text="Include employee bank account, PF/UAN, and PAN in the payslip header box.",
    )
    payslip_show_leave_summary = models.BooleanField(
        "Show attendance & leave breakdown", default=True,
        help_text="Include Basic, D.A., worked days, CL/SL/PL/ML, absent, and extra hours strip.",
    )
    payslip_show_ytd = models.BooleanField(
        "Show Year-to-Date (YTD) summary", default=True,
        help_text="Show FY gross, deductions, PF, TDS, and net paid summary on the web/print payslip.",
    )
    payslip_show_amount_in_words = models.BooleanField(
        "Show net pay in words", default=True,
        help_text="Print the net pay amount in words inside the net pay box.",
    )
    payslip_show_signature = models.BooleanField(
        "Show signature & signatory block", default=True,
        help_text="Include the authorized signature image and signatory title at the bottom.",
    )
    payslip_footer_note = models.CharField(
        "Footer note / disclaimer", max_length=240, blank=True, default="",
        help_text="Optional note at the bottom of every payslip (e.g. Computer-generated payslip).",
    )
    company_signature = models.BinaryField(null=True, blank=True, editable=False)
    company_signature_type = models.CharField(max_length=50, blank=True, editable=False)
    company_signature_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    TIME_FORMAT_CHOICES = [("24", "24-hour (e.g. 18:05)"), ("12", "12-hour AM/PM (e.g. 6:05 PM)")]
    SPEAKER_LANG_CHOICES = [
        ("en", "English"),
        ("hi", "Hindi (हिन्दी)"),
        ("mr", "Marathi (मराठी)"),
    ]
    time_format = models.CharField("Time format", max_length=2, choices=TIME_FORMAT_CHOICES, default="24",
                                   help_text="How times are shown on every page, report and export.")
    speak_on_punch = models.BooleanField(
        "Voice announcements on punch", default=False,
        help_text="Speak 'Welcome, <Name>' or 'You are late' on the server's external speaker for live punches.",
    )
    speaker_language = models.CharField(
        "Speaker language", max_length=5, choices=SPEAKER_LANG_CHOICES, default="en",
        help_text="Default voice & language for punch announcements (Windows requires matching TTS voice or falls back to English/default).",
    )
    speaker_welcome_template = models.CharField(
        "Custom welcome message", max_length=200, blank=True,
        help_text="Optional template for on-time check-in. Use {name} for employee name (e.g. 'नमस्ते {name}'). Leave blank for language default.",
    )
    speaker_late_template = models.CharField(
        "Custom late message", max_length=200, blank=True,
        help_text="Optional template for late check-in. Use {name} for employee name (e.g. 'नमस्कार {name}, उशीर झाला आहे'). Leave blank for language default.",
    )
    speaker_goodbye_template = models.CharField(
        "Custom check-out message", max_length=200, blank=True,
        help_text="Optional template for check-out. Use {name} for employee name. Leave blank for language default.",
    )

    auto_attendance_sync = models.BooleanField(
        "Auto-download attendance", default=True,
        help_text="Periodically download new punches from every active device.",
    )
    attendance_sync_interval = models.PositiveIntegerField("Attendance sync interval (minutes)", default=5)

    auto_user_sync = models.BooleanField(
        "Auto-sync users & fingerprints", default=True,
        help_text="Periodically collect users/fingerprints from enroll devices and copy them to all other devices.",
    )
    user_sync_interval = models.PositiveIntegerField("User sync interval (minutes)", default=30)

    push_on_employee_save = models.BooleanField(
        "Push employee to devices on save", default=True,
        help_text="When an employee is created or edited in the portal, send the change to the devices immediately.",
    )
    device_timeout = models.PositiveIntegerField("Device timeout (seconds)", default=30)
    auto_shift_detection = models.BooleanField(
        "Auto-detect shift from punches", default=True,
        help_text="Employees without a fixed shift: each day's shift is chosen from their first punch "
                  "(among shifts marked 'use for auto-detection'). Off = they use the default shift.",
    )
    default_shift = models.ForeignKey(
        "attendance.Shift", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Used for employees without a shift.",
    )
    duplicate_punch_minutes = models.PositiveIntegerField(
        "Ignore repeat punches within (minutes)", default=3,
        help_text="Punches within this many minutes of the previous punch are ignored as accidental double-taps (0 = off).",
    )

    SMTP_SSL = "ssl"
    SMTP_TLS = "tls"
    SMTP_NONE = "none"
    SMTP_SECURITY_CHOICES = [
        (SMTP_SSL, "SSL (Port 465 - Hostinger recommended)"),
        (SMTP_TLS, "STARTTLS (Port 587)"),
        (SMTP_NONE, "None"),
    ]
    smtp_host = models.CharField("SMTP host", max_length=120, blank=True, default="smtp.hostinger.com",
                                 help_text="For Hostinger use smtp.hostinger.com")
    smtp_port = models.PositiveIntegerField("SMTP port", default=465)
    smtp_security = models.CharField("Security", max_length=8, choices=SMTP_SECURITY_CHOICES, default=SMTP_SSL)
    smtp_username = models.CharField("Email / SMTP username", max_length=160, blank=True,
                                     help_text="Your full email address (e.g. hr@company.com).")
    smtp_password = models.CharField("Email password", max_length=200, blank=True)
    smtp_from_email = models.CharField("From email (optional)", max_length=160, blank=True,
                                       help_text="Leave blank to use the SMTP username above.")
    default_email_to = models.CharField(
        "Default To email(s)", max_length=300, blank=True,
        help_text="Pre-filled recipient(s) or Email Master aliases (e.g. hr, director).",
    )
    default_email_cc = models.CharField(
        "Default CC email(s)", max_length=300, blank=True,
        help_text="Automatically CC'd on every outgoing email (emails or aliases like hr, director).",
    )
    default_email_bcc = models.CharField(
        "Default BCC email(s)", max_length=300, blank=True,
        help_text="Automatically BCC'd on every outgoing email (emails or aliases).",
    )

    # Written by the background worker only (via queryset.update so web saves never clobber them).
    auto_send_celebration_wishes = models.BooleanField(
        "Auto-send birthday & anniversary wishes", default=True,
        help_text="Automatically email Happy Birthday and Work Anniversary wishes on the day when an employee has an email address and SMTP is configured.",
    )
    worker_heartbeat = models.DateTimeField(null=True, blank=True, editable=False)
    last_auto_attendance_sync = models.DateTimeField(null=True, blank=True, editable=False)
    last_auto_user_sync = models.DateTimeField(null=True, blank=True, editable=False)
    last_celebration_wish_date = models.DateField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "System setting"

    def __str__(self):
        return "System settings"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from .timefmt import reset_cache
        reset_cache()

    @property
    def worker_online(self):
        return bool(self.worker_heartbeat and (timezone.now() - self.worker_heartbeat).total_seconds() < 60)


class ActivityLog(models.Model):
    """Audit trail of administrative actions."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=80)
    target = models.CharField(max_length=200, blank=True)
    details = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.action} {self.target}"

    @classmethod
    def log(cls, request_or_user, action, target="", details=""):
        user, ip = None, None
        if hasattr(request_or_user, "user"):
            user = request_or_user.user if request_or_user.user.is_authenticated else None
            ip = request_or_user.META.get("REMOTE_ADDR")
        elif request_or_user is not None:
            user = request_or_user
        return cls.objects.create(user=user, action=action, target=str(target)[:200], details=details, ip_address=ip)


class StaffProfile(models.Model):
    """Role assignment for staff portal users (superusers always have full access)."""

    ROLE_ADMIN = "admin"
    ROLE_HR = "hr"
    ROLE_PAYROLL = "payroll"
    ROLE_MANAGER = "manager"
    ROLE_READONLY = "readonly"
    ROLE_CHOICES = [
        (ROLE_ADMIN, "Super Admin (Full access)"),
        (ROLE_HR, "HR Manager (Employees, Attendance, Letters, Assets)"),
        (ROLE_PAYROLL, "Payroll / Finance (Payroll, Loans, Expenses, Reports)"),
        (ROLE_MANAGER, "Department Manager (Department attendance & approvals)"),
        (ROLE_READONLY, "Read-Only Reports (View & export reports only)"),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_profile")
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_ADMIN)
    department = models.ForeignKey(
        "employees.Department", null=True, blank=True, on_delete=models.SET_NULL,
        help_text="Required only for Department Manager role.",
    )

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


class EmailContact(models.Model):
    """Email Master directory mapping short keywords (e.g. 'hr', 'director') to email addresses."""

    alias = models.CharField(
        max_length=50, unique=True,
        help_text="Short keyword to type instead of the full email (e.g. hr, director, accounts).",
    )
    name = models.CharField(max_length=120, blank=True, help_text="Display name (e.g. HR Department).")
    email = models.EmailField()

    class Meta:
        ordering = ["alias"]

    def __str__(self):
        return f"{self.alias} -> {self.email}"

    def save(self, *args, **kwargs):
        self.alias = (self.alias or "").strip().lower()
        super().save(*args, **kwargs)
