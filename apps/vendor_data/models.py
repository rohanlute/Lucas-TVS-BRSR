from decimal import Decimal
import re
from django.conf import settings
from django.core.validators import (FileExtensionValidator, MaxValueValidator, MinValueValidator,)
from django.db import models
from django.db.models import Q
from django.utils import timezone

PLANT_MODEL = "organizations.Plant"


def _next_generated_code(model, field_name, prefix):
    """Return the next unused four-digit code for a model and prefix."""
    existing_codes = model.objects.filter(
        **{f"{field_name}__startswith": prefix}
    ).values_list(field_name, flat=True)
    highest = max(
        (int(match.group(1)) for code in existing_codes
         if (match := re.fullmatch(rf"{re.escape(prefix)}(\d+)", code))),
        default=0,
    )
    candidate_number = highest + 1
    while True:
        candidate = f"{prefix}{candidate_number:04d}"
        if not model.objects.filter(**{f"{field_name}__iexact": candidate}).exists():
            return candidate
        candidate_number += 1


def format_reporting_period_label(year, frequency, period):
    start_year = int(year[:4])
    if frequency == "ANNUAL" and period == "FULL_YEAR":
        return f"Full Financial Year {year}"
    if frequency == "QUARTERLY":
        ranges = {
            "Q1": ("April", "June", start_year),
            "Q2": ("July", "September", start_year),
            "Q3": ("October", "December", start_year),
            "Q4": ("January", "March", start_year + 1),
        }
        if period in ranges:
            first, last, calendar_year = ranges[period]
            return f"{period} ({first}–{last} {calendar_year})"
    if frequency == "HALF_YEARLY":
        if period == "H1":
            return f"H1 (April–September {start_year})"
        if period == "H2":
            return f"H2 (October {start_year}–March {start_year + 1})"
    return ""


class TimeStampedModel(models.Model):
    """Abstract created/updated timestamps."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class VendorCategory(models.TextChoices):
    RAW_MATERIAL = "RAW_MATERIAL", "Raw material supplier"
    COMPONENT = "COMPONENT", "Component supplier"
    PACKAGING = "PACKAGING", "Packaging"
    LOGISTICS = "LOGISTICS", "Logistics"
    SERVICE = "SERVICE", "Service provider"
    OTHER = "OTHER", "Other"


class Vendor(TimeStampedModel):
    """A supplier/company. Assignments belong to the vendor, not a contact."""

    vendor_code = models.CharField(max_length=50, unique=True, db_index=True)
    vendor_name = models.CharField(max_length=255, db_index=True)
    category = models.CharField(
        max_length=30, choices=VendorCategory.choices, default=VendorCategory.OTHER
    )
    vendor_type = models.CharField(max_length=100, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, default="India", blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    registration_number = models.CharField(max_length=100, blank=True)
    gst_number = models.CharField(max_length=30, blank=True)
    plants = models.ManyToManyField(
        PLANT_MODEL, blank=True, related_name="brsr_vendors"
    )
    is_active = models.BooleanField(default=True, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_brsr_vendors",
    )

    class Meta:
        ordering = ["vendor_name"]
        indexes = [
            models.Index(fields=["vendor_name", "is_active"]),
            models.Index(fields=["vendor_code", "is_active"]),
        ]

    def save(self, *args, **kwargs):
        if not self.vendor_code:
            year = timezone.now().year
            self.vendor_code = _next_generated_code(
                type(self), "vendor_code", f"VEN-{year}-"
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vendor_code} - {self.vendor_name}"


class VendorContact(TimeStampedModel):
    """
    A vendor data filler/contact.

    A vendor may have many contacts. Each contact may be linked to one Django
    user account for portal authentication. A contact can be invited to an
    assignment without being made responsible for every question.
    """

    vendor = models.ForeignKey(
        Vendor, on_delete=models.CASCADE, related_name="contacts"
    )
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=30, blank=True)
    designation = models.CharField(max_length=120, blank=True)
    department = models.CharField(max_length=120, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="brsr_vendor_contact",
    )
    is_primary = models.BooleanField(default=False)
    can_fill_data = models.BooleanField(default=True)
    can_view_assignments = models.BooleanField(default=True)
    can_submit_assignment = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True, db_index=True)
    last_portal_login_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["vendor__vendor_name", "-is_primary", "full_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["vendor", "email"], name="uniq_vendor_contact_email"
            ),
            models.UniqueConstraint(
                fields=["vendor"],
                condition=Q(is_primary=True),
                name="uniq_primary_contact_per_vendor",
            ),
        ]
        indexes = [
            models.Index(fields=["vendor", "is_active"]),
            models.Index(fields=["email", "is_active"]),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.vendor.vendor_code})"


class VendorQuestionCategory(TimeStampedModel):
    """Configurable question categories: Environment, Social, etc."""

    name = models.CharField(max_length=100, unique=True)
    code = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "name"]
        verbose_name_plural = "Vendor question categories"

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = _next_generated_code(type(self), "code", "CAT-")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class AnswerType(models.TextChoices):
    SHORT_TEXT = "SHORT_TEXT", "Short text"
    LONG_TEXT = "LONG_TEXT", "Long text"
    NUMBER = "NUMBER", "Number"
    DATE = "DATE", "Date"
    YES_NO = "YES_NO", "Yes / No"
    SINGLE_SELECT = "SINGLE_SELECT", "Single select"
    MULTI_SELECT = "MULTI_SELECT", "Multi-select"
    FILE = "FILE", "File upload"
    TABLE = "TABLE", "Table"


class VendorQuestion(TimeStampedModel):
    """
    Reusable question-library record.

    When changing a question that has been used, create a new version (or clone
    it) rather than rewriting the old wording. Assignments store their own
    complete snapshot in VendorAssignmentQuestion.
    """

    question_code = models.CharField(max_length=50, db_index=True)
    version = models.PositiveIntegerField(default=1)
    question_text = models.TextField()
    category = models.ForeignKey(
        VendorQuestionCategory,
        on_delete=models.PROTECT,
        related_name="questions",
    )
    answer_type = models.CharField(
        max_length=20, choices=AnswerType.choices, default=AnswerType.SHORT_TEXT
    )
    help_text = models.TextField(blank=True)
    example = models.TextField(blank=True)
    is_required = models.BooleanField(default=False)
    table_configuration = models.JSONField(default=dict, blank=True)
    validation_rules = models.JSONField(default=dict, blank=True)
    conditional_rules = models.JSONField(default=dict, blank=True)
    display_order = models.PositiveIntegerField(default=0)
    reporting_year = models.CharField(max_length=9, blank=True)
    supersedes = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="newer_versions",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_vendor_questions",
    )

    class Meta:
        ordering = ["category__display_order", "display_order", "question_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["question_code", "version"],
                name="uniq_vendor_question_code_version",
            )
        ]
        indexes = [
            models.Index(fields=["category", "is_active"]),
            models.Index(fields=["reporting_year", "is_active"]),
        ]

    def save(self, *args, **kwargs):
        if not self.question_code:
            self.question_code = _next_generated_code(
                type(self), "question_code", "QUE-"
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.question_code} v{self.version}"


class VendorQuestionOption(TimeStampedModel):
    """Selectable choices for SINGLE_SELECT and MULTI_SELECT questions."""

    question = models.ForeignKey(
        VendorQuestion, on_delete=models.CASCADE, related_name="options"
    )
    label = models.CharField(max_length=255)
    value = models.CharField(max_length=150)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "label"]
        constraints = [
            models.UniqueConstraint(
                fields=["question", "value"], name="uniq_question_option_value"
            )
        ]

    def __str__(self):
        return f"{self.question.question_code}: {self.label}"


class VendorQuestionSet(TimeStampedModel):
    """Reusable named group of questions used by the assignment wizard."""

    name = models.CharField(max_length=200)
    code = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    questions = models.ManyToManyField(
        VendorQuestion,
        through="VendorQuestionSetItem",
        related_name="question_sets",
        blank=True,
    )
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_vendor_question_sets",
    )

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.code:
            self.code = _next_generated_code(type(self), "code", "QSET-")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class VendorQuestionSetItem(models.Model):
    question_set = models.ForeignKey(
        VendorQuestionSet, on_delete=models.CASCADE, related_name="items"
    )
    question = models.ForeignKey(
        VendorQuestion, on_delete=models.PROTECT, related_name="question_set_items"
    )
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["question_set", "question"],
                name="uniq_question_in_vendor_question_set",
            )
        ]


class AssignmentStatus(models.TextChoices):
    ASSIGNED = "ASSIGNED", "Assigned"
    IN_PROGRESS = "IN_PROGRESS", "In Progress"
    SUBMITTED = "SUBMITTED", "Submitted"
    OVERDUE = "OVERDUE", "Overdue"
    CANCELLED = "CANCELLED", "Cancelled"
    CLOSED = "CLOSED", "Closed"


class ReportingPeriodType(models.TextChoices):
    ANNUAL = "ANNUAL", "Annual"
    QUARTERLY = "QUARTERLY", "Quarterly"
    HALF_YEARLY = "HALF_YEARLY", "Half-yearly"
    CUSTOM = "CUSTOM", "Custom"


class VendorAssignment(TimeStampedModel):
    """
    One assignment per vendor. Multiple contacts and multiple questions belong
    to this assignment. There is deliberately no review/approval state.
    """

    assignment_code = models.CharField(max_length=50, unique=True, db_index=True)
    vendor = models.ForeignKey(
        Vendor, on_delete=models.PROTECT, related_name="assignments"
    )
    title = models.CharField(max_length=255)
    purpose = models.TextField(blank=True)
    reporting_year = models.CharField(max_length=9, db_index=True)
    reporting_period_type = models.CharField(
        max_length=20,
        choices=ReportingPeriodType.choices,
        default=ReportingPeriodType.ANNUAL,
    )
    reporting_period = models.CharField(max_length=100, default="FULL_YEAR")
    reporting_period_label = models.CharField(
        max_length=100, blank=True,
        help_text="Generated from the reporting year, frequency, and period.",
    )
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    plants = models.ManyToManyField(
        PLANT_MODEL, blank=True, related_name="brsr_vendor_assignments"
    )
    due_at = models.DateTimeField()
    instructions = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=AssignmentStatus.choices,
        default=AssignmentStatus.ASSIGNED,
        db_index=True,
    )
    version = models.PositiveIntegerField(default=1)
    parent_assignment = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="new_versions",
    )
    question_set = models.ForeignKey(
        VendorQuestionSet,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assignments",
    )
    question_set_signature = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        help_text="SHA-256 signature of the selected question/version set.",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_vendor_assignments",
    )
    assigned_at = models.DateTimeField(default=timezone.now)
    first_started_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField(null=True, blank=True)
    invitation_sent_at = models.DateTimeField(null=True, blank=True)
    allow_shared_access = models.BooleanField(
        default=True,
        help_text="If true, active assigned contacts can work on all questions.",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["vendor", "reporting_year", "status"]),
            models.Index(fields=["status", "due_at"]),
            models.Index(fields=["reporting_year", "due_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "vendor",
                    "reporting_year",
                    "reporting_period",
                    "question_set",
                    "version",
                ],
                condition=~Q(status=AssignmentStatus.CANCELLED),
                name="uniq_vda_period_qset_ver",
            )
        ]

    def save(self, *args, **kwargs):
        if not self.assignment_code:
            year = timezone.now().year
            self.assignment_code = _next_generated_code(
                type(self), "assignment_code", f"VDA-{year}-"
            )
        generated_label = format_reporting_period_label(
            self.reporting_year,
            self.reporting_period_type,
            self.reporting_period,
        )
        if generated_label:
            self.reporting_period_label = generated_label
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.assignment_code} - {self.vendor.vendor_name}"

    @property
    def is_editable_by_vendor(self):
        return self.status in {
            AssignmentStatus.ASSIGNED,
            AssignmentStatus.IN_PROGRESS,
            AssignmentStatus.OVERDUE,
        }

    @property
    def is_overdue(self):
        return (
            self.due_at < timezone.now()
            and self.status
            in {AssignmentStatus.ASSIGNED, AssignmentStatus.IN_PROGRESS}
        )

    def refresh_status_from_dates(self, save=True):
        """Apply deadline status without changing submitted/closed/cancelled."""
        if self.status in {
            AssignmentStatus.SUBMITTED,
            AssignmentStatus.CLOSED,
            AssignmentStatus.CANCELLED,
        }:
            return self.status

        if self.due_at < timezone.now():
            self.status = AssignmentStatus.OVERDUE
        elif self.responses.filter(
            Q(answer_text__gt="")
            | Q(answer_number__isnull=False)
            | Q(answer_date__isnull=False)
            | Q(answer_boolean__isnull=False)
            | ~Q(answer_json={})
        ).exists():
            self.status = AssignmentStatus.IN_PROGRESS
        else:
            self.status = AssignmentStatus.ASSIGNED

        if save:
            self.save(update_fields=["status", "updated_at"])
        return self.status


class AssignmentContactRole(models.TextChoices):
    SHARED = "SHARED", "Shared assignment access"
    RESPONSIBLE = "RESPONSIBLE", "Question responsibility"


class VendorAssignmentContact(TimeStampedModel):
    """Contacts invited/authorized to participate in a vendor assignment."""

    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.CASCADE, related_name="contacts"
    )
    vendor_contact = models.ForeignKey(
        VendorContact, on_delete=models.PROTECT, related_name="assignment_links"
    )
    access_role = models.CharField(
        max_length=20,
        choices=AssignmentContactRole.choices,
        default=AssignmentContactRole.SHARED,
    )
    can_edit = models.BooleanField(default=True)
    can_submit = models.BooleanField(default=True)
    is_primary_coordinator = models.BooleanField(default=False)
    invited_at = models.DateTimeField(null=True, blank=True)
    invitation_status = models.CharField(max_length=20, default="PENDING")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-is_primary_coordinator", "vendor_contact__full_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["assignment", "vendor_contact"],
                name="uniq_contact_per_vendor_assignment",
            ),
            models.UniqueConstraint(
                fields=["assignment"],
                condition=Q(is_primary_coordinator=True),
                name="uniq_primary_contact_per_assignment",
            ),
        ]

    def clean(self):
        if self.assignment_id and self.vendor_contact_id:
            if self.assignment.vendor_id != self.vendor_contact.vendor_id:
                from django.core.exceptions import ValidationError
                raise ValidationError(
                    "The selected contact must belong to the assignment vendor."
                )

    def __str__(self):
        return f"{self.vendor_contact} - {self.assignment.assignment_code}"


class VendorAssignmentQuestion(TimeStampedModel):
    """
    Immutable-in-practice question snapshot received by the vendor.

    The source question is retained for traceability, while all display and
    validation fields are copied here so later library edits do not alter old
    assignments.
    """

    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.CASCADE, related_name="assigned_questions"
    )
    source_question = models.ForeignKey(
        VendorQuestion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assignment_snapshots",
    )
    question_code = models.CharField(max_length=50)
    question_version = models.PositiveIntegerField(default=1)
    question_text = models.TextField()
    category_name = models.CharField(max_length=100)
    answer_type = models.CharField(max_length=20, choices=AnswerType.choices)
    is_required = models.BooleanField(default=False)
    help_text = models.TextField(blank=True)
    example = models.TextField(blank=True)
    options_snapshot = models.JSONField(default=list, blank=True)
    table_configuration_snapshot = models.JSONField(default=dict, blank=True)
    validation_snapshot = models.JSONField(default=dict, blank=True)
    conditional_snapshot = models.JSONField(default=dict, blank=True)
    display_order = models.PositiveIntegerField(default=0)
    reporting_year = models.CharField(max_length=9, blank=True)

    class Meta:
        ordering = ["display_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["assignment", "question_code", "question_version"],
                name="uniq_question_version_per_assignment",
            )
        ]
        indexes = [
            models.Index(fields=["assignment", "category_name"]),
        ]

    def __str__(self):
        return f"{self.assignment.assignment_code} - {self.question_code} v{self.question_version}"


class VendorQuestionResponsibility(TimeStampedModel):
    """Optional question-level responsibility for a particular vendor contact."""

    assignment_question = models.ForeignKey(
        VendorAssignmentQuestion,
        on_delete=models.CASCADE,
        related_name="responsibilities",
    )
    vendor_contact = models.ForeignKey(
        VendorContact,
        on_delete=models.PROTECT,
        related_name="question_responsibilities",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_vendor_question_responsibilities",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assignment_question", "vendor_contact"],
                name="uniq_contact_responsibility_per_question",
            )
        ]

    def clean(self):
        if self.assignment_question_id and self.vendor_contact_id:
            assignment_vendor_id = self.assignment_question.assignment.vendor_id
            if assignment_vendor_id != self.vendor_contact.vendor_id:
                from django.core.exceptions import ValidationError
                raise ValidationError(
                    "The responsible contact must belong to the assignment vendor."
                )

    def __str__(self):
        return f"{self.assignment_question} -> {self.vendor_contact}"


class VendorResponse(TimeStampedModel):
    """
    Current answer for one assigned question.

    Keep one response row per assignment-question. The history model below
    records every meaningful change; these actor fields are convenient
    denormalized fields for list/detail screens.
    """

    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.CASCADE, related_name="responses"
    )
    assignment_question = models.OneToOneField(
        VendorAssignmentQuestion,
        on_delete=models.CASCADE,
        related_name="response",
    )

    # Typed answer fields. Only the field appropriate to answer_type should
    # normally be populated. JSON is used for select/multi-select/table data.
    answer_text = models.TextField(blank=True)
    answer_number = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True
    )
    answer_date = models.DateField(null=True, blank=True)
    answer_boolean = models.BooleanField(null=True, blank=True)
    answer_json = models.JSONField(default=dict, blank=True)

    first_answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="first_answered_vendor_responses",
    )
    first_answered_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="first_answered_responses",
    )
    first_answered_at = models.DateTimeField(null=True, blank=True)

    last_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="last_updated_vendor_responses",
    )
    last_updated_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="last_updated_responses",
    )
    last_answered_at = models.DateTimeField(null=True, blank=True)

    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="submitted_vendor_responses",
    )
    submitted_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="submitted_responses",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    is_draft = models.BooleanField(default=True)
    last_saved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["assignment_question__display_order"]
        indexes = [
            models.Index(fields=["assignment", "is_draft"]),
            models.Index(fields=["last_updated_contact", "last_answered_at"]),
        ]

    def clean(self):
        if (
            self.assignment_id
            and self.assignment_question_id
            and self.assignment_id != self.assignment_question.assignment_id
        ):
            from django.core.exceptions import ValidationError
            raise ValidationError(
                "Response assignment must match its assigned question."
            )

    def get_answer_value(self):
        """Return the populated answer in a consistent Python representation."""
        if self.answer_number is not None:
            return self.answer_number
        if self.answer_date is not None:
            return self.answer_date
        if self.answer_boolean is not None:
            return self.answer_boolean
        if self.answer_text != "":
            return self.answer_text
        if self.answer_json not in (None, {}, []):
            return self.answer_json
        return None

    def set_answer_value(self, value):
        """Clear typed fields and set the field appropriate to answer_type."""
        self.answer_text = ""
        self.answer_number = None
        self.answer_date = None
        self.answer_boolean = None
        self.answer_json = {}

        answer_type = self.assignment_question.answer_type

        if value is None or value == "":
            return

        if answer_type in {AnswerType.SHORT_TEXT, AnswerType.LONG_TEXT}:
            self.answer_text = str(value)
        elif answer_type == AnswerType.NUMBER:
            self.answer_number = Decimal(str(value))
        elif answer_type == AnswerType.DATE:
            self.answer_date = value
        elif answer_type == AnswerType.YES_NO:
            if isinstance(value, bool):
                self.answer_boolean = value
            else:
                normalized = str(value).strip().lower()
                if normalized in {"yes", "true", "1"}:
                    self.answer_boolean = True
                elif normalized in {"no", "false", "0"}:
                    self.answer_boolean = False
                else:
                    raise ValueError("Yes/No answer must be Yes or No.")
        else:
            self.answer_json = value

    @property
    def is_answered(self):
        value = self.get_answer_value()
        return value is not None and value != "" and value != [] and value != {}


class EvidenceFileType(models.TextChoices):
    PDF = "PDF", "PDF"
    PNG = "PNG", "PNG"
    JPG = "JPG", "JPG"
    JPEG = "JPEG", "JPEG"
    XLS = "XLS", "Excel"
    XLSX = "XLSX", "Excel"
    DOC = "DOC", "Word"
    DOCX = "DOCX", "Word"
    OTHER = "OTHER", "Other"


def vendor_evidence_upload_to(instance, filename):
    vendor_code = instance.response.assignment.vendor.vendor_code
    assignment_code = instance.response.assignment.assignment_code
    question_code = instance.response.assignment_question.question_code
    return (
        f"vendor-data/{vendor_code}/{assignment_code}/"
        f"{question_code}/{filename}"
    )


class VendorResponseEvidence(TimeStampedModel):
    """One answer may have multiple supporting files."""

    response = models.ForeignKey(
        VendorResponse, on_delete=models.CASCADE, related_name="evidence"
    )
    file = models.FileField(
        upload_to=vendor_evidence_upload_to,
        validators=[
            FileExtensionValidator(
                allowed_extensions=[
                    "pdf", "png", "jpg", "jpeg", "xls", "xlsx", "doc", "docx"
                ]
            )
        ],
    )
    original_filename = models.CharField(max_length=255)
    file_type = models.CharField(
        max_length=10, choices=EvidenceFileType.choices, default=EvidenceFileType.OTHER
    )
    file_size = models.PositiveBigIntegerField(default=0)
    description = models.CharField(max_length=500, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_vendor_response_evidence",
    )
    uploaded_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_response_evidence",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["response", "is_active"])]

    def __str__(self):
        return self.original_filename or self.file.name


class ResponseAction(models.TextChoices):
    CREATED = "CREATED", "Answer created"
    DRAFT_SAVED = "DRAFT_SAVED", "Draft saved"
    UPDATED = "UPDATED", "Answer updated"
    EVIDENCE_UPLOADED = "EVIDENCE_UPLOADED", "Evidence uploaded"
    EVIDENCE_REMOVED = "EVIDENCE_REMOVED", "Evidence removed"
    SUBMITTED = "SUBMITTED", "Response submitted"
    REOPENED = "REOPENED", "Response reopened"


class VendorResponseHistory(models.Model):
    """
    Append-only question-level audit log.

    Store JSON-safe old/new answer snapshots. Do not delete history when an
    answer is changed or an evidence file is removed.
    """

    response = models.ForeignKey(
        VendorResponse, on_delete=models.PROTECT, related_name="history"
    )
    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.PROTECT, related_name="response_history"
    )
    vendor_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="response_history",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendor_response_history",
    )
    action = models.CharField(max_length=25, choices=ResponseAction.choices)
    previous_answer = models.JSONField(null=True, blank=True)
    new_answer = models.JSONField(null=True, blank=True)
    change_summary = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["assignment", "created_at"]),
            models.Index(fields=["response", "created_at"]),
            models.Index(fields=["vendor_contact", "created_at"]),
        ]

    @staticmethod
    def _answer_from_snapshot(snapshot):
        if not isinstance(snapshot, dict):
            return snapshot

        answer_fields = (
            "answer_number",
            "answer_date",
            "answer_boolean",
            "answer_text",
            "answer_json",
        )
        if not any(field in snapshot for field in answer_fields):
            return snapshot

        for field in answer_fields:
            value = snapshot.get(field)
            if value is not None and value != "" and value not in ({}, []):
                return value
        return None

    @property
    def previous_answer_display(self):
        return self._answer_from_snapshot(self.previous_answer)

    @property
    def new_answer_display(self):
        return self._answer_from_snapshot(self.new_answer)

    def __str__(self):
        actor = self.vendor_contact or self.user or "System"
        return f"{self.response_id} - {self.action} - {actor}"


class SubmissionStatus(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Submitted"
    SUPERSEDED = "SUPERSEDED", "Superseded"


class VendorSubmission(models.Model):
    """
    Consolidated submission event for an assignment.

    Normally one submission record exists per assignment. If the assignment
    is reopened and submitted again, retain the earlier record and create a
    new submission event; mark the older one SUPERSEDED.
    """

    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.PROTECT, related_name="submission_records"
    )
    confirmation_id = models.CharField(max_length=60, unique=True, db_index=True)
    submitted_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendor_submission_events",
    )
    submitted_by_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendor_submissions",
    )
    submitted_at = models.DateTimeField(default=timezone.now, db_index=True)
    status = models.CharField(
        max_length=15,
        choices=SubmissionStatus.choices,
        default=SubmissionStatus.SUBMITTED,
    )
    total_questions = models.PositiveIntegerField(default=0)
    answered_questions = models.PositiveIntegerField(default=0)
    submission_snapshot = models.JSONField(
        default=dict,
        blank=True,
        help_text="Optional frozen submission manifest/metadata; answers remain in response records.",
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        indexes = [
            models.Index(fields=["assignment", "submitted_at"]),
        ]

    def __str__(self):
        return self.confirmation_id


class ReminderType(models.TextChoices):
    INVITATION = "INVITATION", "Initial invitation"
    REMINDER_1 = "REMINDER_1", "Reminder 1"
    REMINDER_2 = "REMINDER_2", "Reminder 2"
    DUE_DATE = "DUE_DATE", "Due date reminder"
    OVERDUE = "OVERDUE", "Overdue reminder"
    RESENT = "RESENT", "Invitation resent"


class DeliveryStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    SENT = "SENT", "Sent"
    DELIVERED = "DELIVERED", "Delivered"
    FAILED = "FAILED", "Failed"
    BOUNCED = "BOUNCED", "Bounced"


class VendorAssignmentReminder(models.Model):
    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.CASCADE, related_name="reminders"
    )
    vendor_contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assignment_reminders",
    )
    reminder_type = models.CharField(max_length=20, choices=ReminderType.choices)
    recipient_email = models.EmailField()
    scheduled_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivery_status = models.CharField(
        max_length=15,
        choices=DeliveryStatus.choices,
        default=DeliveryStatus.PENDING,
    )
    provider_message_id = models.CharField(max_length=255, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["assignment", "delivery_status"]),
            models.Index(fields=["scheduled_at", "delivery_status"]),
        ]

    def __str__(self):
        return f"{self.assignment.assignment_code} - {self.reminder_type}"


class AssignmentAuditAction(models.TextChoices):
    CREATED = "CREATED", "Assignment created"
    UPDATED = "UPDATED", "Assignment details updated"
    INVITATION_SENT = "INVITATION_SENT", "Invitation sent"
    REMINDER_SENT = "REMINDER_SENT", "Reminder sent"
    DUE_DATE_EXTENDED = "DUE_DATE_EXTENDED", "Due date extended"
    REOPENED = "REOPENED", "Assignment reopened"
    CANCELLED = "CANCELLED", "Assignment cancelled"
    CLOSED = "CLOSED", "Assignment closed"
    CONTACT_ADDED = "CONTACT_ADDED", "Contact added"
    CONTACT_REMOVED = "CONTACT_REMOVED", "Contact removed"
    QUESTION_ADDED = "QUESTION_ADDED", "Question added"
    QUESTION_REMOVED = "QUESTION_REMOVED", "Question removed"
    SUBMITTED = "SUBMITTED", "Assignment submitted"


class VendorAssignmentAudit(models.Model):
    """Audit trail for assignment lifecycle and internal administrative actions."""

    assignment = models.ForeignKey(
        VendorAssignment, on_delete=models.PROTECT, related_name="audit_logs"
    )
    action = models.CharField(max_length=30, choices=AssignmentAuditAction.choices)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendor_assignment_audit_actions",
    )
    old_value = models.JSONField(null=True, blank=True)
    new_value = models.JSONField(null=True, blank=True)
    reason = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["assignment", "created_at"]),
        ]

    def __str__(self):
        return f"{self.assignment.assignment_code} - {self.action}"


class VendorAuditAction(models.TextChoices):
    CREATED = "CREATED", "Created"
    UPDATED = "UPDATED", "Updated"
    DEACTIVATED = "DEACTIVATED", "Deactivated"
    REACTIVATED = "REACTIVATED", "Reactivated"
    CONTACT_ADDED = "CONTACT_ADDED", "Contact added"
    CONTACT_UPDATED = "CONTACT_UPDATED", "Contact updated"
    CONTACT_DEACTIVATED = "CONTACT_DEACTIVATED", "Contact deactivated"


class VendorAuditLog(models.Model):
    """Audit trail for vendor master and contact changes."""

    vendor = models.ForeignKey(
        Vendor, on_delete=models.PROTECT, related_name="audit_logs"
    )
    contact = models.ForeignKey(
        VendorContact,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=30, choices=VendorAuditAction.choices)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="vendor_master_audit_actions",
    )
    old_value = models.JSONField(null=True, blank=True)
    new_value = models.JSONField(null=True, blank=True)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["vendor", "created_at"])]

    def __str__(self):
        return f"{self.vendor.vendor_code} - {self.action}"


class PortalTokenPurpose(models.TextChoices):
    INVITATION = "INVITATION", "Initial invitation"
    SIGN_IN = "SIGN_IN", "One-time sign-in"


class VendorPortalToken(models.Model):
    """
    Store only a hash of a one-time invitation/sign-in token or OTP.

    Generate a cryptographically random token/code in a service, hash it before
    saving, email the raw value, and set expires_at. Never store a permanent
    login token or authenticate a user directly from an expired token.
    """

    vendor_contact = models.ForeignKey(
        VendorContact, on_delete=models.CASCADE, related_name="portal_tokens"
    )
    assignment = models.ForeignKey(
        VendorAssignment,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="portal_tokens",
    )
    purpose = models.CharField(max_length=15, choices=PortalTokenPurpose.choices)
    token_hash = models.CharField(max_length=128, unique=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["vendor_contact", "purpose", "expires_at"]),
        ]

    @property
    def is_valid(self):
        now = timezone.now()
        return (
            self.consumed_at is None
            and self.revoked_at is None
            and self.expires_at > now
            and self.failed_attempts < self.max_attempts
        )

    def __str__(self):
        return f"{self.vendor_contact.email} - {self.purpose}"
