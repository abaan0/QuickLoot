import unittest

from quickloot.sources import parse_preview

SAMPLE = '''
<html><body>
<div class="tgme_widget_message" data-post="dealztrendz/100">
  <a class="tgme_widget_message_photo_wrap" href="https://t.me/dealztrendz/100" style="width:300px;background-image:url('https://cdn.example.com/deal-image.jpg?x=1&amp;y=2')"></a>
  <div class="tgme_widget_message_text">Swiggy Instamart Loot: <b>Amul Cake</b> ₹54
    <a href="https://instamart.in/item/ABC?share=true">Buy now</a>
  </div>
  <a class="tgme_widget_message_date"><time datetime="2026-11-19T17:00:00+00:00"></time></a>
</div>
<div class="tgme_widget_message" data-post="dealztrendz/101">
  <div class="tgme_widget_message_text">Air fryer ₹1</div>
</div>
</body></html>
'''


class SourceParserTests(unittest.TestCase):
    def test_extract_posts(self):
        posts = parse_preview(SAMPLE, "dealztrendz")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].post_url, "https://t.me/dealztrendz/100")
        self.assertEqual(posts[0].offer_url, "https://instamart.in/item/ABC?share=true")
        self.assertEqual(posts[0].published_at.year, 2026)
        self.assertIn("Amul Cake", posts[0].text)
        self.assertEqual(posts[1].offer_url, None)
        self.assertEqual(posts[0].image_url, "https://cdn.example.com/deal-image.jpg?x=1&y=2")
        self.assertIsNone(posts[1].image_url)

    def test_ignores_avatars_link_previews_and_reply_photos(self):
        content = '''<div class="tgme_widget_message" data-post="a/1">
          <img src="https://cdn.example.com/avatar.jpg">
          <a class="link_preview_image" style="background-image:url(https://cdn.example.com/link.jpg)"></a>
          <div class="tgme_widget_message_reply"><a class="tgme_widget_message_photo_wrap" style="background-image:url(https://cdn.example.com/reply.jpg)"></a></div>
          <div class="tgme_widget_message_text">Cake ₹54</div>
        </div>'''
        self.assertIsNone(parse_preview(content, "a")[0].image_url)

    def test_grouped_first_valid_photo_and_no_post_href(self):
        content = '''<div class="tgme_widget_message" data-post="a/2">
          <div class="tgme_widget_message_grouped_wrap">
            <a class="tgme_widget_message_photo_wrap" href="https://t.me/a/2" style="background-image:url(javascript:bad)"></a>
            <a class="tgme_widget_message_photo_wrap" style='background-image: url("//cdn.example.com/first.jpg")'></a>
            <a class="tgme_widget_message_photo_wrap" style="background-image:url(https://cdn.example.com/second.jpg)"></a>
          </div>
          <div class="tgme_widget_message_text">Rice ₹99</div>
        </div>'''
        self.assertEqual(parse_preview(content, "a")[0].image_url, "https://cdn.example.com/first.jpg")

    def test_wrapper_href_not_used_as_photo(self):
        content = '''<div class="tgme_widget_message" data-post="a/3">
          <a class="tgme_widget_message_photo_wrap" href="https://t.me/a/3"></a>
          <div class="tgme_widget_message_text">Eggs ₹30</div>
        </div>'''
        self.assertIsNone(parse_preview(content, "a")[0].image_url)

    def test_nested_image(self):
        content = '''<div class="tgme_widget_message" data-post="a/4">
          <a class="tgme_widget_message_photo_wrap"><img src="https://cdn.example.com/image.jpg"></a>
          <div class="tgme_widget_message_text">Eggs ₹30</div>
        </div>'''
        self.assertEqual(parse_preview(content, "a")[0].image_url, "https://cdn.example.com/image.jpg")

    def test_no_messages(self):
        self.assertEqual(parse_preview("<html></html>", "test"), [])


if __name__ == "__main__":
    unittest.main()
