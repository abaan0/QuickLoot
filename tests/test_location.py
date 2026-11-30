import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from quickloot.location import assess_location
from quickloot.filtering import classify
from quickloot.sources import DealPost
from quickloot import __main__ as app


class LocationTests(unittest.TestCase):
    def test_local_names(self):
        for place in ('Navi Mumbai','New Mumbai','Vashi','Nerul','Seawoods','CBD Belapur','Sanpada','Juinagar','Airoli','Ghansoli','Kopar Khairane','Kharghar','Kamothe','Kalamboli','Panvel','Taloja','Ulwe'):
            with self.subTest(place=place):
                self.assertEqual(assess_location(f'Eggs ₹30 in {place}').status,'local')

    def test_local_pin(self):
        self.assertEqual(assess_location('Rice ₹99 at PIN code: 400703').status,'local')

    def test_remote_pin_even_check_yours(self):
        self.assertFalse(assess_location('JioMart rice ₹98\nAvailable at Pincode : 751009, Check Your Location').allowed)

    def test_available_at_pin_without_label(self):
        self.assertFalse(assess_location('Ghee ₹111\nAvailable @ 380001').allowed)

    def test_pin_split_by_telegram_markup(self):
        self.assertFalse(assess_location('Rice ₹98\nAvailable at Pincode :\n751009\nCheck yours').allowed)
        self.assertEqual(assess_location('Rice ₹99\nPIN code:\n400703').status,'local')

    def test_remote_named_city_even_check_yours(self):
        for text in ('Available @ Bangalore', 'Checked for Bengaluru- 560058', 'Available for Hyderabad, Check Yours', 'Rice ₹99 in Delhi', 'Delhi: eggs ₹1', 'Bengaluru available', '₹1 burger only in Delhi', 'Rice ₹99\nBandra only'):
            with self.subTest(text=text):
                self.assertFalse(assess_location(text).allowed)

    def test_multiple_cities_local(self):
        self.assertEqual(assess_location('Available in Pune, Navi Mumbai and Delhi').status,'local')

    def test_multiple_pins_local(self):
        self.assertEqual(assess_location('Available at PIN: 400706, 751009').status,'local')

    def test_pin_overrides_general_city(self):
        self.assertFalse(assess_location('Mumbai available\nPIN code: 560058').allowed)

    def test_local_exclusion(self):
        self.assertFalse(assess_location('All India except Navi Mumbai').allowed)
        self.assertFalse(assess_location('Not available in Navi Mumbai').allowed)

    def test_negative_remote_does_not_exclude_local(self):
        self.assertEqual(assess_location('Not available in Delhi but available in Navi Mumbai').status,'local')

    def test_explicit_remote_restriction(self):
        self.assertFalse(assess_location('Only in Delhi\nCheck your location in Navi Mumbai').allowed)

    def test_nationwide(self):
        for text in ('PAN-India grocery coupon', 'Available across India','Nationwide offer','Valid in all cities'):
            self.assertEqual(assess_location(text).status,'nationwide')

    def test_mumbai_unconfirmed(self):
        self.assertEqual(assess_location('Mumbai available, check yours').status,'metro')

    def test_unknown_allowed(self):
        self.assertEqual(assess_location('Blinkit chocolate ₹8, selected locations').status,'unknown')

    def test_unknown_suppression(self):
        self.assertFalse(assess_location('Blinkit chocolate ₹8',allow_unknown=False).allowed)
        self.assertFalse(assess_location('Mumbai available',allow_unknown=False).allowed)

    def test_not_a_pin(self):
        for text in ('Cake ₹54 use coupon 751009', 'Chocolate ₹99 https://example.com/751009', 'Available at ₹100000', 'Available across India. Coupon code 751009'):
            with self.subTest(text=text):
                self.assertTrue(assess_location(text).allowed)

    def test_product_name_not_city_restriction(self):
        self.assertTrue(assess_location('Haldirams Nagpur Deshi Ghee ₹111').allowed)

    def test_custom_pins(self):
        self.assertFalse(assess_location('PIN: 400703', ['400706']).allowed)
        self.assertEqual(assess_location('PIN: 400706', ['400706']).status,'local')

    def test_classifier_location_and_appliance(self):
        self.assertIsNone(classify('Washing machine ₹1 in Navi Mumbai','Navi Mumbai').category)
        self.assertIsNone(classify('Eggs ₹30 available in Delhi','Navi Mumbai').category)
        self.assertEqual(classify('Eggs ₹30 in Nerul','Navi Mumbai').category,'Groceries')

    def test_expired_markers(self):
        for text in ('❌Over❌ Swiggy pizza ₹1', '❌ OVER NOW ❌ Zepto Loot rice ₹10','Loot over: rice ₹10'):
            self.assertIsNone(classify(text).category)

    def test_added_products_and_coupons(self):
        for text in ('Swiggy Instamart Loot diapers','JioMart Tandoori Mayonnaise ₹49','Tata Sampann Hing 53% OFF','Swiggy Dineout brownies ₹29','Flipkart Minutes Loot: Use 100% SuperCoins On Grocery Orders','Swiggy 90% off at many restaurants'):
            with self.subTest(text=text):
                self.assertIsNotNone(classify(text).category)
        self.assertIsNone(classify('BigBasket stationery 90% off').category)


class LocationFlowTests(unittest.TestCase):
    def test_local_first_remote_skipped_history_and_age(self):
        now=datetime.now(timezone.utc)
        def post(i,text,minutes=0):
            return DealPost(f'a/{i}','a',text,f'https://t.me/a/{i}',None,now-timedelta(minutes=minutes))
        posts=[post(1,'Chocolate ₹8'),post(2,'Rice ₹99 at PIN 751009'),post(3,'Eggs ₹30 in Nerul',4),post(4,'Cake ₹54 in Vashi',16),post(5,'Swiggy nationwide food coupon 70% OFF'),post(6,'Washing machine ₹1 in Navi Mumbai')]
        with tempfile.TemporaryDirectory() as tmp:
            previous=Path.cwd()
            try:
                os.chdir(tmp)
                Path('config.json').write_text(json.dumps({'channels':['a'],'preferred_city':'Navi Mumbai','max_post_age_hours':.25}))
                app.save_state({'version':1,'initialized':True,'seen':{},'sent_hashes':{}})
                with patch.dict(os.environ,{'TELEGRAM_BOT_TOKEN':'fake','TELEGRAM_CHAT_ID':'123'}),patch.object(app,'fetch_channel',return_value=posts),patch.object(app,'send_telegram') as send,patch.object(app.time,'sleep'),patch('sys.argv',['quickloot']):
                    self.assertEqual(app.main(),0)
                    self.assertEqual(send.call_count,3)
                    messages=[call.args[0] for call in send.call_args_list]
                    self.assertIn('Nerul',messages[0])
                    self.assertIn('Nationwide offer reported',messages[1])
                    self.assertIn('Location not confirmed',messages[2])
                    self.assertEqual(len(app.load_state()['seen']),6)
                    self.assertEqual(app.main(),0)
                    self.assertEqual(send.call_count,3)
            finally:
                os.chdir(previous)

if __name__=='__main__': unittest.main()
