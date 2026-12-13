import hashlib
import json
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings

from ..models import AgentIncident, EquipmentFile, FileEvent, FileVersion, Job
from ..tasks import store_job


class DeletionAndIncidentTests(TestCase):
    def post_json(self, path, body):
        return self.client.post(
            path,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_HOST="localhost",
            HTTP_X_AGENT_KEY=settings.AGENT_API_KEY,
        )

    def test_deletion_waits_for_previous_content_and_preserves_version(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            content = Job.objects.create(
                equipment_id="eqA",
                relative_path="x.csv",
                sequence=1,
                sha256="a" * 64,
                state=Job.State.READY,
            )
            file_state = EquipmentFile.objects.create(
                equipment_id="eqA", relative_path="x.csv"
            )
            deletion_id = uuid.uuid4()
            body = {
                "id": str(deletion_id),
                "equipment": "eqA",
                "path": "x.csv",
                "sequence": 2,
            }
            with patch.object(store_job, "delay"):
                self.assertEqual(
                    self.post_json("/api/deletions/", body).status_code, 202
                )
                self.assertEqual(
                    self.post_json("/api/deletions/", body).status_code, 202
                )
            store_job.run(str(deletion_id))
            deletion = Job.objects.get(pk=deletion_id)
            self.assertEqual(deletion.state, Job.State.READY)
            version = FileVersion.objects.create(
                job=content, stored_path="/old", sha256="a" * 64
            )
            file_state.active_version = version
            file_state.last_sequence = 1
            file_state.save()
            store_job.run(str(deletion_id))
            file_state.refresh_from_db()
            deletion.refresh_from_db()
            self.assertEqual(deletion.state, Job.State.COMPLETE)
            self.assertIsNone(file_state.active_version_id)
            self.assertEqual(file_state.last_sequence, 2)
            self.assertTrue(FileVersion.objects.filter(pk=version.pk).exists())
            self.assertEqual(FileEvent.objects.get(job=deletion).kind, "deleted")

    def test_snapshot_removed_is_confirmed_lost_when_neither_side_has_copy(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="x.csv",
                sequence=1,
                sha256="a" * 64,
                state=Job.State.FAILED,
            )
            incident_id = str(uuid.uuid4())
            body = {
                "id": incident_id,
                "equipment": "eqA",
                "path": "x.csv",
                "kind": "snapshot_removed",
                "detail": "removed",
                "job_id": str(job.id),
            }
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 201)
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 200)
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.LOST)
            self.assertTrue(AgentIncident.objects.get(pk=incident_id).confirmed_loss)
            self.assertEqual(AgentIncident.objects.count(), 1)

    def test_snapshot_removal_does_not_declare_loss_while_server_has_copy(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="x.csv",
                sequence=1,
                sha256="a" * 64,
                state=Job.State.FAILED,
            )
            incoming = Path(directory) / "incoming" / str(job.id)
            incoming.parent.mkdir()
            incoming.write_bytes(b"server copy")
            incident_id = str(uuid.uuid4())
            body = {
                "id": incident_id,
                "equipment": "eqA",
                "path": "x.csv",
                "kind": "snapshot_removed",
                "detail": "removed",
                "job_id": str(job.id),
            }
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 201)
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.FAILED)
            self.assertFalse(AgentIncident.objects.get(pk=incident_id).confirmed_loss)

    def test_complete_server_attempt_prevents_confirming_loss(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory)),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="x.csv",
                sequence=1,
                sha256=hashlib.sha256(b"copy").hexdigest(),
                state=Job.State.FAILED,
            )
            attempt = (
                Path(directory)
                / "versions"
                / "attempts"
                / str(job.id)
                / str(uuid.uuid4())
            )
            attempt.parent.mkdir(parents=True)
            attempt.write_bytes(b"copy")
            incident_id = str(uuid.uuid4())
            body = {
                "id": incident_id,
                "equipment": "eqA",
                "path": "x.csv",
                "kind": "snapshot_removed",
                "detail": "removed",
                "job_id": str(job.id),
            }
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 201)
            self.assertFalse(AgentIncident.objects.get(pk=incident_id).confirmed_loss)
