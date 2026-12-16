"""Read-only answers for Ask HR. Everything is scoped to the logged-in employee."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from app_organizations.entitlements import org_modules

from app_biometric.models import BiometricIdentity, PunchLog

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


def today_punch(emp):
    today = timezone.localdate()
    times = _day_times(emp, today, today).get(today)
    if not times:
        return "No punch is recorded for you today."
    if _single(times):
        return f"First punch: {times[0]:%H:%M}. No punch out yet."
    return f"First punch: {times[0]:%H:%M}\nLast punch: {times[-1]:%H:%M}"


def month_attendance(emp):
    today = timezone.localdate()
    start = today.replace(day=1)
    lines = [f"Days with a punch this month: {len(_day_times(emp, start, today))}"]
    records = list(Attendance.objects.filter(employee=emp, date__range=(start, today)))
    for code, label in ATTENDANCE_STATUS_CHOICES:
        n = sum(1 for r in records if r.status == code)
        if n:
            lines.append(f"Marked {label}: {n}")
    return "\n".join(lines)


def missing_punch(emp):
    today = timezone.localdate()
    days = _day_times(emp, today.replace(day=1), today)
    missing = [d for d in sorted(days) if d < today and _single(days[d])]
    if not missing:
        return "No day with only one punch this month."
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
