"""Read-only answers for Ask HR. Everything is scoped to the logged-in employee."""
import re
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Max, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from app_organizations.entitlements import org_modules

from app_biometric.models import BiometricIdentity, PunchLog

from app_organizations.modules import MODULES
from app_organizations.utils import get_user_membership

from .forms import LeaveRequestForm
from .models import ShiftMaster, WorkSchedule
from .views import can_review_leave, user_has_permission
from .models import (
    ATTENDANCE_STATUS_CHOICES, Attendance, Holiday, LeaveBalance, LeaveRequest,
    empProfile,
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
}
PROMPTS.update(NEW_PROMPTS)

FIXED_MODULE = {
    "leave_balance": "leave", "leave_status": "leave", "next_holiday": "holidays",
    "today_punch": "attendance", "month_attendance": "attendance", "missing_punch": "attendance",
    "team_on_leave": "leave", "team_pending": "leave",
}
URL_WORD = {
    "my_shift": "shift", "my_documents": "document", "my_bcas": "bcas", "bcas_expiring": "bcas",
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


ORG_KEYS = {"team_on_leave", "team_pending", "bcas_expiring", "next_holiday"}


def viewer_for(user):
    emp = empProfile.objects.filter(user=user).select_related("organization").first()
    member = get_user_membership(user)
    if emp:
        emp.is_owner = bool(member and member.role == "owner"
                            and member.organization_id == emp.organization_id)
        return emp
    if member and (member.role == "owner" or can_review_leave(user)
                   or user_has_permission(user, "manage_employees")):
        return SimpleNamespace(pk=None, user=user, organization=member.organization,
                               is_owner=member.role == "owner")
    return None


def _role_ok(viewer, key):
    if key == "bcas_expiring":
        return viewer.is_owner or user_has_permission(viewer.user, "manage_employees")
    return True


def answer(user, key):
    emp = viewer_for(user)
    if emp is None:
        return "No employee profile is linked to your account."
    if key not in PROMPTS:
        return "Sorry, I cannot answer that yet."
    if emp.pk is None and key not in ORG_KEYS:
        return "This question needs an employee profile."
    if not _role_ok(emp, key):
        return "This is only for HR and the owner."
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
DROP = {
    "missing_punch": ["today_punch"],
    "salary_cut": ["payslip"],
    "team_on_leave": ["leave_balance", "leave_status"],
    "team_pending": ["leave_status"],
    "leave_status": ["my_manager"],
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


def _more_chips(emp):
    if emp is not None and not hasattr(emp, "is_owner"):
        emp = viewer_for(emp.user)
    if emp is None:
        return []
    boss = (emp.is_owner or can_review_leave(emp.user)
            or (emp.pk is not None and empProfile.objects.filter(manager=emp).exists()))
    return [label for key, (label, _) in NEW_PROMPTS.items()
            if (emp.pk is not None or key in ORG_KEYS)
            and (boss or not key.startswith("team_"))
            and _role_ok(emp, key)
            and _enabled(emp, key)]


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
    keys = match_keys(request.POST.get("message", "")[:4000])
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
