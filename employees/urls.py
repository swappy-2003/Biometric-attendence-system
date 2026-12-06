from django.urls import path

from . import views

app_name = "employees"

urlpatterns = [
    path("", views.employee_list, name="list"),
    path("new/", views.employee_form, name="create"),
    path("import/", views.employee_import, name="import"),
    path("deactivate-stale/", views.deactivate_stale, name="deactivate_stale"),
    path("bulk-update/", views.employee_bulk_update, name="bulk_update"),
    path("bulk-delete/", views.employee_bulk_delete, name="bulk_delete"),
    path("removed/", views.removed_list, name="removed"),
    path("removed/<int:pk>/restore/", views.removed_restore, name="restore"),
    path("<int:pk>/delete/", views.employee_delete, name="delete"),
    path("<int:pk>/", views.employee_detail, name="detail"),
    path("<int:pk>/edit/", views.employee_form, name="edit"),
    path("<int:pk>/push/", views.employee_push, name="push"),
    path("<int:pk>/enroll/", views.employee_enroll, name="enroll"),
    path("<int:pk>/login/", views.employee_login, name="login"),
    path("<int:pk>/photo/", views.employee_photo, name="photo"),
    path("<int:pk>/mark-day/", views.employee_mark_day, name="mark_day"),
    path("<int:pk>/letters/issue/", views.issue_letter, name="issue_letter"),
    path("<int:pk>/documents/upload/", views.document_upload, name="document_upload"),
    path("letters/templates/", views.letter_templates, name="letter_templates"),
    path("letters/templates/new/", views.letter_template_form, name="letter_template_create"),
    path("letters/templates/<int:pk>/edit/", views.letter_template_form, name="letter_template_edit"),
    path("letters/templates/<int:pk>/delete/", views.letter_template_delete, name="letter_template_delete"),
    path("letters/<int:pk>/", views.letter_detail, name="letter_detail"),
    path("letters/<int:pk>/pdf/", views.letter_pdf, name="letter_pdf"),
    path("letters/<int:pk>/email/", views.letter_email, name="letter_email"),
    path("documents/<int:pk>/download/", views.document_download, name="document_download"),
    path("documents/<int:pk>/delete/", views.document_delete, name="document_delete"),
    path("assets/", views.asset_list, name="asset_list"),
    path("assets/new/", views.asset_form, name="asset_create"),
    path("assets/<int:pk>/edit/", views.asset_form, name="asset_edit"),
    path("assets/<int:pk>/delete/", views.asset_delete, name="asset_delete"),
]
