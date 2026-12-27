from django.urls import path

from . import views

app_name = "payroll"

urlpatterns = [
    path("", views.run_list, name="run_list"),
    path("template/", views.payslip_template, name="payslip_template"),
    path("sample-payslip/", views.sample_payslip, name="sample_payslip"),
    path("runs/<int:pk>/", views.run_detail, name="run_detail"),
    path("runs/<int:pk>/action/", views.run_action, name="run_action"),
    path("runs/<int:pk>/bulk-adjust/", views.run_bulk_adjust, name="run_bulk_adjust"),
    path("runs/<int:pk>/payslips.zip", views.run_bulk_payslips_zip, name="run_payslips_zip"),
    path("runs/<int:pk>/email-payslips/", views.run_email_payslips, name="run_email_payslips"),
    path("payslips/<int:pk>/", views.payslip_detail, name="payslip_detail"),
    path("payslips/<int:pk>/pdf/", views.payslip_pdf, name="payslip_pdf"),
    path("payslips/<int:pk>/email/", views.payslip_email, name="payslip_email"),
    path("payslips/<int:pk>/adjust/", views.payslip_adjust, name="payslip_adjust"),
    path("payslips/<int:pk>/toggle-hold/", views.payslip_toggle_hold, name="payslip_toggle_hold"),
    path("fnf/", views.fnf_list, name="fnf_list"),
    path("salaries/", views.salary_list, name="salary_list"),
    path("salaries/assign/", views.salary_assign, name="salary_assign"),
    path("salaries/<int:pk>/edit/", views.salary_assign, name="salary_edit"),
    path("structures/", views.structure_list, name="structure_list"),
    path("structures/new/", views.structure_form, name="structure_create"),
    path("structures/<int:pk>/edit/", views.structure_form, name="structure_edit"),
    path("components/", views.component_list, name="component_list"),
    path("components/new/", views.component_form, name="component_create"),
    path("components/<int:pk>/edit/", views.component_form, name="component_edit"),
    path("rules/", views.rule_list, name="rule_list"),
    path("rules/new/", views.rule_form, name="rule_create"),
    path("rules/<int:pk>/edit/", views.rule_form, name="rule_edit"),
    path("rules/<int:pk>/delete/", views.rule_delete, name="rule_delete"),
    path("loans/", views.loan_list, name="loan_list"),
    path("loans/<int:pk>/toggle/", views.loan_toggle, name="loan_toggle"),
    path("expenses/", views.expense_list, name="expense_list"),
    path("expenses/<int:pk>/review/", views.expense_review, name="expense_review"),
]
