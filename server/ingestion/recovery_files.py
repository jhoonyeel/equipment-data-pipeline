"""수집 데이터의 서버 사본이 남아 있는지 확인한다."""

import hashlib
import stat
from pathlib import Path

from django.conf import settings

from .models import FileVersion


def _is_regular_file(path):
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return False


def has_server_copy(job_id, job=None):
    incoming = settings.DATA_ROOT / "incoming" / str(job_id)
    attempts = settings.DATA_ROOT / "versions" / "attempts" / str(job_id)
    try:
        if _is_regular_file(incoming):
            return True
        try:
            entries = list(attempts.iterdir())
        except FileNotFoundError:
            entries = []
        if entries:
            for path in entries:
                if not _is_regular_file(path):
                    continue
                if job is None:
                    return True
                digest = hashlib.sha256()
                with path.open("rb") as reader:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() == job.sha256:
                    return True
        if job:
            for path in FileVersion.objects.filter(
                job__equipment_id=job.equipment_id,
                job__relative_path=job.relative_path,
                sha256=job.sha256,
            ).values_list("stored_path", flat=True):
                if _is_regular_file(Path(path)):
                    return True
    except OSError:
        # 확인 자체가 실패하면 손실을 확정하지 않는다.
        return True
    return False
