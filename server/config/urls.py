from django.urls import path
from ingestion import views

urlpatterns = [
    path("api/session/", views.dashboard_session),
    path("api/agent/heartbeat/", views.agent_heartbeat),
    path("api/dashboard/equipment/", views.dashboard_equipment),
    path("api/jobs/", views.submit),
    path("api/jobs/<uuid:job_id>/", views.status),
    path("api/jobs/<uuid:job_id>/skip-missing/", views.skip_missing),
    path("api/deletions/", views.submit_deletion),
    path("api/file-events/", views.submit_deletion),
    path("api/incidents/", views.submit_incident),
    path("api/equipment/<str:equipment>/recovery/", views.equipment_recovery),
    path("api/files/", views.files),
    path("api/files/<int:file_id>/", views.file_detail),
    path(
        "api/files/<int:file_id>/versions/<int:version_id>/content/",
        views.version_content,
    ),
    path("api/files/<int:file_id>/rollbacks/", views.rollback),
]
