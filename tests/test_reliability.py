import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests
from quickloot import __main__ as app
from quickloot.filtering import classify
from quickloot.sources import DealPost

class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        previous = Path.cwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, previous)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN':'fake','TELEGRAM_CHAT_ID':'123'}).start()
        Path('config.json').write_text(json.dumps({'channels':['a'],'max_post_age_hours':0.25}),encoding='utf-8')
        self.now = datetime.now(timezone.utc)
        self.post = DealPost('a/1','a','Cake ₹54','https://t.me/a/1',None,self.now)
        app.save_state({'initialized':True,'seen':{},'sent_hashes':{},'version':1})

    def test_cutoff(self):
        self.assertTrue(app.is_fresh(replace(self.post,published_at=self.now-timedelta(minutes=15)),900,self.now))
        self.assertFalse(app.is_fresh(replace(self.post,published_at=self.now-timedelta(minutes=15,seconds=1)),900,self.now))
        self.assertFalse(app.is_fresh(replace(self.post,published_at=None),900,self.now))
        self.assertFalse(app.is_fresh(replace(self.post,published_at=self.now+timedelta(minutes=2)),900,self.now))

    def test_stale_unknown_no_delivery(self):
        posts=[replace(self.post,published_at=self.now-timedelta(hours=5)),replace(self.post,post_id='a/2',published_at=None)]
        with patch.object(app,'fetch_channel',return_value=posts),patch.object(app,'send_telegram') as send,patch('sys.argv',['quickloot']):
            self.assertEqual(app.main(),0)
            send.assert_not_called()

    def test_multiple_sends_persist_and_no_repeat(self):
        posts=[self.post,replace(self.post,post_id='a/2',text='Rice ₹99'),replace(self.post,post_id='a/3',text='Eggs ₹30')]
        with patch.object(app,'fetch_channel',return_value=posts),patch.object(app,'send_telegram') as send,patch.object(app.time,'sleep'),patch('sys.argv',['quickloot']):
            self.assertEqual(app.main(),0)
            self.assertEqual(send.call_count,3)
            self.assertEqual(len(app.load_state()['seen']),3)
            self.assertEqual(len(app.load_state()['sent_hashes']),3)
            self.assertEqual(app.main(),0)
            self.assertEqual(send.call_count,3)

    def test_duplicate_expiry(self):
        self.assertEqual(app.recent_hashes({'old':(self.now-timedelta(hours=25)).isoformat(),'new':self.now.isoformat()},self.now,24),{'new':self.now.isoformat()})

    def test_partial_source_failure(self):
        Path('config.json').write_text(json.dumps({'channels':['a','b']}))
        def fetch(channel):
            if channel=='b': raise requests.Timeout('failed')
            return [self.post]
        with patch.object(app,'fetch_channel',side_effect=fetch),patch.object(app,'send_telegram') as send,patch.object(app.time,'sleep'),patch('sys.argv',['quickloot']):
            self.assertEqual(app.main(),1)
            send.assert_called_once()
            self.assertIn('a/1',app.load_state()['seen'])

    def test_dry_run_does_not_send_or_write(self):
        before=Path('state/seen.json').read_bytes()
        with patch.object(app,'fetch_channel',return_value=[self.post]),patch.object(app,'send_telegram') as send,patch('sys.argv',['quickloot','--dry-run']):
            self.assertEqual(app.main(),0)
            send.assert_not_called()
            self.assertEqual(Path('state/seen.json').read_bytes(),before)

    def test_token_not_in_error(self):
        with patch.object(app.requests,'post',side_effect=requests.Timeout('https://api.telegram.org/botSECRET/sendMessage')):
            with self.assertRaises(RuntimeError) as err:
                app.send_telegram('test',token='SECRET',chat_id='123')
            self.assertNotIn('SECRET',str(err.exception))

    def test_card_payment_on_groceries(self):
        self.assertEqual(classify('Rice ₹99 with SBI credit card').category,'Groceries')
        self.assertIsNone(classify('Apply for a credit card and get free pizza').category)

if __name__=='__main__': unittest.main()
