from django import forms

from core.forms import BootstrapMixin
from core.models import SystemSetting
from employees.models import Employee

from .models import (ComponentRule, EmployeeLoan, EmployeeSalary, ExpenseClaim, Payslip,
                     SalaryComponent, SalaryStructure)


class SalaryComponentForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = SalaryComponent
        fields = [
            "name", "code", "kind", "calc_type", "formula", "default_amount",
            "wage_cap", "min_gross", "gross_limit",
            "is_pro_rata", "sort_order", "is_active",
        ]
        widgets = {
            "formula": forms.TextInput(attrs={"placeholder": "e.g. BASIC + DA + HRA", "class": "form-control font-monospace"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs = SalaryComponent.objects.filter(is_active=True, kind=SalaryComponent.KIND_EARNING).order_by("sort_order", "code")
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        self.earning_components = list(qs)

    def clean_code(self):
        return self.cleaned_data["code"].strip().upper()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("calc_type") == SalaryComponent.CALC_PCT_CUSTOM:
            formula = (cleaned.get("formula") or "").strip()
            if not formula:
                self.add_error("formula", "Enter a formula (e.g. BASIC + DA + HRA).")
            else:
                from .engine import eval_component_formula
                known = {c.code.upper(): 0 for c in SalaryComponent.objects.all()}
                try:
                    eval_component_formula(formula, known)
                except Exception as exc:
                    self.add_error("formula", f"Invalid formula: {exc}")
        return cleaned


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
        fields = [
            "overtime_pay_override", "bonus", "arrears", "other_deduction",
            "leave_encashed_days", "is_on_hold", "hold_reason", "remarks",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["leave_encashed_days"].required = False
        self.fields["arrears"].required = False
        self.fields["overtime_pay_override"].required = False

    def clean_overtime_pay_override(self):
        val = self.cleaned_data.get("overtime_pay_override")
        if val is not None and val < 0:
            raise forms.ValidationError("Overtime pay cannot be negative.")
        return val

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


class ComponentRuleForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = ComponentRule
        fields = ["component", "name", "condition_type", "threshold", "action", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["component"].queryset = SalaryComponent.objects.filter(is_active=True).order_by("sort_order", "code")
