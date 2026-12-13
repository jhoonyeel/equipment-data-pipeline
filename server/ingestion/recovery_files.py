"""수집 데이터의 서버 사본이 남아 있는지 확인한다."""

import hashlib
import logging
import stat
from pathlib import Path

from django.conf import settings

from .models import FileVersion

logger = logging.getLogger(__name__)


def find_verified_version(job, *, skip_unreadable=False):
    """같은 장비·경로의 버전 중 실제 내용 해시가 일치하는 사본을 찾는다."""
    versions = FileVersion.objects.filter(
        job__equipment_id=job.equipment_id,
        job__relative_path=job.relative_path,
        sha256=job.sha256,
    ).order_by("id")
    for version in versions:
        try:
            digest = hashlib.sha256()
            with Path(version.stored_path).open("rb") as reader:
                for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() == job.sha256:
                return version
        except FileNotFoundError:
            continue
        except OSError:
            if not skip_unreadable:
                raise
            logger.warning(
                "기존 버전을 읽지 못해 재사용하지 않습니다: %s",
                version.id,
                exc_info=True,
            )
    return None


def _is_regular_file(path):
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return False


def has_server_copy(job_id, job=None):
    incoming = settings.DATA_ROOT / "incoming" / str(job_id)
    try:
        if _is_regular_file(incoming):
            return True
        if job:
            return find_verified_version(job) is not None
    except OSError:
        # 확인 자체가 실패하면 손실을 확정하지 않는다.
        return True
    return False
