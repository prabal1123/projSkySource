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
