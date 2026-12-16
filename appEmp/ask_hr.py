"""Read-only answers for Ask HR. Everything is scoped to the logged-in employee."""
from django.utils import timezone

from .models import Holiday, LeaveBalance, LeaveRequest, empProfile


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


PROMPTS = {
    "leave_balance": ("What is my leave balance?", leave_balance),
    "leave_status": ("What is the status of my leave?", leave_status),
    "next_holiday": ("When is the next holiday?", next_holiday),
}


def answer(user, key):
    emp = empProfile.objects.filter(user=user).select_related("organization").first()
    if emp is None:
        return "No employee profile is linked to your account."
    if key not in PROMPTS:
        return "Sorry, I cannot answer that yet."
    return PROMPTS[key][1](emp)
