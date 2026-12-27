import calendar
import datetime as dt

from django import forms
from django.utils import timezone

from core.forms import BootstrapMixin
from employees.models import Employee

from .models import Holiday, LeaveRequest, LeaveType, RegularizationRequest, ScheduledReport, Shift


class ShiftForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Shift
        fields = ["name", "start_time", "end_time", "grace_in_minutes", "grace_out_minutes",
                  "full_day_minutes", "half_day_minutes", "overtime_after_minutes", "shift_allowance",
                  "weekly_offs", "auto_detect", "detect_before_minutes", "detect_after_minutes"]
        widgets = {"start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
                   "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
                   "shift_allowance": forms.NumberInput(attrs={"placeholder": "e.g. 50.00", "step": "0.01", "min": "0"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["full_day_minutes"].required = False
        self.fields["half_day_minutes"].required = False
        self.fields["shift_allowance"].required = False

    def clean_shift_allowance(self):
        return self.cleaned_data.get("shift_allowance") or 0

    def clean(self):
        cleaned = super().clean()
        st = cleaned.get("start_time")
        et = cleaned.get("end_time")
        if st and et:
            s_dt = dt.datetime.combine(dt.date.today(), st)
            e_dt = dt.datetime.combine(dt.date.today(), et)
            if e_dt <= s_dt:
                e_dt += dt.timedelta(days=1)
            total = int((e_dt - s_dt).total_seconds() // 60)
            if cleaned.get("full_day_minutes") is None:
                cleaned["full_day_minutes"] = total
            if cleaned.get("half_day_minutes") is None:
                cleaned["half_day_minutes"] = total // 2
        return cleaned


class HolidayForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Holiday
        fields = ["date", "name"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}


class LeaveTypeForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = LeaveType
        fields = ["name", "code", "annual_quota", "monthly_quota", "is_paid"]


class ManualPunchForm(BootstrapMixin, forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.filter(status="active"))
    punch_time = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))
    punch_state = forms.TypedChoiceField(choices=[(0, "Check-in"), (1, "Check-out")], coerce=int)
    note = forms.CharField(max_length=200, help_text="Reason (kept in the audit log).")

    def clean_punch_time(self):
        value = self.cleaned_data["punch_time"]
        if value > timezone.now() + dt.timedelta(minutes=5):
            raise forms.ValidationError("Punch time cannot be in the future.")
        return value


class LeaveRequestForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = LeaveRequest
        fields = ["employee", "leave_type", "start_date", "end_date", "reason"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "reason": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, employee=None, enforce_quota=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.enforce_quota = enforce_quota
        if employee is not None:
            self.instance.employee = employee
            del self.fields["employee"]
        else:
            self.fields["employee"].queryset = Employee.objects.filter(status="active")

    def clean(self):
        data = super().clean()
        emp = data.get("employee") or getattr(self.instance, "employee", None)
        start, end = data.get("start_date"), data.get("end_date")
        if emp and start and end:
            if end < start:
                self.add_error("end_date", "End date must be on or after start date.")
            elif LeaveRequest.objects.filter(
                employee=emp, status__in=["pending", "approved"], start_date__lte=end, end_date__gte=start
            ).exclude(pk=self.instance.pk).exists():
                raise forms.ValidationError("There is already a leave request covering these dates.")
            elif self.enforce_quota and data.get("leave_type"):
                lt = data["leave_type"]
                if lt.annual_quota:
                    from .views import leave_balances
                    bal = next((b for b in leave_balances(emp, start.year) if b["type"].pk == lt.pk), None)
                    req_days = (end - start).days + 1
                    if bal and bal["left"] is not None and req_days > bal["left"]:
                        raise forms.ValidationError(
                            f"Only {bal['left']} day(s) of {lt.name} remaining for {start.year} (requested {req_days})."
                        )
                if lt.monthly_quota:
                    self._validate_monthly_quota(emp, lt, start, end)
        return data

    def _validate_monthly_quota(self, emp, lt, start, end):
        """Ensure requested days per calendar month do not exceed lt.monthly_quota."""
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            m_start = dt.date(y, m, 1)
            m_end = dt.date(y, m, calendar.monthrange(y, m)[1])
            req_in_month = (min(end, m_end) - max(start, m_start)).days + 1
            existing_qs = LeaveRequest.objects.filter(
                employee=emp,
                leave_type=lt,
                status__in=[LeaveRequest.STATUS_PENDING, LeaveRequest.STATUS_APPROVED],
                start_date__lte=m_end,
                end_date__gte=m_start,
            ).exclude(pk=self.instance.pk)
            used_in_month = sum(
                (min(lr.end_date, m_end) - max(lr.start_date, m_start)).days + 1
                for lr in existing_qs
            )
            if used_in_month + req_in_month > lt.monthly_quota:
                raise forms.ValidationError(
                    f"Monthly limit for {lt.name} is {lt.monthly_quota} day(s) in "
                    f"{m_start.strftime('%B %Y')} ({used_in_month} already used/pending, requested {req_in_month})."
                )
            m += 1
            if m > 12:
                m = 1
                y += 1


class RegularizationForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = RegularizationRequest
        fields = ["date", "time", "punch_state", "reason"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "time": forms.TimeInput(attrs={"type": "time"}),
            "reason": forms.Textarea(attrs={"rows": 2}),
        }

    def clean_date(self):
        d = self.cleaned_data["date"]
        if d > timezone.localdate():
            raise forms.ValidationError("Date cannot be in the future.")
        return d


class ReviewForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve"), ("reject", "Reject")])
    note = forms.CharField(max_length=200, required=False)


class ScheduledReportForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = ScheduledReport
        fields = ["name", "scope", "frequency", "run_time", "department", "employment_type", "recipients", "is_active"]
        widgets = {
            "run_time": forms.TimeInput(attrs={"type": "time"}),
            "recipients": forms.Textarea(attrs={"rows": 2, "placeholder": "hr@company.com, manager@company.com"}),
        }
