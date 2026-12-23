from datetime import timedelta
from django.test import TestCase, override_settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from apps.organizations.models import Plant
from .forms import *
from .models import *
from .table_questions import *
from .views import _snapshot_question
from django.core.exceptions import ValidationError
from unittest.mock import patch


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


class SubmittedAssignmentPDFTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            username="pdf-admin", password="test-password", is_staff=True,
        )
        self.client.force_login(self.admin)
        vendor = Vendor.objects.create(vendor_code="PDF-VENDOR", vendor_name="PDF Vendor Ltd")
        self.contact = VendorContact.objects.create(
            vendor=vendor, full_name="Report Contact", email="report@example.com",
            designation="ESG Manager", phone="+91 90000 00000", is_primary=True,
        )
        self.assignment = VendorAssignment.objects.create(
            assignment_code="PDF-AS-001", vendor=vendor, title="Annual ESG Assessment",
            reporting_year="2025-26", due_at=timezone.now() + timedelta(days=3),
            assigned_by=self.admin, status=AssignmentStatus.SUBMITTED,
            submitted_at=timezone.now(),
        )
        category = VendorQuestionCategory.objects.create(name="Environment", code="pdf-environment")
        self.question = VendorAssignmentQuestion.objects.create(
            assignment=self.assignment, question_code="ENV-01",
            question_text="Describe the environmental program", category_name=category.name,
            answer_type=AnswerType.LONG_TEXT, display_order=0,
        )
        VendorResponse.objects.create(
            assignment=self.assignment, assignment_question=self.question,
            answer_text="Line one\nLine two with <markup>.", is_draft=False,
        )
        VendorSubmission.objects.create(
            assignment=self.assignment, confirmation_id="VDS-PDF-TEST",
            submitted_by_contact=self.contact,
        )

    def test_pdf_downloads_for_submitted_and_closed_assignments(self):
        url = reverse("vendor_data_collection:submitted-assignment-pdf", args=[self.assignment.pk])
        for status in (AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED):
            self.assignment.status = status
            self.assignment.save(update_fields=["status", "updated_at"])
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/pdf")
            self.assertIn('attachment; filename="PDF-AS-001_submission.pdf"', response["Content-Disposition"])
            self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_pdf_download_excludes_unsubmitted_assignments(self):
        self.assignment.status = AssignmentStatus.IN_PROGRESS
        self.assignment.save(update_fields=["status", "updated_at"])
        response = self.client.get(reverse("vendor_data_collection:submitted-assignment-pdf", args=[self.assignment.pk]))
        self.assertEqual(response.status_code, 404)

    def test_table_answer_is_rendered_using_the_assignment_snapshot(self):
        configuration = {
            "title": "Energy use", "allow_add_rows": False, "allow_remove_rows": False,
            "columns": [{"id": "col_source", "label": "Energy source"}, {"id": "col_qty", "label": "Quantity"}],
            "rows": [{"id": "row_energy", "cells": [
                {"id": "cell_source", "type": "label", "value": "Grid"},
                {"id": "cell_qty", "type": "input", "input_type": "number", "required": False},
            ]}],
        }
        self.question.answer_type = AnswerType.TABLE
        self.question.table_configuration_snapshot = configuration
        self.question.save(update_fields=["answer_type", "table_configuration_snapshot", "updated_at"])
        response = self.question.response
        response.answer_json = {"rows": [{"id": "row_energy", "values": {"col_qty": "42"}}]}
        response.save(update_fields=["answer_json", "updated_at"])
        download = self.client.get(reverse("vendor_data_collection:submitted-assignment-pdf", args=[self.assignment.pk]))
        self.assertEqual(download.status_code, 200)
        self.assertTrue(download.content.startswith(b"%PDF-"))


class VendorPortalInvitationTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            username="invite-admin", password="test-password", is_staff=True,
        )
        self.vendor = Vendor.objects.create(vendor_code="V-INVITE", vendor_name="Invite Vendor")
        self.contact = VendorContact.objects.create(
            vendor=self.vendor, full_name="Portal Contact", email="portal@example.com",
        )
        self.assignment = VendorAssignment.objects.create(
            assignment_code="AS-INVITE-001", vendor=self.vendor, title="BRSR Assessment",
            reporting_year="2025-26", due_at=timezone.now() + timedelta(days=7),
            assigned_by=self.admin,
        )
        self.link = VendorAssignmentContact.objects.create(
            assignment=self.assignment, vendor_contact=self.contact,
        )

    def test_internal_session_is_redirected_to_vendor_login_with_assignment_return_path(self):
        self.client.force_login(self.admin)
        assignment_url = reverse(
            "vendor_data_collection:portal-assignment-detail", kwargs={"pk": self.assignment.pk},
        )
        response = self.client.get(assignment_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("vendor_data_collection:portal-login"), response.url)
        self.assertIn("next=", response.url)
        login_page = self.client.get(response.url)
        self.assertEqual(login_page.status_code, 200)
        self.assertNotContains(login_page, "nxl-navigation")

    @override_settings(SITE_URL="http://127.0.0.1:8000")
    @patch("apps.vendor_data.invitations.EmailService.send_email", return_value=True)
    def test_invitation_uses_request_host_when_site_url_is_local_default(self, send_email):
        from .invitations import send_assignment_invitation

        self.assertTrue(send_assignment_invitation(
            self.link.pk,
            "https://brsr.protegk-it.com/vendor_data/portal/login/",
            "https://brsr.protegk-it.com/vendor_data/portal/assignments/1/",
        ))

        email_context = send_email.call_args.kwargs["context"]
        self.assertEqual(
            email_context["portal_url"],
            "https://brsr.protegk-it.com/vendor_data/portal/login/",
        )

    @patch("apps.vendor_data.invitations.EmailService.send_email", return_value=True)
    def test_assignment_invitation_emails_generated_portal_password(self, send_email):
        from .invitations import send_assignment_invitation

        sent = send_assignment_invitation(
            self.link.pk,
            "http://testserver/vendor_data/portal/",
            "http://testserver/vendor_data/portal/assignments/1/",
        )
        self.assertTrue(sent)
        self.contact.refresh_from_db()
        self.link.refresh_from_db()
        self.assertEqual(self.link.invitation_status, "SENT")
        self.assertEqual(self.contact.user.email, self.contact.email)
        self.assertTrue(self.contact.user.is_active)
        self.assertTrue(self.contact.user.has_usable_password())

        email_context = send_email.call_args.kwargs["context"]
        self.assertEqual(email_context["login_email"], self.contact.email)
        self.assertTrue(email_context["portal_password"])
        self.assertTrue(self.contact.user.check_password(email_context["portal_password"]))
        self.assertIn(email_context["portal_password"], send_email.call_args.kwargs["message"])

        existing_password_hash = self.contact.user.password
        sent = send_assignment_invitation(
            self.link.pk,
            "http://testserver/vendor_data/portal/login/",
            "http://testserver/vendor_data/portal/assignments/1/",
            is_update=True,
        )
        self.assertTrue(sent)
        self.contact.user.refresh_from_db()
        self.assertEqual(self.contact.user.password, existing_password_hash)
        update_context = send_email.call_args.kwargs["context"]
        self.assertEqual(update_context["portal_password"], "")
        self.assertTrue(update_context["is_update"])

    @patch("apps.vendor_data.invitations.EmailService.send_email", return_value=True)
    def test_existing_linked_account_is_preserved_and_contact_gets_separate_vendor_login(self, send_email):
        from .invitations import send_assignment_invitation

        other_vendor = Vendor.objects.create(vendor_code="V-OLD", vendor_name="Other Vendor")
        other_contact = VendorContact.objects.create(
            vendor=other_vendor, full_name="Existing Account Contact", email=self.contact.email,
        )
        existing_user = get_user_model().objects.create_user(
            username="existing-contact-user", email=self.contact.email, password="Existing-Account-Password-100!",
        )
        other_contact.user = existing_user
        other_contact.save(update_fields=["user", "updated_at"])

        self.assertTrue(send_assignment_invitation(
            self.link.pk,
            "http://testserver/vendor_data/portal/login/",
            "http://testserver/vendor_data/portal/assignments/1/",
        ))
        self.contact.refresh_from_db()
        self.assertNotEqual(self.contact.user_id, existing_user.pk)
        self.assertTrue(existing_user.check_password("Existing-Account-Password-100!"))
        credentials = send_email.call_args.kwargs["context"]
        self.assertEqual(credentials["login_email"], self.contact.email)
        self.assertEqual(credentials["portal_username"], self.contact.user.username)
        self.assertTrue(self.contact.user.check_password(credentials["portal_password"]))

        response = self.client.post(reverse("vendor_data_collection:portal-login"), {
            "username": credentials["portal_username"],
            "password": credentials["portal_password"],
        })
        self.assertRedirects(response, reverse("vendor_data_collection:portal-dashboard"))

    @patch("apps.vendor_data.invitations.EmailService.send_email", return_value=True)
    def test_vendor_can_sign_in_with_emailed_password_and_start_assessment(self, send_email):
        from .invitations import send_assignment_invitation

        send_assignment_invitation(
            self.link.pk,
            "http://testserver/vendor_data/portal/",
            "http://testserver/vendor_data/portal/assignments/1/",
        )
        password = send_email.call_args.kwargs["context"]["portal_password"]
        self.assertTrue(password)
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.user.is_active)
        self.assertTrue(self.contact.user.check_password(password))
        login_page = self.client.get(reverse("vendor_data_collection:portal-login"))
        self.assertContains(login_page, "Sign in to your portal")
        self.assertNotContains(login_page, "nxl-navigation")
        portal_path = reverse("vendor_data_collection:portal-dashboard")
        login_response = self.client.post(reverse("vendor_data_collection:portal-login"), {
            "username": self.contact.email,
            "password": password,
            "next": portal_path,
        })
        self.assertRedirects(login_response, portal_path)
        dashboard = self.client.get(portal_path)
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "Start assessment")

    @patch("apps.vendor_data.invitations.send_assignment_invitation")
    def test_assignment_update_queues_an_invitation_for_every_contact(self, send_invitation):
        self.client.force_login(self.admin)
        second_contact = VendorContact.objects.create(
            vendor=self.vendor, full_name="Second Contact", email="second@example.com",
        )
        due_at = timezone.localtime(timezone.now() + timedelta(days=10))
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("vendor_data_collection:assignment-update", kwargs={"pk": self.assignment.pk}),
                {
                    "title": "Updated assessment",
                    "assignment_code": self.assignment.assignment_code,
                    "vendor": str(self.vendor.pk),
                    "purpose": "Updated purpose",
                    "reporting_year": self.assignment.reporting_year,
                    "reporting_period_type": self.assignment.reporting_period_type,
                    "reporting_period_label": "FY 2025-26",
                    "due_at": due_at.strftime("%Y-%m-%dT%H:%M"),
                    "allow_shared_access": "on",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(send_invitation.call_count, 2)
        second_link = VendorAssignmentContact.objects.get(
            assignment=self.assignment, vendor_contact=second_contact,
        )
        queued_link_ids = {call.args[0] for call in send_invitation.call_args_list}
        self.assertEqual(queued_link_ids, {self.link.pk, second_link.pk})

    @patch("apps.vendor_data.invitations.send_assignment_invitation")
    def test_assignment_creation_queues_invitations_for_all_contacts_by_default(self, send_invitation):
        category = VendorQuestionCategory.objects.create(name="Invite questions", code="invite-q")
        question = VendorQuestion.objects.create(
            question_code="INV-001", question_text="Report the value", category=category,
        )
        question_set = VendorQuestionSet.objects.create(
            name="Invite set", code="invite-set", created_by=self.admin,
        )
        VendorQuestionSetItem.objects.create(question_set=question_set, question=question)
        second_contact = VendorContact.objects.create(
            vendor=self.vendor, full_name="Second Contact", email="second@example.com",
        )
        self.client.force_login(self.admin)
        due_at = timezone.localtime(timezone.now() + timedelta(days=10))
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("vendor_data_collection:assignment-create"),
                {
                    "title": "Created assessment",
                    "assignment_code": "AS-INVITE-002",
                    "vendor": str(self.vendor.pk),
                    "purpose": "",
                    "reporting_year": "2026-27",
                    "reporting_period_type": "ANNUAL",
                    "reporting_period_label": "FY 2026-27",
                    "due_at": due_at.strftime("%Y-%m-%dT%H:%M"),
                    "question_set": str(question_set.pk),
                    "allow_shared_access": "on",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(send_invitation.call_count, 2)
        contact_links = VendorAssignmentContact.objects.filter(
            assignment__assignment_code="AS-INVITE-002",
        )
        self.assertEqual(contact_links.count(), 2)
        self.assertEqual(
            {call.args[0] for call in send_invitation.call_args_list},
            set(contact_links.values_list("pk", flat=True)),
        )
        self.assertSetEqual(
            set(contact_links.values_list("vendor_contact_id", flat=True)),
            {self.contact.pk, second_contact.pk},
        )
