"""
Analytics layer for the Vendor Data Collection dashboard.

Everything is computed server-side and returned as plain dicts/lists so the
template needs no JavaScript or chart library (charts are CSS/SVG).
Percent/size values that go into style="" or SVG attributes are pre-formatted
as strings to avoid locale-specific decimal commas.
"""
from datetime import date, datetime

from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Max, Q
from django.db.models.functions import TruncMonth
from django.utils import timezone

from .models import (
    AssignmentStatus,
    DeliveryStatus,
    Vendor,
    VendorAssignment,
    VendorAssignmentContact,
    VendorAssignmentQuestion,
    VendorAssignmentReminder,
    VendorCategory,
    VendorResponse,
    VendorResponseEvidence,
    VendorResponseHistory,
)

OPEN_STATUSES = [AssignmentStatus.ASSIGNED, AssignmentStatus.IN_PROGRESS, AssignmentStatus.OVERDUE]
DONE_STATUSES = [AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED]

STATUS_COLORS = {
    "Not started": "#94a3b8",
    "In progress": "#2563eb",
    "Submitted": "#16a34a",
    "Overdue": "#dc2626",
    "Cancelled": "#cbd5e1",
}


def _pct(part, whole):
    return round(part * 100 / whole) if whole else 0


def _answered(prefix):
    """Q-object matching a populated answer; `prefix` is the path to VendorResponse."""
    return (
        Q(**{f"{prefix}answer_text__gt": ""})
        | Q(**{f"{prefix}answer_number__isnull": False})
        | Q(**{f"{prefix}answer_date__isnull": False})
        | Q(**{f"{prefix}answer_boolean__isnull": False})
        | ~Q(**{f"{prefix}answer_json": {}})
    )


def _tone_for_pct(value):
    if value >= 80:
        return "good"
    if value >= 50:
        return "mid"
    return "low"


def _last_six_months(now):
    year, month = now.year, now.month
    months = []
    for _ in range(6):
        months.append((year, month))
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    months.reverse()
    return months


def build_dashboard_analytics(year="", category=""):
    now = timezone.now()

    # ------------------------------------------------------------------ scope
    base = VendorAssignment.objects.select_related("vendor")
    if year:
        base = base.filter(reporting_year=year)
    if category:
        base = base.filter(vendor__category=category)
    live = base.exclude(status=AssignmentStatus.CANCELLED)
    cancelled = base.filter(status=AssignmentStatus.CANCELLED).count()

    # ------------------------------------------------------------ headline KPIs
    agg = live.aggregate(
        total=Count("id"),
        done=Count("id", filter=Q(status__in=DONE_STATUSES)),
        on_time=Count("id", filter=Q(status__in=DONE_STATUSES, submitted_at__lte=F("due_at"))),
        open_total=Count("id", filter=Q(status__in=OPEN_STATUSES)),
        overdue=Count("id", filter=Q(status__in=OPEN_STATUSES, due_at__lt=now)),
        in_progress=Count("id", filter=Q(status=AssignmentStatus.IN_PROGRESS, due_at__gte=now)),
        started=Count("id", filter=Q(first_started_at__isnull=False) | Q(status__in=DONE_STATUSES)),
        avg_turnaround=Avg(
            ExpressionWrapper(F("submitted_at") - F("assigned_at"), output_field=DurationField()),
            filter=Q(submitted_at__isnull=False),
        ),
    )
    total, done, overdue = agg["total"], agg["done"], agg["overdue"]
    not_started = max(agg["open_total"] - overdue - agg["in_progress"], 0)
    turnaround = agg["avg_turnaround"]
    turnaround_days = f"{turnaround.total_seconds() / 86400:.1f}" if turnaround else "–"

    vendor_qs = Vendor.objects.filter(is_active=True)
    if category:
        vendor_qs = vendor_qs.filter(category=category)
    active_vendors = vendor_qs.count()
    covered_vendors = vendor_qs.filter(assignments__in=live).distinct().count()
    uncovered_vendors = max(active_vendors - covered_vendors, 0)

    # ----------------------------------------------------- question completion
    qa = VendorAssignmentQuestion.objects.filter(assignment__in=live)
    answered_filter = _answered("response__")
    overall_q = qa.aggregate(total=Count("id"), answered=Count("id", filter=answered_filter))
    open_qa = qa.filter(assignment__status__in=OPEN_STATUSES)
    open_q = open_qa.aggregate(total=Count("id"), answered=Count("id", filter=answered_filter))
    open_q_pct = _pct(open_q["answered"], open_q["total"])

    kpis = {
        "total": total,
        "completion_pct": _pct(done, total),
        "done": done,
        "on_time_pct": _pct(agg["on_time"], done),
        "on_time": agg["on_time"],
        "turnaround_days": turnaround_days,
        "overdue": overdue,
        "open_q_pct": open_q_pct,
        "open_q_answered": open_q["answered"],
        "open_q_total": open_q["total"],
        "coverage_pct": _pct(covered_vendors, active_vendors),
        "covered_vendors": covered_vendors,
        "active_vendors": active_vendors,
    }

    # ---------------------------------------------------------------- donut
    raw = [
        ("Not started", not_started),
        ("In progress", agg["in_progress"]),
        ("Submitted", done),
        ("Overdue", overdue),
        ("Cancelled", cancelled),
    ]
    donut_total = sum(count for _, count in raw)
    status_segments, cumulative = [], 0.0
    for label, count in raw:
        share = count * 100 / donut_total if donut_total else 0
        status_segments.append({
            "label": label,
            "count": count,
            "pct": round(share),
            "color": STATUS_COLORS[label],
            "dash": f"{share:.2f} {100 - share:.2f}",
            "offset": f"{25 - cumulative:.2f}",
            "show": count > 0,
        })
        cumulative += share

    # --------------------------------------------------------------- funnel
    funnel = [
        {"label": "Assigned", "count": total, "pct": 100 if total else 0, "tone": "a"},
        {"label": "Started", "count": agg["started"], "pct": _pct(agg["started"], total), "tone": "b"},
        {"label": "Submitted", "count": done, "pct": _pct(done, total), "tone": "c"},
    ]

    # ------------------------------------------------------ monthly trend
    months = _last_six_months(now)
    first_year, first_month = months[0]
    trend_start = timezone.make_aware(datetime(first_year, first_month, 1))
    created_map = {
        (row["m"].year, row["m"].month): row["c"]
        for row in base.filter(created_at__gte=trend_start)
        .annotate(m=TruncMonth("created_at")).values("m").annotate(c=Count("id"))
    }
    submitted_map = {
        (row["m"].year, row["m"].month): row["c"]
        for row in base.filter(submitted_at__gte=trend_start)
        .annotate(m=TruncMonth("submitted_at")).values("m").annotate(c=Count("id"))
    }
    peak = max([1, *created_map.values(), *submitted_map.values()])
    trend = []
    for y, m in months:
        created, submitted = created_map.get((y, m), 0), submitted_map.get((y, m), 0)
        trend.append({
            "label": date(y, m, 1).strftime("%b"),
            "created": created,
            "submitted": submitted,
            "created_h": f"{created * 100 / peak:.1f}",
            "submitted_h": f"{submitted * 100 / peak:.1f}",
        })

    # ------------------------------------- open assignments: risk + aging
    open_rows = list(
        live.filter(status__in=OPEN_STATUSES)
        .annotate(
            q_total=Count("assigned_questions", distinct=True),
            q_answered=Count("responses", filter=_answered("responses__"), distinct=True),
        )
        .order_by("due_at")
    )
    buckets = {"late_week": 0, "late_recent": 0, "due_week": 0, "due_month": 0, "later": 0}
    attention = []
    for a in open_rows:
        delta = a.due_at - now
        if delta.total_seconds() < 0:
            days_over = (now - a.due_at).days
            if days_over > 7:
                buckets["late_week"] += 1
            else:
                buckets["late_recent"] += 1
            label, tone = (f"{days_over}d overdue" if days_over else "Overdue today"), "danger"
        else:
            days_left = delta.days
            if days_left <= 7:
                buckets["due_week"] += 1
                tone = "warning"
            elif days_left <= 30:
                buckets["due_month"] += 1
                tone = "info"
            else:
                buckets["later"] += 1
                tone = "info"
            label = "Due today" if days_left == 0 else f"Due in {days_left}d"
        progress = _pct(a.q_answered, a.q_total)
        attention.append({
            "assignment": a,
            "progress": progress,
            "progress_tone": _tone_for_pct(progress),
            "label": label,
            "tone": tone,
            "answered": a.q_answered,
            "total": a.q_total,
        })
    attention = attention[:8]  # open_rows is ordered by due date: most overdue first

    bucket_max = max([1, *buckets.values()])
    aging = [
        {"label": "Overdue 7+ days", "count": buckets["late_week"], "tone": "danger"},
        {"label": "Overdue under 7 days", "count": buckets["late_recent"], "tone": "danger-soft"},
        {"label": "Due in 7 days", "count": buckets["due_week"], "tone": "warning"},
        {"label": "Due in 8–30 days", "count": buckets["due_month"], "tone": "info"},
        {"label": "Due later", "count": buckets["later"], "tone": "muted"},
    ]
    for row in aging:
        row["width"] = f"{row['count'] * 100 / bucket_max:.1f}"

    # ------------------------------------------- completion by question category
    category_rows = []
    for row in (
        qa.values("category_name")
        .annotate(total=Count("id"), answered=Count("id", filter=answered_filter))
        .order_by("category_name")
    ):
        pct = _pct(row["answered"], row["total"])
        category_rows.append({
            "name": row["category_name"] or "Uncategorised",
            "total": row["total"], "answered": row["answered"],
            "pct": pct, "tone": _tone_for_pct(pct),
        })
    category_rows.sort(key=lambda r: r["pct"])

    # ----------------------------------------------- vendor category performance
    category_labels = dict(VendorCategory.choices)
    vendor_category_rows = []
    for row in (
        live.values("vendor__category")
        .annotate(total=Count("id"), done=Count("id", filter=Q(status__in=DONE_STATUSES)),
                  late=Count("id", filter=Q(status__in=OPEN_STATUSES, due_at__lt=now)))
        .order_by("-total")
    ):
        pct = _pct(row["done"], row["total"])
        vendor_category_rows.append({
            "name": category_labels.get(row["vendor__category"], row["vendor__category"] or "Other"),
            "total": row["total"], "done": row["done"], "late": row["late"],
            "pct": pct, "tone": _tone_for_pct(pct),
        })

    # --------------------------------------------- least-answered questions (open)
    hardest = []
    for row in (
        open_qa.values("question_code")
        .annotate(total=Count("id"), answered=Count("id", filter=answered_filter),
                  text=Max("question_text"), category=Max("category_name"))
        .filter(total__gte=1)
    ):
        pct = _pct(row["answered"], row["total"])
        hardest.append({**row, "pct": pct, "tone": _tone_for_pct(pct), "open": row["total"] - row["answered"]})
    hardest.sort(key=lambda r: (r["pct"], -r["total"]))
    hardest = hardest[:8]

    # ------------------------------------------------------------- engagement
    invited_contacts = (
        VendorAssignmentContact.objects.filter(assignment__in=live, is_active=True)
        .values("vendor_contact").distinct().count()
    )
    responding_contacts = (
        VendorResponse.objects.filter(assignment__in=live, last_updated_contact__isnull=False)
        .values("last_updated_contact").distinct().count()
    )
    reminder_counts = {
        row["delivery_status"]: row["c"]
        for row in VendorAssignmentReminder.objects.filter(assignment__in=live)
        .values("delivery_status").annotate(c=Count("id"))
    }
    reminders_ok = sum(reminder_counts.get(s, 0) for s in (DeliveryStatus.SENT, DeliveryStatus.DELIVERED))
    reminders_failed = sum(reminder_counts.get(s, 0) for s in (DeliveryStatus.FAILED, DeliveryStatus.BOUNCED))
    evidence_files = VendorResponseEvidence.objects.filter(
        response__assignment__in=live, is_active=True
    ).count()
    engagement = {
        "invited": invited_contacts,
        "responding": responding_contacts,
        "responding_pct": _pct(responding_contacts, invited_contacts),
        "reminders_ok": reminders_ok,
        "reminders_failed": reminders_failed,
        "reminders_pending": reminder_counts.get(DeliveryStatus.PENDING, 0),
        "evidence_files": evidence_files,
    }

    # --------------------------------------------------------------- activity
    activity = list(
        VendorResponseHistory.objects.filter(assignment__in=live)
        .select_related("assignment__vendor", "vendor_contact", "response__assignment_question")
        .order_by("-created_at", "-id")[:8]
    )

    # --------------------------------------------------------------- insights
    insights = []
    if overdue:
        severe = buckets["late_week"]
        text = f"{overdue} assignment{'s are' if overdue != 1 else ' is'} past due"
        text += f", {severe} by more than a week." if severe else "."
        insights.append({"tone": "danger", "text": text})
    if buckets["due_week"]:
        insights.append({"tone": "warning", "text": f"{buckets['due_week']} more fall due within 7 days."})
    if category_rows and category_rows[0]["total"] and category_rows[0]["pct"] < 100:
        low = category_rows[0]
        insights.append({"tone": "info", "text": f"“{low['name']}” has the lowest answer rate at {low['pct']}%."})
    if uncovered_vendors:
        insights.append({"tone": "warning", "text": f"{uncovered_vendors} active vendor{'s have' if uncovered_vendors != 1 else ' has'} no assignment in this view."})
    if reminders_failed:
        insights.append({"tone": "danger", "text": f"{reminders_failed} reminder email{'s' if reminders_failed != 1 else ''} failed or bounced."})
    if not insights:
        insights.append({"tone": "success", "text": "Nothing needs attention right now."})

    return {
        "kpis": kpis,
        "status_segments": status_segments,
        "donut_total": donut_total,
        "funnel": funnel,
        "trend": trend,
        "aging": aging,
        "attention": attention,
        "category_rows": category_rows,
        "vendor_category_rows": vendor_category_rows,
        "hardest_questions": hardest,
        "engagement": engagement,
        "activity": activity,
        "insights": insights,
        "generated_at": now,
    }
