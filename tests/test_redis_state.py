import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from datetime import datetime, timezone

import requests
from quickloot import state as storage
from quickloot import __main__ as app
from quickloot.sources import DealPost


class RedisStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'seen.json'
        self.snapshot = {'version': 1, 'initialized': True,
                         'seen': {'a/1': storage.now_iso()}, 'sent_hashes': {}}
        self.path.write_text(json.dumps(self.snapshot), encoding='utf-8')
        env = patch.dict(os.environ, {'QUICKLOOT_STATE_BACKEND': 'redis',
                    'UPSTASH_REDIS_REST_URL': 'https://example.upstash.io',
                    'UPSTASH_REDIS_REST_TOKEN': 'fake-secret'})
        env.start(); self.addCleanup(env.stop)
        self.remote = {}
        def execute(*args):
            cmd, key, *rest = args
            if cmd == 'GET': return self.remote.get(key)
            value, mode = rest
            if mode == 'NX' and key in self.remote: return None
            if mode == 'XX' and key not in self.remote: return None
            self.remote[key] = value
            return 'OK'
        self.redis = patch.object(storage, '_redis', side_effect=execute)
        self.redis.start(); self.addCleanup(self.redis.stop)

    def test_migrate_and_read(self):
        storage.migrate_state(self.path)
        self.assertEqual(storage.load_state(self.path), self.snapshot)

    def test_repeat_migration_preserves_new_history(self):
        storage.migrate_state(self.path)
        updated = storage.load_state(self.path)
        updated['seen']['a/2'] = storage.now_iso()
        storage.save_state(updated, self.path)
        storage.migrate_state(self.path)
        self.assertEqual(storage.load_state(self.path), updated)
        self.assertEqual(json.loads(self.path.read_text()), self.snapshot)

    def test_missing_key_never_falls_back(self):
        with self.assertRaises(storage.StateStorageError): storage.load_state(self.path)
        with self.assertRaises(storage.StateStorageError): storage.save_state(self.snapshot, self.path)
        self.assertEqual(self.remote, {})

    def test_missing_snapshot_fails_migration(self):
        self.path.unlink()
        with self.assertRaises(storage.StateStorageError): storage.migrate_state(self.path)
        self.assertEqual(self.remote, {})

    def test_invalid_remote_history_rejected(self):
        self.remote[storage.REDIS_KEY] = '{}'
        with self.assertRaises(storage.StateStorageError): storage.load_state(self.path)
        with self.assertRaises(storage.StateStorageError): storage.migrate_state(self.path)
        self.assertEqual(self.remote[storage.REDIS_KEY], '{}')

    def test_remote_failure_stops_before_scanning(self):
        config = Path(self.tmp.name) / 'config.json'
        config.write_text(json.dumps({'channels':['a']}))
        with patch.object(app,'CONFIG_PATH',config), patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN':'fake','TELEGRAM_CHAT_ID':'123'}), patch('sys.argv',['quickloot']), patch.object(app,'fetch_channel') as fetch, patch.object(app,'send_telegram') as send:
            with self.assertRaises(storage.StateStorageError): app.main()
            fetch.assert_not_called(); send.assert_not_called()

    def test_failed_write_stops_further_alerts(self):
        config = Path(self.tmp.name) / 'config.json'
        config.write_text(json.dumps({'channels':['a']}))
        now = datetime.now(timezone.utc)
        posts = [DealPost('a/2','a','Rice ₹99','https://t.me/a/2',None,now), DealPost('a/3','a','Cake ₹30','https://t.me/a/3',None,now)]
        with patch.object(app,'CONFIG_PATH',config), patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN':'fake','TELEGRAM_CHAT_ID':'123'}), patch('sys.argv',['quickloot']), patch.object(app,'fetch_channel',return_value=posts), patch.object(app,'load_state',return_value=self.snapshot), patch.object(app,'save_state',side_effect=storage.StateStorageError('failed')), patch.object(app,'send_telegram') as send:
            with self.assertRaises(storage.StateStorageError): app.main()
            send.assert_called_once()

    def test_dry_run_uses_redis_without_writes(self):
        storage.migrate_state(self.path)
        before = self.remote.copy()
        config = Path(self.tmp.name) / 'config.json'
        config.write_text(json.dumps({'channels':['a']}))
        post = DealPost('a/2','a','Rice ₹99','https://t.me/a/2',None,datetime.now(timezone.utc))
        with patch.object(app,'CONFIG_PATH',config), patch('sys.argv',['quickloot','--dry-run']), patch.object(app,'fetch_channel',return_value=[post]), patch.object(app,'send_telegram') as send:
            self.assertEqual(app.main(),0); send.assert_not_called()
        self.assertEqual(self.remote,before)


class RedisTransportTests(unittest.TestCase):
    def test_post_command_and_auth(self):
        with patch.dict(os.environ, {'UPSTASH_REDIS_REST_URL':'https://example.upstash.io','UPSTASH_REDIS_REST_TOKEN':'secret'}), patch.object(storage.requests,'post') as post:
            post.return_value = Mock(status_code=200)
            post.return_value.json.return_value = {'result':'OK'}
            self.assertEqual(storage._redis('SET','key','value','NX'),'OK')
            self.assertEqual(post.call_args.kwargs['json'], ['SET','key','value','NX'])
            self.assertEqual(post.call_args.kwargs['headers']['Authorization'],'Bearer secret')
            self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_errors_never_expose_token(self):
        with patch.dict(os.environ, {'UPSTASH_REDIS_REST_URL':'https://example.upstash.io','UPSTASH_REDIS_REST_TOKEN':'secret'}), patch.object(storage.requests,'post',side_effect=requests.Timeout('secret')):
            with self.assertRaises(storage.StateStorageError) as ctx: storage._redis('GET','key')
            self.assertNotIn('secret',str(ctx.exception))

    def test_untrusted_endpoint_rejected(self):
        with patch.dict(os.environ, {'UPSTASH_REDIS_REST_URL':'https://evil.example','UPSTASH_REDIS_REST_TOKEN':'secret'}), patch.object(storage.requests,'post') as post:
            with self.assertRaises(storage.StateStorageError): storage._redis('GET','key')
            post.assert_not_called()
