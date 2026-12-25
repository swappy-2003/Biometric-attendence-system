from django import forms

from core.forms import BootstrapMixin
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
