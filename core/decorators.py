from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme


def safe_next(request, url, fallback):
    """`url` if it points to this site, else `fallback` (prevents open redirects)."""
    if url and url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
        return url
    return fallback


READONLY_ALLOWED_VIEWS = frozenset({
    "dashboard",
    "employees:reports_hub",
    "employees:list",
    "employees:detail",
    "employees:photo",
    "attendance:daily",
    "attendance:monthly",
    "attendance:exceptions",
    "attendance:list",
    "attendance:logs",
    "attendance:employee_card",
    "payroll:run_list",
    "payroll:run_detail",
    "payroll:payslip_detail",
    "payroll:payslip_pdf",
    "payroll:run_payslips_zip",
    "global_search",
    "switch_location",
    "set_language",
})


def staff_required(view):
    """Admin / HR pages."""
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            if hasattr(request.user, "employee"):
                return redirect("selfservice:home")
            raise PermissionDenied
        if get_staff_role(request.user) == "readonly":
            view_name = request.resolver_match.view_name if request.resolver_match else ""
            if request.method not in ("GET", "HEAD") and view_name not in ("switch_location", "set_language"):
                raise PermissionDenied("Read-only accounts cannot make changes.")
            if view_name not in READONLY_ALLOWED_VIEWS:
                raise PermissionDenied("Read-only accounts can only view and export reports.")
        return view(request, *args, **kwargs)
    return wrapper


def employee_required(view):
    """Employee self-service pages (request.employee is set)."""
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        employee = getattr(request.user, "employee", None)
        if employee is not None and not employee.is_active:
            raise PermissionDenied("Your employee account is inactive.")
        if employee is None:
            if request.user.is_staff:
                return redirect("dashboard")
            raise PermissionDenied("Your account is not linked to an employee.")
        request.employee = employee
        return view(request, *args, **kwargs)
    return wrapper


def superuser_required(view):
    """Backups contain all personal and biometric data: superusers only."""
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied("Only the main administrator can manage backups.")
        return view(request, *args, **kwargs)
    return wrapper


def get_staff_role(user):
    """Return the staff user's role ('admin', 'hr', 'payroll', 'manager', 'readonly'); superusers default to 'admin'."""
    if not getattr(user, "is_authenticated", False) or not user.is_staff:
        return ""
    if user.is_superuser:
        return "admin"
    prof = getattr(user, "staff_profile", None)
    return prof.role if prof else "admin"


def role_required(*roles):
    """Restrict a staff view to specific StaffProfile roles (superusers always allowed)."""
    def decorator(view):
        @wraps(view)
        @staff_required
        def wrapper(request, *args, **kwargs):
            if request.user.is_superuser or get_staff_role(request.user) in roles:
                return view(request, *args, **kwargs)
            raise PermissionDenied("Your role does not have permission to access this section.")
        return wrapper
    return decorator
