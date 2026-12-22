"""HTTP interoperability and permissions for sender-bound agent tokens."""
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

SCRIPT = Path(__file__).resolve().parents[1] / 'agent_bus_mcp.py'


class TestAgentTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        self.url = f'http://127.0.0.1:{port}'
        self.env = {**os.environ, 'AGENT_BUS_BASE_DIR': self.tmp.name,
                    'AGENT_BUS_URL': '', 'AGENT_BUS_PROJECT': 'demo',
                    'AGENT_BUS_TOKEN': '', 'AGENT_NAME': 'unknown', 'AGENT_ALIASES': ''}
        self.log = tempfile.TemporaryFile()
        self.addCleanup(self.log.close)
        self.server = subprocess.Popen([sys.executable, str(SCRIPT), '--serve', '--port', str(port),
                                        '--token', 'admin-test'], env=self.env,
                                       stdout=self.log, stderr=self.log)
        self.addCleanup(self.stop_server)
        for _ in range(100):
            try:
                self.request('/api/auth/verify')
                break
            except (OSError, urllib.error.URLError):
                time.sleep(.02)
        else:
            self.fail('Server did not start')

    def stop_server(self):
        self.server.terminate()
        self.server.wait(timeout=5)

    def request(self, path, body=None, token='admin-test', method=None, cookie=None):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        if cookie:
            headers['Cookie'] = cookie
            headers['X-Agent-Bus-Hub'] = '1'
        req = urllib.request.Request(self.url + path, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ('POST' if body is not None else 'GET'))
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    def mint(self, agent='codex'):
        return self.request('/api/agent-tokens', {'agent': agent, 'name': 'Mac'})

    def denied(self, path, body=None, token='', method=None, status=403):
        with self.assertRaises(urllib.error.HTTPError) as failure:
            self.request(path, body, token, method)
        self.assertEqual(failure.exception.code, status)

    def test_lifecycle_and_hash_only_storage(self):
        minted = self.mint()
        raw = minted['agentToken']
        stored = Path(self.tmp.name, 'agent-tokens.json')
        self.assertNotIn(raw, stored.read_text())
        self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
        listing = self.request('/api/agent-tokens')
        self.assertEqual(listing['tokens'], [minted['token']])
        self.assertNotIn('key_hash', str(listing))
        self.assertEqual(self.request('/api/auth/verify', token=raw)['role'], 'agent')
        self.request('/api/agent-tokens?id=' + minted['token']['id'], method='DELETE')
        self.denied('/api/auth/verify', token=raw, status=401)
        self.assertTrue(self.request('/api/auth/verify')['ok'])
        for agent in ['deepak', 'admin', 'all', 'unknown', '../bad', '']:
            self.denied('/api/agent-tokens', {'agent': agent}, 'admin-test', status=400)

    def test_bound_identity_and_administrative_permissions(self):
        raw = self.mint()['agentToken']
        message = {'body': 'Hello', 'subject': 'Test', 'thread_id': 't', 'to': 'all'}
        self.assertEqual(self.request('/api/projects/demo/messages', message, raw)['from'], 'codex')
        rpc = '/api/projects/demo/tool/'
        self.assertEqual(self.request(rpc + 'post_message', {'agent': 'codex', 'args': message}, raw)['from'], 'codex')
        for field in ['agent', 'sender', 'from']:
            self.denied('/api/projects/demo/messages', {**message, field: 'neon'}, raw)
            self.denied(rpc + 'post_message', {'args': {**message, field: 'neon'}}, raw)
        self.denied(rpc + 'check_inbox', {'agent': 'codex', 'aliases': ['neon'], 'args': {}}, raw)
        self.denied(rpc + 'release_lock', {'args': {'resource': 'x', 'force': True}}, raw)
        self.denied('/api/projects/demo/unlock', {'force': True}, raw)
        self.denied('/api/overview?agent=neon', token=raw)
        self.denied('/api/overview?viewer=neon', token=raw)
        self.assertIn('demo', self.request('/api/projects', token=raw)['projects'])
        for path, body, method in [('/api/agent-tokens', None, 'GET'),
                                    ('/api/agent-tokens', {'agent': 'neon'}, 'POST'),
                                    ('/api/agent-tokens?id=x', None, 'DELETE'),
                                    ('/api/devices', None, 'GET'),
                                    ('/api/pairing-code', {}, 'POST'),
                                    ('/api/projects/demo/threads/t/policy', {'autonomy': 'auto'}, 'PATCH'),
                                    ('/api/projects/demo/sessions/s/control', {'action': 'stop'}, 'POST')]:
            self.denied(path, body, raw, method)
        self.denied('/api/instances/register', {'agent': 'codex'}, raw, status=401)
        self.assertTrue(self.request('/api/projects/demo/board', token=raw)['messages'])

    def test_sessions_locks_and_remote_cli(self):
        codex = self.mint()['agentToken']
        neon = self.mint('neon')['agentToken']
        heartbeat = '/api/projects/demo/sessions/heartbeat'
        self.request(heartbeat, {'session_id': 'shared', 'state': 'working'}, neon)
        self.denied(heartbeat, {'session_id': 'shared'}, codex)
        self.denied('/api/projects/demo/tool/heartbeat_session', {'args': {'session_id': 'shared'}}, codex)
        self.request(heartbeat, {'session_id': 'own', 'state': 'working'}, codex)
        self.request('/api/projects/demo/tool/claim_lock', {'args': {'resource': 'x'}}, neon)
        self.assertEqual(self.request('/api/projects/demo/unlock', {'resource': 'x'}, codex)['released_count'], 0)
        proc = subprocess.run([sys.executable, str(SCRIPT), '--cli', '--project', 'demo',
                               'post', '--agent', 'codex', '--to', 'neon', '--thread', 't',
                               '--subject', 'CLI', '--body', 'Hello'],
                              env={**self.env, 'AGENT_BUS_URL': self.url, 'AGENT_BUS_TOKEN': codex},
                              capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(proc.stdout)['from'], 'codex')

    def test_cookie_admin_and_device_cannot_manage_tokens(self):
        req = urllib.request.Request(self.url + '/api/login', data=b'{"token":"admin-test"}',
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        minted = self.request('/api/agent-tokens', {'agent': 'claude'}, token='', cookie=cookie)
        self.assertEqual(minted['token']['agent'], 'claude')
        device = self.request('/api/devices/register', {'id': 'phone-test', 'name': 'Phone'})['deviceKey']
        self.denied('/api/agent-tokens', token=device)
        self.denied('/api/agent-tokens', {'agent': 'neon'}, device)
        self.denied('/api/agent-tokens?id=x', token=device, method='DELETE')

    def test_concurrent_tokens_keep_separate_senders(self):
        tokens = [(agent, self.mint(agent)['agentToken']) for agent in ('codex', 'neon')]
        def post(item):
            agent, raw = item
            return agent, self.request('/api/projects/demo/messages', {'body': 'Parallel', 'subject': 'Test'}, raw)['from']
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for agent, sender in pool.map(post, tokens * 4):
                self.assertEqual(sender, agent)

    def test_token_file_reload_and_agent_default(self):
        raw = self.mint()['agentToken']
        credential_dir = Path(self.tmp.name, 'credentials')
        credential_dir.mkdir()
        credential = credential_dir / 'codex.json'
        credential.write_text(json.dumps({'token': raw}))
        code = ('import agent_bus_mcp as b, json, os; '
                'print(json.dumps(b.call_remote_get("/api/auth/verify")))')
        env = {**self.env, 'AGENT_NAME': 'codex', 'AGENT_BUS_URL': self.url}
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)['role'], 'agent')
        reload_code = ('import agent_bus_mcp as b, pathlib, json; '
                       'p=pathlib.Path(b.os.environ["AGENT_BUS_TOKEN_FILE"]); '
                       'assert b.get_remote_token()=="first"; '
                       'p.write_text(json.dumps({"token":"second"})); '
                       'assert b.get_remote_token()=="second"; '
                       'p.unlink(); '
                       '\ntry: b.get_remote_token()\nexcept FileNotFoundError: pass\nelse: raise AssertionError("must fail closed")')
        credential.write_text(json.dumps({'token': 'first'}))
        subprocess.run([sys.executable, '-c', reload_code], env={**env, 'AGENT_BUS_TOKEN_FILE': str(credential),
                       'AGENT_BUS_TOKEN': 'admin-test'}, capture_output=True, text=True, check=True)
