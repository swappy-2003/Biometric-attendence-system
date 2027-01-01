import datetime as dt

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from attendance.engine import compute_attendance, summarize
from attendance.models import EmployeeWeeklyOff, LeaveRequest, LeaveType, Shift
from core.crud import SimpleCrud
from core.decorators import safe_next, staff_required
from core.pagination import paginate
from core.excel import xlsx_response
from core.models import ActivityLog, SystemSetting
from devices.jobs import enqueue
from devices.models import Device, DeviceJob, DeviceUserLink

from .forms import (AnnouncementForm, BackgroundCheckForm, CandidateForm, CompanyAssetForm, DepartmentForm,
                    DesignationForm, EmployeeDocumentForm, EmployeeForm, EmployeeIDCardIssueForm, EmployeeImportForm,
                    EmployeeSuspensionForm, EnrollForm, HelpdeskTicketForm, IDCardColorRuleForm, IDCardSettingsForm,
                    InsuranceClaimForm, InsuranceEnrollmentForm, InsurancePolicyForm, InsuranceSettingsForm,
                    IssueLetterForm, JobOpeningForm, LetterTemplateForm, LicenceVehicleForm, LocationForm,
                    LoginAccountForm, MeetingForm, PerformanceGoalForm, PerformanceReviewForm,
                    ReinstateSuspensionForm, VisitorPassForm)
from .models import (Announcement, BackgroundCheck, Candidate, CompanyAsset, Department, Designation, Employee,
                     EmployeeDocument, EmployeeIDCard, EmployeeSuspension, FingerprintTemplate, HelpdeskTicket,
                     IDCardColorRule, IDCardPreset, IDCardSettings, InsuranceClaim, InsuranceEnrollment,
                     InsurancePolicy, InsuranceSettings, IssuedLetter, JobOpening, LetterTemplate, LicenceVehicle,
                     Location, Meeting, PerformanceGoal, PerformanceReview, RemovedDeviceUser, VisitorPass)
from .services import DeleteBlocked, delete_employees, forget_removed, import_employees_from_file, link_orphan_punches, migrate_employee_device_id, restore_employee


def _filtered(request):
    qs = Employee.objects.select_related("department", "designation", "shift", "location").annotate(
        finger_total=Count("fingerprints", distinct=True), device_total=Count("device_links", distinct=True)
    )
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        qs = qs.filter(location_id=int(active_loc))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(device_user_id__iexact=q) | Q(email__icontains=q) | Q(phone__icontains=q))
    if request.GET.get("department", "").isdigit():
        qs = qs.filter(department_id=request.GET["department"])
    if request.GET.get("designation", "").isdigit():
        qs = qs.filter(designation_id=request.GET["designation"])
    if request.GET.get("location", "").isdigit():
        qs = qs.filter(location_id=request.GET["location"])
    status = request.GET.get("status", "active")
    if status in ("active", "inactive"):
        qs = qs.filter(status=status)
    emp_type = request.GET.get("employment_type", "")
    if emp_type in (Employee.TYPE_PERMANENT, Employee.TYPE_TEMPORARY):
        qs = qs.filter(employment_type=emp_type)
    fp = request.GET.get("fingerprint")
    if fp == "none":
        qs = qs.filter(finger_total=0)
    elif fp == "yes":
        qs = qs.filter(finger_total__gt=0)
    sort = request.GET.get("sort", "name")
    if sort not in ("name", "device_user_id", "-created_at", "department__name"):
        sort = "name"
    return qs.order_by(sort), q, status


def _stale_employees_qs(days, location_id="", include_never=False):
    cutoff = timezone.now() - timezone.timedelta(days=days)
    qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE)
    if str(location_id or "").isdigit():
        qs = qs.filter(location_id=int(location_id))
    qs = qs.annotate(last_punch=Max("logs__punch_time"))
    if include_never:
        return qs.filter(Q(last_punch__lt=cutoff) | Q(last_punch__isnull=True)).order_by("last_punch", "name")
    return qs.filter(
        Q(last_punch__lt=cutoff)
        | Q(last_punch__isnull=True, join_date__lt=cutoff.date())
        | Q(last_punch__isnull=True, join_date__isnull=True, created_at__lt=cutoff)
    ).order_by("last_punch", "name")


@staff_required
def employee_list(request):
    qs, q, status = _filtered(request)
    if request.GET.get("export") == "xlsx":
        rows = [(
            e.device_user_id, e.name, e.location.name if e.location else "",
            e.department.name if e.department else "",
            e.designation.name if e.designation else "", e.get_employment_type_display(),
            str(e.shift or ""), e.email, e.phone, e.get_gender_display() if e.gender else "",
            e.blood_group, e.birthday, e.join_date, e.probation_end_date,
            e.address, e.emergency_contact_name, e.emergency_contact_phone,
            e.aadhaar_number, e.tax_id, e.bank_name, e.bank_account_number, e.bank_ifsc,
            e.uan_number, e.esi_number, e.get_status_display(), e.card_number or "",
            e.notes, e.get_privilege_display(), e.finger_total, e.device_total,
        ) for e in qs.select_related("location", "department", "designation", "shift")]
        return xlsx_response(
            "employees", "Employees",
            [
                "Employee ID", "Name", "Branch", "Department", "Designation", "Employment type", "Shift",
                "Email", "Phone", "Gender", "Blood group", "Birthday", "Join date", "Probation end date",
                "Address", "Emergency contact", "Emergency phone",
                "Aadhaar", "PAN", "Bank name", "Bank account", "IFSC", "PF / UAN", "ESI",
                "Status", "Card", "Notes", "Privilege", "Fingerprints", "Devices",
            ],
            rows,
            col_widths={1: 14, 2: 24, 3: 18, 4: 18, 5: 18, 6: 16, 7: 18, 8: 24, 9: 15, 11: 12, 15: 24, 18: 16, 21: 18},
        )
    page = paginate(request, qs, 50)
    try:
        stale_days = max(int(request.GET.get("stale_days", 60)), 1)
    except ValueError:
        stale_days = 60
    today = timezone.localdate()
    stale_qs = _stale_employees_qs(stale_days, request.session.get("active_location", ""))
    stale_count = stale_qs.count()
    stale_preview = []
    for emp in stale_qs[:15]:
        lp = timezone.localdate(emp.last_punch) if emp.last_punch else None
        stale_preview.append({
            "employee": emp,
            "last_punch": emp.last_punch,
            "days_since": (today - lp).days if lp else None,
        })
    return render(request, "employees/list.html", {
        "page": page, "q": q, "status": status, "departments": Department.objects.all(),
        "designations": Designation.objects.all(),
        "locations": Location.objects.filter(is_active=True),
        "shifts": Shift.objects.all(), "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
        "active_devices": Device.objects.filter(is_active=True).count(),
        "removed_count": RemovedDeviceUser.objects.count(),
        "stale_days": stale_days,
        "stale_count": stale_count,
        "stale_preview": stale_preview,
    })


@staff_required
def managers_json(request):
    from django.http import JsonResponse
    rows = [
        {"id": e.pk, "label": f"{e.name} ({e.device_user_id})"}
        for e in Employee.objects.filter(status=Employee.STATUS_ACTIVE).order_by("name")
    ]
    return JsonResponse({"managers": rows})


def _queue_push(request, employee):
    if SystemSetting.get().push_on_employee_save and employee.is_active and employee.target_devices().exists():
        job = enqueue(DeviceJob.TYPE_PUSH_EMPLOYEE, employee=employee, user=request.user)
        messages.info(request, f"Sending {employee.name} to the devices (job #{job.pk}).")


@staff_required
def employee_form(request, pk=None):
    employee = get_object_or_404(Employee, pk=pk) if pk else None
    initial = {}
    if not pk and request.GET.get("device_user_id"):
        initial["device_user_id"] = request.GET["device_user_id"].strip()[:24]
    form = EmployeeForm(request.POST or None, request.FILES or None, instance=employee, initial=initial)
    if request.method == "POST" and form.is_valid():
        employee = form.save(commit=False)
        if form.cleaned_data.get("clear_photo"):
            employee.photo = None
            employee.photo_type = ""
            employee.photo_updated_at = timezone.now()
        elif form.cleaned_data.get("photo_upload"):
            raw_bytes, mime = form.cleaned_data["photo_upload"]
            employee.photo = raw_bytes
            employee.photo_type = mime
            employee.photo_updated_at = timezone.now()
        employee.save()
        form.save_m2m()
        if not pk:
            forget_removed(employee.device_user_id)
            linked = link_orphan_punches(employee)
            if linked:
                messages.info(request, f"Linked {linked} existing punch(es) for ID {employee.device_user_id}.")
        ActivityLog.log(request, "Employee " + ("updated" if pk else "created"), employee,
                        ", ".join(form.changed_data))
        messages.success(request, f"Employee {employee.name} saved.")
        if employee.status == Employee.STATUS_INACTIVE:
            unreturned = employee.assets.filter(status=CompanyAsset.STATUS_ASSIGNED).count()
            open_loans = employee.loans.filter(status="active", remaining_amount__gt=0).count()
            if unreturned or open_loans:
                messages.warning(
                    request,
                    f"Offboarding check: {employee.name} still has {unreturned} unreturned asset(s) and {open_loans} active loan/advance(s). Review the F&F Clearance Checklist below.",
                )
        device_fields = {"name", "card_number", "device_password", "privilege", "status", "sync_to_all_devices", "devices"}
        if not pk or device_fields & set(form.changed_data):
            _queue_push(request, employee)
        if not pk and employee.is_active:
            return redirect(employee.get_absolute_url() + "?enroll=1")
        return redirect(employee)
    return render(request, "employees/form.html", {"form": form, "employee": employee})


@staff_required
def employee_detail(request, pk):
    from attendance.corrections import locked_payroll_run_for_date
    from attendance.views import month_end, parse_month

    employee = get_object_or_404(
        Employee.objects.select_related("department", "designation", "shift", "user", "reporting_manager"), pk=pk
    )
    today = timezone.localdate()
    current_month = today.replace(day=1)
    selected_month = parse_month(request.GET.get("month"))
    if selected_month > current_month:
        selected_month = current_month
    range_end = min(month_end(selected_month), today)
    days = compute_attendance([employee], selected_month, range_end)[employee.pk]
    prev_month = (selected_month - dt.timedelta(days=1)).replace(day=1)
    next_month = (month_end(selected_month) + dt.timedelta(days=1)).replace(day=1)
    if next_month > current_month:
        next_month = None
    month_locked_run = locked_payroll_run_for_date(selected_month)
    links = {l.device_id: l for l in employee.device_links.select_related("device")}
    targets = set(employee.target_devices().values_list("pk", flat=True))
    device_rows = []
    for d in Device.objects.all():
        device_rows.append({"device": d, "link": links.get(d.pk), "target": d.pk in targets})
    from attendance.views import leave_balances
    from payroll.models import EmployeeLoan, EmployeeSalary

    has_salary = EmployeeSalary.objects.filter(employee=employee).exists()
    onboarding_checks = [
        ("Biometric fingerprint enrolled", employee.fingerprints.exists(), "Enroll on a biometric device"),
        ("Background check initiated", employee.background_checks.exists(), "Add under Background checks"),
        ("Bank account & PAN collected", bool(employee.bank_account_number and employee.tax_id), "Update in Edit profile"),
        ("ID card / company asset issued", employee.assets.exists() or employee.id_cards.filter(status=EmployeeIDCard.STATUS_ACTIVE).exists(), "Issue under ID card or Assets"),
        ("Salary structure assigned", has_salary, "Assign under Employee salaries"),
    ]

    unreturned_assets = list(employee.assets.filter(status=CompanyAsset.STATUS_ASSIGNED))
    open_loans = list(employee.loans.filter(status=EmployeeLoan.STATUS_ACTIVE, remaining_amount__gt=0))
    open_loan_total = sum((l.remaining_amount for l in open_loans), 0)
    relieving_issued = employee.issued_letters.filter(
        Q(template__category="experience") | Q(title__icontains="relieving") | Q(title__icontains="experience")
    ).exists()
    offboarding = {
        "show": employee.status == Employee.STATUS_INACTIVE or bool(employee.exit_date),
        "unreturned_assets": unreturned_assets,
        "open_loans": open_loans,
        "open_loan_total": open_loan_total,
        "relieving_issued": relieving_issued,
        "all_clear": (not unreturned_assets and not open_loans and relieving_issued),
    }

    last_punch = employee.logs.aggregate(last=Max("punch_time"))["last"]
    days_since_punch = (today - timezone.localdate(last_punch)).days if last_punch else None
    ref_date = employee.join_date or timezone.localdate(employee.created_at)
    days_since_added = max(0, (today - ref_date).days)

    ordered_emps = sorted(
        Employee.objects.filter(status=employee.status).only("id", "device_user_id", "name"),
        key=lambda e: (0, int(e.device_user_id), e.pk) if e.device_user_id.isdigit() else (1, e.device_user_id.lower(), e.pk),
    )
    emp_idx = next((i for i, e in enumerate(ordered_emps) if e.pk == employee.pk), None)
    prev_employee = ordered_emps[emp_idx - 1] if emp_idx is not None and emp_idx > 0 else None
    next_employee = ordered_emps[emp_idx + 1] if emp_idx is not None and emp_idx + 1 < len(ordered_emps) else None

    return render(request, "employees/detail.html", {
        "employee": employee,
        "prev_employee": prev_employee,
        "next_employee": next_employee,
        "today": today,
        "last_punch": last_punch,
        "days_since_punch": days_since_punch,
        "days_since_added": days_since_added,
        "leave_balances": leave_balances(employee, today.year),
        "fingerprints": employee.fingerprints.select_related("source_device"),
        "device_rows": device_rows,
        "month_days": sorted(days.values(), key=lambda r: r.date, reverse=True),
        "summary": summarize(days.values()),
        "recent_logs": employee.logs.select_related("device")[:15],
        "selected_month": selected_month,
        "prev_month": prev_month,
        "next_month": next_month,
        "is_current_month": selected_month == current_month,
        "month_locked_run": month_locked_run,
        "enroll_form": EnrollForm(),
        "enroll_devices": Device.objects.filter(is_active=True, read_only=False),
        "all_devices": Device.objects.filter(is_active=True).order_by("name"),
        "employment_types": Employee.EMPLOYMENT_TYPE_CHOICES,
        "protected_devices": Device.objects.filter(is_active=True, read_only=True),
        "enrolled_fingers": sorted(employee.fingerprints.values_list("finger_index", flat=True)),
        "open_enroll": request.GET.get("enroll") == "1",
        "jobs": DeviceJob.objects.filter(employee=employee)[:5],
        "leave_types": LeaveType.objects.all(),
        "issued_letters": employee.issued_letters.select_related("template")[:10],
        "documents": employee.documents.all(),
        "assets": employee.assets.all(),
        "doc_form": EmployeeDocumentForm(),
        "onboarding_checks": onboarding_checks,
        "offboarding": offboarding,
    })


@staff_required
@require_POST
def employee_quick_photo(request, pk):
    from core.images import validate_uploaded_image
    employee = get_object_or_404(Employee, pk=pk)
    if request.POST.get("clear_photo"):
        employee.photo = None
        employee.photo_type = ""
        employee.photo_updated_at = timezone.now()
        employee.save(update_fields=["photo", "photo_type", "photo_updated_at"])
        ActivityLog.log(request, "Employee photo removed", employee)
        messages.success(request, "Removed profile photo.")
        return redirect(employee)
    f = request.FILES.get("photo_upload")
    if not f:
        messages.warning(request, "Choose an image file to upload.")
        return redirect(employee)
    try:
        raw_bytes, mime = validate_uploaded_image(f, label="Photo")
    except Exception as exc:
        messages.error(request, str(exc))
        return redirect(employee)
    employee.photo = raw_bytes
    employee.photo_type = mime
    employee.photo_updated_at = timezone.now()
    employee.save(update_fields=["photo", "photo_type", "photo_updated_at"])
    ActivityLog.log(request, "Employee photo updated", employee)
    messages.success(request, "Updated profile photo.")
    return redirect(employee)


@login_required
def employee_photo(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    if not employee.photo or not employee.photo_type:
        raise Http404("No photo uploaded.")
    resp = HttpResponse(bytes(employee.photo), content_type=employee.photo_type)
    resp["Cache-Control"] = "private, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@staff_required
def employee_mark_day(request, pk):
    from attendance.corrections import apply_day_correction
    from attendance.models import LeaveType

    employee = get_object_or_404(Employee, pk=pk)
    if request.method != "POST":
        return redirect(employee)
    next_url = request.POST.get("next") or reverse("employees:detail", args=[employee.pk])
    try:
        target_date = dt.date.fromisoformat(request.POST.get("date", "").strip())
    except ValueError:
        messages.error(request, "Invalid date.")
        return redirect(next_url)

    action = request.POST.get("action", "").strip()
    lt_id = request.POST.get("leave_type", "").strip()
    lt = LeaveType.objects.filter(pk=lt_id).first() if lt_id.isdigit() else None
    reason = request.POST.get("reason", "").strip() or request.POST.get("note", "").strip()

    ok, msg = apply_day_correction(
        request, employee, target_date, action, leave_type=lt, reason=reason
    )
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect(next_url)


@staff_required
@require_POST
def employee_migrate_id(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    new_id = request.POST.get("new_device_user_id", "").strip()
    new_emp_type = request.POST.get("employment_type", "").strip() or None
    if new_emp_type and new_emp_type not in dict(Employee.EMPLOYMENT_TYPE_CHOICES):
        new_emp_type = None
    promoted_date = None
    pdate_str = request.POST.get("promoted_date", "").strip()
    if pdate_str:
        try:
            promoted_date = dt.date.fromisoformat(pdate_str)
        except ValueError:
            promoted_date = None
    target_ids = [int(x) for x in request.POST.getlist("target_devices") if x.isdigit()]
    remove_ids = [int(x) for x in request.POST.getlist("remove_from_devices") if x.isdigit()]
    target_devs = list(Device.objects.filter(pk__in=target_ids)) if target_ids else None
    remove_devs = list(Device.objects.filter(pk__in=remove_ids)) if remove_ids else None
    try:
        old_id = employee.device_user_id
        _, linked = migrate_employee_device_id(
            employee,
            new_id,
            request,
            new_employment_type=new_emp_type,
            promoted_date=promoted_date,
            target_devices=target_devs,
            remove_from_devices=remove_devs,
        )
        msg = f"Migrated {employee.name} from ID {old_id} to {employee.device_user_id}."
        if linked:
            msg += f" Linked {linked} punch(es)."
        messages.success(request, msg)
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(employee)


@staff_required
@require_POST
def employee_push(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    if not employee.is_active:
        messages.warning(request, "Inactive employees are not sent to devices.")
        return redirect(employee)
    job = enqueue(DeviceJob.TYPE_PUSH_EMPLOYEE, employee=employee, user=request.user)
    ActivityLog.log(request, "Employee sent to devices", employee)
    messages.success(request, f"Upload to devices queued (job #{job.pk}).")
    return redirect(job)


@staff_required
@require_POST
def employee_enroll(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    form = EnrollForm(request.POST)
    if not form.is_valid():
        msg = "Choose a device (not write-protected) and a finger."
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"ok": False, "error": msg}, status=400)
        messages.error(request, msg)
        return redirect(employee)
    if not employee.is_active:
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"ok": False, "error": "Employee is inactive."}, status=400)
        messages.error(request, "Inactive employees cannot register fingerprints.")
        return redirect(employee)
    device = form.cleaned_data["device"]
    finger = form.cleaned_data["finger_index"]
    replace = form.cleaned_data["replace"]
    wants_json = request.headers.get("Accept") == "application/json"
    registered = employee.fingerprints.filter(finger_index=finger).exists()
    msg = None
    if replace and not registered:
        msg = "This fingerprint does not exist yet. Register it as a new finger instead."
    elif not replace and registered:
        msg = "This finger is already registered. Choose another finger, or replace it."
    if msg:
        if wants_json:
            return JsonResponse({"ok": False, "error": msg}, status=400)
        messages.error(request, msg)
        return redirect(employee)
    job = DeviceJob.objects.create(job_type=DeviceJob.TYPE_ENROLL, device=device, employee=employee,
                                   payload={"finger_index": finger, "replace": replace}, created_by=request.user,
                                   result={"stage": "queued", "message": "Waiting for the device..."})
    ActivityLog.log(request, "Fingerprint replacement started" if replace else "Fingerprint registration started",
                    employee, f"device {device}, finger {finger}")
    if wants_json:
        return JsonResponse({"ok": True, "job": job.pk, "status_url": reverse("devices:job_status", args=[job.pk]),
                             "cancel_url": reverse("devices:job_cancel", args=[job.pk])})
    messages.info(request, f"Enrollment started on {device.name}. Ask the employee to go to the device.")
    return redirect(job)


@staff_required
def employee_login(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    User = get_user_model()
    linked = employee.user
    if linked is not None and (linked.is_staff or linked.is_superuser) and not request.user.is_superuser:
        messages.error(request, "This employee is linked to an administrator account. Only the main administrator "
                                "can change it.")
        return redirect(employee)
    if linked is not None and linked.is_superuser and linked != request.user:
        messages.error(request, "Administrator accounts are managed under the user menu → Change password.")
        return redirect(employee)
    initial = {"username": employee.user.username if employee.user_id else employee.device_user_id}
    form = LoginAccountForm(request.POST or None, initial=initial, employee=employee)
    if request.method == "POST":
        if "disable" in request.POST and employee.user_id:
            employee.user.is_active = False
            employee.user.save(update_fields=["is_active"])
            ActivityLog.log(request, "Self-service login disabled", employee)
            messages.success(request, "Login disabled.")
            return redirect(employee)
        if form.is_valid():
            user = employee.user or User(email=employee.email, first_name=employee.name[:150])
            user.username = form.cleaned_data["username"]
            user.is_active = True
            if form.cleaned_data.get("password"):
                user.set_password(form.cleaned_data["password"])
            user.save()
            if not employee.user_id:
                employee.user = user
                employee.save(update_fields=["user"])
            ActivityLog.log(request, "Self-service login saved", employee)
            messages.success(request, f"Login saved. {employee.name} can sign in as '{user.username}'.")
            return redirect(employee)
    return render(request, "employees/login_form.html", {"form": form, "employee": employee})


def _delete_summary(employees):
    ids = [e.pk for e in employees]
    from attendance.models import AttendanceLog, LeaveRequest
    from devices.models import DeviceUserLink
    return {
        "punches": AttendanceLog.objects.filter(employee_id__in=ids).count(),
        "fingerprints": FingerprintTemplate.objects.filter(employee_id__in=ids).count(),
        "device_links": DeviceUserLink.objects.filter(employee_id__in=ids).select_related("device"),
        "leaves": LeaveRequest.objects.filter(employee_id__in=ids).count(),
        "logins": sum(1 for e in employees if e.user_id),
        "device_admins": DeviceUserLink.objects.filter(employee_id__in=ids).exclude(privilege=0).select_related("employee", "device"),
        "writable_devices": Device.objects.filter(is_active=True, read_only=False),
        "protected_devices": Device.objects.filter(is_active=True, read_only=True),
    }


@staff_required
def employee_delete(request, pk):
    employee = get_object_or_404(Employee.objects.select_related("department", "user"), pk=pk)
    if request.method == "POST":
        if request.POST.get("confirm", "").strip() != employee.device_user_id.strip():
            messages.error(request, f"Type the employee ID ({employee.device_user_id.strip()}) to confirm.")
        else:
            from_devices = request.POST.get("scope", "devices") == "devices"
            try:
                _count, job = delete_employees([employee], request, from_devices=from_devices)
            except DeleteBlocked as exc:
                messages.error(request, str(exc))
                return redirect(employee)
            if job:
                messages.success(request, f"{employee.name} was deleted from the portal and is being removed from the devices.")
                return redirect(job)
            messages.success(request, f"{employee.name} was deleted from the portal."
                             + ("" if from_devices else " The devices were not changed."))
            return redirect("employees:list")
    return render(request, "employees/delete_confirm.html", {
        "employees": [employee], "single": employee, "summary": _delete_summary([employee]),
    })


@staff_required
@require_POST
def employee_bulk_update(request):
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    if not ids:
        messages.warning(request, "Select at least one employee.")
        return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))

    action = request.POST.get("bulk_action", "")
    qs = Employee.objects.filter(pk__in=ids)
    count = qs.count()
    if action == "department":
        val = request.POST.get("bulk_department", "")
        if val == "__clear__":
            qs.update(department=None)
            label = "cleared department"
        elif val.isdigit():
            dept = get_object_or_404(Department, pk=int(val))
            qs.update(department=dept)
            label = f"set department to {dept.name}"
        else:
            messages.warning(request, "Choose a department to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
    elif action == "designation":
        val = request.POST.get("bulk_designation", "")
        if val == "__clear__":
            qs.update(designation=None)
            label = "cleared designation"
        elif val.isdigit():
            desig = get_object_or_404(Designation, pk=int(val))
            qs.update(designation=desig)
            label = f"set designation to {desig.name}"
        else:
            messages.warning(request, "Choose a designation to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
    elif action == "shift":
        val = request.POST.get("bulk_shift", "")
        if val == "__clear__":
            qs.update(shift=None)
            label = "cleared shift (Auto/Default)"
        elif val.isdigit():
            shift = get_object_or_404(Shift, pk=int(val))
            qs.update(shift=shift)
            label = f"set shift to {shift.name}"
        else:
            messages.warning(request, "Choose a shift to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
    elif action == "employment_type":
        val = request.POST.get("bulk_employment_type", "")
        valid = dict(Employee.EMPLOYMENT_TYPE_CHOICES)
        if val not in valid:
            messages.warning(request, "Choose an employment type to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
        qs.update(employment_type=val)
        label = f"set employment type to {valid[val]}"
    elif action == "location":
        val = request.POST.get("bulk_location", "")
        if val == "__clear__":
            qs.update(location=None)
            label = "cleared branch"
        elif val.isdigit():
            loc = get_object_or_404(Location, pk=int(val))
            qs.update(location=loc)
            label = f"set branch to {loc.name}"
        else:
            messages.warning(request, "Choose a branch to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
    elif action == "reporting_manager":
        val = request.POST.get("bulk_manager", "")
        if val == "__clear__":
            qs.update(reporting_manager=None)
            label = "cleared reporting manager"
        elif val.isdigit():
            mgr = get_object_or_404(Employee, pk=int(val))
            qs.exclude(pk=mgr.pk).update(reporting_manager=mgr)
            label = f"set reporting manager to {mgr.name}"
        else:
            messages.warning(request, "Choose a reporting manager to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
    elif action == "status":
        val = request.POST.get("bulk_status", "")
        valid = dict(Employee.STATUS_CHOICES)
        if val not in valid:
            messages.warning(request, "Choose a status to apply.")
            return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))
        qs.update(status=val)
        label = f"set status to {valid[val]}"
    elif action == "push_devices":
        queued = 0
        for emp in qs.filter(status=Employee.STATUS_ACTIVE):
            if emp.target_devices().exists():
                enqueue(DeviceJob.TYPE_PUSH_EMPLOYEE, employee=emp, user=request.user)
                queued += 1
        label = f"queued device sync for {queued} active employee(s)"
    else:
        messages.error(request, "Unknown bulk action.")
        return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))

    ActivityLog.log(request, "Bulk employee update", f"{count} employee(s)", label)
    messages.success(request, f"Updated {count} employee(s): {label}.")
    return redirect(safe_next(request, request.POST.get("next"), reverse("employees:list")))


@staff_required
def employee_import(request):
    if request.GET.get("template") == "xlsx":
        headers = [
            "Employee ID", "Name", "Branch", "Department", "Designation", "Employment type", "Shift",
            "Email", "Phone", "Gender", "Blood group", "Birthday", "Join date", "Probation end date",
            "Address", "Emergency contact", "Emergency phone",
            "Aadhaar", "PAN", "Bank name", "Bank account", "IFSC", "PF / UAN", "ESI",
            "Status", "Card",
        ]
        sample = [(
            "101", "Asha Sharma", "Main Branch", "Nursing", "Staff Nurse", "Permanent", "",
            "asha@example.com", "9876543210", "Female", "O+", "1994-05-12", "2026-01-15", "2026-07-15",
            "12 MG Road, Pune", "Ramesh Sharma", "9876500001",
            "123456789012", "ABCDE1234F", "HDFC Bank", "50100123456789", "HDFC0001234", "100123456789", "3112345678",
            "Active", "",
        )]
        return xlsx_response("employee_import_template", "Employees", headers, sample,
                             col_widths={1: 14, 2: 22, 3: 16, 4: 16, 5: 18, 6: 16, 7: 14, 8: 22, 9: 14, 10: 10,
                                         11: 12, 12: 12, 13: 12, 14: 16, 15: 24, 16: 18, 17: 15, 18: 16, 19: 14,
                                         20: 16, 21: 18, 22: 14, 23: 16, 24: 14, 25: 10, 26: 12})

    form = EmployeeImportForm(request.POST or None, request.FILES or None)
    summary = None
    if request.method == "POST" and form.is_valid():
        try:
            summary = import_employees_from_file(
                form.cleaned_data["file"],
                update_existing=form.cleaned_data["update_existing"],
            )
            ActivityLog.log(
                request, "Bulk employee import",
                f"{summary['created']} created, {summary['updated']} updated, {summary['skipped']} skipped",
            )
            messages.success(
                request,
                f"Import finished: {summary['created']} created, {summary['updated']} updated, {summary['skipped']} skipped.",
            )
        except ValueError as exc:
            form.add_error("file", str(exc))
    return render(request, "employees/import.html", {"form": form, "summary": summary})


@staff_required
@require_POST
def employee_bulk_delete(request):
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    employees = list(Employee.objects.filter(pk__in=ids).select_related("department").order_by("name"))
    if not employees:
        messages.warning(request, "Select at least one employee.")
        return redirect("employees:list")
    if request.POST.get("confirm") == "DELETE":
        from_devices = request.POST.get("scope", "devices") == "devices"
        try:
            count, job = delete_employees(employees, request, from_devices=from_devices)
        except DeleteBlocked as exc:
            messages.error(request, str(exc))
            return redirect("employees:list")
        if job:
            messages.success(request, f"{count} employee(s) deleted from the portal and being removed from the devices.")
            return redirect(job)
        messages.success(request, f"{count} employee(s) deleted from the portal."
                         + ("" if from_devices else " The devices were not changed."))
        return redirect("employees:list")
    if "confirm" in request.POST:
        messages.error(request, "Type DELETE to confirm.")
    return render(request, "employees/delete_confirm.html", {
        "employees": employees, "single": None, "summary": _delete_summary(employees),
    })


@staff_required
def removed_list(request):
    q = request.GET.get("q", "").strip()
    qs = RemovedDeviceUser.objects.select_related("removed_by").prefetch_related("removals__device")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(device_user_id__iexact=q))
    page = paginate(request, qs, 50)
    return render(request, "employees/removed_list.html", {"page": page, "q": q})


@staff_required
@require_POST
def removed_restore(request, pk):
    removed = get_object_or_404(RemovedDeviceUser, pk=pk)
    name, uid = removed.name, removed.device_user_id
    emp, job = restore_employee(removed, request)
    if emp is None and job is None:
        messages.info(request, f"ID {uid} is already used by an employee in the portal.")
    elif emp is None:
        messages.success(request, f"{name} will be re-imported from the devices by job #{job.pk}.")
    else:
        messages.success(request, f"{name} restored with {emp.fingerprints.count()} fingerprint(s) and is being "
                                  f"registered on the devices again (job #{job.pk}).")
        return redirect(emp)
    return redirect("employees:removed")


@staff_required
@require_POST
def deactivate_stale(request):
    """Portal-only cleanup: mark employees without recent punches as inactive (devices are not touched)."""
    try:
        days = max(int(request.POST.get("days", 60)), 1)
    except ValueError:
        days = 60
    include_never = bool(request.POST.get("include_never"))
    stale = _stale_employees_qs(days, request.session.get("active_location", ""), include_never=include_never)
    ids = list(stale.values_list("pk", flat=True))
    if not ids:
        messages.info(request, f"No active employees found without a punch in the last {days} day(s).")
        return redirect("employees:list")
    Employee.objects.filter(pk__in=ids).update(status=Employee.STATUS_INACTIVE)
    ActivityLog.log(request, "Bulk deactivate", f"{len(ids)} employees", f"no punch in {days} days")
    messages.success(request, f"{len(ids)} employee(s) with no punch in the last {days} day(s) marked inactive. "
                              "They remain on the devices; you can reactivate anyone from their edit page.")
    return redirect("employees:list")


DEPARTMENT_SUGGESTIONS = [
    {"name": "Administration", "code": "ADMIN"},
    {"name": "Human Resources", "code": "HR"},
    {"name": "Finance & Accounts", "code": "FIN"},
    {"name": "IT & Systems", "code": "IT"},
    {"name": "Operations", "code": "OPS"},
    {"name": "Reception & Front Desk", "code": "FRONT"},
    {"name": "Billing & Insurance", "code": "BILL"},
    {"name": "Nursing", "code": "NUR"},
    {"name": "OPD", "code": "OPD"},
    {"name": "ICU", "code": "ICU"},
    {"name": "Emergency", "code": "ER"},
    {"name": "Pharmacy", "code": "PHM"},
    {"name": "Laboratory", "code": "LAB"},
    {"name": "Radiology", "code": "RAD"},
    {"name": "Procurement", "code": "PROC"},
    {"name": "Maintenance", "code": "MAINT"},
    {"name": "Security", "code": "SEC"},
    {"name": "Housekeeping", "code": "HK"},
]

DESIGNATION_SUGGESTIONS = [
    {"name": "Director"},
    {"name": "Administrator"},
    {"name": "Manager"},
    {"name": "Assistant Manager"},
    {"name": "Supervisor"},
    {"name": "Team Lead"},
    {"name": "HR Executive"},
    {"name": "Accountant"},
    {"name": "Billing Executive"},
    {"name": "Receptionist"},
    {"name": "IT Support"},
    {"name": "Doctor"},
    {"name": "Consultant"},
    {"name": "Medical Officer"},
    {"name": "Head Nurse"},
    {"name": "Staff Nurse"},
    {"name": "Pharmacist"},
    {"name": "Lab Technician"},
    {"name": "Radiology Technician"},
    {"name": "Technician"},
    {"name": "Ward Boy"},
    {"name": "Security Guard"},
    {"name": "Housekeeping Staff"},
    {"name": "Driver"},
    {"name": "Intern"},
]

department_crud = SimpleCrud(
    Department, DepartmentForm, "department", "Departments",
    [("Name", "name"), ("Code", "code"), ("Employees", lambda o: o.employees.filter(status="active").count())],
    suggestions=DEPARTMENT_SUGGESTIONS,
)
designation_crud = SimpleCrud(
    Designation, DesignationForm, "designation", "Designations",
    [("Name", "name"), ("Employees", lambda o: o.employees.filter(status="active").count())],
    suggestions=DESIGNATION_SUGGESTIONS,
)
location_crud = SimpleCrud(
    Location, LocationForm, "location", "Locations",
    [("Name", "name"), ("Code", "code"), ("Time zone", "timezone_name"),
     ("Employees", lambda o: o.employees.filter(status="active").count()),
     ("Active", lambda o: "Yes" if o.is_active else "No")],
    help_text="Add hospital branches or office locations (e.g. Virar Main Hospital, Vasai Clinic). "
              "Use the branch switcher in the top bar to filter employees and dashboard stats by location.",
)


# ---------------------------------------------------------------- HR letters & document vault
@staff_required
def letter_templates(request):
    from .letters import seed_default_letter_templates
    if request.method == "POST" and request.POST.get("seed"):
        n = seed_default_letter_templates()
        messages.success(request, f"Added {n} starter letter template(s)." if n else "Starter templates already exist.")
        return redirect("employees:letter_templates")
    s = SystemSetting.get()
    if request.method == "POST" and request.POST.get("save_letterhead"):
        s.company_phone = (request.POST.get("company_phone") or "").strip()[:60]
        s.company_email = (request.POST.get("company_email") or "").strip()[:254]
        s.company_website = (request.POST.get("company_website") or "").strip()[:160]
        s.company_address = (request.POST.get("company_address") or "").strip()
        s.signatory_title = (request.POST.get("signatory_title") or "").strip()[:120]
        s.save()
        ActivityLog.log(request, "Letterhead contact updated")
        messages.success(request, "Saved hospital / organization contact & signature details for letters.")
        return redirect("employees:letter_templates")
    return render(request, "employees/letter_templates.html", {
        "templates": LetterTemplate.objects.all(),
        "recent_letters": IssuedLetter.objects.select_related("employee", "template")[:15],
        "settings_obj": s,
    })


@staff_required
def letter_template_form(request, pk=None):
    from .letters import LETTER_PLACEHOLDERS
    obj = get_object_or_404(LetterTemplate, pk=pk) if pk else None
    form = LetterTemplateForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        ActivityLog.log(request, "Letter template saved", obj.name)
        messages.success(request, f"Saved template '{obj.name}'.")
        return redirect("employees:letter_templates")
    return render(request, "employees/letter_template_form.html", {
        "form": form, "obj": obj, "placeholders": LETTER_PLACEHOLDERS,
    })


@staff_required
@require_POST
def letter_template_delete(request, pk):
    obj = get_object_or_404(LetterTemplate, pk=pk)
    name = obj.name
    obj.delete()
    ActivityLog.log(request, "Letter template deleted", name)
    messages.success(request, f"Deleted template '{name}'.")
    return redirect("employees:letter_templates")


@staff_required
def issue_letter(request, pk):
    from .letters import LETTER_PLACEHOLDERS, render_letter_text
    employee = get_object_or_404(
        Employee.objects.select_related("department", "designation", "salary_profile__structure"), pk=pk
    )
    tpl_id = request.GET.get("template", "").strip()
    tpl = LetterTemplate.objects.filter(pk=tpl_id).first() if tpl_id.isdigit() else None
    initial = {}
    if tpl:
        initial = {
            "template": tpl.pk,
            "title": tpl.name,
            "subject": render_letter_text(tpl.subject, employee),
            "rendered_body": render_letter_text(tpl.body, employee),
            "signatory_name": tpl.signatory_name,
            "signatory_title": tpl.signatory_title,
            "footer_contact": tpl.footer_contact,
            "show_logo": tpl.show_logo,
        }
    form = IssueLetterForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        letter = form.save(commit=False)
        letter.employee = employee
        letter.subject = render_letter_text(letter.subject, employee)
        letter.rendered_body = render_letter_text(letter.rendered_body, employee)
        letter.issued_by = request.user
        letter.save()
        ActivityLog.log(request, "Letter issued", employee, letter.title)
        messages.success(request, f"Issued '{letter.title}' to {employee.name}.")
        return redirect("employees:letter_detail", pk=letter.pk)
    return render(request, "employees/issue_letter.html", {
        "employee": employee, "form": form, "templates": LetterTemplate.objects.all(),
        "selected_tpl": tpl, "placeholders": LETTER_PLACEHOLDERS,
    })


@staff_required
def letter_detail(request, pk):
    letter = get_object_or_404(IssuedLetter.objects.select_related("employee", "template"), pk=pk)
    return render(request, "employees/letter_detail.html", {"letter": letter})


@staff_required
def letter_pdf(request, pk):
    from .letters import letter_pdf_response
    letter = get_object_or_404(IssuedLetter.objects.select_related("employee"), pk=pk)
    return letter_pdf_response(letter)


@staff_required
@require_POST
def letter_email(request, pk):
    from core.mailer import is_email_configured, send_portal_email
    from .letters import build_letter_pdf_bytes

    letter = get_object_or_404(IssuedLetter.objects.select_related("employee"), pk=pk)
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your Hostinger / SMTP settings in Settings.")
        return redirect("employees:letter_detail", pk=letter.pk)
    if not letter.employee.email:
        messages.error(request, f"{letter.employee.name} has no email address.")
        return redirect("employees:letter_detail", pk=letter.pk)
    pdf_bytes = build_letter_pdf_bytes(letter)
    send_portal_email(
        subject=letter.subject or letter.title,
        body=f"Hi {letter.employee.name},\n\nPlease find attached: {letter.title}.",
        to=[letter.employee.email],
        attachments=[(f"letter_{letter.employee.device_user_id}_{letter.pk}.pdf", pdf_bytes, "application/pdf")],
    )
    ActivityLog.log(request, "Letter emailed", letter.employee, letter.title)
    messages.success(request, f"Emailed letter to {letter.employee.email}.")
    return redirect("employees:letter_detail", pk=letter.pk)


@staff_required
@require_POST
def document_upload(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    form = EmployeeDocumentForm(request.POST, request.FILES)
    if form.is_valid():
        doc = form.save(commit=False)
        fname, raw, mime = form.cleaned_data["upload"]
        doc.employee = employee
        doc.file_name = fname[:160]
        doc.file_data = raw
        doc.content_type = mime
        doc.uploaded_by = request.user
        doc.save()
        ActivityLog.log(request, "Document uploaded", employee, doc.title)
        messages.success(request, f"Uploaded '{doc.title}'.")
    else:
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
    return redirect(employee)


@staff_required
def document_download(request, pk):
    from django.http import HttpResponse
    doc = get_object_or_404(EmployeeDocument, pk=pk)
    resp = HttpResponse(bytes(doc.file_data), content_type=doc.content_type)
    resp["Content-Disposition"] = f'attachment; filename="{doc.file_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@staff_required
@require_POST
def document_delete(request, pk):
    doc = get_object_or_404(EmployeeDocument.objects.select_related("employee"), pk=pk)
    emp = doc.employee
    title = doc.title
    doc.delete()
    ActivityLog.log(request, "Document deleted", emp, title)
    messages.success(request, f"Deleted '{title}'.")
    return redirect(emp)


@staff_required
@require_POST
def document_review(request, pk):
    doc = get_object_or_404(EmployeeDocument.objects.select_related("employee"), pk=pk)
    status = request.POST.get("status", "")
    if status not in dict(EmployeeDocument.STATUS_CHOICES):
        messages.error(request, "Invalid document status.")
        return redirect(doc.employee)
    doc.status = status
    doc.review_note = request.POST.get("review_note", "").strip()[:200]
    doc.save(update_fields=["status", "review_note"])
    ActivityLog.log(request, f"Document {status}", doc.employee, doc.title)
    messages.success(request, f"Marked '{doc.title}' as {doc.get_status_display()}.")
    return redirect(doc.employee)


# ---------------------------------------------------------------- company assets
@staff_required
def asset_list(request):
    status = request.GET.get("status", "all")
    qs = CompanyAsset.objects.select_related("assigned_to")
    if status != "all":
        qs = qs.filter(status=status)
    return render(request, "employees/asset_list.html", {
        "assets": qs, "status": status, "statuses": CompanyAsset.STATUS_CHOICES,
    })


@staff_required
def asset_form(request, pk=None):
    obj = get_object_or_404(CompanyAsset, pk=pk) if pk else None
    form = CompanyAssetForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        asset = form.save(commit=False)
        if asset.assigned_to and asset.status == CompanyAsset.STATUS_AVAILABLE:
            asset.status = CompanyAsset.STATUS_ASSIGNED
            if not asset.assigned_date:
                asset.assigned_date = timezone.localdate()
        elif not asset.assigned_to and asset.status == CompanyAsset.STATUS_ASSIGNED:
            asset.status = CompanyAsset.STATUS_AVAILABLE
        asset.save()
        ActivityLog.log(request, "Asset saved", asset.asset_tag, asset.name)
        messages.success(request, f"Saved asset '{asset.asset_tag} - {asset.name}'.")
        return redirect("employees:asset_list")
    return render(request, "employees/asset_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def asset_delete(request, pk):
    asset = get_object_or_404(CompanyAsset, pk=pk)
    tag = asset.asset_tag
    asset.delete()
    ActivityLog.log(request, "Asset deleted", tag)
    messages.success(request, f"Deleted asset '{tag}'.")
    return redirect("employees:asset_list")


# ---------------------------------------------------------------- insurance policies & hub
@staff_required
def insurance_list(request):
    from django.db.models import Sum

    tab = request.GET.get("tab", "policies")
    status = request.GET.get("status", "all")
    active_loc = str(request.session.get("active_location", "") or "")
    cutoff = timezone.localdate() + dt.timedelta(days=30)

    policies_qs = InsurancePolicy.objects.select_related("employee")
    enrollments_qs = InsuranceEnrollment.objects.select_related("policy", "employee")
    claims_qs = InsuranceClaim.objects.select_related("policy", "employee")
    if active_loc.isdigit():
        policies_qs = policies_qs.filter(Q(employee__location_id=int(active_loc)) | Q(employee__isnull=True))
        enrollments_qs = enrollments_qs.filter(employee__location_id=int(active_loc))
        claims_qs = claims_qs.filter(employee__location_id=int(active_loc))

    if status == "expiring":
        policies = policies_qs.filter(status=InsurancePolicy.STATUS_ACTIVE, expiry_date__lte=cutoff)
    elif status != "all":
        policies = policies_qs.filter(status=status)
    else:
        policies = policies_qs

    cfg = InsuranceSettings.get()
    settings_form = InsuranceSettingsForm(request.POST or None, instance=cfg)
    if request.method == "POST" and tab == "settings" and settings_form.is_valid():
        obj = settings_form.save(commit=False)
        if not (obj.payroll_deduction_name or "").strip():
            obj.payroll_deduction_name = "Insurance premium"
        obj.save()
        ActivityLog.log(request, "Insurance settings updated")
        messages.success(request, "Insurance settings saved.")
        return redirect(f"{reverse('employees:insurance_list')}?tab=settings")

    if tab == "reports" and request.GET.get("export") == "xlsx":
        rows = [
            [p.policy_number, p.provider, p.get_policy_type_display(),
             p.employee.name if p.employee else "Company / Group",
             float(p.coverage_amount), float(p.premium_amount), p.expiry_date.isoformat(), p.get_status_display()]
            for p in policies_qs
        ]
        return xlsx_response(
            "insurance_policies_report.xlsx", "Insurance",
            ["Policy #", "Provider", "Type", "Employee", "Coverage", "Premium", "Expiry", "Status"], rows,
        )

    renewals = policies_qs.filter(status=InsurancePolicy.STATUS_ACTIVE, expiry_date__lte=cutoff)
    stats = {
        "policy_count": policies_qs.filter(status=InsurancePolicy.STATUS_ACTIVE).count(),
        "enrollment_count": enrollments_qs.filter(status=InsuranceEnrollment.STATUS_ACTIVE).count(),
        "open_claims": claims_qs.filter(status__in=[InsuranceClaim.STATUS_SUBMITTED, InsuranceClaim.STATUS_REVIEW]).count(),
        "renewal_count": renewals.count(),
        "total_premium": policies_qs.filter(status=InsurancePolicy.STATUS_ACTIVE).aggregate(s=Sum("premium_amount"))["s"] or 0,
        "monthly_emp_deduction": enrollments_qs.filter(status=InsuranceEnrollment.STATUS_ACTIVE).aggregate(s=Sum("employee_premium_monthly"))["s"] or 0,
    }
    return render(request, "employees/insurance_list.html", {
        "tab": tab,
        "policies": policies,
        "enrollments": enrollments_qs,
        "claims": claims_qs,
        "renewals": renewals,
        "stats": stats,
        "ins_settings": cfg,
        "settings_form": settings_form,
        "status": status,
        "statuses": InsurancePolicy.STATUS_CHOICES,
    })


@staff_required
def enrollment_form(request, pk=None):
    obj = get_object_or_404(InsuranceEnrollment, pk=pk) if pk else None
    form = InsuranceEnrollmentForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        en = form.save()
        ActivityLog.log(request, "Insurance enrollment saved", en.employee.name, en.policy.policy_number)
        messages.success(request, f"Saved enrollment for '{en.employee.name}'.")
        return redirect(f"{reverse('employees:insurance_list')}?tab=enrollments")
    return render(request, "employees/enrollment_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def enrollment_delete(request, pk):
    en = get_object_or_404(InsuranceEnrollment, pk=pk)
    label = f"{en.employee.name} ({en.policy.policy_number})"
    en.delete()
    ActivityLog.log(request, "Insurance enrollment deleted", label)
    messages.success(request, f"Deleted enrollment '{label}'.")
    return redirect(f"{reverse('employees:insurance_list')}?tab=enrollments")


@staff_required
def claim_form(request, pk=None):
    obj = get_object_or_404(InsuranceClaim, pk=pk) if pk else None
    form = InsuranceClaimForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        cl = form.save()
        ActivityLog.log(request, "Insurance claim saved", cl.employee.name, f"₹{cl.claim_amount}")
        messages.success(request, f"Saved insurance claim for '{cl.employee.name}'.")
        return redirect(f"{reverse('employees:insurance_list')}?tab=claims")
    return render(request, "employees/claim_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def claim_delete(request, pk):
    cl = get_object_or_404(InsuranceClaim, pk=pk)
    label = f"{cl.employee.name} (₹{cl.claim_amount})"
    cl.delete()
    ActivityLog.log(request, "Insurance claim deleted", label)
    messages.success(request, f"Deleted claim '{label}'.")
    return redirect(f"{reverse('employees:insurance_list')}?tab=claims")


@staff_required
def insurance_form(request, pk=None):
    obj = get_object_or_404(InsurancePolicy, pk=pk) if pk else None
    form = InsurancePolicyForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        pol = form.save()
        ActivityLog.log(request, "Insurance policy saved", pol.policy_number, pol.provider)
        messages.success(request, f"Saved insurance policy '{pol.policy_number}'.")
        return redirect("employees:insurance_list")
    return render(request, "employees/insurance_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def insurance_delete(request, pk):
    pol = get_object_or_404(InsurancePolicy, pk=pk)
    num = pol.policy_number
    pol.delete()
    ActivityLog.log(request, "Insurance policy deleted", num)
    messages.success(request, f"Deleted insurance policy '{num}'.")
    return redirect("employees:insurance_list")


# ---------------------------------------------------------------- licences & vehicles
@staff_required
def licence_vehicle_list(request):
    rtype = request.GET.get("type", "all")
    status = request.GET.get("status", "all")
    qs = LicenceVehicle.objects.select_related("employee")
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        qs = qs.filter(Q(employee__location_id=int(active_loc)) | Q(employee__isnull=True))
    if rtype in (LicenceVehicle.RECORD_LICENCE, LicenceVehicle.RECORD_VEHICLE):
        qs = qs.filter(record_type=rtype)
    if status == "expiring":
        cutoff = timezone.localdate() + dt.timedelta(days=30)
        qs = qs.filter(status=LicenceVehicle.STATUS_ACTIVE, expiry_date__isnull=False, expiry_date__lte=cutoff)
    elif status != "all":
        qs = qs.filter(status=status)
    return render(request, "employees/licence_vehicle_list.html", {
        "records": qs,
        "rtype": rtype,
        "status": status,
        "record_types": LicenceVehicle.RECORD_CHOICES,
        "statuses": LicenceVehicle.STATUS_CHOICES,
    })


@staff_required
def licence_vehicle_form(request, pk=None):
    obj = get_object_or_404(LicenceVehicle, pk=pk) if pk else None
    form = LicenceVehicleForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        rec = form.save()
        ActivityLog.log(request, "Licence/Vehicle saved", rec.title, rec.identifier)
        messages.success(request, f"Saved '{rec.title} ({rec.identifier})'.")
        return redirect("employees:licence_vehicle_list")
    return render(request, "employees/licence_vehicle_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def licence_vehicle_delete(request, pk):
    rec = get_object_or_404(LicenceVehicle, pk=pk)
    label = f"{rec.title} ({rec.identifier})"
    rec.delete()
    ActivityLog.log(request, "Licence/Vehicle deleted", label)
    messages.success(request, f"Deleted '{label}'.")
    return redirect("employees:licence_vehicle_list")


# ---------------------------------------------------------------- background checks
@staff_required
def bgv_list(request):
    status = request.GET.get("status", "all")
    qs = BackgroundCheck.objects.select_related("employee")
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        qs = qs.filter(employee__location_id=int(active_loc))
    if status != "all":
        qs = qs.filter(status=status)
    return render(request, "employees/bgv_list.html", {
        "checks": qs, "status": status, "statuses": BackgroundCheck.STATUS_CHOICES,
    })


@staff_required
def bgv_form(request, pk=None):
    obj = get_object_or_404(BackgroundCheck, pk=pk) if pk else None
    form = BackgroundCheckForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        chk = form.save(commit=False)
        if chk.status in (BackgroundCheck.STATUS_VERIFIED, BackgroundCheck.STATUS_FAILED, BackgroundCheck.STATUS_WAIVED) and not chk.completed_date:
            chk.completed_date = timezone.localdate()
        chk.save()
        ActivityLog.log(request, "Background check saved", chk.employee.name, chk.get_check_type_display())
        messages.success(request, f"Saved background check for '{chk.employee.name}'.")
        return redirect("employees:bgv_list")
    return render(request, "employees/bgv_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def bgv_delete(request, pk):
    chk = get_object_or_404(BackgroundCheck, pk=pk)
    label = f"{chk.employee.name} - {chk.get_check_type_display()}"
    chk.delete()
    ActivityLog.log(request, "Background check deleted", label)
    messages.success(request, f"Deleted background check '{label}'.")
    return redirect("employees:bgv_list")


# ---------------------------------------------------------------- recruitment
@staff_required
def recruitment_list(request):
    stage = request.GET.get("stage", "all")
    job_id = request.GET.get("job", "").strip()
    active_loc = str(request.session.get("active_location", "") or "")

    jobs = JobOpening.objects.select_related("department", "location").annotate(candidate_count=Count("candidates"))
    candidates = Candidate.objects.select_related("job", "job__department", "hired_employee")
    if active_loc.isdigit():
        jobs = jobs.filter(Q(location_id=int(active_loc)) | Q(location__isnull=True))
        candidates = candidates.filter(Q(job__location_id=int(active_loc)) | Q(job__location__isnull=True))
    if job_id.isdigit():
        candidates = candidates.filter(job_id=int(job_id))
    if stage != "all":
        candidates = candidates.filter(stage=stage)

    return render(request, "employees/recruitment_list.html", {
        "jobs": jobs,
        "candidates": candidates,
        "stage": stage,
        "job_id": job_id,
        "stages": Candidate.STAGE_CHOICES,
    })


@staff_required
def job_form(request, pk=None):
    obj = get_object_or_404(JobOpening, pk=pk) if pk else None
    form = JobOpeningForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        job = form.save()
        ActivityLog.log(request, "Job opening saved", job.title, job.get_status_display())
        messages.success(request, f"Saved job opening '{job.title}'.")
        return redirect("employees:recruitment_list")
    return render(request, "employees/job_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def job_delete(request, pk):
    job = get_object_or_404(JobOpening, pk=pk)
    title = job.title
    job.delete()
    ActivityLog.log(request, "Job opening deleted", title)
    messages.success(request, f"Deleted job opening '{title}'.")
    return redirect("employees:recruitment_list")


@staff_required
def candidate_form(request, pk=None):
    obj = get_object_or_404(Candidate, pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("job", "").isdigit():
        initial["job"] = int(request.GET["job"])
    form = CandidateForm(request.POST or None, instance=obj, initial=initial)
    if request.method == "POST" and form.is_valid():
        cand = form.save()
        ActivityLog.log(request, "Candidate saved", cand.name, cand.job.title)
        messages.success(request, f"Saved candidate '{cand.name}'.")
        return redirect("employees:recruitment_list")
    return render(request, "employees/candidate_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def candidate_stage(request, pk):
    cand = get_object_or_404(Candidate, pk=pk)
    new_stage = request.POST.get("stage", "")
    valid_stages = {k for k, _ in Candidate.STAGE_CHOICES}
    if new_stage in valid_stages:
        cand.stage = new_stage
        cand.save(update_fields=["stage", "updated_at"])
        ActivityLog.log(request, "Candidate stage updated", cand.name, cand.get_stage_display())
        messages.success(request, f"Moved '{cand.name}' to {cand.get_stage_display()}.")
    return redirect("employees:recruitment_list")


@staff_required
@require_POST
def candidate_hire(request, pk):
    cand = get_object_or_404(Candidate.objects.select_related("job", "hired_employee"), pk=pk)
    if cand.hired_employee:
        messages.info(request, f"'{cand.name}' is already linked to employee #{cand.hired_employee.device_user_id}.")
        return redirect(cand.hired_employee)

    numeric_ids = [
        int(x) for x in Employee.objects.values_list("device_user_id", flat=True)
        if str(x).isdigit()
    ]
    next_id = str(max(numeric_ids, default=100) + 1)
    while Employee.objects.filter(device_user_id=next_id).exists():
        next_id = str(int(next_id) + 1)

    emp = Employee.objects.create(
        device_user_id=next_id,
        name=cand.name,
        email=cand.email,
        phone=cand.phone,
        department=cand.job.department,
        location=cand.job.location,
        employment_type=cand.job.employment_type,
        join_date=timezone.localdate(),
        status=Employee.STATUS_ACTIVE,
    )
    cand.hired_employee = emp
    cand.stage = Candidate.STAGE_HIRED
    cand.save(update_fields=["hired_employee", "stage", "updated_at"])
    ActivityLog.log(request, "Candidate hired", cand.name, f"Employee #{emp.device_user_id}")
    messages.success(request, f"Hired '{cand.name}' as Employee #{emp.device_user_id}. Complete any remaining profile/device details below.")
    return redirect("employees:edit", pk=emp.pk)


@staff_required
@require_POST
def candidate_delete(request, pk):
    cand = get_object_or_404(Candidate, pk=pk)
    name = cand.name
    cand.delete()
    ActivityLog.log(request, "Candidate deleted", name)
    messages.success(request, f"Deleted candidate '{name}'.")
    return redirect("employees:recruitment_list")


# ---------------------------------------------------------------- performance
@staff_required
def performance_list(request):
    status = request.GET.get("status", "all")
    active_loc = str(request.session.get("active_location", "") or "")
    goals = PerformanceGoal.objects.select_related("employee")
    reviews = PerformanceReview.objects.select_related("employee", "reviewer")
    if active_loc.isdigit():
        goals = goals.filter(employee__location_id=int(active_loc))
        reviews = reviews.filter(employee__location_id=int(active_loc))
    if status != "all":
        goals = goals.filter(status=status)

    return render(request, "employees/performance_list.html", {
        "goals": goals,
        "reviews": reviews,
        "status": status,
        "goal_statuses": PerformanceGoal.STATUS_CHOICES,
    })


@staff_required
def goal_form(request, pk=None):
    obj = get_object_or_404(PerformanceGoal, pk=pk) if pk else None
    form = PerformanceGoalForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        goal = form.save(commit=False)
        if goal.status == PerformanceGoal.STATUS_COMPLETED and goal.progress < 100:
            goal.progress = 100
        elif goal.progress == 100 and goal.status == PerformanceGoal.STATUS_IN_PROGRESS:
            goal.status = PerformanceGoal.STATUS_COMPLETED
        goal.save()
        ActivityLog.log(request, "Performance goal saved", goal.employee.name, goal.title)
        messages.success(request, f"Saved goal '{goal.title}'.")
        return redirect("employees:performance_list")
    return render(request, "employees/goal_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def goal_delete(request, pk):
    goal = get_object_or_404(PerformanceGoal, pk=pk)
    title = goal.title
    goal.delete()
    ActivityLog.log(request, "Performance goal deleted", title)
    messages.success(request, f"Deleted goal '{title}'.")
    return redirect("employees:performance_list")


@staff_required
def review_form(request, pk=None):
    obj = get_object_or_404(PerformanceReview, pk=pk) if pk else None
    form = PerformanceReviewForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        rev = form.save()
        ActivityLog.log(request, "Performance review saved", rev.employee.name, rev.cycle)
        messages.success(request, f"Saved performance review for '{rev.employee.name}'.")
        return redirect("employees:performance_list")
    return render(request, "employees/review_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def review_delete(request, pk):
    rev = get_object_or_404(PerformanceReview, pk=pk)
    label = f"{rev.employee.name} ({rev.cycle})"
    rev.delete()
    ActivityLog.log(request, "Performance review deleted", label)
    messages.success(request, f"Deleted performance review '{label}'.")
    return redirect("employees:performance_list")


# ---------------------------------------------------------------- meetings
@staff_required
def meetings_list(request):
    status = request.GET.get("status", "all")
    active_loc = str(request.session.get("active_location", "") or "")
    qs = Meeting.objects.select_related("location", "organizer").prefetch_related("attendees")
    if active_loc.isdigit():
        qs = qs.filter(Q(location_id=int(active_loc)) | Q(location__isnull=True))
    if status != "all":
        qs = qs.filter(status=status)
    return render(request, "employees/meetings_list.html", {
        "meetings": qs, "status": status, "statuses": Meeting.STATUS_CHOICES,
    })


@staff_required
def meeting_form(request, pk=None):
    obj = get_object_or_404(Meeting.objects.prefetch_related("attendees"), pk=pk) if pk else None
    form = MeetingForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        m = form.save()
        ActivityLog.log(request, "Meeting saved", m.title)
        messages.success(request, f"Saved meeting '{m.title}'.")
        return redirect("employees:meetings_list")
    active_employees = list(
        Employee.objects.filter(status=Employee.STATUS_ACTIVE).select_related("department").order_by("name")
    )
    if request.method == "POST":
        selected_ids = {int(x) for x in request.POST.getlist("attendees") if str(x).isdigit()}
    elif obj:
        selected_ids = set(obj.attendees.values_list("pk", flat=True))
    else:
        selected_ids = set()
    return render(request, "employees/meeting_form.html", {
        "form": form,
        "obj": obj,
        "active_employees": active_employees,
        "selected_attendee_ids": selected_ids,
    })


@staff_required
@require_POST
def meeting_email(request, pk):
    from core.mailer import is_email_configured, send_portal_email

    m = get_object_or_404(
        Meeting.objects.select_related("location", "organizer").prefetch_related("attendees"), pk=pk
    )
    back = safe_next(request, request.POST.get("next"), reverse("employees:meetings_list"))
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your SMTP settings in Settings first.")
        return redirect(back)

    kind = (request.POST.get("kind") or "schedule").strip()
    attendees = list(m.attendees.all())
    if not attendees:
        messages.warning(request, "No attendees selected for this meeting. Edit the meeting to choose attendees first.")
        return redirect(back)

    emails = sorted({a.email.strip() for a in attendees if a.email and a.email.strip()})
    skipped = len(attendees) - sum(1 for a in attendees if a.email and a.email.strip())
    if not emails:
        messages.error(request, "None of the selected attendees have an email address on file.")
        return redirect(back)

    if kind == "minutes" and not (m.minutes or "").strip():
        messages.warning(request, "No meeting minutes recorded yet. Add minutes before emailing them.")
        return redirect(back)

    when = timezone.localtime(m.scheduled_at).strftime("%d %b %Y, %I:%M %p")
    names = ", ".join(a.name for a in attendees)
    s = SystemSetting.get()
    details = (
        f"Title: {m.title}\n"
        f"Type: {m.get_meeting_type_display()}\n"
        f"When: {when} ({m.duration_minutes} minutes)\n"
        f"Branch: {m.location.name if m.location else 'All branches'}\n"
        f"Organizer: {m.organizer.name if m.organizer else '—'}\n"
        f"Room / Link: {m.room_or_link or '—'}\n"
        f"Attendees: {names}\n"
    )
    if kind == "minutes":
        subject = f"Meeting Minutes: {m.title} ({when})"
        body = (
            f"Hi team,\n\nHere are the minutes & action items for the meeting:\n\n"
            f"{details}\nMinutes & Action Items:\n{m.minutes}\n\n"
            f"Regards,\n{s.company_name}"
        )
    else:
        subject = f"Meeting Invite: {m.title} ({when})"
        body = (
            f"Hi team,\n\nYou are invited to the following meeting:\n\n"
            f"{details}\n"
            f"Regards,\n{s.company_name}"
        )

    try:
        send_portal_email(subject=subject, body=body, to=emails)
        ActivityLog.log(request, f"Meeting {kind} emailed", m.title, f"{len(emails)} recipient(s)")
        extra = f" ({skipped} attendee(s) skipped without email)" if skipped else ""
        messages.success(request, f"Emailed meeting {kind} to {len(emails)} attendee(s){extra}.")
    except Exception as exc:
        messages.error(request, f"Could not send email: {exc}")
    return redirect(back)


@staff_required
@require_POST
def meeting_delete(request, pk):
    m = get_object_or_404(Meeting, pk=pk)
    title = m.title
    m.delete()
    ActivityLog.log(request, "Meeting deleted", title)
    messages.success(request, f"Deleted meeting '{title}'.")
    return redirect("employees:meetings_list")


# ---------------------------------------------------------------- engagement / announcements
@staff_required
def engagement_list(request):
    active_loc = str(request.session.get("active_location", "") or "")
    qs = Announcement.objects.select_related("location")
    if active_loc.isdigit():
        qs = qs.filter(Q(location_id=int(active_loc)) | Q(location__isnull=True))
    return render(request, "employees/engagement_list.html", {"announcements": qs})


@staff_required
def announcement_form(request, pk=None):
    obj = get_object_or_404(Announcement, pk=pk) if pk else None
    form = AnnouncementForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        a = form.save()
        ActivityLog.log(request, "Announcement saved", a.title)
        messages.success(request, f"Saved announcement '{a.title}'.")
        return redirect("employees:engagement_list")
    return render(request, "employees/announcement_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def announcement_delete(request, pk):
    a = get_object_or_404(Announcement, pk=pk)
    title = a.title
    a.delete()
    ActivityLog.log(request, "Announcement deleted", title)
    messages.success(request, f"Deleted announcement '{title}'.")
    return redirect("employees:engagement_list")


# ---------------------------------------------------------------- helpdesk
@staff_required
def helpdesk_list(request):
    status = request.GET.get("status", "all")
    active_loc = str(request.session.get("active_location", "") or "")
    qs = HelpdeskTicket.objects.select_related("employee")
    if active_loc.isdigit():
        qs = qs.filter(Q(employee__location_id=int(active_loc)) | Q(employee__isnull=True))
    if status != "all":
        qs = qs.filter(status=status)
    return render(request, "employees/helpdesk_list.html", {
        "tickets": qs, "status": status, "statuses": HelpdeskTicket.STATUS_CHOICES,
    })


@staff_required
def helpdesk_form(request, pk=None):
    obj = get_object_or_404(HelpdeskTicket, pk=pk) if pk else None
    form = HelpdeskTicketForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        t = form.save()
        ActivityLog.log(request, "Helpdesk ticket saved", f"#{t.pk}", t.title)
        messages.success(request, f"Saved ticket #{t.pk}: '{t.title}'.")
        return redirect("employees:helpdesk_list")
    return render(request, "employees/helpdesk_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def helpdesk_delete(request, pk):
    t = get_object_or_404(HelpdeskTicket, pk=pk)
    title = t.title
    t.delete()
    ActivityLog.log(request, "Helpdesk ticket deleted", title)
    messages.success(request, f"Deleted ticket '{title}'.")
    return redirect("employees:helpdesk_list")


# ---------------------------------------------------------------- unified reports hub
@staff_required
def reports_hub(request):
    from django.db.models import Sum
    from payroll.models import PayrollRun, Payslip

    today = timezone.localdate()
    in_60 = today + dt.timedelta(days=60)
    active_loc = str(request.session.get("active_location", "") or "")

    emp_qs = Employee.objects.filter(status=Employee.STATUS_ACTIVE).select_related("location", "department")
    if active_loc.isdigit():
        emp_qs = emp_qs.filter(location_id=int(active_loc))

    headcount_rows = list(
        emp_qs.values("location__name", "department__name").annotate(total=Count("id")).order_by("location__name", "department__name")
    )

    # Probation due in next 60 days + upcoming birthdays/anniversaries in next 30 days
    probation_due = list(emp_qs.filter(probation_end_date__isnull=False, probation_end_date__gte=today, probation_end_date__lte=in_60).order_by("probation_end_date"))
    celebrations = []
    for e in emp_qs:
        for kind, src in (("Birthday", e.birthday), ("Work Anniversary", e.join_date)):
            if not src:
                continue
            try:
                nxt = src.replace(year=today.year)
            except ValueError:
                nxt = src.replace(year=today.year, day=28)
            if nxt < today:
                try:
                    nxt = src.replace(year=today.year + 1)
                except ValueError:
                    nxt = src.replace(year=today.year + 1, day=28)
            if 0 <= (nxt - today).days <= 30:
                celebrations.append({"employee": e, "kind": kind, "date": nxt})
    celebrations.sort(key=lambda x: x["date"])

    # Expiring insurance & licences/vehicles in next 60 days (or overdue)
    exp_ins = list(InsurancePolicy.objects.filter(status=InsurancePolicy.STATUS_ACTIVE, expiry_date__lte=in_60).select_related("employee"))
    exp_lv = list(LicenceVehicle.objects.filter(status=LicenceVehicle.STATUS_ACTIVE, expiry_date__isnull=False, expiry_date__lte=in_60).select_related("employee"))

    # Latest payroll run department cost
    latest_run = PayrollRun.objects.order_by("-month").first()
    payroll_dept_rows = []
    if latest_run:
        p_qs = Payslip.objects.filter(run=latest_run)
        if active_loc.isdigit():
            p_qs = p_qs.filter(employee__location_id=int(active_loc))
        payroll_dept_rows = list(
            p_qs.values("employee__department__name").annotate(
                headcount=Count("id"),
                gross=Sum("gross_earnings"),
                net=Sum("net_pay"),
            ).order_by("employee__department__name")
        )

    export = request.GET.get("export", "").strip()
    if export == "headcount":
        rows = [[r["location__name"] or "Unassigned", r["department__name"] or "Unassigned", r["total"]] for r in headcount_rows]
        return xlsx_response("headcount_by_branch_dept.xlsx", "Headcount", ["Branch / Location", "Department", "Active Staff"], rows)
    if export == "celebrations":
        rows = [[e.device_user_id, e.name, "Probation End", e.probation_end_date.isoformat()] for e in probation_due]
        rows += [[c["employee"].device_user_id, c["employee"].name, c["kind"], c["date"].isoformat()] for c in celebrations]
        return xlsx_response("probation_and_celebrations.xlsx", "Milestones", ["Employee ID", "Name", "Milestone", "Date"], rows)
    if export == "expiring":
        rows = [["Insurance", p.policy_number, p.provider, p.employee.name if p.employee else "Company", p.expiry_date.isoformat()] for p in exp_ins]
        rows += [[lv.get_record_type_display(), lv.identifier, lv.title, lv.employee.name if lv.employee else "—", lv.expiry_date.isoformat()] for lv in exp_lv]
        return xlsx_response("expiring_compliance.xlsx", "Expiring", ["Category", "ID / Policy #", "Title / Provider", "Employee", "Expiry Date"], rows)
    if export == "payroll_cost":
        rows = [[r["employee__department__name"] or "Unassigned", r["headcount"], float(r["gross"] or 0), float(r["net"] or 0)] for r in payroll_dept_rows]
        return xlsx_response("department_payroll_cost.xlsx", "Payroll Cost", ["Department", "Employees", "Total Gross", "Total Net Pay"], rows)

    return render(request, "employees/reports_hub.html", {
        "headcount_rows": headcount_rows,
        "probation_due": probation_due,
        "celebrations": celebrations,
        "exp_ins": exp_ins,
        "exp_lv": exp_lv,
        "latest_run": latest_run,
        "payroll_dept_rows": payroll_dept_rows,
    })


# ---------------------------------------------------------------- suspension management
@staff_required
def suspension_list(request):
    status = request.GET.get("status", "active")
    q = request.GET.get("q", "").strip()
    qs = EmployeeSuspension.objects.select_related("employee", "employee__department")
    if status in (EmployeeSuspension.STATUS_ACTIVE, EmployeeSuspension.STATUS_REINSTATED, EmployeeSuspension.STATUS_CANCELLED):
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(employee__name__icontains=q) | Q(employee__device_user_id__iexact=q) | Q(reason__icontains=q) | Q(order_reference__icontains=q))
    return render(request, "employees/suspension_list.html", {
        "suspensions": qs,
        "status": status,
        "q": q,
        "active_count": EmployeeSuspension.objects.filter(status=EmployeeSuspension.STATUS_ACTIVE).count(),
        "reinstated_count": EmployeeSuspension.objects.filter(status=EmployeeSuspension.STATUS_REINSTATED).count(),
    })


@staff_required
def suspension_form(request, pk=None):
    obj = get_object_or_404(EmployeeSuspension, pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("employee", "").isdigit():
        initial["employee"] = int(request.GET["employee"])
    if not obj:
        initial["start_date"] = timezone.localdate()
    form = EmployeeSuspensionForm(request.POST or None, instance=obj, initial=initial)
    if request.method == "POST" and form.is_valid():
        s = form.save(commit=False)
        if not obj:
            s.created_by = request.user
        s.save()
        ActivityLog.log(request, "Suspension saved", s.employee, f"{s.start_date} · {s.allowance_label()}")
        messages.success(request, f"Saved suspension record for {s.employee.name}.")
        return redirect(safe_next(request, request.POST.get("next") or request.GET.get("next"), reverse("employees:suspension_list")))
    return render(request, "employees/suspension_form.html", {"form": form, "obj": obj})


@staff_required
def suspension_reinstate(request, pk):
    obj = get_object_or_404(EmployeeSuspension.objects.select_related("employee"), pk=pk)
    if obj.status != EmployeeSuspension.STATUS_ACTIVE:
        messages.info(request, "This suspension record is already closed.")
        return redirect("employees:suspension_list")
    form = ReinstateSuspensionForm(
        request.POST or None,
        instance=obj,
        initial={"reinstatement_date": obj.end_date or timezone.localdate()},
    )
    if request.method == "POST" and form.is_valid():
        s = form.save(commit=False)
        s.status = EmployeeSuspension.STATUS_REINSTATED
        s.end_date = s.reinstatement_date
        s.reinstated_by = request.user
        s.save()
        ActivityLog.log(request, "Employee reinstated", s.employee, f"effective {s.reinstatement_date}")
        messages.success(request, f"{s.employee.name} reinstated effective {s.reinstatement_date:%d %b %Y}.")
        return redirect(safe_next(request, request.POST.get("next") or request.GET.get("next"), reverse("employees:suspension_list")))
    return render(request, "employees/suspension_reinstate.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def suspension_cancel(request, pk):
    obj = get_object_or_404(EmployeeSuspension.objects.select_related("employee"), pk=pk)
    obj.status = EmployeeSuspension.STATUS_CANCELLED
    obj.save(update_fields=["status", "updated_at"])
    ActivityLog.log(request, "Suspension cancelled", obj.employee, str(obj.start_date))
    messages.success(request, f"Cancelled suspension record for {obj.employee.name}.")
    return redirect(safe_next(request, request.POST.get("next"), reverse("employees:suspension_list")))


# ---------------------------------------------------------------- Employee ID Cards
def _parse_card_overrides(request):
    ori = (request.GET.get("orientation") or request.POST.get("orientation") or "").strip() or None
    sty = (request.GET.get("style") or request.POST.get("style") or "").strip() or None
    sides = (request.GET.get("sides") or request.POST.get("sides") or "").strip()
    if sides == "front":
        both = False
    elif sides == "both":
        both = True
    else:
        both = None
    return ori, sty, both


def _parse_card_extra_overrides(request):
    accent = (request.GET.get("accent") or request.POST.get("accent") or "").strip() or None
    secondary = (request.GET.get("secondary") or request.POST.get("secondary") or "").strip() or None
    lang = (request.GET.get("lang") or request.POST.get("lang") or "").strip() or None
    return accent, secondary, lang


@login_required
def id_card_stamp(request):
    cfg = IDCardSettings.get()
    if not cfg.stamp_image or not cfg.stamp_image_type:
        raise Http404("No stamp uploaded.")
    resp = HttpResponse(bytes(cfg.stamp_image), content_type=cfg.stamp_image_type)
    resp["Cache-Control"] = "private, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


def _selected_employees_for_cards(request):
    raw_ids = request.POST.getlist("ids") if request.method == "POST" else request.GET.getlist("ids")
    if len(raw_ids) == 1 and "," in raw_ids[0]:
        raw_ids = raw_ids[0].split(",")
    ids = [int(x) for x in raw_ids if str(x).strip().isdigit()]
    if not ids:
        return []
    qs = Employee.objects.filter(pk__in=ids).select_related("department", "designation", "location")
    by_id = {e.pk: e for e in qs}
    return [by_id[i] for i in ids if i in by_id]


@staff_required
def id_card_hub(request):
    from .id_cards import employee_card_readiness

    cfg = IDCardSettings.get()
    qs = Employee.objects.select_related("department", "designation", "location").order_by("name")
    active_loc = str(request.session.get("active_location", "") or "")
    if active_loc.isdigit():
        qs = qs.filter(location_id=int(active_loc))
    status = request.GET.get("status", "active")
    if status in (Employee.STATUS_ACTIVE, Employee.STATUS_INACTIVE):
        qs = qs.filter(status=status)
    dept_id = request.GET.get("department", "").strip()
    if dept_id.isdigit():
        qs = qs.filter(department_id=int(dept_id))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(device_user_id__iexact=q) | Q(phone__icontains=q))
    readiness = request.GET.get("readiness", "all")
    tab = request.GET.get("tab", "cards")
    card_status = request.GET.get("card_status", "all")

    active_card_ids = set(
        EmployeeIDCard.objects.filter(status=EmployeeIDCard.STATUS_ACTIVE).values_list("employee_id", flat=True)
    )
    all_rows = []
    ready_count = missing_photo_count = missing_bg_count = not_issued_count = 0
    for emp in qs:
        missing = employee_card_readiness(emp)
        has_issued = emp.pk in active_card_ids
        if not missing:
            ready_count += 1
        if "photo" in missing:
            missing_photo_count += 1
        if "blood group" in missing:
            missing_bg_count += 1
        if not has_issued:
            not_issued_count += 1
        if readiness == "ready" and missing:
            continue
        if readiness == "missing_photo" and "photo" not in missing:
            continue
        if readiness == "missing_blood" and "blood group" not in missing:
            continue
        if readiness == "not_issued" and has_issued:
            continue
        if readiness == "incomplete" and not missing:
            continue
        all_rows.append({"employee": emp, "missing": missing, "has_issued": has_issued})

    cutoff = timezone.localdate() + dt.timedelta(days=30)
    issued_qs = EmployeeIDCard.objects.select_related("employee", "employee__department", "asset", "issued_by")
    if active_loc.isdigit():
        issued_qs = issued_qs.filter(employee__location_id=int(active_loc))
    expiring_cards_count = issued_qs.filter(
        status=EmployeeIDCard.STATUS_ACTIVE, valid_until__isnull=False, valid_until__lte=cutoff
    ).count()
    active_issued_count = issued_qs.filter(status=EmployeeIDCard.STATUS_ACTIVE).count()
    if card_status == "expiring":
        issued_cards = issued_qs.filter(
            status=EmployeeIDCard.STATUS_ACTIVE, valid_until__isnull=False, valid_until__lte=cutoff
        )
    elif card_status in dict(EmployeeIDCard.STATUS_CHOICES):
        issued_cards = issued_qs.filter(status=card_status)
    else:
        issued_cards = issued_qs

    visitor_passes = VisitorPass.objects.select_related("host_employee")[:50]
    active_visitors_count = VisitorPass.objects.filter(status=VisitorPass.STATUS_ACTIVE).count()

    return render(request, "employees/id_card_hub.html", {
        "cfg": cfg,
        "tab": tab,
        "rows": all_rows,
        "issued_cards": issued_cards,
        "visitor_passes": visitor_passes,
        "active_visitors_count": active_visitors_count,
        "card_status": card_status,
        "card_statuses": EmployeeIDCard.STATUS_CHOICES,
        "active_issued_count": active_issued_count,
        "expiring_cards_count": expiring_cards_count,
        "not_issued_count": not_issued_count,
        "q": q,
        "status": status,
        "readiness": readiness,
        "departments": Department.objects.all(),
        "total_count": qs.count(),
        "ready_count": ready_count,
        "missing_photo_count": missing_photo_count,
        "missing_bg_count": missing_bg_count,
    })


@staff_required
def id_card_settings(request):
    from .id_cards import COLOR_PRESETS, build_id_card_context

    cfg = IDCardSettings.get()
    form = IDCardSettingsForm(request.POST or None, request.FILES or None, instance=cfg)
    if request.method == "POST" and form.is_valid():
        cfg = form.save(commit=False)
        if form.cleaned_data.get("clear_stamp"):
            cfg.stamp_image = None
            cfg.stamp_image_type = ""
            cfg.stamp_updated_at = timezone.now()
        elif form.cleaned_data.get("stamp_upload"):
            raw_bytes, mime = form.cleaned_data["stamp_upload"]
            cfg.stamp_image = raw_bytes
            cfg.stamp_image_type = mime
            cfg.stamp_updated_at = timezone.now()
        cfg.save()
        ActivityLog.log(request, "ID card settings updated")
        messages.success(request, "ID Card settings saved.")
        return redirect("employees:id_card_settings")
    if request.method == "POST":
        cfg = IDCardSettings.get()
    sample_emp = (
        Employee.objects.filter(status=Employee.STATUS_ACTIVE)
        .select_related("department", "designation", "location")
        .order_by("-photo_updated_at", "name")
        .first()
    )
    sample_card = build_id_card_context(sample_emp, cfg, request=request) if sample_emp else None
    return render(request, "employees/id_card_settings.html", {
        "form": form,
        "cfg": cfg,
        "sample_card": sample_card,
        "color_presets": COLOR_PRESETS,
        "saved_presets": IDCardPreset.objects.all(),
        "color_rules": IDCardColorRule.objects.select_related("department"),
        "color_rule_form": IDCardColorRuleForm(),
    })


@staff_required
@require_POST
def id_card_settings_reset(request):
    from .id_cards import reset_settings_to_defaults

    cfg = IDCardSettings.get()
    reset_settings_to_defaults(cfg)
    ActivityLog.log(request, "ID card settings reset to defaults")
    messages.success(request, "ID Card settings reset to defaults.")
    return redirect("employees:id_card_settings")


@staff_required
@require_POST
def id_card_preset_save(request):
    from .id_cards import snapshot_settings

    name = (request.POST.get("preset_name") or "").strip()[:80]
    if not name:
        messages.warning(request, "Enter a name for the preset.")
        return redirect("employees:id_card_settings")
    cfg = IDCardSettings.get()
    preset, created = IDCardPreset.objects.update_or_create(
        name=name, defaults={"config": snapshot_settings(cfg)}
    )
    ActivityLog.log(request, "ID card preset saved", preset.name)
    messages.success(request, f"{'Saved' if created else 'Updated'} preset '{preset.name}'.")
    return redirect("employees:id_card_settings")


@staff_required
@require_POST
def id_card_preset_apply(request, preset_pk):
    from .id_cards import apply_preset_to_settings

    preset = get_object_or_404(IDCardPreset, pk=preset_pk)
    cfg = IDCardSettings.get()
    apply_preset_to_settings(cfg, preset.config)
    ActivityLog.log(request, "ID card preset applied", preset.name)
    messages.success(request, f"Applied design preset '{preset.name}'.")
    return redirect("employees:id_card_settings")


@staff_required
@require_POST
def id_card_preset_delete(request, preset_pk):
    preset = get_object_or_404(IDCardPreset, pk=preset_pk)
    name = preset.name
    preset.delete()
    ActivityLog.log(request, "ID card preset deleted", name)
    messages.success(request, f"Deleted preset '{name}'.")
    return redirect("employees:id_card_settings")


@staff_required
@require_POST
def id_card_color_rule_save(request):
    form = IDCardColorRuleForm(request.POST)
    if form.is_valid():
        rule = form.save()
        ActivityLog.log(request, "ID card color rule added", str(rule))
        messages.success(request, f"Added color rule for {rule}.")
    else:
        messages.error(request, "Could not save color rule. Check color values.")
    return redirect("employees:id_card_settings")


@staff_required
@require_POST
def id_card_color_rule_delete(request, rule_pk):
    rule = get_object_or_404(IDCardColorRule, pk=rule_pk)
    label = str(rule)
    rule.delete()
    ActivityLog.log(request, "ID card color rule deleted", label)
    messages.success(request, f"Removed color rule for {label}.")
    return redirect("employees:id_card_settings")


@staff_required
def employee_id_card(request, pk):
    from .id_cards import COLOR_PRESETS, build_id_card_context, compute_valid_until

    employee = get_object_or_404(
        Employee.objects.select_related("department", "designation", "location"), pk=pk
    )
    cfg = IDCardSettings.get()
    ori, sty, both = _parse_card_overrides(request)
    accent, secondary, lang = _parse_card_extra_overrides(request)
    card = build_id_card_context(
        employee, cfg, orientation=ori, style=sty, show_both_sides=both, request=request,
        accent_override=accent, secondary_override=secondary, lang_override=lang,
    )
    issue_form = EmployeeIDCardIssueForm(initial={
        "valid_until": compute_valid_until(employee, cfg),
        "sync_asset": cfg.auto_create_asset,
    })
    return render(request, "employees/id_card_detail.html", {
        "employee": employee,
        "cfg": cfg,
        "card": card,
        "issue_form": issue_form,
        "card_history": employee.id_cards.select_related("asset", "issued_by")[:10],
        "orientations": IDCardSettings.ORIENTATION_CHOICES,
        "styles": IDCardSettings.STYLE_CHOICES,
        "languages": IDCardSettings.LANGUAGE_CHOICES,
        "color_presets": COLOR_PRESETS,
    })


@staff_required
@require_POST
def employee_id_card_issue(request, pk):
    from .id_cards import issue_id_card

    employee = get_object_or_404(Employee, pk=pk)
    cfg = IDCardSettings.get()
    form = EmployeeIDCardIssueForm(request.POST)
    if not form.is_valid():
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
        return redirect("employees:id_card", pk=employee.pk)
    card = issue_id_card(
        employee,
        user=request.user,
        valid_until=form.cleaned_data.get("valid_until"),
        reissue_reason=form.cleaned_data.get("reissue_reason") or "",
        notes=form.cleaned_data.get("notes") or "",
        sync_asset=form.cleaned_data.get("sync_asset"),
        cfg=cfg,
    )
    ActivityLog.log(request, "ID card issued", employee, f"{card.card_serial}" + (f" (Asset {card.asset.asset_tag})" if card.asset_id else ""))
    msg = f"Issued ID card {card.card_serial} to {employee.name}."
    if card.asset_id:
        msg += " Linked ID card asset updated."
    messages.success(request, msg)
    return redirect("employees:id_card", pk=employee.pk)


@staff_required
@require_POST
def id_card_status_update(request, card_pk):
    from .id_cards import update_id_card_status

    card = get_object_or_404(EmployeeIDCard.objects.select_related("employee", "asset"), pk=card_pk)
    new_status = (request.POST.get("status") or "").strip()
    note = (request.POST.get("note") or "").strip()[:200]
    try:
        update_id_card_status(card, new_status, note=note)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        ActivityLog.log(request, f"ID card marked {new_status}", card.employee, f"{card.card_serial} {note}".strip())
        messages.success(request, f"Marked {card.card_serial} as {card.get_status_display()}.")
    return redirect(safe_next(request, request.POST.get("next"), reverse("employees:id_card", args=[card.employee_id])))


@staff_required
@require_POST
def employee_id_card_email(request, pk):
    from core.mailer import is_email_configured, send_portal_email
    from .id_cards import build_single_id_card_pdf

    employee = get_object_or_404(
        Employee.objects.select_related("department", "designation", "location"), pk=pk
    )
    if not is_email_configured():
        messages.error(request, "Email is not configured. Save your SMTP settings in Settings first.")
        return redirect("employees:id_card", pk=employee.pk)
    if not employee.email:
        messages.error(request, f"{employee.name} has no email address on file.")
        return redirect("employees:id_card", pk=employee.pk)
    cfg = IDCardSettings.get()
    s = SystemSetting.get()
    ori, sty, both = _parse_card_overrides(request)
    pdf_bytes = build_single_id_card_pdf(
        employee, cfg, settings_obj=s, orientation=ori, style=sty, show_both_sides=both, request=request
    )
    safe_id = "".join(ch for ch in str(employee.device_user_id) if ch.isalnum() or ch in ("-", "_")) or str(employee.pk)
    try:
        send_portal_email(
            subject=f"Your Employee ID Card - {s.company_name}",
            body=(
                f"Hi {employee.name},\n\n"
                f"Please find attached your Employee ID Card (CR80 PDF) from {s.company_name}.\n\n"
                f"Regards,\nHR Department"
            ),
            to=[employee.email],
            attachments=[(f"id_card_{safe_id}.pdf", pdf_bytes, "application/pdf")],
        )
    except Exception as exc:
        messages.error(request, f"Could not send email: {exc}")
    else:
        ActivityLog.log(request, "ID card emailed", employee, employee.email)
        messages.success(request, f"Emailed ID card PDF to {employee.email}.")
    return redirect("employees:id_card", pk=employee.pk)


def verify_id_card(request, token):
    """Public QR verification page displaying ONLY safe badge validity details (no sensitive PII)."""
    card = get_object_or_404(
        EmployeeIDCard.objects.select_related("employee", "employee__department", "employee__designation", "employee__location"),
        verify_token=token,
    )
    state = card.verification_state
    state_meta = {
        "valid": ("Verified Active Employee", "success", "bi-patch-check-fill"),
        "expired": ("ID Card Expired", "warning", "bi-clock-history"),
        "lost": ("Reported Lost — Do Not Accept", "danger", "bi-exclamation-octagon-fill"),
        "revoked": ("Card Revoked — Invalid", "danger", "bi-shield-x"),
        "replaced": ("Replaced by Newer Card", "warning", "bi-arrow-repeat"),
        "inactive": ("Employee No Longer Active", "danger", "bi-person-x-fill"),
        "suspended": ("Employee Currently Suspended", "danger", "bi-pause-circle-fill"),
    }[state]
    s = SystemSetting.get()
    return render(request, "employees/id_card_verify.html", {
        "card": card,
        "employee": card.employee,
        "state": state,
        "state_label": state_meta[0],
        "state_variant": state_meta[1],
        "state_icon": state_meta[2],
        "company_name": s.company_name,
        "company_subtitle": s.company_subtitle,
        "company_phone": s.company_phone,
        "accent": IDCardSettings.get().resolved_color(s),
    })


def verify_id_card_photo(request, token):
    """Token-scoped employee photo for the public QR verification page (never exposes numeric PKs)."""
    card = get_object_or_404(EmployeeIDCard.objects.select_related("employee"), verify_token=token)
    emp = card.employee
    if not emp.photo or not emp.photo_type:
        raise Http404("No photo.")
    resp = HttpResponse(bytes(emp.photo), content_type=emp.photo_type)
    resp["Cache-Control"] = "private, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@staff_required
def employee_id_card_pdf(request, pk):
    from .id_cards import record_card_print, single_id_card_pdf_response

    employee = get_object_or_404(
        Employee.objects.select_related("department", "designation", "location"), pk=pk
    )
    cfg = IDCardSettings.get()
    ori, sty, both = _parse_card_overrides(request)
    accent, secondary, lang = _parse_card_extra_overrides(request)
    record_card_print([employee])
    ActivityLog.log(request, "ID card PDF downloaded", employee)
    return single_id_card_pdf_response(
        employee, cfg, orientation=ori, style=sty, show_both_sides=both, request=request,
        accent_override=accent, secondary_override=secondary, lang_override=lang,
    )


@staff_required
@require_POST
def id_card_bulk_issue(request):
    from urllib.parse import urlencode
    from .id_cards import issue_id_card

    employees = _selected_employees_for_cards(request)
    if not employees:
        messages.warning(request, "Select at least one employee to issue ID cards.")
        return redirect("employees:id_card_hub")
    cfg = IDCardSettings.get()
    issued = 0
    for emp in employees:
        issue_id_card(emp, user=request.user, reissue_reason="Bulk issue", cfg=cfg)
        issued += 1
    ActivityLog.log(request, "Bulk ID cards issued", f"{issued} employee(s)")
    messages.success(request, f"Issued {issued} tracked ID card(s) with QR verification codes.")
    qs = urlencode({"ids": ",".join(str(e.pk) for e in employees)})
    return redirect(f"{reverse('employees:id_card_bulk')}?{qs}")


@staff_required
def id_card_bulk(request):
    from .id_cards import build_id_card_context, record_card_print, resolve_card_options

    employees = _selected_employees_for_cards(request)
    if not employees:
        messages.warning(request, "Select at least one employee to print ID cards.")
        return redirect("employees:id_card_hub")
    record_card_print(employees)
    cfg = IDCardSettings.get()
    ori, sty, both = _parse_card_overrides(request)
    eff_ori, eff_sty, eff_both = resolve_card_options(cfg, ori, sty, both)
    cols = 3 if eff_ori == IDCardSettings.ORIENTATION_PORTRAIT else 2
    rows = 3 if eff_ori == IDCardSettings.ORIENTATION_PORTRAIT else 4
    per_page = cols * rows
    s = SystemSetting.get()
    rules = list(IDCardColorRule.objects.all())
    cards = [
        build_id_card_context(
            e, cfg, settings_obj=s, orientation=eff_ori, style=eff_sty, show_both_sides=eff_both,
            request=request, color_rules=rules,
        )
        for e in employees
    ]
    sheets = []
    for i in range(0, len(cards), per_page):
        chunk = cards[i: i + per_page]
        back_chunk = []
        if eff_both:
            for r_start in range(0, len(chunk), cols):
                row_items = chunk[r_start: r_start + cols]
                # Pad empty slots on right before reversing so duplex backs line up on long-edge flip
                padded = list(row_items) + [None] * (cols - len(row_items))
                back_chunk.extend(reversed(padded))
        sheets.append({"front": chunk, "back": back_chunk})
    return render(request, "employees/id_card_bulk_print.html", {
        "cfg": cfg,
        "sheets": sheets,
        "total_cards": len(cards),
        "orientation": eff_ori,
        "style": eff_sty,
        "show_both_sides": eff_both,
        "cols": cols,
        "ids_csv": ",".join(str(e.pk) for e in employees),
    })


@staff_required
def id_card_bulk_pdf(request):
    from .id_cards import bulk_id_cards_pdf_response, record_card_print

    employees = _selected_employees_for_cards(request)
    if not employees:
        messages.warning(request, "Select at least one employee to download ID cards PDF.")
        return redirect("employees:id_card_hub")
    record_card_print(employees)
    cfg = IDCardSettings.get()
    ori, sty, both = _parse_card_overrides(request)
    ActivityLog.log(request, "Bulk ID cards PDF downloaded", f"{len(employees)} employee(s)")
    return bulk_id_cards_pdf_response(
        employees, cfg, orientation=ori, style=sty, show_both_sides=both, request=request
    )


# ---------------------------------------------------------------- Visitor / Temporary Quick Passes
@staff_required
def visitor_pass_create(request):
    now = timezone.localtime()
    initial = {
        "valid_from": now.strftime("%Y-%m-%dT%H:%M"),
        "valid_until": (now + dt.timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M"),
    }
    form = VisitorPassForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        vp = form.save(commit=False)
        vp.pass_no = VisitorPass.next_pass_no()
        vp.verify_token = VisitorPass.generate_token()
        vp.created_by = request.user
        vp.save()
        ActivityLog.log(request, "Visitor pass created", vp.pass_no, vp.visitor_name)
        messages.success(request, f"Created visitor pass {vp.pass_no} for {vp.visitor_name}.")
        return redirect("employees:visitor_pass_print", pass_pk=vp.pk)
    return render(request, "employees/visitor_pass_form.html", {"form": form})


@staff_required
def visitor_pass_print(request, pass_pk):
    from .barcode import code128_svg
    from .qr import qr_svg

    vp = get_object_or_404(VisitorPass.objects.select_related("host_employee"), pk=pass_pk)
    s = SystemSetting.get()
    cfg = IDCardSettings.get()
    verify_text = f"PASS:{vp.pass_no}|{vp.visitor_name}|{vp.get_pass_type_display()}|UNTIL:{timezone.localtime(vp.valid_until):%Y-%m-%d %H:%M}"
    return render(request, "employees/visitor_pass_print.html", {
        "vp": vp,
        "cfg": cfg,
        "company_name": cfg.org_display_name or s.company_name,
        "company_subtitle": cfg.org_tagline or s.company_subtitle,
        "company_phone": s.company_phone,
        "qr_svg_html": qr_svg(verify_text),
        "barcode_svg_html": code128_svg(vp.pass_no, height=24, quiet=6),
    })


@staff_required
@require_POST
def visitor_pass_checkout(request, pass_pk):
    vp = get_object_or_404(VisitorPass, pk=pass_pk)
    vp.status = VisitorPass.STATUS_CHECKED_OUT
    vp.save(update_fields=["status"])
    ActivityLog.log(request, "Visitor checked out", vp.pass_no, vp.visitor_name)
    messages.success(request, f"Checked out {vp.visitor_name} ({vp.pass_no}).")
    return redirect(f"{reverse('employees:id_card_hub')}?tab=visitors")


@staff_required
@require_POST
def visitor_pass_delete(request, pass_pk):
    vp = get_object_or_404(VisitorPass, pk=pass_pk)
    label = f"{vp.pass_no} - {vp.visitor_name}"
    vp.delete()
    ActivityLog.log(request, "Visitor pass deleted", label)
    messages.success(request, f"Deleted visitor pass {label}.")
    return redirect(f"{reverse('employees:id_card_hub')}?tab=visitors")
