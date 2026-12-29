# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

InsFlow — Django service for an online insurance broker. Handles the full lifecycle of insurance quote requests on leased assets: parse incoming Excel application, generate a request email body, collect insurer offers (manually or by parsing each insurer's Excel response), and export the resulting summary (full + simplified client version).

UI, model labels, status names, and most user-facing strings are in **Russian** (Cyrillic). Preserve existing Cyrillic verbose names and choice labels — do not anglicize them.

## Digital employees and Flow reads

Start with [Flow MCP Lite](docs/FLOW_MCP.md) for cross-application reads and new digital employees. Check the authorized client’s `tools/list` before adding an integration. Preserve unknowns and pagination, use synthetic records in tests, and verify compatibility with the separate reader when changing requests, summaries, handoff, card URLs or deployment. MCP has no write or mail operations.

## Tech stack

- PostgreSQL in prod, SQLite for local dev (toggled via `DB_ENGINE`)

## Common commands

```bash
# Local setup
cp .env.example .env

# DB + auth groups (required — auth model depends on these groups)
python manage.py migrate
python manage.py setup_user_groups
python manage.py create_default_users --create-test-user   # optional

# Required checks shared by PR and production CI (isolated SQLite database)
SECRET_KEY=ci-only-test-key PYTHON_BIN=venv/bin/python bash scripts/run_ci_checks.sh

# Maintenance commands
python manage.py auto_close_stale_summaries [--dry-run] [--days=30]
python manage.py backup_db --format pgdump --output-dir /app/backups --keep 10
```

The mandatory regression suite is defined once in `scripts/ci_test_labels.txt`; both
workflows invoke `scripts/run_ci_checks.sh`. See `docs/ci.md` before changing this gate.

## Architecture

### Apps

- `backup/` — admin-only DB backup management command (`backup_db`); the model is `managed = False` and exists purely so the action shows up in Django admin.

### Domain routing (important)

`onlineservice.middleware.DomainRoutingMiddleware` splits traffic by `Host`:

- `MAIN_DOMAINS` (e.g. `insflow.ru`, `insflow.tw1.su`) → landing page only; the app URLs return 404 with a redirect hint.
- `SUBDOMAINS` (e.g. `zs.insflow.ru`, `zs.insflow.tw1.su`) → full Django app.
- `DEVELOPMENT_DOMAINS` (`localhost`, `127.0.0.1`, `testserver`) → full app, no HTTPS redirect.

When changing URL routes, remember that root `/` is dispatched by `domain_aware_redirect` in `onlineservice/urls.py` based on the host, not statically.

### Auth model

Access is gated by two Django groups: **`Администраторы`** and **`Пользователи`** (Cyrillic, exact match). Decorators in `insurance_requests/decorators.py` (`admin_required`, `user_required`) check group membership; `insurance_requests.middleware.AuthenticationMiddleware` blocks anonymous traffic except for a public allowlist (`/login/`, `/logout/`, `/admin/login/`, `/static/`, `/healthz/`, `/landing/`). Login rate limiting is configurable via `LOGIN_*` env vars.

Documents keep their `/media/` URLs but require an active user in either app group (or an active superuser), on a staff subdomain. `onlineservice.views.protected_media` checks access and sends `X-Accel-Redirect` to Nginx's internal-only `/_protected_media/` location; Compose enables `PROTECTED_MEDIA_USE_X_ACCEL_REDIRECT`. Local development streams through the same protected view. Never add a public media alias or `static(MEDIA_URL)` route. Documents must use private/no-store caching.

### Excel ingestion

Incoming applications are parsed only by parser V2 (`insurance_requests/parsers/excel_v2/parser.py`, upload at `/requests/upload/`): it detects the form (КАСКО / спецтехника vs имущество, юрлицо vs ИП) by itself and shows an editable preview before saving. The old fixed-cell loader V1 (`core.excel_utils.ExcelReader`, `/upload-old/`) was removed on 2026-10-13 (phase D, `docs/improvement_plans/backlog.md`). Branch names are normalized via the `BRANCH_MAPPING` dict in `core/excel_utils.py` — extend that dict when new full-form branch names appear.

### One request = one insured object (V2 onwards)

**Core architectural rule for the V2 flow:** one `InsuranceRequest` row holds exactly one insured object. When an uploaded Excel from a leasing company contains N objects (in the corpus: 46/178 files have ≥2 objects, max 15), V2 creates N `InsuranceRequest` rows — one per object. Common fields (client, INN, branch, lease deal, franchise, period, manager, dates) are duplicated to every row; only the object-specific fields (brand, model, VIN, manufacturing year, condition, acquisition cost, …) differ.

Sibling rows that come from the same upload are linked by `source_batch_id` (UUID assigned per upload) and ordered via `item_no` / `item_count` (1-based). Display name uses the form **"ДФА X / объект K из N"** when `item_count > 1`; single-object requests display as before.

The lifecycle is per-request, not per-batch: each row gets its own status, its own `InsuranceSummary`, its own selected insurer, its own outgoing PDF/JSON. For sending, staff may use either the per-request PDF or the batch PDF (`export_batch_application`, decided 2026-10-01): one insurer document with the common data and a table of every object in the batch, so one letter can cover the whole batch while offers are still entered per object.

Pledged assets use the same flow and insurance types. Migration `insurance_requests/0052_pledged_property` adds `is_pledged_property` and `request_insurance_sum_from_insurers` with false defaults. Keep the underlying DFA number and response template IDs. The owner expected at inception defaults to `client_name` and can be overridden in `additional_data.pledge_owner_name` for the letter and documents. The client record stays independent. The existing `insured_party` selects the policyholder and the shared Alliance Leasing constant supplies the beneficiary. Parser V2 copies the flags and any owner override to every position. Common batch PDF/kit requires matching pledge terms. Details of other lease agreements and buyouts belong in the staff-edited letter.

The email warning compares the current terms to `additional_data.email_pledge_terms` alongside the requested risk snapshot. Only explicit generation or manual email save updates these snapshots. When replacing a saved pledge letter, show saved and proposed texts and confirm the current request revision.

Pledged summaries are excluded from the Flow Polis search and v1 handoff until Policies supports pledge roles. The exchange and current snapshot endpoints enforce the same guard, including codes issued before reclassification. Existing policy links are still read by summary ID. Offer amounts, tariffs and the uniqueness of a company/year row follow the standard workflow.

Seized assets use `is_seized_property`, mutually exclusive with pledge. A filename hint never sets the flag. The standard preset is shared by the Excel upload, preview and edit; editing applies it only on explicit request. Store the DFA number itself and add the marker for letters and export. Existing policy links are read by summary ID. New handoff and reverse linking are closed for seized summaries until both services validate the property kind. See [migration audit and recovery](docs/operations/seized_property_migration.md).

Attachment equipment keeps the property insurance type. Migration `insurance_requests/0055_attachment_equipment` defaults the independent flag to false and accepts it only on property requests. Parser V2 applies the upload choice directly to a single object. With multiple positions, the operator selects the flag per object in preview. Batch PDF requires matching insurance type, policyholder and special property terms. The current insurer template uses the existing company notes for the list of covered risks. The ordinary lessor policyholder is called out before the body of the email and displayed separately from the lessee's PDF details. Changes to either quote term use the email snapshot, leave saved text intact and flag sent requests and earlier offers for review.

Historical V1 requests (201 on prod, loaded until 2026-06-10) keep their **"1 file → 1 request"** shape: the whole object text lives in `object_description` (copied from the archived `vehicle_info` by `migrate_legacy_object_fields`), state in `condition`. We do not split them. `vehicle_info` / `asset_status` are a frozen V1 archive — never read or write them in code.

JSON Schema v1 (`docs/insurance_request_format_package/insurance_request_schema_v1.json`) reflects this model: the schema carries `insured_object` (singular) per request, not an array.

### Insurer offer ingestion and the company-name contract

- Single-file upload: `summaries/services/excel_services.py`.
- Bulk upload: `summaries/services/multiple_file_processor.py` — caps: **10 files max, 1 MB per file, 10 MB total, `.xlsx` only**.
- Every `InsuranceOffer.save()` runs `full_clean()`, which calls `summaries.constants.is_valid_company_name`. The set of valid names comes from the `InsuranceCompany` model, with `FALLBACK_INSURANCE_COMPANIES` in `summaries/constants.py` as a hard-coded backstop. **Saving an offer with a name not in that set raises `ValidationError`** — when adding a new insurer, create the `InsuranceCompany` row (or use `'другое'`) before importing offers.
- `InsuranceOffer` has `unique_together = ['summary', 'company_name', 'insurance_year']` — one offer per (summary, company, year). Multi-year offers are modelled as multiple rows with the same `company_name`.

### Summary Excel export

Only V2 workbooks are generated: `summaries/services/summary_export_v2.py` builds them without XLSX templates.
Shared validation, company data, notes and numeric rules live in `summary_data.py`; insurer response imports
remain in `excel_services.py`. Keep those shared rules when changing workbook presentation.
Legacy `generate-file/` and `generate-client-file/` URLs keep their names and require employee access,
then redirect to the full/client V2 URL. V2 enforces the ready-status rule, with the existing superuser exception.

### Workflow / status machine

```
InsuranceRequest:  uploaded → email_generated → emails_sent
InsuranceSummary:  collecting → ready → sent → completed_accepted | completed_rejected
```

A summary can only be created after the request is in `emails_sent` (see `InsuranceRequest.can_create_summary`). Email sending is **not** wired to SMTP — the "send" action only flips the status. `completed_accepted` requires `selected_company` (and `selected_franchise_variant` when the company has both variants — see `InsuranceSummary.requires_variant_choice`).

### Time zones

Server runs `Europe/Moscow`. Models persist UTC, but many methods (`*_moscow` properties, `to_dict`, `response_deadline` default) explicitly convert via `pytz`. Use the `*_moscow` accessors when rendering deadlines and creation times.

The default `response_deadline` is N working hours from upload (`core.business_time.response_deadline`, N = `RESPONSE_DEADLINE_WORK_HOURS`, default 4): Mon–Thu 10–18, Fri 10–17, pre-holiday days one hour shorter, days off from the isdayoff.ru production calendar (cached per year; unpublished year or outage → weekends + Labour Code art. 112 holidays). Tests never hit the network (`PRODUCTION_CALENDAR_URL` is empty under `manage.py test`).

### HTTPS / security

`ENABLE_HTTPS` env flag toggles the whole HTTPS stack: HSTS, secure cookies, `SECURE_SSL_REDIRECT`, `SECURE_PROXY_SSL_HEADER`, and *renames* session/CSRF cookies to `sessionid_secure` / `csrftoken_secure`. CSRF trusted origins are auto-derived from `ALLOWED_HOSTS` if not set explicitly. `HTTPSSecurityMiddleware` adds the response headers.

## Deployment

`main` is the deploy branch. Pushing to `main` triggers `.github/workflows/deploy_timeweb.yml`, which builds an image to GHCR and SSHes into the Timeweb host to redeploy. Do not push to `main` casually — it ships to production. The deploy script auto-detects SSL availability and falls back to HTTP-only by rewriting `.env` in place if Let's Encrypt fails.

For DB backups before migrations, the workflow calls `python manage.py backup_db` inside the web container (pgdump, falls back to JSON).

`backup_db` returns the exact committed filepath to `call_command`; final names are unique and files are published atomically from hidden `.part` files. Automatic `send_backup_to_vk` must send that returned path, including the current JSON fallback, never rescan the directory for a preferred older format. JSON excludes users/groups/permissions and is labeled as an emergency export. `--skip-create` is the explicit manual mode for selecting the latest nonempty existing file by mtime.

Full DB/media/config/source backups have a separate 03:15 MSK job; the 03:00 DB-only job stays unchanged. The selected `archive_format: "age-passphrase"` is native age passphrase encryption inside a plain ZIP containing only `payload.tar.age` and `README.txt`. New copies need no separate key file. The local Mac app «Открыть бэкап InsFlow» produces a verified `payload.tar` and `Проверка.txt`, without auto-extracting Linux media; ordinary archive software only unpacks the outer ZIP. On 2026-11-07 a predeployment candidate passed real VK upload/download and an isolated DB+files restore (app/source `b92c2a3`). The opener core passed on that downloaded copy on the server; Mac decryption was not part of that preflight. On 2026-11-12 the owner confirmed that the password backup works on the Mac when following the instructions; backlog item 18 is complete based on the owner's report. This does not change the date or scope of the 2026-11-07 joint restore drill. Release state comes from runtime build SHA and the configured `state_dir/last_success.json`, not the candidate report.

The server-side archive password file is owner-only `0600`, outside `.env`/Git, never an argv/env/log value; config uses `age_binary`, `password_file`, `state_dir`, `keep_local`. Keep the owner's Mac age identity for legacy X25519 ZIP/age. Local retention remains 14 verified copies across both modes; VK copies are not automatically deleted. See `docs/operations/recovery_backups.md` before changing the format or recovery procedure.

## Specs and historical context

Open work lives in one place: `docs/improvement_plans/backlog.md` (created 2026-10-13; the other plans in that folder are closed or point to it). Add new tasks and decisions there.

`.kiro/specs/<feature-name>/` contains `requirements.md` / `design.md` / `tasks.md` per initiative. When picking up a feature whose name matches one of those folders, read the spec first — it captures decisions and edge cases that aren't in the code.

## Conventions

- Don't introduce a REST API or SMTP integration — both are intentionally out of scope (see `README.md` "Важные текущие ограничения").
- File upload limit is 10 MB (`FILE_UPLOAD_MAX_MEMORY_SIZE`); raising it requires changing both Django settings and Nginx.
- Use `verbose_name` / `help_text` in Russian for new model fields to match the surrounding code.
- Logging: per-feature handlers are configured in `settings.LOGGING` (e.g. `summaries.services.multiple_file_processor`, `onlineservice.middleware`, `onlineservice.views`). Prefer logging through these named loggers over the root logger.
