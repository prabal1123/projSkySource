"""Read-only answers for Ask HR. Everything is scoped to the logged-in employee."""
import logging
import re
import uuid
from decimal import Decimal
from datetime import date, timedelta
from types import SimpleNamespace

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from app_organizations.entitlements import org_modules
from app_projects.models import Action, Project

from app_biometric.models import BiometricIdentity, PunchLog

from app_organizations.modules import MODULES
from app_organizations.utils import get_user_membership

from . import ask_hr_ai
from .forms import LeaveRequestForm
from .models import ShiftMaster, WorkSchedule
from .views import can_review_leave, user_has_permission
from .models import (
    ATTENDANCE_STATUS_CHOICES, Attendance, Holiday, LeaveBalance, LeaveRequest,
    EmployeeExitRequest, PayrollRecord, empProfile,
)


def leave_balance(emp):
    rows = LeaveBalance.objects.filter(
        employee=emp,
        year=timezone.localdate().year,
        leave_type__organization=emp.organization,
        leave_type__is_active=True,
    ).select_related("leave_type")
    if not rows:
        return "No leave has been assigned to you for this year."
    return "\n".join(
        f"{r.leave_type.name}: {float(r.available_balance):g} days left" for r in rows
    )


def leave_status(emp):
    rows = LeaveRequest.objects.filter(employee=emp).select_related("leave_type")
    rows = rows.order_by("-created_at")[:3]
    if not rows:
        return "You have no leave requests yet."
    return "\n".join(
        f"{r.leave_type.name}, {r.start_date:%d %b %Y} to {r.end_date:%d %b %Y}: "
        f"{r.get_status_display()}"
        for r in rows
    )


def next_holiday(emp):
    h = Holiday.objects.filter(
        organization=emp.organization,
        is_active=True,
        date__gte=timezone.localdate(),
    ).order_by("date").first()
    if not h:
        return "No upcoming holiday has been added."
    return f"{h.name} on {h.date:%A, %d %b %Y} ({h.get_holiday_type_display()})"


def _day_times(emp, start, end):
    """Punch times per date, from app check-ins and biometric punches."""
    days = {}
    for a in Attendance.objects.filter(employee=emp, date__range=(start, end)):
        for t in (a.check_in, a.check_out):
            if t:
                days.setdefault(a.date, []).append(timezone.localtime(t))
    codes = BiometricIdentity.objects.filter(
        employee=emp, organization=emp.organization
    ).values_list("device_code", flat=True)
    punches = PunchLog.objects.filter(
        organization=emp.organization,
        employee_code__in=list(codes),
        punch_time__date__range=(start, end),
    )
    for p in punches:
        t = timezone.localtime(p.punch_time)
        days.setdefault(t.date(), []).append(t)
    return {d: sorted(v) for d, v in days.items()}


def _single(times):
    return (times[-1] - times[0]).total_seconds() < 60


SHIFT_WINDOW = timedelta(hours=14)


def _sessions(emp, start, end):
    """Group punches into shifts, so a night shift is not split by date."""
    days = _day_times(emp, start - timedelta(days=7), end)
    sessions = []
    for t in sorted(t for times in days.values() for t in times):
        if sessions and t - sessions[-1][0] <= SHIFT_WINDOW:
            sessions[-1].append(t)
        else:
            sessions.append([t])
    return [x for x in sessions if x[0].date() >= start]


def today_punch(emp):
    now = timezone.localtime()
    sessions = _sessions(emp, now.date() - timedelta(days=1), now.date())
    last = sessions[-1] if sessions else None
    if not last or (last[-1].date() < now.date() and now - last[0] > SHIFT_WINDOW):
        return "No punch is recorded for you today."
    if _single(last):
        return f"First punch: {last[0]:%d %b %H:%M}. No punch out yet."
    return f"First punch: {last[0]:%d %b %H:%M}\nLast punch: {last[-1]:%d %b %H:%M}"


def month_attendance(emp):
    today = timezone.localdate()
    start = today.replace(day=1)
    worked = {x[0].date() for x in _sessions(emp, start, today)}
    lines = [f"Days with a punch this month: {len(worked)}"]
    records = list(Attendance.objects.filter(employee=emp, date__range=(start, today)))
    for code, label in ATTENDANCE_STATUS_CHOICES:
        n = sum(1 for r in records if r.status == code)
        if n:
            lines.append(f"Marked {label}: {n}")
    return "\n".join(lines)


def missing_punch(emp):
    now = timezone.localtime()
    sessions = _sessions(emp, now.date().replace(day=1), now.date())
    missing = [x[0] for x in sessions if _single(x) and now - x[0] > SHIFT_WINDOW]
    if not missing:
        return "No shift with only one punch this month."
    return "Only one punch on: " + ", ".join(f"{d:%d %b}" for d in missing)


PROMPTS = {
    "leave_balance": ("What is my leave balance?", leave_balance),
    "leave_status": ("What is the status of my leave?", leave_status),
    "next_holiday": ("When is the next holiday?", next_holiday),
    "today_punch": ("What are my punch times today?", today_punch),
    "month_attendance": ("How is my attendance this month?", month_attendance),
    "missing_punch": ("Do I have a missing punch?", missing_punch),
}


def _name(e):
    return e.user.get_full_name() or e.user.username


def _assigned(emp, model):
    for f in emp._meta.fields:
        if f.related_model is model and getattr(emp, f.name):
            return getattr(emp, f.name)
    return model.objects.filter(
        organization=emp.organization, is_default=True, is_active=True
    ).first()


def my_shift(emp):
    lines = []
    shift = _assigned(emp, ShiftMaster)
    if shift:
        lines.append(f"Shift: {shift.name}, {shift.start_time:%H:%M} to {shift.end_time:%H:%M}")
    week = _assigned(emp, WorkSchedule)
    if week:
        days = "monday tuesday wednesday thursday friday saturday sunday".split()
        off = [d.title() for d in days if not getattr(week, d)]
        lines.append("Weekly off: " + (", ".join(off) or "none"))
    return "\n".join(lines) or "No shift or work schedule is set for you."


def my_manager(emp):
    if not emp.manager:
        return "No manager is assigned to you."
    return f"Your manager is {_name(emp.manager)}."


def my_documents(emp):
    lines = []
    for d in emp.documents.select_related("document_type").order_by("-uploaded_at")[:10]:
        if d.is_rejected:
            state = "Rejected" + (f" ({d.rejection_reason})" if d.rejection_reason else "")
        else:
            state = "Verified" if d.is_verified else "Waiting for HR"
        lines.append(f"{d.document_type.name}: {state}")
    return "\n".join(lines) or "You have not uploaded any documents."


def my_bcas(emp):
    p = emp.bcas_passes.filter(organization=emp.organization).order_by("-expiry_date").first()
    if not p:
        return "No BCAS pass is recorded for you."
    left = (p.expiry_date - timezone.localdate()).days
    when = f"{left} days left" if left >= 0 else "expired"
    status = f"\nStatus: {p.get_manual_status_display()}" if p.manual_status else ""
    return f"{p.get_pass_type_display()} expires on {p.expiry_date:%d %b %Y} ({when}).{status}"


def _payslip(emp):
    return emp.payroll_records.filter(
        organization=emp.organization, is_locked=True
    ).order_by("-year", "-month").first()


def payslip(emp):
    r = _payslip(emp)
    if not r:
        return "No finalised payslip is available yet."
    paid = f" Payment date: {r.payment_date:%d %b %Y}." if r.payment_date else ""
    return f"Latest payslip: {date(r.year, r.month, 1):%B %Y}.{paid}\nOpen My Payslips to download it."


def salary_cut(emp):
    r = _payslip(emp)
    if not r:
        return "No finalised payslip is available yet."
    return (f"{date(r.year, r.month, 1):%B %Y}\n"
            f"Loss-of-pay days: {float(r.lop_days):g}\n"
            f"Absent days: {float(r.absent_days):g}\n"
            f"Unpaid leave days: {float(r.unpaid_leave_days):g}\n"
            "For PF, tax and other amounts, open My Payslips.")


def _team(emp, **filters):
    rows = LeaveRequest.objects.filter(employee__organization=emp.organization, **filters)
    if not (getattr(emp, "is_owner", False) or can_review_leave(emp.user)):
        if emp.pk is None or not empProfile.objects.filter(manager=emp).exists():
            return None
        rows = rows.filter(employee__manager=emp)
    return rows.select_related("employee__user", "leave_type").order_by("start_date")


def _team_text(rows, empty):
    if rows is None:
        return "This is only for managers and HR."
    lines = [f"{_name(r.employee)}: {r.leave_type.name}, {r.start_date:%d %b} to {r.end_date:%d %b}"
             for r in rows[:10]]
    total = rows.count()
    if total > 10:
        lines.append(f"and {total - 10} more")
    return "\n".join(lines) or empty


def team_on_leave(emp):
    today = timezone.localdate()
    rows = _team(emp, status="APPROVED", start_date__lte=today, end_date__gte=today)
    return _team_text(rows, "Nobody is on approved leave today.")


def team_pending(emp):
    return _team_text(_team(emp, status="PENDING"), "No leave requests are waiting.")


def bcas_expiring(emp):
    today = timezone.localdate()
    rows = (empProfile.objects.filter(organization=emp.organization, is_active=True)
            .annotate(pass_expiry=Max(
                "bcas_passes__expiry_date",
                filter=Q(bcas_passes__organization=emp.organization)))
            .filter(pass_expiry__lte=today + timedelta(days=30))
            .select_related("user")
            .order_by("pass_expiry"))
    lines = [f"{_name(e)}: {e.pass_expiry:%d %b %Y}" + (" (expired)" if e.pass_expiry < today else "")
             for e in rows[:10]]
    total = rows.count()
    if total > 10:
        lines.append(f"and {total - 10} more")
    return "\n".join(lines) or "No BCAS passes expire in the next 30 days."


def _listed(lines, total):
    if total > len(lines):
        lines.append(f"and {total - len(lines)} more")
    return lines


def today_attendance(emp, day=None):
    day = day or timezone.localdate()
    rows = Attendance.objects.filter(
        employee__organization=emp.organization, date=day
    ).select_related("employee__user")
    present = rows.filter(status__in=["PRESENT", "LATE", "HALF_DAY"]).count()
    active = empProfile.objects.filter(organization=emp.organization, is_active=True).count()
    lines = [f"Attendance for {day:%d %b %Y} ({active} active employees)",
             f"Present: {present} (includes late and half day)"]
    for code, label in (("ABSENT", "Absent"), ("LATE", "Late")):
        group = rows.filter(status=code)
        total = group.count()
        lines.append(f"{label}: {total}")
        lines += _listed([f"- {_name(r.employee)}" for r in group[:10]], total)
    return "\n".join(lines)


def pending_documents(emp):
    waiting = Q(documents__is_verified=False, documents__is_rejected=False)
    rows = (empProfile.objects.filter(organization=emp.organization, is_active=True)
            .annotate(waiting=Count("documents", filter=waiting))
            .filter(waiting__gt=0)
            .select_related("user")
            .order_by("-waiting", "pk"))
    lines = [f"{_name(e)}: {e.waiting} waiting" for e in rows[:10]]
    return "\n".join(_listed(lines, rows.count())) or "No documents are waiting for verification."


def resignations(emp):
    rows = EmployeeExitRequest.objects.filter(
        employee__organization=emp.organization,
        exit_type="RESIGNATION",
        status__in=["SUBMITTED", "CLEARANCE_IN_PROGRESS", "READY_FOR_FINALIZATION"],
    ).select_related("employee__user").order_by("pk")
    lines = []
    for r in rows[:10]:
        last = r.final_last_working_date or r.proposed_last_working_date
        until = f", last day {last:%d %b %Y}" if last else ""
        lines.append(f"{_name(r.employee)}: {r.get_status_display()}{until}")
    return "\n".join(_listed(lines, rows.count())) or "No open resignations."


def headcount(emp):
    people = empProfile.objects.filter(organization=emp.organization)
    active = people.filter(is_active=True).count()
    return f"Active employees: {active}\nInactive: {people.count() - active}"


def new_joiners(emp, start=None, end=None):
    end = end or timezone.localdate()
    start = start or end.replace(day=1)
    rows = empProfile.objects.filter(
        organization=emp.organization, date_hired__range=(start, end)
    ).select_related("user").order_by("date_hired", "pk")
    total = rows.count()
    if not total:
        return f"No one joined between {start:%d %b} and {end:%d %b %Y}."
    lines = [f"{_name(e)}: {e.date_hired:%d %b %Y}" for e in rows[:10]]
    return "\n".join([f"Joined: {total}"] + _listed(lines, total))


def payroll_total(emp, year=None, month=None):
    rows = PayrollRecord.objects.filter(organization=emp.organization, is_locked=True)
    if not (year and month):
        last = rows.order_by("-year", "-month").first()
        if not last:
            return "No finalised payroll is available yet."
        year, month = last.year, last.month
    records = list(rows.filter(year=year, month=month))
    if not records:
        return f"No finalised payroll for {date(year, month, 1):%B %Y}."
    lines = [f"Payroll for {date(year, month, 1):%B %Y} ({len(records)} finalised payslips)"]
    for field, label in (("gross_earned", "Gross earned"),
                         ("total_deductions", "Deductions"), ("net_pay", "Net pay")):
        total = sum((getattr(r, field) or 0 for r in records), Decimal("0"))
        lines.append(f"{label}: Rs {total:,.2f}")
    return "\n".join(lines)


def overdue_actions(emp):
    rows = Action.objects.filter(
        organization=emp.organization,
        status__in=Action.OPEN_STATUSES,
        due_date__lt=timezone.localdate(),
    ).exclude(project__status=Project.STATUS_ARCHIVED).select_related("project").order_by("due_date", "pk")
    lines = [f"{a.title} ({a.project.name}): due {a.due_date:%d %b %Y}" for a in rows[:10]]
    return "\n".join(_listed(lines, rows.count())) or "No project actions are overdue."


NEW_PROMPTS = {
    "my_shift": ("What is my shift and weekly off?", my_shift),
    "my_manager": ("Who is my manager?", my_manager),
    "my_documents": ("Are my documents verified?", my_documents),
    "my_bcas": ("When does my BCAS pass expire?", my_bcas),
    "payslip": ("Where is my payslip?", payslip),
    "salary_cut": ("Why was my salary deducted?", salary_cut),
    "team_on_leave": ("Who is on leave today?", team_on_leave),
    "team_pending": ("Which approvals are pending for me?", team_pending),
    "bcas_expiring": ("Whose BCAS pass is expiring?", bcas_expiring),
    "today_attendance": ("Who is present, absent or late today?", today_attendance),
    "pending_documents": ("Whose documents are waiting for verification?", pending_documents),
    "resignations": ("Who has resigned?", resignations),
    "headcount": ("How many employees do we have?", headcount),
    "new_joiners": ("Who joined this month?", new_joiners),
    "payroll_total": ("What is the latest payroll total?", payroll_total),
    "overdue_actions": ("Which project actions are overdue?", overdue_actions),
}
PROMPTS.update(NEW_PROMPTS)

FIXED_MODULE = {
    "leave_balance": "leave", "leave_status": "leave", "next_holiday": "holidays",
    "today_punch": "attendance", "month_attendance": "attendance", "missing_punch": "attendance",
    "team_on_leave": "leave", "team_pending": "leave",
    "today_attendance": "attendance", "payroll_total": "payroll",
}
URL_WORD = {
    "my_shift": "shift", "my_documents": "document", "my_bcas": "bcas", "bcas_expiring": "bcas",
    "pending_documents": "document", "overdue_actions": "project",
    "payslip": "payslip", "salary_cut": "payslip",
}


def _enabled(emp, key):
    active = org_modules(emp.organization)
    if key in FIXED_MODULE:
        return FIXED_MODULE[key] in active
    word = URL_WORD.get(key)
    owners = [k for k, m in MODULES.items()
              if word and any(word in u.lower() for u in m.get("url_names", ()))]
    return not owners or any(k in active for k in owners)


def _sync_note(emp):
    if not BiometricIdentity.objects.filter(employee=emp).exists():
        return ""
    last = PunchLog.objects.filter(
        organization=emp.organization, punch_time__lte=timezone.now()
    ).order_by("-punch_time").first()
    if not last:
        return ""
    return f"\nBiometric data synced till {timezone.localtime(last.punch_time):%d %b %H:%M}."


COMPANY_KEYS = {
    "team_on_leave", "team_pending", "bcas_expiring", "today_attendance", "pending_documents",
    "resignations", "headcount", "new_joiners", "payroll_total", "overdue_actions",
}
ORG_KEYS = COMPANY_KEYS | {"next_holiday"}
OWNER_ONLY = {"headcount", "new_joiners", "payroll_total", "overdue_actions"}
HR_PERMISSION = {
    "bcas_expiring": "manage_employees",
    "today_attendance": "view_hr_dashboard",
    "pending_documents": "manage_employees",
    "resignations": "view_all_clearance_requests",
}


def viewer_for(user):
    emp = empProfile.objects.filter(user=user).select_related("organization").first()
    member = get_user_membership(user)
    if emp:
        emp.is_owner = bool(member and member.role == "owner"
                            and member.organization_id == emp.organization_id)
        return emp
    if member and (member.role == "owner" or can_review_leave(user)
                   or user_has_permission(user, "manage_employees")
                   or user_has_permission(user, "view_hr_dashboard")):
        return SimpleNamespace(pk=None, user=user, organization=member.organization,
                               is_owner=member.role == "owner")
    return None


def _role_ok(viewer, key):
    if key in OWNER_ONLY:
        return viewer.is_owner
    perm = HR_PERMISSION.get(key)
    return not perm or viewer.is_owner or user_has_permission(viewer.user, perm)


def answer(user, key):
    emp = viewer_for(user)
    if emp is None:
        return "No employee profile is linked to your account."
    if key not in PROMPTS:
        return "Sorry, I cannot answer that yet."
    if emp.pk is None and key not in ORG_KEYS:
        return "This question needs an employee profile."
    if not _role_ok(emp, key):
        who = "the owner" if key in OWNER_ONLY else "HR and the owner"
        return f"This is only for {who}."
    if not _enabled(emp, key):
        return "This feature is not enabled for your organisation."
    text = PROMPTS[key][1](emp)
    if key in ("today_punch", "month_attendance", "missing_punch"):
        text += _sync_note(emp)
    return text


@login_required
@require_GET
def ask_view(request, key):
    return JsonResponse({"answer": answer(request.user, key)})


LEAVE = r"(leave|chh?utt?i)"
STATUS = r"(status|approv|pending|reject)"
BALANCE = r"(balance|left|remaining|bach|kitn)"
PATTERNS = {
    "leave_balance": rf"{LEAVE}.*{BALANCE}|{BALANCE}.*{LEAVE}",
    "leave_status": rf"{LEAVE}.*{STATUS}|{STATUS}.*{LEAVE}",
    "next_holiday": r"holiday",
    "missing_punch": r"miss\w*.*punch|punch.*(miss|bhool)",
    "today_punch": r"punch|check.?(in|out)",
    "month_attendance": r"attendance|present|absent|\blate\b|hajri",
}


PATTERNS.update({
    "my_shift": r"shift|week(ly)? ?off",
    "my_manager": r"manager|reporting",
    "my_documents": r"document|\bdocs?\b|verif",
    "my_bcas": r"bcas|airport pass|pass expir",
    "salary_cut": r"(salary|tankha|pagar).*(cut|kat|deduct|kam)|(cut|deduct).*salary|\blop\b",
    "payslip": r"pay.?slip|salary|tankha|pagar",
    "team_on_leave": r"(\bwho\b|\bkaun\b).*(leave|chh?utt?i)",
    "team_pending": r"approvals|pending.*(for me|mere)|team.*pending",
    "bcas_expiring": r"\b(who|whose|which|staff|employees?|team|all)\b.*(bcas|airport pass)|(bcas|airport pass).*\b(staff|employees|team)\b|expiring (bcas|airport pass)",
})
NOT_MINE = r"^(?!.*\b(my|mera|meri|mere)\b).*"
PATTERNS.update({
    "today_attendance": NOT_MINE + r"(\b(who|kaun)\b.*\b(present|absent|late)\b"
                        r"|\bhow many (are|people|employees|staff)\b.*\b(present|absent|late)\b"
                        r"|\bkitne (log|employees?)\b.*\b(present|absent|late)\b"
                        r"|\b(staff|team) attendance\b|\b(present|absent|late) (employees|staff)\b)",
    "pending_documents": NOT_MINE + r"((pending|unverified|waiting).*(documents|\bdocs\b)"
                         r"|(documents|\bdocs\b).*\bpending\b|\b(whose|which employees?)\b.*(document|\bdocs?\b))",
    "resignations": r"\bresignations\b|\bwho\b.*\b(resign\w*|leaving)\b|\bresigned (employees|staff)\b",
    "headcount": r"head ?count|(total|number of) (employees|staff)"
                 r"|(how many (employees|staff|people)|kitne (employees?|log))(?!.*(present|absent|late|leave|chh?utt?i))",
    "new_joiners": r"new (joiners?|joinees?|hires?|employees)|who (has )?joined|recently joined",
    "payroll_total": NOT_MINE + r"(\bpayroll\b|total (salary|salaries|payout|net pay)"
                     r"|salary (bill|expense|payout)|how much.*(did we pay|we paid))",
    "overdue_actions": r"(actions?|tasks?|project).*overdue|overdue (actions?|tasks?|project)|delayed (actions?|tasks?)",
})
DROP = {
    "missing_punch": ["today_punch"],
    "salary_cut": ["payslip"],
    "team_on_leave": ["leave_balance", "leave_status"],
    "team_pending": ["leave_status"],
    "leave_status": ["my_manager"],
    "today_attendance": ["month_attendance", "today_punch"],
    "pending_documents": ["my_documents", "team_pending"],
    "payroll_total": ["payslip", "salary_cut"],
    "bcas_expiring": ["my_bcas"],
}


def match_keys(text):
    text = text.lower()
    keys = [k for k, p in PATTERNS.items() if re.search(p, text, re.S)]
    for winner, losers in DROP.items():
        if winner in keys:
            keys = [k for k in keys if k not in losers]
    if not keys and re.search(LEAVE, text):
        keys = ["leave_balance", "leave_status"]
    return keys


def _more_items(emp):
    if emp is not None and not hasattr(emp, "is_owner"):
        emp = viewer_for(emp.user)
    if emp is None:
        return []
    boss = (emp.is_owner or can_review_leave(emp.user)
            or (emp.pk is not None and empProfile.objects.filter(manager=emp).exists()))
    ordered = sorted(NEW_PROMPTS.items(), key=lambda item: item[0] not in COMPANY_KEYS)
    return [(key, label) for key, (label, _) in ordered
            if (emp.pk is not None or key in ORG_KEYS)
            and (boss or not key.startswith("team_"))
            and _role_ok(emp, key)
            and _enabled(emp, key)]


def _more_chips(emp):
    return [label for _, label in _more_items(emp)]


def _panel_items(emp):
    return [(key, label) for key, label in _more_items(emp) if key in COMPANY_KEYS]


def _fallback_keys(user, message):
    """Keywords found nothing: log the masked question and ask the AI. Never raises."""
    try:
        viewer = viewer_for(user)
        if viewer is None:
            return []
        options = {
            key: PROMPTS[key][0] for key in PROMPTS
            if (viewer.pk is not None or key in ORG_KEYS)
            and _role_ok(viewer, key) and _enabled(viewer, key)
        }
        masked = ask_hr_ai.mask(message, viewer.organization)
        key, tried = ask_hr_ai.suggest_key(viewer, user, masked, options)
        ask_hr_ai.log_unmatched(viewer.organization, masked, key, tried)
        return [key] if key else []
    except Exception:
        logging.getLogger(__name__).exception("Ask HR AI fallback failed")
        return []


@login_required
@require_http_methods(["GET", "POST"])
def chat_view(request):
    if request.method == "GET":
        viewer = viewer_for(request.user)
        emp = viewer if viewer and viewer.pk else None
        form = None
        if emp and "leave" in org_modules(emp.organization):
            form = LeaveRequestForm(employee=emp, auto_id="ahr_%s")
        return render(request, "appEmp/ask_hr_chat.html", {"leave_form": form, "more_chips": _more_chips(viewer)})
    message = request.POST.get("message", "")[:4000]
    keys = match_keys(message)
    if not keys:
        keys = _fallback_keys(request.user, message)
    replies = [f"{PROMPTS[k][0]}\n{answer(request.user, k)}" for k in keys]
    if not replies:
        replies = ["I can answer about leave, holidays, punches and attendance."]
    return JsonResponse({"answer": "\n\n".join(replies)})


@login_required
@require_http_methods(["POST"])
def apply_leave_chat_view(request):
    emp = empProfile.objects.filter(user=request.user).select_related("organization").first()
    if emp is None or "leave" not in org_modules(emp.organization):
        return JsonResponse({"ok": False, "answer": "Leave is not available for your account."})
    form = LeaveRequestForm(request.POST, employee=emp)
    if not form.is_valid():
        errors = [f"{form.fields[n].label + ': ' if n in form.fields else ''}{e}"
                  for n, errs in form.errors.items() for e in errs]
        return JsonResponse({"ok": False, "answer": "\n".join(errors)})
    leave = form.save(commit=False)
    leave.employee = emp
    leave.status = "PENDING"
    days = float(leave.calculate_number_of_days())
    summary = (f"{leave.leave_type.name}, {leave.start_date:%d %b %Y} to "
               f"{leave.end_date:%d %b %Y} ({days:g} day(s))")
    if request.POST.get("confirm") != "1":
        return JsonResponse({"ok": True, "answer": f"{summary}\nPress Confirm to submit."})
    leave.save()
    return JsonResponse({"ok": True, "done": True, "answer": f"Submitted: {summary}\nStatus: Pending"})


@login_required
@require_http_methods(["GET", "POST"])
def cancel_leave_chat_view(request):
    emp = empProfile.objects.filter(user=request.user).select_related("organization").first()
    if emp is None or not _enabled(emp, "leave_status"):
        return JsonResponse({"items": [], "answer": "Leave is not available for your account."})
    pending = LeaveRequest.objects.filter(employee=emp, status="PENDING")
    if request.method == "GET":
        items = [{"id": str(r.uuid),
                  "text": f"{r.leave_type.name}, {r.start_date:%d %b %Y} to {r.end_date:%d %b %Y}"}
                 for r in pending.select_related("leave_type").order_by("start_date")]
        return JsonResponse({"items": items, "answer": "" if items else "You have no pending leave."})
    try:
        wanted = uuid.UUID(request.POST.get("id", ""))
    except ValueError:
        return JsonResponse({"answer": "Request not found."})
    with transaction.atomic():
        leave = pending.select_for_update().filter(uuid=wanted).first()
        if not leave:
            return JsonResponse({"answer": "This request is no longer pending."})
        leave.status = "CANCELLED"
        leave.save(update_fields=["status", "updated_at"])
    return JsonResponse({"answer": "Leave request cancelled."})
