from django.conf import settings
from django.db import models
from django.utils import timezone


class SalaryComponent(models.Model):
    """Reusable earning or deduction component (e.g. Basic, HRA, PF, PT)."""

    KIND_EARNING = "earning"
    KIND_DEDUCTION = "deduction"
    KIND_CHOICES = [(KIND_EARNING, "Earning"), (KIND_DEDUCTION, "Deduction")]

    CALC_FIXED = "fixed"
    CALC_PCT_BASIC = "pct_basic"
    CALC_PCT_GROSS = "pct_gross"
    CALC_PCT_CUSTOM = "pct_custom"
    CALC_PT_MH = "pt_mh"
    CALC_CHOICES = [
        (CALC_FIXED, "Fixed amount"),
        (CALC_PCT_BASIC, "% of Basic"),
        (CALC_PCT_GROSS, "% of Gross"),
        (CALC_PCT_CUSTOM, "% of custom formula (e.g. BASIC + DA + HRA)"),
        (CALC_PT_MH, "PT Slab (0 / 175 / 200; Female <= 25,000 exempt)"),
    ]

    name = models.CharField(max_length=80, unique=True)
    code = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default=KIND_EARNING)
    calc_type = models.CharField("Calculation", max_length=12, choices=CALC_CHOICES, default=CALC_FIXED)
    default_amount = models.DecimalField("Default amount / %", max_digits=12, decimal_places=2, default=0)
    wage_cap = models.DecimalField(
        "Wage cap (max base)", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional: cap the % calculation base at this amount (e.g. 15000 for PF).",
    )
    min_gross = models.DecimalField(
        "Minimum gross threshold", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional: apply this deduction only when Gross earnings are at or above this amount (e.g. PT slab).",
    )
    gross_limit = models.DecimalField(
        "Maximum gross eligibility limit", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional: apply this deduction only when Gross earnings are at or below this limit (e.g. 21000 for ESIC).",
    )
    is_pro_rata = models.BooleanField(
        "Pro-rata by payable days", default=True,
        help_text="Scale proportionally when an employee has LOP / unpaid days.",
    )
    sort_order = models.PositiveIntegerField(default=10)
    is_active = models.BooleanField(default=True)
    base_components = models.ManyToManyField(
        "self", symmetrical=False, blank=True, related_name="dependent_components",
        verbose_name="Components to include in % base",
        help_text="Used when Calculation is '% of selected components' (e.g. Basic + DA + HRA).",
    )
    formula = models.CharField(
        "Formula", max_length=240, blank=True, default="",
        help_text="Use component codes and +, -, *, /, ( ) — e.g. BASIC + DA + HRA",
    )

    class Meta:
        ordering = ["kind", "sort_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.code})"


class SalaryStructure(models.Model):
    """Reusable salary template assigned to employees."""

    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=200, blank=True)
    overtime_hourly_rate = models.DecimalField(
        "Overtime rate (per hour)", max_digits=10, decimal_places=2, default=0,
        help_text="Hourly rate paid for approved overtime minutes (0 = no OT pay).",
    )
    late_penalty_after = models.PositiveIntegerField(
        "Late penalty threshold (lates)", default=0,
        help_text="Deduct 0.5 day per N late arrivals in a month (0 = no late deduction).",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class SalaryStructureItem(models.Model):
    structure = models.ForeignKey(SalaryStructure, on_delete=models.CASCADE, related_name="items")
    component = models.ForeignKey(SalaryComponent, on_delete=models.PROTECT)
    amount = models.DecimalField("Amount / %", max_digits=12, decimal_places=2, default=0)

    class Meta:
        unique_together = [("structure", "component")]
        ordering = ["component__kind", "component__sort_order", "component__name"]

    def __str__(self):
        return f"{self.structure} - {self.component.code}: {self.amount}"


class EmployeeSalary(models.Model):
    """Assigns a SalaryStructure to an employee with optional Basic & OT overrides."""

    employee = models.OneToOneField("employees.Employee", on_delete=models.CASCADE, related_name="salary_profile")
    structure = models.ForeignKey(SalaryStructure, on_delete=models.PROTECT, related_name="employees")
    basic_override = models.DecimalField(
        "Basic salary override", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional: overrides the BASIC component amount for this employee.",
    )
    overtime_hourly_rate = models.DecimalField(
        "Overtime rate override (per hour)", max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Leave blank to use the structure's overtime rate.",
    )
    effective_from = models.DateField(default=timezone.localdate)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee__name"]

    def __str__(self):
        return f"{self.employee.name} ({self.structure.name})"


class PayrollRun(models.Model):
    """Monthly payroll batch."""

    STATUS_DRAFT = "draft"
    STATUS_LOCKED = "locked"
    STATUS_PAID = "paid"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_LOCKED, "Locked"), (STATUS_PAID, "Paid")]

    month = models.DateField(unique=True, help_text="First day of the payroll month.")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return f"Payroll {self.month:%B %Y}"

    @property
    def is_editable(self):
        return self.status == self.STATUS_DRAFT


class Payslip(models.Model):
    """Per-employee monthly payroll calculation and snapshot."""

    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="payslips")
    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE, related_name="payslips")

    total_days = models.PositiveIntegerField(default=30)
    present_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    paid_leave_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    absent_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    leave_encashed_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    lop_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    suspended_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    off_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    payable_days = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    late_count = models.PositiveIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    leave_breakdown = models.JSONField(default=dict)

    gross_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    suspension_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    overtime_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    overtime_pay_override = models.DecimalField(
        "Manual overtime pay", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Leave blank for auto-calculated OT, enter 0 to pay no OT, or enter the approved OT amount.",
    )
    arrears = models.DecimalField(
        "Arrears / Retroactive pay", max_digits=12, decimal_places=2, default=0,
        help_text="Back-pay from prior months' salary revisions.",
    )
    bonus = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    other_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    line_items = models.JSONField(default=list)
    component_overrides = models.JSONField(default=dict, blank=True)
    custom_lines = models.JSONField(default=list, blank=True)
    remarks = models.CharField(max_length=250, blank=True)
    is_on_hold = models.BooleanField(
        "Hold salary", default=False,
        help_text="Exclude this payslip from Bank Transfer Excel until released.",
    )
    hold_reason = models.CharField("Hold reason", max_length=200, blank=True)

    class Meta:
        unique_together = [("run", "employee")]
        ordering = ["employee__name"]

    def __str__(self):
        return f"{self.employee.name} - {self.run.month:%b %Y}"


class PayslipAdjustment(models.Model):
    """Audit trail for manual per-component overrides and resets on a payslip."""

    ACTION_OVERRIDE = "override"
    ACTION_RESET = "reset"
    ACTION_CUSTOM_ADD = "custom_add"
    ACTION_CUSTOM_REMOVE = "custom_remove"
    ACTION_CHOICES = [
        (ACTION_OVERRIDE, "Adjusted"),
        (ACTION_RESET, "Reset to auto"),
        (ACTION_CUSTOM_ADD, "Added custom line"),
        (ACTION_CUSTOM_REMOVE, "Removed custom line"),
    ]

    payslip = models.ForeignKey(Payslip, on_delete=models.CASCADE, related_name="adjustment_logs")
    component_code = models.CharField(max_length=30)
    component_name = models.CharField(max_length=80)
    kind = models.CharField(max_length=15)
    action = models.CharField(max_length=15, choices=ACTION_CHOICES, default=ACTION_OVERRIDE)
    previous_amount = models.DecimalField(max_digits=12, decimal_places=2)
    new_amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    edited_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-edited_at", "-id"]

    def __str__(self):
        return f"{self.payslip} · {self.component_code}: {self.previous_amount} -> {self.new_amount}"


class EmployeeLoan(models.Model):
    """Salary advance or loan repaid via automatic monthly EMI deductions."""

    STATUS_ACTIVE = "active"
    STATUS_PAUSED = "paused"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Active"), (STATUS_PAUSED, "Paused"), (STATUS_CLOSED, "Closed")]

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE, related_name="loans")
    title = models.CharField(max_length=120, help_text="Example: Festival Advance, Medical Loan, Bike Loan.")
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    monthly_emi = models.DecimalField(
        "Monthly EMI", max_digits=12, decimal_places=2,
        help_text="Amount deducted automatically each month until the remaining balance reaches 0.",
    )
    remaining_amount = models.DecimalField(max_digits=12, decimal_places=2)
    start_month = models.DateField(
        default=timezone.localdate,
        help_text="First month to start deducting EMI (e.g. 2026-12-01).",
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    notes = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee.name} - {self.title}"


class ExpenseClaim(models.Model):
    """Employee reimbursement claim paid out through the next payroll run once approved."""

    CAT_CHOICES = [
        ("travel", "Travel"),
        ("meals", "Meals"),
        ("medical", "Medical"),
        ("supplies", "Supplies"),
        ("other", "Other"),
    ]
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_PAID = "paid"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved (ready for payroll)"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_PAID, "Paid"),
    ]

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE, related_name="expense_claims")
    title = models.CharField(max_length=120, help_text="Example: Client visit cab fare, Internet bill.")
    category = models.CharField(max_length=20, choices=CAT_CHOICES, default="travel")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    expense_date = models.DateField(default=timezone.localdate)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    paid_in_run = models.ForeignKey(PayrollRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="paid_expenses")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-expense_date", "-created_at"]

    def __str__(self):
        return f"{self.employee.name} - {self.title} ({self.amount})"


class ComponentRule(models.Model):
    """Configurable eligibility / adjustment rule evaluated per salary component during payroll."""

    COND_ABSENT_GT = "absent_gt"
    COND_LEAVE_GT = "total_leave_gt"
    COND_EMP_NO_GT = "emp_no_gt"
    COND_EMP_NO_LT = "emp_no_lt"
    COND_PAYABLE_LT = "payable_days_lt"
    COND_LATE_GT = "late_count_gt"
    CONDITION_CHOICES = [
        (COND_ABSENT_GT, "Absent days >"),
        (COND_LEAVE_GT, "Total leave days (CL+PL+SL+ML+LE) >"),
        (COND_EMP_NO_GT, "Employee ID (numeric) >"),
        (COND_EMP_NO_LT, "Employee ID (numeric) <"),
        (COND_PAYABLE_LT, "Payable days <"),
        (COND_LATE_GT, "Late arrivals >"),
    ]

    ACTION_ZERO = "zero"
    ACTION_HALF = "half"
    ACTION_CHOICES = [
        (ACTION_ZERO, "Set component to 0.00"),
        (ACTION_HALF, "Reduce component by 50%"),
    ]

    component = models.ForeignKey(SalaryComponent, on_delete=models.CASCADE, related_name="rules")
    name = models.CharField("Rule name", max_length=120)
    condition_type = models.CharField("Condition", max_length=24, choices=CONDITION_CHOICES)
    threshold = models.DecimalField("Threshold", max_digits=10, decimal_places=2, default=0)
    action = models.CharField("Action when matched", max_length=12, choices=ACTION_CHOICES, default=ACTION_ZERO)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["component__sort_order", "component__code", "id"]

    def __str__(self):
        return f"{self.component.code}: {self.name}"

    def matches(self, ctx):
        if self.condition_type == self.COND_ABSENT_GT:
            return ctx["absent_days"] > self.threshold
        if self.condition_type == self.COND_LEAVE_GT:
            return ctx["total_leave"] > self.threshold
        if self.condition_type == self.COND_EMP_NO_GT:
            return ctx["emp_num"] is not None and ctx["emp_num"] > self.threshold
        if self.condition_type == self.COND_EMP_NO_LT:
            return ctx["emp_num"] is not None and ctx["emp_num"] < self.threshold
        if self.condition_type == self.COND_PAYABLE_LT:
            return ctx["payable_days"] < self.threshold
        if self.condition_type == self.COND_LATE_GT:
            return ctx["late_count"] > self.threshold
        return False


class SalaryRevision(models.Model):
    """Audit trail of employee salary structure & basic pay revisions."""

    employee = models.ForeignKey("employees.Employee", on_delete=models.CASCADE, related_name="salary_revisions")
    structure = models.ForeignKey(SalaryStructure, on_delete=models.PROTECT)
    old_basic = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    new_basic = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    effective_from = models.DateField(default=timezone.localdate)
    reason = models.CharField(max_length=200, blank=True)
    revised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_from", "-id"]

    def __str__(self):
        return f"{self.employee.name} ({self.effective_from})"
