import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.db import close_old_connections
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)

from ..models import EquipmentFile, FileEvent, FileVersion, Job, RollbackEvent
from ..tasks import store_job


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class FileApiTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.override = override_settings(
            DATA_ROOT=Path(self.temp.name)
        )
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.incoming = Path(self.temp.name) / "incoming"
        self.incoming.mkdir()
        self.operator = {
            "HTTP_HOST": "localhost",
        }

    def capture(
        self, seq, data, *, equipment="eqA", path="data.csv", event_kind="auto"
    ):
        job = Job.objects.create(
            equipment_id=equipment,
            relative_path=path,
            sequence=seq,
            sha256=hashlib.sha256(data).hexdigest(),
            state=Job.State.READY,
            event_kind=event_kind,
        )
        (self.incoming / str(job.id)).write_bytes(data)
        store_job.run(str(job.id))
        job.refresh_from_db()
        return job

    def rollback(self, file_id, version_id, request_id=None, **headers):
        return self.client.post(
            f"/api/files/{file_id}/rollbacks/",
            data=json.dumps(
                {
                    "request_id": str(request_id or uuid.uuid4()),
                    "version_id": version_id,
                }
            ),
            content_type="application/json",
            **(headers or self.operator),
        )

    def test_recreate_then_rollback_then_new_content(self):
        first = self.capture(1, b"A")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        deleted = Job.objects.create(
            equipment_id="eqA",
            relative_path="data.csv",
            sequence=2,
            sha256="",
            kind="delete",
            state=Job.State.READY,
        )
        store_job.run(str(deleted.id))
        recreated = self.capture(3, b"A", event_kind="created")
        self.assertEqual(recreated.resolved_version_id, first.resolved_version_id)
        self.capture(4, b"B", event_kind="modified")
        self.assertEqual(
            self.rollback(item.id, first.resolved_version_id).status_code, 201
        )
        latest = self.capture(5, b"C", event_kind="modified")
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, latest.resolved_version_id)
        self.assertEqual(FileVersion.objects.count(), 3)
        self.assertEqual(
            RollbackEvent.objects.get().version_id, first.resolved_version_id
        )

    def test_rollback_retry_rejects_unseen_request_after_active_version_changes(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        request_id = uuid.uuid4()
        payload = {"request_id": str(request_id), "version_id": first.resolved_version_id,
                   "expected_active_version_id": second.resolved_version_id}
        third = self.capture(3, b"C")
        response = self.client.post(f"/api/files/{item.id}/rollbacks/", data=json.dumps(payload),
                                    content_type="application/json", **self.operator)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "active_version_changed")
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, third.resolved_version_id)
        self.assertFalse(RollbackEvent.objects.filter(pk=request_id).exists())

    def test_completed_rollback_retry_does_not_change_later_active_version(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        payload = {"request_id": str(uuid.uuid4()), "version_id": first.resolved_version_id,
                   "expected_active_version_id": second.resolved_version_id}
        def submit():
            return self.client.post(f"/api/files/{item.id}/rollbacks/", data=json.dumps(payload),
                                    content_type="application/json", **self.operator)
        self.assertEqual(submit().status_code, 201)
        third = self.capture(3, b"C")
        self.assertEqual(submit().status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, third.resolved_version_id)
        self.assertEqual(RollbackEvent.objects.count(), 1)

    def test_confirm_only_never_executes_unseen_request(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        payload = {"request_id": str(uuid.uuid4()), "version_id": first.resolved_version_id,
                   "confirm_only": True}
        def submit():
            return self.client.post(f"/api/files/{item.id}/rollbacks/", data=json.dumps(payload),
                                    content_type="application/json", **self.operator)
        self.assertEqual(submit().json()["code"], "rollback_rejected")
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, second.resolved_version_id)
        self.assertFalse(RollbackEvent.objects.exists())
        payload["confirm_only"] = False
        self.assertEqual(submit().status_code, 201)
        self.capture(3, b"C")
        payload["confirm_only"] = True
        self.assertEqual(submit().status_code, 200)
        item.refresh_from_db()
        self.assertNotEqual(item.active_version_id, first.resolved_version_id)

    def test_stale_rollback_rejected_when_active_version_returns_to_same_value(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        self.assertEqual(self.rollback(item.id, first.resolved_version_id).status_code, 201)
        before = self.client.get(f"/api/files/{item.id}/", **self.operator).json()["file"]
        self.assertEqual(self.rollback(item.id, second.resolved_version_id).status_code, 201)
        self.assertEqual(self.rollback(item.id, first.resolved_version_id).status_code, 201)
        body = {"request_id": str(uuid.uuid4()), "version_id": second.resolved_version_id,
                "expected_active_version_id": before["active_version_id"],
                "expected_state_token": before["state_token"]}
        response = self.client.post(f"/api/files/{item.id}/rollbacks/", data=json.dumps(body),
                                    content_type="application/json", **self.operator)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "active_version_changed")
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, first.resolved_version_id)
        self.assertEqual(RollbackEvent.objects.count(), 3)

    @override_settings(DASHBOARD_TRUSTED_ORIGINS={"http://localhost:5173"})
    def test_rollback_requires_json_and_same_browser_origin(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        body = json.dumps({"request_id": str(uuid.uuid4()), "version_id": first.resolved_version_id})
        url = f"/api/files/{item.id}/rollbacks/"
        for content_type, headers, status in (
            ("text/plain", {"HTTP_ORIGIN": "http://evil.example"}, 415),
            ("application/json", {"HTTP_ORIGIN": "http://evil.example"}, 403),
            ("application/json", {"HTTP_ORIGIN": "null"}, 403),
            ("application/json", {"HTTP_SEC_FETCH_SITE": "cross-site"}, 403),
            ("application/json", {"HTTP_SEC_FETCH_SITE": "same-site"}, 403),
        ):
            with self.subTest(content_type=content_type, headers=headers):
                response = self.client.post(url, data=body, content_type=content_type,
                                            HTTP_HOST="localhost", **headers)
                self.assertEqual(response.status_code, status)
                item.refresh_from_db()
                self.assertEqual(item.active_version_id, second.resolved_version_id)
                self.assertFalse(RollbackEvent.objects.exists())
        response = self.client.post(url, data=body, content_type="application/json",
                                    HTTP_HOST="localhost", HTTP_ORIGIN="http://localhost:5173",
                                    HTTP_SEC_FETCH_SITE="same-origin")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(RollbackEvent.objects.count(), 1)

    def test_short_lived_file_records_creation_and_deletion_without_version(self):
        for sequence, kind in ((1, "create_missing"), (2, "delete")):
            job_id = str(uuid.uuid4())
            body = {
                "id": job_id,
                "equipment": "eqA",
                "path": "brief.tmp",
                "sequence": sequence,
                "kind": kind,
            }
            with patch.object(store_job, "delay"):
                response = self.client.post(
                    "/api/file-events/",
                    data=json.dumps(body),
                    content_type="application/json",
                    HTTP_HOST="localhost",
                    HTTP_X_AGENT_KEY="test-agent-eqA",
                    HTTP_X_EQUIPMENT_ID="eqA",
                )
            self.assertEqual(response.status_code, 202)
            store_job.run(job_id)
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="brief.tmp")
        detail = self.client.get(f"/api/files/{item.id}/", **self.operator).json()
        self.assertEqual(
            [event["kind"] for event in detail["events"]], ["created", "deleted"]
        )
        self.assertEqual(detail["versions"], [])
        self.assertIsNone(detail["file"]["active_version_id"])

    def test_source_state_distinguishes_pending_delete_and_rollback(self):
        item = EquipmentFile.objects.create(equipment_id="eqA", relative_path="data.csv")
        Job.objects.create(equipment_id="eqA", relative_path="data.csv", sequence=1, sha256="a" * 64, state=Job.State.READY)
        pending = self.client.get("/api/files/?equipment=eqA", **self.operator).json()["files"][0]
        self.assertIsNone(pending["active_version_id"])
        self.assertEqual(pending["source_state"], "unknown")
        Job.objects.filter(equipment_id="eqA", relative_path="data.csv").delete()
        first = self.capture(1, b"A")
        self.assertEqual(self.client.get(f"/api/files/{item.id}/", **self.operator).json()["file"]["source_state"], "present")
        deletion = Job.objects.create(equipment_id="eqA", relative_path="data.csv", sequence=2, sha256="", kind="delete", state=Job.State.READY)
        store_job.run(str(deletion.id))
        self.assertEqual(self.client.get(f"/api/files/{item.id}/", **self.operator).json()["file"]["source_state"], "deleted")
        self.assertEqual(self.rollback(item.id, first.resolved_version_id).status_code, 201)
        rolled_back = self.client.get(f"/api/files/{item.id}/", **self.operator).json()["file"]
        self.assertEqual(rolled_back["active_version_id"], first.resolved_version_id)
        self.assertEqual(rolled_back["source_state"], "deleted")
        self.capture(3, b"B", event_kind="created")
        self.assertEqual(self.client.get(f"/api/files/{item.id}/", **self.operator).json()["file"]["source_state"], "present")

    def test_delete_rollback_same_content_recreation_and_new_update(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        deleted = Job.objects.create(
            equipment_id="eqA",
            relative_path="data.csv",
            sequence=3,
            sha256="",
            kind="delete",
            state=Job.State.READY,
        )
        store_job.run(str(deleted.id))
        item.refresh_from_db()
        self.assertIsNone(item.active_version_id)
        detail = self.client.get(f"/api/files/{item.id}/", **self.operator).json()
        self.assertEqual(
            [event["kind"] for event in detail["events"]],
            ["created", "modified", "deleted"],
        )
        self.assertEqual(len(detail["versions"]), 2)
        request_id = uuid.uuid4()
        self.assertEqual(
            self.rollback(item.id, first.resolved_version_id, request_id).status_code,
            201,
        )
        recreated = self.capture(4, b"A", event_kind="created")
        self.assertEqual(recreated.resolved_version_id, first.resolved_version_id)
        self.assertEqual(FileEvent.objects.get(job=recreated).kind, "created")
        changed = self.capture(5, b"C", event_kind="modified")
        self.assertEqual(FileVersion.objects.count(), 3)
        self.assertEqual(
            self.rollback(item.id, first.resolved_version_id, request_id).status_code,
            200,
        )
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, changed.resolved_version_id)
        self.assertEqual(RollbackEvent.objects.count(), 1)
        detail = self.client.get(f"/api/files/{item.id}/", **self.operator).json()
        self.assertEqual(
            [event["kind"] for event in detail["events"]],
            ["created", "modified", "deleted", "rollback", "created", "modified"],
        )
        self.assertEqual(detail["events"][3]["version_id"], first.resolved_version_id)
        response = self.client.get(
            f"/api/files/{item.id}/versions/{second.resolved_version_id}/content/",
            **self.operator,
        )
        self.assertEqual(b"".join(response.streaming_content), b"B")
        self.assertEqual(
            len(
                self.client.get("/api/files/?equipment=eqA", **self.operator).json()[
                    "files"
                ]
            ),
            1,
        )

    def test_wrong_version_missing_file_and_replayed_id(self):
        first = self.capture(1, b"A")
        other = self.capture(1, b"Z", equipment="eqB")
        item = EquipmentFile.objects.get(equipment_id="eqA")
        self.assertEqual(
            self.rollback(item.id, other.resolved_version_id).status_code, 404
        )
        key = uuid.uuid4()
        self.assertEqual(
            self.rollback(item.id, first.resolved_version_id, key).status_code, 201
        )
        self.assertEqual(
            self.rollback(item.id, other.resolved_version_id, key).status_code, 409
        )
        Path(first.resolved_version.stored_path).write_bytes(b"corrupt")
        damaged = self.rollback(item.id, first.resolved_version_id)
        self.assertEqual(damaged.status_code, 409)
        self.assertEqual(damaged.json()["code"], "rollback_rejected")
        Path(first.resolved_version.stored_path).unlink()
        self.assertEqual(
            self.rollback(item.id, first.resolved_version_id).status_code, 409
        )
        self.assertEqual(RollbackEvent.objects.count(), 1)
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, first.resolved_version_id)

    def test_invalid_rollback_request_types_return_400_without_changes(self):
        first = self.capture(1, b"A")
        second = self.capture(2, b"B")
        item = EquipmentFile.objects.get(equipment_id="eqA", relative_path="data.csv")
        for invalid_id in (123, None, True, [], {}, "not-a-uuid"):
            with self.subTest(request_id=invalid_id):
                response = self.client.post(
                    f"/api/files/{item.id}/rollbacks/",
                    data=json.dumps(
                        {
                            "request_id": invalid_id,
                            "version_id": first.resolved_version_id,
                        }
                    ),
                    content_type="application/json",
                    **self.operator,
                )
                self.assertEqual(response.status_code, 400)
        for invalid_version in (True, 1.5, "1", None, [], {}, 2**63):
            with self.subTest(version_id=invalid_version):
                response = self.client.post(
                    f"/api/files/{item.id}/rollbacks/",
                    data=json.dumps(
                        {"request_id": str(uuid.uuid4()), "version_id": invalid_version}
                    ),
                    content_type="application/json",
                    **self.operator,
                )
                self.assertEqual(response.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.active_version_id, second.resolved_version_id)
        self.assertEqual(RollbackEvent.objects.count(), 0)
        self.assertEqual(FileVersion.objects.count(), 2)


@override_settings(AGENT_CREDENTIALS={"eqA": "test-agent-eqA"})
class RollbackConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_deletion_and_rollback_are_serialized(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory)
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=1,
                sha256=hashlib.sha256(b"A").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(old.id)).write_bytes(b"A")
            store_job.run(str(old.id))
            old.refresh_from_db()
            item = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="data.csv"
            )
            deletion = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=2,
                sha256="",
                kind="delete",
                state=Job.State.READY,
            )
            barrier = Barrier(2)

            def remove():
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    store_job.run(str(deletion.id))
                finally:
                    close_old_connections()

            def restore():
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    return (
                        Client()
                        .post(
                            f"/api/files/{item.id}/rollbacks/",
                            data=json.dumps(
                                {
                                    "request_id": str(uuid.uuid4()),
                                    "version_id": old.resolved_version_id,
                                }
                            ),
                            content_type="application/json",
                            HTTP_HOST="localhost",
                        )
                        .status_code
                    )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=2) as pool:
                remove_future = pool.submit(remove)
                restore_future = pool.submit(restore)
                remove_future.result(timeout=20)
                self.assertEqual(restore_future.result(timeout=20), 201)
            item.refresh_from_db()
            delete_event = FileEvent.objects.get(job=deletion, kind="deleted")
            rollback_event = RollbackEvent.objects.get()
            expected = (
                None
                if delete_event.created_at > rollback_event.created_at
                else old.resolved_version_id
            )
            self.assertEqual(item.active_version_id, expected)
            self.assertEqual(item.last_sequence, 2)
            self.assertEqual(
                FileEvent.objects.filter(job=deletion, kind="deleted").count(), 1
            )
            self.assertEqual(RollbackEvent.objects.count(), 1)
            self.assertEqual(FileVersion.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_duplicate_rollback_requests_record_one_event(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory)
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            job = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=1,
                sha256=hashlib.sha256(b"A").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(job.id)).write_bytes(b"A")
            store_job.run(str(job.id))
            job.refresh_from_db()
            item = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="data.csv"
            )
            request_id = str(uuid.uuid4())
            barrier = Barrier(2)

            def restore():
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    return (
                        Client()
                        .post(
                            f"/api/files/{item.id}/rollbacks/",
                            data=json.dumps(
                                {
                                    "request_id": request_id,
                                    "version_id": job.resolved_version_id,
                                }
                            ),
                            content_type="application/json",
                            HTTP_HOST="localhost",
                        )
                        .status_code
                    )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(restore) for _ in range(2)]
                results = [future.result(timeout=20) for future in futures]
            self.assertEqual(sorted(results), [200, 201])
            self.assertEqual(RollbackEvent.objects.count(), 1)
            self.assertEqual(FileVersion.objects.count(), 1)

    @skipUnlessDBFeature("has_select_for_update")
    def test_new_collection_and_rollback_are_serialized(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(
                DATA_ROOT=Path(directory)
            ),
        ):
            incoming = Path(directory) / "incoming"
            incoming.mkdir()
            old = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=1,
                sha256=hashlib.sha256(b"A").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(old.id)).write_bytes(b"A")
            store_job.run(str(old.id))
            old.refresh_from_db()
            item = EquipmentFile.objects.get(
                equipment_id="eqA", relative_path="data.csv"
            )
            new = Job.objects.create(
                equipment_id="eqA",
                relative_path="data.csv",
                sequence=2,
                sha256=hashlib.sha256(b"B").hexdigest(),
                state=Job.State.READY,
            )
            (incoming / str(new.id)).write_bytes(b"B")
            barrier = Barrier(2)

            def collect():
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    store_job.run(str(new.id))
                finally:
                    close_old_connections()

            def restore():
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    response = Client().post(
                        f"/api/files/{item.id}/rollbacks/",
                        data=json.dumps(
                            {
                                "request_id": str(uuid.uuid4()),
                                "version_id": old.resolved_version_id,
                            }
                        ),
                        content_type="application/json",
                        HTTP_HOST="localhost",
                    )
                    return response.status_code
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=2) as pool:
                collect_future = pool.submit(collect)
                restore_future = pool.submit(restore)
                collect_future.result(timeout=20)
                self.assertEqual(restore_future.result(timeout=20), 201)
            item.refresh_from_db()
            new.refresh_from_db()
            self.assertEqual(new.state, Job.State.COMPLETE)
            capture_event = FileEvent.objects.get(job=new)
            rollback_event = RollbackEvent.objects.get()
            expected = (
                new.resolved_version_id
                if capture_event.created_at > rollback_event.created_at
                else old.resolved_version_id
            )
            self.assertEqual(item.active_version_id, expected)
            self.assertEqual(item.last_sequence, 2)
            self.assertEqual(RollbackEvent.objects.count(), 1)
            self.assertEqual(FileVersion.objects.count(), 2)
