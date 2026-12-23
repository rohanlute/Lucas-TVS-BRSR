"""Create realistic vendor data collection records for development.

Run with ``python manage.py seed_vendor_data``. The command creates vendor
directory entries, contacts, a question set and assignments through the same
models used by the vendor data collection screens. It does not invite vendors
or send email. Use ``--clear`` to remove only records created by this command.
"""

import hashlib
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.vendor_data.models import (
    AnswerType,
    AssignmentAuditAction,
    AssignmentStatus,
    Vendor,
    VendorAssignment,
    VendorAssignmentAudit,
    VendorAssignmentContact,
    VendorAssignmentQuestion,
    VendorAuditAction,
    VendorAuditLog,
    VendorCategory,
    VendorContact,
    VendorQuestion,
    VendorQuestionCategory,
    VendorQuestionSet,
    VendorQuestionSetItem,
)


VENDOR_NAMES = (
    "Apex Precision Components Pvt. Ltd.",
    "GreenPack Industrial Solutions Ltd.",
    "SouthLine Freight Services Pvt. Ltd.",
)
QUESTION_SET_CODE_PREFIX = "vendor-brsr-sample-"


class Command(BaseCommand):
    help = "Create sample vendors, contacts, BRSR questions and collection assignments."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear", action="store_true",
            help="Delete only vendor data records created by this seed command first.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        seeded_vendors = Vendor.objects.filter(vendor_name__in=VENDOR_NAMES)
        if options["clear"]:
            seeded_vendors.delete()
            VendorQuestionSet.objects.filter(code__startswith=QUESTION_SET_CODE_PREFIX).delete()
            VendorQuestion.objects.filter(question_code__startswith="BRSR-SAMPLE-").delete()
            VendorQuestionCategory.objects.filter(code__startswith="sample-").delete()
            self.stdout.write(self.style.WARNING("Deleted vendor seed records."))
        elif seeded_vendors.exists() or VendorQuestionSet.objects.filter(code__startswith=QUESTION_SET_CODE_PREFIX).exists():
            raise CommandError("Vendor seed records already exist. Run with --clear to replace them.")

        User = get_user_model()
        user = User.objects.filter(is_superuser=True).first() or User.objects.filter(is_active=True).first()
        if user is None:
            raise CommandError("Create an active user before running this seed command.")

        year = timezone.localdate().year
        reporting_year = f"{year}-{(year + 1) % 100:02d}"
        question_set_code = f"{QUESTION_SET_CODE_PREFIX}{reporting_year}"
        now = timezone.now()
        category_specs = [
            ("Environment", "sample-environment", "Environmental data and resource use."),
            ("Social", "sample-social", "Workforce and human rights data."),
            ("Governance", "sample-governance", "Ethics and governance data."),
        ]
        categories = {}
        for order, (name, code, description) in enumerate(category_specs, 1):
            categories[name] = VendorQuestionCategory.objects.create(
                name=name, code=code,
                description=description, display_order=order,
            )

        question_specs = [
            ("BRSR-SAMPLE-ENV-001", "Environment", "What was your total electricity consumption during the reporting year?", AnswerType.NUMBER, "Report the value in kWh.", "1250000", True),
            ("BRSR-SAMPLE-ENV-002", "Environment", "Do you measure Scope 1 and Scope 2 greenhouse gas emissions?", AnswerType.YES_NO, "Select yes or no and explain the measurement boundary if applicable.", "Yes", True),
            ("BRSR-SAMPLE-SOC-001", "Social", "What was the average number of employees during the reporting year?", AnswerType.NUMBER, "Provide the average headcount.", "245", True),
            ("BRSR-SAMPLE-GOV-001", "Governance", "Describe the process used to report and investigate business ethics concerns.", AnswerType.LONG_TEXT, "Summarise the reporting channel and investigation process.", "Concerns are reported through a confidential ethics channel and reviewed by the compliance team.", False),
        ]
        questions = []
        for order, (code, category, text, answer_type, help_text, example, required) in enumerate(question_specs, 1):
            questions.append(VendorQuestion.objects.create(
                question_code=code, version=1, question_text=text,
                category=categories[category], answer_type=answer_type,
                help_text=help_text, example=example, is_required=required,
                display_order=order, reporting_year=reporting_year,
                created_by=user,
            ))

        question_set = VendorQuestionSet.objects.create(
            name=f"Annual BRSR Supplier Data {reporting_year}",
            code=question_set_code,
            description="Sample annual supplier questions for environment, social and governance disclosures.",
            created_by=user,
        )
        for order, question in enumerate(questions, 1):
            VendorQuestionSetItem.objects.create(
                question_set=question_set, question=question, display_order=order,
            )

        vendor_specs = [
            (VENDOR_NAMES[0], VendorCategory.COMPONENT, "Chennai", "Tamil Nadu", "Ravi Kumar", "ravi.kumar@example.com", "+91 90000 10001"),
            (VENDOR_NAMES[1], VendorCategory.PACKAGING, "Pune", "Maharashtra", "Neha Desai", "neha.desai@example.com", "+91 90000 10002"),
            (VENDOR_NAMES[2], VendorCategory.LOGISTICS, "Bengaluru", "Karnataka", "Arun Nair", "arun.nair@example.com", "+91 90000 10003"),
        ]
        created_assignments = []
        for index, (name, vendor_category, city, state, contact_name, email, phone) in enumerate(vendor_specs):
            vendor = Vendor.objects.create(
                vendor_name=name, category=vendor_category,
                city=city, state=state, country="India", is_active=True,
                notes="Sample record created by the vendor data seed command.", created_by=user,
            )
            contact = VendorContact.objects.create(
                vendor=vendor, full_name=contact_name, email=email, phone=phone,
                designation="Sustainability Coordinator", department="Compliance",
                is_primary=True, can_fill_data=True, can_view_assignments=True,
                can_submit_assignment=True, is_active=True,
            )
            VendorAuditLog.objects.create(vendor=vendor, action=VendorAuditAction.CREATED, performed_by=user)
            VendorAuditLog.objects.create(vendor=vendor, contact=contact, action=VendorAuditAction.CONTACT_ADDED, performed_by=user)

            status = AssignmentStatus.ASSIGNED
            assignment = VendorAssignment.objects.create(
                vendor=vendor,
                title=f"BRSR Supplier Data Collection {reporting_year}",
                purpose="Collect annual supplier information for BRSR reporting.",
                reporting_year=reporting_year,
                reporting_period_type="ANNUAL", reporting_period="FULL_YEAR",
                period_start=date(year, 4, 1),
                period_end=date(year + 1, 3, 31),
                due_at=now + timedelta(days=30 + index * 7),
                instructions="Provide values for the stated reporting year. Use the help text and examples for units and scope.",
                status=status, question_set=question_set,
                question_set_signature=hashlib.sha256("|".join(f"{q.question_code}:v{q.version}" for q in questions).encode()).hexdigest(),
                assigned_by=user, assigned_at=now,
            )
            VendorAssignmentContact.objects.create(
                assignment=assignment, vendor_contact=contact,
                is_primary_coordinator=True, can_edit=True, can_submit=True,
                invitation_status="NOT_SENT", is_active=True,
            )
            for order, question in enumerate(questions, 1):
                VendorAssignmentQuestion.objects.create(
                    assignment=assignment, source_question=question,
                    question_code=question.question_code, question_version=question.version,
                    question_text=question.question_text, category_name=question.category.name,
                    answer_type=question.answer_type, is_required=question.is_required,
                    help_text=question.help_text, example=question.example,
                    options_snapshot=list(question.options.filter(is_active=True).values("label", "value", "display_order")),
                    table_configuration_snapshot=question.table_configuration,
                    validation_snapshot=question.validation_rules,
                    conditional_snapshot=question.conditional_rules,
                    display_order=order, reporting_year=question.reporting_year,
                )
            VendorAssignmentAudit.objects.create(
                assignment=assignment, action=AssignmentAuditAction.CREATED,
                performed_by=user, new_value={"status": status},
                notes="Vendor collection assignment created.",
            )
            created_assignments.append(assignment)

        self.stdout.write(self.style.SUCCESS(
            f"Created {len(vendor_specs)} sample vendors, {len(questions)} questions, and {len(created_assignments)} assignments."
        ))
        self.stdout.write("No vendor invitations or emails were sent.")
