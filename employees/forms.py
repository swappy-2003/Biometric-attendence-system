from django import forms
from django.contrib.auth import get_user_model

from core.forms import BootstrapMixin
from core.images import detect_image_mime, validate_uploaded_image
from devices.models import Device

from .models import (FINGER_CHOICES, Announcement, BackgroundCheck, Candidate, CompanyAsset, Department,
                     Designation, Employee, EmployeeDocument, HelpdeskTicket, InsuranceClaim, InsuranceEnrollment,
                     InsurancePolicy, InsuranceSettings, IssuedLetter, JobOpening, LetterTemplate, LicenceVehicle,
                     Location, Meeting, PerformanceGoal, PerformanceReview)


class EmployeeForm(BootstrapMixin, forms.ModelForm):
    photo_upload = forms.FileField(
        label="Employee photo",
        required=False,
        widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg,image/webp,image/gif"}),
        help_text="PNG, JPG, WebP or GIF (max 1 MB).",
    )
    clear_photo = forms.BooleanField(label="Remove current photo", required=False)

    class Meta:
        model = Employee
        fields = [
            "device_user_id", "name", "location", "department", "designation", "employment_type", "shift", "email", "phone",
            "birthday", "join_date", "probation_end_date", "exit_date", "gender", "reporting_manager",
            "emergency_contact_name", "emergency_contact_phone", "address",
            "bank_name", "bank_account_number", "bank_ifsc", "tax_id", "uan_number", "esi_number",
            "status", "card_number", "device_password", "privilege", "sync_to_all_devices", "devices", "notes",
        ]
        widgets = {
            "birthday": forms.DateInput(attrs={"type": "date"}),
            "join_date": forms.DateInput(attrs={"type": "date"}),
            "probation_end_date": forms.DateInput(attrs={"type": "date"}),
            "exit_date": forms.DateInput(attrs={"type": "date"}),
            "address": forms.Textarea(attrs={"rows": 2}),
            "devices": forms.CheckboxSelectMultiple,
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["devices"].queryset = Device.objects.filter(is_active=True)
        mgr_qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        if self.instance.pk:
            mgr_qs = mgr_qs.exclude(pk=self.instance.pk)
        self.fields["reporting_manager"].queryset = mgr_qs
        from core.models import SystemSetting
        auto = SystemSetting.get().auto_shift_detection
        self.fields["shift"].empty_label = "Auto-detect from punches" if auto else "Default shift"
        self.fields["shift"].help_text = (
            "Choose a fixed shift, or leave on auto-detect: each day's shift is picked from the first punch."
            if auto else "Leave empty to use the default shift.")
        self.fields["card_number"].required = False
        self.fields["employment_type"].required = False
        if self.instance.pk:
            self.fields["device_user_id"].disabled = True
            self.fields["device_user_id"].help_text = (
                "The device ID cannot be changed after creation (it identifies the person on every device)."
            )
        else:
            if not self.initial.get("device_user_id"):
                self.fields["device_user_id"].initial = suggest_next_user_id()
            self.fields["sync_to_all_devices"].initial = False

    def clean_device_user_id(self):
        value = self.cleaned_data["device_user_id"]
        if self.instance.pk:
            return self.instance.device_user_id  # never changed; may contain legacy characters from a device
        value = value.strip()
        if not value.isascii() or not value.isalnum():
            raise forms.ValidationError("Use letters and digits only (numbers recommended).")
        return value

    def clean_card_number(self):
        return self.cleaned_data.get("card_number") or 0

    def clean_employment_type(self):
        return self.cleaned_data.get("employment_type") or Employee.TYPE_PERMANENT

    def clean_photo_upload(self):
        return validate_uploaded_image(self.cleaned_data.get("photo_upload"), label="Photo")

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Name is required.")
        return name


def suggest_next_user_id():
    numbers = [int(x) for x in Employee.objects.values_list("device_user_id", flat=True) if x.isdigit()]
    return str(max(numbers, default=0) + 1)


class DepartmentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name", "code", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 2})}


class DesignationForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Designation
        fields = ["name"]


class LocationForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Location
        fields = ["name", "code", "address", "timezone_name", "latitude", "longitude", "geofence_radius_m", "is_active"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}


class EnrollForm(BootstrapMixin, forms.Form):
    device = forms.ModelChoiceField(queryset=Device.objects.none())
    finger_index = forms.TypedChoiceField(choices=FINGER_CHOICES, coerce=int, initial=6, label="Finger")
    replace = forms.BooleanField(required=False, help_text="Register a new scan in place of this fingerprint.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["device"].queryset = Device.objects.filter(is_active=True, read_only=False)


class LoginAccountForm(BootstrapMixin, forms.Form):
    username = forms.CharField(max_length=150)
    password = forms.CharField(widget=forms.PasswordInput, min_length=6, required=False,
                               help_text="Leave empty to keep the current password.")

    def __init__(self, *args, employee=None, **kwargs):
        self.employee = employee
        super().__init__(*args, **kwargs)

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        User = get_user_model()
        qs = User.objects.filter(username__iexact=username)
        if self.employee and self.employee.user_id:
            qs = qs.exclude(pk=self.employee.user_id)
        if qs.exists():
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean_password(self):
        password = self.cleaned_data.get("password")
        if password:
            from django.contrib.auth.password_validation import validate_password
            validate_password(password)
        return password

    def clean(self):
        data = super().clean()
        if not (self.employee and self.employee.user_id) and not data.get("password"):
            self.add_error("password", "Password is required for a new account.")
        return data


class EmployeeImportForm(BootstrapMixin, forms.Form):
    file = forms.FileField(
        label="CSV or Excel (.xlsx) file",
        help_text="Upload a .csv or .xlsx file using the sample template columns.",
    )
    update_existing = forms.BooleanField(
        required=False, initial=False,
        label="Update existing employees when Employee ID already exists",
    )

    def clean_file(self):
        f = self.cleaned_data["file"]
        name = (f.name or "").lower()
        if not (name.endswith(".csv") or name.endswith(".xlsx")):
            raise forms.ValidationError("Please upload a .csv or .xlsx file.")
        return f


class LetterTemplateForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = LetterTemplate
        fields = ["name", "category", "subject", "body", "signatory_name", "signatory_title", "show_logo"]
        widgets = {"body": forms.Textarea(attrs={"rows": 10})}


class IssueLetterForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = IssuedLetter
        fields = ["template", "title", "subject", "rendered_body", "signatory_name", "signatory_title", "show_logo", "issued_date"]
        widgets = {
            "rendered_body": forms.Textarea(attrs={"rows": 10}),
            "issued_date": forms.DateInput(attrs={"type": "date"}),
        }


class EmployeeDocumentForm(BootstrapMixin, forms.ModelForm):
    upload = forms.FileField(
        label="File (PDF or image, max 5 MB)",
        widget=forms.ClearableFileInput(attrs={"accept": "application/pdf,image/png,image/jpeg,image/webp,image/gif"}),
    )

    class Meta:
        model = EmployeeDocument
        fields = ["title", "doc_type"]

    def clean_upload(self):
        f = self.cleaned_data.get("upload")
        if not f:
            raise forms.ValidationError("Choose a file to upload.")
        if f.size > 5 * 1024 * 1024:
            raise forms.ValidationError("File must be 5 MB or smaller.")
        raw = f.read()
        if raw.startswith(b"%PDF-"):
            mime = "application/pdf"
        else:
            mime = detect_image_mime(raw)
        if not mime:
            raise forms.ValidationError("Unsupported file format. Upload a PDF, PNG, JPG, WebP, or GIF file.")
        return (f.name or "document", raw, mime)


class CompanyAssetForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = CompanyAsset
        fields = ["asset_tag", "name", "category", "serial_number", "assigned_to", "assigned_date", "status", "notes"]
        widgets = {
            "assigned_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class InsurancePolicyForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsurancePolicy
        fields = [
            "policy_number", "provider", "policy_type", "employee",
            "coverage_amount", "premium_amount", "start_date", "expiry_date", "status", "notes",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "expiry_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class JobOpeningForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = JobOpening
        fields = ["title", "department", "location", "employment_type", "openings_count", "status", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class CandidateForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Candidate
        fields = ["job", "name", "email", "phone", "source", "stage", "interview_date", "notes"]
        widgets = {
            "interview_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job"].queryset = JobOpening.objects.order_by("-created_at")


class PerformanceGoalForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceGoal
        fields = ["employee", "title", "cycle", "due_date", "progress", "status", "notes"]
        widgets = {
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "progress": forms.NumberInput(attrs={"min": 0, "max": 100}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")

    def clean_progress(self):
        val = self.cleaned_data.get("progress") or 0
        return max(0, min(100, val))


class PerformanceReviewForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceReview
        fields = ["employee", "reviewer", "cycle", "review_date", "rating", "strengths", "improvements", "status"]
        widgets = {
            "review_date": forms.DateInput(attrs={"type": "date"}),
            "strengths": forms.Textarea(attrs={"rows": 3}),
            "improvements": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["employee"].queryset = qs
        self.fields["reviewer"].queryset = qs


class MeetingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Meeting
        fields = [
            "title", "meeting_type", "location", "organizer", "attendees",
            "scheduled_at", "duration_minutes", "room_or_link", "minutes", "status",
        ]
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "minutes": forms.Textarea(attrs={"rows": 3}),
            "attendees": forms.SelectMultiple(attrs={"size": 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["organizer"].queryset = qs
        self.fields["attendees"].queryset = qs


class AnnouncementForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ["title", "category", "location", "publish_date", "message", "pinned", "is_active"]
        widgets = {
            "publish_date": forms.DateInput(attrs={"type": "date"}),
            "message": forms.Textarea(attrs={"rows": 4}),
        }


class HelpdeskTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["employee", "title", "category", "priority", "description", "status", "resolution_notes"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "resolution_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["title", "category", "priority", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Describe your HR / IT / payroll question..."}),
        }


class InsuranceSettingsForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceSettings
        fields = [
            "employees_view_documents",
            "employees_manage_dependents",
            "employees_manage_nominees",
            "employees_submit_claims",
            "allow_expired_enrollment",
            "payroll_deduction_name",
        ]


class InsuranceEnrollmentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceEnrollment
        fields = [
            "policy", "employee", "member_id", "enrolled_date",
            "employee_premium_monthly", "dependents", "nominees", "status",
        ]
        widgets = {
            "enrolled_date": forms.DateInput(attrs={"type": "date"}),
            "dependents": forms.Textarea(attrs={"rows": 2}),
            "nominees": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        cfg = InsuranceSettings.get()
        if not cfg.allow_expired_enrollment:
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE)


class InsuranceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "employee", "claim_date", "claim_amount", "approved_amount", "reason", "status", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "claim_date", "claim_amount", "reason", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, employee=None, **kwargs):
        super().__init__(*args, **kwargs)
        if employee is not None:
            enrolled_ids = employee.insurance_enrollments.filter(status=InsuranceEnrollment.STATUS_ACTIVE).values_list("policy_id", flat=True)
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(
                id__in=list(enrolled_ids) + list(InsurancePolicy.objects.filter(employee=employee).values_list("id", flat=True))
            )


class LicenceVehicleForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = LicenceVehicle
        fields = [
            "record_type", "title", "identifier", "employee", "issuing_authority",
            "issue_date", "expiry_date", "insurance_expiry", "status", "notes",
        ]
        widgets = {
            "issue_date": forms.DateInput(attrs={"type": "date"}),
            "expiry_date": forms.DateInput(attrs={"type": "date"}),
            "insurance_expiry": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class JobOpeningForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = JobOpening
        fields = ["title", "department", "location", "employment_type", "openings_count", "status", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class CandidateForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Candidate
        fields = ["job", "name", "email", "phone", "source", "stage", "interview_date", "notes"]
        widgets = {
            "interview_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job"].queryset = JobOpening.objects.order_by("-created_at")


class PerformanceGoalForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceGoal
        fields = ["employee", "title", "cycle", "due_date", "progress", "status", "notes"]
        widgets = {
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "progress": forms.NumberInput(attrs={"min": 0, "max": 100}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")

    def clean_progress(self):
        val = self.cleaned_data.get("progress") or 0
        return max(0, min(100, val))


class PerformanceReviewForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceReview
        fields = ["employee", "reviewer", "cycle", "review_date", "rating", "strengths", "improvements", "status"]
        widgets = {
            "review_date": forms.DateInput(attrs={"type": "date"}),
            "strengths": forms.Textarea(attrs={"rows": 3}),
            "improvements": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["employee"].queryset = qs
        self.fields["reviewer"].queryset = qs


class MeetingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Meeting
        fields = [
            "title", "meeting_type", "location", "organizer", "attendees",
            "scheduled_at", "duration_minutes", "room_or_link", "minutes", "status",
        ]
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "minutes": forms.Textarea(attrs={"rows": 3}),
            "attendees": forms.SelectMultiple(attrs={"size": 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["organizer"].queryset = qs
        self.fields["attendees"].queryset = qs


class AnnouncementForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ["title", "category", "location", "publish_date", "message", "pinned", "is_active"]
        widgets = {
            "publish_date": forms.DateInput(attrs={"type": "date"}),
            "message": forms.Textarea(attrs={"rows": 4}),
        }


class HelpdeskTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["employee", "title", "category", "priority", "description", "status", "resolution_notes"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "resolution_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["title", "category", "priority", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Describe your HR / IT / payroll question..."}),
        }


class InsuranceSettingsForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceSettings
        fields = [
            "employees_view_documents",
            "employees_manage_dependents",
            "employees_manage_nominees",
            "employees_submit_claims",
            "allow_expired_enrollment",
            "payroll_deduction_name",
        ]


class InsuranceEnrollmentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceEnrollment
        fields = [
            "policy", "employee", "member_id", "enrolled_date",
            "employee_premium_monthly", "dependents", "nominees", "status",
        ]
        widgets = {
            "enrolled_date": forms.DateInput(attrs={"type": "date"}),
            "dependents": forms.Textarea(attrs={"rows": 2}),
            "nominees": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        cfg = InsuranceSettings.get()
        if not cfg.allow_expired_enrollment:
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE)


class InsuranceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "employee", "claim_date", "claim_amount", "approved_amount", "reason", "status", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "claim_date", "claim_amount", "reason", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, employee=None, **kwargs):
        super().__init__(*args, **kwargs)
        if employee is not None:
            enrolled_ids = employee.insurance_enrollments.filter(status=InsuranceEnrollment.STATUS_ACTIVE).values_list("policy_id", flat=True)
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(
                id__in=list(enrolled_ids) + list(InsurancePolicy.objects.filter(employee=employee).values_list("id", flat=True))
            )


class BackgroundCheckForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = BackgroundCheck
        fields = [
            "employee", "check_type", "agency", "reference_no",
            "requested_date", "completed_date", "status", "notes",
        ]
        widgets = {
            "requested_date": forms.DateInput(attrs={"type": "date"}),
            "completed_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class JobOpeningForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = JobOpening
        fields = ["title", "department", "location", "employment_type", "openings_count", "status", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class CandidateForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Candidate
        fields = ["job", "name", "email", "phone", "source", "stage", "interview_date", "notes"]
        widgets = {
            "interview_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job"].queryset = JobOpening.objects.order_by("-created_at")


class PerformanceGoalForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceGoal
        fields = ["employee", "title", "cycle", "due_date", "progress", "status", "notes"]
        widgets = {
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "progress": forms.NumberInput(attrs={"min": 0, "max": 100}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")

    def clean_progress(self):
        val = self.cleaned_data.get("progress") or 0
        return max(0, min(100, val))


class PerformanceReviewForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = PerformanceReview
        fields = ["employee", "reviewer", "cycle", "review_date", "rating", "strengths", "improvements", "status"]
        widgets = {
            "review_date": forms.DateInput(attrs={"type": "date"}),
            "strengths": forms.Textarea(attrs={"rows": 3}),
            "improvements": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["employee"].queryset = qs
        self.fields["reviewer"].queryset = qs


class MeetingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Meeting
        fields = [
            "title", "meeting_type", "location", "organizer", "attendees",
            "scheduled_at", "duration_minutes", "room_or_link", "minutes", "status",
        ]
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "minutes": forms.Textarea(attrs={"rows": 3}),
            "attendees": forms.SelectMultiple(attrs={"size": 5}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["organizer"].queryset = qs
        self.fields["attendees"].queryset = qs


class AnnouncementForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ["title", "category", "location", "publish_date", "message", "pinned", "is_active"]
        widgets = {
            "publish_date": forms.DateInput(attrs={"type": "date"}),
            "message": forms.Textarea(attrs={"rows": 4}),
        }


class HelpdeskTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["employee", "title", "category", "priority", "description", "status", "resolution_notes"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "resolution_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceTicketForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = HelpdeskTicket
        fields = ["title", "category", "priority", "description"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Describe your HR / IT / payroll question..."}),
        }


class InsuranceSettingsForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceSettings
        fields = [
            "employees_view_documents",
            "employees_manage_dependents",
            "employees_manage_nominees",
            "employees_submit_claims",
            "allow_expired_enrollment",
            "payroll_deduction_name",
        ]


class InsuranceEnrollmentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceEnrollment
        fields = [
            "policy", "employee", "member_id", "enrolled_date",
            "employee_premium_monthly", "dependents", "nominees", "status",
        ]
        widgets = {
            "enrolled_date": forms.DateInput(attrs={"type": "date"}),
            "dependents": forms.Textarea(attrs={"rows": 2}),
            "nominees": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        cfg = InsuranceSettings.get()
        if not cfg.allow_expired_enrollment:
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE)


class InsuranceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "employee", "claim_date", "claim_amount", "approved_amount", "reason", "status", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class SelfServiceClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = InsuranceClaim
        fields = ["policy", "claim_date", "claim_amount", "reason", "notes"]
        widgets = {
            "claim_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, employee=None, **kwargs):
        super().__init__(*args, **kwargs)
        if employee is not None:
            enrolled_ids = employee.insurance_enrollments.filter(status=InsuranceEnrollment.STATUS_ACTIVE).values_list("policy_id", flat=True)
            self.fields["policy"].queryset = InsurancePolicy.objects.filter(
                id__in=list(enrolled_ids) + list(InsurancePolicy.objects.filter(employee=employee).values_list("id", flat=True))
            )
