from django import forms
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory
from django.utils import timezone
from .models import *
from .table_questions import normalize_table_configuration, validate_table_response


DATE_INPUT = forms.DateInput(attrs={"type": "date", "class": "form-control"})
DATETIME_INPUT = forms.DateTimeInput(
    attrs={"type": "datetime-local", "class": "form-control"},
    format="%Y-%m-%dT%H:%M",
)

PLACEHOLDER_EXAMPLES = {
    "vendor_name": "e.g. ABC Components Pvt. Ltd.",
    "vendor_type": "e.g. IT services",
    "address": "e.g. Plot 12, Industrial Estate",
    "city": "e.g. Chennai",
    "state": "e.g. Tamil Nadu",
    "country": "e.g. India",
    "postal_code": "e.g. 600058",
    "registration_number": "e.g. U12345TN2020PLC123456",
    "gst_number": "e.g. 22AAAAA0000A1Z5",
    "full_name": "e.g. Priya Sharma",
    "email": "e.g. priya@example.com",
    "phone": "e.g. +91 98765 43210",
    "designation": "e.g. Sustainability Manager",
    "department": "e.g. EHS",
    "question_text": "Enter the question vendors will answer",
    "help_text": "e.g. Include grid and renewable electricity",
    "example": "e.g. 1250000 kWh",
    "brsr_principle": "e.g. Principle 6",
    "brsr_disclosure": "e.g. Essential Indicator 1",
    "brsr_metric": "e.g. Total electricity consumed",
    "unit": "e.g. kWh",
    "name": "e.g. Environment",
    "code": "e.g. environment",
    "description": "e.g. Environmental disclosures and metrics",
    "reporting_year": "e.g. FY 2026-27",
    "title": "e.g. FY 2026-27 BRSR data collection",
    "purpose": "e.g. Annual supplier BRSR disclosure",
    "reporting_period_label": "e.g. FY 2026-27",
    "answer_text": "Enter your response",
    "answer_number": "e.g. 1250000",
    "reason": "Explain why this action is needed",
}

REPORTING_PERIOD_CHOICES = [
    ("FULL_YEAR", "Full Financial Year"),
    ("Q1", "Q1"), ("Q2", "Q2"), ("Q3", "Q3"), ("Q4", "Q4"),
    ("H1", "H1"), ("H2", "H2"),
    ("CUSTOM", "Custom period"),
]
PERIODS_BY_FREQUENCY = {
    ReportingPeriodType.ANNUAL: {"FULL_YEAR"},
    ReportingPeriodType.QUARTERLY: {"Q1", "Q2", "Q3", "Q4"},
    ReportingPeriodType.HALF_YEARLY: {"H1", "H2"},
    ReportingPeriodType.CUSTOM: {"CUSTOM"},
}


def _financial_year_choices(existing_year=""):
    today = timezone.localdate()
    current_start = today.year if today.month >= 4 else today.year - 1
    years = [f"{year}-{(year + 1) % 100:02d}" for year in range(current_start, 1999, -1)]
    if existing_year and existing_year not in years:
        years.insert(0, existing_year)
    return [(year, year) for year in years]


def _current_financial_year():
    today = timezone.localdate()
    start = today.year if today.month >= 4 else today.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def _generated_reporting_period_label(year, frequency, period):
    return format_reporting_period_label(year, frequency, period)


def _has_duplicate_assignment(form, cleaned):
    vendor = cleaned.get("vendor")
    question_set = cleaned.get("question_set")
    if not vendor or not question_set:
        return False
    assignments = VendorAssignment.objects.filter(
        vendor=vendor,
        reporting_year=cleaned.get("reporting_year"),
        reporting_period=cleaned.get("reporting_period"),
        question_set=question_set,
        version=form.instance.version or 1,
    ).exclude(status=AssignmentStatus.CANCELLED)
    if form.instance.pk:
        assignments = assignments.exclude(pk=form.instance.pk)
    return assignments.exists()


def add_bootstrap_classes(form):
    """Apply shared classes and useful prompts without replacing custom attrs."""
    for name, field in form.fields.items():
        widget = field.widget
        if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect)):
            css_class = "form-check-input" if isinstance(widget, forms.CheckboxInput) else ""
        elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
            css_class = "form-select"
        else:
            css_class = "form-control"
        if css_class:
            existing = widget.attrs.get("class", "")
            widget.attrs["class"] = f"{existing} {css_class}".strip()

        label = str(field.label or "").strip().lower()
        if isinstance(field, forms.ModelMultipleChoiceField):
            if name == "plants":
                field.queryset = field.queryset.exclude(name__iexact="Select plants")
            else:
                widget.attrs.setdefault("data-placeholder", f"Select {label}" if label else "Select options")
        elif isinstance(field, forms.ModelChoiceField):
            field.empty_label = f"Select {label}" if label else "Select an option"
            widget.attrs.setdefault("data-placeholder", field.empty_label)
        elif isinstance(widget, forms.SelectMultiple):
            if name != "plants":
                widget.attrs.setdefault("data-placeholder", f"Select {label}" if label else "Select options")
        elif isinstance(widget, forms.Select) and hasattr(field, "choices"):
            choices = list(field.choices)
            prompt = f"Select {label}" if label else "Select an option"
            if choices and str(choices[0][0]) == "":
                choices[0] = ("", prompt)
                field.choices = choices
            elif field.required:
                field.choices = [("", prompt), *choices]

        placeholder_widgets = (
            forms.TextInput,
            forms.EmailInput,
            forms.URLInput,
            forms.NumberInput,
            forms.DateInput,
            forms.DateTimeInput,
            forms.TimeInput,
            forms.Textarea,
            forms.PasswordInput,
        )
        if isinstance(widget, placeholder_widgets):
            prompt_verb = "Select" if isinstance(widget, (forms.DateInput, forms.DateTimeInput, forms.TimeInput)) else "Enter"
            placeholder = PLACEHOLDER_EXAMPLES.get(name)
            widget.attrs.setdefault(
                "placeholder",
                placeholder or (f"{prompt_verb} {label}" if label else f"{prompt_verb} a value"),
            )
        elif isinstance(widget, forms.FileInput):
            widget.attrs.setdefault("title", f"Choose {label}" if label else "Choose a file")


class BootstrapFormMixin:
    """Mixin to add consistent Bootstrap classes to ModelForms and Forms."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        add_bootstrap_classes(self)


# -----------------------------------------------------------------------------
# Vendor directory
# -----------------------------------------------------------------------------

class VendorForm(BootstrapFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk and not self.is_bound:
            self.initial["category"] = self.fields["category"].choices[0][0]
        self.fields["vendor_type"].label = "Other category type"
        self.fields["vendor_type"].help_text = "Specify the vendor category when Other is selected."
        self.fields["vendor_type"].widget.attrs["placeholder"] = "e.g. IT services"

    class Meta:
        model = Vendor
        fields = [
            "vendor_name",
            "category",
            "vendor_type",
            "address",
            "city",
            "state",
            "country",
            "postal_code",
            "registration_number",
            "gst_number",
            "plants",
            "is_active",
            "notes",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_vendor_name(self):
        return self.cleaned_data["vendor_name"].strip()

    def clean_gst_number(self):
        value = self.cleaned_data.get("gst_number", "").strip().upper()
        if value and len(value) != 15:
            raise ValidationError("GST number must contain 15 characters.")
        return value


class VendorContactForm(BootstrapFormMixin, forms.ModelForm):
    """Contact details only; portal account creation/linking belongs to invite flow."""

    class Meta:
        model = VendorContact
        fields = [
            "vendor",
            "full_name",
            "email",
            "phone",
            "designation",
            "department",
            "is_primary",
            "can_fill_data",
            "can_view_assignments",
            "can_submit_assignment",
            "is_active",
        ]
        widgets = {
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    def __init__(self, *args, vendor=None, **kwargs):
        super().__init__(*args, **kwargs)
        if vendor is not None:
            self.fields["vendor"].initial = vendor
            self.fields["vendor"].disabled = True
        self.fields["vendor"].queryset = Vendor.objects.filter(is_active=True)

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean(self):
        cleaned = super().clean()
        vendor = cleaned.get("vendor")
        is_primary = cleaned.get("is_primary")
        if vendor and is_primary:
            qs = VendorContact.objects.filter(vendor=vendor, is_primary=True)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error("is_primary", "This vendor already has a primary contact.")
        return cleaned


class VendorContactForVendorForm(VendorContactForm):
    """Convenience form for a contact-create page nested under one vendor."""

    class Meta(VendorContactForm.Meta):
        fields = [
            "full_name", "email", "phone", "designation", "department",
            "is_primary", "can_fill_data", "can_view_assignments",
            "can_submit_assignment", "is_active",
        ]


# -----------------------------------------------------------------------------
# Question categories and question library
# -----------------------------------------------------------------------------

class VendorQuestionCategoryForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = VendorQuestionCategory
        fields = ["name", "description", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class VendorQuestionForm(BootstrapFormMixin, forms.ModelForm):
    """Reusable question definition shown in the question library."""

    table_configuration = forms.JSONField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = VendorQuestion
        fields = [
            "version",
            "question_text",
            "category",
            "answer_type",
            "help_text",
            "example",
            "is_required",
            "table_configuration",
            "is_active",
        ]
        widgets = {
            "question_text": forms.Textarea(attrs={"rows": 3}),
            "help_text": forms.Textarea(attrs={"rows": 2}),
            "example": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = VendorQuestionCategory.objects.filter(is_active=True)
        self.fields["answer_type"].choices = [
            (value, label)
            for value, label in self.fields["answer_type"].choices
            if value != AnswerType.FILE
        ]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("answer_type") == AnswerType.TABLE:
            try:
                cleaned["table_configuration"] = normalize_table_configuration(
                    cleaned.get("table_configuration") or {}
                )
            except ValidationError as error:
                self.add_error("table_configuration", error)
        else:
            cleaned["table_configuration"] = self.instance.table_configuration or {}
        return cleaned

# -----------------------------------------------------------------------------
# Question sets
# -----------------------------------------------------------------------------

class VendorQuestionSetForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = VendorQuestionSet
        fields = ["name", "description", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class VendorQuestionSetItemForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = VendorQuestionSetItem
        fields = ["question"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["question"].queryset = VendorQuestion.objects.filter(is_active=True).select_related("category")


VendorQuestionSetItemFormSet = inlineformset_factory(
    VendorQuestionSet,
    VendorQuestionSetItem,
    form=VendorQuestionSetItemForm,
    extra=1,
    can_delete=True,
    min_num=1,
    validate_min=True,
)


# -----------------------------------------------------------------------------
# Assignment wizard
# -----------------------------------------------------------------------------

class VendorAssignmentForm(BootstrapFormMixin, forms.ModelForm):
    """Main assignment details; question snapshots and status are service-managed."""

    reporting_year = forms.ChoiceField(choices=())
    reporting_period = forms.ChoiceField(choices=REPORTING_PERIOD_CHOICES, required=False)
    reporting_period_label = forms.CharField(required=False)

    class Meta:
        model = VendorAssignment
        fields = [
            "title",
            "vendor",
            "purpose",
            "reporting_year",
            "reporting_period_type",
            "reporting_period",
            "reporting_period_label",
            "plants",
            "due_at",
            "question_set",
            "allow_shared_access",
        ]
        widgets = {
            "purpose": forms.Textarea(attrs={"rows": 2}),
            "due_at": DATETIME_INPUT,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vendor"].queryset = Vendor.objects.filter(is_active=True)
        self.fields["question_set"].queryset = VendorQuestionSet.objects.filter(is_active=True)
        self.fields["reporting_period"].choices = [
            ("", "Select reporting period type"),
            *REPORTING_PERIOD_CHOICES,
        ]
        existing_year = self.instance.reporting_year if self.instance.pk else ""
        self.fields["reporting_year"].choices = _financial_year_choices(existing_year)
        if not self.is_bound and not existing_year:
            self.initial["reporting_year"] = _current_financial_year()
            self.initial["reporting_period_type"] = ""
            self.initial["reporting_period"] = ""
            self.initial["reporting_period_label"] = ""
            label_widget = self.fields["reporting_period_label"].widget
            label_widget.attrs["data-active-placeholder"] = label_widget.attrs.get("placeholder", "")
            label_widget.attrs["placeholder"] = "Select reporting period type"
        frequency = (
            self.data.get(self.add_prefix("reporting_period_type"))
            if self.is_bound else self.initial.get(
                "reporting_period_type", self.instance.reporting_period_type
            )
        )
        is_custom = frequency == ReportingPeriodType.CUSTOM
        self.fields["reporting_period_label"].disabled = not is_custom
        if not self.is_bound:
            period = self.initial.get(
                "reporting_period", self.instance.reporting_period
            )
            if not self.instance.pk and frequency == ReportingPeriodType.ANNUAL:
                period = "FULL_YEAR"
                self.initial["reporting_period"] = period
            year = self.initial.get("reporting_year", existing_year or _current_financial_year())
            if is_custom:
                label = self.instance.reporting_period_label if self.instance.pk else ""
            elif frequency:
                label = _generated_reporting_period_label(year, frequency, period)
            else:
                label = ""
            self.initial["reporting_period_label"] = label
        # Use a consistent local datetime format for datetime-local controls.
        if self.instance and self.instance.pk and self.instance.due_at:
            self.initial["due_at"] = timezone.localtime(self.instance.due_at).strftime("%Y-%m-%dT%H:%M")

    def clean(self):
        cleaned = super().clean()
        due_at = cleaned.get("due_at")
        question_set = cleaned.get("question_set")
        frequency = cleaned.get("reporting_period_type")
        period = cleaned.get("reporting_period")
        if not period:
            period = {
                ReportingPeriodType.ANNUAL: "FULL_YEAR",
                ReportingPeriodType.QUARTERLY: "Q1",
                ReportingPeriodType.HALF_YEARLY: "H1",
                ReportingPeriodType.CUSTOM: "CUSTOM",
            }.get(frequency, "")
        if frequency == ReportingPeriodType.CUSTOM:
            custom_label = (cleaned.get("reporting_period_label") or "").strip()
            if not custom_label:
                self.add_error("reporting_period_label", "Enter a label for the custom reporting period.")
            else:
                cleaned["reporting_period"] = custom_label
                cleaned["reporting_period_label"] = custom_label
        else:
            cleaned["reporting_period"] = period
        if frequency != ReportingPeriodType.CUSTOM and frequency and period not in PERIODS_BY_FREQUENCY.get(frequency, set()):
            self.add_error("reporting_period", "Select a period that matches the reporting frequency.")
        if frequency != ReportingPeriodType.CUSTOM and cleaned.get("reporting_year") and frequency and period:
            cleaned["reporting_period_label"] = _generated_reporting_period_label(
                cleaned["reporting_year"], frequency, period
            )

        if due_at and due_at <= timezone.now() and not self.instance.pk:
            self.add_error("due_at", "Due date must be in the future when creating an assignment.")
        if question_set and not question_set.items.filter(question__is_active=True).exists():
            self.add_error("question_set", "The selected question set does not contain any active questions.")
        if _has_duplicate_assignment(self, cleaned):
            self.add_error(
                "reporting_period",
                "An active assignment already exists for this vendor, reporting year, period, question set, and version.",
            )
        return cleaned


class VendorAssignmentDetailsForm(BootstrapFormMixin, forms.ModelForm):
    """Edit assignment details without changing its vendor or question snapshot."""

    reporting_year = forms.ChoiceField(choices=())
    reporting_period = forms.ChoiceField(choices=REPORTING_PERIOD_CHOICES, required=False)
    reporting_period_label = forms.CharField(required=False)

    class Meta:
        model = VendorAssignment
        fields = [
            "title",
            "vendor",
            "purpose",
            "reporting_year",
            "reporting_period_type",
            "reporting_period",
            "reporting_period_label",
            "plants",
            "due_at",
            "question_set",
            "allow_shared_access",
        ]
        widgets = {
            "purpose": forms.Textarea(attrs={"rows": 3}),
            "due_at": DATETIME_INPUT,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in ("vendor", "question_set"):
            self.fields[field_name].disabled = True
        self.fields["reporting_year"].choices = _financial_year_choices(self.instance.reporting_year)
        frequency = (
            self.data.get(self.add_prefix("reporting_period_type"))
            if self.is_bound else self.instance.reporting_period_type
        )
        current_period = self.instance.reporting_period
        if (
            frequency == ReportingPeriodType.CUSTOM
            and current_period not in dict(REPORTING_PERIOD_CHOICES)
        ):
            self.fields["reporting_period"].choices = [
                *REPORTING_PERIOD_CHOICES,
                (current_period, current_period),
            ]
        self.fields["reporting_period_label"].disabled = frequency != ReportingPeriodType.CUSTOM
        if not self.is_bound:
            if frequency == ReportingPeriodType.CUSTOM:
                self.initial["reporting_period_label"] = self.instance.reporting_period_label
            else:
                self.initial["reporting_period_label"] = _generated_reporting_period_label(
                    self.instance.reporting_year or _current_financial_year(),
                    frequency,
                    self.instance.reporting_period,
                )
        self.fields["vendor"].help_text = "Vendor cannot be changed after assignment creation."
        self.fields["question_set"].help_text = (
            "Question set cannot be changed because this assignment uses a fixed question snapshot."
        )
        if self.instance and self.instance.pk and self.instance.due_at:
            self.initial["due_at"] = timezone.localtime(self.instance.due_at).strftime(
                "%Y-%m-%dT%H:%M"
            )

    def clean(self):
        cleaned = super().clean()
        frequency = cleaned.get("reporting_period_type")
        period = cleaned.get("reporting_period")
        if not period:
            period = {
                ReportingPeriodType.ANNUAL: "FULL_YEAR",
                ReportingPeriodType.QUARTERLY: "Q1",
                ReportingPeriodType.HALF_YEARLY: "H1",
                ReportingPeriodType.CUSTOM: "CUSTOM",
            }.get(frequency, "")
        if frequency == ReportingPeriodType.CUSTOM:
            custom_label = (cleaned.get("reporting_period_label") or "").strip()
            if not custom_label:
                self.add_error("reporting_period_label", "Enter a label for the custom reporting period.")
            else:
                cleaned["reporting_period"] = custom_label
                cleaned["reporting_period_label"] = custom_label
        else:
            cleaned["reporting_period"] = period
        if frequency != ReportingPeriodType.CUSTOM and frequency and period not in PERIODS_BY_FREQUENCY.get(frequency, set()):
            self.add_error(
                "reporting_period",
                "Select a period that matches the reporting frequency.",
            )
        if frequency != ReportingPeriodType.CUSTOM and cleaned.get("reporting_year") and frequency and period:
            cleaned["reporting_period_label"] = _generated_reporting_period_label(
                cleaned["reporting_year"], frequency, period
            )
        if self.instance.status != AssignmentStatus.CANCELLED and _has_duplicate_assignment(self, cleaned):
            self.add_error(
                "reporting_period",
                "An active assignment already exists for this vendor, reporting year, period, question set, and version.",
            )
        return cleaned


class VendorAssignmentContactForm(BootstrapFormMixin, forms.ModelForm):
    """Select contacts who may participate in an assignment."""

    class Meta:
        model = VendorAssignmentContact
        fields = [
            "vendor_contact",
            "access_role",
            "can_edit",
            "can_submit",
            "is_primary_coordinator",
            "is_active",
        ]

    def __init__(self, *args, assignment=None, vendor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.assignment = assignment
        vendor_id = vendor.pk if vendor else (assignment.vendor_id if assignment else None)
        qs = VendorContact.objects.filter(is_active=True)
        if vendor_id:
            qs = qs.filter(vendor_id=vendor_id)
        self.fields["vendor_contact"].queryset = qs.order_by("-is_primary", "full_name")

    def clean(self):
        cleaned = super().clean()
        contact = cleaned.get("vendor_contact")
        if self.assignment and contact and contact.vendor_id != self.assignment.vendor_id:
            self.add_error("vendor_contact", "Select a contact belonging to the assignment vendor.")
        return cleaned


class VendorQuestionResponsibilityForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = VendorQuestionResponsibility
        fields = ["vendor_contact", "is_active"]

    def __init__(self, *args, assignment_question=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.assignment_question = assignment_question
        if assignment_question:
            vendor_id = assignment_question.assignment.vendor_id
            self.fields["vendor_contact"].queryset = VendorContact.objects.filter(
                vendor_id=vendor_id, is_active=True
            ).order_by("full_name")

    def clean(self):
        cleaned = super().clean()
        contact = cleaned.get("vendor_contact")
        if self.assignment_question and contact:
            if contact.vendor_id != self.assignment_question.assignment.vendor_id:
                self.add_error("vendor_contact", "The contact must belong to this assignment's vendor.")
        return cleaned


VendorAssignmentContactFormSet = inlineformset_factory(
    VendorAssignment,
    VendorAssignmentContact,
    form=VendorAssignmentContactForm,
    extra=1,
    can_delete=True,
    min_num=1,
    validate_min=True,
)


# -----------------------------------------------------------------------------
# Vendor portal response forms
# -----------------------------------------------------------------------------

class VendorResponseForm(BootstrapFormMixin, forms.ModelForm):
    """Generic typed answer form for one VendorResponse row.

    The view should pass the response instance and use the assigned question's
    answer_type to render only the relevant input. The form validates that one
    answer representation is used at a time. For complex select/table answers,
    post structured JSON through answer_json.
    """

    class Meta:
        model = VendorResponse
        fields = ["answer_text", "answer_number", "answer_date", "answer_boolean", "answer_json"]
        widgets = {
            "answer_text": forms.Textarea(attrs={"rows": 3}),
            "answer_number": forms.NumberInput(attrs={"step": "0.0001"}),
            "answer_date": DATE_INPUT,
            "answer_boolean": forms.Select(
                choices=[("", "Select an answer"), ("true", "Yes"), ("false", "No")]
            ),
            "answer_json": forms.Textarea(attrs={"rows": 4, "class": "form-control font-monospace", "placeholder": "Enter structured JSON data"}),
        }

    def __init__(self, *args, assignment_question=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.assignment_question = assignment_question or getattr(self.instance, "assignment_question", None)
        if self.assignment_question:
            answer_type = self.assignment_question.answer_type
            for name in self.fields:
                self.fields[name].required = False
                self.fields[name].widget.attrs["data-answer-type"] = answer_type

            if answer_type in {AnswerType.SHORT_TEXT, AnswerType.LONG_TEXT}:
                self.fields["answer_text"].required = self.assignment_question.is_required
                if answer_type == AnswerType.SHORT_TEXT:
                    self.fields["answer_text"].widget = forms.TextInput(attrs={"class": "form-control", "placeholder": "Enter your response"})
            elif answer_type == AnswerType.NUMBER:
                self.fields["answer_number"].required = self.assignment_question.is_required
            elif answer_type == AnswerType.DATE:
                self.fields["answer_date"].required = self.assignment_question.is_required
            elif answer_type == AnswerType.YES_NO:
                self.fields["answer_boolean"].required = self.assignment_question.is_required
            else:
                self.fields["answer_json"].required = self.assignment_question.is_required
                if answer_type in {AnswerType.SINGLE_SELECT, AnswerType.MULTI_SELECT}:
                    options = self.assignment_question.options_snapshot or []
                    choices = [(str(item.get("value", "")), str(item.get("label", item.get("value", "")))) for item in options]
                    if answer_type == AnswerType.SINGLE_SELECT:
                        self.fields["answer_json"] = forms.ChoiceField(
                            choices=[("", "Select an answer")] + choices,
                            required=self.assignment_question.is_required,
                            widget=forms.Select(attrs={"class": "form-select"}),
                        )
                    else:
                        self.fields["answer_json"] = forms.MultipleChoiceField(
                            choices=choices,
                            required=self.assignment_question.is_required,
                            widget=forms.SelectMultiple(attrs={"class": "form-select"}),
                        )
                elif answer_type == AnswerType.FILE:
                    # Evidence is uploaded using VendorResponseEvidenceForm.
                    self.fields["answer_json"].help_text = "Upload supporting files in the evidence section."
        add_bootstrap_classes(self)

    def clean(self):
        cleaned = super().clean()
        if not self.assignment_question:
            raise ValidationError("An assigned question is required to save this response.")

        answer_type = self.assignment_question.answer_type
        relevant = {
            AnswerType.SHORT_TEXT: "answer_text",
            AnswerType.LONG_TEXT: "answer_text",
            AnswerType.NUMBER: "answer_number",
            AnswerType.DATE: "answer_date",
            AnswerType.YES_NO: "answer_boolean",
            AnswerType.SINGLE_SELECT: "answer_json",
            AnswerType.MULTI_SELECT: "answer_json",
            AnswerType.FILE: "answer_json",
            AnswerType.TABLE: "answer_json",
        }.get(answer_type)

        if relevant:
            for field_name in self.fields:
                if field_name != relevant:
                    value = cleaned.get(field_name)
                    if value not in (None, "", [], {}):
                        self.add_error(field_name, "This field is not used for this question type.")

        if answer_type == AnswerType.YES_NO:
            raw = cleaned.get("answer_boolean")
            if raw in ("true", "True", 1):
                cleaned["answer_boolean"] = True
            elif raw in ("false", "False", 0):
                cleaned["answer_boolean"] = False
            elif raw in (None, ""):
                cleaned["answer_boolean"] = None
        elif answer_type == AnswerType.TABLE and self.assignment_question.table_configuration_snapshot:
            try:
                cleaned["answer_json"] = validate_table_response(
                    self.assignment_question.table_configuration_snapshot,
                    cleaned.get("answer_json"),
                    previous=self.instance.answer_json,
                )
            except ValidationError as error:
                self.add_error("answer_json", error)

        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self.assignment_question:
            instance.assignment = self.assignment_question.assignment
            instance.assignment_question = self.assignment_question
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class VendorResponseEvidenceForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = VendorResponseEvidence
        fields = ["file", "description"]
        widgets = {"description": forms.TextInput(attrs={"placeholder": "Briefly describe this evidence"})}

    def clean_file(self):
        uploaded = self.cleaned_data["file"]
        max_size = 10 * 1024 * 1024  # 10 MB; adjust to the project's upload policy.
        if uploaded.size > max_size:
            raise ValidationError("File size must not exceed 10 MB.")
        return uploaded


# -----------------------------------------------------------------------------
# Administrative lifecycle action forms (reason capture only)
# -----------------------------------------------------------------------------

class AssignmentReasonForm(BootstrapFormMixin, forms.Form):
    """Use for reopen/cancel/close actions; persist reason in audit service."""

    reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Enter the reason for this action"}),
        required=True,
    )


class ExtendAssignmentDueDateForm(BootstrapFormMixin, forms.Form):
    new_due_at = forms.DateTimeField(widget=DATETIME_INPUT, required=True)
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=True)

    def __init__(self, *args, assignment=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.assignment = assignment

    def clean_new_due_at(self):
        value = self.cleaned_data["new_due_at"]
        if value <= timezone.now():
            raise ValidationError("The new due date must be in the future.")
        if self.assignment and value <= self.assignment.due_at:
            raise ValidationError("The new due date must be later than the current due date.")
        return value
