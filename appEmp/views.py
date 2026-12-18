import calendar
from datetime import date, timedelta
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import (
    login_required,
    permission_required,
)
from datetime import date, datetime, timedelta
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from .forms import WageRegisterFormSet
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from django.core.exceptions import ValidationError

import random
from django.shortcuts import render, redirect
from django.contrib.auth.models import User
from django.contrib.auth import login as django_login
from django.core.mail import send_mail
from django.conf import settings
from .models import EmailOTP
from django.db import transaction
from decimal import Decimal

from .forms import (
    AttendanceExceptionForm,
    AttendanceExceptionReviewForm,
    AttendanceUpdateForm,
    EmployeeForm,
    LeaveBalanceForm,
    LeaveRequestForm,
    LeaveRequestReviewForm,
    ProfileFormAdmin,
    SalaryForm,
    StatutoryProfileForm,
    ResignationForm,
    ResignationReviewForm,
    ClearanceApprovalDecisionForm,
    TerminationForm,
    HolidayForm,
    HolidayBulkUploadForm,WorkScheduleForm,
    OptionalHolidayRequestForm,
    empDocumentForm,
     HrDocumentUploadForm,
)
from django.db.models import Count, Q
from .services import (
    create_clearance_request,
    submit_resignation,
    review_resignation,
    decide_clearance_approval,
    finalize_employee_exit,
    initiate_termination,
)

import calendar
from datetime import date

from app_organizations.utils import require_org_role
from .models import (
    Attendance,
    AttendanceException,
    LATE_CUTOFF_TIME,
    LeaveBalance,
    LeaveRequest,
    LeaveTypeMaster,
    Salary,
    EmployeeStatutoryProfile,
    WageRegisterEntry, 
    empProfile,
    ClearanceRequest,
    EmployeeExitRequest,
    ClearanceApproval,
    Holiday,
    WorkSchedule,
    OptionalHolidayRequest,
    empDocument,
    DocumentTypeMaster,
    DesignationMaster,
    ShiftMaster
)
from django.core.exceptions import PermissionDenied

from django.contrib import messages
import csv
import io
from appEmp.whatsapp_router import find_employee_by_phone
from .blind_index import BlindIndexError, aadhaar_index, phone_index
from django.db import IntegrityError

from openpyxl import load_workbook
from datetime import datetime
from .services import create_clearance_request,finalize_employee_exit
from .models import OptionalHolidayRequest
from .models import WhatsAppTicket
import json
from .whatsapp_utils import send_whatsapp_message
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse, HttpResponse
from appEmp.whatsapp_router import (
    classify_message,
    find_employee_by_phone,
    get_leave_balance_reply,
    get_attendance_reply,
    get_payroll_reply,
    category_enabled,
    NOT_ENABLED_REPLY,
)
import re
from .models import EmployeeImportFieldConfig
from .forms import EmployeeBulkImportForm
from app_projects import access as project_access
from app_projects.filters import apply_project_filter, project_filter_context
from app_projects.models import Project as ProjectModel

from django.views.decorators.cache import never_cache
from .models import Airport, BCASPass
from .forms import BCASPassForm, BCASPassStatusForm
from django.db.models import Q
import csv


def _add_compression_message(request, form):
    info = getattr(form, "compression_info", None)
    if info:
        messages.info(
            request,
            f"Image compressed from {info['original_kb']:.0f}KB to "
            f"{info['compressed_kb']:.0f}KB to meet the 200KB limit."
        )

DATE_TOKEN_RE = re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}[./-]\d{1,2}[./-]\d{1,2}")


def _parse_date_cell(raw):
    if raw in (None, ""):
        return None, None
    if isinstance(raw, datetime):
        return raw.date(), None
    if isinstance(raw, date):
        return raw, None

    text = str(raw).strip()
    match = DATE_TOKEN_RE.search(text)
    candidate = match.group(0) if match else text.splitlines()[0].strip()

    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y.%m.%d"):
        try:
            return datetime.strptime(candidate, fmt).date(), None
        except ValueError:
            continue
    return None, f"Unrecognized date: {raw!r}"


def _clean_import_value(config, raw_value):
    if isinstance(raw_value, float) and raw_value.is_integer():
        raw_value = int(raw_value)

    if config.data_type == "DATE":
        parsed, err = _parse_date_cell(raw_value)
        if err:
            if config.is_required:
                return None, err
            return None, None
        if config.is_required and parsed is None:
            return None, f"{config.display_name} is required."
        return parsed, None

    value = "" if raw_value is None else str(raw_value).strip()

    if config.is_required and not value:
        return None, f"{config.display_name} is required."

    if not value:
        return None, None

    if config.data_type in ("TEXT", "PHONE"):
        return value, None

    if config.data_type == "FULL_NAME":
        parts = value.split(" ", 1)
        return {"first_name": parts[0], "last_name": parts[1] if len(parts) > 1 else ""}, None

    if config.data_type == "EMAIL":
        cleaned = value.lower()
        if "@" not in cleaned:
            return None, f"{config.display_name} is not a valid email."
        return cleaned, None

    if config.data_type == "REGEX":
        test_value = re.sub(r"\s+", "", value.splitlines()[0])
        if config.field_key == "pan_no":
            test_value = test_value.upper()
        elif config.field_key == "aadhar_no":
            test_value = re.sub(r"\D", "", test_value)
        if config.validation_regex and not re.match(config.validation_regex, test_value):
            return None, (
                config.validation_message
                or f"{config.display_name} format is invalid ({value!r})."
            )
        return test_value, None

    if config.data_type == "DESIGNATION_FK":
        return value, None

    return value, None

AADHAAR_IN_USE_MESSAGE = (
    "This Aadhaar number is already registered, so this person can't be imported. "
    "Check the number. If it is correct, contact support."
)


GRID_MAX_ROWS = 50


def _rows_from_grid(post, configs):
    """
    Turn the on-page entry grid into the same row list the Excel parser
    produces: a header row followed by one list per entered row, so the
    existing validation / preview / confirm flow is reused unchanged.
    Each grid column posts as a repeated field named grid_<field_key>.
    """
    columns = [post.getlist(f"grid_{c.field_key}") for c in configs]
    total = max((len(col) for col in columns), default=0)
    rows = [[c.column_label for c in configs]]
    for i in range(min(total, GRID_MAX_ROWS)):
        rows.append([col[i] if i < len(col) else "" for col in columns])
    return rows, total > GRID_MAX_ROWS


def _find_header_row(rows, configs):
    required_labels = {c.column_label.strip().lower() for c in configs if c.is_required}
    for i, row in enumerate(rows[:5]):
        cells = {str(c).strip().lower() for c in row if c is not None}
        if required_labels and required_labels.issubset(cells):
            return i, [str(c).strip() if c is not None else "" for c in row]
    return None, None


def user_has_permission(user, permission_codename):
    return (
        user.is_superuser
        or user.has_perm(f"appEmp.{permission_codename}")
    )


def user_has_hr_access(user):
    return user_has_permission(user, "view_hr_dashboard")


def can_review_leave(user):
    return user_has_permission(user, "review_leave")


def can_review_attendance_exception(user):
    return user_has_permission(user, "review_attendance_exception")


@login_required
@permission_required("appEmp.manage_employees", raise_exception=True)
@require_org_role(["owner", "admin"])
def employee_bulk_import_view(request):
    configs = list(
        EmployeeImportFieldConfig.objects.filter(organization=request.current_org, is_active=True).order_by("order")
    )

    preview_rows = []
    has_errors = False
    show_project_column = False
    org = request.current_org
    offer_projects = project_access.can_manage_projects(request.user, org)
    project_by_code = {}
    if offer_projects:
        project_by_code = {
            project.code.upper(): project
            for project in ProjectModel.objects.filter(organization=org)
        }
    ready_count = 0
    skip_count = 0
    warning_count = 0

    # ---------------- CONFIRM ----------------
    if request.method == "POST" and request.POST.get("action") == "confirm_import":
        import_rows = request.session.get("employee_import_rows", [])
        if not import_rows:
            messages.error(request, "No validated employees are available for import.")
            return redirect("employeeBulkImport")

        from app_organizations.entitlements import seats_left

        left = seats_left(request.current_org)
        if left is not None:
            new_rows = sum(
                1 for r in import_rows
                if r["user_fields"].get("email")
                and not User.objects.filter(
                    email__iexact=r["user_fields"]["email"]
                ).exists()
            )
            if new_rows > left:
                messages.error(
                    request,
                    f"Your plan allows {left} more employee(s); this file would add {new_rows}. "
                    "Nothing was imported.",
                )
                return redirect("employeeBulkImport")

        created_count, skipped_count, project_skipped_count = 0, 0, 0

        project_ids = {r.get("project_id") for r in import_rows if r.get("project_id")}
        valid_project_ids = set()
        if project_ids:
            valid_project_ids = set(
                ProjectModel.objects
                .filter(organization=request.current_org, pk__in=project_ids)
                .exclude(status=ProjectModel.STATUS_ARCHIVED)
                .values_list("pk", flat=True)
            )

        with transaction.atomic():
            for row in import_rows:
                project_id = row.get("project_id")
                if project_id and project_id not in valid_project_ids:
                    project_skipped_count += 1
                    continue

                email = row["user_fields"].get("email")

                if not email or User.objects.filter(email__iexact=email).exists():
                    skipped_count += 1
                    continue

                aadhaar = row["profile_fields"].get("aadhar_no")
                if aadhaar and _aadhaar_unusable(aadhaar):
                    skipped_count += 1
                    continue

                try:
                    with transaction.atomic():
                        user = User(
                            username=email,
                            email=email,
                            first_name=row["user_fields"].get("first_name", ""),
                            last_name=row["user_fields"].get("last_name", ""),
                        )
                        user.set_unusable_password()
                        user._organization = request.current_org
                        user.save()  # signal auto-creates empProfile

                        profile = empProfile.objects.get(user=user)

                        for key, value in row["profile_fields"].items():
                            if key == "designation" and value:
                                designation, _ = DesignationMaster.objects.get_or_create(
                                    name=value,
                                    organization=request.current_org,
                                )
                                profile.designation = designation
                            elif key in ("date_hired", "avsec_training_date", "police_verification_date"):
                                setattr(profile, key, datetime.strptime(value, "%Y-%m-%d").date() if value else None)
                            else:
                                setattr(profile, key, value or None)

                        if project_id:
                            profile.project_id = project_id

                        profile.save()
                except (IntegrityError, ValidationError):
                    skipped_count += 1
                    continue
                created_count += 1

        request.session.pop("employee_import_rows", None)
        messages.success(
            request,
            f"{created_count} employee(s) imported successfully. {skipped_count} duplicate(s) skipped."
        )
        if project_skipped_count:
            messages.warning(
                request,
                f"{project_skipped_count} row(s) skipped because their project is no longer available."
            )
        return redirect("employeeList")

    # ---------------- PREVIEW ----------------
    if request.method == "POST":
        grid_mode = request.POST.get("input_mode") == "grid"
        form = EmployeeBulkImportForm(
            request.POST, request.FILES, organization=org, offer_projects=offer_projects,
            grid_mode=grid_mode,
        )

        if form.is_valid():
            default_project = form.cleaned_data.get("default_project")
            try:
                if grid_mode:
                    rows, truncated = _rows_from_grid(request.POST, configs)
                    if truncated:
                        messages.warning(
                            request,
                            f"Only the first {GRID_MAX_ROWS} rows were read. Import the rest in a second batch.",
                        )
                else:
                    uploaded_file = form.cleaned_data["file"]
                    workbook = load_workbook(uploaded_file, data_only=True)
                    worksheet = workbook.active
                    rows = [list(r) for r in worksheet.iter_rows(values_only=True)]

                header_idx, headers = _find_header_row(rows, configs)

                if header_idx is None:
                    required_labels = ", ".join(c.column_label for c in configs if c.is_required)
                    messages.error(
                        request,
                        f"Could not find the expected header row. Required columns: {required_labels}."
                    )
                else:
                    col_index = {h.strip().lower(): i for i, h in enumerate(headers) if h}
                    project_col = col_index.get("project code")
                    show_project_column = bool(
                        offer_projects and (project_col is not None or default_project is not None)
                    )
                    seen_emails = set()
                    seen_aadhaar = set()

                    for row_number, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
                        if not any(c is not None and str(c).strip() for c in row):
                            continue

                        row_blocking_errors, row_soft_errors, row_warnings = [], [], []
                        user_fields, profile_fields, display_values = {}, {}, {}

                        for config in configs:
                            idx = col_index.get(config.column_label.strip().lower())
                            raw_value = row[idx] if idx is not None and idx < len(row) else None

                            value, error = _clean_import_value(config, raw_value)

                            if error or isinstance(value, dict):
                                display_values[config.display_name] = raw_value
                            else:
                                display_values[config.display_name] = value

                            if error:
                                if config.is_required:
                                    row_blocking_errors.append(error)
                                else:
                                    row_soft_errors.append(f"{error} -- skipped, row still imported.")
                                continue
                            if value is None:
                                continue

                            if config.data_type == "FULL_NAME":
                                user_fields.update(value)
                            elif config.target_model == "USER":
                                user_fields[config.field_key] = value
                            elif config.data_type == "DATE":
                                profile_fields[config.field_key] = value.isoformat()
                            else:
                                profile_fields[config.field_key] = value

                        project_id = None
                        project_display = ""
                        raw_code = row[project_col] if project_col is not None and project_col < len(row) else None
                        if isinstance(raw_code, float) and raw_code.is_integer():
                            raw_code = int(raw_code)
                        code = "" if raw_code is None else str(raw_code).strip().upper()

                        if code and not offer_projects:
                            row_warnings.append("Project Code ignored -- you cannot assign projects.")
                        elif code:
                            matched = project_by_code.get(code)
                            project_display = code
                            if matched is None:
                                row_blocking_errors.append(f"Unknown project code '{code}'.")
                            elif matched.status == ProjectModel.STATUS_ARCHIVED:
                                row_blocking_errors.append(f"Project '{code}' is archived.")
                            else:
                                project_id = matched.pk
                                project_display = matched.code
                        elif default_project is not None:
                            project_id = default_project.pk
                            project_display = default_project.code

                        email = user_fields.get("email", "")
                        is_duplicate = False

                        if email and not row_blocking_errors:
                            if email in seen_emails:
                                is_duplicate = True
                                row_warnings.append("Duplicate email inside uploaded file -- will be skipped.")
                            elif User.objects.filter(email__iexact=email).exists():
                                is_duplicate = True
                                row_warnings.append("An account with this email already exists -- will be skipped.")
                            else:
                                seen_emails.add(email)

                        aadhaar = profile_fields.get("aadhar_no")
                        if aadhaar and not row_blocking_errors and not is_duplicate:
                            # Deliberately not org-scoped: the number is globally unique,
                            # and the message must not reveal where it is registered.
                            try:
                                aadhaar_fp = aadhaar_index(aadhaar)
                            except BlindIndexError:
                                aadhaar_fp = None
                                row_blocking_errors.append("Aadhaar number is not a valid 12-digit number.")
                            if aadhaar_fp and (aadhaar_fp in seen_aadhaar or empProfile.objects.filter(aadhar_bidx=aadhaar_fp).exists()):
                                is_duplicate = True
                                row_warnings.append(AADHAAR_IN_USE_MESSAGE)
                            else:
                                seen_aadhaar.add(aadhaar_fp)

                        if row_blocking_errors:
                            status = "ERROR"
                            has_errors = True
                        elif is_duplicate:
                            status = "SKIP"
                            skip_count += 1
                        elif row_soft_errors:
                            status = "WARNING"
                            ready_count += 1
                            warning_count += 1
                        else:
                            status = "READY"
                            ready_count += 1

                        preview_rows.append({
                            "row_number": row_number,
                            "display_values": display_values,
                            "errors": row_blocking_errors,
                            "warnings": row_warnings + row_soft_errors,
                            "status": status,
                            "_user_fields": user_fields,
                            "_profile_fields": profile_fields,
                            "_project_id": project_id,
                            "project_display": project_display,
                        })

                    if not preview_rows:
                        messages.error(request, "No rows were entered. Fill at least one employee row.")

                    request.session["employee_import_rows"] = [
                        {
                            "user_fields": r["_user_fields"],
                            "profile_fields": r["_profile_fields"],
                            "project_id": r["_project_id"],
                        }
                        for r in preview_rows if r["status"] in ("READY", "WARNING")
                    ]

            except Exception as exc:
                request.session.pop("employee_import_rows", None)
                messages.error(request, f"Could not read the uploaded file: {exc}")
    else:
        form = EmployeeBulkImportForm(organization=org, offer_projects=offer_projects)

    return render(request, "appEmp/employee_bulk_import.html", {
        "form": form, "preview_rows": preview_rows, "configs": configs,
        "show_project_column": show_project_column,
        "has_errors": has_errors, "ready_count": ready_count,
        "skip_count": skip_count, "warning_count": warning_count,
    })

def _aadhaar_unusable(value):
    """
    Bulk-import check: True when the number is malformed or already
    registered. Compared by fingerprint across all organizations, because
    an Aadhaar number is globally unique.
    """
    try:
        fingerprint = aadhaar_index(value)
    except BlindIndexError:
        return True
    return bool(fingerprint) and empProfile.objects.filter(aadhar_bidx=fingerprint).exists()


def _filtered_emp_queryset(request):
    """
    Shared search/filter logic for the employee list — used by both
    the on-screen list view and the PDF export, so they always stay
    in sync.
    """
    search_query = request.GET.get("q", "").strip()
    designation_id = request.GET.get("designation", "").strip()
    shift_id = request.GET.get("shift", "").strip()
    status = request.GET.get("status", "").strip()  # "active" | "inactive" | ""

    objects = empProfile.objects.filter(organization=request.current_org)

    if search_query:
        match = (
            Q(user__first_name__icontains=search_query)
            | Q(user__last_name__icontains=search_query)
        )
        phone_fp = phone_index(search_query)
        if phone_fp:
            match |= Q(phone_bidx=phone_fp)
        objects = objects.filter(match)

    if designation_id:
        objects = objects.filter(designation_id=designation_id)

    if shift_id:
        objects = objects.filter(shift_id=shift_id)

    if status == "active":
        objects = objects.filter(is_active=True)
    elif status == "inactive":
        objects = objects.filter(is_active=False)

    project_ctx = project_filter_context(request)
    objects = apply_project_filter(objects, project_ctx["project_filter_selected"])

    filters = {
        "search_query": search_query,
        "designation_id": designation_id,
        "shift_id": shift_id,
        "status": status,
        "project_ctx": project_ctx,
    }
    return objects, filters

@login_required
def empList_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to view employees.")
        return redirect("dashboard")

    objects, filters = _filtered_emp_queryset(request)

    objects = objects.values(
        "id",
        "user__first_name",
        "user__last_name",
        "phone_number",
        "uuid",
    )

    designations = DesignationMaster.objects.filter(
        organization=request.current_org, is_active=True
    ).order_by("name")
    shifts = ShiftMaster.objects.filter(
        organization=request.current_org
    ).order_by("name")

    return render(
        request,
        "appEmp/empList.html",
        {
            "objects": objects,
            "search_query": filters["search_query"],
            "designations": designations,
            "shifts": shifts,
            "selected_designation": filters["designation_id"],
            "selected_shift": filters["shift_id"],
            "selected_status": filters["status"],
            **filters["project_ctx"],
        },
    )


@login_required
def empList_pdf_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to view employees.")
        return redirect("dashboard")

    objects, _ = _filtered_emp_queryset(request)
    objects = objects.select_related("designation", "shift").order_by(
        "user__first_name", "user__last_name"
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        topMargin=15 * mm, bottomMargin=15 * mm,
        leftMargin=12 * mm, rightMargin=12 * mm,
    )
    styles = getSampleStyleSheet()
    elements = []

    NAVY = colors.HexColor('#0F172A')
    GRID = colors.HexColor('#CBD5E1')

    title_style = ParagraphStyle('ListTitle', parent=styles['Heading1'], textColor=NAVY, spaceAfter=2)
    elements.append(Paragraph("Employee List", title_style))
    elements.append(
        Paragraph(
            f"Generated on {timezone.now().strftime('%d %b %Y, %I:%M %p')} "
            f"&mdash; {objects.count()} record(s)",
            styles['Normal'],
        )
    )
    elements.append(Spacer(1, 6 * mm))

    data = [['ID', 'Name', 'Phone Number', 'Designation', 'Status']]
    for profile in objects:
        name = profile.user.get_full_name() or profile.user.username
        data.append([
            str(profile.id),
            name,
            profile.phone_number or '—',
            profile.designation.name if profile.designation else '—',
            'Active' if profile.is_active else 'Inactive',
        ])

    table = Table(data, colWidths=[15 * mm, 55 * mm, 35 * mm, 50 * mm, 25 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), NAVY),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('GRID', (0, 0), (-1, -1), 0.5, GRID),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
    ]))
    elements.append(table)

    doc.build(elements)
    buffer.seek(0)

    response = HttpResponse(buffer, content_type='application/pdf')
    filename = f"employee_list_{timezone.now().strftime('%Y%m%d_%H%M')}.pdf"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
# Fields to exclude from "verification" stats even though they're
# is_-prefixed booleans on empProfile (employment status flags,
# not verification checks).
VERIFICATION_FIELD_EXCLUDE = {"is_active", "is_default_manager"}


def _get_verification_fields():
    """
    Dynamically discovers verification-status boolean fields on
    empProfile, so adding a new field like `is_pan_verified` to the
    model automatically shows up here — no code change needed.
    """
    fields = []
    for field in empProfile._meta.get_fields():
        if getattr(field, "get_internal_type", None) is None:
            continue
        if field.get_internal_type() != "BooleanField":
            continue
        if not field.name.startswith("is_"):
            continue
        if field.name in VERIFICATION_FIELD_EXCLUDE:
            continue

        label = field.name[3:].replace("_", " ").title()
        fields.append((field.name, label))

    return fields


@login_required
def verificationStats_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to view this page.")
        return redirect("dashboard")

    verification_fields = _get_verification_fields()

    profiles = empProfile.objects.filter(
        organization=request.current_org,
        is_active=True,
    ).select_related("user")
    total = profiles.count()

    stat_cards = []
    for field_name, label in verification_fields:
        verified_count = profiles.filter(**{field_name: True}).count()
        percent = round((verified_count / total) * 100) if total else 0
        stat_cards.append({
            "label": label,
            "verified_count": verified_count,
            "total": total,
            "percent": percent,
        })

    filter_status = request.GET.get("status", "all")  # all | incomplete | complete

    rows = []
    for profile in profiles.order_by("user__first_name", "user__last_name"):
        flags = {field_name: getattr(profile, field_name) for field_name, _ in verification_fields}
        is_fully_verified = all(flags.values())

        if filter_status == "incomplete" and is_fully_verified:
            continue
        if filter_status == "complete" and not is_fully_verified:
            continue

        rows.append({
            "profile": profile,
            "flags": flags,
            "is_fully_verified": is_fully_verified,
        })

    fully_verified_count = sum(
        1 for p in profiles
        if all(getattr(p, f) for f, _ in verification_fields)
    )

    return render(
        request,
        "appEmp/verificationStats.html",
        {
            "stat_cards": stat_cards,
            "rows": rows,
            "total": total,
            "fully_verified_count": fully_verified_count,
            "filter_status": filter_status,
            "verification_fields": verification_fields,
        },
    )

@login_required
def verification_quick_update_view(request, uuid):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to update verification status.")
        return redirect("dashboard")

    if request.method != "POST":
        raise PermissionDenied("Verification updates must be submitted securely.")

    profile = get_object_or_404(
        empProfile,
        uuid=uuid,
        organization=request.current_org,
    )
    verification_fields = _get_verification_fields()

    changed_fields = []
    for field_name, _ in verification_fields:
        new_value = field_name in request.POST
        if getattr(profile, field_name) != new_value:
            setattr(profile, field_name, new_value)
            changed_fields.append(field_name)

    if changed_fields:
        profile.save(update_fields=changed_fields + ["updated_at"])
        messages.success(
            request,
            f"Verification status updated for {profile.user.get_full_name() or profile.user.username}."
        )
    else:
        messages.info(request, "No changes were made.")

    next_url = request.POST.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)

    return redirect("verificationStats")

@login_required
def profileDetail_view(request, uuid):
    logged_in_profile = get_object_or_404(
        empProfile,
        user=request.user
    )

    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
            "designation",
            "shift",
        ),
        uuid=uuid,
        organization=request.current_org,
    )

    is_admin = user_has_permission(request.user, "manage_employees")
    is_direct_manager = employee.manager_id == logged_in_profile.id

    if not is_admin and not is_direct_manager:
        messages.error(
            request,
            "You don't have permission to edit this employee profile."
        )
        return redirect("dashboard")

    if request.method == "POST":
        form = ProfileFormAdmin(
            request.POST,
            instance=employee,
            request_user=request.user,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Profile updated successfully."
            )

            return redirect(
                "editProfile",
                uuid=employee.uuid
            )
    else:
        form = ProfileFormAdmin(
            instance=employee,
            request_user=request.user,
        )

    from app_organizations.entitlements import modules_for_request
    mods = modules_for_request(request)
    target_salary = None
    if "payroll" in mods:
        target_salary = employee.salary_records.filter(
            is_active=True
        ).first()

    return render(
        request,
        "appEmp/profile.html",
        {
            "employee": employee,
            "profile": employee,
            "form": form,
            "salary": target_salary,
            "payroll_estimate": _profile_payroll_estimate(employee, target_salary),
            "can_edit_salary": user_has_permission(request.user, "manage_salary"),
            "can_edit_profile": True,
            "salary_form": (
                SalaryForm(instance=target_salary)
                if "payroll" in mods else None
            ),
            "statutory_form": (
                _statutory_form_for(employee)
                if "payroll" in mods else None
            ),
            "target_uuid": employee.uuid,
            "current_year": timezone.now().year,
            "current_month": timezone.now().month,
            "document_form": (
                empDocumentForm(org=request.current_org)
                if "documents" in mods else None
            ),
            "documents": (
                employee.documents.all()
                if "documents" in mods else None
            ),
        },
    )


@login_required
def empProfile_view(request):
    from app_organizations.models import OrganizationMember

    membership = (
        OrganizationMember.objects
        .filter(user=request.user)
        .select_related("organization")
        .order_by("id")
        .first()
    )
    if membership is None:
        messages.error(request, "Your account is not part of any organization.")
        return redirect("dashboard")

    profile, created = empProfile.objects.get_or_create(
        user=request.user,
        defaults={"organization": membership.organization},
    )
    if request.method == "POST":
        form = EmployeeForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated successfully.")
            return redirect("myProfile")
    else:
        form = EmployeeForm(instance=profile)

    from app_organizations.entitlements import modules_for_request
    self_salary = (
        profile.salary_records.filter(is_active=True).first()
        if "payroll" in modules_for_request(request) else None
    )

    return render(
        request,
        "appEmp/profile.html",
        {
            "form": form,
            "profile": profile,
            "created": created,
            "salary": self_salary,
            "payroll_estimate": _profile_payroll_estimate(profile, self_salary),
            "can_edit_salary": False,
            "target_uuid": profile.uuid,
            "current_year": timezone.now().year,
            "current_month": timezone.now().month,
        },
    )

@never_cache
@login_required
def dashboard_view(request):
    profile = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
            "shift",
            "work_schedule",
            "designation",
        ),
        user=request.user,
    )

    today = timezone.localdate()
    now = timezone.localtime()

    is_admin_view = user_has_hr_access(
        request.user
    )

    # =========================================================
    # EXIT / CLEARANCE — COMMON COUNTS
    # =========================================================

    active_resignation_count = (
        EmployeeExitRequest.objects.filter(
            employee=profile,
            exit_type="RESIGNATION",
            status__in=[
                "SUBMITTED",
                "CLEARANCE_IN_PROGRESS",
                "READY_FOR_FINALIZATION",
            ],
        ).count()
    )

    pending_manager_noc_count = (
        ClearanceApproval.objects.filter(
            approval_type="MANAGER_NOC",
            assigned_to=request.user,
            status="PENDING",
            clearance_request__status="PENDING",
        ).count()
    )

    pending_finance_noc_count = 0

    if (
        request.user.is_superuser
        or request.user.has_perm(
            "appEmp.review_finance_noc"
        )
    ):
        pending_finance_noc_count = (
            ClearanceApproval.objects.filter(
                clearance_request__employee__organization=request.current_org,
                approval_type="FINANCE_NOC",
                status="PENDING",
                clearance_request__status="PENDING",
            ).count()
        )

    pending_resignations_count = 0
    ready_for_finalization_count = 0
    rejected_exit_requests_count = 0
    total_exit_requests_count = 0

    if (
        request.user.is_superuser
        or request.user.has_perm(
            "appEmp.view_all_clearance_requests"
        )
    ):
        pending_resignations_count = (
            EmployeeExitRequest.objects.filter(
                employee__organization=request.current_org,
                exit_type="RESIGNATION",
                status="SUBMITTED",
            ).count()
        )

        rejected_exit_requests_count = (
            EmployeeExitRequest.objects.filter(
                employee__organization=request.current_org,
                status__in=[
                    "HR_REJECTED",
                    "CLEARANCE_REJECTED",
                ],
            ).count()
        )

        total_exit_requests_count = (
            EmployeeExitRequest.objects.filter(
                employee__organization=request.current_org,
            ).count()
        )

    if (
        request.user.is_superuser
        or request.user.has_perm(
            "appEmp.finalize_employee_exit"
        )
    ):
        ready_for_finalization_count = (
            EmployeeExitRequest.objects.filter(
                employee__organization=request.current_org,
                status="READY_FOR_FINALIZATION",
            ).count()
        )

    exiting_employees_count = (
        EmployeeExitRequest.objects.filter(
            employee__organization=request.current_org,
            status__in=[
                "SUBMITTED",
                "CLEARANCE_IN_PROGRESS",
                "READY_FOR_FINALIZATION",
            ]
        )
        .values(
            "employee_id"
        )
        .distinct()
        .count()
    )

    exit_clearance_context = {
        "active_resignation_count":
            active_resignation_count,

        "pending_manager_noc_count":
            pending_manager_noc_count,

        "pending_finance_noc_count":
            pending_finance_noc_count,

        "pending_resignations_count":
            pending_resignations_count,

        "ready_for_finalization_count":
            ready_for_finalization_count,

        "rejected_exit_requests_count":
            rejected_exit_requests_count,

        "total_exit_requests_count":
            total_exit_requests_count,

        "exiting_employees_count":
            exiting_employees_count,
    }

    # =========================================================
    # HR / ADMIN DASHBOARD
    # =========================================================

    if is_admin_view:

        # -----------------------------------------------------
        # WORKFORCE
        # -----------------------------------------------------

        org_profiles = empProfile.objects.filter(
            organization=request.current_org
        )

        total_employees = org_profiles.count()

        active_employees = org_profiles.filter(
            is_active=True
        ).count()

        recent_employees = (
            org_profiles
            .filter(
                is_active=True
            )
            .select_related(
                "user",
                "designation",
            )
            .order_by(
                "-user__date_joined"
            )[:5]
        )

        # -----------------------------------------------------
        # VERIFICATION
        # -----------------------------------------------------

        verification_stats = {
            "email": org_profiles.filter(
                is_email_verified=True
            ).count(),

            "phone": org_profiles.filter(
                is_phone_verified=True
            ).count(),

            "address": org_profiles.filter(
                is_address_verified=True
            ).count(),

            "aadhar": org_profiles.filter(
                is_aadhar_verified=True
            ).count(),

            "background_check": org_profiles.filter(
                is_background_check_completed=True
            ).count(),
        }

        # -----------------------------------------------------
        # TODAY ATTENDANCE
        # -----------------------------------------------------

        today_attendance = (
            Attendance.objects
            .filter(
                employee__organization=request.current_org,
                date=today
            )
            .select_related(
                "employee__user"
            )
        )

        present_today = (
            today_attendance.filter(
                status__in=[
                    "PRESENT",
                    "LATE",
                    "HALF_DAY",
                ]
            ).count()
        )

        absent_today = (
            today_attendance.filter(
                status="ABSENT"
            ).count()
        )
        # -----------------------------------------------------
        # ATTENDANCE RECORD TABLE PERIOD
        # -----------------------------------------------------

        attendance_period = request.GET.get(
            "attendance_period",
            "today",
        )

        allowed_attendance_periods = {
            "today",
            "7",
            "30",
        }

        if attendance_period not in allowed_attendance_periods:
            attendance_period = "today"


        if attendance_period == "7":

            attendance_start_date = (
                today - timedelta(days=6)
            )

            attendance_period_label = (
                "Last 7 Days"
            )

        elif attendance_period == "30":

            attendance_start_date = (
                today - timedelta(days=29)
            )

            attendance_period_label = (
                "Last 30 Days"
            )

        else:

            attendance_start_date = today

            attendance_period_label = (
                "Today"
            )


        attendance_records = (
            Attendance.objects
            .filter(
                employee__organization=request.current_org,
                date__gte=attendance_start_date,
                date__lte=today,
            )
            .select_related(
                "employee__user"
            )
            .order_by(
                "-date",
                "employee__user__first_name",
            )
        )

        # Approved LeaveRequest is the real leave source.
        approved_leave_today = (
            LeaveRequest.objects
            .filter(
                employee__organization=request.current_org,
                status="APPROVED",
                start_date__lte=today,
                end_date__gte=today,
            )
            .select_related(
                "employee__user",
                "leave_type",
            )
        )

        leave_employee_ids = set(
            approved_leave_today.values_list(
                "employee_id",
                flat=True,
            )
        )

        attendance_employee_ids = set(
            today_attendance.values_list(
                "employee_id",
                flat=True,
            )
        )

        employees_on_leave_today = (
            len(
                leave_employee_ids
            )
        )

        accounted_employee_ids = (
            attendance_employee_ids
            | leave_employee_ids
        )

        not_marked_today = max(
            active_employees
            - len(accounted_employee_ids),
            0,
        )

        attendance_denominator = max(
            active_employees
            - employees_on_leave_today,
            1,
        )

        attendance_percentage = min(
            round(
                (
                    present_today
                    / attendance_denominator
                )
                * 100
            ),
            100,
        )

        attendance_summary = {
            "present": present_today,
            "absent": absent_today,
            "leave": employees_on_leave_today,
            "not_marked": not_marked_today,
        }

        # -----------------------------------------------------
        # 7-DAY ATTENDANCE TREND
        # -----------------------------------------------------

        trend_start = (
            today
            - timedelta(days=6)
        )

        trend_query = (
            Attendance.objects
            .filter(
                employee__organization=request.current_org,
                date__gte=trend_start,
                date__lte=today,
            )
            .values(
                "date"
            )
            .annotate(
                present_count=Count(
                    "id",
                    filter=Q(
                        status__in=[
                            "PRESENT",
                            "LATE",
                            "HALF_DAY",
                        ]
                    ),
                ),

                absent_count=Count(
                    "id",
                    filter=Q(
                        status="ABSENT"
                    ),
                ),
            )
            .order_by(
                "date"
            )
        )

        trend_map = {
            item["date"]: item
            for item in trend_query
        }

        attendance_trend = []

        for offset in range(7):

            trend_date = (
                trend_start
                + timedelta(
                    days=offset
                )
            )

            values = trend_map.get(
                trend_date,
                {
                    "present_count": 0,
                    "absent_count": 0,
                },
            )

            present_count = (
                values["present_count"]
            )

            absent_count = (
                values["absent_count"]
            )

            if active_employees:
                present_percent = round(
                    (
                        present_count
                        / active_employees
                    )
                    * 100
                )
            else:
                present_percent = 0

            attendance_trend.append({
                "date": trend_date,

                "label": (
                    trend_date.strftime(
                        "%a"
                    )
                ),

                "present": present_count,

                "absent": absent_count,

                "present_percent":
                    present_percent,
            })

        # -----------------------------------------------------
        # PENDING HR ACTIONS
        # -----------------------------------------------------

        pending_leave_requests_count = (
            LeaveRequest.objects.filter(
                employee__organization=request.current_org,
                status="PENDING"
            ).count()
        )

        pending_attendance_exceptions_count = (
            AttendanceException.objects.filter(
                attendance__employee__organization=request.current_org,
                status="PENDING"
            ).count()
        )

        pending_optional_holiday_requests_count = (
            OptionalHolidayRequest.objects.filter(
                employee__organization=request.current_org,
                status="PENDING"
            ).count()
        )
        # Document Review — pending verification
        pending_document_reviews_count = (
            empDocument.objects.filter(
                employee__organization=request.current_org,
                is_verified=False,
                is_rejected=False
            ).count()
        )

        current_year = (
            today.year
        )

        employees_without_leave_balance = (
            org_profiles
            .filter(
                is_active=True
            )
            .exclude(
                leave_balances__year=current_year
            )
            .distinct()
            .count()
        )

        from app_organizations.entitlements import modules_for_request
        mods = modules_for_request(request)

        pending_hr_actions_count = 0
        if "leave" in mods:
            pending_hr_actions_count += pending_leave_requests_count
        if "holidays" in mods:
            pending_hr_actions_count += pending_optional_holiday_requests_count
        if "attendance" in mods:
            pending_hr_actions_count += pending_attendance_exceptions_count
        if "documents" in mods:
            pending_hr_actions_count += pending_document_reviews_count
        if "exit_clearance" in mods:
            pending_hr_actions_count += (
                pending_resignations_count
                + pending_manager_noc_count
                + pending_finance_noc_count
                + ready_for_finalization_count
            )

        show_pending_panel = any(
            m in mods
            for m in ("leave", "holidays", "attendance", "documents", "exit_clearance")
        )
        show_admin_left_col = "projects" in mods or "holidays" in mods

        # -----------------------------------------------------
        # LEAVE OVERVIEW
        # -----------------------------------------------------

        upcoming_approved_leaves = (
            LeaveRequest.objects
            .filter(
                employee__organization=request.current_org,
                status="APPROVED",
                end_date__gte=today,
            )
            .select_related(
                "employee__user",
                "leave_type",
            )
            .order_by(
                "start_date"
            )[:5]
        )

        employees_on_leave_today_list = (
            approved_leave_today
            .order_by(
                "employee__user__first_name",
                "employee__user__last_name",
            )[:5]
        )

        # -----------------------------------------------------
        # UPCOMING HOLIDAYS
        # -----------------------------------------------------

        upcoming_holidays = (
            Holiday.objects
            .filter(
                organization=request.current_org,
                is_active=True,
                date__gte=today,
            )
            .order_by(
                "date"
            )[:5]
        )

        # -----------------------------------------------------
        # CONTEXT
        # -----------------------------------------------------

        context = {
            "is_admin_view": True,

            "show_pending_panel": show_pending_panel,
            "show_admin_left_col": show_admin_left_col,

            "total_employees":
                total_employees,

            "active_employees":
                active_employees,

            "recent_employees":
                recent_employees,

            "verification_stats":
                verification_stats,

            "pending_document_reviews_count":
                pending_document_reviews_count,

            "attendance_summary":
                attendance_summary,

            "attendance_percentage":
                attendance_percentage,

            "attendance_trend":
                attendance_trend,

            "today_attendance":
                today_attendance,

            "employees_on_leave_today":
                employees_on_leave_today,

            "employees_on_leave_today_list":
                employees_on_leave_today_list,

            "upcoming_approved_leaves":
                upcoming_approved_leaves,

            "pending_leave_requests_count":
                pending_leave_requests_count,

            "pending_attendance_exceptions_count":
                pending_attendance_exceptions_count,

            "pending_optional_holiday_requests_count":
                pending_optional_holiday_requests_count,

            "employees_without_leave_balance":
                employees_without_leave_balance,

            "pending_hr_actions_count":
                pending_hr_actions_count,

            "upcoming_holidays":
                upcoming_holidays,

            "attendance_records": (
                attendance_records
            ),

            "attendance_period": (
                attendance_period
            ),

            "attendance_period_label": (
                attendance_period_label
            ),
        }

    # =========================================================
    # EMPLOYEE DASHBOARD
    # =========================================================

    else:

        # Night-shift aware attendance date.
        attendance_date = (
            _get_attendance_date(
                profile,
                now,
            )
        )

        day_context = (
            _get_employee_day_context(
                profile,
                attendance_date,
            )
        )

        my_attendance_today = (
            Attendance.objects
            .filter(
                employee=profile,
                date=attendance_date,
            )
            .first()
        )

        recent_attendance = (
            Attendance.objects
            .filter(
                employee=profile
            )
            .order_by(
                "-date"
            )[:7]
        )

        my_pending_leave_requests = (
            LeaveRequest.objects
            .filter(
                employee=profile,
                status="PENDING",
            )
            .count()
        )

        my_upcoming_leaves = (
            LeaveRequest.objects
            .filter(
                employee=profile,
                status="APPROVED",
                end_date__gte=today,
            )
            .select_related(
                "leave_type"
            )
            .order_by(
                "start_date"
            )[:3]
        )

        my_upcoming_optional_holidays = (
            OptionalHolidayRequest.objects
            .filter(
                employee=profile,
                status="APPROVED",
                holiday__is_active=True,
                holiday__date__gte=today,
            )
            .select_related(
                "holiday"
            )
            .order_by(
                "holiday__date"
            )[:3]
        )

        upcoming_holidays = (
            Holiday.objects
            .filter(
                organization=request.current_org,
                is_active=True,
                holiday_type="MANDATORY",
                date__gte=today,
            )
            .order_by(
                "date"
            )[:3]
        )

        from app_organizations.entitlements import modules_for_request
        mods = modules_for_request(request)
        show_employee_overview = any(
            m in mods
            for m in ("leave", "exit_clearance", "attendance", "holidays", "documents")
        )

        context = {
            "is_admin_view": False,

            "show_employee_overview": show_employee_overview,

            "profile": profile,

            "attendance_date":
                attendance_date,

            "my_attendance_today":
                my_attendance_today,

            "recent_attendance":
                recent_attendance,

            "day_context":
                day_context,

            "my_pending_leave_requests":
                my_pending_leave_requests,

            "my_upcoming_leaves":
                my_upcoming_leaves,

            "my_upcoming_optional_holidays":
                my_upcoming_optional_holidays,

            "upcoming_holidays":
                upcoming_holidays,
        }

    # =========================================================
    # COMMON EXIT / CLEARANCE CONTEXT
    # =========================================================

    context.update(
        exit_clearance_context
    )

    from app_organizations.entitlements import modules_for_request
    if is_admin_view and "payroll" in modules_for_request(request):
        from appEmp.payroll_views import _can_manage_payroll
        if _can_manage_payroll(request.user):
            from appEmp.dashboard_stats import payroll_overview
            context["payroll_overview"] = payroll_overview(request.current_org, today)
    if is_admin_view and "projects" in modules_for_request(request):
        from appEmp.dashboard_stats import project_overview
        context['admin_projects'] = project_overview(
            request.current_org, today
        )

    if (
        is_admin_view
        and "bcas" in modules_for_request(request)
        and user_has_permission(request.user, "manage_employees")
    ):
        from appEmp.dashboard_stats import bcas_overview
        context['bcas_overview'] = bcas_overview(
            request.current_org, today
        )

    try:
        from appEmp.ask_hr import _panel_items
        context['ask_hr_items'] = _panel_items(profile)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("ask_hr panel items failed")
        context['ask_hr_items'] = []

    return render(
        request,
        "dashboard.html",
        context,
    )


def _get_attendance_date(employee, current_datetime):
    local_datetime = timezone.localtime(
        current_datetime
    )

    attendance_date = local_datetime.date()

    shift = employee.shift

    if (
        shift
        and shift.is_night_shift
        and local_datetime.time() <= shift.end_time
    ):
        attendance_date = (
            attendance_date
            - timedelta(days=1)
        )

    return attendance_date


def _is_employee_late(employee, check_in_datetime):
    """
    Determine whether an employee is late based on
    assigned shift start time + grace period.

    Supports normal and overnight/night shifts.
    """

    shift = employee.shift

    if not shift:
        return False

    local_check_in = timezone.localtime(
        check_in_datetime
    )

    shift_date = local_check_in.date()

    # For overnight shifts like 22:00–06:00:
    # a 01:00 check-in belongs to the shift
    # that started on the previous calendar day.
    if (
        shift.is_night_shift
        and local_check_in.time() <= shift.end_time
    ):
        shift_date = (
            shift_date
            - timedelta(days=1)
        )

    shift_start_datetime = datetime.combine(
        shift_date,
        shift.start_time,
    )

    shift_start_datetime = timezone.make_aware(
        shift_start_datetime,
        timezone.get_current_timezone(),
    )

    late_cutoff = (
        shift_start_datetime
        + timedelta(
            minutes=shift.grace_period_minutes
        )
    )

    return local_check_in > late_cutoff


def _get_employee_day_context(employee, target_date):
    """
    Resolve the employee's work status for a specific date.

    Priority:
    1. Mandatory Holiday
    2. Weekly Off
    3. Approved Optional Holiday
    4. Approved Leave
    5. Normal Working Day

    Optional holidays only count as off when the
    employee's request has been approved.
    """

    # ==================================================
    # MANDATORY HOLIDAY
    # ==================================================

    holiday = (
        Holiday.objects
        .filter(
            organization_id=employee.organization_id,
            date=target_date,
            holiday_type="MANDATORY",
            is_active=True,
        )
        .first()
    )

    # ==================================================
    # WORK SCHEDULE
    # ==================================================

    work_schedule = employee.work_schedule

    if not work_schedule:
        work_schedule = (
            WorkSchedule.objects
            .filter(
                organization_id=employee.organization_id,
                is_default=True,
                is_active=True,
            )
            .first()
        )

    is_weekly_off = False

    if work_schedule:
        is_weekly_off = not (
            work_schedule.is_working_day(
                target_date
            )
        )

    # ==================================================
    # APPROVED OPTIONAL HOLIDAY
    # ==================================================

    approved_optional_holiday = (
        OptionalHolidayRequest.objects
        .filter(
            employee=employee,
            holiday__date=target_date,
            holiday__holiday_type="OPTIONAL",
            holiday__is_active=True,
            status="APPROVED",
        )
        .select_related(
            "holiday"
        )
        .first()
    )

    # ==================================================
    # APPROVED NORMAL LEAVE
    # ==================================================

    approved_leave = (
        LeaveRequest.objects
        .filter(
            employee=employee,
            status="APPROVED",
            start_date__lte=target_date,
            end_date__gte=target_date,
        )
        .select_related(
            "leave_type"
        )
        .first()
    )

    return {
        "holiday": holiday,
        "work_schedule": work_schedule,
        "is_weekly_off": is_weekly_off,
        "approved_optional_holiday": (
            approved_optional_holiday
        ),
        "approved_leave": approved_leave,
    }

@login_required
def checkin_checkout_view(request):
    
    profile = get_object_or_404(
        empProfile.objects.select_related(
            "shift",
            "work_schedule",
        ),
        user=request.user,
    )

    now = timezone.localtime()

    # --------------------------------------------------
    # Resolve attendance date
    # Handles night shifts crossing midnight.
    # --------------------------------------------------
    attendance_date = _get_attendance_date(
        profile,
        now,
    )

    # --------------------------------------------------
    # Resolve holiday / weekly off / leave
    # for the actual attendance date.
    # --------------------------------------------------
    day_context = _get_employee_day_context(
        profile,
        attendance_date,
    )

    holiday = day_context["holiday"]

    is_weekly_off = day_context[
        "is_weekly_off"
    ]

    approved_optional_holiday = day_context[
        "approved_optional_holiday"
    ]

    approved_leave = day_context[
        "approved_leave"
    ]

    # ==================================================
    # MANDATORY HOLIDAY
    # ==================================================

    if holiday:
        messages.info(
            request,
            (
                f"{holiday.name} is a mandatory holiday. "
                "Attendance is not required."
            ),
        )

        return redirect("dashboard")

    # ==================================================
    # WEEKLY OFF
    # ==================================================

    if is_weekly_off:
        messages.info(
            request,
            "This is your weekly off. Attendance is not required.",
        )

        return redirect("dashboard")

    # ==================================================
    # APPROVED OPTIONAL HOLIDAY
    # ==================================================

    if approved_optional_holiday:
        messages.info(
            request,
            (
                "You have an approved optional holiday: "
                f"{approved_optional_holiday.holiday.name}. "
                "Attendance is not required."
            ),
        )

        return redirect(
            "dashboard"
        )

    # ==================================================
    # APPROVED FULL-DAY LEAVE
    # ==================================================

    if (
        approved_leave
        and approved_leave.duration_type == "FULL_DAY"
    ):
        messages.info(
            request,
            (
                "You have approved "
                f"{approved_leave.leave_type.name} "
                "for this attendance date."
            ),
        )

        return redirect("dashboard")

    # ==================================================
    # GET / CREATE ATTENDANCE
    # ==================================================

    attendance, _ = Attendance.objects.get_or_create(
        employee=profile,
        date=attendance_date,
    )

    # ==================================================
    # CHECK IN
    # ==================================================

    if attendance.check_in is None:

        # ----------------------------------------------
        # LOCATION REQUIRED FOR CHECK-IN
        # ----------------------------------------------

        latitude = request.POST.get("latitude")
        longitude = request.POST.get("longitude")

        if not latitude or not longitude:
            messages.info(
                request,
                "Please allow location and refresh the page.",
            )

            return redirect("dashboard")

        try:
            latitude = float(latitude)
            longitude = float(longitude)
        except (TypeError, ValueError):
            messages.info(
                request,
                "Please allow location and refresh the page.",
            )

            return redirect("dashboard")

        attendance.check_in = now
        attendance.check_in_latitude = latitude
        attendance.check_in_longitude = longitude

        # ----------------------------------------------
        # HALF-DAY APPROVED LEAVE
        # ----------------------------------------------

        if (
            approved_leave
            and approved_leave.duration_type
            in [
                "FIRST_HALF",
                "SECOND_HALF",
            ]
        ):
            attendance.status = "HALF_DAY"

        # ----------------------------------------------
        # NORMAL WORKING DAY
        # ----------------------------------------------

        else:
            attendance.status = (
                "LATE"
                if _is_employee_late(
                    profile,
                    now,
                )
                else "PRESENT"
            )

        attendance.save()

        messages.success(
            request,
            (
                f"Checked in at "
                f"{now.strftime('%I:%M %p')}."
            ),
        )

    # ==================================================
    # CHECK OUT
    # ==================================================

    elif attendance.check_out is None:

        # ----------------------------------------------
        # LOCATION OPTIONAL FOR CHECK-OUT (SOFT CAPTURE)
        # Never blocks checkout if location is missing.
        # ----------------------------------------------

        latitude = request.POST.get("latitude")
        longitude = request.POST.get("longitude")

        if latitude and longitude:
            try:
                attendance.check_out_latitude = float(latitude)
                attendance.check_out_longitude = float(longitude)
            except (TypeError, ValueError):
                pass

        attendance.check_out = now
        attendance.save()

        if attendance.check_out_latitude is None or attendance.check_out_longitude is None:
            messages.warning(
                request,
                (
                    f"Checked out at "
                    f"{now.strftime('%I:%M %p')} "
                    "(location not shared)."
                ),
            )
        else:
            messages.success(
                request,
                (
                    f"Checked out at "
                    f"{now.strftime('%I:%M %p')}."
                ),
            )

    # ==================================================
    # ALREADY COMPLETED
    # ==================================================

    else:
        messages.info(
            request,
            "You've already checked in and out for this shift.",
        )

    return redirect("dashboard")


@login_required
def update_attendance_view(request, uuid):
    if not user_has_permission(request.user, "manage_attendance"):
        messages.error(
            request,
            "You don't have permission to do that."
        )
        return redirect("dashboard")

    attendance = get_object_or_404(
        Attendance,
        uuid=uuid,
        employee__organization=request.current_org,
    )

    if request.method == "POST":
        form = AttendanceUpdateForm(
            request.POST,
            instance=attendance,
        )

        if form.is_valid():
            record = form.save(commit=False)
            record.marked_by = request.user
            record.save()

            messages.success(
                request,
                f"Attendance updated for {attendance.employee}."
            )
            return redirect("dashboard")

    else:
        form = AttendanceUpdateForm(instance=attendance)

    return render(
        request,
        "appEmp/edit_attendance.html",
        {
            "form": form,
            "attendance": attendance,
        },
    )


@login_required
def salary_update_view(request, uuid):
    if not user_has_permission(request.user, "manage_salary"):
        messages.error(
            request,
            "You don't have permission to do this."
        )
        return redirect("dashboard")

    target = get_object_or_404(
        empProfile,
        uuid=uuid,
        organization=request.current_org,
    )

    if request.method == "POST":
        form = SalaryForm(request.POST)

        if form.is_valid():
            new_salary = form.save(commit=False)
            new_salary.employee = target
            new_salary.is_active = True
            new_salary.created_by = request.user
            new_salary.save()

            messages.success(
                request,
                (
                    "Salary updated for "
                    f"{target.user.get_full_name() or target.user.username}."
                ),
            )
        else:
            messages.error(
                request,
                "Please correct the errors in the salary form."
            )

    return redirect(
        "editProfile",
        uuid=target.uuid,
    )


def _statutory_form_for(employee):
    """
    The PF/ESI mode editor for one employee. An employee with no profile row is
    treated as FIXED by payroll, so that is what the form shows for them.
    """
    profile = EmployeeStatutoryProfile.objects.filter(employee=employee).first()
    if profile is not None:
        return StatutoryProfileForm(instance=profile)
    return StatutoryProfileForm(initial={
        "pf_mode": EmployeeStatutoryProfile.MODE_FIXED,
        "esi_mode": EmployeeStatutoryProfile.MODE_FIXED,
    })


@login_required
def statutory_profile_update_view(request, uuid):
    if not user_has_permission(request.user, "manage_salary"):
        messages.error(request, "You don't have permission to do this.")
        return redirect("dashboard")

    target = get_object_or_404(
        empProfile,
        uuid=uuid,
        organization=request.current_org,
    )

    if request.method == "POST":
        profile = (
            EmployeeStatutoryProfile.objects.filter(employee=target).first()
            or EmployeeStatutoryProfile(employee=target)
        )
        form = StatutoryProfileForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "PF and ESI settings saved.")
        else:
            messages.error(
                request, "Please choose a valid PF and ESI setting."
            )

    return redirect("editProfile", uuid=target.uuid)


@login_required
def salary_ctc_preview_view(request, uuid):
    """
    Splits a monthly CTC into Basic / HRA / DA / Special / Other for the salary
    form. Read-only: nothing is saved; HR reviews the filled form and saves it.
    """
    from decimal import InvalidOperation

    from .ctc import CtcStructureError, solve_ctc_structure
    from .statutory import StatutoryRuleMissing

    if not user_has_permission(request.user, "manage_salary"):
        return JsonResponse({"error": "You don't have permission to do this."}, status=403)

    target = get_object_or_404(
        empProfile,
        uuid=uuid,
        organization=request.current_org,
    )

    def amount(name, default="0"):
        raw = (request.GET.get(name) or "").strip() or default
        try:
            value = Decimal(raw)
        except InvalidOperation:
            raise ValueError(f"{name} must be a number.")
        if not value.is_finite():
            raise ValueError(f"{name} must be a number.")
        return value

    try:
        ctc = amount("ctc", default="")
    except ValueError:
        return JsonResponse({"error": "Enter the monthly CTC."}, status=400)

    try:
        basic_pct = amount("basic_pct")
        hra_pct = amount("hra_pct")
        da = amount("da")
        other = amount("other_allowances")
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    if da < 0 or other < 0:
        return JsonResponse({"error": "DA and other allowances cannot be negative."}, status=400)

    try:
        on_date = date.fromisoformat(request.GET.get("on_date") or "")
    except ValueError:
        on_date = timezone.localdate()

    profile = EmployeeStatutoryProfile.objects.filter(employee=target).first()
    pf_applicable = profile is None or profile.pf_mode != EmployeeStatutoryProfile.MODE_NA
    esi_applicable = profile is None or profile.esi_mode != EmployeeStatutoryProfile.MODE_NA
    pf_on_full_wage = bool(profile and profile.pf_on_full_wage)

    try:
        result = solve_ctc_structure(
            ctc, basic_pct, hra_pct, on_date,
            da=da, other_allowances=other,
            pf_applicable=pf_applicable, esi_applicable=esi_applicable,
            pf_on_full_wage=pf_on_full_wage,
        )
    except CtcStructureError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except StatutoryRuleMissing as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    payload = {
        key: (str(value) if isinstance(value, Decimal) else value)
        for key, value in result.items()
    }
    payload["on_date"] = on_date.isoformat()
    return JsonResponse(payload)


# The old salary slip (full current salary, attendance ignored) was replaced by
# payslips generated from finalised payroll. These URLs are kept so existing
# links and bookmarks keep working; they now hand over to the payroll flow.
@login_required
def salary_slip_self_view(request, year, month):
    return redirect("myPayslipPdf", year=year, month=month)


@login_required
def salary_slip_admin_view(request, uuid, year, month):
    if not user_has_permission(request.user, "manage_salary"):
        messages.error(request, "You don't have permission to do this.")
        return redirect("dashboard")
    return redirect("payrollPayslip", year=year, month=month, uuid=uuid)


def _build_attendance_calendar(employee, year, month):
    month_calendar = calendar.Calendar(
        firstweekday=0
    )

    calendar_weeks = (
        month_calendar.monthdatescalendar(
            year,
            month,
        )
    )

    first_day = date(
        year,
        month,
        1,
    )

    if month == 12:
        next_month_first_day = date(
            year + 1,
            1,
            1,
        )
    else:
        next_month_first_day = date(
            year,
            month + 1,
            1,
        )

    # ==================================================
    # ATTENDANCE
    # ==================================================

    attendance_records = list(
        Attendance.objects.filter(
            employee=employee,
            date__gte=first_day,
            date__lt=next_month_first_day,
        )
    )

    attendance_by_date = {
        record.date: record
        for record in attendance_records
    }

    attendance_ids = [
        record.id
        for record in attendance_records
    ]

    # ==================================================
    # PENDING ATTENDANCE EXCEPTIONS
    # ==================================================

    pending_exceptions = (
        AttendanceException.objects
        .filter(
            attendance_id__in=attendance_ids,
            status="PENDING",
        )
    )

    pending_exception_by_attendance = {
        exception.attendance_id: exception
        for exception in pending_exceptions
    }

    # ==================================================
    # MANDATORY HOLIDAYS
    # ==================================================

    holidays = (
        Holiday.objects
        .filter(
            organization_id=employee.organization_id,
            date__gte=first_day,
            date__lt=next_month_first_day,
            holiday_type="MANDATORY",
            is_active=True,
        )
        .order_by("date")
    )

    holiday_by_date = {
        holiday.date: holiday
        for holiday in holidays
    }

    # ==================================================
    # APPROVED OPTIONAL HOLIDAYS
    # Employee-specific
    # ==================================================

    approved_optional_requests = (
        OptionalHolidayRequest.objects
        .filter(
            employee=employee,
            status="APPROVED",
            holiday__holiday_type="OPTIONAL",
            holiday__is_active=True,
            holiday__date__gte=first_day,
            holiday__date__lt=next_month_first_day,
        )
        .select_related(
            "holiday"
        )
    )

    optional_holiday_by_date = {
        optional_request.holiday.date:
            optional_request
        for optional_request
        in approved_optional_requests
    }

    # ==================================================
    # APPROVED LEAVES
    # ==================================================

    approved_leaves = (
        LeaveRequest.objects
        .filter(
            employee=employee,
            status="APPROVED",
            start_date__lt=next_month_first_day,
            end_date__gte=first_day,
        )
        .select_related(
            "leave_type"
        )
        .order_by(
            "start_date"
        )
    )

    leave_by_date = {}

    for leave in approved_leaves:

        current_date = max(
            leave.start_date,
            first_day,
        )

        last_date = min(
            leave.end_date,
            next_month_first_day
            - timedelta(days=1),
        )

        while current_date <= last_date:

            leave_by_date[
                current_date
            ] = leave

            current_date += timedelta(
                days=1
            )

    # ==================================================
    # WORK SCHEDULE
    # ==================================================

    work_schedule = employee.work_schedule

    if not work_schedule:
        work_schedule = (
            WorkSchedule.objects
            .filter(
                organization_id=employee.organization_id,
                is_default=True,
                is_active=True,
            )
            .first()
        )

    # ==================================================
    # ATTENDANCE STATUS CSS
    # ==================================================

    attendance_status_classes = {
        "PRESENT": "attendance-present",
        "LATE": "attendance-late",
        "HALF_DAY": "attendance-half-day",
        "ABSENT": "attendance-absent",
        "LEAVE": "attendance-leave",
    }

    weeks = []

    # ==================================================
    # BUILD DAYS
    # ==================================================

    for week in calendar_weeks:

        week_data = []

        for day in week:

            attendance = (
                attendance_by_date.get(day)
            )

            holiday = (
                holiday_by_date.get(day)
            )

            approved_optional_holiday = (
                optional_holiday_by_date.get(
                    day
                )
            )

            approved_leave = (
                leave_by_date.get(day)
            )

            pending_exception = None

            if attendance:
                pending_exception = (
                    pending_exception_by_attendance
                    .get(
                        attendance.id
                    )
                )

            # ==========================================
            # WEEKLY OFF
            # ==========================================

            is_weekly_off = False

            if work_schedule:
                is_weekly_off = not (
                    work_schedule
                    .is_working_day(day)
                )

            # ==========================================
            # DISPLAY PRIORITY
            #
            # 1 Mandatory Holiday
            # 2 Weekly Off
            # 3 Optional Holiday
            # 4 Approved Leave
            # 5 Attendance
            # ==========================================

            display_status = (
                "Not Marked"
            )

            status_class = ""

            filter_key = (
                "NOT_MARKED"
            )

            # ------------------------------------------
            # MANDATORY HOLIDAY
            # ------------------------------------------

            if holiday:

                display_status = "Holiday"

                status_class = (
                    "attendance-holiday"
                )

                filter_key = "HOLIDAY"

            # ------------------------------------------
            # WEEKLY OFF
            # ------------------------------------------

            elif is_weekly_off:

                display_status = (
                    "Weekly Off"
                )

                status_class = (
                    "attendance-weekly-off"
                )

                filter_key = (
                    "WEEKLY_OFF"
                )

            # ------------------------------------------
            # APPROVED OPTIONAL HOLIDAY
            # ------------------------------------------

            elif approved_optional_holiday:

                display_status = (
                    "Optional Holiday"
                )

                status_class = (
                    "attendance-optional-holiday"
                )

                filter_key = (
                    "OPTIONAL_HOLIDAY"
                )

            # ------------------------------------------
            # APPROVED LEAVE
            # ------------------------------------------

            elif approved_leave:

                display_status = "Leave"

                status_class = (
                    "attendance-leave"
                )

                filter_key = "LEAVE"

            # ------------------------------------------
            # ATTENDANCE
            # ------------------------------------------

            elif attendance:

                display_status = (
                    attendance
                    .get_status_display()
                )

                status_class = (
                    attendance_status_classes
                    .get(
                        attendance.status,
                        "",
                    )
                )

                filter_key = (
                    attendance.status
                )

                if pending_exception:
                    filter_key = (
                        "PENDING"
                    )

            # ==========================================
            # DAY DATA
            # ==========================================

            week_data.append({
                "date": day,

                "day_number": (
                    day.day
                ),

                "is_current_month": (
                    day.month == month
                ),

                "is_today": (
                    day
                    == timezone.localdate()
                ),

                "attendance": (
                    attendance
                ),

                "pending_exception": (
                    pending_exception
                ),

                "holiday": (
                    holiday
                ),

                "approved_optional_holiday": (
                    approved_optional_holiday
                ),

                "approved_leave": (
                    approved_leave
                ),

                "is_weekly_off": (
                    is_weekly_off
                ),

                "display_status": (
                    display_status
                ),

                "status_class": (
                    status_class
                ),

                "filter_key": (
                    filter_key
                ),
            })

        weeks.append(
            week_data
        )

    # ==================================================
    # PREVIOUS MONTH
    # ==================================================

    if month == 1:

        previous_year = (
            year - 1
        )

        previous_month = 12

    else:

        previous_year = year

        previous_month = (
            month - 1
        )

    # ==================================================
    # NEXT MONTH
    # ==================================================

    if month == 12:

        next_year = (
            year + 1
        )

        next_month = 1

    else:

        next_year = year

        next_month = (
            month + 1
        )

    return {
        "weeks": weeks,

        "month_name": (
            calendar.month_name[
                month
            ]
        ),

        "year": year,

        "month": month,

        "previous_year": (
            previous_year
        ),

        "previous_month": (
            previous_month
        ),

        "next_year": (
            next_year
        ),

        "next_month": (
            next_month
        ),
    }


@login_required
def attendance_calendar_self_view(request):
    """
    Employee views their own attendance calendar.
    """

    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
            "designation",
            "shift",
            "work_schedule",
        ),
        user=request.user,
    )

    today = timezone.localdate()

    # ==================================================
    # MONTH / YEAR
    # ==================================================

    try:

        year = int(
            request.GET.get(
                "year",
                today.year,
            )
        )

        month = int(
            request.GET.get(
                "month",
                today.month,
            )
        )

        selected_date = date(
            year,
            month,
            1,
        )

    except (
        TypeError,
        ValueError,
    ):

        selected_date = date(
            today.year,
            today.month,
            1,
        )

    # ==================================================
    # VIEW MODE
    # calendar / list
    # ==================================================

    view_mode = request.GET.get(
        "view",
        "calendar",
    )

    if view_mode not in [
        "calendar",
        "list",
    ]:
        view_mode = "calendar"

    # ==================================================
    # FILTER
    # ==================================================

    status_filter = request.GET.get(
        "filter",
        "ALL",
    ).upper()

    allowed_filters = [
        "ALL",
        "PRESENT",
        "LATE",
        "HALF_DAY",
        "ABSENT",
        "LEAVE",
        "HOLIDAY",
        "OPTIONAL_HOLIDAY",
        "WEEKLY_OFF",
        "PENDING",
    ]

    if status_filter not in allowed_filters:
        status_filter = "ALL"

    # ==================================================
    # CALENDAR DATA
    # ==================================================

    calendar_data = (
        _build_attendance_calendar(
            employee,
            selected_date.year,
            selected_date.month,
        )
    )

    context = {
        "employee": employee,

        "is_admin_calendar": False,

        "view_mode": view_mode,

        "status_filter": (
            status_filter
        ),

        **calendar_data,
    }

    return render(
        request,
        "appEmp/attendance_calendar.html",
        context,
    )

@login_required
def raise_attendance_exception_view(request, attendance_uuid):
    employee = get_object_or_404(
        empProfile,
        user=request.user,
    )

    attendance = get_object_or_404(
        Attendance.objects.select_related("employee__user"),
        uuid=attendance_uuid,
        employee=employee,
    )

    calendar_url = reverse("attendanceCalendarSelf")
    calendar_redirect_url = (
        f"{calendar_url}"
        f"?year={attendance.date.year}"
        f"&month={attendance.date.month}"
    )

    if attendance.status != "ABSENT":
        messages.error(
            request,
            "An exception request can currently be raised only for an absent day."
        )
        return redirect(calendar_redirect_url)

    existing_pending_request = AttendanceException.objects.filter(
        attendance=attendance,
        raised_by=request.user,
        status="PENDING",
    ).exists()

    if existing_pending_request:
        messages.info(
            request,
            "A pending exception request already exists for this date."
        )
        return redirect(calendar_redirect_url)

    if request.method == "POST":
        form = AttendanceExceptionForm(request.POST)

        if form.is_valid():
            exception = form.save(commit=False)
            exception.attendance = attendance
            exception.raised_by = request.user
            exception.status = "PENDING"
            exception.save()

            messages.success(
                request,
                "Attendance exception request submitted successfully."
            )
            return redirect(calendar_redirect_url)

    else:
        form = AttendanceExceptionForm()

    return render(
        request,
        "appEmp/raise_attendance_exception.html",
        {
            "form": form,
            "attendance": attendance,
            "employee": employee,
        },
    )


@login_required
def attendance_calendar_admin_view(
    request,
    uuid,
):
    """
    HR/Admin or the employee's direct manager
    can view an employee's attendance calendar.
    """

    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
            "designation",
            "shift",
            "work_schedule",
        ),
        uuid=uuid,
        organization=request.current_org,
    )

    # ==================================================
    # CURRENT LOGGED-IN EMPLOYEE
    # ==================================================

    try:
        logged_in_profile = (
            empProfile.objects.get(
                user=request.user
            )
        )

    except empProfile.DoesNotExist:

        # Superusers may not necessarily
        # have an employee profile.
        logged_in_profile = None

    # ==================================================
    # PERMISSION
    # ==================================================

    is_admin = user_has_permission(
        request.user,
        "manage_attendance",
    )

    is_direct_manager = False

    if logged_in_profile:

        is_direct_manager = (
            employee.manager_id
            == logged_in_profile.id
        )

    if (
        not is_admin
        and not is_direct_manager
    ):

        messages.error(
            request,
            (
                "You don't have permission to "
                "view this attendance calendar."
            ),
        )

        return redirect(
            "dashboard"
        )

    # ==================================================
    # MONTH / YEAR
    # ==================================================

    today = timezone.localdate()

    try:

        year = int(
            request.GET.get(
                "year",
                today.year,
            )
        )

        month = int(
            request.GET.get(
                "month",
                today.month,
            )
        )

        selected_date = date(
            year,
            month,
            1,
        )

    except (
        TypeError,
        ValueError,
    ):

        selected_date = date(
            today.year,
            today.month,
            1,
        )

    # ==================================================
    # VIEW MODE
    # ==================================================

    view_mode = request.GET.get(
        "view",
        "calendar",
    )

    if view_mode not in [
        "calendar",
        "list",
    ]:
        view_mode = "calendar"

    # ==================================================
    # STATUS FILTER
    # ==================================================

    status_filter = request.GET.get(
        "filter",
        "ALL",
    ).upper()

    allowed_filters = [
        "ALL",
        "PRESENT",
        "LATE",
        "HALF_DAY",
        "ABSENT",
        "LEAVE",
        "HOLIDAY",
        "OPTIONAL_HOLIDAY",
        "WEEKLY_OFF",
        "PENDING",
    ]

    if status_filter not in allowed_filters:
        status_filter = "ALL"

    # ==================================================
    # CALENDAR DATA
    # ==================================================

    calendar_data = (
        _build_attendance_calendar(
            employee,
            selected_date.year,
            selected_date.month,
        )
    )

    context = {
        "employee": employee,

        "is_admin_calendar": True,

        "view_mode": view_mode,

        "status_filter": (
            status_filter
        ),

        **calendar_data,
    }

    return render(
        request,
        "appEmp/attendance_calendar.html",
        context,
    )


def _build_holiday_calendar(org, year, month):
    month_calendar = calendar.Calendar(firstweekday=0)
    calendar_weeks = month_calendar.monthdatescalendar(year, month)

    first_day = date(year, month, 1)

    if month == 12:
        next_month_first_day = date(year + 1, 1, 1)
    else:
        next_month_first_day = date(year, month + 1, 1)

    holidays = Holiday.objects.filter(
        organization=org,
        date__gte=first_day,
        date__lt=next_month_first_day,
        is_active=True,
    ).order_by("date")

    holidays_by_date = {
        holiday.date: holiday
        for holiday in holidays
    }

    weeks = []

    for week in calendar_weeks:
        week_data = []

        for day in week:
            week_data.append({
                "date": day,
                "day_number": day.day,
                "is_current_month": day.month == month,
                "is_today": day == timezone.localdate(),
                "holiday": holidays_by_date.get(day),
            })

        weeks.append(week_data)

    if month == 1:
        previous_year = year - 1
        previous_month = 12
    else:
        previous_year = year
        previous_month = month - 1

    if month == 12:
        next_year = year + 1
        next_month = 1
    else:
        next_year = year
        next_month = month + 1

    return {
        "weeks": weeks,
        "month_name": calendar.month_name[month],
        "year": year,
        "month": month,
        "previous_year": previous_year,
        "previous_month": previous_month,
        "next_year": next_year,
        "next_month": next_month,
    }

def _build_holiday_year(org, year):
    month_calendar = calendar.Calendar(firstweekday=0)

    holidays = Holiday.objects.filter(
        organization=org,
        date__year=year,
        is_active=True,
    ).order_by("date")

    holidays_by_date = {}

    for holiday in holidays:
        holidays_by_date.setdefault(
            holiday.date,
            []
        ).append(holiday)

    months = []

    for month in range(1, 13):
        calendar_weeks = month_calendar.monthdatescalendar(
            year,
            month,
        )

        weeks = []

        for week in calendar_weeks:
            week_data = []

            for day in week:
                week_data.append({
                    "date": day,
                    "day_number": day.day,
                    "is_current_month": day.month == month,
                    "is_today": day == timezone.localdate(),
                    "holidays": holidays_by_date.get(day, []),
                })

            weeks.append(week_data)

        months.append({
            "number": month,
            "name": calendar.month_name[month],
            "weeks": weeks,
        })

    return months


@login_required
def holiday_calendar_view(request):
    today = timezone.localdate()

    try:
        year = int(request.GET.get("year", today.year))
        month = int(request.GET.get("month", today.month))

        selected_date = date(
            year,
            month,
            1,
        )

    except (TypeError, ValueError):
        selected_date = date(
            today.year,
            today.month,
            1,
        )

    calendar_data = _build_holiday_calendar(
        request.current_org,
        selected_date.year,
        selected_date.month,
    )

    return render(
        request,
        "appEmp/holiday_calendar.html",
        calendar_data,
    )



@login_required
def apply_leave_view(request):
    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user"
        ),
        user=request.user,
    )

    if request.method == "POST":
        form = LeaveRequestForm(
            request.POST,
            employee=employee,
        )

        if form.is_valid():
            leave_request = form.save(commit=False)
            leave_request.employee = employee
            leave_request.status = "PENDING"
            leave_request.save()

            messages.success(
                request,
                "Leave request submitted successfully."
            )

            return redirect("myLeaveRequests")


    else:
        form = LeaveRequestForm(
            employee=employee
        )

    current_year = timezone.localdate().year

    balances = (
        LeaveBalance.objects
        .filter(
            employee=employee,
            year=current_year
        )
        .select_related("leave_type")
        .order_by("leave_type__name")
    )

    return render(
        request,
        "appEmp/apply_leave.html",
        {
            "form": form,
            "employee": employee,
            "balances": balances,
            "current_year": current_year,
        },
    )


@login_required
def my_leave_requests_view(request):
    employee = get_object_or_404(
        empProfile,
        user=request.user,
    )

    leave_requests = (
        LeaveRequest.objects
        .filter(employee=employee)
        .select_related(
            "leave_type",
            "reviewed_by",
        )
        .order_by("-created_at")
    )

    current_year = timezone.localdate().year

    balances = (
        LeaveBalance.objects
        .filter(employee=employee, year=current_year)
        .select_related("leave_type")
        .order_by("leave_type__name")
    )

    return render(
        request,
        "appEmp/my_leave_requests.html",
        {
            "employee": employee,
            "leave_requests": leave_requests,
            "balances": balances,
            "current_year": current_year,
        },
    )


@login_required
def pending_leave_requests_view(request):
    logged_in_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    if can_review_leave(request.user):
        leave_requests = LeaveRequest.objects.filter(
            employee__organization=request.current_org,
            status="PENDING"
        )
    else:
        leave_requests = LeaveRequest.objects.filter(
            employee__organization=request.current_org,
            status="PENDING",
            employee__manager=logged_in_profile,
        )

    project_ctx = project_filter_context(request)
    leave_requests = apply_project_filter(
        leave_requests, project_ctx["project_filter_selected"], path="employee__project"
    )

    leave_requests = (
        leave_requests
        .select_related(
            "employee__user",
            "employee__manager__user",
            "leave_type",
        )
        .order_by(
            "start_date",
            "created_at",
        )
    )

    return render(
        request,
        "appEmp/pending_leave_requests.html",
        {
            "leave_requests": leave_requests,
            **project_ctx,
        },
    )


@login_required
def review_leave_request_view(request, uuid):
    reviewer_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    leave_request = get_object_or_404(
        LeaveRequest.objects.select_related(
            "employee__user",
            "employee__manager__user",
            "leave_type",
        ),
        uuid=uuid,
        employee__organization=request.current_org,
    )

    is_admin = can_review_leave(
        request.user
    )

    is_direct_manager = (
        leave_request.employee.manager_id
        == reviewer_profile.id
    )

    if not is_admin and not is_direct_manager:
        messages.error(
            request,
            "You don't have permission to review this leave request."
        )
        return redirect("dashboard")

    if leave_request.status != "PENDING":
        messages.info(
            request,
            "This leave request has already been reviewed."
        )
        return redirect(
            "pendingLeaveRequests"
        )

    if request.method == "POST":
        form = LeaveRequestReviewForm(
            request.POST,
            instance=leave_request,
        )

        if form.is_valid():
            action = form.cleaned_data["action"]

            manager_comment = (
                form.cleaned_data.get(
                    "manager_comment"
                )
            )

            try:
                with transaction.atomic():

                    locked_request = (
                        LeaveRequest.objects
                        .select_for_update()
                        .select_related(
                            "employee",
                            "leave_type",
                        )
                        .get(
                            pk=leave_request.pk
                        )
                    )

                    if (
                        locked_request.status
                        != "PENDING"
                    ):
                        messages.info(
                            request,
                            "This request was already reviewed."
                        )

                        return redirect(
                            "pendingLeaveRequests"
                        )

                    if action == "APPROVE":

                        leave_balance = (
                            LeaveBalance.objects
                            .select_for_update()
                            .filter(
                                employee=locked_request.employee,
                                leave_type=locked_request.leave_type,
                                year=locked_request.start_date.year,
                            )
                            .first()
                        )

                        if not leave_balance:
                            messages.error(
                                request,
                                (
                                    "No leave balance exists for this "
                                    "employee, leave type and year."
                                )
                            )

                            return redirect(
                                "reviewLeaveRequest",
                                uuid=locked_request.uuid,
                            )

                        if (
                            leave_balance.available_balance
                            < locked_request.number_of_days
                        ):
                            messages.error(
                                request,
                                (
                                    "Insufficient leave balance. "
                                    f"Available: "
                                    f"{leave_balance.available_balance}, "
                                    f"Requested: "
                                    f"{locked_request.number_of_days}."
                                )
                            )

                            return redirect(
                                "reviewLeaveRequest",
                                uuid=locked_request.uuid,
                            )

                        leave_dates = []

                        current_date = (
                            locked_request.start_date
                        )

                        while (
                            current_date
                            <= locked_request.end_date
                        ):
                            leave_dates.append(
                                current_date
                            )

                            current_date += timedelta(
                                days=1
                            )

                        existing_attendance = {
                            attendance.date: attendance
                            for attendance in (
                                Attendance.objects
                                .select_for_update()
                                .filter(
                                    employee=locked_request.employee,
                                    date__in=leave_dates,
                                )
                            )
                        }

                        conflicting_dates = []

                        for leave_date in leave_dates:
                            attendance = (
                                existing_attendance.get(
                                    leave_date
                                )
                            )

                            if not attendance:
                                continue

                            has_work_record = (
                                attendance.check_in
                                is not None
                                or attendance.check_out
                                is not None
                                or attendance.status
                                in [
                                    "PRESENT",
                                    "LATE",
                                ]
                            )

                            if has_work_record:
                                conflicting_dates.append(
                                    leave_date
                                )

                        if conflicting_dates:

                            formatted_dates = ", ".join(
                                leave_date.strftime(
                                    "%d %b %Y"
                                )
                                for leave_date
                                in conflicting_dates
                            )

                            messages.error(
                                request,
                                (
                                    "Leave cannot be approved because "
                                    "attendance is already marked on: "
                                    f"{formatted_dates}."
                                )
                            )

                            return redirect(
                                "reviewLeaveRequest",
                                uuid=locked_request.uuid,
                            )

                        leave_balance.used = (
                            leave_balance.used
                            + locked_request.number_of_days
                        )

                        leave_balance.save(
                            update_fields=[
                                "used",
                                "updated_at",
                            ]
                        )

                        is_half_day = (
                            locked_request.duration_type
                            in [
                                "FIRST_HALF",
                                "SECOND_HALF",
                            ]
                        )

                        attendance_status = (
                            "HALF_DAY"
                            if is_half_day
                            else "LEAVE"
                        )

                        for leave_date in leave_dates:

                            attendance = (
                                existing_attendance.get(
                                    leave_date
                                )
                            )

                            if attendance:
                                attendance.status = (
                                    attendance_status
                                )

                                attendance.marked_by = (
                                    request.user
                                )

                                attendance.save(
                                    update_fields=[
                                        "status",
                                        "marked_by",
                                        "updated_at",
                                    ]
                                )

                            else:
                                Attendance.objects.create(
                                    employee=locked_request.employee,
                                    date=leave_date,
                                    status=attendance_status,
                                    marked_by=request.user,
                                )

                        locked_request.status = (
                            "APPROVED"
                        )

                        success_message = (
                            "Leave request approved successfully. "
                            "The leave balance and attendance calendar "
                            "have been updated."
                        )

                    else:
                        locked_request.status = (
                            "REJECTED"
                        )

                        success_message = (
                            "Leave request rejected successfully."
                        )

                    locked_request.reviewed_by = (
                        request.user
                    )

                    locked_request.reviewed_at = (
                        timezone.now()
                    )

                    locked_request.manager_comment = (
                        manager_comment
                    )

                    locked_request.save(
                        update_fields=[
                            "status",
                            "reviewed_by",
                            "reviewed_at",
                            "manager_comment",
                            "updated_at",
                        ]
                    )

                messages.success(
                    request,
                    success_message,
                )

                return redirect(
                    "pendingLeaveRequests"
                )

            except LeaveRequest.DoesNotExist:
                messages.error(
                    request,
                    "Leave request could not be found."
                )

                return redirect(
                    "pendingLeaveRequests"
                )

    else:
        form = LeaveRequestReviewForm(
            instance=leave_request
        )

    leave_balance = LeaveBalance.objects.filter(
        employee=leave_request.employee,
        leave_type=leave_request.leave_type,
        year=leave_request.start_date.year,
    ).first()

    return render(
        request,
        "appEmp/review_leave_request.html",
        {
            "leave_request": leave_request,
            "leave_balance": leave_balance,
            "form": form,
        },
    )


@login_required
def all_leave_requests_view(request):
    logged_in_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    # HR/Admin only
    if not can_review_leave(request.user):
        messages.error(
            request,
            "You don't have permission to view all leave requests."
        )
        return redirect("dashboard")

    leave_requests = (
        LeaveRequest.objects
        .select_related(
            "employee__user",
            "employee__manager__user",
            "leave_type",
            "reviewed_by",
        )
        .filter(employee__organization=request.current_org)
    )

    project_ctx = project_filter_context(request)
    leave_requests = apply_project_filter(
        leave_requests, project_ctx["project_filter_selected"], path="employee__project"
    )

    # ── Filters ─────────────────────────────────────────────

    employee_id = request.GET.get("employee")
    leave_type_id = request.GET.get("leave_type")
    status = request.GET.get("status")
    year = request.GET.get("year")

    if employee_id:
        leave_requests = leave_requests.filter(
            employee_id=employee_id
        )

    if leave_type_id:
        leave_requests = leave_requests.filter(
            leave_type_id=leave_type_id
        )

    if status:
        leave_requests = leave_requests.filter(
            status=status
        )

    if year:
        try:
            year = int(year)

            leave_requests = leave_requests.filter(
                start_date__year=year
            )
        except (TypeError, ValueError):
            year = None

    leave_requests = leave_requests.order_by(
        "-created_at"
    )

    employees = (
        empProfile.objects
        .filter(organization=request.current_org, is_active=True)
        .select_related("user")
        .order_by(
            "user__first_name",
            "user__last_name"
        )
    )

    leave_types = (
        LeaveTypeMaster.objects
        .filter(organization=request.current_org, is_active=True)
        .order_by("name")
    )

    current_year = timezone.localdate().year

    years = range(
        current_year + 1,
        current_year - 5,
        -1,
    )

    context = {
        "leave_requests": leave_requests,
        "employees": employees,
        "leave_types": leave_types,
        "years": years,

        # Keep selected filters after submit
        "selected_employee": employee_id,
        "selected_leave_type": leave_type_id,
        "selected_status": status,
        "selected_year": str(year) if year else "",
        **project_ctx,
    }

    return render(
        request,
        "appEmp/all_leave_requests.html",
        context,
    )


@login_required
def leave_balance_list_view(request):
    logged_in_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    if not user_has_permission(request.user, "manage_leave_balance"):
        messages.error(
            request,
            "You don't have permission to manage leave balances."
        )
        return redirect("dashboard")

    balances = (
        LeaveBalance.objects
        .select_related(
            "employee__user",
            "leave_type",
            "assigned_by",
        )
        .filter(employee__organization=request.current_org)
    )

    employee_id = request.GET.get("employee")
    leave_type_id = request.GET.get("leave_type")
    year = request.GET.get("year")

    if employee_id:
        balances = balances.filter(employee_id=employee_id)

    if leave_type_id:
        balances = balances.filter(leave_type_id=leave_type_id)

    if year:
        try:
            balances = balances.filter(year=int(year))
        except (TypeError, ValueError):
            pass

    project_ctx = project_filter_context(request)
    balances = apply_project_filter(
        balances, project_ctx["project_filter_selected"], path="employee__project"
    )

    balances = balances.order_by(
        "-year",
        "employee__user__first_name",
        "leave_type__name",
    )

    employees = (
        empProfile.objects
        .filter(organization=request.current_org, is_active=True)
        .select_related("user")
        .order_by("user__first_name", "user__last_name")
    )

    leave_types = (
        LeaveTypeMaster.objects
        .filter(organization=request.current_org, is_active=True)
        .order_by("name")
    )

    current_year = timezone.localdate().year

    return render(
        request,
        "appEmp/leave_balance_list.html",
        {
            "balances": balances,
            "employees": employees,
            "leave_types": leave_types,
            "years": range(current_year + 1, current_year - 5, -1),
            "selected_employee": employee_id,
            "selected_leave_type": leave_type_id,
            "selected_year": year or "",
            **project_ctx,
        },
    )


@login_required
def leave_balance_edit_view(request, uuid=None):

    if not user_has_permission(
        request.user,
        "manage_leave_balance"
    ):
        messages.error(
            request,
            (
                "You don't have permission "
                "to manage leave balances."
            ),
        )
        return redirect("dashboard")

    # -----------------------------------------------------
    # Editing existing leave balances is disabled.
    # -----------------------------------------------------

    if uuid:
        messages.error(
            request,
            (
                "Editing an assigned leave balance "
                "is not allowed."
            ),
        )
        return redirect("leaveBalanceList")

    if request.method == "POST":

        form = LeaveBalanceForm(
            request.POST,
            org=request.current_org,
        )

        if form.is_valid():

            with transaction.atomic():

                record = form.save(
                    commit=False
                )

                record.assigned_by = (
                    request.user
                )

                employee = record.employee

                leave_start_mode = (
                    form.cleaned_data[
                        "leave_start_mode"
                    ]
                )

                selected_date = (
                    form.cleaned_data.get(
                        "selected_leave_start_date"
                    )
                )

                # -----------------------------------------
                # Leave facility eligibility
                # -----------------------------------------

                if leave_start_mode == "TODAY":

                    employee.leave_eligible_from = (
                        timezone.localdate()
                    )

                elif (
                    leave_start_mode
                    == "AFTER_PROBATION"
                ):

                    # NULL means:
                    # use date_hired + 3 calendar months.
                    employee.leave_eligible_from = None

                elif (
                    leave_start_mode
                    == "SELECTED_DATE"
                ):

                    employee.leave_eligible_from = (
                        selected_date
                    )

                employee.save(
                    update_fields=[
                        "leave_eligible_from",
                        "updated_at",
                    ]
                )

                record.save()

            eligible_from = (
                employee
                .effective_leave_eligible_from
            )

            messages.success(
                request,
                (
                    "Leave balance assigned successfully. "
                    "Leave facility will be available from "
                    f"{eligible_from.strftime('%d %b %Y')}."
                ),
            )

            return redirect(
                "leaveBalanceList"
            )

    else:
        form = LeaveBalanceForm(org=request.current_org)

    return render(
        request,
        "appEmp/leave_balance_form.html",
        {
            "form": form,
        },
    )


@login_required
def pending_attendance_exceptions_view(request):
    reviewer_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    if can_review_attendance_exception(
        request.user
    ):
        exception_requests = (
            AttendanceException.objects
            .filter(
                attendance__employee__organization=request.current_org,
                status="PENDING"
            )
        )

    else:
        exception_requests = (
            AttendanceException.objects
            .filter(
                attendance__employee__organization=request.current_org,
                status="PENDING",
                attendance__employee__manager=(
                    reviewer_profile
                ),
            )
        )

    project_ctx = project_filter_context(request)
    exception_requests = apply_project_filter(
        exception_requests,
        project_ctx["project_filter_selected"],
        path="attendance__employee__project",
    )

    exception_requests = (
        exception_requests
        .select_related(
            "attendance",
            "attendance__employee__user",
            "attendance__employee__manager__user",
            "raised_by",
        )
        .order_by(
            "attendance__date",
            "created_at",
        )
    )

    return render(
        request,
        "appEmp/pending_attendance_exceptions.html",
        {
            "exception_requests": (
                exception_requests
            ),
            **project_ctx,
        },
    )


@login_required
def review_attendance_exception_view(
    request,
    uuid,
):
    reviewer_profile = get_object_or_404(
        empProfile,
        user=request.user,
    )

    exception_request = get_object_or_404(
        AttendanceException.objects
        .select_related(
            "attendance",
            "attendance__employee__user",
            "attendance__employee__manager__user",
            "raised_by",
        ),
        uuid=uuid,
        attendance__employee__organization=request.current_org,
    )

    employee = (
        exception_request.attendance.employee
    )

    is_admin = can_review_attendance_exception(
        request.user
    )

    is_direct_manager = (
        employee.manager_id
        == reviewer_profile.id
    )

    if not is_admin and not is_direct_manager:
        messages.error(
            request,
            (
                "You don't have permission to review "
                "this attendance exception."
            )
        )

        return redirect(
            "dashboard"
        )

    if exception_request.status != "PENDING":
        messages.info(
            request,
            (
                "This attendance exception "
                "has already been reviewed."
            )
        )

        return redirect(
            "pendingAttendanceExceptions"
        )

    if request.method == "POST":

        form = AttendanceExceptionReviewForm(
            request.POST
        )

        if form.is_valid():

            action = (
                form.cleaned_data["action"]
            )

            manager_comment = (
                form.cleaned_data.get(
                    "manager_comment"
                )
            )

            try:
                with transaction.atomic():

                    locked_exception = (
                        AttendanceException.objects
                        .select_for_update()
                        .select_related(
                            "attendance",
                            "attendance__employee",
                        )
                        .get(
                            pk=exception_request.pk
                        )
                    )

                    if (
                        locked_exception.status
                        != "PENDING"
                    ):
                        messages.info(
                            request,
                            (
                                "This attendance exception "
                                "was already reviewed."
                            )
                        )

                        return redirect(
                            "pendingAttendanceExceptions"
                        )

                    attendance = (
                        Attendance.objects
                        .select_for_update()
                        .get(
                            pk=(
                                locked_exception
                                .attendance_id
                            )
                        )
                    )

                    if action == "APPROVE":

                        if (
                            attendance.status
                            != "ABSENT"
                        ):
                            messages.error(
                                request,
                                (
                                    "This attendance record is no longer "
                                    "marked Absent, so the exception "
                                    "cannot be approved automatically."
                                )
                            )

                            return redirect(
                                "reviewAttendanceException",
                                uuid=locked_exception.uuid,
                            )

                        attendance.status = (
                            "PRESENT"
                        )

                        attendance.marked_by = (
                            request.user
                        )

                        attendance.save(
                            update_fields=[
                                "status",
                                "marked_by",
                                "updated_at",
                            ]
                        )

                        locked_exception.status = (
                            "APPROVED"
                        )

                        success_message = (
                            "Attendance exception approved successfully. "
                            "Attendance has been marked Present."
                        )

                    else:
                        locked_exception.status = (
                            "REJECTED"
                        )

                        success_message = (
                            "Attendance exception rejected successfully."
                        )

                    locked_exception.reviewed_by = (
                        request.user
                    )

                    locked_exception.reviewed_at = (
                        timezone.now()
                    )

                    locked_exception.manager_comment = (
                        manager_comment
                    )

                    locked_exception.save(
                        update_fields=[
                            "status",
                            "reviewed_by",
                            "reviewed_at",
                            "manager_comment",
                            "updated_at",
                        ]
                    )

                messages.success(
                    request,
                    success_message,
                )

                return redirect(
                    "pendingAttendanceExceptions"
                )

            except AttendanceException.DoesNotExist:
                messages.error(
                    request,
                    (
                        "Attendance exception "
                        "could not be found."
                    )
                )

                return redirect(
                    "pendingAttendanceExceptions"
                )

    else:
        form = (
            AttendanceExceptionReviewForm()
        )

    return render(
        request,
        "appEmp/review_attendance_exception.html",
        {
            "exception_request": (
                exception_request
            ),

            "attendance": (
                exception_request.attendance
            ),

            "form": form,
        },
    )


@login_required
def submit_resignation_view(request):
    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
        ),
        user=request.user,
    )

    if request.method == "POST":
        form = ResignationForm(
            request.POST
        )

        if form.is_valid():
            try:
                exit_request = submit_resignation(
                    employee=employee,
                    initiated_by=request.user,
                    reason=form.cleaned_data["reason"],
                    proposed_last_working_date=(
                        form.cleaned_data[
                            "proposed_last_working_date"
                        ]
                    ),
                )

            except ValidationError as exc:
                for error in exc.messages:
                    messages.error(
                        request,
                        error
                    )

            else:
                messages.success(
                    request,
                    (
                        "Resignation submitted successfully. "
                        f"Request ID: {exit_request.uuid}"
                    )
                )

                return redirect(
                    "myResignations"
                )

    else:
        form = ResignationForm()

    return render(
        request,
        "appEmp/submit_resignation.html",
        {
            "form": form,
            "employee": employee,
        },
    )

@login_required
def my_resignations_view(request):
    employee = get_object_or_404(
        empProfile,
        user=request.user,
    )

    exit_requests = (
        EmployeeExitRequest.objects
        .filter(
            employee=employee,
            exit_type="RESIGNATION",
        )
        .select_related(
            "initiated_by",
            "hr_reviewed_by",
            "clearance_request",
        )
        .prefetch_related(
            "clearance_request__approvals__assigned_to",
            "clearance_request__approvals__decided_by",
        )
        .order_by("-created_at")
    )

    request_rows = []

    for exit_request in exit_requests:

        manager_approval = None
        finance_approval = None

        if exit_request.clearance_request_id:
            approvals = {
                approval.approval_type: approval
                for approval
                in exit_request.clearance_request.approvals.all()
            }

            manager_approval = approvals.get(
                "MANAGER_NOC"
            )

            finance_approval = approvals.get(
                "FINANCE_NOC"
            )

        request_rows.append({
            "exit_request": exit_request,
            "manager_approval": manager_approval,
            "finance_approval": finance_approval,
        })

    return render(
        request,
        "appEmp/my_resignations.html",
        {
            "employee": employee,
            "request_rows": request_rows,
        },
    )


@login_required
@permission_required(
    "appEmp.view_all_clearance_requests",
    raise_exception=True,
)
def pending_resignations_view(request):
    pending_resignations = (
        EmployeeExitRequest.objects
        .filter(
            employee__organization=request.current_org,
            exit_type="RESIGNATION",
            status="SUBMITTED",
        )
        .select_related(
            "employee__user",
            "employee__manager__user",
            "initiated_by",
        )
        .order_by("created_at")
    )

    return render(
        request,
        "appEmp/pending_resignations.html",
        {
            "pending_resignations": pending_resignations,
        },
    )

@login_required
@permission_required(
    "appEmp.apply_clearance_for_employee",
    raise_exception=True,
)
def review_resignation_view(request, uuid):
    exit_request = get_object_or_404(
        EmployeeExitRequest.objects.select_related(
            "employee__user",
            "employee__manager__user",
            "initiated_by",
        ),
        uuid=uuid,
        employee__organization=request.current_org,
        exit_type="RESIGNATION",
    )

    if exit_request.status != "SUBMITTED":
        messages.error(
            request,
            "This resignation has already been reviewed.",
        )
        return redirect(
            "pendingResignations"
        )

    if request.method == "POST":
        form = ResignationReviewForm(
            request.POST
        )

        if form.is_valid():
            try:
                review_resignation(
                    exit_request=exit_request,
                    reviewed_by=request.user,
                    decision=form.cleaned_data["decision"],
                    remarks=form.cleaned_data["remarks"],
                    final_last_working_date=(
                        form.cleaned_data[
                            "final_last_working_date"
                        ]
                    ),
                )

            except ValidationError as exc:
                for error in exc.messages:
                    messages.error(
                        request,
                        error,
                    )

            else:
                if form.cleaned_data["decision"] == "APPROVED":
                    messages.success(
                        request,
                        (
                            "Resignation accepted successfully. "
                            "Manager and Finance clearance has started."
                        ),
                    )
                else:
                    messages.success(
                        request,
                        "Resignation rejected successfully.",
                    )

                return redirect(
                    "pendingResignations"
                )

    else:
        form = ResignationReviewForm(
            initial={
                "final_last_working_date": (
                    exit_request.proposed_last_working_date
                ),
            }
        )

    return render(
        request,
        "appEmp/review_resignation.html",
        {
            "exit_request": exit_request,
            "form": form,
        },
    )

@login_required
def manager_clearance_queue_view(request):
    pending_approvals = (
        ClearanceApproval.objects
        .filter(
            approval_type="MANAGER_NOC",
            status="PENDING",
            assigned_to=request.user,
            clearance_request__employee__organization=request.current_org,
            clearance_request__status="PENDING",
        )
        .select_related(
            "clearance_request",
            "clearance_request__employee__user",
            "clearance_request__employee__manager__user",
            "clearance_request__employee_exit_request",
        )
        .order_by("created_at")
    )

    return render(
        request,
        "appEmp/manager_clearance_queue.html",
        {
            "pending_approvals": pending_approvals,
        },
    )


@login_required
def manager_clearance_review_view(request, uuid):
    approval = get_object_or_404(
        ClearanceApproval.objects.select_related(
            "clearance_request",
            "clearance_request__employee__user",
            "clearance_request__employee__manager__user",
            "clearance_request__employee_exit_request",
        ),
        uuid=uuid,
        clearance_request__employee__organization=request.current_org,
        approval_type="MANAGER_NOC",
    )

    # Object-level authorization:
    # manager can only review approvals assigned to them.
    if approval.assigned_to_id != request.user.id:
        raise PermissionDenied(
            "You are not authorized to review this clearance."
        )

    if approval.status != "PENDING":
        messages.error(
            request,
            "This Manager NOC has already been reviewed.",
        )
        return redirect(
            "managerClearanceQueue"
        )

    if request.method == "POST":
        form = ClearanceApprovalDecisionForm(
            request.POST
        )

        if form.is_valid():
            try:
                decide_clearance_approval(
                    approval=approval,
                    decided_by=request.user,
                    decision=form.cleaned_data["decision"],
                    remarks=form.cleaned_data["remarks"],
                )

            except ValidationError as exc:
                for error in exc.messages:
                    messages.error(
                        request,
                        error,
                    )

            else:
                if form.cleaned_data["decision"] == "APPROVED":
                    messages.success(
                        request,
                        "Manager NOC approved successfully.",
                    )
                else:
                    messages.success(
                        request,
                        "Manager NOC rejected successfully.",
                    )

                return redirect(
                    "managerClearanceQueue"
                )

    else:
        form = ClearanceApprovalDecisionForm()

    return render(
        request,
        "appEmp/manager_clearance_review.html",
        {
            "approval": approval,
            "form": form,
        },
    )

@login_required
@permission_required(
    "appEmp.review_finance_noc",
    raise_exception=True,
)

def finance_clearance_queue_view(request):
    pending_approvals = (
        ClearanceApproval.objects
        .filter(
            clearance_request__employee__organization=request.current_org,
            approval_type="FINANCE_NOC",
            status="PENDING",
            clearance_request__status="PENDING",
        )
        .select_related(
            "clearance_request",
            "clearance_request__employee__user",
            "clearance_request__employee_exit_request",
        )
        .prefetch_related(
        "clearance_request__approvals"
        )
        .order_by("created_at")
    )

    return render(
        request,
        "appEmp/finance_clearance_queue.html",
        {
            "pending_approvals": pending_approvals,
        },
    )

@login_required
@permission_required(
    "appEmp.review_finance_noc",
    raise_exception=True,
)

def finance_clearance_review_view(request, uuid):
    approval = get_object_or_404(
        ClearanceApproval.objects.select_related(
            "clearance_request",
            "clearance_request__employee__user",
            "clearance_request__employee_exit_request",
        ),
        uuid=uuid,
        clearance_request__employee__organization=request.current_org,
        approval_type="FINANCE_NOC",
    )

    if approval.status != "PENDING":
        messages.error(
            request,
            "This Finance NOC has already been reviewed.",
        )
        return redirect(
            "financeClearanceQueue"
        )

    if request.method == "POST":
        form = ClearanceApprovalDecisionForm(
            request.POST
        )

        if form.is_valid():
            try:
                decide_clearance_approval(
                    approval=approval,
                    decided_by=request.user,
                    decision=form.cleaned_data["decision"],
                    remarks=form.cleaned_data["remarks"],
                )

            except ValidationError as exc:
                for error in exc.messages:
                    messages.error(
                        request,
                        error,
                    )

            else:
                if form.cleaned_data["decision"] == "APPROVED":
                    messages.success(
                        request,
                        "Finance NOC approved successfully.",
                    )
                else:
                    messages.success(
                        request,
                        "Finance NOC rejected successfully.",
                    )

                return redirect(
                    "financeClearanceQueue"
                )

    else:
        form = ClearanceApprovalDecisionForm()

    return render(
        request,
        "appEmp/finance_clearance_review.html",
        {
            "approval": approval,
            "form": form,
        },
    )

@login_required
@permission_required(
    "appEmp.finalize_employee_exit",
    raise_exception=True,
)

def ready_for_finalization_view(request):
    exit_requests = (
        EmployeeExitRequest.objects
        .filter(
            employee__organization=request.current_org,
            status="READY_FOR_FINALIZATION",
        )
        .select_related(
            "employee__user",
            "employee__manager__user",
            "clearance_request",
            "hr_reviewed_by",
        )
        .prefetch_related(
            "clearance_request__approvals",
        )
        .order_by(
            "final_last_working_date",
            "created_at",
        )
    )

    today = timezone.localdate()

    return render(
        request,
        "appEmp/ready_for_finalization.html",
        {
            "exit_requests": exit_requests,
            "today": today,
        },
    )

@login_required
@permission_required(
    "appEmp.finalize_employee_exit",
    raise_exception=True,
)

def finalize_employee_exit_view(request, uuid):
    exit_request = get_object_or_404(
        EmployeeExitRequest.objects.select_related(
            "employee__user",
            "clearance_request",
        ),
        uuid=uuid,
        employee__organization=request.current_org,
    )

    if request.method != "POST":
        raise PermissionDenied(
            "Employee exit finalization must be submitted securely."
        )

    try:
        finalize_employee_exit(
            exit_request=exit_request,
            finalized_by=request.user,
        )

    except ValidationError as exc:
        for error in exc.messages:
            messages.error(
                request,
                error,
            )

    else:
        messages.success(
            request,
            (
                f"Exit finalized successfully for "
                f"{exit_request.employee.user.get_full_name() or exit_request.employee.user.username}."
            ),
        )

    return redirect(
        "readyForFinalization"
    )

@login_required
@permission_required(
    "appEmp.initiate_employee_exit",
    raise_exception=True,
)
def initiate_termination_view(request):

    if request.method == "POST":
        form = TerminationForm(request.POST, org=request.current_org)

        if form.is_valid():
            try:
                exit_request = initiate_termination(
                    employee=form.cleaned_data["employee"],
                    initiated_by=request.user,
                    reason=form.cleaned_data["reason"],
                    final_last_working_date=(
                        form.cleaned_data[
                            "final_last_working_date"
                        ]
                    ),
                )

            except ValidationError as exc:
                for error in exc.messages:
                    messages.error(
                        request,
                        error,
                    )

            else:
                messages.success(
                    request,
                    (
                        "Employee termination initiated successfully. "
                        "Manager and Finance clearances have started."
                    ),
                )

                return redirect(
                    "readyForFinalization"
                )

    else:
        form = TerminationForm(org=request.current_org)

    return render(
        request,
        "appEmp/initiate_termination.html",
        {
            "form": form,
        },
    )


@login_required
@permission_required(
    "appEmp.view_all_clearance_requests",
    raise_exception=True,
)
def all_exit_requests_view(request):
    selected_status = request.GET.get(
        "status",
        ""
    )

    selected_type = request.GET.get(
        "type",
        ""
    )

    exit_requests = (
        EmployeeExitRequest.objects
        .filter(employee__organization=request.current_org)
        .select_related(
            "employee__user",
            "employee__manager__user",
            "initiated_by",
            "hr_reviewed_by",
            "finalized_by",
            "clearance_request",
        )
        .prefetch_related(
            "clearance_request__approvals__assigned_to",
            "clearance_request__approvals__decided_by",
        )
        .order_by("-created_at")
    )

    if selected_status:
        exit_requests = exit_requests.filter(
            status=selected_status
        )

    if selected_type:
        exit_requests = exit_requests.filter(
            exit_type=selected_type
        )

    request_rows = []

    for exit_request in exit_requests:
        manager_approval = None
        finance_approval = None

        if exit_request.clearance_request_id:
            approvals = {
                approval.approval_type: approval
                for approval
                in exit_request.clearance_request.approvals.all()
            }

            manager_approval = approvals.get(
                "MANAGER_NOC"
            )

            finance_approval = approvals.get(
                "FINANCE_NOC"
            )

        request_rows.append({
            "exit_request": exit_request,
            "manager_approval": manager_approval,
            "finance_approval": finance_approval,
        })

    return render(
        request,
        "appEmp/all_exit_requests.html",
        {
            "request_rows": request_rows,
            "selected_status": selected_status,
            "selected_type": selected_type,

            "status_choices": (
                EmployeeExitRequest._meta
                .get_field("status")
                .choices
            ),

            "type_choices": (
                EmployeeExitRequest._meta
                .get_field("exit_type")
                .choices
            ),
        },
    )


@login_required
def holiday_list_view(request):
    today = timezone.localdate()

    try:
        year = int(request.GET.get("year", today.year))
    except (TypeError, ValueError):
        year = today.year

    holiday_type = request.GET.get("type", "")

    holidays = Holiday.objects.filter(
        organization=request.current_org,
        date__year=year
    ).order_by("date")

    if holiday_type in ["MANDATORY", "OPTIONAL"]:
        holidays = holidays.filter(
            holiday_type=holiday_type
        )

    context = {
        "holidays": holidays,
        "year": year,
        "holiday_type": holiday_type,
    }

    return render(
        request,
        "appEmp/holiday_list.html",
        context,
    )

@login_required
@permission_required("appEmp.manage_employees", raise_exception=True) 
def holiday_create_view(request):
    if request.method == "POST":
        form = HolidayForm(request.POST, org=request.current_org)

        if form.is_valid():
            holiday = form.save(commit=False)
            holiday.organization = request.current_org
            holiday.created_by = request.user
            holiday.save()

            messages.success(
                request,
                "Holiday added successfully."
            )

            return redirect("holidayList")

    else:
        form = HolidayForm(org=request.current_org)

    return render(
        request,
        "appEmp/holiday_form.html",
        {
            "form": form,
            "page_title": "Add Holiday",
        },
    )


@login_required
@permission_required("appEmp.manage_employees", raise_exception=True) 
def holiday_edit_view(request, uuid):
    holiday = get_object_or_404(
        Holiday,
        uuid=uuid,
        organization=request.current_org,
    )

    if request.method == "POST":
        form = HolidayForm(
            request.POST,
            instance=holiday,
            org=request.current_org,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Holiday updated successfully."
            )

            return redirect("holidayList")

    else:
        form = HolidayForm(
            instance=holiday,
            org=request.current_org,
        )

    return render(
        request,
        "appEmp/holiday_form.html",
        {
            "form": form,
            "page_title": "Edit Holiday",
            "holiday": holiday,
        },
    )

@login_required
def holiday_year_view(request):
    today = timezone.localdate()

    try:
        year = int(
            request.GET.get("year", today.year)
        )
    except (TypeError, ValueError):
        year = today.year

    months = _build_holiday_year(request.current_org, year)

    default_month = (
        today.month
        if year == today.year
        else 1
    )

    return render(
        request,
        "appEmp/holiday_year.html",
        {
            "year": year,
            "months": months,
            "previous_year": year - 1,
            "next_year": year + 1,
            "default_month": default_month,
        },
    )

@login_required
@permission_required("appEmp.manage_employees", raise_exception=True) 
def holiday_bulk_upload_view(request):
    preview_rows = []
    has_errors = False
    ready_count = 0
    skip_count = 0

    # --------------------------------------------------
    # FINAL IMPORT
    # --------------------------------------------------
    if (
        request.method == "POST"
        and request.POST.get("action") == "confirm_import"
    ):
        import_rows = request.session.get(
            "holiday_import_rows",
            []
        )

        if not import_rows:
            messages.error(
                request,
                "No validated holidays are available for import."
            )
            return redirect("holidayBulkUpload")

        imported_count = 0
        skipped_count = 0

        with transaction.atomic():

            for row in import_rows:
                name = row["name"]
                holiday_date = datetime.strptime(
                    row["date"],
                    "%Y-%m-%d",
                ).date()

                # Safety check in case record was added
                # after preview but before confirmation.
                existing = Holiday.objects.filter(
                    organization=request.current_org,
                    name__iexact=name,
                    date=holiday_date,
                ).exists()

                if existing:
                    skipped_count += 1
                    continue

                Holiday.objects.create(
                    organization=request.current_org,
                    name=name,
                    date=holiday_date,
                    holiday_type=row["holiday_type"],
                    description=row.get(
                        "description",
                        "",
                    ),
                    is_active=True,
                    created_by=request.user,
                )

                imported_count += 1

        request.session.pop(
            "holiday_import_rows",
            None,
        )

        messages.success(
            request,
            f"{imported_count} holiday(s) imported successfully. "
            f"{skipped_count} duplicate(s) skipped."
        )

        return redirect("holidayList")

    # --------------------------------------------------
    # FILE VALIDATION / PREVIEW
    # --------------------------------------------------
    if request.method == "POST":

        form = HolidayBulkUploadForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():

            uploaded_file = form.cleaned_data[
                "file"
            ]

            try:
                rows = []

                # ============================
                # XLSX
                # ============================
                if uploaded_file.name.lower().endswith(
                    ".xlsx"
                ):

                    workbook = load_workbook(
                        uploaded_file,
                        data_only=True,
                    )

                    worksheet = workbook.active

                    for row in worksheet.iter_rows(
                        values_only=True
                    ):
                        rows.append(list(row))

                # ============================
                # CSV
                # ============================
                elif uploaded_file.name.lower().endswith(
                    ".csv"
                ):

                    uploaded_file.seek(0)

                    decoded_file = (
                        uploaded_file
                        .read()
                        .decode("utf-8-sig")
                    )

                    reader = csv.reader(
                        io.StringIO(decoded_file)
                    )

                    rows = list(reader)

                # ============================
                # EMPTY FILE
                # ============================
                if not rows:

                    messages.error(
                        request,
                        "The uploaded file is empty."
                    )

                else:

                    expected_headers = [
                        "Holiday Name",
                        "Date",
                        "Type",
                        "Description",
                    ]

                    headers = [
                        str(value).strip()
                        if value is not None
                        else ""
                        for value in rows[0][:4]
                    ]

                    # ============================
                    # HEADER VALIDATION
                    # ============================
                    if headers != expected_headers:

                        messages.error(
                            request,
                            "Invalid file format. "
                            "Expected columns: Holiday Name, "
                            "Date, Type, Description."
                        )

                    else:

                        valid_import_rows = []

                        # Prevent duplicates inside
                        # the uploaded file itself.
                        seen_upload_rows = set()

                        for row_number, row in enumerate(
                            rows[1:],
                            start=2,
                        ):

                            # Ignore empty Excel rows
                            if not any(
                                value is not None
                                and str(value).strip()
                                for value in row
                            ):
                                continue

                            # -----------------------
                            # Values
                            # -----------------------
                            name = (
                                str(row[0]).strip()
                                if len(row) > 0
                                and row[0] is not None
                                else ""
                            )

                            raw_date = (
                                row[1]
                                if len(row) > 1
                                else None
                            )

                            holiday_type = (
                                str(row[2])
                                .strip()
                                .upper()
                                if len(row) > 2
                                and row[2] is not None
                                else ""
                            )

                            description = (
                                str(row[3]).strip()
                                if len(row) > 3
                                and row[3] is not None
                                else ""
                            )

                            errors = []
                            warnings = []

                            holiday_date = None

                            # ============================
                            # NAME
                            # ============================
                            if not name:
                                errors.append(
                                    "Holiday name is required."
                                )

                            # ============================
                            # DATE
                            # ============================
                            if isinstance(
                                raw_date,
                                datetime,
                            ):
                                holiday_date = (
                                    raw_date.date()
                                )

                            elif isinstance(
                                raw_date,
                                date,
                            ):
                                holiday_date = raw_date

                            elif raw_date:

                                raw_date_string = str(
                                    raw_date
                                ).strip()

                                accepted_formats = [
                                    "%Y-%m-%d",
                                    "%d-%m-%Y",
                                    "%d/%m/%Y",
                                ]

                                for date_format in (
                                    accepted_formats
                                ):
                                    try:

                                        holiday_date = (
                                            datetime.strptime(
                                                raw_date_string,
                                                date_format,
                                            ).date()
                                        )

                                        break

                                    except ValueError:
                                        continue

                            if not holiday_date:
                                errors.append(
                                    "Invalid date."
                                )

                            # ============================
                            # TYPE
                            # ============================
                            if holiday_type not in [
                                "MANDATORY",
                                "OPTIONAL",
                            ]:
                                errors.append(
                                    "Type must be MANDATORY "
                                    "or OPTIONAL."
                                )

                            # ============================
                            # DUPLICATE CHECK
                            # ============================
                            is_duplicate = False

                            if (
                                name
                                and holiday_date
                                and not errors
                            ):

                                duplicate_key = (
                                    name.lower(),
                                    holiday_date.isoformat(),
                                )

                                # Duplicate inside Excel
                                if duplicate_key in (
                                    seen_upload_rows
                                ):
                                    is_duplicate = True

                                    warnings.append(
                                        "Duplicate inside uploaded "
                                        "file — will be skipped."
                                    )

                                else:
                                    seen_upload_rows.add(
                                        duplicate_key
                                    )

                                    # Duplicate already DB
                                    if Holiday.objects.filter(
                                        organization=request.current_org,
                                        name__iexact=name,
                                        date=holiday_date,
                                    ).exists():

                                        is_duplicate = True

                                        warnings.append(
                                            "Holiday already exists "
                                            "— will be skipped."
                                        )

                            # ============================
                            # STATUS
                            # ============================
                            if errors:
                                status = "ERROR"
                                has_errors = True

                            elif is_duplicate:
                                status = "SKIP"
                                skip_count += 1

                            else:
                                status = "READY"
                                ready_count += 1

                                valid_import_rows.append({
                                    "name": name,
                                    "date": (
                                        holiday_date
                                        .isoformat()
                                    ),
                                    "holiday_type": (
                                        holiday_type
                                    ),
                                    "description": (
                                        description
                                    ),
                                })

                            preview_rows.append({
                                "row_number": row_number,
                                "name": name,
                                "date": holiday_date,
                                "holiday_type": (
                                    holiday_type
                                ),
                                "description": description,
                                "errors": errors,
                                "warnings": warnings,
                                "status": status,
                            })

                        # Invalid row means we don't
                        # allow confirmation.
                        if has_errors:
                            request.session.pop(
                                "holiday_import_rows",
                                None,
                            )

                        else:
                            request.session[
                                "holiday_import_rows"
                            ] = valid_import_rows

            except Exception as exc:

                request.session.pop(
                    "holiday_import_rows",
                    None,
                )

                messages.error(
                    request,
                    f"Could not read the uploaded file: {exc}"
                )

    else:
        form = HolidayBulkUploadForm()

    return render(
        request,
        "appEmp/holiday_bulk_upload.html",
        {
            "form": form,
            "preview_rows": preview_rows,
            "has_errors": has_errors,
            "ready_count": ready_count,
            "skip_count": skip_count,
        },
    )

@login_required
def work_schedule_list_view(request):
    schedules = WorkSchedule.objects.filter(
        organization=request.current_org
    ).order_by("name")

    return render(
        request,
        "appEmp/work_schedule_list.html",
        {
            "schedules": schedules,
        },
    )

@login_required
@permission_required("appEmp.manage_employees", raise_exception=True) 
def work_schedule_create_view(request):
    if request.method == "POST":
        form = WorkScheduleForm(request.POST, org=request.current_org)

        if form.is_valid():
            schedule = form.save(commit=False)
            schedule.organization = request.current_org
            schedule.save()

            messages.success(
                request,
                "Work schedule created successfully."
            )

            return redirect("workScheduleList")

    else:
        form = WorkScheduleForm(org=request.current_org)

    return render(
        request,
        "appEmp/work_schedule_form.html",
        {
            "form": form,
            "page_title": "Add Work Schedule",
        },
    )

@login_required
@permission_required("appEmp.manage_employees", raise_exception=True) 
def work_schedule_edit_view(request, uuid):
    schedule = get_object_or_404(
        WorkSchedule,
        uuid=uuid,
        organization=request.current_org,
    )

    if request.method == "POST":
        form = WorkScheduleForm(
            request.POST,
            instance=schedule,
            org=request.current_org,
        )

        if form.is_valid():
            form.save()

            messages.success(
                request,
                "Work schedule updated successfully."
            )

            return redirect("workScheduleList")

    else:
        form = WorkScheduleForm(
            instance=schedule,
            org=request.current_org,
        )

    return render(
        request,
        "appEmp/work_schedule_form.html",
        {
            "form": form,
            "page_title": "Edit Work Schedule",
            "schedule": schedule,
        },
    )

@login_required
def optional_holiday_apply_view(request):
    employee = get_object_or_404(
        empProfile.objects.select_related(
            "user",
            "manager__user",
        ),
        user=request.user,
    )

    if request.method == "POST":
        form = OptionalHolidayRequestForm(
            request.POST,
            employee=employee,
        )

        if form.is_valid():
            optional_request = form.save(
                commit=False
            )

            optional_request.employee = employee
            optional_request.status = "PENDING"

            optional_request.save()

            messages.success(
                request,
                (
                    "Optional holiday request "
                    "submitted successfully."
                ),
            )

            return redirect(
                "optionalHolidayApply"
            )

    else:
        form = OptionalHolidayRequestForm(
            employee=employee
        )

    requests = (
        OptionalHolidayRequest.objects
        .filter(
            employee=employee
        )
        .select_related(
            "holiday",
            "reviewed_by",
        )
        .order_by(
            "-holiday__date"
        )
    )

    return render(
        request,
        "appEmp/optional_holiday_apply.html",
        {
            "form": form,
            "employee": employee,
            "optional_requests": requests,
        },
    )

@login_required
def pending_optional_holiday_requests_view(request):
    if not can_review_leave(request.user):
        messages.error(
            request,
            "You don't have permission to review optional holiday requests."
        )
        return redirect("dashboard")

    requests = (
        OptionalHolidayRequest.objects
        .filter(
            employee__organization=request.current_org,
            status="PENDING",
        )
        .select_related(
            "employee__user",
            "employee__manager__user",
            "holiday",
        )
        .order_by("holiday__date")
    )

    return render(
        request,
        "appEmp/pending_optional_holiday_requests.html",
        {
            "optional_requests": requests,
        },
    )

@login_required
def review_optional_holiday_request_view(request, uuid):
    if not can_review_leave(request.user):
        messages.error(
            request,
            "You don't have permission to review this request."
        )
        return redirect("dashboard")

    optional_request = get_object_or_404(
        OptionalHolidayRequest.objects.select_related(
            "employee__user",
            "holiday",
        ),
        uuid=uuid,
        employee__organization=request.current_org,
    )

    if optional_request.status != "PENDING":
        messages.info(
            request,
            "This request has already been reviewed."
        )
        return redirect(
            "pendingOptionalHolidayRequests"
        )

    if request.method == "POST":
        action = request.POST.get("action")

        if action not in ["approve", "reject"]:
            messages.error(
                request,
                "Invalid review action."
            )
            return redirect(
                "pendingOptionalHolidayRequests"
            )

        optional_request.status = (
            "APPROVED"
            if action == "approve"
            else "REJECTED"
        )

        optional_request.reviewed_by = request.user
        optional_request.reviewed_at = timezone.now()

        optional_request.save(
            update_fields=[
                "status",
                "reviewed_by",
                "reviewed_at",
                "updated_at",
            ]
        )

        messages.success(
            request,
            (
                f"Optional holiday request "
                f"{optional_request.status.lower()} successfully."
            )
        )

    return redirect(
        "pendingOptionalHolidayRequests"
    )



@login_required
def upload_document(request):
    employee = empProfile.objects.filter(user=request.user).first()
    if employee is None:
        messages.error(request, "Your account has no employee profile.")
        return redirect("dashboard")
    can_upload_for_others = request.user.has_perm("appEmp.manage_employees")

    FormClass = HrDocumentUploadForm if can_upload_for_others else empDocumentForm

    if request.method == "POST":
        form = FormClass(request.POST, request.FILES, org=request.current_org)
        if form.is_valid():
            doc = form.save(commit=False)
            doc.employee = form.cleaned_data["employee"] if can_upload_for_others else employee
            doc.save()
            _add_compression_message(request, form)
            return redirect("upload_document")
    else:
        form = FormClass(org=request.current_org)

    documents = employee.documents.all()

    return render(request, "appEmp/upload_document.html", {
        "form": form,
        "documents": documents,
        "can_upload_for_others": can_upload_for_others,
    })

@login_required
@permission_required("appEmp.manage_employees", raise_exception=True)
def hr_document_list(request):
    documents = empDocument.objects.select_related(
        "employee__user", "document_type"
    ).filter(employee__organization=request.current_org)

    selected_type = request.GET.get("document_type", "")
    selected_status = request.GET.get("is_verified", "")

    if selected_type:
        documents = documents.filter(document_type_id=selected_type)

    if selected_status in ("true", "false"):
        documents = documents.filter(is_verified=(selected_status == "true"))

    document_types = DocumentTypeMaster.objects.filter(
        organization=request.current_org, is_active=True
    )

    return render(request, "appEmp/hr_document_list.html", {
        "documents": documents,
        "document_types": document_types,
        "selected_type": selected_type,
        "selected_status": selected_status,
    })


@login_required
@permission_required("appEmp.manage_employees", raise_exception=True)
def hr_verify_document(request, doc_id):
    document = get_object_or_404(
        empDocument,
        id=doc_id,
        employee__organization=request.current_org,
    )

    if request.method == "POST":
        document.is_verified = True
        document.is_rejected = False
        document.rejection_reason = None
        document.reviewed_by = request.user
        document.reviewed_at = timezone.now()
        document.save()

        messages.success(request, "Document verified successfully.")

    return redirect("hr_document_list")


@login_required
@permission_required("appEmp.manage_employees", raise_exception=True)
def hr_reject_document(request, doc_id):
    document = get_object_or_404(
        empDocument,
        id=doc_id,
        employee__organization=request.current_org,
    )

    if request.method == "POST":
        document.is_verified = False
        document.is_rejected = True
        document.rejection_reason = request.POST.get("rejection_reason", "").strip() or None
        document.reviewed_by = request.user
        document.reviewed_at = timezone.now()
        document.save()

        messages.info(request, "Document rejected.")

    return redirect("hr_document_list")


@login_required
def profile_document_upload(request, uuid):
    profile = get_object_or_404(
        empProfile,
        uuid=uuid,
        organization=request.current_org,
    )

    is_self = hasattr(request.user, "empprofile") and request.user.empprofile.id == profile.id
    can_manage = request.user.has_perm("appEmp.manage_employees")

    if not (is_self or can_manage):
        raise PermissionDenied

    if request.method == "POST":
        form = empDocumentForm(request.POST, request.FILES, org=request.current_org)
        if form.is_valid():
            doc = form.save(commit=False)
            doc.employee = profile
            doc.save()
            _add_compression_message(request, form)
            messages.success(request, "Document uploaded successfully.")
            messages.success(request, "Document uploaded successfully.")
        else:
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")

    return redirect("editProfile", uuid=profile.uuid)


@login_required
def attendance_location_view(request, uuid):
    if not user_has_permission(request.user, "manage_attendance"):
        messages.error(
            request,
            "You don't have permission to do that."
        )
        return redirect("dashboard")

    attendance = get_object_or_404(
        Attendance.objects.select_related("employee__user"),
        uuid=uuid,
        employee__organization=request.current_org,
    )

    has_location = (
        attendance.check_in_latitude is not None
        and attendance.check_in_longitude is not None
    )

    has_checkout_location = (
        attendance.check_out_latitude is not None
        and attendance.check_out_longitude is not None
    )

    return render(
        request,
        "appEmp/attendance_location.html",
        {
            "attendance": attendance,
            "has_location": has_location,
            "has_checkout_location": has_checkout_location,
        },
    )

@csrf_exempt
def whatsapp_webhook(request):
    if request.method == 'GET':
        mode = request.GET.get('hub.mode')
        token = request.GET.get('hub.verify_token')
        challenge = request.GET.get('hub.challenge')

        if mode == 'subscribe' and token == settings.WHATSAPP_VERIFY_TOKEN:
            return HttpResponse(challenge, status=200)
        return HttpResponse('Verification failed', status=403)

    if request.method == 'POST':
        data = json.loads(request.body)

        try:
            entry = data['entry'][0]
            changes = entry['changes'][0]['value']

            if 'messages' not in changes:
                return JsonResponse({'status': 'ignored'}, status=200)

            message = changes['messages'][0]
            contact = changes['contacts'][0]

            wa_message_id = message['id']
            sender_wa_id = message['from']
            sender_name = contact.get('profile', {}).get('name', '')
            message_body = message.get('text', {}).get('body', '')

            category = classify_message(message_body)

            ticket, created = WhatsAppTicket.objects.get_or_create(
                wa_message_id=wa_message_id,
                defaults={
                    'sender_wa_id': sender_wa_id,
                    'sender_name': sender_name,
                    'message_body': message_body,
                    'category': category,
                }
            )

            if created:
                reply_text = None

                if category == "leave":
                    employee = find_employee_by_phone(sender_wa_id)
                    if employee:
                        reply_text = (
                            get_leave_balance_reply(employee)
                            if category_enabled(employee, category)
                            else NOT_ENABLED_REPLY
                        )
                        ticket.status = "auto_resolved"
                        ticket.save(update_fields=["status"])

                elif category == "attendance":
                    employee = find_employee_by_phone(sender_wa_id)
                    if employee:
                        reply_text = (
                            get_attendance_reply(employee)
                            if category_enabled(employee, category)
                            else NOT_ENABLED_REPLY
                        )
                        ticket.status = "auto_resolved"
                        ticket.save(update_fields=["status"])

                elif category == "payroll":
                    employee = find_employee_by_phone(sender_wa_id)
                    if employee:
                        reply_text = (
                            get_payroll_reply(employee)
                            if category_enabled(employee, category)
                            else NOT_ENABLED_REPLY
                        )
                        ticket.status = "auto_resolved"
                        ticket.save(update_fields=["status"])

                if not reply_text:
                    reply_text = f"Thanks {sender_name or ''}, we've logged your message as ticket #{ticket.id}. Our HR team will get back to you."

                send_whatsapp_message(sender_wa_id, reply_text)

        except (KeyError, IndexError):
            pass

        return JsonResponse({'status': 'ok'}, status=200)

def _bcas_pass_status_counts(passes_qs):
    """
    Computes stat-card counts in Python since status is a derived
    property, not a DB field. Cheap enough for typical pass volumes;
    revisit with DB-level annotation if this ever needs to scale up.
    """
    counts = {
        "total": 0, "active": 0, "expiring_30d": 0,
        "police_pending": 0, "expired": 0, "suspended": 0,
    }
    for bcas_pass in passes_qs:
        counts["total"] += 1
        status = bcas_pass.status
        if status == "ACTIVE":
            counts["active"] += 1
            if bcas_pass.is_expiring_soon:
                counts["expiring_30d"] += 1
        elif status == "EXPIRED":
            counts["expired"] += 1
        elif status == "SUSPENDED":
            counts["suspended"] += 1
        if bcas_pass.police_verification_pending:
            counts["police_pending"] += 1
    return counts


@login_required
def bcas_pass_dashboard_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to view BCAS passes.")
        return redirect("dashboard")

    passes = (
        BCASPass.objects
        .select_related("employee__user", "airport")
        .filter(employee__organization=request.current_org)
    )

    # ── Filters ──────────────────────────────────────────────
    pass_type = request.GET.get("pass_type", "")
    status_filter = request.GET.get("status", "")
    state_filter = request.GET.get("state", "")
    search = request.GET.get("search", "").strip()

    if pass_type:
        passes = passes.filter(pass_type=pass_type)

    if state_filter:
        passes = passes.filter(airport__state=state_filter)

    if search:
        passes = passes.filter(
            Q(employee__user__first_name__icontains=search)
            | Q(employee__user__last_name__icontains=search)
            | Q(uuid__icontains=search)
        )

    # Compute counts BEFORE the status filter, so cards reflect the
    # full filtered-by-other-fields set, not the status-narrowed set.
    stat_counts = _bcas_pass_status_counts(passes)

    if status_filter:
        passes = [p for p in passes if p.status == status_filter]
    else:
        passes = list(passes)

    passes.sort(key=lambda p: p.created_at, reverse=True)

    states = (
        Airport.objects
        .filter(is_active=True)
        .values_list("state", flat=True)
        .distinct()
        .order_by("state")
    )

    # ── State-wise summary ──────────────────────────────────
    state_summary = {}
    for bcas_pass in BCASPass.objects.select_related("airport").filter(
        employee__organization=request.current_org
    ):
        state = bcas_pass.airport.state
        state_summary.setdefault(state, {"total": 0, "active": 0})
        state_summary[state]["total"] += 1
        if bcas_pass.status == "ACTIVE":
            state_summary[state]["active"] += 1

    return render(
        request,
        "appEmp/bcas_pass_dashboard.html",
        {
            "passes": passes,
            "stat_counts": stat_counts,
            "states": states,
            "state_summary": state_summary,
            "pass_type_choices": BCASPass._meta.get_field("pass_type").choices,
            "selected_pass_type": pass_type,
            "selected_status": status_filter,
            "selected_state": state_filter,
            "search": search,
            "form": BCASPassForm(org=request.current_org),
        },
    )


@login_required
def bcas_pass_issue_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to issue BCAS passes.")
        return redirect("dashboard")

    if request.method == "POST":
        form = BCASPassForm(request.POST, org=request.current_org)
        if form.is_valid():
            bcas_pass = form.save(commit=False)
            bcas_pass.created_by = request.user
            bcas_pass.save()
            messages.success(
                request,
                f"BCAS pass issued for {bcas_pass.employee}."
            )
        else:
            messages.error(request, "Please correct the errors in the form.")

    return redirect("bcasPassDashboard")


@login_required
def bcas_pass_status_update_view(request, uuid):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to update BCAS passes.")
        return redirect("dashboard")

    bcas_pass = get_object_or_404(
        BCASPass,
        uuid=uuid,
        employee__organization=request.current_org,
    )

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "reactivate":
            bcas_pass.manual_status = None
            bcas_pass.save(update_fields=["manual_status", "updated_at"])
            messages.success(request, f"Pass reactivated for {bcas_pass.employee}.")
        else:
            form = BCASPassStatusForm(request.POST, instance=bcas_pass)
            if form.is_valid():
                form.save()
                messages.success(
                    request,
                    f"Pass status updated for {bcas_pass.employee}."
                )
            else:
                messages.error(request, "Please correct the errors in the form.")

    return redirect("bcasPassDashboard")


@login_required
def bcas_pass_export_csv_view(request):
    if not user_has_permission(request.user, "manage_employees"):
        messages.error(request, "You don't have permission to export BCAS passes.")
        return redirect("dashboard")

    passes = BCASPass.objects.select_related(
        "employee__user", "airport"
    ).filter(employee__organization=request.current_org)

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="bcas_passes.csv"'

    writer = csv.writer(response)
    writer.writerow([
        "Employee", "Pass Type", "Airport", "State", "Issue Date",
        "Expiry Date", "Access Zones", "Issuing Authority", "Status",
        "Police Verification Pending",
    ])

    for bcas_pass in passes:
        writer.writerow([
            str(bcas_pass.employee),
            bcas_pass.get_pass_type_display(),
            bcas_pass.airport.name,
            bcas_pass.airport.state,
            bcas_pass.issue_date,
            bcas_pass.expiry_date,
            bcas_pass.access_zones,
            bcas_pass.issuing_authority,
            bcas_pass.status,
            "Yes" if bcas_pass.police_verification_pending else "No",
        ])

    return response

def _mandatory_holiday_count(org, year, month):
    month_start = date(year, month, 1)
    month_end = date(year, month, calendar.monthrange(year, month)[1])
    return Holiday.objects.filter(
        organization=org,
        is_active=True, holiday_type="MANDATORY",
        date__gte=month_start, date__lte=month_end,
    ).count()


@login_required
def wage_register_bulk_view(request, year, month):
    if not user_has_permission(request.user, "manage_salary"):
        messages.error(request, "You don't have permission to do this.")
        return redirect("dashboard")

    wage_month = date(year, month, 1)
    daily_wage_salaries = Salary.objects.filter(
        is_active=True, wage_type="DAILY",
        employee__organization=request.current_org,
    )
    project_ctx = project_filter_context(request)
    daily_wage_salaries = apply_project_filter(
        daily_wage_salaries,
        project_ctx["project_filter_selected"],
        path="employee__project",
    )
    daily_wage_salaries = daily_wage_salaries.select_related(
        "employee", "employee__user"
    ).order_by("employee__user__first_name", "employee__user__last_name", "pk")

    existing_entries = {
        e.salary_id: e
        for e in WageRegisterEntry.objects.filter(
            salary__in=daily_wage_salaries, wage_month=wage_month
        )
    }

    if request.method == "POST":
        formset = WageRegisterFormSet(request.POST)
        if formset.is_valid():
            with transaction.atomic():
                for form in formset:
                    cd = form.cleaned_data
                    salary = get_object_or_404(
                        Salary,
                        pk=cd["salary_id"],
                        employee__organization=request.current_org,
                    )
                    WageRegisterEntry.objects.update_or_create(
                        salary=salary,
                        wage_month=wage_month,
                        defaults={
                            "rate_override": cd.get("rate_override"),
                            "national_holidays_in_month": cd.get("national_holidays_in_month") or 0,
                            "days_worked_override": cd.get("days_worked_override"),
                            "ot_hours_override": cd.get("ot_hours_override"),
                            "mode_of_payment": cd.get("mode_of_payment") or "",
                            "payment_date": cd.get("payment_date"),
                            "created_by": request.user,
                        },
                    )
            messages.success(
                request, f"Wage register saved for {wage_month.strftime('%B %Y')}."
            )
            return redirect("wageRegisterBulk", year=year, month=month)
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        default_nh = _mandatory_holiday_count(request.current_org, year, month)
        initial = []
        for salary in daily_wage_salaries:
            existing = existing_entries.get(salary.pk)
            initial.append({
                "salary_id": salary.pk,
                "rate_override": existing.rate_override if existing else None,
                "national_holidays_in_month": (
                    existing.national_holidays_in_month if existing else default_nh
                ),
                "days_worked_override": existing.days_worked_override if existing else None,
                "ot_hours_override": existing.ot_hours_override if existing else None,
                "mode_of_payment": existing.mode_of_payment if existing else "",
                "payment_date": existing.payment_date if existing else None,
            })
        formset = WageRegisterFormSet(initial=initial)

    rows = []
    for form, salary in zip(formset, daily_wage_salaries):
        existing = existing_entries.get(salary.pk)
        preview = existing or WageRegisterEntry(salary=salary, wage_month=wage_month)
        rows.append({"form": form, "salary": salary, "preview": preview})

    totals = {
        "gross": sum((r["preview"].gross_total for r in rows), Decimal("0")),
        "deductions": sum((r["preview"].total_deduction for r in rows), Decimal("0")),
        "net": sum((r["preview"].net_payment for r in rows), Decimal("0")),
    }

    return render(request, "appEmp/wageRegisterBulk.html", {
        "formset": formset,
        "rows": rows,
        "wage_month": wage_month,
        "year": year,
        "month": month,
        "totals": totals,
        **project_ctx,
    })


def _profile_payroll_estimate(employee, salary):
    """This month's payroll result for the profile salary card (None if unavailable)."""
    if salary is None:
        return None
    try:
        from .payroll_service import calculate_employee_payroll
        today = timezone.localdate()
        return calculate_employee_payroll(employee, today.year, today.month)
    except Exception:
        import logging
        logging.getLogger(__name__).exception(
            "Profile payroll estimate failed for employee %s", employee.pk
        )
        return None
