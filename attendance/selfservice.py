"""Employee self-service portal (/me/)."""
import datetime as dt

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.decorators import employee_required

from .engine import compute_attendance, summarize
from .forms import LeaveRequestForm, RegularizationForm
from .models import LeaveRequest
from .views import leave_balances, month_end, parse_month


@employee_required
def home(request):
    emp = request.employee
    today = timezone.localdate()
    first = today.replace(day=1)
    days = compute_attendance([emp], first, today)[emp.pk]
    from employees.models import Announcement
    announcements = Announcement.objects.filter(
        is_active=True, publish_date__lte=today
    ).filter(Q(location_id=emp.location_id) | Q(location__isnull=True))[:5]
    return render(request, "selfservice/home.html", {
        "employee": emp, "today_rec": days[today], "summary": summarize(days.values()),
        "recent_logs": emp.logs.select_related("device")[:10], "balances": leave_balances(emp),
        "pending_leaves": emp.leaves.filter(status="pending"),
        "pending_regs": emp.regularizations.filter(status="pending"),
        "announcements": announcements,
    })


@employee_required
def my_attendance(request):
    emp = request.employee
    first = parse_month(request.GET.get("month"))
    last = month_end(first)
    days = compute_attendance([emp], first, last)[emp.pk]
    recs = [days[d] for d in sorted(days)]
    return render(request, "selfservice/attendance.html", {
        "employee": emp, "first": first, "recs": recs, "summary": summarize(recs),
        "prev_month": (first - dt.timedelta(days=1)).replace(day=1), "next_month": last + dt.timedelta(days=1),
    })


@employee_required
def my_leaves(request):
    emp = request.employee
    form = LeaveRequestForm(request.POST or None, employee=emp, enforce_quota=True)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Leave request submitted.")
        return redirect("selfservice:leaves")
    return render(request, "selfservice/leaves.html", {
        "form": form, "leaves": emp.leaves.select_related("leave_type"), "balances": leave_balances(emp),
    })


@employee_required
@require_POST
def cancel_leave(request, pk):
    lr = get_object_or_404(LeaveRequest, pk=pk, employee=request.employee, status="pending")
    lr.status = LeaveRequest.STATUS_CANCELLED
    lr.save(update_fields=["status"])
    messages.info(request, "Leave request cancelled.")
    return redirect("selfservice:leaves")


@employee_required
def my_regularizations(request):
    emp = request.employee
    form = RegularizationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        reg = form.save(commit=False)
        reg.employee = emp
        reg.save()
        messages.success(request, "Request submitted for approval.")
        return redirect("selfservice:regularizations")
    return render(request, "selfservice/regularizations.html", {
        "form": form, "items": emp.regularizations.all(),
    })


@employee_required
def my_payslips(request):
    from payroll.models import PayrollRun, Payslip
    payslips = Payslip.objects.filter(
        employee=request.employee,
        run__status__in=(PayrollRun.STATUS_LOCKED, PayrollRun.STATUS_PAID),
    ).select_related("run").order_by("-run__month")
    return render(request, "selfservice/payslips.html", {"payslips": payslips})


@employee_required
def my_payslip_pdf(request, pk):
    from payroll.models import PayrollRun, Payslip
    from payroll.payslip_pdf import payslip_pdf_response
    payslip = get_object_or_404(
        Payslip.objects.select_related("run", "employee", "employee__department", "employee__designation"),
        pk=pk,
        employee=request.employee,
        run__status__in=(PayrollRun.STATUS_LOCKED, PayrollRun.STATUS_PAID),
    )
    return payslip_pdf_response(payslip)


@employee_required
def my_expenses(request):
    from payroll.forms import ExpenseClaimForm
    from payroll.models import ExpenseClaim
    emp = request.employee
    form = ExpenseClaimForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        claim = form.save(commit=False)
        claim.employee = emp
        claim.save()
        messages.success(request, "Expense claim submitted for approval.")
        return redirect("selfservice:expenses")
    return render(request, "selfservice/expenses.html", {
        "form": form,
        "claims": ExpenseClaim.objects.filter(employee=emp),
    })


@employee_required
def my_records(request):
    from employees.forms import SelfServiceClaimForm
    from employees.models import InsuranceClaim, InsuranceEnrollment, InsurancePolicy, InsuranceSettings
    emp = request.employee
    ins_cfg = InsuranceSettings.get()
    enrollments = list(emp.insurance_enrollments.select_related("policy"))
    policies = InsurancePolicy.objects.filter(
        Q(employee=emp)
        | Q(id__in=[en.policy_id for en in enrollments])
        | Q(employee__isnull=True, status=InsurancePolicy.STATUS_ACTIVE)
    ).distinct()
    claim_form = SelfServiceClaimForm(
        request.POST if request.POST.get("action") == "submit_claim" else None,
        employee=emp,
    )
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "submit_claim" and ins_cfg.employees_submit_claims:
            if claim_form.is_valid():
                cl = claim_form.save(commit=False)
                cl.employee = emp
                cl.save()
                messages.success(request, "Insurance claim submitted.")
                return redirect("selfservice:records")
        elif action == "update_enrollment":
            en = get_object_or_404(InsuranceEnrollment, pk=request.POST.get("enrollment_id"), employee=emp)
            if ins_cfg.employees_manage_dependents:
                en.dependents = request.POST.get("dependents", "").strip()
            if ins_cfg.employees_manage_nominees:
                en.nominees = request.POST.get("nominees", "").strip()
            en.save()
            messages.success(request, "Updated insurance enrollment details.")
            return redirect("selfservice:records")

    return render(request, "selfservice/records.html", {
        "employee": emp,
        "letters": emp.issued_letters.select_related("template"),
        "goals": emp.goals.all(),
        "reviews": emp.reviews.select_related("reviewer"),
        "assets": emp.assets.all(),
        "policies": policies,
        "enrollments": enrollments,
        "claims": emp.insurance_claims.select_related("policy"),
        "ins_cfg": ins_cfg,
        "claim_form": claim_form,
    })


@employee_required
def my_letter_pdf(request, pk):
    from employees.letters import letter_pdf_response
    from employees.models import IssuedLetter
    letter = get_object_or_404(IssuedLetter.objects.select_related("employee"), pk=pk, employee=request.employee)
    return letter_pdf_response(letter)


@employee_required
def my_helpdesk(request):
    from employees.forms import SelfServiceTicketForm
    from employees.models import HelpdeskTicket
    emp = request.employee
    form = SelfServiceTicketForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        t = form.save(commit=False)
        t.employee = emp
        t.save()
        messages.success(request, f"Submitted helpdesk ticket #{t.pk}.")
        return redirect("selfservice:helpdesk")
    return render(request, "selfservice/helpdesk.html", {
        "form": form,
        "tickets": HelpdeskTicket.objects.filter(employee=emp),
    })


@employee_required
def my_profile(request):
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.forms import PasswordChangeForm
    from core.models import ActivityLog
    from employees.forms import EmployeeDocumentForm, SelfServiceProfileForm
    emp = request.employee
    action = request.POST.get("action") if request.method == "POST" else None
    profile_form = SelfServiceProfileForm(
        request.POST if action == "update_profile" else None,
        request.FILES if action == "update_profile" else None,
        instance=emp,
    )
    doc_form = EmployeeDocumentForm(
        request.POST if action == "upload_document" else None,
        request.FILES if action == "upload_document" else None,
    )
    pw_form = PasswordChangeForm(
        request.user,
        request.POST if action == "change_password" else None,
    )
    for f in pw_form.fields.values():
        f.widget.attrs["class"] = "form-control"
    if request.method == "POST":
        if action == "update_profile" and profile_form.is_valid():
            emp = profile_form.save(commit=False)
            if profile_form.cleaned_data.get("clear_photo"):
                emp.photo = None
                emp.photo_type = ""
                emp.photo_updated_at = timezone.now()
            elif profile_form.cleaned_data.get("photo_upload"):
                raw_bytes, mime = profile_form.cleaned_data["photo_upload"]
                emp.photo = raw_bytes
                emp.photo_type = mime
                emp.photo_updated_at = timezone.now()
            emp.save()
            ActivityLog.log(request, "Self-service profile updated", emp)
            messages.success(request, "Profile updated.")
            return redirect("selfservice:profile")
        if action == "upload_document" and doc_form.is_valid():
            doc = doc_form.save(commit=False)
            fname, raw, mime = doc_form.cleaned_data["upload"]
            doc.employee = emp
            doc.file_name = fname[:160]
            doc.file_data = raw
            doc.content_type = mime
            doc.uploaded_by = request.user
            doc.save()
            ActivityLog.log(request, "Document uploaded", emp, doc.title)
            messages.success(request, f"Uploaded '{doc.title}'.")
            return redirect("selfservice:profile")
        if action == "change_password" and pw_form.is_valid():
            user = pw_form.save()
            update_session_auth_hash(request, user)
            ActivityLog.log(request, "Self-service password changed", emp)
            messages.success(request, "Your password has been updated.")
            return redirect("selfservice:profile")
    return render(request, "selfservice/profile.html", {
        "employee": emp,
        "profile_form": profile_form,
        "doc_form": doc_form,
        "pw_form": pw_form,
        "documents": emp.documents.all(),
    })


@employee_required
def my_document_download(request, pk):
    from employees.models import EmployeeDocument
    doc = get_object_or_404(EmployeeDocument, pk=pk, employee=request.employee)
    resp = HttpResponse(bytes(doc.file_data), content_type=doc.content_type)
    resp["Content-Disposition"] = f'attachment; filename="{doc.file_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@employee_required
def my_id_card(request):
    from employees.id_cards import build_id_card_context
    from employees.models import IDCardSettings

    cfg = IDCardSettings.get()
    if not cfg.allow_self_service_view:
        messages.warning(request, "Digital ID card access is currently disabled by HR.")
        return redirect("selfservice:home")
    card = build_id_card_context(request.employee, cfg, request=request)
    return render(request, "selfservice/id_card.html", {"employee": request.employee, "card": card})


@employee_required
def my_id_card_pdf(request):
    from employees.id_cards import single_id_card_pdf_response
    from employees.models import IDCardSettings

    cfg = IDCardSettings.get()
    if not cfg.allow_self_service_view:
        messages.warning(request, "Digital ID card download is currently disabled by HR.")
        return redirect("selfservice:home")
    return single_id_card_pdf_response(request.employee, cfg, request=request)


@employee_required
@require_POST
def my_document_delete(request, pk):
    from core.models import ActivityLog
    from employees.models import EmployeeDocument
    doc = get_object_or_404(EmployeeDocument, pk=pk, employee=request.employee)
    title = doc.title
    doc.delete()
    ActivityLog.log(request, "Document deleted", request.employee, title)
    messages.success(request, f"Deleted '{title}'.")
    return redirect("selfservice:profile")


app_name = "selfservice"
urlpatterns = [
    path("", home, name="home"),
    path("attendance/", my_attendance, name="attendance"),
    path("leaves/", my_leaves, name="leaves"),
    path("leaves/<int:pk>/cancel/", cancel_leave, name="cancel_leave"),
    path("missed-punch/", my_regularizations, name="regularizations"),
    path("payslips/", my_payslips, name="payslips"),
    path("payslips/<int:pk>/pdf/", my_payslip_pdf, name="payslip_pdf"),
    path("expenses/", my_expenses, name="expenses"),
    path("records/", my_records, name="records"),
    path("letters/<int:pk>/pdf/", my_letter_pdf, name="letter_pdf"),
    path("helpdesk/", my_helpdesk, name="helpdesk"),
    path("profile/", my_profile, name="profile"),
    path("id-card/", my_id_card, name="id_card"),
    path("id-card/pdf/", my_id_card_pdf, name="id_card_pdf"),
    path("documents/<int:pk>/download/", my_document_download, name="document_download"),
    path("documents/<int:pk>/delete/", my_document_delete, name="document_delete"),
]
