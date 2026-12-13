import json
from datetime import timedelta
from django.test import TestCase, override_settings
from django.utils import timezone
from ..models import AgentStatus, EquipmentFile, FileEvent, Job


@override_settings(AGENT_CREDENTIALS={'eqA': 'key-a', 'eqB': 'key-b'}, DASHBOARD_PASSWORD='secret', SECRET_KEY='test-secret')
class DashboardTests(TestCase):
    def login(self):
        return self.client.post('/api/session/', data=json.dumps({'username': 'operator', 'password': 'secret'}), content_type='application/json')

    def test_session_requires_password_and_csrf_for_mutation(self):
        self.assertEqual(self.client.get('/api/files/').status_code, 401)
        bad = self.client.post('/api/session/', data=json.dumps({'username': 'operator', 'password': 'wrong'}), content_type='application/json')
        self.assertEqual(bad.status_code, 401)
        login = self.login()
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.cookies['sessionid']['httponly'])
        self.assertEqual(self.client.get('/api/files/').status_code, 200)
        self.assertEqual(self.client.delete('/api/session/').status_code, 401)
        old_cookie = login.cookies['sessionid'].value
        self.assertEqual(self.client.delete('/api/session/', HTTP_X_CSRF_TOKEN=login.json()['csrf']).status_code, 200)
        self.client.cookies['sessionid'] = old_cookie
        self.assertEqual(self.client.get('/api/files/').status_code, 401)

    def test_heartbeat_auth_status_and_completion_are_distinct(self):
        headers = {'HTTP_X_AGENT_KEY': 'key-a', 'HTTP_X_EQUIPMENT_ID': 'eqA'}
        payload = json.dumps({'activity': 'watching', 'initial_failures': 0})
        self.assertEqual(self.client.post('/api/agent/heartbeat/', data=payload, content_type='application/json').status_code, 401)
        self.assertEqual(self.client.post('/api/agent/heartbeat/', data=payload, content_type='application/json', **headers).status_code, 200)
        job = Job.objects.create(equipment_id='eqA', relative_path='a.csv', sequence=1, sha256='a'*64, state=Job.State.READY)
        self.login()
        state = self.client.get('/api/dashboard/equipment/').json()['equipment'][0]
        self.assertTrue(state['online'])
        self.assertEqual(state['activity'], 'watching')
        self.assertEqual(state['pending'], 1)
        self.assertIsNone(state['last_completed'])
        job.state = Job.State.COMPLETE
        job.save(update_fields=['state'])
        FileEvent.objects.create(job=job, kind='created')
        state = self.client.get('/api/dashboard/equipment/').json()['equipment'][0]
        self.assertIsNotNone(state['last_completed'])
        AgentStatus.objects.filter(pk='eqA').update(last_seen=timezone.now()-timedelta(seconds=46))
        self.assertFalse(self.client.get('/api/dashboard/equipment/').json()['equipment'][0]['online'])

    def test_invalid_heartbeat_does_not_write_state(self):
        response = self.client.post('/api/agent/heartbeat/', data=json.dumps({'activity': 'made-up'}), content_type='application/json', HTTP_X_AGENT_KEY='key-a', HTTP_X_EQUIPMENT_ID='eqA')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AgentStatus.objects.exists())

    def test_agent_local_counts_are_separate_from_server_counts(self):
        headers = {'HTTP_X_AGENT_KEY': 'key-a', 'HTTP_X_EQUIPMENT_ID': 'eqA'}
        payload = {'activity': 'watching', 'local_pending': 4, 'local_retrying': 2, 'local_failures': 1}
        response = self.client.post('/api/agent/heartbeat/', data=json.dumps(payload), content_type='application/json', **headers)
        self.assertEqual(response.status_code, 200)
        self.login()
        state = self.client.get('/api/dashboard/equipment/').json()['equipment'][0]
        self.assertEqual((state['local_pending'], state['local_retrying'], state['local_failures']), (4, 2, 1))
        self.assertEqual((state['pending'], state['retrying'], state['failed']), (0, 0, 0))
        invalid = self.client.post('/api/agent/heartbeat/', data=json.dumps({**payload, 'local_pending': -1}), content_type='application/json', **headers)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(AgentStatus.objects.get(pk='eqA').local_pending, 4)
