import re

from django import forms

from .images import validate_uploaded_image
from .models import EmailContact, SystemSetting

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class BootstrapMixin:
    """Adds Bootstrap 5 classes to every widget."""

    SEARCHABLE_FIELD_NAMES = {"employee", "assigned_to", "reviewer", "manager", "user"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            w = field.widget
            if isinstance(w, (forms.CheckboxInput,)):
                w.attrs.setdefault("class", "form-check-input")
            elif isinstance(w, forms.CheckboxSelectMultiple):
                pass
            elif isinstance(w, (forms.Select, forms.SelectMultiple)):
                w.attrs.setdefault("class", "form-select")
                if not isinstance(w, forms.SelectMultiple):
                    qs_model = getattr(getattr(field, "queryset", None), "model", None)
                    model_name = getattr(qs_model, "__name__", "")
                    if name in self.SEARCHABLE_FIELD_NAMES or model_name in {"Employee", "User"}:
                        w.attrs.setdefault("data-searchable", "true")
                        label = (field.label or name.replace("_", " ")).lower()
                        w.attrs.setdefault("data-search-placeholder", f"Search {label}…")
            else:
                w.attrs.setdefault("class", "form-control")


class SystemSettingForm(BootstrapMixin, forms.ModelForm):
    THEME_PRESETS = [
        ("#4f9a2c", "Forest Green"),
        ("#2563eb", "Ocean Blue"),
        ("#4f46e5", "Indigo"),
        ("#0d9488", "Teal"),
        ("#d97706", "Amber"),
        ("#dc2626", "Crimson"),
        ("#475569", "Slate"),
    ]

    logo_upload = forms.FileField(
        label="Company icon / logo",
        required=False,
        widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg,image/webp,image/gif,image/x-icon"}),
        help_text="PNG, JPG, WebP, GIF or ICO (max 1 MB). Shown in the sidebar, sign-in page, payslips, and HR letters.",
    )
    clear_logo = forms.BooleanField(label="Remove custom logo (use default icon)", required=False)
    signature_upload = forms.FileField(
        label="Authorized signature / stamp",
        required=False,
        widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg,image/webp,image/gif"}),
        help_text="PNG or JPG (max 1 MB). Printed at the bottom of payslips and HR letters.",
    )
    clear_signature = forms.BooleanField(label="Remove signature image", required=False)

    class Meta:
        model = SystemSetting
        fields = [
            "company_name", "company_subtitle", "signatory_title",
            "company_phone", "company_email", "company_website", "company_address",
            "show_logo_on_payslip", "theme_color", "time_format",
            "speak_on_punch", "speaker_language", "speaker_welcome_template", "speaker_late_template", "speaker_goodbye_template",
            "default_shift", "auto_shift_detection", "duplicate_punch_minutes",
            "auto_attendance_sync", "attendance_sync_interval", "auto_user_sync",
            "user_sync_interval", "push_on_employee_save", "device_timeout",
            "smtp_host", "smtp_port", "smtp_security", "smtp_username", "smtp_password", "smtp_from_email",
            "default_email_to", "default_email_cc", "default_email_bcc",
            "auto_send_celebration_wishes",
        ]
        widgets = {
            "theme_color": forms.TextInput(attrs={"type": "color", "class": "form-control form-control-color"}),
            "smtp_password": forms.PasswordInput(
                render_value=False,
                attrs={"placeholder": "Leave blank to keep saved password", "autocomplete": "new-password"},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["smtp_password"].required = False

    def clean_smtp_password(self):
        val = self.cleaned_data.get("smtp_password")
        if val:
            return val
        return self.instance.smtp_password if self.instance and self.instance.pk else ""

    def clean_theme_color(self):
        v = (self.cleaned_data.get("theme_color") or "").strip()
        if not _HEX_COLOR_RE.match(v):
            raise forms.ValidationError("Choose a valid hex color (e.g. #4f9a2c).")
        return v.lower()

    def clean_logo_upload(self):
        return validate_uploaded_image(self.cleaned_data.get("logo_upload"), label="Logo")

    def clean_signature_upload(self):
        return validate_uploaded_image(self.cleaned_data.get("signature_upload"), label="Signature")

    def clean_attendance_sync_interval(self):
        v = self.cleaned_data["attendance_sync_interval"]
        if v < 1:
            raise forms.ValidationError("Minimum 1 minute.")
        return v

    def clean_user_sync_interval(self):
        v = self.cleaned_data["user_sync_interval"]
        if v < 5:
            raise forms.ValidationError("Minimum 5 minutes.")
        return v


class EmailContactForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = EmailContact
        fields = ["alias", "name", "email"]

    def clean_alias(self):
        v = (self.cleaned_data.get("alias") or "").strip().lower()
        if not v or any(c.isspace() for c in v) or "@" in v or "," in v:
            raise forms.ValidationError("Use a single keyword without spaces or '@' (e.g. hr, director).")
        return v


class FirstRunForm(BootstrapMixin, forms.Form):
    """First-time setup: the main administrator account."""

    company_name = forms.CharField(label="Company name", max_length=120, initial="My Company")
    username = forms.CharField(label="Administrator username", max_length=150, initial="admin",
                               help_text="Letters, digits and @ . + - _ only.")
    email = forms.EmailField(label="Administrator email")
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                                help_text="At least 8 characters; not a common password, not only numbers.")
    password2 = forms.CharField(label="Repeat password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    setup_code = forms.CharField(label="Setup code", required=False, max_length=64,
                                 help_text="Shown in the server log and in var/setup-code.txt "
                                           "(or run: manage.py setup_code).")

    def __init__(self, *args, code_required=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.code_required = code_required
        if code_required:
            self.fields["setup_code"].required = True
        else:
            del self.fields["setup_code"]

    def clean_username(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.validators import UnicodeUsernameValidator
        username = self.cleaned_data["username"].strip()
        UnicodeUsernameValidator()(username)
        if get_user_model().objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("This username already exists.")
        return username

    def clean_setup_code(self):
        from .firstrun import check_setup_code
        code = self.cleaned_data.get("setup_code")
        if not check_setup_code(code):
            raise forms.ValidationError("The setup code is not correct.")
        return code

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The passwords do not match.")
        elif p1 and data.get("username"):
            from django.contrib.auth import get_user_model
            from django.contrib.auth.password_validation import validate_password
            try:
                validate_password(p1, get_user_model()(username=data["username"], email=data.get("email", "")))
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data
