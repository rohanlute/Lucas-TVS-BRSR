import hashlib
import json
import uuid
from datetime import date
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

class InternalAccessMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Replace test_func with the project's granular permission checks if needed."""
    login_url = 'login'

    def test_func(self):
        user = self.request.user
        return user.is_authenticated and (user.is_staff or user.is_superuser)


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


class SubmittedDataCSVView(InternalAccessMixin, View):
    """Basic CSV export; use openpyxl/pandas if XLSX is required."""
    def get(self, request, *args, **kwargs):
        import csv
        from io import StringIO
        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(['Vendor', 'Assignment', 'Reporting Year', 'Reporting Period', 'Question Code', 'Question', 'Answer', 'Submitted At', 'Confirmation ID'])
        qs = VendorAssignment.objects.filter(status__in=[AssignmentStatus.SUBMITTED, AssignmentStatus.CLOSED]).select_related('vendor').prefetch_related('assigned_questions__response', 'submission_records')
        for assignment in qs:
            latest = assignment.submission_records.filter(status=SubmissionStatus.SUBMITTED).first()
            for question in assignment.assigned_questions.all():
                response = getattr(question, 'response', None)
                answer = ''
                if response:
                    answer = response.get_answer_value()
                    if isinstance(answer, (dict, list)):
                        answer = json.dumps(answer, ensure_ascii=False)
                writer.writerow([assignment.vendor.vendor_name, assignment.assignment_code, assignment.reporting_year, assignment.reporting_period_label, question.question_code, question.question_text, answer, latest.submitted_at.isoformat() if latest else '', latest.confirmation_id if latest else ''])
        result = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
        result['Content-Disposition'] = 'attachment; filename="vendor-submitted-data.csv"'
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
