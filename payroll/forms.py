from django import forms

from core.forms import BootstrapMixin
from core.models import SystemSetting
from employees.models import Employee

from .models import EmployeeLoan, EmployeeSalary, ExpenseClaim, Payslip, SalaryComponent, SalaryStructure


class SalaryComponentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SalaryComponent
        fields = [
            "name", "code", "kind", "calc_type", "default_amount",
            "wage_cap", "min_gross", "gross_limit",
            "is_pro_rata", "sort_order", "is_active",
        ]

    def clean_code(self):
        return self.cleaned_data["code"].strip().upper()


class SalaryStructureForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SalaryStructure
        fields = ["name", "description", "overtime_hourly_rate", "late_penalty_after", "is_active"]


class EmployeeSalaryForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = EmployeeSalary
        fields = ["employee", "structure", "basic_override", "overtime_hourly_rate", "effective_from"]
        widgets = {"effective_from": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
        self.fields["structure"].queryset = SalaryStructure.objects.filter(is_active=True).order_by("name")


class PayslipAdjustForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Payslip
        fields = ["bonus", "arrears", "other_deduction", "leave_encashed_days", "remarks"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["leave_encashed_days"].required = False
        self.fields["arrears"].required = False

    def clean_leave_encashed_days(self):
        return self.cleaned_data.get("leave_encashed_days") or 0

    def clean_arrears(self):
        return self.cleaned_data.get("arrears") or 0


class EmployeeLoanForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = EmployeeLoan
        fields = ["employee", "title", "total_amount", "monthly_emi", "start_month", "notes"]
        widgets = {"start_month": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")


class ExpenseClaimForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = ExpenseClaim
        fields = ["title", "category", "amount", "expense_date", "description"]
        widgets = {
            "expense_date": forms.DateInput(attrs={"type": "date"}),
            "description": forms.Textarea(attrs={"rows": 2}),
        }


class PayslipTemplateForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "payslip_style", "payslip_title", "payslip_accent_color", "payslip_currency_label",
            "signatory_title", "show_logo_on_payslip", "payslip_show_bank_details",
            "payslip_show_leave_summary", "payslip_show_ytd", "payslip_show_amount_in_words",
            "payslip_show_signature", "payslip_footer_note",
        ]
        widgets = {
            "payslip_accent_color": forms.TextInput(attrs={"placeholder": "Leave blank to use portal theme color (e.g. #1e40af)"}),
            "payslip_footer_note": forms.TextInput(attrs={"placeholder": "e.g. Computer-generated payslip; no signature required."}),
        }

    def clean_payslip_accent_color(self):
        val = (self.cleaned_data.get("payslip_accent_color") or "").strip()
        if not val:
            return ""
        if len(val) != 7 or not val.startswith("#") or not all(c in "0123456789abcdefABCDEF" for c in val[1:]):
            raise forms.ValidationError("Enter a valid 6-digit hex color like #1e40af, or leave blank.")
        return val.lower()

    def clean_payslip_title(self):
        return (self.cleaned_data.get("payslip_title") or "").strip() or "PAY SLIP"

    def clean_payslip_currency_label(self):
        return (self.cleaned_data.get("payslip_currency_label") or "").strip() or "RS."
