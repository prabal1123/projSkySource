"""Read-only answers for Ask HR. Everything is scoped to the logged-in employee."""
import re
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from app_organizations.entitlements import org_modules

from app_biometric.models import BiometricIdentity, PunchLog

from .forms import LeaveRequestForm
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


def answer(user, key):
    emp = empProfile.objects.filter(user=user).select_related("organization").first()
    if emp is None:
        return "No employee profile is linked to your account."
    if key not in PROMPTS:
        return "Sorry, I cannot answer that yet."
    module = {
        "leave_balance": "leave", "leave_status": "leave", "next_holiday": "holidays",
    }.get(key, "attendance")
    if module not in org_modules(emp.organization):
        return "This feature is not enabled for your organisation."
    return PROMPTS[key][1](emp)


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


def match_keys(text):
    text = text.lower()
    keys = [k for k, p in PATTERNS.items() if re.search(p, text, re.S)]
    if "missing_punch" in keys and "today_punch" in keys:
        keys.remove("today_punch")
    if not keys and re.search(LEAVE, text):
        keys = ["leave_balance", "leave_status"]
    return keys


@login_required
@require_http_methods(["GET", "POST"])
def chat_view(request):
    if request.method == "GET":
        emp = empProfile.objects.filter(user=request.user).select_related("organization").first()
        form = None
        if emp and "leave" in org_modules(emp.organization):
            form = LeaveRequestForm(employee=emp, auto_id="ahr_%s")
        return render(request, "appEmp/ask_hr_chat.html", {"leave_form": form})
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
