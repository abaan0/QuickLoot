import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from quickloot.intelligence_v3 import classify_v3, Deal
from quickloot.sources_v3 import Post
from quickloot.runner import render, display_body

class HotfixTests(unittest.TestCase):
    def setUp(self):
        self.classifier = lambda text, preferred_city: SimpleNamespace(category='Groceries')
        self.caption = 'Swiggy Instamart Loot :\nhttps://instamart.in/item/7O9S1I94ZX?share=true\nAvailable on selected pincode'
        self.raw = '[Image text, may contain errors]\nTOMINS #38 (04k)\nPigeon 1L 400W Electric Rice Cooker\n(White)\nElectric Rice Cooker (Red)\n56932795'
    def test_actual_incident(self):
        self.assertIsNone(classify_v3(self.caption+'\n'+self.raw,self.classifier))
    def test_appliance_variants(self):
        for phrase in ['rice-cooker','Rice\nCooker','rice cookers','electric kettle','pressure cooker','sandwich maker','coffee machine','bread maker','air fryer']:
            with self.subTest(phrase=phrase):
                self.assertIsNone(classify_v3(phrase+' ₹99',self.classifier))
    def test_normal_food_still_allowed(self):
        for phrase in ['Basmati rice 1kg ₹99','Coffee powder ₹99','Bread 400g ₹25','Paneer 200g ₹50','Oven-baked biscuits ₹20']:
            with self.subTest(phrase=phrase):
                self.assertEqual(classify_v3(phrase,self.classifier),'Groceries')
    def test_render_never_shows_raw_ocr(self):
        post=Post('dealztrendz/385','dealztrendz',self.caption,datetime.now(timezone.utc),'https://t.me/dealztrendz/385','https://instamart.in/item/7O9S1I94ZX?share=true')
        deal=Deal('Groceries','unknown','Location not confirmed','Instamart','',None,None,'',29,'hash')
        for result in render(post,deal,self.caption+'\n'+self.raw,'abc'):
            self.assertNotIn('TOMINS',result)
            self.assertNotIn('56932795',result)
            self.assertNotIn('[Image text',result)
            self.assertIn('Available on selected pincode',result)
            self.assertIn('https://t.me/dealztrendz/385',result)
    def test_image_only_fallback(self):
        self.assertIn('original image',display_body(self.raw))
    def test_watchlist_prefix_preserved(self):
        self.assertEqual(display_body('WATCHLIST TARGET REACHED\n'+self.caption+'\n'+self.raw),'WATCHLIST TARGET REACHED\n'+self.caption)

if __name__=='__main__': unittest.main()
