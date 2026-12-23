"""
Seed realistic News & Events data for development/testing.

Run:
    python manage.py seed_news_events
    python manage.py seed_news_events --clear

The command creates 15 News/Event records covering every NewsEvent status,
plus reminder rules, delivery-history rows covering every delivery status,
and activity-log entries. It does not send emails or notifications.
"""

from datetime import timedelta, time

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.news_feed.models import (
    NewsEvent,
    NewsEventActivity,
    NewsEventDelivery,
    NewsEventReminder,
)


class Command(BaseCommand):
    help = "Create 15 sample News & Events covering all lifecycle and delivery statuses."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete existing News & Events before creating the sample records.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if options["clear"]:
            NewsEvent.objects.all().delete()
            self.stdout.write(self.style.WARNING("Deleted existing News & Events."))

        if NewsEvent.objects.filter(title__startswith="[SEED] ").exists():
            raise CommandError(
                "Seed records already exist. Run with --clear to replace all News & Events."
            )

        User = get_user_model()
        user = User.objects.filter(is_superuser=True).first()
        if user is None:
            user = User.objects.filter(is_active=True).first()
        if user is None:
            raise CommandError("Create an active user before running this seed command.")

        now = timezone.now()

        samples = [
            # DRAFT (3)
            dict(is_event=False, status=NewsEvent.Status.DRAFT,
                 title="Monthly EHS Performance Bulletin",
                 description="Draft bulletin covering safety observations, audit progress, and corrective-action closure for the month.",
                 start_offset=timedelta(days=5)),
            dict(is_event=True, status=NewsEvent.Status.DRAFT,
                 title="Draft: Emergency Response Workshop",
                 description="Proposed workshop covering emergency roles, evacuation arrangements, and response coordination.",
                 start_offset=timedelta(days=18), duration=timedelta(hours=2)),
            dict(is_event=False, status=NewsEvent.Status.DRAFT,
                 title="New PPE Selection Guidance",
                 description="Draft guidance explaining the selection, inspection, and replacement of personal protective equipment.",
                 start_offset=timedelta(days=8)),

            # SCHEDULED (3)
            dict(is_event=False, status=NewsEvent.Status.SCHEDULED,
                 title="Scheduled: Updated Permit-to-Work Procedure",
                 description="The revised permit-to-work procedure will be published for all applicable employees.",
                 start_offset=timedelta(days=2)),
            dict(is_event=True, status=NewsEvent.Status.SCHEDULED,
                 title="Fire Safety and Evacuation Drill",
                 description="Employees will participate in a planned fire alarm, evacuation, and assembly-point drill.",
                 start_offset=timedelta(days=7), duration=timedelta(hours=1),
                 meeting_link="https://example.com/fire-safety-drill"),
            dict(is_event=True, status=NewsEvent.Status.SCHEDULED,
                 title="Forklift and Pedestrian Safety Session",
                 description="A practical awareness session on traffic routes, pedestrian segregation, and safe forklift operation.",
                 start_offset=timedelta(days=14), duration=timedelta(hours=1, minutes=30)),

            # PUBLISHED (4)
            dict(is_event=False, status=NewsEvent.Status.PUBLISHED,
                 title="Safety Alert: Electrical Panel Housekeeping",
                 description="Keep electrical panels accessible, maintain clear working space, and report damaged covers or exposed wiring.",
                 start_offset=timedelta(days=-2), published_offset=timedelta(days=-2)),
            dict(is_event=True, status=NewsEvent.Status.PUBLISHED,
                 title="Workplace Ergonomics Awareness",
                 description="Awareness session covering workstation setup, posture, safe lifting, and early reporting of discomfort.",
                 start_offset=timedelta(days=3), duration=timedelta(hours=1),
                 published_offset=timedelta(days=4)),
            dict(is_event=False, status=NewsEvent.Status.PUBLISHED,
                 title="Environment Update: Waste Segregation",
                 description="Please segregate recyclable, hazardous, and general waste using the designated labelled collection points.",
                 start_offset=timedelta(days=-5), published_offset=timedelta(days=-5)),
            dict(is_event=True, status=NewsEvent.Status.PUBLISHED,
                 title="Monthly EHS Committee Meeting",
                 description="Review incidents, near misses, inspection findings, open actions, and improvement initiatives.",
                 start_offset=timedelta(days=10), duration=timedelta(hours=1),
                 published_offset=timedelta(days=1),
                 meeting_link="https://example.com/ehs-committee"),

            # ARCHIVED (3), with original status retained for restore testing.
            dict(is_event=False, status=NewsEvent.Status.ARCHIVED,
                 archived_from_status=NewsEvent.Status.PUBLISHED,
                 title="Archived: Previous Month Safety Campaign",
                 description="Archived campaign announcement retained for reference and audit history.",
                 start_offset=timedelta(days=-30), published_offset=timedelta(days=-32),
                 archived_offset=timedelta(days=-10)),
            dict(is_event=True, status=NewsEvent.Status.ARCHIVED,
                 archived_from_status=NewsEvent.Status.SCHEDULED,
                 title="Archived: Contractor Safety Induction",
                 description="This scheduled induction was archived and can be restored to its previous scheduled state.",
                 start_offset=timedelta(days=20), duration=timedelta(hours=2),
                 archived_offset=timedelta(days=-1)),
            dict(is_event=False, status=NewsEvent.Status.ARCHIVED,
                 archived_from_status=NewsEvent.Status.DRAFT,
                 title="Archived: Draft Sustainability Note",
                 description="An older draft retained in the archive for demonstration.",
                 start_offset=timedelta(days=12), archived_offset=timedelta(days=-3)),

            # CANCELLED (2)
            dict(is_event=True, status=NewsEvent.Status.CANCELLED,
                 title="Cancelled: First-Aid Refresher Session",
                 description="This session has been cancelled. Refer to the EHS team for a revised schedule.",
                 start_offset=timedelta(days=9), duration=timedelta(hours=2)),
            dict(is_event=True, status=NewsEvent.Status.CANCELLED,
                 title="Cancelled: Environmental Awareness Talk",
                 description="This talk has been cancelled due to a scheduling change.",
                 start_offset=timedelta(days=16), duration=timedelta(hours=1)),
        ]

        # Use the configured Plant model dynamically. all_plants=True avoids
        # assuming a particular organization hierarchy or plant naming scheme.
        created = []
        for index, item in enumerate(samples):
            data = item.copy()
            status = data.pop("status")
            archived_from_status = data.pop("archived_from_status", None)
            start_offset = data.pop("start_offset")
            duration = data.pop("duration", None)
            published_offset = data.pop("published_offset", None)
            archived_offset = data.pop("archived_offset", None)

            start = now + start_offset
            end = start + duration if duration else None
            published_at = now + published_offset if published_offset is not None else None
            archived_at = now + archived_offset if archived_offset is not None else None

            title = data.pop("title")
            obj = NewsEvent.objects.create(
                **data,
                title=f"{title}",
                start_datetime=start,
                end_datetime=end,
                status=status,
                all_plants=True,
                send_email=True,
                send_in_app=True,
                show_in_news_line=True,
                auto_remove_after_date=True,
                published_at=published_at,
                archived_at=archived_at,
                archived_from_status=archived_from_status,
                created_by=user,
                updated_by=user,
                published_by=user if published_at else None,
            )
            created.append(obj)

            NewsEventActivity.objects.create(
                content=obj,
                action=NewsEventActivity.Action.CREATED,
                performed_by=user,
                note="Sample News/Event created by seed command.",
                metadata={"seeded": True},
            )

            if status == NewsEvent.Status.SCHEDULED:
                NewsEventActivity.objects.create(
                    content=obj,
                    action=NewsEventActivity.Action.SCHEDULED,
                    performed_by=user,
                    note="Sample item scheduled for future publication/event date.",
                    metadata={"seeded": True},
                )
            elif status == NewsEvent.Status.PUBLISHED:
                NewsEventActivity.objects.create(
                    content=obj,
                    action=NewsEventActivity.Action.PUBLISHED,
                    performed_by=user,
                    note="Sample item is already published.",
                    metadata={"seeded": True},
                )
            elif status == NewsEvent.Status.ARCHIVED:
                NewsEventActivity.objects.create(
                    content=obj,
                    action=NewsEventActivity.Action.ARCHIVED,
                    performed_by=user,
                    note=f"Archived from {archived_from_status}.",
                    metadata={"seeded": True},
                )
            elif status == NewsEvent.Status.CANCELLED:
                NewsEventActivity.objects.create(
                    content=obj,
                    action=NewsEventActivity.Action.CANCELLED,
                    performed_by=user,
                    note="Sample item was cancelled.",
                    metadata={"seeded": True},
                )

            # Add reminder rules for events in active lifecycle states.
            if obj.is_event and status in (
                NewsEvent.Status.SCHEDULED,
                NewsEvent.Status.PUBLISHED,
            ):
                rule = NewsEventReminder.objects.create(
                    content=obj,
                    days_before=3,
                    send_time=time(9, 0),
                    is_active=True,
                )
                # Delivery-history rows are created below; these are examples
                # only and are not dispatched by this command.

        # Cover every NewsEventDelivery status at least once. Pending rows are
        # deliberately scheduled in the future so a Celery beat run will not
        # immediately send the seeded sample messages.
        delivery_statuses = list(NewsEventDelivery.Status.values)
        delivery_contents = [
            obj for obj in created
            if obj.status in (NewsEvent.Status.SCHEDULED, NewsEvent.Status.PUBLISHED)
        ]
        if not delivery_contents:
            raise CommandError("Could not create eligible sample content for delivery rows.")

        channels = [
            NewsEventDelivery.Channel.EMAIL,
            NewsEventDelivery.Channel.IN_APP,
            NewsEventDelivery.Channel.EMAIL,
            NewsEventDelivery.Channel.IN_APP,
            NewsEventDelivery.Channel.EMAIL,
            NewsEventDelivery.Channel.IN_APP,
        ]

        for index, delivery_status in enumerate(delivery_statuses):
            obj = delivery_contents[index % len(delivery_contents)]
            delivery_type = NewsEventDelivery.DeliveryType.ANNOUNCEMENT
            reminder_rule = None

            if index == 3 and obj.is_event:
                reminder_rule = obj.reminder_rules.first()
                if reminder_rule:
                    delivery_type = NewsEventDelivery.DeliveryType.REMINDER

            scheduled_for = now + timedelta(days=2 + index, minutes=index)
            sent_at = now - timedelta(hours=index + 1) if delivery_status == NewsEventDelivery.Status.SENT else None
            last_attempt_at = (
                now - timedelta(minutes=index + 5)
                if delivery_status in (
                    NewsEventDelivery.Status.PROCESSING,
                    NewsEventDelivery.Status.SENT,
                    NewsEventDelivery.Status.FAILED,
                )
                else None
            )

            NewsEventDelivery.objects.create(
                content=obj,
                reminder_rule=reminder_rule,
                delivery_type=delivery_type,
                channel=channels[index],
                scheduled_for=scheduled_for,
                status=delivery_status,
                sent_at=sent_at,
                last_attempt_at=last_attempt_at,
                attempt_count=(
                    2 if delivery_status == NewsEventDelivery.Status.FAILED
                    else 1 if last_attempt_at else 0
                ),
                error_message=(
                    "Seed example: simulated delivery failure."
                    if delivery_status == NewsEventDelivery.Status.FAILED
                    else "Seed example: delivery cancelled."
                    if delivery_status == NewsEventDelivery.Status.CANCELLED
                    else "Seed example: delivery skipped."
                    if delivery_status == NewsEventDelivery.Status.SKIPPED
                    else ""
                ),
            )

        self.stdout.write(self.style.SUCCESS(
            f"Successfully created {len(created)} News/Event records."
        ))
        self.stdout.write("News/Event statuses:")
        for value, label in NewsEvent.Status.choices:
            count = NewsEvent.objects.filter(
                title__startswith=" ", status=value
            ).count()
            self.stdout.write(f"  {label}: {count}")

        self.stdout.write("Delivery statuses:")
        for value, label in NewsEventDelivery.Status.choices:
            count = NewsEventDelivery.objects.filter(
                content__title__startswith=" ", status=value
            ).count()
            self.stdout.write(f"  {label}: {count}")

        self.stdout.write(self.style.WARNING(
            "No real email or in-app notification was sent. Remove sample rows with --clear."
        ))
