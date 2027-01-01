from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.templatetags.static import static
from django.urls import include, path
from django.views.generic import RedirectView

from attendance import selfservice
from attendance.views import holiday_crud, leavetype_crud, shift_crud
from core import views as core_views
from core.login import ProtectedLoginView
from employees import views as employee_views
from employees.views import department_crud, designation_crud, location_crud

admin.site.site_header = "Biometric Attendance - Database admin"

urlpatterns = [
    path("favicon.ico", RedirectView.as_view(url=static("img/favicon-32.png"), permanent=True)),
    path("", core_views.home, name="home"),
    path("setup/", core_views.first_run, name="first_run"),
    path("login/", ProtectedLoginView.as_view(), name="login"),
    path("logout/", core_views.logout_page, name="logout_page"),
    path("password/", auth_views.PasswordChangeView.as_view(success_url="/"), name="password_change"),
    path("dashboard/", core_views.dashboard, name="dashboard"),
    path("dashboard/live.json", core_views.live_feed, name="live_feed"),
    path("celebrations/", core_views.celebrations_calendar, name="celebrations_calendar"),
    path("celebrations/wish/", core_views.send_celebration_wish, name="send_celebration_wish"),
    path("live/", core_views.live_monitor, name="live_monitor"),
    path("settings/", core_views.settings_view, name="settings"),
    path("settings/test-email/", core_views.settings_test_email, name="settings_test_email"),
    path("settings/test-speaker/", core_views.settings_test_speaker, name="settings_test_speaker"),
    path("settings/email-master/", core_views.email_master, name="email_master"),
    path("settings/email-master/<int:pk>/delete/", core_views.email_master_delete, name="email_master_delete"),
    path("settings/roles/", core_views.staff_roles, name="staff_roles"),
    path("switch-branch/", core_views.switch_branch, name="switch_branch"),
    path("switch-language/", core_views.switch_language, name="switch_language"),
    path("search.json", core_views.global_search, name="global_search"),
    path("guide/", core_views.user_guide, name="user_guide"),
    path("company-logo/", core_views.company_logo, name="company_logo"),
    path("company-signature/", core_views.company_signature, name="company_signature"),
    path("activity/", core_views.activity_log, name="activity_log"),
    path("id/verify/<str:token>/", employee_views.verify_id_card, name="verify_id_card"),
    path("id/verify/<str:token>/photo/", employee_views.verify_id_card_photo, name="verify_id_card_photo"),
    path("employees/", include("employees.urls")),
    path("devices/", include("devices.urls")),
    path("attendance/", include("attendance.urls")),
    path("payroll/", include("payroll.urls")),
    path("me/", include((selfservice.urlpatterns, "selfservice"))),
    path("backups/", include("backups.urls")),
    path("django-admin/", admin.site.urls),
]
urlpatterns += department_crud.urls("setup/departments")
urlpatterns += designation_crud.urls("setup/designations")
urlpatterns += location_crud.urls("setup/locations")
urlpatterns += shift_crud.urls("setup/shifts")
urlpatterns += holiday_crud.urls("setup/holidays")
urlpatterns += leavetype_crud.urls("setup/leave-types")
