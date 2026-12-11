from django.urls import path

from . import views

app_name = 'vendor_data_collection'

urlpatterns = [
    path('portal/login/', views.VendorPortalLoginView.as_view(), name='portal-login'),
    path('portal/logout/', views.VendorPortalLogoutView.as_view(), name='portal-logout'),
    # Internal dashboard and vendor directory
    path('', views.VendorDashboardView.as_view(), name='dashboard'),
    path('vendors/', views.VendorListView.as_view(), name='vendor-list'),
    path('vendors/add/', views.VendorCreateView.as_view(), name='vendor-create'),
    path('vendors/<int:pk>/', views.VendorDetailView.as_view(), name='vendor-detail'),
    path('vendors/<int:pk>/edit/', views.VendorUpdateView.as_view(), name='vendor-update'),
    path('vendors/<int:vendor_pk>/contacts/add/', views.VendorContactCreateView.as_view(), name='contact-create'),
    path('contacts/<int:pk>/edit/', views.VendorContactUpdateView.as_view(), name='contact-update'),
    path('contacts/options/', views.VendorContactOptionsView.as_view(), name='vendor-contact-options'),

    # Question library
    path('question-categories/', views.QuestionCategoryListView.as_view(), name='category-list'),
    path('question-categories/add/', views.QuestionCategoryCreateView.as_view(), name='category-create'),
    path('question-categories/<int:pk>/edit/', views.QuestionCategoryUpdateView.as_view(), name='category-update'),
    path('questions/', views.QuestionListView.as_view(), name='question-list'),
    path('questions/add/', views.QuestionCreateView.as_view(), name='question-create'),
    path('questions/<int:pk>/edit/', views.QuestionUpdateView.as_view(), name='question-update'),
    path('question-sets/', views.QuestionSetListView.as_view(), name='question-set-list'),
    path('question-sets/add/', views.QuestionSetCreateView.as_view(), name='question-set-create'),
    path('question-sets/<int:pk>/edit/', views.QuestionSetUpdateView.as_view(), name='question-set-update'),

    # Assignments
    path('assignments/', views.AssignmentListView.as_view(), name='assignment-list'),
    path('assignments/create/', views.AssignmentCreateView.as_view(), name='assignment-create'),
    path('assignments/<int:pk>/edit/', views.AssignmentUpdateView.as_view(), name='assignment-update'),
    path('assignments/<int:pk>/', views.AssignmentDetailView.as_view(), name='assignment-detail'),
    path('assignments/<int:pk>/reopen/', views.AssignmentReopenView.as_view(), name='assignment-reopen'),
    path('assignments/<int:pk>/extend-due-date/', views.AssignmentExtendDueDateView.as_view(), name='assignment-extend-due-date'),
    path('assignments/<int:pk>/cancel/', views.AssignmentCancelView.as_view(), name='assignment-cancel'),
    path('assignments/<int:pk>/print/', views.AssignmentPrintView.as_view(), name='assignment-print'),

    # Submitted data and audit history
    path('submitted-data/', views.SubmittedDataListView.as_view(), name='submitted-data-list'),
    path('submitted-data/export/excel/', views.SubmittedDataExcelView.as_view(), name='submitted-data-export-excel'),
    path('submitted-data/assignments/<int:pk>/', views.SubmittedAssignmentDetailView.as_view(), name='submitted-assignment-detail'),
    path('submitted-data/assignments/<int:pk>/download/', views.SubmittedAssignmentPDFView.as_view(), name='submitted-assignment-pdf'),
    path('responses/<int:pk>/history/', views.ResponseHistoryView.as_view(), name='response-history'),
    path('evidence/<int:pk>/download/', views.EvidenceDownloadView.as_view(), name='evidence-download'),

    # Vendor portal (requires an authenticated user linked to VendorContact.user)
    path('portal/', views.VendorPortalDashboardView.as_view(), name='portal-dashboard'),
    path('portal/assignments/<int:pk>/', views.VendorPortalAssignmentDetailView.as_view(), name='portal-assignment-detail'),
    path('portal/assignments/<int:assignment_pk>/questions/<int:question_pk>/save/', views.VendorPortalResponseUpdateView.as_view(), name='portal-response-save'),
    path('portal/assignments/<int:assignment_pk>/questions/<int:question_pk>/evidence/', views.VendorPortalEvidenceUploadView.as_view(), name='portal-evidence-upload'),
    path('portal/evidence/<int:pk>/download/', views.VendorPortalEvidenceDownloadView.as_view(), name='portal-evidence-download'),
    path('portal/assignments/<int:pk>/submit/', views.VendorPortalSubmitAssignmentView.as_view(), name='portal-assignment-submit'),
    path('portal/submissions/<int:pk>/complete/', views.VendorPortalSubmissionCompleteView.as_view(), name='portal-submission-complete'),
]
