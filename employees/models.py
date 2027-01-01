from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

# ZKTeco privilege levels (pyzk const.USER_*).
PRIVILEGE_CHOICES = [
    (0, "Normal user"),
    (2, "Enroller"),
    (6, "Manager"),
    (14, "Super admin"),
]

FINGER_NAMES = {
    0: "Left little", 1: "Left ring", 2: "Left middle", 3: "Left index", 4: "Left thumb",
    5: "Right thumb", 6: "Right index", 7: "Right middle", 8: "Right ring", 9: "Right little",
}
FINGER_CHOICES = sorted(FINGER_NAMES.items())

DEVICE_NAME_BYTES = 24  # ZK 72-byte user record stores 24 bytes of name


def device_name_for(name):
    """Name as the device would store it (UTF-8, max 24 bytes, no broken characters)."""
    raw = (name or "").strip().encode("utf-8")[:DEVICE_NAME_BYTES]
    return raw.decode("utf-8", errors="ignore").strip()


class Department(models.Model):
    name = models.CharField(max_length=100, unique=True)
    code = models.CharField(max_length=20, blank=True)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Designation(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Location(models.Model):
    """Company branch / hospital location."""

    name = models.CharField(max_length=120, unique=True, help_text="Example: Virar Main Hospital, Vasai Clinic.")
    code = models.CharField(max_length=20, blank=True, help_text="Short code (e.g. VRR, VSI).")
    address = models.TextField(blank=True)
    timezone_name = models.CharField("Time zone", max_length=60, default="Asia/Kolkata")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    geofence_radius_m = models.PositiveIntegerField(
        "Geo-fence radius (meters)", default=200,
        help_text="Allowed GPS check-in radius in meters for field/web check-in.",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Employee(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Active"), (STATUS_INACTIVE, "Inactive / left")]

    TYPE_PERMANENT = "permanent"
    TYPE_TEMPORARY = "temporary"
    EMPLOYMENT_TYPE_CHOICES = [(TYPE_PERMANENT, "Permanent"), (TYPE_TEMPORARY, "Temporary")]

    GENDER_CHOICES = [("", "—"), ("male", "Male"), ("female", "Female"), ("other", "Other")]
    BLOOD_GROUP_CHOICES = [
        ("", "—"),
        ("A+", "A+"), ("A-", "A-"),
        ("B+", "B+"), ("B-", "B-"),
        ("AB+", "AB+"), ("AB-", "AB-"),
        ("O+", "O+"), ("O-", "O-"),
    ]

    device_user_id = models.CharField(
        "Employee ID (device PIN)", max_length=24, unique=True,
        help_text="The user ID stored on the biometric devices. Must be the same on every device.",
    )
    name = models.CharField(max_length=120)
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="employees")
    designation = models.ForeignKey(Designation, null=True, blank=True, on_delete=models.SET_NULL, related_name="employees")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="employees", verbose_name="Branch / Location")
    employment_type = models.CharField(
        "Employment type", max_length=12, choices=EMPLOYMENT_TYPE_CHOICES, default=TYPE_PERMANENT, db_index=True,
    )
    shift = models.ForeignKey(
        "attendance.Shift", null=True, blank=True, on_delete=models.SET_NULL, related_name="employees",
        help_text="Leave empty to use the default shift.",
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    birthday = models.DateField("Birthday", null=True, blank=True)
    join_date = models.DateField(null=True, blank=True)
    probation_end_date = models.DateField("Probation end date", null=True, blank=True)
    promoted_date = models.DateField("Promoted to permanent on", null=True, blank=True)
    exit_date = models.DateField("Exit / leaving date", null=True, blank=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, blank=True)
    blood_group = models.CharField("Blood group", max_length=4, choices=BLOOD_GROUP_CHOICES, blank=True)
    address = models.TextField(blank=True)
    emergency_contact_name = models.CharField("Emergency contact name", max_length=120, blank=True)
    emergency_contact_phone = models.CharField("Emergency contact phone", max_length=30, blank=True)
    reporting_manager = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="direct_reports",
        verbose_name="Reporting manager",
    )
    bank_name = models.CharField("Bank name", max_length=120, blank=True)
    bank_account_number = models.CharField("Bank account number", max_length=40, blank=True)
    bank_ifsc = models.CharField("IFSC / Routing code", max_length=20, blank=True)
    aadhaar_number = models.CharField("Aadhaar number", max_length=20, blank=True)
    tax_id = models.CharField("PAN / Tax ID", max_length=30, blank=True)
    uan_number = models.CharField("PF / UAN number", max_length=30, blank=True)
    esi_number = models.CharField("ESI / Insurance number", max_length=30, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)

    # Data stored on the device.
    card_number = models.PositiveBigIntegerField("RFID card number", default=0, blank=True)
    device_password = models.CharField(
        "Device password", max_length=8, blank=True,
        validators=[RegexValidator(r"^[0-9]*$", "Digits only.")],
    )
    privilege = models.PositiveSmallIntegerField("Device privilege", choices=PRIVILEGE_CHOICES, default=0)

    sync_to_all_devices = models.BooleanField(
        default=True, help_text="Register this employee on every active device.",
    )
    devices = models.ManyToManyField(
        "devices.Device", blank=True, related_name="assigned_employees",
        help_text="Only used when 'sync to all devices' is off.",
    )

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="employee",
        help_text="Self-service login account.",
    )
    source_device = models.ForeignKey(
        "devices.Device", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Device this employee was first imported from.",
    )
    notes = models.TextField(blank=True)
    photo = models.BinaryField(null=True, blank=True, editable=False)
    photo_type = models.CharField(max_length=50, blank=True, editable=False)
    photo_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.device_user_id})"

    def get_absolute_url(self):
        return reverse("employees:detail", args=[self.pk])

    @property
    def is_active(self):
        return self.status == self.STATUS_ACTIVE

    @property
    def active_suspension(self):
        return self.suspensions.filter(status="active").order_by("-start_date", "-id").first()

    @property
    def device_name(self):
        return device_name_for(self.name)

    @property
    def photo_url(self):
        if self.photo and self.photo_type:
            ver = int(self.photo_updated_at.timestamp()) if self.photo_updated_at else 1
            return f"{reverse('employees:photo', args=[self.pk])}?v={ver}"
        return ""

    def get_shift(self):
        if self.shift_id:
            return self.shift
        from core.models import SystemSetting
        return SystemSetting.get().default_shift

    @property
    def shift_label(self):
        if self.shift_id:
            return str(self.shift)
        from core.models import SystemSetting
        settings_obj = SystemSetting.get()
        if settings_obj.auto_shift_detection:
            return "Auto-detect from punches"
        return str(settings_obj.default_shift or "—")

    def target_devices(self):
        """Devices this employee should be registered on."""
        from devices.models import Device
        qs = Device.objects.filter(is_active=True)
        if not self.sync_to_all_devices:
            qs = qs.filter(pk__in=self.devices.values("pk"))
        return qs


class FingerprintTemplate(models.Model):
    """Fingerprint template collected from a device, used to copy enrollment to other devices."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="fingerprints")
    finger_index = models.PositiveSmallIntegerField(choices=FINGER_CHOICES)
    template = models.BinaryField()
    valid = models.SmallIntegerField(default=1)
    size = models.PositiveIntegerField(default=0)
    source_device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee", "finger_index"]
        constraints = [models.UniqueConstraint(fields=["employee", "finger_index"], name="uniq_employee_finger")]

    def __str__(self):
        return f"{self.employee} - {self.finger_name}"

    @property
    def finger_name(self):
        return FINGER_NAMES.get(self.finger_index, f"Finger {self.finger_index}")


class RemovedDeviceUser(models.Model):
    """An employee deleted from the portal. The person may still exist on the devices (the portal never
    deletes from devices), so their user ID is remembered to stop syncs from importing them again."""

    device_user_id = models.CharField(max_length=24, unique=True)
    name = models.CharField(max_length=120)
    department = models.CharField(max_length=100, blank=True)
    removed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    removed_at = models.DateTimeField(auto_now_add=True)
    remove_from_devices = models.BooleanField(default=False)
    backup = models.JSONField(default=dict, blank=True, help_text="Employee details and fingerprints, for Restore.")

    class Meta:
        ordering = ["-removed_at"]

    def __str__(self):
        return f"{self.name} ({self.device_user_id}) - removed"


class LetterTemplate(models.Model):
    """Reusable HR letter template with safe {{ placeholder }} substitution."""

    CATEGORY_CHOICES = [
        ("offer", "Offer Letter"),
        ("appointment", "Appointment Letter"),
        ("confirmation", "Confirmation Letter"),
        ("increment", "Increment / Appraisal Letter"),
        ("experience", "Experience & Relieving Letter"),
        ("warning", "Warning / Show-Cause Notice"),
        ("certificate", "Salary / Employment Certificate"),
        ("other", "Other"),
    ]

    name = models.CharField(max_length=120, unique=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="other")
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(help_text="Use placeholders like {{ employee.name }}, {{ employee.designation }}, {{ company_name }}.")
    signatory_name = models.CharField(max_length=120, blank=True, default="HR Manager")
    signatory_title = models.CharField(max_length=120, blank=True, default="Human Resources")
    footer_contact = models.TextField(
        "Hospital / Company contact footer", blank=True,
        help_text="Optional phone, email, website & address for the letter signature/footer. Leave blank to use your saved Letters & Settings contact details.",
    )
    show_logo = models.BooleanField(
        "Show company logo on letterhead", default=True,
        help_text="Include your uploaded company logo in the letter header (uncheck if printing on pre-printed letterhead).",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class IssuedLetter(models.Model):
    """Snapshot of a letter issued to an employee."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="issued_letters")
    template = models.ForeignKey(LetterTemplate, null=True, blank=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=160)
    subject = models.CharField(max_length=200, blank=True)
    rendered_body = models.TextField()
    signatory_name = models.CharField(max_length=120, blank=True)
    signatory_title = models.CharField(max_length=120, blank=True)
    footer_contact = models.TextField(
        "Hospital / Company contact footer", blank=True,
        help_text="Optional phone, email, website & address shown in the letter signature/footer. Leave blank to use your saved contact details.",
    )
    show_logo = models.BooleanField(
        "Show company logo on letterhead", default=True,
        help_text="Include your uploaded company logo in the letter header.",
    )
    issued_date = models.DateField(default=timezone.localdate)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-issued_date", "-created_at"]

    def __str__(self):
        return f"{self.title} - {self.employee.name}"


class EmployeeDocument(models.Model):
    """Uploaded document stored in an employee's vault (PDF or image, max 5 MB)."""

    TYPE_CHOICES = [
        ("id", "ID Proof"),
        ("tax", "Tax / PAN"),
        ("education", "Education / Certificate"),
        ("contract", "Contract / Letter"),
        ("other", "Other"),
    ]
    STATUS_PENDING = "pending"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=120)
    doc_type = models.CharField("Category", max_length=20, choices=TYPE_CHOICES, default="other")
    file_name = models.CharField(max_length=160)
    content_type = models.CharField(max_length=80)
    file_data = models.BinaryField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    review_note = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.title} ({self.employee.name})"


class CompanyAsset(models.Model):
    """Track company hardware, ID cards, SIMs, and equipment assigned to employees."""

    CAT_CHOICES = [
        ("laptop", "Laptop / PC"),
        ("phone", "Phone / Tablet"),
        ("id_card", "ID / Access Card"),
        ("sim", "SIM Card"),
        ("vehicle", "Vehicle / Key"),
        ("other", "Other"),
    ]
    STATUS_AVAILABLE = "available"
    STATUS_ASSIGNED = "assigned"
    STATUS_MAINT = "maintenance"
    STATUS_RETIRED = "retired"
    STATUS_CHOICES = [
        (STATUS_AVAILABLE, "Available"),
        (STATUS_ASSIGNED, "Assigned"),
        (STATUS_MAINT, "In maintenance"),
        (STATUS_RETIRED, "Retired"),
    ]

    asset_tag = models.CharField(max_length=40, unique=True, help_text="Example: LAP-014, ID-102.")
    name = models.CharField(max_length=120, help_text="Example: MacBook Air M2, RFID Badge.")
    category = models.CharField(max_length=20, choices=CAT_CHOICES, default="laptop")
    serial_number = models.CharField(max_length=80, blank=True)
    assigned_to = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="assets"
    )
    assigned_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_AVAILABLE, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["asset_tag"]

    def __str__(self):
        return f"{self.asset_tag} - {self.name}"


class InsurancePolicy(models.Model):
    """Employee or company insurance policy (health, life, accidental, vehicle, liability)."""

    TYPE_CHOICES = [
        ("health", "Health / Medical"),
        ("life", "Life"),
        ("accidental", "Personal Accident"),
        ("vehicle", "Vehicle"),
        ("liability", "Professional / Liability"),
        ("other", "Other"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_EXPIRED = "expired"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    policy_number = models.CharField(max_length=60, unique=True, help_text="Example: POL-2026-0041.")
    provider = models.CharField(max_length=120, help_text="Insurer / TPA name (e.g. HDFC ERGO, Star Health).")
    policy_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="health")
    employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="insurance_policies",
        help_text="Leave blank for a company-wide or group policy.",
    )
    coverage_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    premium_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    start_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(db_index=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["expiry_date", "policy_number"]

    def __str__(self):
        return f"{self.policy_number} ({self.provider})"

    @property
    def days_to_expiry(self):
        return (self.expiry_date - timezone.localdate()).days

    @property
    def is_expiring_soon(self):
        return self.status == self.STATUS_ACTIVE and 0 <= self.days_to_expiry <= 30

    @property
    def is_overdue(self):
        return self.status == self.STATUS_ACTIVE and self.days_to_expiry < 0


class LicenceVehicle(models.Model):
    """Track staff licences (driving, medical, nursing) and company vehicles."""

    RECORD_LICENCE = "licence"
    RECORD_VEHICLE = "vehicle"
    RECORD_CHOICES = [
        (RECORD_LICENCE, "Licence / Certification"),
        (RECORD_VEHICLE, "Company Vehicle"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_EXPIRED = "expired"
    STATUS_SUSPENDED = "suspended"
    STATUS_RETIRED = "retired"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_SUSPENDED, "Suspended"),
        (STATUS_RETIRED, "Retired"),
    ]

    record_type = models.CharField(max_length=15, choices=RECORD_CHOICES, default=RECORD_LICENCE, db_index=True)
    title = models.CharField(max_length=120, help_text="Example: Driving Licence, Medical Council Reg, Ambulance.")
    identifier = models.CharField(max_length=60, help_text="Licence number or vehicle registration plate.")
    employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="licences_vehicles",
        help_text="Assigned driver or licence holder (optional for shared vehicles).",
    )
    issuing_authority = models.CharField(max_length=120, blank=True, help_text="Example: RTO Pune, NMC, Nursing Council.")
    issue_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True, db_index=True)
    insurance_expiry = models.DateField(null=True, blank=True, help_text="Optional vehicle insurance renewal date.")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["expiry_date", "title"]

    def __str__(self):
        return f"{self.title} ({self.identifier})"

    @property
    def is_expiring_soon(self):
        if not self.expiry_date or self.status != self.STATUS_ACTIVE:
            return False
        return 0 <= (self.expiry_date - timezone.localdate()).days <= 30

    @property
    def is_overdue(self):
        if not self.expiry_date or self.status != self.STATUS_ACTIVE:
            return False
        return self.expiry_date < timezone.localdate()


class BackgroundCheck(models.Model):
    """Pre-employment or periodic background verification (BGV) tracking."""

    CHECK_CHOICES = [
        ("identity", "Identity / Aadhaar / PAN"),
        ("employment", "Previous Employment"),
        ("education", "Education / Qualification"),
        ("criminal", "Police / Criminal Record"),
        ("address", "Address Verification"),
        ("reference", "Reference Check"),
        ("medical", "Medical Fitness"),
    ]
    STATUS_PENDING = "pending"
    STATUS_PROGRESS = "in_progress"
    STATUS_VERIFIED = "verified"
    STATUS_FAILED = "failed"
    STATUS_WAIVED = "waived"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PROGRESS, "In progress"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_FAILED, "Failed / Discrepancy"),
        (STATUS_WAIVED, "Waived"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="background_checks")
    check_type = models.CharField(max_length=20, choices=CHECK_CHOICES, default="identity")
    agency = models.CharField(max_length=120, blank=True, help_text="Verification vendor or internal HR.")
    reference_no = models.CharField(max_length=60, blank=True)
    requested_date = models.DateField(default=timezone.localdate)
    completed_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-requested_date", "-id"]

    def __str__(self):
        return f"{self.employee.name} - {self.get_check_type_display()}"


class JobOpening(models.Model):
    """Open job requisition for hiring."""

    STATUS_OPEN = "open"
    STATUS_HOLD = "on_hold"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_HOLD, "On hold"),
        (STATUS_CLOSED, "Closed"),
    ]

    title = models.CharField(max_length=120, help_text="Example: Staff Nurse, Accounts Executive.")
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="job_openings")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="job_openings")
    employment_type = models.CharField(max_length=20, choices=Employee.EMPLOYMENT_TYPE_CHOICES, default=Employee.TYPE_PERMANENT)
    openings_count = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class Candidate(models.Model):
    """Applicant / candidate in the recruitment pipeline."""

    STAGE_APPLIED = "applied"
    STAGE_SCREENING = "screening"
    STAGE_INTERVIEW = "interview"
    STAGE_OFFERED = "offered"
    STAGE_HIRED = "hired"
    STAGE_REJECTED = "rejected"
    STAGE_CHOICES = [
        (STAGE_APPLIED, "Applied"),
        (STAGE_SCREENING, "Screening"),
        (STAGE_INTERVIEW, "Interview"),
        (STAGE_OFFERED, "Offered"),
        (STAGE_HIRED, "Hired"),
        (STAGE_REJECTED, "Rejected"),
    ]

    job = models.ForeignKey(JobOpening, on_delete=models.CASCADE, related_name="candidates")
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    source = models.CharField(max_length=60, blank=True, help_text="Example: Referral, Walk-in, LinkedIn, Job Portal.")
    stage = models.CharField(max_length=15, choices=STAGE_CHOICES, default=STAGE_APPLIED, db_index=True)
    interview_date = models.DateField(null=True, blank=True)
    hired_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="recruitment_records"
    )
    notes = models.TextField(blank=True)
    applied_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-applied_at"]

    def __str__(self):
        return f"{self.name} ({self.job.title})"


class PerformanceGoal(models.Model):
    """Employee goal / KRA / OKR tracked over a review cycle."""

    STATUS_NOT_STARTED = "not_started"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_NOT_STARTED, "Not started"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="goals")
    title = models.CharField(max_length=160, help_text="Example: Zero medication errors, Monthly reconciliation by 5th.")
    cycle = models.CharField(max_length=60, default="2026", help_text="Example: 2026 Q4, FY 2026-27.")
    due_date = models.DateField(null=True, blank=True)
    progress = models.PositiveSmallIntegerField(default=0, help_text="Completion percentage (0 to 100).")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_IN_PROGRESS, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.employee.name} - {self.title}"


class PerformanceReview(models.Model):
    """Periodic performance appraisal / review for an employee."""

    RATING_CHOICES = [
        (1, "1 - Needs Improvement"),
        (2, "2 - Below Expectations"),
        (3, "3 - Meets Expectations"),
        (4, "4 - Exceeds Expectations"),
        (5, "5 - Outstanding"),
    ]
    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"
    STATUS_ACKNOWLEDGED = "acknowledged"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_ACKNOWLEDGED, "Acknowledged"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviews_given"
    )
    cycle = models.CharField(max_length=60, default="2026", help_text="Example: Annual 2026, H2 2026.")
    review_date = models.DateField(default=timezone.localdate)
    rating = models.PositiveSmallIntegerField(choices=RATING_CHOICES, default=3)
    strengths = models.TextField(blank=True)
    improvements = models.TextField("Areas for improvement", blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-review_date", "-id"]

    def __str__(self):
        return f"{self.employee.name} ({self.cycle})"


class Meeting(models.Model):
    """Scheduled team, 1-on-1, training, or review meeting with minutes."""

    TYPE_CHOICES = [
        ("team", "Team Sync"),
        ("one_on_one", "One-on-One"),
        ("review", "Review"),
        ("training", "Training"),
        ("other", "Other"),
    ]
    STATUS_SCHEDULED = "scheduled"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "Scheduled"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    title = models.CharField(max_length=160, help_text="Example: Weekly Nursing Briefing, Monthly Safety Training.")
    meeting_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="team")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="meetings")
    organizer = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="organized_meetings"
    )
    attendees = models.ManyToManyField(Employee, blank=True, related_name="meetings")
    scheduled_at = models.DateTimeField(help_text="Date and time of the meeting.")
    duration_minutes = models.PositiveIntegerField(default=30)
    room_or_link = models.CharField(
        "Room / meeting link", max_length=160, blank=True,
        help_text="Conference room name or video call URL.",
    )
    minutes = models.TextField("Minutes & action items", blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_SCHEDULED, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-scheduled_at"]

    def __str__(self):
        return self.title


class Announcement(models.Model):
    """Company-wide or branch-specific announcement / engagement notice."""

    CAT_CHOICES = [
        ("general", "General Notice"),
        ("policy", "Policy Update"),
        ("event", "Event / Celebration"),
        ("kudos", "Recognition / Kudos"),
        ("urgent", "Urgent Alert"),
    ]

    title = models.CharField(max_length=160, help_text="Short headline shown to employees.")
    category = models.CharField(max_length=20, choices=CAT_CHOICES, default="general")
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="announcements",
        help_text="Leave blank to show across all branches.",
    )
    message = models.TextField()
    pinned = models.BooleanField("Pin to top", default=False)
    is_active = models.BooleanField(default=True, db_index=True)
    publish_date = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pinned", "-publish_date", "-id"]

    def __str__(self):
        return self.title


class HelpdeskTicket(models.Model):
    """Internal HR / IT / Payroll / Facilities support ticket."""

    CAT_CHOICES = [
        ("hr", "HR & Policies"),
        ("it", "IT & Devices"),
        ("payroll", "Payroll & Payslips"),
        ("facilities", "Facilities / ID Card"),
        ("other", "Other"),
    ]
    PRIORITY_LOW = "low"
    PRIORITY_MED = "medium"
    PRIORITY_HIGH = "high"
    PRIORITY_CHOICES = [
        (PRIORITY_LOW, "Low"),
        (PRIORITY_MED, "Medium"),
        (PRIORITY_HIGH, "High"),
    ]
    STATUS_OPEN = "open"
    STATUS_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
        (STATUS_CLOSED, "Closed"),
    ]

    employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets",
        help_text="Leave blank for general internal request.",
    )
    title = models.CharField(max_length=160, help_text="Short summary of the request or issue.")
    category = models.CharField(max_length=20, choices=CAT_CHOICES, default="hr")
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default=PRIORITY_MED)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    resolution_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.pk} {self.title}"


class InsuranceSettings(models.Model):
    """Singleton (pk=1) holding portal-wide Insurance management settings."""

    employees_view_documents = models.BooleanField(
        "Employees can view documents of policies they are enrolled in", default=True,
    )
    employees_manage_dependents = models.BooleanField(
        "Employees can add and edit their own dependents", default=False,
        help_text="HR still decides eligibility.",
    )
    employees_manage_nominees = models.BooleanField(
        "Employees can add and edit their own nominees", default=False,
    )
    employees_submit_claims = models.BooleanField(
        "Employees can submit their own claims", default=True,
    )
    allow_expired_enrollment = models.BooleanField(
        "Allow enrollment on expired policies", default=False,
    )
    payroll_deduction_name = models.CharField(
        "Payroll deduction name", max_length=80, blank=True, default="Insurance premium",
        help_text='Shown on payslips for premium deductions (default "Insurance premium").',
    )

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class InsuranceEnrollment(models.Model):
    """Employee enrollment under an InsurancePolicy with dependents, nominees & monthly premium."""

    STATUS_ACTIVE = "active"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Active"), (STATUS_CANCELLED, "Cancelled")]

    policy = models.ForeignKey(InsurancePolicy, on_delete=models.CASCADE, related_name="enrollments")
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="insurance_enrollments")
    member_id = models.CharField("Member / Card ID", max_length=60, blank=True)
    enrolled_date = models.DateField(default=timezone.localdate)
    employee_premium_monthly = models.DecimalField(
        "Monthly employee premium", max_digits=10, decimal_places=2, default=0,
        help_text="Optional monthly deduction share for payroll.",
    )
    dependents = models.TextField(blank=True, help_text="Names & relationships (e.g. Spouse - Priya, Son - Aarav).")
    nominees = models.TextField(blank=True, help_text="Nominee name, relationship, and % share.")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-enrolled_date", "-id"]
        unique_together = [("policy", "employee")]

    def __str__(self):
        return f"{self.employee.name} → {self.policy.policy_number}"


class InsuranceClaim(models.Model):
    """Insurance reimbursement / cashless claim submitted by HR or employee."""

    STATUS_SUBMITTED = "submitted"
    STATUS_REVIEW = "in_review"
    STATUS_APPROVED = "approved"
    STATUS_SETTLED = "settled"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_REVIEW, "In review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_SETTLED, "Settled / Paid"),
        (STATUS_REJECTED, "Rejected"),
    ]

    policy = models.ForeignKey(InsurancePolicy, on_delete=models.CASCADE, related_name="claims")
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="insurance_claims")
    claim_date = models.DateField(default=timezone.localdate)
    claim_amount = models.DecimalField(max_digits=12, decimal_places=2)
    approved_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    reason = models.CharField("Hospital / reason", max_length=200)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_SUBMITTED, db_index=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-claim_date", "-id"]

    def __str__(self):
        return f"{self.employee.name} - ₹{self.claim_amount}"


class EmployeeSuspension(models.Model):
    """Suspension & reinstatement history for an employee, with per-event payroll treatment."""

    STATUS_ACTIVE = "active"
    STATUS_REINSTATED = "reinstated"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active (Suspended)"),
        (STATUS_REINSTATED, "Reinstated"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    MODE_NONE = "none"
    MODE_PCT_BASIC = "pct_basic"
    MODE_PCT_GROSS = "pct_gross"
    MODE_FIXED_DAILY = "fixed_daily"
    MODE_FIXED_MONTHLY = "fixed_monthly"
    ALLOWANCE_MODE_CHOICES = [
        (MODE_NONE, "Unpaid / No suspension allowance (0%)"),
        (MODE_PCT_BASIC, "Percentage of Basic salary (%)"),
        (MODE_PCT_GROSS, "Percentage of Monthly Gross (%)"),
        (MODE_FIXED_DAILY, "Fixed amount per suspended day"),
        (MODE_FIXED_MONTHLY, "Fixed monthly allowance (pro-rated)"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="suspensions")
    start_date = models.DateField("Suspension start date")
    end_date = models.DateField(
        "Suspension end date", null=True, blank=True,
        help_text="Leave blank if open-ended until reinstatement.",
    )
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    reason = models.CharField("Reason / grounds", max_length=240)
    order_reference = models.CharField("Order / authorization ref.", max_length=100, blank=True)
    authorized_by = models.CharField("Authorized by", max_length=120, blank=True)

    allowance_mode = models.CharField(
        "Payroll treatment", max_length=20, choices=ALLOWANCE_MODE_CHOICES, default=MODE_NONE,
        help_text="Configured per policy/legal rules for this suspension event.",
    )
    allowance_rate = models.DecimalField(
        "Allowance % or amount", max_digits=10, decimal_places=2, default=0,
        help_text="Percentage (e.g. 50 for 50%) or fixed amount depending on payroll treatment.",
    )

    reinstatement_date = models.DateField("Reinstatement date", null=True, blank=True)
    reinstatement_notes = models.TextField("Reinstatement notes", blank=True)
    reinstated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date", "-id"]

    def __str__(self):
        return f"{self.employee.name} ({self.start_date} – {self.end_date or 'Present'})"

    @property
    def is_open(self):
        return self.status == self.STATUS_ACTIVE

    def allowance_label(self):
        if self.allowance_mode == self.MODE_NONE:
            return "Unpaid (0%)"
        if self.allowance_mode == self.MODE_PCT_BASIC:
            return f"{self.allowance_rate}% of Basic"
        if self.allowance_mode == self.MODE_PCT_GROSS:
            return f"{self.allowance_rate}% of Gross"
        if self.allowance_mode == self.MODE_FIXED_DAILY:
            return f"₹{self.allowance_rate}/day"
        if self.allowance_mode == self.MODE_FIXED_MONTHLY:
            return f"₹{self.allowance_rate}/month"
        return self.get_allowance_mode_display()


class IDCardSettings(models.Model):
    """Singleton (pk=1) holding default Employee ID Card layout and field visibility settings."""

    ORIENTATION_PORTRAIT = "portrait"
    ORIENTATION_LANDSCAPE = "landscape"
    ORIENTATION_CHOICES = [
        (ORIENTATION_PORTRAIT, "Portrait (Vertical · 54 × 86 mm)"),
        (ORIENTATION_LANDSCAPE, "Landscape (Horizontal · 86 × 54 mm)"),
    ]

    STYLE_CLASSIC = "classic"
    STYLE_MODERN = "modern"
    STYLE_LANYARD = "lanyard"
    STYLE_WAVE = "wave"
    STYLE_SIDEBAR = "sidebar"
    STYLE_GRADIENT = "gradient"
    STYLE_GEOMETRIC = "geometric"
    STYLE_BADGE_PILL = "badge_pill"
    STYLE_CORNER_FRAME = "corner_frame"
    STYLE_DARK_HERO = "dark_hero"
    STYLE_CHOICES = [
        (STYLE_WAVE, "Two-Tone Wave (Curved dual-color flow)"),
        (STYLE_BADGE_PILL, "Medical Pill (Floating photo & role pill)"),
        (STYLE_GEOMETRIC, "Geometric Chevron (Sharp angled accents)"),
        (STYLE_CORNER_FRAME, "Architectural Frame (Modern corner blocks)"),
        (STYLE_SIDEBAR, "Executive Split (Vertical colored rail)"),
        (STYLE_GRADIENT, "Aurora Clinical (Gradient & circular ring)"),
        (STYLE_DARK_HERO, "Executive Dark (Deep premium badge)"),
        (STYLE_MODERN, "Modern Clean (White minimalist)"),
        (STYLE_LANYARD, "Hospital Lanyard (Top punch-slot band)"),
        (STYLE_CLASSIC, "Classic Branded (Solid header & footer)"),
    ]

    LANG_EN = "en"
    LANG_MR = "mr"
    LANG_HI = "hi"
    LANG_CUSTOM = "custom"
    LANGUAGE_CHOICES = [
        (LANG_EN, "English"),
        (LANG_MR, "Marathi (मराठी)"),
        (LANG_HI, "Hindi (हिन्दी)"),
        (LANG_CUSTOM, "Custom labels"),
    ]

    STAMP_PHOTO = "photo_corner"
    STAMP_SIGNATURE = "signature"
    STAMP_POSITION_CHOICES = [
        (STAMP_PHOTO, "Bottom corner of photo"),
        (STAMP_SIGNATURE, "Beside authorized signature"),
    ]

    card_title = models.CharField(
        "Card heading", max_length=60, default="EMPLOYEE ID CARD",
        help_text="Heading displayed on the card front (supports English, Hindi & Marathi).",
    )
    org_trust_name = models.CharField(
        "Trust / parent org line", max_length=120, blank=True, default="",
        help_text="Optional small line above company name (e.g. Swami Vivekanand Medical Mission).",
    )
    org_display_name = models.CharField(
        "Card organization name override", max_length=120, blank=True, default="",
        help_text="Optional override for the name printed on cards (useful for Marathi/Hindi name). Blank = Portal company name.",
    )
    org_tagline = models.CharField(
        "Tagline / subtitle override", max_length=160, blank=True, default="",
        help_text="Optional tagline or location line below org name (e.g. Many Hopes... One Hospital).",
    )
    front_footer_text = models.CharField(
        "Front footer text (address / email / phone)", max_length=240, blank=True, default="",
        help_text="Shown in the bottom bar when 'Show front footer' is on. Leave blank to auto-use Company address & email.",
    )
    signatory_label = models.CharField(
        "Signatory title override", max_length=80, blank=True, default="",
        help_text="e.g. Secretary, HR Manager, सेक्रेटरी. Leave blank to use portal default signatory title.",
    )
    orientation = models.CharField(
        "Default orientation", max_length=12, choices=ORIENTATION_CHOICES, default=ORIENTATION_PORTRAIT,
    )
    style = models.CharField(
        "Card layout style", max_length=16, choices=STYLE_CHOICES, default=STYLE_WAVE,
    )
    card_language = models.CharField(
        "Card label language", max_length=10, choices=LANGUAGE_CHOICES, default=LANG_EN,
    )
    accent_color = models.CharField(
        "Primary color", max_length=7, blank=True, default="",
        help_text="Hex color (e.g. #1e40af). Leave blank to use the portal theme color.",
    )
    secondary_color = models.CharField(
        "Secondary accent color", max_length=7, blank=True, default="#f59e0b",
        help_text="Used for ribbons, wave curves, and split stripes (e.g. #ea580c, #0ea5e9, #d97706).",
    )
    label_name = models.CharField("Label: Name", max_length=40, blank=True, default="")
    label_designation = models.CharField("Label: Designation", max_length=40, blank=True, default="")
    label_emp_id = models.CharField("Label: Employee ID", max_length=40, blank=True, default="")
    label_department = models.CharField("Label: Department", max_length=40, blank=True, default="")
    label_branch = models.CharField("Label: Branch", max_length=40, blank=True, default="")
    label_blood_group = models.CharField("Label: Blood group", max_length=40, blank=True, default="")
    label_phone = models.CharField("Label: Contact / Phone", max_length=40, blank=True, default="")
    label_join_date = models.CharField("Label: Join date", max_length=40, blank=True, default="")
    label_validity = models.CharField("Label: Validity", max_length=40, blank=True, default="")
    label_emergency = models.CharField("Label: Emergency contact", max_length=40, blank=True, default="")
    stamp_image = models.BinaryField(null=True, blank=True, editable=False)
    stamp_image_type = models.CharField(max_length=50, blank=True, editable=False)
    stamp_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    show_stamp = models.BooleanField("Show official stamp / seal", default=True)
    stamp_position = models.CharField(
        "Stamp position", max_length=16, choices=STAMP_POSITION_CHOICES, default=STAMP_PHOTO,
    )
    validity_months = models.PositiveSmallIntegerField(
        "Validity period (months)", default=12,
        help_text="Printed validity from join date/issue date (0 = do not show expiry).",
    )
    show_logo = models.BooleanField("Show company logo", default=True)
    show_department = models.BooleanField("Show department", default=True)
    show_designation = models.BooleanField("Show designation", default=True)
    show_branch = models.BooleanField("Show branch / location", default=True)
    show_blood_group = models.BooleanField("Show blood group", default=True)
    show_join_date = models.BooleanField("Show join date", default=True)
    show_phone = models.BooleanField("Show employee contact no.", default=True)
    show_validity_range = models.BooleanField("Show full validity range (From – To)", default=True)
    show_signature_front = models.BooleanField("Show signature on card front", default=True)
    show_front_footer = models.BooleanField("Show address / email footer on card front", default=True)
    show_emergency_contact = models.BooleanField("Show emergency contact (back)", default=True)
    show_address = models.BooleanField("Show employee address (back)", default=True)
    show_rfid_number = models.BooleanField("Show RFID card number (back)", default=True)
    show_signature = models.BooleanField("Show authorized signature (back)", default=True)
    show_both_sides = models.BooleanField("Include back side in print & PDF", default=True)
    show_temp_badge = models.BooleanField("Highlight temporary staff badge", default=True)
    show_qr_code = models.BooleanField("Show QR verification code (back)", default=True)
    show_barcode = models.BooleanField("Show Code 128 barcode (Emp ID)", default=True)
    barcode_position = models.CharField(
        "Barcode position", max_length=10,
        choices=[("front", "Card front"), ("back", "Card back")],
        default="front",
    )
    show_licence_no = models.BooleanField(
        "Show licence / reg. no. (from Licences & Vehicles)", default=False,
    )
    secondary_contact_number = models.CharField(
        "Secondary / helpline phone", max_length=40, blank=True, default="",
        help_text="Optional second number appended to contact phone (e.g. hospital helpline).",
    )
    name_font_scale = models.PositiveSmallIntegerField(
        "Name text size (%)", default=100,
        help_text="Adjust employee name font size (80 to 120%) for long names.",
    )
    duplex_offset_x_mm = models.FloatField(
        "Duplex back-page X offset (mm)", default=0.0,
        help_text="Nudge bulk A4 back sheets horizontally (-15 to +15 mm) to match your printer.",
    )
    duplex_offset_y_mm = models.FloatField(
        "Duplex back-page Y offset (mm)", default=0.0,
        help_text="Nudge bulk A4 back sheets vertically (-15 to +15 mm) to match your printer.",
    )
    allow_self_service_view = models.BooleanField(
        "Employees can view/download their digital ID card", default=True,
    )
    auto_create_asset = models.BooleanField(
        "Auto-create Company Asset when issuing a card", default=True,
        help_text="Creates/updates an 'ID / Access Card' asset linked to the employee for onboarding & offboarding checks.",
    )
    back_note = models.TextField(
        "Back-side return / disclaimer note", blank=True,
        default="This card is the property of the organization. If found, please return it to HR or contact the office below.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "ID Card settings"

    def __str__(self):
        return "ID Card settings"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def resolved_color(self, settings_obj=None):
        import re
        c = (self.accent_color or "").strip()
        if re.match(r"^#[0-9a-fA-F]{6}$", c):
            return c
        from core.models import SystemSetting
        s = settings_obj or SystemSetting.get()
        tc = (s.theme_color or "").strip()
        return tc if re.match(r"^#[0-9a-fA-F]{6}$", tc) else "#4f9a2c"

    def resolved_secondary_color(self):
        import re
        c = (self.secondary_color or "").strip()
        return c if re.match(r"^#[0-9a-fA-F]{6}$", c) else "#f59e0b"

    @property
    def stamp_url(self):
        if self.stamp_image and self.stamp_image_type:
            from django.urls import reverse
            ver = int(self.stamp_updated_at.timestamp()) if self.stamp_updated_at else 1
            return f"{reverse('employees:id_card_stamp')}?v={ver}"
        return ""

    def resolved_labels(self):
        presets = {
            self.LANG_EN: {
                "name": "Name",
                "designation": "Designation",
                "emp_id": "Emp No.",
                "department": "Dept",
                "branch": "Branch",
                "blood_group": "Blood",
                "phone": "Cont No.",
                "join_date": "Joined",
                "validity": "Validity",
                "emergency": "Emergency Contact",
                "address": "Employee Address",
                "rfid": "Card / RFID No.",
                "verify_cap": "SCAN TO VERIFY",
                "temp_pill": "TEMPORARY",
            },
            self.LANG_MR: {
                "name": "नाव",
                "designation": "पदनाम",
                "emp_id": "कर्मचारी क्र.",
                "department": "विभाग",
                "branch": "शाखा",
                "blood_group": "रक्तगट",
                "phone": "संपर्क क्र.",
                "join_date": "रुजू दिनांक",
                "validity": "वैधता",
                "emergency": "आपत्कालीन संपर्क",
                "address": "कर्मचारी पत्ता",
                "rfid": "कार्ड / RFID क्र.",
                "verify_cap": "पडताळणी करा",
                "temp_pill": "तात्पुरते",
            },
            self.LANG_HI: {
                "name": "नाम",
                "designation": "पदनाम",
                "emp_id": "कर्मचारी क्र.",
                "department": "विभाग",
                "branch": "शाखा",
                "blood_group": "रक्त समूह",
                "phone": "संपर्क नं.",
                "join_date": "कार्यग्रहण तिथि",
                "validity": "वैधता",
                "emergency": "आपातकालीन संपर्क",
                "address": "कर्मचारी पता",
                "rfid": "कार्ड / RFID नं.",
                "verify_cap": "सत्यापन करें",
                "temp_pill": "अस्थायी",
            },
        }
        base = dict(presets.get(self.card_language, presets[self.LANG_EN]))
        for key in (
            "name", "designation", "emp_id", "department", "branch",
            "blood_group", "phone", "join_date", "validity", "emergency",
        ):
            custom = (getattr(self, f"label_{key}", "") or "").strip()
            if custom:
                base[key] = custom
        return base


class EmployeeIDCard(models.Model):
    """Issued physical/digital employee ID card record with lifecycle & QR verification token."""

    STATUS_ACTIVE = "active"
    STATUS_REPLACED = "replaced"
    STATUS_LOST = "lost"
    STATUS_REVOKED = "revoked"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_REPLACED, "Replaced"),
        (STATUS_LOST, "Lost"),
        (STATUS_REVOKED, "Revoked"),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="id_cards")
    card_serial = models.CharField("Card serial no.", max_length=40, unique=True)
    issued_date = models.DateField(default=timezone.localdate)
    valid_until = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    verify_token = models.CharField(max_length=64, unique=True, db_index=True)
    reissue_reason = models.CharField(max_length=160, blank=True)
    notes = models.TextField(blank=True)
    printed_at = models.DateTimeField(null=True, blank=True)
    print_count = models.PositiveIntegerField(default=0)
    asset = models.ForeignKey(
        CompanyAsset, null=True, blank=True, on_delete=models.SET_NULL, related_name="issued_id_cards"
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issued_date", "-id"]

    def __str__(self):
        return f"{self.card_serial} - {self.employee.name}"

    @property
    def is_expired(self):
        return bool(self.valid_until and self.valid_until < timezone.localdate())

    @property
    def days_to_expiry(self):
        if not self.valid_until:
            return None
        return (self.valid_until - timezone.localdate()).days

    @property
    def is_expiring_soon(self):
        if self.status != self.STATUS_ACTIVE or not self.valid_until:
            return False
        return 0 <= self.days_to_expiry <= 30

    @property
    def verification_state(self):
        """Public status key used on the QR verification page."""
        if self.status == self.STATUS_REVOKED:
            return "revoked"
        if self.status == self.STATUS_LOST:
            return "lost"
        if self.status == self.STATUS_REPLACED:
            return "replaced"
        if self.employee.status != Employee.STATUS_ACTIVE:
            return "inactive"
        if self.employee.active_suspension:
            return "suspended"
        if self.is_expired:
            return "expired"
        return "valid"

    @classmethod
    def next_serial(cls, year=None):
        yr = year or timezone.localdate().year
        prefix = f"IDC-{yr}-"
        existing = cls.objects.filter(card_serial__startswith=prefix).values_list("card_serial", flat=True)
        nums = []
        for ser in existing:
            tail = ser[len(prefix):]
            if tail.isdigit():
                nums.append(int(tail))
        return f"{prefix}{max(nums, default=0) + 1:04d}"

    @classmethod
    def generate_token(cls):
        import secrets
        for _ in range(10):
            tok = secrets.token_urlsafe(16)
            if not cls.objects.filter(verify_token=tok).exists():
                return tok
        return secrets.token_urlsafe(24)


class IDCardColorRule(models.Model):
    """Optional ID card color override matched by Department and/or Employment Type."""

    department = models.ForeignKey(
        Department, null=True, blank=True, on_delete=models.CASCADE, related_name="id_card_color_rules",
        help_text="Leave blank to apply across all departments.",
    )
    employment_type = models.CharField(
        "Employment type", max_length=12,
        choices=[("", "Any type")] + Employee.EMPLOYMENT_TYPE_CHOICES,
        blank=True, default="",
    )
    primary_color = models.CharField(max_length=7, default="#0f766e")
    secondary_color = models.CharField(max_length=7, default="#14b8a6")
    label = models.CharField("Rule label", max_length=60, blank=True, default="")

    class Meta:
        ordering = ["department__name", "employment_type", "id"]

    def __str__(self):
        parts = []
        if self.department_id:
            parts.append(self.department.name)
        if self.employment_type:
            parts.append(dict(Employee.EMPLOYMENT_TYPE_CHOICES).get(self.employment_type, self.employment_type))
        return " / ".join(parts) or self.label or f"Rule #{self.pk}"


class IDCardPreset(models.Model):
    """Named saved ID card design preset for quick one-click switching."""

    name = models.CharField(max_length=80, unique=True)
    config = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class VisitorPass(models.Model):
    """Quick printable temporary pass for visitors, vendors, interns, or contractors."""

    TYPE_VISITOR = "visitor"
    TYPE_VENDOR = "vendor"
    TYPE_INTERN = "intern"
    TYPE_CONTRACTOR = "contractor"
    TYPE_CHOICES = [
        (TYPE_VISITOR, "Visitor"),
        (TYPE_VENDOR, "Vendor"),
        (TYPE_INTERN, "Intern / Trainee"),
        (TYPE_CONTRACTOR, "Contractor"),
    ]
    STATUS_ACTIVE = "active"
    STATUS_CHECKED_OUT = "checked_out"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_CHECKED_OUT, "Checked out"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    pass_no = models.CharField(max_length=32, unique=True)
    visitor_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=30, blank=True)
    organization = models.CharField("Company / organization", max_length=120, blank=True)
    pass_type = models.CharField(max_length=15, choices=TYPE_CHOICES, default=TYPE_VISITOR)
    purpose = models.CharField(max_length=160, blank=True)
    host_employee = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL, related_name="hosted_passes",
    )
    valid_from = models.DateTimeField(default=timezone.now)
    valid_until = models.DateTimeField()
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    verify_token = models.CharField(max_length=64, unique=True, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.pass_no} - {self.visitor_name}"

    @property
    def is_expired(self):
        return timezone.now() > self.valid_until

    @classmethod
    def next_pass_no(cls):
        yr = timezone.localdate().year
        prefix = f"VP-{yr}-"
        nums = []
        for s in cls.objects.filter(pass_no__startswith=prefix).values_list("pass_no", flat=True):
            tail = s[len(prefix):]
            if tail.isdigit():
                nums.append(int(tail))
        return f"{prefix}{max(nums, default=0) + 1:04d}"

    @classmethod
    def generate_token(cls):
        import secrets
        return secrets.token_urlsafe(16)
