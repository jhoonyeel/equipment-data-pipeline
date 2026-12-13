import hashlib
import json
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings

from ..models import AgentIncident, EquipmentFile, FileEvent, FileVersion, Job
from ..tasks import recover_pending_jobs, store_job


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class DeletionAndIncidentTests(TestCase):
    def post_json(self, path, body):
        return self.client.post(
            path,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_HOST="localhost",
            HTTP_X_AGENT_KEY="test-agent-eqA",
            HTTP_X_EQUIPMENT_ID="eqA",
        )

    def test_invalid_event_identifiers_do_not_create_work(self):
        body = {
            "id": str(uuid.uuid4()),
            "equipment": "eqA",
            "path": "x.csv",
            "sequence": 1,
            "kind": "delete",
        }
        for endpoint in ("/api/deletions/", "/api/file-events/"):
            for invalid in (123, None, True, [], {}, "bad-uuid"):
                with (
                    self.subTest(endpoint=endpoint, invalid_id=invalid),
                    patch.object(store_job, "delay") as enqueue,
                ):
                    response = self.post_json(endpoint, {**body, "id": invalid})
                    self.assertEqual(response.status_code, 400)
                    enqueue.assert_not_called()
            for invalid_sequence in (True, 1.5, "1", None, 2**63):
                with self.subTest(endpoint=endpoint, sequence=invalid_sequence):
                    response = self.post_json(
                        endpoint, {**body, "sequence": invalid_sequence}
                    )
                    self.assertEqual(response.status_code, 400)
            self.assertEqual(self.post_json(endpoint, []).status_code, 400)
        self.assertFalse(Job.objects.exists())
        self.assertFalse(EquipmentFile.objects.exists())
        self.assertFalse(FileEvent.objects.exists())

    def test_invalid_incident_identifiers_do_not_create_records(self):
        body = {
            "id": str(uuid.uuid4()),
            "equipment": "eqA",
            "path": "x.csv",
            "kind": "snapshot_removed",
            "detail": "removed",
            "job_id": str(uuid.uuid4()),
        }
        for field in ("id", "job_id"):
            for invalid in (123, True, [], {}, "bad-uuid"):
                with self.subTest(field=field, value=invalid):
                    response = self.post_json(
                        "/api/incidents/", {**body, field: invalid}
                    )
                    self.assertEqual(response.status_code, 400)
        self.assertEqual(self.post_json("/api/incidents/", []).status_code, 400)
        self.assertFalse(AgentIncident.objects.exists())
        self.assertFalse(Job.objects.exists())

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

    def test_referenced_server_version_prevents_confirming_loss(self):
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
            FileVersion.objects.create(
                job=job, stored_path=str(attempt), sha256=job.sha256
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
            self.assertFalse(AgentIncident.objects.get(pk=incident_id).confirmed_loss)

    def test_recovery_exposes_maximum_allocated_sequence_including_pending(self):
        EquipmentFile.objects.create(
            equipment_id="eqA", relative_path="x.csv", last_sequence=2
        )
        Job.objects.create(
            equipment_id="eqA",
            relative_path="x.csv",
            sequence=5,
            sha256="a" * 64,
            state=Job.State.RECEIVING,
        )
        response = self.client.get(
            "/api/equipment/eqA/recovery/",
            HTTP_HOST="localhost",
            HTTP_X_AGENT_KEY="test-agent-eqA",
            HTTP_X_EQUIPMENT_ID="eqA",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["files"], {"x.csv": 5})

    def test_local_state_loss_marks_unrecoverable_failed_job_as_lost(self):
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
            body = {
                "id": str(uuid.uuid4()),
                "equipment": "eqA",
                "path": ".",
                "kind": "local_state_lost",
                "detail": "lost state",
                "job_id": None,
            }
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 201)
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.LOST)

    def test_stale_receive_after_agent_state_loss_is_recorded_as_lost(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(DATA_ROOT=Path(directory), RECEIVE_TIMEOUT_SECONDS=-1),
        ):
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="x.csv",
                sequence=1,
                sha256="a" * 64,
                state=Job.State.RECEIVING,
            )
            body = {
                "id": str(uuid.uuid4()),
                "equipment": "eqA",
                "path": ".",
                "kind": "local_state_lost",
                "detail": "lost state",
                "job_id": None,
            }
            self.assertEqual(self.post_json("/api/incidents/", body).status_code, 201)
            with patch.object(store_job, "delay"):
                recover_pending_jobs.run()
            job.refresh_from_db()
            self.assertEqual(job.state, Job.State.LOST)
