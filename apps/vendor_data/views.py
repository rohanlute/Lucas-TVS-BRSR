import hashlib
import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlencode
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import (
    TemplateView, ListView, DetailView, CreateView, UpdateView, DeleteView, FormView, View
)
from .models import *
from .models import _next_generated_code
from .forms import *
from .table_questions import build_table_presentation, validate_table_response
from .dashboard_analytics import *
from apps.accounts.models import *
from apps.accounts.templatetags.permission_tags import has_perm

class InternalAccessMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Require the module permission using the same role checks as BRSR."""
    login_url = 'login'

    def test_func(self):
        return has_perm(self.request.user, 'ACCESS_VENDOR_DATA')


class GeneratedCodePreviewMixin:
    generated_code_model = None
    generated_code_field = ""
    generated_code_prefix = ""
    generated_code_yearly = False

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        obj = getattr(self, "object", None)
        if obj and obj.pk:
            code = getattr(obj, self.generated_code_field)
        else:
            prefix = self.generated_code_prefix
            if self.generated_code_yearly:
                prefix = f"{prefix}{timezone.now().year}-"
            code = _next_generated_code(
                self.generated_code_model,
                self.generated_code_field,
                prefix,
            )
        context["generated_code_preview"] = code
        return context


class VendorPortalAccessMixin(LoginRequiredMixin):
    login_url = 'vendor_data_collection:portal-login'

    def get_vendor_contact(self):
        contact = getattr(self.request.user, 'brsr_vendor_contact', None)
        if not contact or not contact.is_active:
            raise PermissionDenied('Your account is not linked to an active vendor contact.')
        return contact

    def dispatch(self, request, *args, **kwargs):
        self.vendor_contact = None
        if request.user.is_authenticated:
            contact = getattr(request.user, 'brsr_vendor_contact', None)
            if not contact or not contact.is_active:
                messages.info(request, 'Sign in with the email and password for your vendor contact account to open this assessment.')
                login_url = reverse('vendor_data_collection:portal-login')
                query = urlencode({'next': request.get_full_path()})
                return redirect(f'{login_url}?{query}')
            self.vendor_contact = contact
        return super().dispatch(request, *args, **kwargs)


class VendorPortalLoginView(View):
    template_name = 'vendor_data_collection/portal/login.html'

    def get(self, request):
        if request.user.is_authenticated:
            contact = getattr(request.user, 'brsr_vendor_contact', None)
            if contact and contact.is_active:
                return redirect('vendor_data_collection:portal-dashboard')
        return render(request, self.template_name, {'next_url': request.GET.get('next', '')})

    def post(self, request):
        login_email = (request.POST.get('email') or '').strip()
        password = request.POST.get('password') or ''
        User = get_user_model()
        vendor_matches = list(User.objects.filter(
            brsr_vendor_contact__email__iexact=login_email,
            brsr_vendor_contact__is_active=True,
            brsr_vendor_contact__user__isnull=False,
        ).order_by('pk')[:2]) if login_email else []
        username = vendor_matches[0].username if len(vendor_matches) == 1 else ''
        user = authenticate(request, username=username, password=password) if username else None
        contact = getattr(user, 'brsr_vendor_contact', None) if user else None
        if not user or not user.is_active or not contact or not contact.is_active:
            messages.error(request, 'Enter the email and password registered for your vendor portal account.')
            return render(request, self.template_name, {'next_url': request.POST.get('next', ''), 'login_email': login_email})

        login(request, user)
        user.is_online = True
        user.save(update_fields=['is_online'])
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(next_url)
        return redirect('vendor_data_collection:portal-dashboard')


class VendorPortalLogoutView(View):
    def post(self, request):
        if request.user.is_authenticated:
            request.user.is_online = False
            request.user.save(update_fields=['is_online'])
        logout(request)
        return redirect('vendor_data_collection:portal-login')


def _record_assignment_audit(assignment, action, user, old=None, new=None, reason=''):
    VendorAssignmentAudit.objects.create(
        assignment=assignment, action=action, performed_by=user,
        old_value=old, new_value=new, reason=reason,
    )


def _record_vendor_audit(vendor, action, user, contact=None, old=None, new=None):
    VendorAuditLog.objects.create(
        vendor=vendor, contact=contact, action=action, performed_by=user,
        old_value=old, new_value=new,
    )


def _snapshot_question(question, assignment, display_order):
    options = list(question.options.filter(is_active=True).values('label', 'value', 'display_order'))
    return VendorAssignmentQuestion.objects.create(
        assignment=assignment,
        source_question=question,
        question_code=question.question_code,
        question_version=question.version,
        question_text=question.question_text,
        category_name=question.category.name,
        answer_type=question.answer_type,
        is_required=question.is_required,
        help_text=question.help_text,
        example=question.example,
        options_snapshot=options,
        table_configuration_snapshot=question.table_configuration,
        validation_snapshot=question.validation_rules,
        conditional_snapshot=question.conditional_rules,
        display_order=display_order,
        reporting_year=question.reporting_year,
    )


def _build_question_signature(questions):
    payload = '|'.join(f'{q.question_code}:v{q.version}' for q in questions)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _contact_can_access_assignment(contact, assignment):
    return VendorAssignmentContact.objects.filter(
        assignment=assignment, vendor_contact=contact, is_active=True
    ).exists()


def _ensure_active_vendor_contacts_linked(assignment):
    """Make every active vendor contact a participant in this assignment."""
    contacts = VendorContact.objects.filter(vendor=assignment.vendor, is_active=True).order_by("pk")
    has_coordinator = assignment.contacts.filter(is_primary_coordinator=True).exists()
    for contact in contacts:
        link, created = VendorAssignmentContact.objects.get_or_create(
            assignment=assignment,
            vendor_contact=contact,
            defaults={
                "is_primary_coordinator": not has_coordinator,
                "can_edit": True,
                "can_submit": True,
                "is_active": True,
            },
        )
        if created and not has_coordinator:
            has_coordinator = True
        elif not created and not link.is_active:
            link.is_active = True
            link.can_edit = True
            link.can_submit = True
            if not has_coordinator:
                link.is_primary_coordinator = True
                has_coordinator = True
            link.save(update_fields=["is_active", "can_edit", "can_submit", "is_primary_coordinator", "updated_at"])


def _response_answer_snapshot(response):
    return {
        'answer_text': response.answer_text,
        'answer_number': str(response.answer_number) if response.answer_number is not None else None,
        'answer_date': response.answer_date.isoformat() if response.answer_date else None,
        'answer_boolean': response.answer_boolean,
        'answer_json': response.answer_json,
    }


# -----------------------------------------------------------------------------
# Dashboard / vendor directory
# -----------------------------------------------------------------------------

class VendorDashboardView(InternalAccessMixin, TemplateView):
    template_name = 'vendor_data_collection/dashboard.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        year = self.request.GET.get('year', '').strip()
        category = self.request.GET.get('category', '').strip()
        if category not in VendorCategory.values:
            category = ''
        context.update(build_dashboard_analytics(year, category))
        context.update({
            'selected_year': year,
            'selected_category': category,
            'vendor_categories': VendorCategory.choices,
            'available_years': list(
                VendorAssignment.objects.order_by('-reporting_year')
                .values_list('reporting_year', flat=True).distinct()
            ),
        })
        return context


class VendorListView(InternalAccessMixin, ListView):
    model = Vendor
    template_name = 'vendor_data_collection/vendor_list.html'
    context_object_name = 'vendors'
    paginate_by = 25

    def get_queryset(self):
        qs = Vendor.objects.prefetch_related('plants').annotate(contact_count=Count('contacts', distinct=True), assignment_count=Count('assignments', distinct=True))
        search = self.request.GET.get('q', '').strip()
        status = self.request.GET.get('status', '')
        if search:
            qs = qs.filter(Q(vendor_name__icontains=search) | Q(vendor_code__icontains=search) | Q(gst_number__icontains=search) | Q(city__icontains=search))
        if status == 'active':
            qs = qs.filter(is_active=True)
        elif status == 'inactive':
            qs = qs.filter(is_active=False)
        return qs.order_by('-created_at', '-updated_at')


class VendorCreateView(InternalAccessMixin, GeneratedCodePreviewMixin, CreateView):
    model = Vendor
    generated_code_model = Vendor
    generated_code_field = "vendor_code"
    generated_code_prefix = "VEN-"
    generated_code_yearly = True
    form_class = VendorForm
    template_name = 'vendor_data_collection/vendor_form.html'
    success_url = reverse_lazy('vendor_data_collection:vendor-list')

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        response = super().form_valid(form)
        _record_vendor_audit(self.object, VendorAuditAction.CREATED, self.request.user)
        messages.success(self.request, 'Vendor created successfully.')
        return response


class VendorUpdateView(InternalAccessMixin, GeneratedCodePreviewMixin, UpdateView):
    model = Vendor
    generated_code_model = Vendor
    generated_code_field = "vendor_code"
    generated_code_prefix = "VEN-"
    generated_code_yearly = True
    form_class = VendorForm
    template_name = 'vendor_data_collection/vendor_form.html'
    success_url = reverse_lazy('vendor_data_collection:vendor-list')

    def form_valid(self, form):
        old = {'vendor_name': self.get_object().vendor_name, 'is_active': self.get_object().is_active}
        response = super().form_valid(form)
        _record_vendor_audit(self.object, VendorAuditAction.UPDATED, self.request.user, old=old, new={'vendor_name': self.object.vendor_name, 'is_active': self.object.is_active})
        messages.success(self.request, 'Vendor updated successfully.')
        return response


class VendorDetailView(InternalAccessMixin, DetailView):
    model = Vendor
    template_name = 'vendor_data_collection/vendor_detail.html'
    context_object_name = 'vendor'

    def get_queryset(self):
        return Vendor.objects.prefetch_related('contacts', 'assignments', 'plants')


class VendorContactCreateView(InternalAccessMixin, CreateView):
    model = VendorContact
    form_class = VendorContactForm
    template_name = 'vendor_data_collection/contact_form.html'

    def dispatch(self, request, *args, **kwargs):
        self.vendor = get_object_or_404(Vendor, pk=kwargs['vendor_pk'])
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['vendor'] = self.vendor
        return kwargs

    def form_valid(self, form):
        form.instance.vendor = self.vendor
        response = super().form_valid(form)
        _record_vendor_audit(self.vendor, VendorAuditAction.CONTACT_ADDED, self.request.user, contact=self.object)
        messages.success(self.request, 'Vendor contact added.')
        return response

    def get_success_url(self):
        return reverse('vendor_data_collection:vendor-detail', kwargs={'pk': self.vendor.pk})


class VendorContactUpdateView(InternalAccessMixin, UpdateView):
    model = VendorContact
    form_class = VendorContactForm
    template_name = 'vendor_data_collection/contact_form.html'

    def get_queryset(self):
        return VendorContact.objects.select_related('vendor')

    def form_valid(self, form):
        response = super().form_valid(form)
        _record_vendor_audit(self.object.vendor, VendorAuditAction.CONTACT_UPDATED, self.request.user, contact=self.object)
        messages.success(self.request, 'Vendor contact updated.')
        return response

    def get_success_url(self):
        return reverse('vendor_data_collection:vendor-detail', kwargs={'pk': self.object.vendor_id})


class VendorContactOptionsView(InternalAccessMixin, View):
    def get(self, request, *args, **kwargs):
        vendor = get_object_or_404(Vendor, pk=request.GET.get('vendor'), is_active=True)
        contacts = VendorContact.objects.filter(
            vendor=vendor,
            is_active=True,
        ).order_by('-is_primary', 'full_name').values(
            'id', 'full_name', 'email', 'is_primary', 'designation', 'department'
        )
        return JsonResponse({'contacts': list(contacts)})


# -----------------------------------------------------------------------------
# Question library and question sets
# -----------------------------------------------------------------------------

class QuestionCategoryListView(InternalAccessMixin, ListView):
    model = VendorQuestionCategory
    template_name = 'vendor_data_collection/category_list.html'
    context_object_name = 'categories'

    def get_queryset(self):
        return VendorQuestionCategory.objects.order_by('-created_at', '-pk')


class QuestionCategoryCreateView(InternalAccessMixin, GeneratedCodePreviewMixin, CreateView):
    model = VendorQuestionCategory
    generated_code_model = VendorQuestionCategory
    generated_code_field = "code"
    generated_code_prefix = "CAT-"
    form_class = VendorQuestionCategoryForm
    template_name = 'vendor_data_collection/category_form.html'
    success_url = reverse_lazy('vendor_data_collection:category-list')


class QuestionCategoryUpdateView(InternalAccessMixin, GeneratedCodePreviewMixin, UpdateView):
    model = VendorQuestionCategory
    generated_code_model = VendorQuestionCategory
    generated_code_field = "code"
    generated_code_prefix = "CAT-"
    form_class = VendorQuestionCategoryForm
    template_name = 'vendor_data_collection/category_form.html'
    success_url = reverse_lazy('vendor_data_collection:category-list')


class QuestionListView(InternalAccessMixin, ListView):
    model = VendorQuestion
    template_name = 'vendor_data_collection/question_list.html'
    context_object_name = 'questions'
    paginate_by = 30

    def get_queryset(self):
        qs = VendorQuestion.objects.select_related('category')
        search = self.request.GET.get('q', '').strip()
        category = self.request.GET.get('category')
        answer_type = self.request.GET.get('answer_type')
        if search:
            qs = qs.filter(Q(question_code__icontains=search) | Q(question_text__icontains=search))
        if category:
            qs = qs.filter(category_id=category)
        if answer_type:
            qs = qs.filter(answer_type=answer_type)
        return qs.order_by('-created_at', '-pk')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['categories'] = VendorQuestionCategory.objects.filter(is_active=True)
        context['answer_types'] = AnswerType.choices
        return context


class QuestionCreateView(InternalAccessMixin, GeneratedCodePreviewMixin, CreateView):
    model = VendorQuestion
    generated_code_model = VendorQuestion
    generated_code_field = "question_code"
    generated_code_prefix = "QUE-"
    form_class = VendorQuestionForm
    template_name = 'vendor_data_collection/question_form.html'
    success_url = reverse_lazy('vendor_data_collection:question-list')

    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        if form.is_valid():
            self.object = form.save(commit=False)
            self.object.created_by = request.user
            self.object.save()
            messages.success(request, 'Question created successfully.')
            return redirect(self.get_success_url())
        return self.form_invalid(form)


class QuestionUpdateView(InternalAccessMixin, GeneratedCodePreviewMixin, UpdateView):
    model = VendorQuestion
    generated_code_model = VendorQuestion
    generated_code_field = "question_code"
    generated_code_prefix = "QUE-"
    form_class = VendorQuestionForm
    template_name = 'vendor_data_collection/question_form.html'
    success_url = reverse_lazy('vendor_data_collection:question-list')

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()
        if form.is_valid():
            self.object = form.save()
            messages.success(request, 'Question updated. Existing assignment snapshots remain unchanged.')
            return redirect(self.get_success_url())
        return self.form_invalid(form)


class QuestionSetListView(InternalAccessMixin, ListView):
    model = VendorQuestionSet
    template_name = 'vendor_data_collection/question_set_list.html'
    context_object_name = 'question_sets'

    def get_queryset(self):
        return VendorQuestionSet.objects.order_by('-created_at', '-pk')


class QuestionSetCreateView(InternalAccessMixin, GeneratedCodePreviewMixin, CreateView):
    model = VendorQuestionSet
    generated_code_model = VendorQuestionSet
    generated_code_field = "code"
    generated_code_prefix = "QSET-"
    form_class = VendorQuestionSetForm
    template_name = 'vendor_data_collection/question_set_form.html'
    success_url = reverse_lazy('vendor_data_collection:question-set-list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['item_formset'] = kwargs.get('item_formset') or VendorQuestionSetItemFormSet()
        context['question_categories'] = VendorQuestionCategory.objects.filter(is_active=True)
        context['bulk_questions'] = VendorQuestion.objects.filter(
            is_active=True,
            category__is_active=True,
        ).select_related('category').order_by(
            'category__display_order', 'category__name', 'display_order', 'question_code'
        )
        return context

    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        item_formset = VendorQuestionSetItemFormSet(request.POST)
        if form.is_valid() and item_formset.is_valid():
            with transaction.atomic():
                obj = form.save(commit=False)
                obj.created_by = request.user
                obj.save()
                self.object = obj
                item_formset.instance = obj
                item_formset.save()
            messages.success(request, 'Question set created.')
            return redirect(self.get_success_url())
        return self.render_to_response(self.get_context_data(form=form, item_formset=item_formset))


class QuestionSetUpdateView(InternalAccessMixin, GeneratedCodePreviewMixin, UpdateView):
    model = VendorQuestionSet
    generated_code_model = VendorQuestionSet
    generated_code_field = "code"
    generated_code_prefix = "QSET-"
    form_class = VendorQuestionSetForm
    template_name = 'vendor_data_collection/question_set_form.html'
    success_url = reverse_lazy('vendor_data_collection:question-set-list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['item_formset'] = kwargs.get('item_formset') or VendorQuestionSetItemFormSet(instance=self.object)
        context['question_categories'] = VendorQuestionCategory.objects.filter(is_active=True)
        context['bulk_questions'] = VendorQuestion.objects.filter(
            is_active=True,
            category__is_active=True,
        ).select_related('category').order_by(
            'category__display_order', 'category__name', 'display_order', 'question_code'
        )
        return context

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()
        item_formset = VendorQuestionSetItemFormSet(request.POST, instance=self.object)
        if form.is_valid() and item_formset.is_valid():
            with transaction.atomic():
                form.save()
                item_formset.save()
            messages.success(request, 'Question set updated.')
            return redirect(self.get_success_url())
        return self.render_to_response(self.get_context_data(form=form, item_formset=item_formset))


# -----------------------------------------------------------------------------
# Assignments / assignment wizard
# -----------------------------------------------------------------------------

class AssignmentListView(InternalAccessMixin, ListView):
    model = VendorAssignment
    template_name = 'vendor_data_collection/assignment_list.html'
    context_object_name = 'assignments'
    paginate_by = 25

    def get_queryset(self):
        qs = VendorAssignment.objects.select_related('vendor', 'assigned_by', 'question_set').prefetch_related('plants')
        search = self.request.GET.get('q', '').strip()
        status = self.request.GET.get('status', '')
        year = self.request.GET.get('year', '')
        if search:
            qs = qs.filter(Q(assignment_code__icontains=search) | Q(title__icontains=search) | Q(vendor__vendor_name__icontains=search))
        if status:
            qs = qs.filter(status=status)
        if year:
            qs = qs.filter(reporting_year=year)
        return qs.order_by('-created_at', '-pk')


class AssignmentCreateView(InternalAccessMixin, GeneratedCodePreviewMixin, CreateView):
    model = VendorAssignment
    generated_code_model = VendorAssignment
    generated_code_field = "assignment_code"
    generated_code_prefix = "VDA-"
    generated_code_yearly = True
    form_class = VendorAssignmentForm
    template_name = 'vendor_data_collection/assignment_form.html'

    def form_valid(self, form):
        try:
            with transaction.atomic():
                assignment = form.save(commit=False)
                assignment.assigned_by = self.request.user
                assignment.status = AssignmentStatus.ASSIGNED
                questions = list(form.cleaned_data['question_set'].items.select_related('question__category').filter(question__is_active=True).order_by('display_order', 'id')) if form.cleaned_data.get('question_set') else []
                if not questions:
                    form.add_error('question_set', 'Select a question set containing at least one active question.')
                    raise ValidationError('A non-empty question set is required.')
                source_questions = [item.question for item in questions]
                assignment.question_set_signature = _build_question_signature(source_questions)
                assignment.save()
                form.save_m2m()
                for index, question in enumerate(source_questions, start=1):
                    _snapshot_question(question, assignment, index)
                contact_ids = self.request.POST.getlist('contacts')
                contacts = VendorContact.objects.filter(vendor=assignment.vendor, is_active=True, pk__in=contact_ids)
                if not contacts.exists():
                    contacts = VendorContact.objects.filter(vendor=assignment.vendor, is_active=True)
                for index, contact in enumerate(contacts):
                    VendorAssignmentContact.objects.create(
                        assignment=assignment, vendor_contact=contact,
                        is_primary_coordinator=(index == 0),
                    )
                _record_assignment_audit(assignment, AssignmentAuditAction.CREATED, self.request.user, new={'status': assignment.status, 'question_count': len(source_questions)})
            self.object = assignment
            from .invitations import queue_assignment_invitations
            queue_assignment_invitations(assignment, self.request)
            messages.success(
                self.request,
                'Success! We have saved your assignment and started notifying the vendors.',
            )
            return redirect(self.get_success_url())
        except ValidationError:
            return self.form_invalid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        vendor_id = self.request.POST.get('vendor') or self.request.GET.get('vendor')
        context['available_contacts'] = VendorContact.objects.filter(vendor_id=vendor_id, is_active=True) if vendor_id else VendorContact.objects.none()
        context['selected_contact_ids'] = {
            int(contact_id)
            for contact_id in self.request.POST.getlist('contacts')
            if contact_id.isdigit()
        }
        context['select_all_contacts_by_default'] = self.request.method == 'GET' and bool(vendor_id)
        return context

    def get_success_url(self):
        return reverse('vendor_data_collection:assignment-detail', kwargs={'pk': self.object.pk})


class AssignmentUpdateView(InternalAccessMixin, GeneratedCodePreviewMixin, UpdateView):
    model = VendorAssignment
    generated_code_model = VendorAssignment
    generated_code_field = "assignment_code"
    generated_code_prefix = "VDA-"
    generated_code_yearly = True
    form_class = VendorAssignmentDetailsForm
    template_name = 'vendor_data_collection/assignment_edit_form.html'
    context_object_name = 'assignment'

    def get_queryset(self):
        return VendorAssignment.objects.select_related('vendor').prefetch_related('plants')

    def form_valid(self, form):
        assignment = self.object
        original = VendorAssignment.objects.get(pk=assignment.pk)
        old_values = self._details_snapshot(original)
        old_due_at = original.due_at

        with transaction.atomic():
            assignment = form.save(commit=False)
            if assignment.due_at != old_due_at:
                assignment.refresh_status_from_dates(save=False)
            assignment.save()
            form.save_m2m()
            _ensure_active_vendor_contacts_linked(assignment)
            new_values = self._details_snapshot(assignment)
            if old_values != new_values:
                _record_assignment_audit(
                    assignment,
                    AssignmentAuditAction.UPDATED,
                    self.request.user,
                    old=old_values,
                    new=new_values,
                )

        self.object = assignment
        from .invitations import queue_assignment_invitations
        queue_assignment_invitations(assignment, self.request, is_update=True)
        messages.success(
            self.request,
            'Success! We have saved your assignment and started notifying the vendors.',
        )
        return redirect(self.get_success_url())

    @staticmethod
    def _details_snapshot(assignment):
        return {
            'title': assignment.title,
            'purpose': assignment.purpose,
            'reporting_year': assignment.reporting_year,
            'reporting_period_type': assignment.reporting_period_type,
            'reporting_period': assignment.reporting_period,
            'reporting_period_label': assignment.reporting_period_label,
            'period_start': assignment.period_start.isoformat() if assignment.period_start else None,
            'period_end': assignment.period_end.isoformat() if assignment.period_end else None,
            'plants': sorted(assignment.plants.values_list('pk', flat=True)),
            'due_at': assignment.due_at.isoformat(),
            'instructions': assignment.instructions,
            'allow_shared_access': assignment.allow_shared_access,
        }

    def get_success_url(self):
        return reverse('vendor_data_collection:assignment-detail', kwargs={'pk': self.object.pk})


class AssignmentDetailView(InternalAccessMixin, DetailView):
    model = VendorAssignment
    template_name = 'vendor_data_collection/assignment_detail.html'
    context_object_name = 'assignment'

    def get_queryset(self):
        return (
            VendorAssignment.objects
            .select_related('vendor', 'assigned_by', 'question_set')
            .prefetch_related(
                'contacts__vendor_contact',
                'assigned_questions__response__evidence',
                'audit_logs',
            )
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        assignment = self.object
        context['response_count'] = assignment.responses.count()
        context['answered_count'] = assignment.responses.filter(
            is_draft=False
        ).count()
        context['question_count'] = assignment.assigned_questions.count()

        for question in assignment.assigned_questions.all():

            if (
                question.answer_type != AnswerType.TABLE
                or not question.table_configuration_snapshot
            ):
                question.table_data = None
                continue

            try:
                response = question.response
            except VendorResponse.DoesNotExist:
                response = None

            question.table_data = build_table_presentation(
                question.table_configuration_snapshot,
                response.answer_json if response else {"rows": []},
            )

        return context


class AssignmentReopenView(InternalAccessMixin, FormView):
    form_class = AssignmentReasonForm
    template_name = 'vendor_data_collection/action_form.html'
    title = 'Reopen assignment'
    submit_label = 'Reopen assignment'

    def dispatch(self, request, *args, **kwargs):
        self.assignment = get_object_or_404(VendorAssignment, pk=kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        if self.assignment.status not in [
            AssignmentStatus.SUBMITTED,
            AssignmentStatus.CLOSED,
            AssignmentStatus.CANCELLED,
        ]:
            messages.error(request, 'Only completed or cancelled assignments can be reopened.')
            return redirect('vendor_data_collection:assignment-detail', pk=self.assignment.pk)
        return super().get(request, *args, **kwargs)

    def form_valid(self, form):
        assignment = self.assignment
        old = assignment.status
        if old not in [AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED, AssignmentStatus.CANCELLED]:
            messages.error(self.request, 'Only completed or cancelled assignments can be reopened.')
            return redirect('vendor_data_collection:assignment-detail', pk=assignment.pk)
        assignment.status = AssignmentStatus.IN_PROGRESS
        assignment.submitted_at = None
        assignment.closed_at = None
        assignment.cancelled_at = None
        assignment.save(update_fields=['status', 'submitted_at', 'closed_at', 'cancelled_at', 'updated_at'])
        VendorSubmission.objects.filter(assignment=assignment, status=SubmissionStatus.SUBMITTED).update(status=SubmissionStatus.SUPERSEDED)
        _record_assignment_audit(assignment, AssignmentAuditAction.REOPENED, self.request.user, old={'status': old}, new={'status': assignment.status}, reason=form.cleaned_data['reason'])
        messages.success(self.request, 'Assignment reopened.')
        return redirect('vendor_data_collection:assignment-detail', pk=assignment.pk)

    def get_success_url(self):
        return reverse('vendor_data_collection:assignment-detail', kwargs={'pk': self.assignment.pk})


class AssignmentExtendDueDateView(InternalAccessMixin, FormView):
    form_class = ExtendAssignmentDueDateForm
    template_name = 'vendor_data_collection/action_form.html'
    title = 'Extend due date'
    submit_label = 'Extend due date'

    def dispatch(self, request, *args, **kwargs):
        self.assignment = get_object_or_404(VendorAssignment, pk=kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['assignment'] = self.assignment
        return kwargs

    def form_valid(self, form):
        old_due = self.assignment.due_at.isoformat()
        self.assignment.due_at = form.cleaned_data['new_due_at']
        self.assignment.refresh_status_from_dates(save=False)
        self.assignment.save(update_fields=['due_at', 'status', 'updated_at'])
        _record_assignment_audit(self.assignment, AssignmentAuditAction.DUE_DATE_EXTENDED, self.request.user, old={'due_at': old_due}, new={'due_at': self.assignment.due_at.isoformat()}, reason=form.cleaned_data['reason'])
        messages.success(self.request, 'Assignment due date extended.')
        return redirect('vendor_data_collection:assignment-detail', pk=self.assignment.pk)


class AssignmentCancelView(InternalAccessMixin, FormView):
    form_class = AssignmentReasonForm
    template_name = 'vendor_data_collection/action_form.html'
    title = 'Cancel assignment'
    submit_label = 'Cancel assignment'

    def dispatch(self, request, *args, **kwargs):
        self.assignment = get_object_or_404(VendorAssignment, pk=kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        old = self.assignment.status
        self.assignment.status = AssignmentStatus.CANCELLED
        self.assignment.cancelled_at = timezone.now()
        self.assignment.save(update_fields=['status', 'cancelled_at', 'updated_at'])
        _record_assignment_audit(self.assignment, AssignmentAuditAction.CANCELLED, self.request.user, old={'status': old}, new={'status': self.assignment.status}, reason=form.cleaned_data['reason'])
        messages.success(self.request, 'Assignment cancelled.')
        return redirect('vendor_data_collection:assignment-detail', pk=self.assignment.pk)


# -----------------------------------------------------------------------------
# Submitted data / response details / evidence
# -----------------------------------------------------------------------------

class SubmittedDataListView(InternalAccessMixin, ListView):
    model = VendorSubmission
    template_name = 'vendor_data_collection/submitted_data_list.html'
    context_object_name = 'submissions'
    paginate_by = 30

    def get_queryset(self):
        qs = VendorSubmission.objects.select_related('assignment__vendor', 'submitted_by_contact', 'submitted_by_user').prefetch_related('assignment__assigned_questions__response')
        search = self.request.GET.get('q', '').strip()
        year = self.request.GET.get('year', '')
        if search:
            qs = qs.filter(Q(assignment__vendor__vendor_name__icontains=search) | Q(assignment__assignment_code__icontains=search) | Q(confirmation_id__icontains=search))
        if year:
            qs = qs.filter(assignment__reporting_year=year)
        return qs.order_by('-submitted_at', '-pk')


class SubmittedAssignmentDetailView(InternalAccessMixin, DetailView):
    model = VendorAssignment
    template_name = 'vendor_data_collection/submitted_data_detail.html'
    context_object_name = 'assignment'

    def get_queryset(self):
        return VendorAssignment.objects.filter(status__in=[AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED]).select_related('vendor').prefetch_related('assigned_questions__response__evidence', 'assigned_questions__responsibilities')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        assignment = self.object
        for question in assignment.assigned_questions.all():

            if (
                question.answer_type == AnswerType.TABLE
                and question.table_configuration_snapshot
            ):
                try:
                    response = question.response
                except VendorResponse.DoesNotExist:
                    response = None

                question.table_data = build_table_presentation(
                    question.table_configuration_snapshot,
                    response.answer_json if response else {"rows": []},
                )
            else:
                question.table_data = None

        return context


class SubmittedAssignmentPDFView(InternalAccessMixin, View):
    """Download the structured PDF report for a submitted vendor assignment."""

    def get(self, request, pk):
        from .submission_pdf import generate_vendor_submission_pdf

        assignment = get_object_or_404(
            VendorAssignment.objects.filter(
                status__in=[AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED]
            ).select_related("vendor", "question_set").prefetch_related(
                "vendor__contacts",
                "vendor__plants__city", "vendor__plants__state", "vendor__plants__country",
                "plants__city", "plants__state", "plants__country",
                "assigned_questions__response__evidence__uploaded_contact",
                "assigned_questions__response__evidence__uploaded_by",
                "submission_records__submitted_by_contact",
                "submission_records__submitted_by_user",
            ),
            pk=pk,
        )
        buffer = generate_vendor_submission_pdf(assignment)
        filename = f"{assignment.assignment_code}_submission.pdf"
        response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ResponseHistoryView(InternalAccessMixin, DetailView):
    model = VendorResponse
    template_name = 'vendor_data_collection/response_history.html'
    context_object_name = 'response'

    def get_queryset(self):
        return VendorResponse.objects.select_related('assignment', 'assignment_question').prefetch_related('history__vendor_contact', 'history__user', 'evidence')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        response = self.object
        question = response.assignment_question
        history_entries = list(response.history.all())

        if (
            question.answer_type == AnswerType.TABLE
            and question.table_configuration_snapshot
        ):
            question_data = build_table_presentation(
                question.table_configuration_snapshot,
                response.answer_json or {"rows": []},
            )

            context["table_data"] = question_data

            for history_entry in history_entries:
                for answer_name in ("previous", "new"):
                    answer = getattr(history_entry, f"{answer_name}_answer_display")
                    table_data = (
                        build_table_presentation(
                            question.table_configuration_snapshot,
                            answer,
                        )
                        if answer is not None
                        else None
                    )
                    setattr(history_entry, f"{answer_name}_table_data", table_data)
        else:
            context["table_data"] = None

        context["history_entries"] = history_entries
        return context



class EvidenceDownloadView(InternalAccessMixin, View):
    def get(self, request, pk):
        evidence = get_object_or_404(VendorResponseEvidence, pk=pk, is_active=True)
        if not evidence.file:
            raise PermissionDenied
        response = HttpResponse(evidence.file.open('rb').read(), content_type='application/octet-stream')
        response['Content-Disposition'] = f'attachment; filename="{evidence.original_filename}"'
        return response


class SubmittedDataExcelView(InternalAccessMixin, View):
    """Export submitted vendor answers and table responses as a styled workbook."""

    NORMAL_HEADERS = [
        "Vendor Name", "Vendor Code", "Assignment Code", "Reporting Year",
        "Reporting Period", "Question Code", "Category", "Question", "Answer",
        "Submitted At", "Confirmation ID",
    ]
    TABLE_ID_HEADERS = [
        "Vendor Name", "Vendor Code", "Assignment Code", "Reporting Year",
        "Reporting Period", "Question Code", "Category", "Question",
        "Table Row Number",
    ]
    HEADER_FILL = "196B24"
    ALT_FILL = "F2F7F2"
    BORDER_COLOR = "D5DED7"

    @staticmethod
    def _submission_for(assignment):
        return next(
            (item for item in assignment.submission_records.all()
             if item.status == SubmissionStatus.SUBMITTED),
            None,
        )

    @staticmethod
    def _normal_answer(question, response):
        if response is None:
            return None
        value = response.get_answer_value()
        if value in (None, "", [], {}):
            value = None

        if question.answer_type in {AnswerType.SHORT_TEXT, AnswerType.LONG_TEXT}:
            return value if isinstance(value, str) or value is None else str(value)
        if question.answer_type == AnswerType.NUMBER:
            return response.answer_number
        if question.answer_type == AnswerType.DATE:
            return response.answer_date
        if question.answer_type == AnswerType.YES_NO:
            if response.answer_boolean is not None:
                return "Yes" if response.answer_boolean else "No"
            if value is None:
                return None
            return "Yes" if str(value).strip().lower() in {"yes", "true", "1"} else "No"
        if question.answer_type in {AnswerType.SINGLE_SELECT, AnswerType.MULTI_SELECT}:
            values = value if isinstance(value, list) else [value]
            options_by_value = {
                str(option.get("value")): str(option.get("label") or option.get("value"))
                for option in (question.options_snapshot or [])
                if isinstance(option, dict)
            }
            labels = [options_by_value.get(str(item), str(item)) for item in values if item not in (None, "")]
            return ", ".join(labels) if labels else None
        if question.answer_type == AnswerType.FILE:
            filenames = [
                evidence.original_filename or evidence.file.name
                for evidence in (response.evidence.all() if response else [])
                if evidence.is_active
            ]
            if filenames:
                return ", ".join(filenames)
            if isinstance(value, dict):
                names = [value.get("name") or value.get("filename")]
                return ", ".join(str(name) for name in names if name) or None
            if isinstance(value, list):
                names = [
                    item.get("name") or item.get("filename") if isinstance(item, dict) else item
                    for item in value
                ]
                return ", ".join(str(name) for name in names if name not in (None, "")) or None
            return str(value) if value is not None else None

        # Keep unexpected structured values readable without leaking JSON.
        if isinstance(value, dict):
            return ", ".join(f"{key}: {item}" for key, item in value.items())
        if isinstance(value, list):
            return ", ".join(str(item) for item in value)
        return value

    @staticmethod
    def _write_cell(cell, value):
        # Keep all externally supplied strings as literal cell text, even if
        # they begin with a character Excel could interpret as a formula.
        if isinstance(value, datetime) and timezone.is_aware(value):
            value = timezone.localtime(value).replace(tzinfo=None)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"

    def _format_sheet(self, worksheet, rows):
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        for row_index, values in enumerate(rows, start=1):
            worksheet.append([None] * len(values))
            for column_index, value in enumerate(values, start=1):
                cell = worksheet.cell(row=row_index, column=column_index)
                self._write_cell(cell, value)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                cell.border = Border(
                    left=Side(style="thin", color=self.BORDER_COLOR),
                    right=Side(style="thin", color=self.BORDER_COLOR),
                    top=Side(style="thin", color=self.BORDER_COLOR),
                    bottom=Side(style="thin", color=self.BORDER_COLOR),
                )
                if row_index == 1:
                    cell.fill = PatternFill("solid", fgColor=self.HEADER_FILL)
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                else:
                    cell.fill = PatternFill(
                        "solid", fgColor="FFFFFF" if row_index % 2 == 0 else self.ALT_FILL
                    )
                    if isinstance(value, datetime):
                        cell.number_format = "dd mmm yyyy hh:mm"
                    elif isinstance(value, date):
                        cell.number_format = "dd mmm yyyy"
                    elif isinstance(value, Decimal):
                        cell.number_format = "#,##0.####"

        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
        worksheet.row_dimensions[1].height = 32
        for column_index in range(1, worksheet.max_column + 1):
            max_length = max(
                (len(str(worksheet.cell(row=r, column=column_index).value or ""))
                 for r in range(1, worksheet.max_row + 1)),
                default=10,
            )
            header = str(worksheet.cell(1, column_index).value or "")
            width = min(max(max_length + 2, len(header) + 2, 12), 58)
            worksheet.column_dimensions[get_column_letter(column_index)].width = width

        for row_index in range(2, worksheet.max_row + 1):
            estimated_lines = 1
            for column_index in range(1, worksheet.max_column + 1):
                value = worksheet.cell(row=row_index, column=column_index).value
                if value is None:
                    continue
                width = worksheet.column_dimensions[get_column_letter(column_index)].width or 12
                line_count = sum(
                    max(1, (len(line) + max(int(width) - 2, 1) - 1) // max(int(width) - 2, 1))
                    for line in str(value).splitlines() or [""]
                )
                estimated_lines = max(estimated_lines, line_count)
            worksheet.row_dimensions[row_index].height = min(max(estimated_lines * 14, 24), 400)

    def get(self, request, *args, **kwargs):
        from io import BytesIO
        from openpyxl import Workbook
        from openpyxl.styles import Font
        from .table_questions import build_table_presentation

        assignments = list(
            VendorAssignment.objects.filter(
                status__in=[AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED]
            ).select_related("vendor").prefetch_related(
                "assigned_questions__response__evidence",
                "submission_records",
            ).order_by("vendor__vendor_name", "assignment_code")
        )

        normal_rows = [self.NORMAL_HEADERS]
        table_identifiers = []
        table_data = []
        dynamic_headers = []
        dynamic_header_set = set()

        for assignment in assignments:
            submission = self._submission_for(assignment)
            submitted_at = submission.submitted_at if submission else assignment.submitted_at
            confirmation_id = submission.confirmation_id if submission else ""
            reporting_period = assignment.reporting_period_label or assignment.reporting_period

            for question in assignment.assigned_questions.all():
                try:
                    response = question.response
                except VendorResponse.DoesNotExist:
                    response = None

                if question.answer_type != AnswerType.TABLE:
                    normal_rows.append([
                        assignment.vendor.vendor_name,
                        assignment.vendor.vendor_code,
                        assignment.assignment_code,
                        assignment.reporting_year,
                        reporting_period,
                        question.question_code,
                        question.category_name,
                        question.question_text,
                        self._normal_answer(question, response),
                        submitted_at,
                        confirmation_id,
                    ])
                    continue

                configuration = question.table_configuration_snapshot or {}
                try:
                    presentation = build_table_presentation(
                        configuration,
                        response.answer_json if response else {"rows": []},
                    )
                except (TypeError, ValueError, ValidationError):
                    # A missing/invalid legacy snapshot still gets a clearly
                    # identified row without exposing the underlying JSON.
                    table_identifiers.append([
                        assignment.vendor.vendor_name, assignment.vendor.vendor_code,
                        assignment.assignment_code, assignment.reporting_year,
                        reporting_period, question.question_code, question.category_name,
                        question.question_text, "",
                    ])
                    table_data.append({})
                    continue

                columns = presentation.get("columns", [])
                for column in columns:
                    label = str(column.get("label") or column.get("id") or "Column")
                    # Prefix with the question code so distinct table schemas
                    # cannot silently share a column with different meaning.
                    header = f"{assignment.assignment_code} / {question.question_code} v{question.question_version} | {label}"
                    if header not in dynamic_header_set:
                        dynamic_header_set.add(header)
                        dynamic_headers.append(header)

                presented_rows = presentation.get("rows", [])
                if not presented_rows:
                    presented_rows = [{"cells": []}]
                for row_number, presented_row in enumerate(presented_rows, start=1):
                    values = {}
                    for column, cell in zip(columns, presented_row.get("cells", [])):
                        header = f"{assignment.assignment_code} / {question.question_code} v{question.question_version} | {column.get('label') or column.get('id') or 'Column'}"
                        if cell.get("type") == "label":
                            value = cell.get("value", "")
                        else:
                            value = cell.get("answer", "")
                        input_type = cell.get("input_type")
                        if input_type in {"number", "decimal"} and value not in (None, ""):
                            try:
                                value = Decimal(str(value))
                            except Exception:
                                pass
                        elif input_type == "date" and value:
                            try:
                                value = date.fromisoformat(str(value))
                            except ValueError:
                                pass
                        elif input_type == "yes_no" and value not in (None, ""):
                            value = "Yes" if value is True or str(value).strip().lower() in {"yes", "true", "1"} else "No"
                        elif cell.get("type") == "calculated" and value not in (None, ""):
                            try:
                                value = Decimal(str(value))
                            except Exception:
                                pass
                        if isinstance(value, (dict, list)):
                            value = ", ".join(str(item) for item in value) if isinstance(value, list) else ""
                        values[header] = value
                    table_identifiers.append([
                        assignment.vendor.vendor_name,
                        assignment.vendor.vendor_code,
                        assignment.assignment_code,
                        assignment.reporting_year,
                        reporting_period,
                        question.question_code,
                        question.category_name,
                        question.question_text,
                        row_number,
                    ])
                    table_data.append(values)

        table_rows = [self.TABLE_ID_HEADERS + dynamic_headers]
        for identifiers, values in zip(table_identifiers, table_data):
            table_rows.append(identifiers + [values.get(header, "") for header in dynamic_headers])

        workbook = Workbook()
        submitted_sheet = workbook.active
        submitted_sheet.title = "Submitted Data"
        self._format_sheet(submitted_sheet, normal_rows)

        table_sheet = workbook.create_sheet("Table Responses")
        self._format_sheet(table_sheet, table_rows)

        # Use distinct header styling while preserving the requested green fill.
        for worksheet in workbook.worksheets:
            for cell in worksheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")

        output = BytesIO()
        workbook.save(output)
        result = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        result["Content-Disposition"] = 'attachment; filename="vendor-submitted-data.xlsx"'
        return result


# -----------------------------------------------------------------------------
# Vendor portal
# -----------------------------------------------------------------------------

class VendorPortalDashboardView(VendorPortalAccessMixin, ListView):
    template_name = 'vendor_data_collection/portal/dashboard.html'
    context_object_name = 'assignments'

    def get_queryset(self):
        return VendorAssignment.objects.filter(
            vendor=self.vendor_contact.vendor,
            contacts__vendor_contact=self.vendor_contact,
            contacts__is_active=True,
        ).exclude(status=AssignmentStatus.CANCELLED).distinct().prefetch_related(
            'assigned_questions'
        ).order_by('-created_at', '-pk')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['vendor_contact'] = self.vendor_contact
        return context


class VendorPortalAssignmentDetailView(VendorPortalAccessMixin, DetailView):
    model = VendorAssignment
    template_name = 'vendor_data_collection/portal/assignment_detail.html'
    context_object_name = 'assignment'

    def get_queryset(self):
        return VendorAssignment.objects.filter(
            vendor=self.vendor_contact.vendor,
            contacts__vendor_contact=self.vendor_contact,
            contacts__is_active=True,
        ).distinct().prefetch_related('assigned_questions__response', 'assigned_questions__responsibilities')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_submit'] = self.vendor_contact.can_submit_assignment and VendorAssignmentContact.objects.filter(assignment=self.object, vendor_contact=self.vendor_contact, is_active=True, can_submit=True).exists()
        for question in self.object.assigned_questions.all():
            if question.answer_type != AnswerType.TABLE or not question.table_configuration_snapshot:
                question.table_data = None
                continue
            try:
                response = question.response
            except VendorResponse.DoesNotExist:
                response = None
            question.table_data = build_table_presentation(
                question.table_configuration_snapshot,
                response.answer_json if response else {"rows": []},
            )
        return context


class VendorPortalResponseUpdateView(VendorPortalAccessMixin, View):
    """Save a draft answer for a question assigned to the logged-in contact."""
    http_method_names = ['post']

    def post(self, request, assignment_pk, question_pk):
        assignment = get_object_or_404(VendorAssignment, pk=assignment_pk, vendor=self.vendor_contact.vendor)
        link = get_object_or_404(VendorAssignmentContact, assignment=assignment, vendor_contact=self.vendor_contact, is_active=True, can_edit=True)
        if not self.vendor_contact.can_fill_data or not assignment.is_editable_by_vendor:
            raise PermissionDenied('This assignment is not open for editing.')
        question = get_object_or_404(VendorAssignmentQuestion, pk=question_pk, assignment=assignment)
        if not assignment.allow_shared_access and not question.responsibilities.filter(vendor_contact=self.vendor_contact, is_active=True).exists():
            raise PermissionDenied('You are not assigned to this question.')

        response, _ = VendorResponse.objects.get_or_create(assignment=assignment, assignment_question=question)
        form = VendorResponseForm(request.POST, instance=response, assignment_question=question)
        if not form.is_valid():
            answer_errors = form.errors.get('answer_json')
            detail = " ".join(str(error) for error in answer_errors) if answer_errors else ""
            messages.error(request, detail or 'Please correct the answer and try again.')
            return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)

        evidence_form = None
        uploaded_file = request.FILES.get('file')
        if uploaded_file:
            evidence_form = VendorResponseEvidenceForm(request.POST, request.FILES)
            if not evidence_form.is_valid():
                messages.error(
                    request,
                    'Evidence could not be uploaded. Check the file type and ensure it is no larger than 10 MB.',
                )
                return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)

        previous = _response_answer_snapshot(response)
        with transaction.atomic():
            response = form.save(commit=False)
            now = timezone.now()
            response.last_updated_by = request.user
            response.last_updated_contact = self.vendor_contact
            response.last_answered_at = now
            response.last_saved_at = now
            if response.first_answered_at is None and response.is_answered:
                response.first_answered_by = request.user
                response.first_answered_contact = self.vendor_contact
                response.first_answered_at = now
            response.is_draft = True
            response.full_clean()
            response.save()
            VendorResponseHistory.objects.create(
                response=response, assignment=assignment, vendor_contact=self.vendor_contact,
                user=request.user, action=ResponseAction.DRAFT_SAVED,
                previous_answer=previous, new_answer=_response_answer_snapshot(response),
                change_summary='Vendor saved a draft answer.',
            )
            if evidence_form:
                evidence = evidence_form.save(commit=False)
                evidence.response = response
                evidence.original_filename = uploaded_file.name
                evidence.file_size = uploaded_file.size
                evidence.uploaded_by = request.user
                evidence.uploaded_contact = self.vendor_contact
                evidence.save()
                if response.first_answered_at is None:
                    response.first_answered_by = request.user
                    response.first_answered_contact = self.vendor_contact
                    response.first_answered_at = now
                    response.save(update_fields=[
                        "first_answered_by",
                        "first_answered_contact",
                        "first_answered_at",
                        "updated_at",
                    ])
                VendorResponseHistory.objects.create(
                    response=response, assignment=assignment, vendor_contact=self.vendor_contact,
                    user=request.user, action=ResponseAction.EVIDENCE_UPLOADED,
                    change_summary=f'Uploaded evidence: {evidence.original_filename}',
                )
            if assignment.first_started_at is None:
                assignment.first_started_at = now
            assignment.last_activity_at = now
            assignment.status = AssignmentStatus.IN_PROGRESS
            assignment.save(update_fields=['first_started_at', 'last_activity_at', 'status', 'updated_at'])
        messages.success(
            request,
            'Answer saved and evidence uploaded.' if evidence_form else 'Answer saved.',
        )
        return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)


class VendorPortalEvidenceUploadView(VendorPortalAccessMixin, View):
    http_method_names = ['post']

    def post(self, request, assignment_pk, question_pk):
        assignment = get_object_or_404(VendorAssignment, pk=assignment_pk, vendor=self.vendor_contact.vendor)
        get_object_or_404(VendorAssignmentContact, assignment=assignment, vendor_contact=self.vendor_contact, is_active=True, can_edit=True)
        if not self.vendor_contact.can_fill_data or not assignment.is_editable_by_vendor:
            raise PermissionDenied
        question = get_object_or_404(VendorAssignmentQuestion, pk=question_pk, assignment=assignment)
        response, _ = VendorResponse.objects.get_or_create(assignment=assignment, assignment_question=question)
        form = VendorResponseEvidenceForm(request.POST, request.FILES)
        if form.is_valid():
            evidence = form.save(commit=False)
            evidence.response = response
            evidence.original_filename = request.FILES['file'].name
            evidence.file_size = request.FILES['file'].size
            evidence.uploaded_by = request.user
            evidence.uploaded_contact = self.vendor_contact
            evidence.save()
            VendorResponseHistory.objects.create(
                response=response, assignment=assignment, vendor_contact=self.vendor_contact,
                user=request.user, action=ResponseAction.EVIDENCE_UPLOADED,
                change_summary=f'Uploaded evidence: {evidence.original_filename}',
            )
            messages.success(request, 'Evidence uploaded.')
        else:
            messages.error(request, 'Evidence could not be uploaded. Check the file type and size.')
        return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)


class VendorPortalEvidenceDownloadView(VendorPortalAccessMixin, View):
    def get(self, request, pk):
        evidence = get_object_or_404(
            VendorResponseEvidence.objects.select_related("response__assignment"),
            pk=pk,
            is_active=True,
            response__assignment__vendor=self.vendor_contact.vendor,
            response__assignment__contacts__vendor_contact=self.vendor_contact,
            response__assignment__contacts__is_active=True,
        )
        if not evidence.file:
            raise PermissionDenied
        return FileResponse(
            evidence.file.open("rb"),
            as_attachment=True,
            filename=evidence.original_filename,
        )


class VendorPortalSubmitAssignmentView(VendorPortalAccessMixin, View):
    http_method_names = ['post']

    @transaction.atomic
    def post(self, request, pk):
        assignment = get_object_or_404(VendorAssignment.objects.select_for_update(), pk=pk, vendor=self.vendor_contact.vendor)
        link = get_object_or_404(VendorAssignmentContact, assignment=assignment, vendor_contact=self.vendor_contact, is_active=True, can_submit=True)
        if not self.vendor_contact.can_submit_assignment or not assignment.is_editable_by_vendor:
            raise PermissionDenied('This assignment cannot be submitted.')
        questions = list(assignment.assigned_questions.all())
        responses = {r.assignment_question_id: r for r in VendorResponse.objects.filter(assignment=assignment)}
        missing = []
        for question in questions:
            if not question.is_required:
                continue
            response = responses.get(question.pk)
            if question.answer_type == AnswerType.FILE:
                answered = bool(response and response.evidence.filter(is_active=True).exists())
            else:
                answered = bool(response and response.is_answered)
            if not answered:
                missing.append(question)
        if missing:
            messages.error(request, f'{len(missing)} required question(s) still need an answer.')
            return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)
        for question in questions:
            if question.answer_type != AnswerType.TABLE or not question.table_configuration_snapshot:
                continue
            response = responses.get(question.pk)
            try:
                validate_table_response(
                    question.table_configuration_snapshot,
                    response.answer_json if response else {"rows": []},
                    previous=response.answer_json if response else None,
                    require_required=True,
                )
            except ValidationError as error:
                messages.error(request, f"{question.question_code}: {error.messages[0]}")
                return redirect('vendor_data_collection:portal-assignment-detail', pk=assignment.pk)
        now = timezone.now()
        for response in responses.values():
            response.is_draft = False
            response.submitted_by = request.user
            response.submitted_contact = self.vendor_contact
            response.submitted_at = now
            response.save(update_fields=['is_draft', 'submitted_by', 'submitted_contact', 'submitted_at', 'updated_at'])
            VendorResponseHistory.objects.create(
                response=response, assignment=assignment, vendor_contact=self.vendor_contact,
                user=request.user, action=ResponseAction.SUBMITTED,
                new_answer=_response_answer_snapshot(response),
                change_summary='Answer included in assignment submission.',
            )
        assignment.status = AssignmentStatus.SUBMITTED
        assignment.submitted_at = now
        assignment.last_activity_at = now
        assignment.save(update_fields=['status', 'submitted_at', 'last_activity_at', 'updated_at'])
        VendorSubmission.objects.filter(assignment=assignment, status=SubmissionStatus.SUBMITTED).update(status=SubmissionStatus.SUPERSEDED)
        submission = VendorSubmission.objects.create(
            assignment=assignment,
            confirmation_id=f'VDS-{uuid.uuid4().hex[:12].upper()}',
            submitted_by_user=request.user,
            submitted_by_contact=self.vendor_contact,
            submitted_at=now,
            status=SubmissionStatus.SUBMITTED,
            total_questions=len(questions),
            answered_questions=sum(1 for r in responses.values() if r.is_answered),
            submission_snapshot={'contact': self.vendor_contact.full_name},
            ip_address=self.request.META.get('REMOTE_ADDR'),
        )
        _record_assignment_audit(assignment, AssignmentAuditAction.SUBMITTED, request.user, new={'confirmation_id': submission.confirmation_id})
        messages.success(request, f'Submission received. Confirmation ID: {submission.confirmation_id}')
        return redirect('vendor_data_collection:portal-dashboard')


class VendorPortalSubmissionCompleteView(VendorPortalAccessMixin, DetailView):
    model = VendorSubmission
    template_name = 'vendor_data_collection/portal/submission_complete.html'
    context_object_name = 'submission'

    def get_queryset(self):
        return VendorSubmission.objects.filter(assignment__vendor=self.vendor_contact.vendor, submitted_by_contact=self.vendor_contact).select_related('assignment')


# -----------------------------------------------------------------------------
# Print view
# -----------------------------------------------------------------------------

class AssignmentPrintView(InternalAccessMixin, DetailView):
    model = VendorAssignment
    template_name = 'vendor_data_collection/print_assignment.html'
    context_object_name = 'assignment'

    def get_queryset(self):
        return VendorAssignment.objects.select_related('vendor').prefetch_related('assigned_questions__response__evidence')
