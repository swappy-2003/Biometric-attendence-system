import base64
import datetime as dt

from django.db import transaction
from django.utils import timezone

from core.models import ActivityLog
from devices.models import Device, DeviceJob, DeviceRemoval

from .models import Employee, FingerprintTemplate, RemovedDeviceUser


class DeleteBlocked(Exception):
    pass


def removed_names():
    """{device_user_id: name} of employees removed from the portal (used to label their punches)."""
    return dict(RemovedDeviceUser.objects.values_list("device_user_id", "name"))


def _backup(e):
    return {
        "name": e.name, "card_number": e.card_number, "device_password": e.device_password, "privilege": e.privilege,
        "email": e.email, "phone": e.phone, "notes": e.notes, "status": e.status,
        "employment_type": e.employment_type,
        "birthday": e.birthday.isoformat() if e.birthday else None,
        "join_date": e.join_date.isoformat() if e.join_date else None,
        "department_id": e.department_id, "designation_id": e.designation_id, "shift_id": e.shift_id,
        "sync_to_all_devices": e.sync_to_all_devices, "device_ids": list(e.devices.values_list("pk", flat=True)),
        "fingerprints": [
            {"finger_index": f.finger_index, "valid": f.valid, "template": base64.b64encode(bytes(f.template)).decode()}
            for f in e.fingerprints.all()
        ],
    }


@transaction.atomic
def delete_employees(employees, request, from_devices=False):
    """Delete employees from the portal, and - when from_devices - queue their removal from every device.

    Kept: their punches (unlinked, still shown under their name) and a backup for Restore.
    Device removal deletes only the person's user record and fingerprints; attendance logs stay on the devices.
    Returns (count, job or None).
    """
    employees = list(employees)
    ids = [e.pk for e in employees]
    if DeviceJob.objects.filter(employee_id__in=ids, status="running").exists():
        raise DeleteBlocked("A device job for this employee is running (e.g. fingerprint registration). "
                            "Wait for it to finish and try again.")
    DeviceJob.objects.filter(employee_id__in=ids, status="pending").update(status="cancelled", progress="Employee deleted")
    devices = list(Device.objects.filter(is_active=True)) if from_devices else []
    names, queued = [], 0
    for e in employees:
        removed, _ = RemovedDeviceUser.objects.update_or_create(
            device_user_id=e.device_user_id,
            defaults=dict(name=e.name, department=e.department.name if e.department_id else "",
                          removed_by=request.user if request.user.is_authenticated else None,
                          remove_from_devices=from_devices, backup=_backup(e)),
        )
        removed.removals.all().delete()
        for d in devices:
            if d.read_only:
                DeviceRemoval.objects.create(removed=removed, device=d, status="skipped", message="Device is write-protected")
            else:
                DeviceRemoval.objects.create(removed=removed, device=d)
                queued += 1
        login = e.user
        e.delete()
        if login is not None and not login.is_staff and not login.is_superuser:
            login.delete()
        names.append(f"{e.name} ({e.device_user_id})")
    job = None
    if queued:
        job = DeviceJob.objects.create(job_type=DeviceJob.TYPE_REMOVE_USERS,
                                       created_by=request.user if request.user.is_authenticated else None)
    ActivityLog.log(request, "Employee deleted" + (" (portal + devices)" if from_devices else " (portal only)"),
                    f"{len(names)} employee(s)", ", ".join(names)[:2000])
    return len(names), job


@transaction.atomic
def restore_employee(removed, request):
    """Re-create a deleted employee from the backup (with fingerprints) and send them to the devices again."""
    b = removed.backup or {}
    if Employee.objects.filter(device_user_id=removed.device_user_id).exists():
        removed.delete()
        return None, None
    if not b:
        removed.delete()  # older record without backup: the next user download re-imports from the devices
        job = DeviceJob.objects.create(job_type=DeviceJob.TYPE_PULL_USERS,
                                       created_by=request.user if request.user.is_authenticated else None)
        return None, job
    emp = Employee.objects.create(
        device_user_id=removed.device_user_id, name=b.get("name") or removed.name,
        card_number=b.get("card_number") or 0, device_password=b.get("device_password") or "",
        privilege=b.get("privilege") or 0, email=b.get("email") or "", phone=b.get("phone") or "",
        notes=b.get("notes") or "",
        birthday=dt.date.fromisoformat(b["birthday"]) if b.get("birthday") else None,
        join_date=dt.date.fromisoformat(b["join_date"]) if b.get("join_date") else None,
        department_id=b.get("department_id") if _exists("employees.Department", b.get("department_id")) else None,
        designation_id=b.get("designation_id") if _exists("employees.Designation", b.get("designation_id")) else None,
        employment_type=b.get("employment_type") or Employee.TYPE_PERMANENT,
        shift_id=b.get("shift_id") if _exists("attendance.Shift", b.get("shift_id")) else None,
        sync_to_all_devices=b.get("sync_to_all_devices", True),
    )
    emp.devices.set(Device.objects.filter(pk__in=b.get("device_ids") or []))
    for f in b.get("fingerprints") or []:
        tpl = base64.b64decode(f["template"])
        FingerprintTemplate.objects.create(employee=emp, finger_index=f["finger_index"], valid=f.get("valid", 1),
                                           template=tpl, size=len(tpl))
    link_orphan_punches(emp)
    removed.delete()  # also cancels any device removal that has not run yet
    job = DeviceJob.objects.create(job_type=DeviceJob.TYPE_PUSH_EMPLOYEE, employee=emp,
                                   created_by=request.user if request.user.is_authenticated else None)
    ActivityLog.log(request, "Deleted employee restored", emp, f"{len(b.get('fingerprints') or [])} fingerprint(s)")
    return emp, job


def _exists(model_label, pk):
    if not pk:
        return False
    from django.apps import apps
    return apps.get_model(model_label).objects.filter(pk=pk).exists()


def link_orphan_punches(employee):
    """Attach any previously collected punches for `employee.device_user_id` that have no employee yet."""
    from attendance.models import AttendanceLog
    return AttendanceLog.objects.filter(
        employee__isnull=True, device_user_id=employee.device_user_id
    ).update(employee=employee)


def forget_removed(device_user_id):
    """Called when an ID is registered again in the portal."""
    RemovedDeviceUser.objects.filter(device_user_id=device_user_id).delete()


def _has_hr_history(emp):
    """Return True if an employee record has HR/payroll records beyond auto-synced punches/fingerprints."""
    return (
        emp.leaves.exists()
        or emp.payslips.exists()
        or emp.documents.exists()
        or emp.loans.exists()
        or emp.assets.exists()
        or hasattr(emp, "salary")
    )


@transaction.atomic
def migrate_employee_device_id(
    employee,
    new_device_user_id,
    request,
    *,
    new_employment_type=None,
    promoted_date=None,
    target_devices=None,
    remove_from_devices=None,
    merge_placeholder=True,
):
    """Migrate an employee (e.g. Temp -> Permanent) to a new device_user_id without losing HR/punch history."""
    from attendance.models import AttendanceLog

    new_id = (new_device_user_id or "").strip()[:24]
    if not new_id:
        raise ValueError("Please enter the new device user ID.")
    old_id = employee.device_user_id
    if new_id == old_id:
        raise ValueError("New device user ID must be different from the current ID.")

    existing = Employee.objects.filter(device_user_id=new_id).exclude(pk=employee.pk).first()
    merged_punches = 0
    if existing:
        if not merge_placeholder or _has_hr_history(existing):
            raise ValueError(f"Device ID {new_id} already belongs to {existing.name}.")
        merged_punches = AttendanceLog.objects.filter(employee=existing).update(employee=employee)
        existing_fps = set(employee.fingerprints.values_list("finger_index", flat=True))
        for fp in existing.fingerprints.all():
            if fp.finger_index not in existing_fps:
                FingerprintTemplate.objects.create(
                    employee=employee,
                    finger_index=fp.finger_index,
                    valid=fp.valid,
                    template=fp.template,
                    size=fp.size,
                    source_device=fp.source_device,
                )
        login = existing.user
        existing.delete()
        if login is not None and not login.is_staff and not login.is_superuser:
            login.delete()

    forget_removed(new_id)

    employee.device_user_id = new_id
    if new_employment_type:
        employee.employment_type = new_employment_type
    if employee.employment_type == Employee.TYPE_PERMANENT:
        if promoted_date is not None:
            employee.promoted_date = promoted_date
        elif not employee.promoted_date:
            employee.promoted_date = timezone.localdate()
    if target_devices is not None:
        employee.sync_to_all_devices = False
    employee.device_links.all().delete()
    employee.save()
    if target_devices is not None:
        employee.devices.set(target_devices)

    linked_orphans = link_orphan_punches(employee)

    remove_list = [d for d in (remove_from_devices or []) if not d.read_only]
    if remove_list:
        removed, _ = RemovedDeviceUser.objects.update_or_create(
            device_user_id=old_id,
            defaults={
                "name": employee.name,
                "department": employee.department.name if employee.department_id else "",
                "removed_by": request.user if request.user.is_authenticated else None,
                "remove_from_devices": True,
                "backup": {},
            },
        )
        removed.removals.all().delete()
        for d in remove_list:
            DeviceRemoval.objects.create(removed=removed, device=d)
        DeviceJob.objects.create(
            job_type=DeviceJob.TYPE_REMOVE_USERS,
            created_by=request.user if request.user.is_authenticated else None,
        )

    DeviceJob.objects.create(
        job_type=DeviceJob.TYPE_PUSH_EMPLOYEE,
        employee=employee,
        created_by=request.user if request.user.is_authenticated else None,
    )

    detail = f"{old_id} -> {new_id} ({employee.get_employment_type_display()})"
    if employee.promoted_date:
        detail += f" | Promoted {employee.promoted_date:%Y-%m-%d}"
    if merged_punches or linked_orphans:
        detail += f" | {merged_punches + linked_orphans} punch(es) linked"
    if remove_list:
        detail += f" | queued removal from {', '.join(d.name for d in remove_list)}"
    ActivityLog.log(request, "Employee device ID migrated", employee, detail)
    return employee, merged_punches + linked_orphans


_IMPORT_ALIASES = {
    "employee id": "device_user_id", "emp id": "device_user_id", "id": "device_user_id",
    "pin": "device_user_id", "device user id": "device_user_id", "device_user_id": "device_user_id",
    "name": "name", "full name": "name",
    "branch": "location", "location": "location", "branch / location": "location",
    "department": "department", "dept": "department",
    "designation": "designation", "role": "designation", "title": "designation",
    "employment type": "employment_type", "employment_type": "employment_type", "type": "employment_type",
    "shift": "shift",
    "email": "email", "email address": "email",
    "phone": "phone", "mobile": "phone", "mobile number": "phone",
    "gender": "gender", "sex": "gender",
    "blood group": "blood_group", "blood_group": "blood_group", "blood": "blood_group",
    "birthday": "birthday", "dob": "birthday", "date of birth": "birthday",
    "join date": "join_date", "join_date": "join_date", "joining date": "join_date",
    "probation end date": "probation_end_date", "probation_end_date": "probation_end_date", "probation": "probation_end_date",
    "address": "address",
    "emergency contact": "emergency_contact_name", "emergency contact name": "emergency_contact_name",
    "emergency_contact_name": "emergency_contact_name",
    "emergency phone": "emergency_contact_phone", "emergency contact phone": "emergency_contact_phone",
    "emergency_contact_phone": "emergency_contact_phone",
    "aadhaar": "aadhaar_number", "aadhar": "aadhaar_number", "aadhaar number": "aadhaar_number",
    "aadhar number": "aadhaar_number", "aadhaar_number": "aadhaar_number", "aadhar_number": "aadhaar_number",
    "pan": "tax_id", "pan number": "tax_id", "tax id": "tax_id", "tax_id": "tax_id",
    "bank": "bank_name", "bank name": "bank_name", "bank_name": "bank_name",
    "bank account": "bank_account_number", "bank account number": "bank_account_number",
    "account number": "bank_account_number", "account no": "bank_account_number",
    "bank acc": "bank_account_number", "bank_account_number": "bank_account_number",
    "ifsc": "bank_ifsc", "ifsc code": "bank_ifsc", "bank_ifsc": "bank_ifsc",
    "uan": "uan_number", "pf": "uan_number", "pf number": "uan_number", "pf / uan": "uan_number", "pf/uan": "uan_number",
    "uan number": "uan_number", "uan_number": "uan_number",
    "esi": "esi_number", "esi number": "esi_number", "esi_number": "esi_number",
    "status": "status",
    "card": "card_number", "card number": "card_number", "card_number": "card_number", "rfid": "card_number",
    "notes": "notes",
}


def _clean_import_str(val, max_len=None, strip_dot_zero=False):
    s = str(val if val is not None else "").strip()
    if strip_dot_zero and s.endswith(".0") and s[:-2].lstrip("-").isdigit():
        s = s[:-2]
    return s[:max_len] if max_len else s


def _parse_import_date(val):
    if not val:
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    text = str(val).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{text}' (use YYYY-MM-DD or DD/MM/YYYY)")


def _read_tabular_rows(uploaded_file):
    """Read rows as list of (row_num, dict) from a CSV or XLSX upload."""
    import csv
    import io
    filename = (getattr(uploaded_file, "name", "") or "").lower()
    raw = uploaded_file.read()
    if filename.endswith(".xlsx"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        headers = None
        rows = []
        for idx, values in enumerate(it, 1):
            if headers is None:
                norm = [_IMPORT_ALIASES.get(str(h or "").strip().lower()) for h in values]
                if "device_user_id" in norm or "name" in norm:
                    headers = norm
                continue
            if not any(v is not None and str(v).strip() != "" for v in values):
                continue
            row = {headers[i]: values[i] for i in range(min(len(headers), len(values))) if headers[i]}
            rows.append((idx, row))
        wb.close()
        if headers is None:
            raise ValueError("Missing required 'Employee ID' and 'Name' header columns.")
        return rows

    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    headers = None
    rows = []
    for idx, values in enumerate(reader, 1):
        if headers is None:
            headers = [_IMPORT_ALIASES.get(str(h or "").strip().lower()) for h in values]
            continue
        if not any(str(v).strip() for v in values):
            continue
        row = {headers[i]: values[i] for i in range(min(len(headers), len(values))) if headers[i]}
        rows.append((idx, row))
    if not headers or ("device_user_id" not in headers and "name" not in headers):
        raise ValueError("Missing required 'Employee ID' and 'Name' header columns.")
    return rows


def import_employees_from_file(uploaded_file, update_existing=False):
    """Bulk create (or update) employees from a CSV/XLSX upload.

    Returns dict(created=int, updated=int, skipped=int, errors=[str]).
    """
    from attendance.models import Shift
    from .models import Department, Designation, Location

    rows = _read_tabular_rows(uploaded_file)
    dept_map = {d.name.strip().lower(): d for d in Department.objects.all()}
    desig_map = {d.name.strip().lower(): d for d in Designation.objects.all()}
    loc_map = {l.name.strip().lower(): l for l in Location.objects.all()}
    shift_map = {s.name.strip().lower(): s for s in Shift.objects.all()}

    created = updated = skipped = 0
    errors = []
    for row_num, row in rows:
        uid = _clean_import_str(row.get("device_user_id"), strip_dot_zero=True)
        name = " ".join(str(row.get("name") or "").split())
        if not uid or not name:
            errors.append(f"Row {row_num}: Employee ID and Name are required.")
            skipped += 1
            continue
        if len(uid) > 24 or not uid.isascii() or not uid.isalnum():
            errors.append(f"Row {row_num}: Employee ID '{uid}' must be ASCII letters/digits (max 24).")
            skipped += 1
            continue

        existing = Employee.objects.filter(device_user_id=uid).first()
        if existing and not update_existing:
            skipped += 1
            continue

        def _has_val(key):
            v = row.get(key)
            return key in row and v is not None and str(v).strip() != ""

        defaults = {"name": name[:120]}
        try:
            if _has_val("birthday"):
                defaults["birthday"] = _parse_import_date(row.get("birthday"))
            if _has_val("join_date"):
                defaults["join_date"] = _parse_import_date(row.get("join_date"))
            if _has_val("probation_end_date"):
                defaults["probation_end_date"] = _parse_import_date(row.get("probation_end_date"))
        except ValueError as exc:
            errors.append(f"Row {row_num} ({uid}): {exc}")
            skipped += 1
            continue

        if _has_val("card_number"):
            card_raw = _clean_import_str(row.get("card_number"), strip_dot_zero=True)
            if card_raw.isdigit():
                defaults["card_number"] = int(card_raw)

        if _has_val("location"):
            loc_name = " ".join(str(row.get("location") or "").split())
            loc = loc_map.get(loc_name.lower())
            if loc is None:
                loc, _ = Location.objects.get_or_create(name=loc_name)
                loc_map[loc_name.lower()] = loc
            defaults["location"] = loc

        if _has_val("department"):
            dept_name = " ".join(str(row.get("department") or "").split())
            dept = dept_map.get(dept_name.lower())
            if dept is None:
                dept, _ = Department.objects.get_or_create(name=dept_name)
                dept_map[dept_name.lower()] = dept
            defaults["department"] = dept

        if _has_val("designation"):
            desig_name = " ".join(str(row.get("designation") or "").split())
            desig = desig_map.get(desig_name.lower())
            if desig is None:
                desig, _ = Designation.objects.get_or_create(name=desig_name)
                desig_map[desig_name.lower()] = desig
            defaults["designation"] = desig

        if _has_val("shift"):
            shift_name = " ".join(str(row.get("shift") or "").split())
            shift_obj = shift_map.get(shift_name.lower())
            if shift_obj is not None:
                defaults["shift"] = shift_obj

        if _has_val("employment_type"):
            emp_type_raw = _clean_import_str(row.get("employment_type")).lower()
            defaults["employment_type"] = (
                Employee.TYPE_TEMPORARY if emp_type_raw in ("temporary", "temp") else Employee.TYPE_PERMANENT
            )

        if _has_val("status"):
            status_raw = _clean_import_str(row.get("status")).lower()
            defaults["status"] = (
                Employee.STATUS_INACTIVE if status_raw in ("inactive", "left") else Employee.STATUS_ACTIVE
            )

        if _has_val("gender"):
            g_raw = _clean_import_str(row.get("gender")).lower()
            if g_raw in ("male", "female", "other"):
                defaults["gender"] = g_raw

        if _has_val("blood_group"):
            bg_raw = _clean_import_str(row.get("blood_group")).upper().replace(" ", "").replace("−", "-")
            valid_bgs = {k for k, _ in Employee.BLOOD_GROUP_CHOICES if k}
            if bg_raw in valid_bgs:
                defaults["blood_group"] = bg_raw

        text_fields = [
            ("email", 254, False),
            ("phone", 30, True),
            ("address", None, False),
            ("emergency_contact_name", 120, False),
            ("emergency_contact_phone", 30, True),
            ("aadhaar_number", 20, True),
            ("tax_id", 30, False),
            ("bank_name", 120, False),
            ("bank_account_number", 40, True),
            ("bank_ifsc", 20, False),
            ("uan_number", 30, True),
            ("esi_number", 30, True),
            ("notes", None, False),
        ]
        for field_name, max_len, strip_dot in text_fields:
            if _has_val(field_name):
                defaults[field_name] = _clean_import_str(row.get(field_name), max_len=max_len, strip_dot_zero=strip_dot)

        if existing:
            for k, v in defaults.items():
                setattr(existing, k, v)
            existing.save()
            updated += 1
        else:
            emp = Employee.objects.create(device_user_id=uid, sync_to_all_devices=False, **defaults)
            forget_removed(uid)
            link_orphan_punches(emp)
            created += 1

    return {"created": created, "updated": updated, "skipped": skipped, "errors": errors}
