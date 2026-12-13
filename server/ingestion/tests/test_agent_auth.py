import hashlib
import json
import uuid
from unittest.mock import patch

from django.test import TestCase, override_settings

from ..models import AgentIncident, EquipmentFile, Job
from ..tasks import store_job


@override_settings(AGENT_CREDENTIALS={"eqA": "key-a", "eqB": "key-b"})
class AgentAuthenticationTests(TestCase):
    def setUp(self):
        self.a = {"HTTP_X_AGENT_KEY": "key-a", "HTTP_X_EQUIPMENT_ID": "eqA"}
        self.job = Job.objects.create(equipment_id="eqB", relative_path="existing.csv", sequence=2, sha256=hashlib.sha256(b"data").hexdigest(), state=Job.State.READY)
        EquipmentFile.objects.create(equipment_id="eqB", relative_path="existing.csv")

    def test_key_binding_rotation_and_revocation(self):
        url = "/api/equipment/eqA/recovery/"
        self.assertEqual(self.client.get(url, **self.a).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, HTTP_X_AGENT_KEY="key-b", HTTP_X_EQUIPMENT_ID="eqA").status_code, 401)
        self.assertEqual(self.client.get("/api/equipment/eqB/recovery/", **self.a).status_code, 403)
        with override_settings(AGENT_CREDENTIALS={"eqA": "rotated"}):
            self.assertEqual(self.client.get(url, **self.a).status_code, 401)
            self.assertEqual(self.client.get(url, HTTP_X_AGENT_KEY="rotated", HTTP_X_EQUIPMENT_ID="eqA").status_code, 200)
        with override_settings(AGENT_CREDENTIALS={}):
            self.assertEqual(self.client.get(url, **self.a).status_code, 401)

    def test_other_equipment_is_rejected_without_changes(self):
        before = (Job.objects.count(), EquipmentFile.objects.count(), AgentIncident.objects.count())
        self.assertEqual(self.client.get(f"/api/jobs/{self.job.id}/", **self.a).status_code, 404)
        self.assertEqual(self.client.post(f"/api/jobs/{self.job.id}/skip-missing/", {"sequence": 1}, **self.a).status_code, 400)
        for endpoint, body in (
            ("/api/file-events/", {"id": str(uuid.uuid4()), "equipment": "eqB", "path": "new.csv", "sequence": 1, "kind": "delete"}),
            ("/api/incidents/", {"id": str(uuid.uuid4()), "equipment": "eqB", "path": "new.csv", "kind": "capture_failure", "detail": "failed"}),
        ):
            self.assertEqual(self.client.post(endpoint, data=json.dumps(body), content_type="application/json", **self.a).status_code, 403)
        with patch.object(store_job, "delay") as enqueue:
            response = self.client.post("/api/file-events/", data=json.dumps({"id": str(self.job.id), "equipment": "eqA", "path": "new.csv", "sequence": 1, "kind": "delete"}), content_type="application/json", **self.a)
            self.assertEqual(response.status_code, 409)
            enqueue.assert_not_called()
        headers = {**self.a, "HTTP_X_JOB_ID": str(self.job.id), "HTTP_X_RELATIVE_PATH": "new.csv", "HTTP_X_SEQUENCE": "1", "HTTP_X_SHA256": hashlib.sha256(b"data").hexdigest()}
        self.assertEqual(self.client.post("/api/jobs/", **headers).status_code, 409)
        self.assertEqual((Job.objects.count(), EquipmentFile.objects.count(), AgentIncident.objects.count()), before)
