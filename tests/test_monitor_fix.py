import copy
import os
import sys
import time
import unittest
from unittest.mock import patch

from test_monitor import PRODUCT, m


class FixMonitorTest(unittest.TestCase):
    def test_cron_tick_respects_4h_gate(self):
        env = {
            "GITHUB_EVENT_NAME": "repository_dispatch",
            "TELEGRAM_BOT_TOKEN": "t",
            "TELEGRAM_CHAT_ID": "1",
            "TELEGRAM_COMMAND_CHAT_ID": "1",
            "TELEGRAM_COMMAND_TEXT": "/scansiona",
            "TELEGRAM_COMMAND_SOURCE": "cron",
            "TELEGRAM_UPDATE_ID": "cron-1",
        }
        for age, expected in ((60 * 60, 0), (3 * 3600, 0), (4 * 3600, 1)):
            state = {"last_scan": time.time() - age}
            with patch.dict(os.environ, env), patch.object(m, "scan") as scan, patch.object(
                m, "save"
            ), patch.object(m, "load", side_effect=[{"products": []}, state, {"products": []}]):
                m.main()
            self.assertEqual(scan.call_count, expected, age)

    def test_proxy_only_for_amazon_it_pages(self):
        proxy = "https://api.scrape.do/?token=X&geoCode=it&url={url}"
        with patch.dict(os.environ, {"AMAZON_PROXY_URL": proxy}):
            out = m.r._apply_proxy_url("https://www.amazon.it/s?k=ps5+pro")
            self.assertTrue(out.endswith("url=https%3A%2F%2Fwww.amazon.it%2Fs%3Fk%3Dps5%2Bpro"))
            self.assertIn("api.scrape.do", m.r._apply_proxy_url("https://www.amazon.it/dp/B000000001"))
            for url in ("https://www.amazon.fr/dp/B000000001", "https://www.amazon.it/"):
                self.assertEqual(m.r._apply_proxy_url(url), url)

    def test_keepa_ocr_circuit_breaker(self):
        m.c.reset_keepa_ocr_breaker()
        self.addCleanup(m.c.reset_keepa_ocr_breaker)
        with patch.object(m.c.requests, "get") as get, patch.dict(
            sys.modules, {"pytesseract": unittest.mock.MagicMock()}
        ):
            get.return_value.status_code = 429
            m.c.fetch_keepa_chart_ocr("B000000001", "IT")
            m.c.fetch_keepa_chart_ocr("B000000002", "IT")
            self.assertEqual(get.call_count, 1)

    def test_stale_item_is_realigned(self):
        old = {
            "product": "switch",
            "store": "IT",
            "asin": "B0HCPTNRZJ",
            "title": "Nintendo Switch 2",
            "price": None,
            "target": 1,
            "variant": "digital",
            "condition": "new",
            "checked_at": m.datetime.now(m.timezone.utc).strftime(m.FMT),
        }
        rec = m._normalize_stale_item(old, m.DEFAULT_STORES, copy.deepcopy(PRODUCT))
        self.assertEqual((rec["target"], rec["variant"], rec["condition"]), (450, "base", "unknown"))

    def test_gc_state_drops_orphan_keys(self):
        state = {
            "prev_prices": {"switch_IT_B0HCPTNRZJ": 1, "old_IT_B000000001": 1},
            "query_idx": {"switch_IT": 0, "switch_DE": 0},
            "last_discovery": {"switch": 1, "old": 1},
        }
        m._gc_state(state, [PRODUCT], [])
        self.assertEqual(list(state["prev_prices"]), ["switch_IT_B0HCPTNRZJ"])
        self.assertEqual(list(state["query_idx"]), ["switch_IT"])
        self.assertEqual(list(state["last_discovery"]), ["switch"])

    def test_query_pipe_and_accents(self):
        self.assertEqual(m.r.clean_query("ricevitore|decoder humax"), "ricevitore humax")
        prod = {"include": ["tivusat"], "exclude": []}
        self.assertTrue(m.title_ok("Decoder Humax Tivùsat", prod))

    def test_search_reads_title_after_brand_heading(self):
        html = (
            "<div data-component-type='s-search-result' data-asin='B09M76KMSH'>"
            "<h2>Humax</h2><a><h2><span>HD-3801S2 Ricevitore satellitare TIVUSAT</span></h2></a></div>"
        )
        prod = {"name": "Decoder", "include": ["ricevitore|decoder", "humax", "tivusat|tivùsat"]}
        with patch.object(m.c, "fetch_html_with_retry", lambda s, u, referer=None: html):
            self.assertEqual(m.search(None, "amazon.it", prod), ["B09M76KMSH"])
