import json
from django.test import TestCase, override_settings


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

