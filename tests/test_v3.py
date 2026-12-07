import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace, ModuleType
from unittest.mock import Mock, patch
import sys
import requests
from PIL import Image

from quickloot.market import (Quote, money, product_key, record_quote, latest_quotes, history,
    optimize_basket, now, rupees)
from quickloot.storage_v3 import Store, StoreError, defaults, PREFIX
from quickloot.sources_v3 import Post, parse_preview, image_host, download_image, safe_link
from quickloot.intelligence_v3 import extract_prices, retailer_name, match_product, classify_v3
from quickloot.retailers import parse_instamart, parse_feed, RetailerError
from quickloot.telegram_v3 import Telegram, Rejected, Uncertain, clip, keyboard
from quickloot.commands_v3 import execute, process_updates
from quickloot import runner

LOC='400614'

def quote(product='Amul Butter 500g', retailer='Zepto', price=21900, stock=True, evidence='manual', age=0, conditions='', location=LOC):
    return Quote(product,retailer,price,location,(now()-timedelta(minutes=age)).isoformat(),retailer,evidence,stock,conditions=conditions)

class MarketTests(unittest.TestCase):
    def setUp(self): self.market={'quotes':{}}
    def add(self,*rows):
        for q in rows: record_quote(self.market,q)
    def test_pack_normalization(self):
        self.assertEqual(product_key('Amul Butter 0.5 kg'),product_key('Amul Butter 500 g'))
        self.assertEqual(product_key('Milk 1 litre'),product_key('Milk 1000ml'))
    def test_pack_variant_distinct(self):
        self.assertNotEqual(product_key('Amul Butter 500g'),product_key('Amul Butter 100g'))
        self.assertNotEqual(product_key('Amul Butter 2 x 250g'),product_key('Amul Butter 500g'))
        self.assertNotEqual(product_key('Salted Butter 500g'),product_key('Unsalted Butter 500g'))
    def test_money(self):
        self.assertEqual(money('219.99'),21999); self.assertEqual(rupees(21999),'₹219.99')
        for invalid in ('NaN','Infinity','-1','foo',None): self.assertIsNone(money(invalid))
    def test_idempotent(self):
        q=quote(); self.assertTrue(record_quote(self.market,q)); self.assertFalse(record_quote(self.market,q))
    def test_comparison_same_location_pack(self):
        self.add(quote(),quote(retailer='Instamart',price=23000),quote(retailer='Blinkit',location='Delhi',price=100),quote(product='Amul Butter 100g',retailer='Blinkit',price=100))
        self.assertEqual([q.retailer for q in latest_quotes(self.market,'Amul Butter 500g',LOC)],['Zepto','Instamart'])
    def test_newer_out_of_stock_masks_old(self):
        self.add(quote(age=10),quote(stock=False,price=10000)); self.assertEqual(latest_quotes(self.market,'Amul Butter 500g',LOC),[])
    def test_report_not_comparable(self):
        self.add(quote(evidence='reported',stock=None)); self.assertEqual(latest_quotes(self.market,'Amul Butter 500g',LOC),[])
    def test_report_does_not_mask_manual(self):
        self.add(quote(age=10),quote(evidence='reported',stock=None,price=100)); self.assertEqual(latest_quotes(self.market,'Amul Butter 500g',LOC)[0].price,21900)
    def test_conditional_not_comparable(self):
        self.add(quote(conditions='new users')); self.assertEqual(latest_quotes(self.market,'Amul Butter 500g',LOC),[])
    def test_stale_excluded(self):
        self.add(quote(age=125)); self.assertEqual(latest_quotes(self.market,'Amul Butter 500g',LOC),[])
    def test_history(self):
        self.add(quote(price=20000,age=1440),quote(price=24000,age=2880),quote(price=100,evidence='reported',stock=None))
        h=history(self.market,'Amul Butter 500g',LOC); self.assertEqual(h['lowest'],20000); self.assertEqual(h['median'],22000)
    def test_basket_single_vs_split(self):
        self.add(quote('Rice 1kg','A',10000),quote('Rice 1kg','B',12000),quote('Milk 1L','A',8000),quote('Milk 1L','B',5000))
        items={'Rice 1kg':1,'Milk 1L':1}
        result=optimize_basket(self.market,items,LOC,{'a':100,'b':100}); self.assertEqual(result['total'],15200); self.assertEqual(result['stores'],2)
        result=optimize_basket(self.market,items,LOC,{'a':5000,'b':5000}); self.assertEqual(result['total'],22000); self.assertEqual(result['stores'],1)
    def test_basket_missing(self):
        self.add(quote()); res=optimize_basket(self.market,{'Amul Butter 500g':1,'Rice 1kg':1},LOC,{'zepto':0}); self.assertEqual(res['missing'],['Rice 1kg']); self.assertIsNone(res['plan'])
    def test_basket_fees_not_assumed_zero(self):
        self.add(quote()); res=optimize_basket(self.market,{'Amul Butter 500g':1},LOC,{}); self.assertIsNone(res['plan'])

class SourceTests(unittest.TestCase):
    def test_image_only_and_album(self):
        html='''<div class="tgme_widget_message" data-post="sample/1"><a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn4.telegram-cdn.org/a.jpg')"></a><a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn5.telegram-cdn.org/b.jpg')"></a><a class="tgme_widget_message_date"><time datetime="2026-12-07T10:00:00Z"></time></a></div>'''
        rows=parse_preview(html,'sample'); self.assertEqual(len(rows),1); self.assertEqual(len(rows[0].images),2); self.assertEqual(rows[0].text,'')
    def test_ignore_reply_image_and_external_host(self):
        html='''<div class="tgme_widget_message" data-post="sample/1"><div class="tgme_widget_message_text">Milk ₹25</div><div class="tgme_widget_message_reply"><a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn4.telegram-cdn.org/a.jpg')"></a></div><a class="tgme_widget_message_photo_wrap" style="background-image:url('https://evil.example/a.jpg')"></a></div>'''
        self.assertEqual(parse_preview(html,'sample')[0].images,())
    def test_host_safety(self):
        for url in ('http://cdn4.telegram-cdn.org/a','https://telegram-cdn.org.evil.test/a','https://u:p@cdn4.telegram-cdn.org/a','https://127.0.0.1/a','https://cdn4.telegram-cdn.org:8443/a'):
            self.assertFalse(image_host(url))
        self.assertTrue(image_host('https://cdn4.telegram-cdn.org/a')); self.assertFalse(safe_link('javascript:alert(1)'))
    def test_download_real_png(self):
        out=io.BytesIO(); Image.new('RGB',(10,10),'red').save(out,'PNG'); data=out.getvalue()
        r=Mock(); r.status_code=200; r.headers={'Content-Type':'image/png'}; r.iter_content.return_value=[data]; r.__enter__=Mock(return_value=r); r.__exit__=Mock(return_value=False)
        with patch('quickloot.sources_v3.requests.get',return_value=r): self.assertEqual(download_image('https://cdn4.telegram-cdn.org/a'),(data,'image/png'))
    def test_download_reject_bad_bytes(self):
        r=Mock(); r.status_code=200; r.headers={'Content-Type':'image/png'}; r.iter_content.return_value=[b'bad']; r.__enter__=Mock(return_value=r); r.__exit__=Mock(return_value=False)
        with patch('quickloot.sources_v3.requests.get',return_value=r): self.assertIsNone(download_image('https://cdn4.telegram-cdn.org/a'))
    def test_download_reject_redirect(self):
        r=Mock(); r.status_code=302; r.__enter__=Mock(return_value=r); r.__exit__=Mock(return_value=False)
        with patch('quickloot.sources_v3.requests.get',return_value=r) as get:
            self.assertIsNone(download_image('https://cdn4.telegram-cdn.org/a')); self.assertFalse(get.call_args.kwargs['allow_redirects'])
    def test_price_ambiguity(self):
        self.assertEqual(extract_prices('MRP ₹250\nNow ₹199'),(19900,25000)); self.assertEqual(extract_prices('MRP ₹250'),(None,None)); self.assertEqual(extract_prices('₹250 or ₹199'),(None,None))
    def test_retailer(self):
        self.assertEqual(retailer_name('Swiggy Instamart deal'),'Instamart'); self.assertEqual(retailer_name('Zepto and Blinkit'),'')
    def test_watch_match_no_wrong_pack(self):
        watch={'x':{'product':'Amul Butter 500g'}}
        self.assertEqual(match_product('Amul Butter 500g ₹99',watch),'Amul Butter 500g'); self.assertEqual(match_product('Amul Butter 100g ₹99',watch),'')
    def test_classification_safe_modifier(self):
        def fake(text,preferred_city): return SimpleNamespace(category=None if 'oven' in text.lower() else 'Food & snacks')
        self.assertEqual(classify_v3('Oven-baked biscuits ₹20',fake),'Food & snacks'); self.assertIsNone(classify_v3('Pizza oven ₹100',fake)); self.assertEqual(classify_v3('Milk ₹25',fake),'Groceries')

class RetailerTests(unittest.TestCase):
    def test_instamart_schema(self):
        result={'structuredContent':{'success':True,'data':{'products':[{'displayName':'Butter','brand':'Amul','variations':[{'skuId':'123','quantityDescription':'500 g','displayName':'Amul Butter 500g','price':{'mrp':250,'offerPrice':219},'isInStockAndAvailable':True}]}]}}}
        rows=parse_instamart(result,LOC); self.assertEqual(len(rows),1); self.assertEqual(rows[0].key,product_key('Amul Butter 500g')); self.assertEqual(rows[0].price,21900)
    def test_instamart_schema_failure(self):
        with self.assertRaises(RetailerError): parse_instamart({'content':[]},LOC)
    def test_feed_scope_and_freshness(self):
        good={'product':'Milk 1L','retailer':'Store','location':LOC,'observed':now().isoformat(),'sku':'x','price':50,'in_stock':True}
        rows=parse_feed({'quotes':[good,{**good,'location':'Delhi'},{**good,'observed':(now()-timedelta(hours=3)).isoformat()},{**good,'in_stock':'yes'}]},LOC); self.assertEqual(len(rows),1); self.assertEqual(rows[0].price,5000)

class FakeRedis:
    def __init__(self): self.data={}; self.calls=[]
    def __call__(self,*args):
        self.calls.append(args); cmd=args[0]
        if cmd=='SET':
            if args[1] in self.data and 'NX' in args: return None
            self.data[args[1]]=args[2]; return 'OK'
        if cmd=='MGET': return [self.data.get(k) for k in args[1:]]
        if cmd=='EVAL':
            n=args[2]; keys=args[3:3+n]; values=args[3+n:]
            if self.data.get(keys[0])!=values[0]: return 0
            if n==1: self.data.pop(keys[0]); return 1
            for key,value in zip(keys[1:],values[1:]): self.data[key]=value
            return 1
        raise AssertionError(args)

class StoreTests(unittest.TestCase):
    def legacy(self): return {'seen':{'old/1':now().isoformat()},'sent_hashes':{'oldhash':now().isoformat()},'initialized':True}
    def test_migration_and_noop(self):
        redis=FakeRedis(); s=Store('redis',redis=redis,legacy_loader=self.legacy)
        with s.lease():
            s.load(); self.assertIn('old/1',s.data['core']['seen']); self.assertIn('oldhash',s.data['core']['legacy_hashes']); self.assertTrue(s.save()); self.assertFalse(s.save()); s.data['health']['last_scan']='test'; self.assertTrue(s.save())
            args=redis.calls[-1]; self.assertEqual(args[2],2); self.assertEqual(args[4],PREFIX+'health')
        self.assertNotIn(PREFIX+'lock',redis.data)
    def test_redis_partial_state_fails(self):
        redis=FakeRedis(); redis.data[PREFIX+'core']='{}'; s=Store('redis',redis=redis,legacy_loader=self.legacy)
        with self.assertRaises(StoreError): s.load()
    def test_redis_lease_conflict(self):
        redis=FakeRedis(); redis.data[PREFIX+'lock']='other'; s=Store('redis',redis=redis,legacy_loader=self.legacy)
        with self.assertRaises(StoreError):
            with s.lease(): pass
    def test_lease_lost_no_write(self):
        redis=FakeRedis(); s=Store('redis',redis=redis,legacy_loader=self.legacy)
        with s.lease():
            s.load(); redis.data[PREFIX+'lock']='other'
            with self.assertRaises(StoreError): s.save()
        self.assertEqual(redis.data[PREFIX+'lock'],'other')
    def test_local_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'v3.json'; s=Store('local',path,legacy_loader=self.legacy)
            with s.lease(): s.load(); s.save()
            t=Store('local',path,legacy_loader=lambda:None); self.assertIn('old/1',t.load()['core']['seen'])
    def test_dry_read_does_not_write(self):
        redis=FakeRedis(); s=Store('redis',redis=redis,legacy_loader=self.legacy)
        with s.lease(readonly=True): s.load()
        self.assertEqual(redis.calls[0][0],'MGET'); self.assertEqual(len(redis.calls),1)

class TelegramTests(unittest.TestCase):
    def test_multipart_single(self):
        bot=Telegram('fake','1'); bot.call=Mock(return_value={'message_id':1}); _,mode=bot.send('text','caption',[(b'abc','image/png')]); self.assertEqual(mode,'photo'); self.assertEqual(bot.call.call_args.args[0],'sendPhoto'); self.assertEqual(bot.call.call_args.args[2]['photo'][1],b'abc')
    def test_album(self):
        bot=Telegram('fake','1'); bot.call=Mock(return_value=[{'message_id':1},{'message_id':2}]); _,mode=bot.send('text','caption',[(b'a','image/png'),(b'b','image/jpeg')]); self.assertEqual(mode,'album'); self.assertEqual(bot.call.call_args.args[0],'sendMediaGroup')
    def test_definite_fallback(self):
        bot=Telegram('fake','1'); bot.call=Mock(side_effect=[Rejected(400),{'message_id':2}]); _,mode=bot.send('text','caption',[(b'abc','image/png')]); self.assertEqual(mode,'text'); self.assertEqual(bot.call.call_count,2)
    def test_uncertain_no_fallback(self):
        bot=Telegram('fake','1'); bot.call=Mock(side_effect=Uncertain('network'))
        with self.assertRaises(Uncertain): bot.send('text','caption',[(b'abc','image/png')])
        self.assertEqual(bot.call.call_count,1)
    def test_429_no_fallback(self):
        bot=Telegram('fake','1'); bot.call=Mock(side_effect=Rejected(429))
        with self.assertRaises(Rejected): bot.send('text','caption',[(b'abc','image/png')])
        self.assertEqual(bot.call.call_count,1)
    def test_utf16(self): self.assertEqual(clip('a😀b',2),'a')

class CommandTests(unittest.TestCase):
    def setUp(self): self.data=defaults(); self.config={'preferred_city':LOC,'max_post_age_hours':.25}
    def test_watchlist_and_quote_comparison(self):
        execute('/track Amul Butter 500g | 220',self.data,self.config)
        execute('/quote Amul Butter 500g | Zepto | 219 | in',self.data,self.config)
        execute('/quote Amul Butter 500g | Instamart | 230 | in',self.data,self.config)
        result=execute('/compare Amul Butter 500g',self.data,self.config); self.assertIn('Zepto: ₹219',result); self.assertIn('Difference: ₹11',result)
        self.assertIn('target ₹220',execute('/watchlist',self.data,self.config))
    def test_basket_commands(self):
        execute('/basket add Rice 1kg | 2',self.data,self.config); execute('/quote Rice 1kg | A | 100 | in',self.data,self.config); execute('/fees A | 20',self.data,self.config)
        self.assertIn('₹220',execute('/basket plan',self.data,self.config))
    def test_location_isolation(self):
        execute('/quote Milk 1L | A | 50 | in',self.data,self.config); execute('/location 400705',self.data,self.config)
        self.assertIn('No comparable',execute('/compare Milk 1L',self.data,self.config))
    def test_pause_resume(self):
        execute('/pause',self.data,self.config); self.assertTrue(self.data['prefs']['paused']); execute('/resume',self.data,self.config); self.assertFalse(self.data['prefs']['paused'])
    def test_unauthorized_commands(self):
        bot=Mock(); bot.chat='1'; bot.owner='1'; bot.updates.return_value=[{'update_id':10,'message':{'chat':{'id':2,'type':'private'},'from':{'id':2},'text':'/pause'}}]
        store=Mock(); store.data=self.data; process_updates(bot,store,self.config); self.assertFalse(self.data['prefs']['paused']); bot.message.assert_not_called(); self.assertEqual(self.data['prefs']['offset'],11)
    def test_authorized_command(self):
        bot=Mock(); bot.chat='1'; bot.owner='1'; bot.updates.return_value=[{'update_id':10,'message':{'chat':{'id':1,'type':'private'},'from':{'id':1},'text':'/pause'}}]
        store=Mock(); store.data=self.data; process_updates(bot,store,self.config); self.assertTrue(self.data['prefs']['paused']); bot.message.assert_called_once()

class DeliveryTests(unittest.TestCase):
    def test_uncertain_suppresses_repeat(self):
        store=Mock(); store.data=defaults(); send=Mock(side_effect=Uncertain('timeout')); bot=Mock()
        self.assertEqual(runner.delivery(store,bot,'id',send),'uncertain'); self.assertEqual(runner.delivery(store,bot,'id',send),'suppressed'); self.assertEqual(send.call_count,1)
    def test_persist_before_send(self):
        store=Mock(); store.data=defaults()
        def send():
            self.assertEqual(store.data['core']['delivery']['id']['status'],'pending'); store.save.assert_called_once(); return {'message_id':12},'text'
        self.assertEqual(runner.delivery(store,Mock(),'id',send,post_id='x/1',fingerprint='hash'),'text'); self.assertIn('x/1',store.data['core']['seen']); self.assertIn('hash',store.data['core']['sent_hashes'])
    def test_pending_after_crash_is_not_retried(self):
        store=Mock(); store.data=defaults(); store.data['core']['delivery']['id']={'status':'pending','attempts':1}; send=Mock(); self.assertEqual(runner.delivery(store,Mock(),'id',send),'suppressed'); send.assert_not_called()
    def test_source_stale(self):
        h=defaults()['health']; c={**runner.DEFAULTS,'channels':['a']}; p=Post('a/1','a','Milk',now()-timedelta(hours=7),'https://t.me/a/1')
        runner.source_status(h,c,{'a':[p]},{}); self.assertEqual(h['sources']['a']['status'],'stale_preview')
    def test_freshness_boundary(self):
        c=runner.DEFAULTS; self.assertFalse(runner.fresh(Post('a/1','a','Milk',now()-timedelta(minutes=16),'https://t.me/a/1'),c))
    def test_scan_integration_with_mocked_legacy(self):
        from quickloot.intelligence_v3 import Deal
        config={**runner.DEFAULTS,'channels':['a'],'commands_enabled':False,'ocr_enabled':False,'health_alerts_enabled':False}
        p=Post('a/1','a','Milk 1L ₹25',now(),'https://t.me/a/1')
        decision=Deal('Groceries','local','Navi Mumbai reported','Instamart','Milk 1L',2500,None,'',60,'hash')
        legacy=ModuleType('quickloot.filtering'); legacy.fingerprint=lambda text:'legacy'
        with tempfile.TemporaryDirectory() as d:
            store=Store('local',Path(d)/'v3.json',legacy_loader=lambda:{'initialized':True,'seen':{},'sent_hashes':{}}); bot=Mock(); bot.send.return_value=({'message_id':1},'text')
            with patch.dict(sys.modules,{'quickloot.filtering':legacy}),patch.object(runner,'collect',return_value=({'a':[p]},{})),patch.object(runner,'enrich',return_value=(decision,'')),patch.object(runner,'retailer_scan',return_value=False),patch.object(runner.time,'sleep'):
                with store.lease(): self.assertEqual(runner.scan(config,store,bot),0)
                with store.lease(): self.assertEqual(runner.scan(config,store,bot),0)
            self.assertEqual(bot.send.call_count,1)

# Integration checks against actual v2 modules run automatically on the existing repo.
try:
    from quickloot.location import assess_location
    from quickloot.filtering import classify
    LEGACY=True
except ImportError:
    LEGACY=False

@unittest.skipUnless(LEGACY,'Requires the unchanged original QuickLoot modules; runs in repository CI')
class LegacyIntegrationTests(unittest.TestCase):
    def test_location_conflict(self):
        from quickloot.intelligence_v3 import location_decision
        self.assertFalse(location_decision('Available in Vashi. Only in Delhi. PIN 400703',runner.DEFAULTS)[2])
    def test_location_name_not_availability(self):
        from quickloot.intelligence_v3 import location_decision
        self.assertEqual(location_decision('Vashi special cake ₹99',runner.DEFAULTS)[0],'unknown')
    def test_original_classifier(self):
        self.assertEqual(classify_v3('Oven-baked biscuits ₹20'),'Food & snacks'); self.assertIsNone(classify_v3('Pizza oven ₹100'))


class FinalChecks(unittest.TestCase):
    def test_same_price_updates_latest_without_inflating_history(self):
        market={'quotes':{},'latest':{}}
        record_quote(market,quote(age=10)); record_quote(market,quote(age=5)); record_quote(market,quote())
        self.assertEqual(len(market['quotes']),1); self.assertEqual(len(market['latest']),1)
        self.assertEqual(latest_quotes(market,'Amul Butter 500g',LOC)[0].price,21900)
    def test_compact_storage_roundtrip(self):
        from quickloot.storage_v3 import pack,unpack
        data={'history':['repeated observation']*1000}; encoded=pack(data)
        self.assertTrue(encoded.startswith('z1:')); self.assertEqual(unpack(encoded),data); self.assertLess(len(encoded),len(json.dumps(data)))
        with self.assertRaises(StoreError): unpack('z1:not valid')
    def test_manifest_prevents_silent_reset(self):
        redis=FakeRedis(); redis.data[PREFIX+'manifest']='v3'; store=Store('redis',redis=redis,legacy_loader=lambda: self.fail('must not remigrate'))
        with self.assertRaises(StoreError): store.load()
    def test_rate_limit_wait(self):
        store=Mock(); store.data=defaults(); send=Mock(side_effect=Rejected(429,600))
        self.assertEqual(runner.delivery(store,Mock(),'id',send),'failed'); self.assertEqual(runner.delivery(store,Mock(),'id',send),'deferred'); self.assertEqual(send.call_count,1)
    def test_equivalent_pack_watchlist(self):
        watch={'x':{'product':'Amul Butter 500g'}}
        self.assertEqual(match_product('Amul Butter 0.5 kg ₹99',watch),'Amul Butter 500g')
        self.assertEqual(match_product('Amul Butter 2 x 250g ₹99',watch),'')
    def test_untracked_structured_caption(self):
        self.assertEqual(match_product('Zepto\nAmul Butter 500g ₹219',{}),'Amul Butter 500g')
    def test_tracking_query_removed(self):
        from quickloot.intelligence_v3 import canonical_link
        self.assertEqual(canonical_link('https://example.com/p?id=1&utm_source=channel'),canonical_link('https://example.com/p?id=1&utm_source=other'))
        self.assertNotEqual(canonical_link('https://example.com/p?id=1'),canonical_link('https://example.com/p?id=2'))

@unittest.skipUnless(LEGACY,'Requires unchanged original QuickLoot modules')
class ActualScannerTests(unittest.TestCase):
    def test_actual_filter_location_dedupe_pipeline(self):
        config={**runner.DEFAULTS,'channels':['a','b'],'commands_enabled':False,'ocr_enabled':False,'health_alerts_enabled':False}
        rows=[Post('a/1','a','Zepto\nAmul Butter 500g ₹219\nAvailable in Vashi',now(),'https://t.me/a/1'),Post('b/1','b','Zepto\nAmul Butter 0.5 kg ₹219\nAvailable in Vashi',now(),'https://t.me/b/1'),Post('b/2','b','Zepto\nAmul Butter 500g ₹99\nOnly in Delhi',now(),'https://t.me/b/2')]
        with tempfile.TemporaryDirectory() as d:
            store=Store('local',Path(d)/'v3.json',legacy_loader=lambda:{'initialized':True,'seen':{},'sent_hashes':{}}); bot=Mock(); bot.send.return_value=({'message_id':1},'text')
            with patch.object(runner,'collect',return_value=({'a':rows[:1],'b':rows[1:]},{})),patch.object(runner,'retailer_scan',return_value=False),patch.object(runner.time,'sleep'):
                with store.lease(): self.assertEqual(runner.scan(config,store,bot),0)
            self.assertEqual(bot.send.call_count,1)
            self.assertEqual(store.data['health']['totals']['location'],1)
    def test_legacy_local_snapshot_import(self):
        import os
        try: from quickloot.state import load_state
        except ImportError: self.skipTest('Requires original state.py')
        with tempfile.TemporaryDirectory() as d:
            base=Path(d); original=base/'state'/'seen.json'; original.parent.mkdir()
            data={'version':1,'initialized':True,'seen':{'old/3':now().isoformat()},'sent_hashes':{'old':now().isoformat()}}
            original.write_text(json.dumps(data)); before=original.read_bytes()
            with patch.dict(os.environ,{'QUICKLOOT_STATE_BACKEND':'local'}):
                store=Store('local',base/'state'/'v3-local.json',legacy_loader=lambda:load_state(original))
                with store.lease(): store.load(); store.save()
            self.assertIn('old/3',store.data['core']['seen']); self.assertEqual(original.read_bytes(),before)

if __name__=='__main__': unittest.main()
