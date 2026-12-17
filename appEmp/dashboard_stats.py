from django.db.models import Count, Q

from app_projects.models import Action, Project
from appEmp.models import empProfile


def project_overview(org, today):
    people = {
        r["project"]: r["n"]
        for r in empProfile.objects.filter(organization=org, is_active=True)
        .values("project")
        .order_by()
        .annotate(n=Count("id"))
    }
    work = {
        r["project"]: r
        for r in Action.objects.filter(
            organization=org, status__in=Action.OPEN_STATUSES
        )
        .values("project")
        .order_by()
        .annotate(
            open=Count("id"),
            overdue=Count("id", filter=Q(due_date__lt=today)),
        )
    }
    done = {
        r["project"]: r["n"]
        for r in Action.objects.filter(
            organization=org, status=Action.STATUS_DONE
        )
        .values("project")
        .order_by()
        .annotate(n=Count("id"))
    }
    rows = []
    for p in (
        Project.objects.filter(organization=org)
        .exclude(status=Project.STATUS_ARCHIVED)
        .order_by("name")
    ):
        rows.append({
            "name": p.name,
            "uuid": p.uuid,
            "people": people.get(p.pk, 0),
            "open": work.get(p.pk, {}).get("open", 0),
            "overdue": work.get(p.pk, {}).get("overdue", 0),
            "done": done.get(p.pk, 0),
        })
    return {"rows": rows, "unassigned": people.get(None, 0)}


def bcas_overview(org, today):
    from .models import BCASPass

    passes = BCASPass.objects.filter(organization=org).select_related(
        "employee__user", "airport"
    )
    total = 0
    expired = 0
    police_pending = 0
    expiring = []
    for p in passes:
        total += 1
        status = p.status
        if status == "EXPIRED":
            expired += 1
        elif status == "ACTIVE":
            days_left = (p.expiry_date - today).days
            if days_left <= 30:
                user = p.employee.user
                expiring.append({
                    "name": user.get_full_name() or user.username,
                    "pass_type": p.get_pass_type_display(),
                    "airport": p.airport.code,
                    "expiry_date": p.expiry_date,
                    "days_left": days_left,
                    "urgent": days_left <= 7,
                })
        if p.police_verification_pending:
            police_pending += 1
    expiring.sort(key=lambda r: r["expiry_date"])
    return {
        "total": total,
        "expiring_count": len(expiring),
        "expired_count": expired,
        "police_pending": police_pending,
        "expiring": expiring[:5],
    }


def _inr(value):
    n = int(round(value))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if n < 0 else "") + "\u20b9" + s


def payroll_overview(org, today):
    import calendar
    from django.urls import reverse
    from appEmp.models import PayrollRecord, empProfile
    from django.db.models import Max

    def records(y, m):
        return PayrollRecord.objects.filter(organization=org, year=y, month=m)

    year, month = today.year, today.month
    if not records(year, month).exists():
        py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
        if records(py, pm).exists():
            year, month = py, pm

    qs = records(year, month)
    active = empProfile.objects.filter(organization=org, is_active=True).count()
    processed = qs.count()
    locked = qs.filter(is_locked=True).count()
    paid = qs.filter(payment_date__isnull=False).count()
    from decimal import Decimal
    net = Decimal(0)
    for value in qs.values_list("net_pay", flat=True):
        try:
            net += Decimal(str(value))
        except Exception:
            pass
    base = max(active, processed, 1)
    calculated_at = qs.aggregate(m=Max("updated_at"))["m"]

    def row(label, value):
        return {"label": label, "value": value, "base": base, "percent": round(value * 100 / base)}

    return {
        "label": calendar.month_name[month] + " " + str(year),
        "url": reverse("payrollCycle", args=[year, month]),
        "rows": [row("Calculated", processed), row("Locked", locked), row("Paid", paid)],
        "net_display": _inr(net),
        "empty": processed == 0,
        "calculated_at": calculated_at,
        "all_locked": processed > 0 and locked == processed,
    }
