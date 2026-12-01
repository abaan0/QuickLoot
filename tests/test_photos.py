import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup
from quickloot import __main__ as app
from quickloot.sources import DealPost


class PhotoDeliveryTests(unittest.TestCase):
    def response(self, status=200, payload=None):
        response = Mock(status_code=status, ok=status < 400)
        response.json.return_value = payload if payload is not None else {"ok": status < 400}
        return response

    def send(self, **kwargs):
        return app.send_telegram("<b>Rice ₹99</b>", token="fake", chat_id="123", **kwargs)

    def test_photo_and_caption(self):
        with patch.object(app.requests, "post", return_value=self.response()) as api:
            self.send(image_url="https://cdn.example.com/photo.jpg")
        api.assert_called_once()
        self.assertTrue(api.call_args.args[0].endswith("/sendPhoto"))
        self.assertEqual(api.call_args.kwargs["json"]["caption"], "<b>Rice ₹99</b>")
        self.assertEqual(api.call_args.kwargs["json"]["photo"], "https://cdn.example.com/photo.jpg")

    def test_no_photo_uses_text(self):
        with patch.object(app.requests, "post", return_value=self.response()) as api:
            self.send()
        api.assert_called_once()
        self.assertTrue(api.call_args.args[0].endswith("/sendMessage"))

    def test_bad_photo_falls_back_to_full_text(self):
        with patch.object(app.requests, "post", side_effect=[self.response(400), self.response()]) as api:
            self.send(image_url="https://cdn.example.com/broken.jpg", photo_caption="Short caption")
        self.assertEqual(api.call_count, 2)
        self.assertTrue(api.call_args_list[0].args[0].endswith("/sendPhoto"))
        self.assertTrue(api.call_args_list[1].args[0].endswith("/sendMessage"))
        self.assertEqual(api.call_args_list[1].kwargs["json"]["text"], "<b>Rice ₹99</b>")

    def test_timeout_does_not_double_send_or_leak_token(self):
        with patch.object(app.requests, "post", side_effect=requests.Timeout("https://api.telegram.org/botfake/sendPhoto")) as api:
            with self.assertRaises(RuntimeError) as error:
                self.send(image_url="https://cdn.example.com/photo.jpg")
        api.assert_called_once()
        self.assertNotIn("botfake", str(error.exception))

    def test_rate_limit_or_server_error_no_fallback(self):
        for status in (429, 500):
            with self.subTest(status=status), patch.object(app.requests, "post", return_value=self.response(status)) as api:
                with self.assertRaises(RuntimeError):
                    self.send(image_url="https://cdn.example.com/photo.jpg")
                api.assert_called_once()

    def test_long_caption_is_safe_and_retains_source(self):
        post = DealPost("a/1", "a", "Cake <fresh> & tasty 😀 " * 150, "https://t.me/a/1", "https://example.com/offer", datetime.now(timezone.utc))
        caption = app.render_photo_caption(post, "Food & snacks")
        self.assertLessEqual(len(caption.encode("utf-16-le")) // 2, 1024)
        self.assertIn("&lt;fresh&gt;", caption)
        self.assertIn("&amp;", caption)
        self.assertIn('href="https://t.me/a/1"', caption)
        self.assertIn("Original post", BeautifulSoup(caption, "html.parser").get_text())
        self.assertIn("Posted:", caption)

    def test_long_caption_argument_falls_back_to_text(self):
        with patch.object(app.requests, "post", return_value=self.response()) as api:
            self.send(image_url="https://cdn.example.com/photo.jpg", photo_caption="x" * 1025)
        api.assert_called_once()
        self.assertTrue(api.call_args.args[0].endswith("/sendMessage"))

    def test_matching_image_delivered_once_and_saved(self):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                Path("config.json").write_text(json.dumps({"channels": ["a"]}))
                post = DealPost("a/1", "a", "Rice ₹99", "https://t.me/a/1", None, datetime.now(timezone.utc), "https://cdn.example.com/deal.jpg")
                with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake", "TELEGRAM_CHAT_ID": "123", "QUICKLOOT_STATE_BACKEND": "local"}), patch.object(app, "fetch_channel", return_value=[post]), patch.object(app, "send_telegram") as send, patch.object(app.time, "sleep"), patch("sys.argv", ["quickloot"]):
                    app.save_state({"version": 1, "initialized": True, "seen": {}, "sent_hashes": {}})
                    self.assertEqual(app.main(), 0)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.kwargs["image_url"], post.image_url)
                    self.assertIn("Rice ₹99", send.call_args.kwargs["photo_caption"])
                    self.assertIn(post.post_id, app.load_state()["seen"])
                    self.assertEqual(app.main(), 0)
                    send.assert_called_once()
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
