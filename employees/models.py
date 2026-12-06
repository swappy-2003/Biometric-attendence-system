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


class Employee(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Active"), (STATUS_INACTIVE, "Inactive / left")]

    TYPE_PERMANENT = "permanent"
    TYPE_TEMPORARY = "temporary"
    EMPLOYMENT_TYPE_CHOICES = [(TYPE_PERMANENT, "Permanent"), (TYPE_TEMPORARY, "Temporary")]

    GENDER_CHOICES = [("", "—"), ("male", "Male"), ("female", "Female"), ("other", "Other")]

    device_user_id = models.CharField(
        "Employee ID (device PIN)", max_length=24, unique=True,
        help_text="The user ID stored on the biometric devices. Must be the same on every device.",
    )
    name = models.CharField(max_length=120)
    department = models.ForeignKey(Department, null=True, blank=True, on_delete=models.SET_NULL, related_name="employees")
    designation = models.ForeignKey(Designation, null=True, blank=True, on_delete=models.SET_NULL, related_name="employees")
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
    exit_date = models.DateField("Exit / leaving date", null=True, blank=True)
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, blank=True)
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

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=120)
    doc_type = models.CharField("Category", max_length=20, choices=TYPE_CHOICES, default="other")
    file_name = models.CharField(max_length=160)
    content_type = models.CharField(max_length=80)
    file_data = models.BinaryField()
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
