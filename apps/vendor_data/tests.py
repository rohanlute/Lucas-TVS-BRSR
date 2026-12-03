from datetime import timedelta
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.organizations.models import Plant

from .forms import (
    VendorAssignmentForm,
    VendorAssignmentDetailsForm,
    VendorForm,
    VendorQuestionSetItemFormSet,
)
from .models import (
    AssignmentAuditAction,
    Vendor,
    VendorAssignment,
    VendorAssignmentContact,
    VendorAssignmentQuestion,
    VendorContact,
    VendorQuestion,
    VendorQuestionCategory,
    VendorQuestionSet,
)
from .table_questions import (
    build_table_presentation,
    calculate_table_values,
    validate_table_response,
)
from .views import _snapshot_question
from django.core.exceptions import ValidationError


class QuestionSetCreateViewTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="question-set-admin",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(user)
        category = VendorQuestionCategory.objects.create(
            name="Environmental",
            code="environmental",
        )
        self.question = VendorQuestion.objects.create(
            question_code="ENV-001",
            question_text="What is your environmental policy?",
            category=category,
        )

    def test_create_redirects_to_question_set_list(self):
        prefix = VendorQuestionSetItemFormSet().prefix
        response = self.client.post(
            reverse("vendor_data_collection:question-set-create"),
            {
                "name": "Environmental questions",
                "code": "environmental-questions",
                "is_active": "on",
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-MIN_NUM_FORMS": "1",
                f"{prefix}-MAX_NUM_FORMS": "1000",
                f"{prefix}-0-question": str(self.question.pk),
            },
        )

        self.assertRedirects(
            response,
            reverse("vendor_data_collection:question-set-list"),
        )
        question_set = VendorQuestionSet.objects.get(code="environmental-questions")
        self.assertQuerySetEqual(question_set.questions.all(), [self.question])


class VendorContactOptionsViewTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="assignment-admin",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(user)
        vendor = Vendor.objects.create(vendor_code="V-001", vendor_name="Vendor One")
        self.contact = VendorContact.objects.create(
            vendor=vendor,
            full_name="Primary Contact",
            email="primary@example.com",
            is_primary=True,
        )
        VendorContact.objects.create(
            vendor=vendor,
            full_name="Inactive Contact",
            email="inactive@example.com",
            is_active=False,
        )

    def test_returns_only_active_contacts_for_selected_vendor(self):
        response = self.client.get(
            reverse("vendor_data_collection:vendor-contact-options"),
            {"vendor": self.contact.vendor_id},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["contacts"],
            [{
                "id": self.contact.pk,
                "full_name": "Primary Contact",
                "email": "primary@example.com",
                "is_primary": True,
                "designation": "",
                "department": "",
            }],
        )


class AssignmentUpdateViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="assignment-editor",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(self.user)
        self.vendor = Vendor.objects.create(
            vendor_code="V-EDIT",
            vendor_name="Editable Vendor",
        )
        self.contact = VendorContact.objects.create(
            vendor=self.vendor,
            full_name="Vendor Contact",
            email="contact@example.com",
        )
        self.assignment = VendorAssignment.objects.create(
            assignment_code="AS-EDIT-001",
            vendor=self.vendor,
            title="Original title",
            reporting_year="2024-25",
            due_at=timezone.now() + timedelta(days=3),
            assigned_by=self.user,
            question_set_signature="original-question-signature",
        )
        VendorAssignmentContact.objects.create(
            assignment=self.assignment,
            vendor_contact=self.contact,
        )
        self.snapshot = VendorAssignmentQuestion.objects.create(
            assignment=self.assignment,
            question_code="SNAP-001",
            question_text="Existing snapshotted question",
            category_name="General",
            answer_type="SHORT_TEXT",
        )

    def test_plant_selectors_have_no_placeholder(self):
        Plant.objects.create(
            name="Select plants",
            code="PL-PLACEHOLDER",
            address="",
            pincode="000000",
        )
        Plant.objects.create(
            name="Chakan",
            code="CK",
            address="",
            pincode="000000",
        )

        for form in (VendorForm(), VendorAssignmentForm(), VendorAssignmentDetailsForm()):
            self.assertIn("plants", form.fields)
            self.assertNotIn("data-placeholder", form.fields["plants"].widget.attrs)
            plant_names = form.fields["plants"].queryset.values_list("name", flat=True)
            self.assertNotIn("Select plants", plant_names)
            self.assertIn("Chakan", plant_names)
            choice_values = [
                str(value) for value, _label in form.fields["plants"].choices
            ]
            self.assertNotIn("", choice_values)

    def test_edit_form_matches_creation_fields_and_locks_assignment_identity(self):
        response = self.client.get(
            reverse(
                "vendor_data_collection:assignment-update",
                kwargs={"pk": self.assignment.pk},
            )
        )
        edit_form = response.context["form"]

        self.assertEqual(
            list(edit_form.fields),
            list(VendorAssignmentForm().fields),
        )
        self.assertNotIn("period_start", edit_form.fields)
        self.assertNotIn("period_end", edit_form.fields)
        self.assertNotIn("instructions", edit_form.fields)
        for field_name in ("assignment_code", "vendor", "question_set"):
            self.assertTrue(edit_form.fields[field_name].disabled)

    def test_edit_updates_details_and_preserves_vendor_contacts_and_question_snapshot(self):
        due_at = timezone.localtime(timezone.now() + timedelta(days=10))
        response = self.client.post(
            reverse(
                "vendor_data_collection:assignment-update",
                kwargs={"pk": self.assignment.pk},
            ),
            {
                "title": "Updated title",
                "purpose": "Updated purpose",
                "reporting_year": "2025-26",
                "reporting_period_type": "ANNUAL",
                "reporting_period_label": "FY 2025-26",
                "due_at": due_at.strftime("%Y-%m-%dT%H:%M"),
                "allow_shared_access": "on",
            },
        )

        self.assertRedirects(
            response,
            reverse(
                "vendor_data_collection:assignment-detail",
                kwargs={"pk": self.assignment.pk},
            ),
        )
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.title, "Updated title")
        self.assertEqual(self.assignment.vendor, self.vendor)
        self.assertQuerySetEqual(
            self.assignment.contacts.values_list("vendor_contact_id", flat=True),
            [self.contact.pk],
            transform=lambda value: value,
        )
        self.assertTrue(
            self.assignment.assigned_questions.filter(pk=self.snapshot.pk).exists()
        )
        self.assertTrue(
            self.assignment.audit_logs.filter(
                action=AssignmentAuditAction.UPDATED,
            ).exists()
        )


class DynamicTableQuestionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="table-admin", password="test-password", is_staff=True,
        )
        self.vendor = Vendor.objects.create(vendor_code="V-TABLE", vendor_name="Table Vendor")
        self.category = VendorQuestionCategory.objects.create(name="Table", code="table")
        self.configuration = {
            "title": "Material usage",
            "allow_add_rows": True,
            "allow_remove_rows": True,
            "columns": [
                {"id": "col_item", "label": "Material"},
                {"id": "col_qty", "label": "Quantity"},
                {"id": "col_total", "label": "Double quantity"},
            ],
            "rows": [{
                "id": "row_main",
                "cells": [
                    {"id": "cell_item", "type": "label", "value": "Steel"},
                    {"id": "cell_qty", "type": "input", "input_type": "number", "required": True},
                    {"id": "cell_total", "type": "calculated", "value": "", "formula": "=B1*2"},
                ],
            }],
        }

    def test_calculated_values_are_server_recomputed(self):
        answer = validate_table_response(
            self.configuration,
            {"rows": [{"id": "row_main", "values": {"col_qty": "3"}}]},
            require_required=True,
        )
        self.assertEqual(answer["rows"][0]["values"], {"col_qty": "3"})
        calculated = calculate_table_values(self.configuration, answer)
        self.assertEqual(calculated[("row_main", "col_total")], "6")
        presentation = build_table_presentation(self.configuration, answer)
        self.assertEqual(presentation["rows"][0]["cells"][2]["answer"], "6")

    def test_required_cells_and_fixed_labels_are_validated(self):
        with self.assertRaises(ValidationError):
            validate_table_response(self.configuration, {"rows": [{"id": "row_main", "values": {}}]}, require_required=True)
        with self.assertRaises(ValidationError):
            validate_table_response(self.configuration, {"rows": [{"id": "row_main", "values": {"col_item": "Tampered"}}]})

    def test_dynamic_rows_must_use_configured_template_shape(self):
        answer = validate_table_response(
            self.configuration,
            {"rows": [
                {"id": "row_main", "values": {"col_qty": "2"}},
                {"id": "dyn_8f2f6605-3ea8-4e6d-8ff0-6e21e408216f", "template_row_id": "row_main", "values": {"col_qty": "4"}},
            ]},
        )
        self.assertEqual(len(answer["rows"]), 2)
        with self.assertRaises(ValidationError):
            validate_table_response(
                self.configuration,
                {"rows": [{"id": "row_main", "values": {}}, {"id": "dyn_8f2f6605-3ea8-4e6d-8ff0-6e21e408216f", "template_row_id": "wrong", "values": {}}]},
            )

    def test_question_and_assignment_store_independent_configuration(self):
        question = VendorQuestion.objects.create(
            question_code="TABLE-01", question_text="Enter materials", category=self.category,
            answer_type="TABLE", table_configuration=self.configuration,
        )
        assignment = VendorAssignment.objects.create(
            assignment_code="AS-TABLE-001", vendor=self.vendor, title="Table assignment",
            reporting_year="2025-26", due_at=timezone.now() + timedelta(days=3),
            assigned_by=self.user,
        )
        snapshot = _snapshot_question(question, assignment, 0)
        original_title = snapshot.table_configuration_snapshot["title"]
        question.table_configuration = {**self.configuration, "title": "Later edit"}
        question.save(update_fields=["table_configuration", "updated_at"])
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.table_configuration_snapshot["title"], original_title)

    def test_question_create_screen_contains_table_configuration_builder(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("vendor_data_collection:question-create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Table configuration")
        self.assertContains(response, "vendor-table-builder.js")
