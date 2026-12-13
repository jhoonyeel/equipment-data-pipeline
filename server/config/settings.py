import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "local-development-only")
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "server"]
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.sessions", "ingestion"]
MIDDLEWARE = ["django.contrib.sessions.middleware.SessionMiddleware"]
ROOT_URLCONF = "config.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "equipment"),
        "USER": os.environ.get("POSTGRES_USER", "equipment"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "equipment"),
        "HOST": os.environ.get("POSTGRES_HOST", "db"),
        "PORT": "5432",
    }
}
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://redis:6379/0")
STORAGE_RETRY_DELAY_SECONDS = int(os.environ.get("STORAGE_RETRY_DELAY_SECONDS", "30"))
JOB_RECOVERY_INTERVAL_SECONDS = int(
    os.environ.get("JOB_RECOVERY_INTERVAL_SECONDS", "30")
)
JOB_STALE_SECONDS = int(os.environ.get("JOB_STALE_SECONDS", "300"))
RECEIVE_TIMEOUT_SECONDS = int(os.environ.get("RECEIVE_TIMEOUT_SECONDS", "900"))
JOB_PROGRESS_INTERVAL_SECONDS = int(
    os.environ.get("JOB_PROGRESS_INTERVAL_SECONDS", "5")
)
JOB_RETRY_LIMIT_WITH_SUCCESSOR = int(
    os.environ.get("JOB_RETRY_LIMIT_WITH_SUCCESSOR", "2")
)
TEMP_CLEANUP_INTERVAL_SECONDS = int(
    os.environ.get("TEMP_CLEANUP_INTERVAL_SECONDS", "3600")
)
TEMP_CLEANUP_MIN_AGE_SECONDS = int(
    os.environ.get("TEMP_CLEANUP_MIN_AGE_SECONDS", "3600")
)
ATTEMPT_CLEANUP_INTERVAL_SECONDS = int(
    os.environ.get("ATTEMPT_CLEANUP_INTERVAL_SECONDS", "3600")
)
ATTEMPT_CLEANUP_MIN_AGE_SECONDS = int(
    os.environ.get("ATTEMPT_CLEANUP_MIN_AGE_SECONDS", "3600")
)
CELERY_BEAT_SCHEDULE = {
    "recover-pending-jobs": {
        "task": "ingestion.tasks.recover_pending_jobs",
        "schedule": JOB_RECOVERY_INTERVAL_SECONDS,
    },
    "cleanup-completed-incoming-files": {
        "task": "ingestion.tasks.cleanup_completed_incoming_files",
        "schedule": TEMP_CLEANUP_INTERVAL_SECONDS,
    },
    "cleanup-abandoned-attempt-files": {
        "task": "ingestion.tasks.cleanup_abandoned_attempt_files",
        "schedule": ATTEMPT_CLEANUP_INTERVAL_SECONDS,
    },
    "cleanup-abandoned-receive-files": {
        "task": "ingestion.tasks.cleanup_abandoned_receive_files",
        "schedule": ATTEMPT_CLEANUP_INTERVAL_SECONDS,
    },
}
# 장비별 키를 JSON 객체로 지정한다. 설정이 없으면 Agent 요청을 모두 거부한다.
import json

_agent_credentials = os.environ.get("AGENT_CREDENTIALS")
_demo_key = os.environ.get("AGENT_DEMO_KEY")
AGENT_CREDENTIALS = json.loads(_agent_credentials) if _agent_credentials else (
    {"eqA": _demo_key} if _demo_key else {}
)
if (not isinstance(AGENT_CREDENTIALS, dict)
        or any(not isinstance(k, str) or not isinstance(v, str) or not v
               for k, v in AGENT_CREDENTIALS.items())
        or len(set(AGENT_CREDENTIALS.values())) != len(AGENT_CREDENTIALS)):
    raise ValueError("AGENT_CREDENTIALS에는 장비별로 서로 다른 키가 필요합니다.")
OPERATOR_API_KEY = os.environ.get("OPERATOR_API_KEY", "local-operator-key")
DATA_ROOT = Path(os.environ.get("DATA_ROOT", "/data"))

DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "local-dashboard-password")
SESSION_COOKIE_SECURE = os.environ.get("DASHBOARD_COOKIE_SECURE", "false").lower() == "true"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_AGE = 28800
