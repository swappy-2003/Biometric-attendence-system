# BioAttend Codebase Guide

A detailed map of where each piece of logic lives in the repository.

---

## 1. High-Level Architecture

BioAttend is a Django (`6.1.1`) application with two runtime processes:

1. **Web Server** (`config/wsgi.py`, Gunicorn/Waitress/Django `runserver`): serves the HR/admin portal, employee self-service (`/me/`), and `/healthz`.
2. **Background Worker** (`manage.py run_worker`): a single-instance process (enforced via `var/run/worker.lock`) that:
   - Executes queued `DeviceJob` rows sequentially (`devices/jobs.py`).
   - Schedules periodic attendance pulls and multi-device user/fingerprint syncs (`core/management/commands/run_worker.py`).
   - Runs `LiveManager` (`devices/live.py`) with one listener thread per active live device for real-time `EF_ATTLOG` punches.
   - Runs `BackupManager` (`backups/worker.py`) for scheduled and manual backups.

Both processes share either SQLite (configured in `WAL` mode with `IMMEDIATE` transactions and a 30s timeout) or PostgreSQL (`DATABASE_URL`).

---

## 2. Project Configuration (`config/`)

| File | Logic |
|---|---|
| `config/settings.py` | Environment loading (`.env`), `SECRET_KEY` (>= 40 chars) validation, middleware stack, database setup (SQLite WAL vs. `DATABASE_URL`), CSP (`SECURE_CSP`), HTTPS/HSTS toggles, login lockout thresholds (`LOGIN_MAX_FAILURES`, `LOGIN_LOCK_MINUTES`), `TIME_ZONE` (must match device local clocks), `VAR_DIR`, `BACKUP_WORK_DIR`, `SIMULATOR_DIR`, `RCLONE_BINARY`, and rotating file/error/admin-email logging. |
| `config/urls.py` | Root URL routing: `/`, `/setup/`, `/login/`, `/logout/`, `/password/`, `/dashboard/`, `/dashboard/live.json`, `/live/`, `/settings/`, `/activity/`, `/employees/`, `/devices/`, `/attendance/`, `/me/`, `/backups/`, `/django-admin/`, plus `SimpleCrud` routes under `/setup/{departments,designations,shifts,holidays,leave-types}/`. |
| `config/wsgi.py` / `config/asgi.py` | Standard WSGI/ASGI entrypoints. |

---

## 3. Core App (`core/`)

| File | Logic |
|---|---|
| `core/models.py` | `SystemSetting` (singleton `pk=1` storing company name, 12h/24h time format, auto-sync intervals, default shift, auto-shift-detection toggle, and worker heartbeat/sync timestamps) and `ActivityLog` (audit trail of admin actions & login lockouts). |
| `core/views.py` | `home` (role-based redirect to dashboard or self-service), `logout_page` (POST-only logout), `dashboard` (today's summary, 7-day trend, department breakdown, late arrivals, device live states, pending requests), `live_feed` (`/dashboard/live.json`), `live_monitor`, `settings_view`, `activity_log`, `first_run`, and `healthz`. |
| `core/firstrun.py` | `FirstRunMiddleware` redirects all requests to `/setup/` until an active superuser exists. Manages the one-time setup code (`var/setup-code.txt`, bypassed on loopback in `DESKTOP_MODE`) and `create_defaults()` (General shift + default leave types). |
| `core/login.py` | `ProtectedLoginView`: brute-force protection using Django cache keyed by `REMOTE_ADDR` + username; returns HTTP `429` when locked and logs lockouts to `ActivityLog`. |
| `core/decorators.py` | `staff_required`, `employee_required` (attaches `request.employee`, blocks inactive employees), `superuser_required` (guards backups/restores), and `safe_next()` (open-redirect prevention). |
| `core/middleware.py` | `HealthCheckMiddleware`: short-circuits `/healthz` before `ALLOWED_HOSTS` / HTTPS redirect checks; returns `503` during backup restore maintenance mode. |
| `core/crud.py` | `SimpleCrud`: generic list/create/edit/delete view & URL generator used for `Department`, `Designation`, `Shift`, `Holiday`, and `LeaveType`. |
| `core/context_processors.py` | `app_context`: injects `settings_obj`, `company_name`, `time_12h`, `desktop_window` flag, `worker_online`, and staff navbar badge counts (`nav_counts`). |
| `core/secrets.py` | `encrypt_secret()` / `decrypt_secret()` using Fernet with a key derived via SHA-256 from `SECRET_KEY` (used for backup destination passwords, SSH keys, passphrases, and rclone configs). |
| `core/excel.py` | `xlsx_response()` and `csv_response()`, including `safe_cell()` to neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`). |
| `core/timefmt.py` | `fmt_time()` and `fmt_datetime()` respecting `SystemSetting.time_format` (`24` vs `12`) with a 10-second in-memory cache. |
| `core/osutil.py` | Cross-platform helpers (Windows/macOS/Linux): `acquire_exclusive_lock()` (`msvcrt`/`fcntl`), `pid_alive()`, `manage_command()` (supports PyInstaller frozen binary), and `background_process_kwargs()`. |
| `core/pagination.py` | Shared pagination helper for list views. |
| `core/management/commands/` | `run_worker.py` (main worker loop, heartbeat, auto-sync scheduler, 7-day automatic job cleanup), `setup_system.py` (creates defaults + prints setup code), `setup_code.py`, `demo_data.py` (populates sample data with simulator devices), and `production_check.py` (pre-go-live configuration/environment audit). |

---

## 4. Employees App (`employees/`)

| File | Logic |
|---|---|
| `employees/models.py` | `Department`, `Designation`, `Employee` (`device_user_id` PIN, `card_number`, `device_password`, `privilege`, `sync_to_all_devices` / M2M `devices`, optional `user` link for self-service, `target_devices()`), `FingerprintTemplate` (binary template per employee + finger index `0–9`), `RemovedDeviceUser` (stores deleted employee JSON + base64 fingerprints for Restore and blocks re-import on sync), and `device_name_for()` (24-byte UTF-8 truncation for ZK packets). |
| `employees/services.py` | `delete_employees()` (checks for running jobs, cancels pending jobs, snapshots employee + fingerprints into `RemovedDeviceUser`, queues `DeviceRemoval` rows for active non-read-only devices, preserves `AttendanceLog` rows unlinked) and `restore_employee()` (rebuilds employee + fingerprints from backup, re-links orphan logs, queues `TYPE_PUSH_EMPLOYEE`). |
| `employees/views.py` | `employee_list` (search/filter/sort + XLSX export), `employee_form` (create/edit + optional immediate push job), `employee_detail` (current-month attendance summary, per-device link/fingerprint matrix, recent logs, remote enroll modal), `employee_push`, `employee_enroll`, `employee_login` (create/manage self-service `User`), `employee_delete`, `employee_bulk_delete`, `deactivate_stale`, `removed_list`, and `removed_restore`. |
| `employees/forms.py` | `EmployeeForm`, `EnrollForm`, `LoginAccountForm`, `DepartmentForm`, `DesignationForm`. |
| `employees/urls.py` | Routes under `/employees/`. |

---

## 5. Devices App (`devices/`)

| File | Logic |
|---|---|
| `devices/models.py` | `Device` (IP/port/comm key, `driver`: `zk` or `simulator`, `is_enroll_device`, `live_enabled`, `read_only`, hardware metadata, capacity/counts, clock drift), `DeviceLiveStatus` (listener state & freshness), `DeviceUserLink` (maps portal `Employee` to device-specific internal `uid`, stored fingers, card, privilege), `DeviceRemoval`, `FingerprintReplacement`, and `DeviceJob` (queued/running/completed job log + structured `result` JSON). |
| `devices/drivers.py` | Device abstraction via `open_session(device)` returning `ZKSession` or `SimulatorSession` (JSON files in `VAR_DIR/simulators/`). **Safety net:** monkey-patches destructive `pyzk.ZK` methods (`delete_user`, `delete_user_template`, `clear_data`, `clear_attendance`, `poweroff`, `restart`) at import time to raise `DestructiveOperationBlocked`; only specific `ZKSession` methods hold private references to the originals (`clear_data` and `poweroff` remain permanently blocked). Also contains `EventReader` for live events and remote `enroll_finger()`. |
| `devices/sync.py` | All synchronization & device maintenance logic: `read_device_state()` (aborts on incomplete reads), `names_compatible()` (conflict detection), `pull_users()` / `merge_device_users()`, `push_users()` (supports `dry_run=True` via `PreviewSession`, allocates free `uid`s, re-sends existing fingers alongside new ones, handles `FingerprintReplacement`), `sync_all_devices()` (pulls all reachable devices, then pushes where `needs_push()` is true), `pull_attendance()` / `save_punches()`, `sync_time()`, `restart_device()`, `clear_device_attendance()` (locks keypad, reads & verifies every punch is in portal, writes CSV safety copy to `var/device-records/`, then clears), `process_removals()`, and `enroll_fingerprint()` (remote enrollment with rollback of old template if replacement scan fails). |
| `devices/jobs.py` | `enqueue()` (deduplicates identical pending jobs), `claim_next_job()` (serializes jobs one at a time, prioritizing `TYPE_ENROLL`), and `run_job()` (dispatches to `sync.*`, sets `success`/`partial`/`failed`/`cancelled`). |
| `devices/live.py` | `LiveManager` thread (watches `is_active` + `live_enabled` devices, pauses during maintenance mode) and `DeviceListener` threads (`listen_zk` using `EF_ATTLOG` + `parse_attlog`, `listen_simulator`, exponential backoff reconnects, `save_live_punch()`). |
| `devices/views.py` & `devices/forms.py` | Device CRUD, `device_detail`, `device_action`, `device_reboot`, `device_clear_attendance` (superuser + typed device name confirmation), `devices_maintenance` (batch reboot/clear), `sync_center` & `sync_action`, `simulate_punch`, `job_list`, `job_detail`, `job_status` (JSON polling), and `job_cancel`. |

---

## 6. Attendance App (`attendance/`)

| File | Logic |
|---|---|
| `attendance/models.py` | `Shift` (start/end times, overnight support via `is_overnight`, grace periods, full/half-day thresholds, overtime threshold, `weekly_offs`, auto-detection window, `day_boundary_offset` starting 4h before shift start), `Holiday`, `AttendanceLog` (unique on `device`, `device_user_id`, `punch_time`; sources: `device`, `manual`, `regularization`), `LeaveType`, `LeaveRequest`, and `RegularizationRequest` (approved requests create `AttendanceLog` entries). |
| `attendance/engine.py` | On-demand attendance computation: `compute_attendance(employees, start, end)` returns `{employee_id: {date: DayRecord}}`. Handles fixed shifts vs. `detect_shift_sessions()` / `match_shift()` (groups punches up to `AUTO_SESSION_AFTER_END = 4h` after shift end), `_compute_day()` (IN/OUT pairing, `in_progress`, `out_missing`, late/early/half-day/short-hours/overtime, holidays, weekly offs, approved leaves), and `summarize()`. |
| `attendance/views.py` | Staff attendance views and exports: `attendance_list`, `log_list`, `manual_punch`, `delete_manual_punch`, `daily_report`, `monthly_register` (matrix with `P/A/HD/L/H/WO`), `late_report` (exceptions), `employee_card`, `leave_list`, `leave_create`, `leave_review`, `regularization_list`, and `regularization_review`. |
| `attendance/selfservice.py` | Employee self-service portal (`/me/`): `home`, `my_attendance`, `my_leaves`, `cancel_leave`, and `my_regularizations`. |

---

## 7. Backups App (`backups/`)

| File | Logic |
|---|---|
| `backups/models.py` | `BackupDestination` (Local, S3, FTP, FTPS, SFTP, WebDAV, rclone; encrypted secrets/keys/rclone configs + remembered SFTP `host_key`), `BackupSettings` (singleton for schedule, encryption passphrase, `include_logins`), and `BackupRun` (job log, SHA-256, per-destination results). |
| `backups/engine.py` | `create_backup_file()` (SQLite online `backup()` + `PRAGMA integrity_check` + gzip, or PostgreSQL `pg_dump`), `encrypt_file()` / `decrypt_file()` (chunked Fernet with PBKDF2-HMAC-SHA256 `390_000` iterations, `BIOBK1` header), `apply_retention()`, `run_backup()`, `backup_now()`, and SQLite/Postgres restore helpers. |
| `backups/transports.py` | `transport_for(dest)` returning `LocalTransport`, `S3Transport` (`boto3`), `FTPTransport` (FTP/FTPS), `SFTPTransport` (`paramiko` with TOFU host-key pinning), `WebDAVTransport` (`requests`), or `RcloneTransport` (auto-managed config + token refresh). Only lists/deletes files matching `BACKUP_NAME_RE`. |
| `backups/logins.py` | `strip_logins_sqlite()` (removes users, sessions, and user FKs from a snapshot copy + `VACUUM`), `capture_logins()`, and `reapply_logins()` (keeps current accounts/sessions across a restore). |
| `backups/maintenance.py` & `backups/middleware.py` | File-backed maintenance flag (`MAINTENANCE` + `restore-status.json` in `BACKUP_WORK_DIR`) with stale-PID recovery, plus `MaintenanceMiddleware` to show the restore progress page on web requests. |
| `backups/restore.py` | `start()`, `_wait_for_idle()`, and `run_restore_job()` (optional pre-restore backup, download, decrypt/verify, capture logins, swap DB, `migrate`, reapply logins, queue `TYPE_PULL_ATTENDANCE` to recover punches since the backup). |
| `backups/worker.py` | `BackupManager` thread inside `run_worker` that schedules due backups and runs pending `BackupRun` jobs. |
| `backups/views.py` & `backups/management/commands/` | Web UI (`index`, `backup_now`, `run_detail`, `run_status`, `restore_confirm`, `restore_upload`, destination CRUD/test/file browser) and CLI commands `backup_now.py` and `restore_backup.py`. |

---

## 8. Desktop Apps, Deployment & Static Assets

| Path | Logic |
|---|---|
| `desktop/bioattend_desktop.py` | Unified PyInstaller launcher for Windows, Linux, and macOS: manages `config.env`, database migrations, Waitress WSGI server, in-process worker thread, CLI subcommands (`--background`, `--quit`, `--backup`, `--reset-password`, `manage ...`), and system tray / WebView2 integration. |
| `desktop/mac_desktop.py` & `desktop/linux_desktop.py` | Platform-specific desktop window, launch-at-login, and menu/launcher integration (`build_macos.sh`, `build_linux.sh`, `build_windows.ps1`, `.spec` files, `installer.nsi`, `desktop/msi/`). |
| `deploy/` | Production deployment configs: `gunicorn.conf.py`, `systemd/`, `nginx/`, `caddy/`, `docker/`, `scripts/`. Also `Dockerfile`, `docker-compose.yml`, `ecosystem.config.js` (PM2), and `run.sh` (local dev web + worker). |
| `templates/` & `static/` | Django templates organized by app (`core/`, `employees/`, `devices/`, `attendance/`, `selfservice/`, `backups/`, `registration/`, `partials/`), `static/css/app.css`, `static/js/app.js`, `static/js/live.js` (live monitor polling), and vendored Bootstrap, Bootstrap Icons, and Chart.js in `static/vendor/`. |
