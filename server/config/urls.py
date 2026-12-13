from django.urls import path
from ingestion import views

urlpatterns = [
    path("api/jobs/", views.submit),
    path("api/jobs/<uuid:job_id>/", views.status),
    path("api/jobs/<uuid:job_id>/skip-missing/", views.skip_missing),
]
