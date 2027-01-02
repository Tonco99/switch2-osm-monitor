import copy
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
import local_runner as runner
import monitor as m
import pianificatore as plan
import raccolta as r
from storage import TrackerDB

PAGE = (
    "<span id=productTitle>{title}</span>{geo}"
    "<div id=corePrice_feature_div>{price}</div>"
    "{details}"
    "{seller}"
    "{buybox}"
)

PRODUCT = {
    "id": "switch",
    "name": "Nintendo Switch 2",
    "min": 300,
    "min_manual": True,
    "include": ["switch 2"],
    "exclude": [],
    "stores": ["IT"],
    "soglie": {"base": [450, 470]},
    "labels": {
        "solo": "Solo console",
        "bundle": "Bundle",
        "rules": {
            "batteria": {
                "ok": "OSM verificata",
                "probabile": "OSM probabile",
                "no": "BEE esclusa",
                "n.d.": "Non verificata",
            }
        },
    },
    "regole": {
        "batteria": {
            "mode": "on",
            "trust_saved": True,
            "match": ["batteria rimovibile", "batterie remplaçable", "osm", "bee-001 (-01)"],
            "reject": ["modello bee", "0045496321444"],
        }
    },
    "asins_by_store": {"IT": ["B0HCPTNRZJ"]},
    "ignored_asins": [],
}

PS5_PRODUCT = {
    "id": "ps5",
    "name": "PlayStation 5",
    "min": 200,
    "min_manual": True,
    "include": ["ps5|playstation 5"],
    "exclude": ["disc drive", "videogiochi"],
    "stores": ["IT"],
    "soglie": {"base": [500, 540], "digital": [450, 480], "pro": [850, 890]},
    "regole": {},
    "asins_by_store": {"IT": []},
    "ignored_asins": [],
}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = r.fetch_html_with_retry
        self._orig_sess = r.create_italian_shipping_session
        self._orig_new_sess = r._new_http_session
        self._orig_keepa = r.fetch_keepa_prices
        self._orig_ocr = r.fetch_keepa_chart_ocr
        self._orig_sleep = m.time.sleep
        self._orig_shuffle = m.random.shuffle
        self._orig_products = m.PRODUCTS_FILE
        self._orig_data = m.DATA_FILE
        m.random.shuffle = lambda seq: None
        r.reset_keepa_ocr_breaker()

    def tearDown(self):
        r.fetch_html_with_retry = self._orig_fetch
        r.create_italian_shipping_session = self._orig_sess
        r._new_http_session = self._orig_new_sess
        r.fetch_keepa_prices = self._orig_keepa
        r.fetch_keepa_chart_ocr = self._orig_ocr
        m.time.sleep = self._orig_sleep
        m.random.shuffle = self._orig_shuffle
        m.PRODUCTS_FILE = self._orig_products
        m.DATA_FILE = self._orig_data
        r.reset_keepa_ocr_breaker()

    def _new_db(self, tmpdir: str) -> TrackerDB:
        return TrackerDB(os.path.join(tmpdir, "tracker.db"))

    def _run_check(
        self,
        title="Nintendo Switch 2",
        geo="<div id=glow-ingress-block>Italia</div>",
        price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
        details="",
        seller="<a id=sellerProfileTriggerId>Amazon</a>",
        buybox="<input id=add-to-cart-button>",
        prod=None,
        asin="B0HCPTNRZJ",
        store="IT",
    ):
        html = PAGE.format(
            title=title, geo=geo, price=price, details=details, seller=seller, buybox=buybox
        )
        r.fetch_html_with_retry = lambda s, u, referer=None: html
        return m.check(
            None,
            store,
            prod or copy.deepcopy(PRODUCT),
            asin,
            defaults={"bundle_keywords": ["mario kart", "sports", "zelda"]},
        )

    def test_italian_price_alerts_without_vat_alteration(self):
        res = self._run_check()
        self.assertEqual(res["price"], 449.99)
        self.assertEqual(res["price_status"], "confirmed")
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])
        self.assertNotIn("vat_excluded", res)

        res_foreign = self._run_check(
            geo="<div id=glow-ingress-block>Livrer en France</div>",
            price='<span class="a-price"><span class=a-offscreen>360,00 €</span></span>',
            store="FR",
        )
        self.assertEqual(res_foreign["price"], 360.0)
        self.assertEqual(res_foreign["price_status"], "confirmed")
        self.assertTrue(res_foreign["alert"])

    def test_save_with_used_box_does_not_mark_new_item_as_used(self):
        res = self._run_check(
            buybox=(
                '<div id="buybox">'
                '<div id="newAccordionRow"><input id="add-to-cart-button"></div>'
                '<div id="usedAccordionRow">Risparmia con usato: 399,00 €</div>'
                "</div>"
            ),
        )
        self.assertEqual(res["condition"], "new")
        self.assertTrue(res["alert"])

    def test_amazon_warehouse_detected_as_used(self):
        res = self._run_check(
            seller='<div id="merchant-info">Venduto e spedito da Amazon Warehouse</div>',
            buybox="",
        )
        self.assertEqual(res["condition"], "used")
        self.assertFalse(res["alert"])

    def test_seller_name_extracted_for_third_party_fba_and_amazon(self):
        res_amz = self._run_check(seller="<a id=sellerProfileTriggerId>Amazon</a>")
        self.assertEqual(res_amz["seller_type"], "amazon")
        self.assertEqual(res_amz.get("seller_name"), "Amazon")

        res_fba = self._run_check(
            seller=(
                '<div id="merchant-info">Spedito da Amazon e venduto da '
                '<a id="sellerProfileTriggerId">GameLife Store</a>.</div>'
            ),
        )
        self.assertEqual(res_fba["seller_type"], "fba")
        self.assertEqual(res_fba.get("seller_name"), "GameLife Store")

        res_third = self._run_check(seller="<a id=sellerProfileTriggerId>Negozio Terzo</a>")
        self.assertEqual(res_third["seller_type"], "third")
        self.assertEqual(res_third.get("seller_name"), "Negozio Terzo")

    def test_store_caps_8_it_and_4_other(self):
        self.assertEqual(plan.store_cap("IT"), 8)
        self.assertEqual(plan.store_cap("FR"), 4)
        self.assertEqual(plan.store_cap("DE"), 4)
        self.assertEqual(plan.store_cap("ES"), 4)

        p = copy.deepcopy(PS5_PRODUCT)
        p["stores"] = ["IT", "FR", "DE", "ES"]
        p["pinned_asins"] = ["B0PINNED01"]
        p["asins_by_store"] = {
            "IT": [f"B0IT00000{i}" for i in range(10)],
            "FR": [f"B0FR00000{i}" for i in range(7)],
            "DE": [f"B0DE00000{i}" for i in range(6)],
            "ES": [f"B0ES00000{i}" for i in range(5)],
        }
        norm = m._ensure_product_store_asins(p, m.DEFAULT_STORES, m.DEFAULT_SETTINGS)
        self.assertEqual(len(norm["IT"]), 8)
        self.assertEqual(len(norm["FR"]), 4)
        self.assertEqual(len(norm["DE"]), 4)
        self.assertEqual(len(norm["ES"]), 4)
        for st in ("IT", "FR", "DE", "ES"):
            self.assertIn("B0PINNED01", norm[st])

    def test_store_specific_pinned_asin_does_not_leak_to_other_stores(self):
        p = copy.deepcopy(PS5_PRODUCT)
        p["stores"] = ["IT", "FR", "DE", "ES"]
        p["pinned_asins"] = ["B0ONLYIT01"]
        p["asins_by_store"] = {
            "IT": ["B0ONLYIT01", "B0IT000002"],
            "FR": ["B0FR000001"],
            "DE": ["B0DE000001"],
            "ES": ["B0ES000001"],
        }
        norm = m._ensure_product_store_asins(p, m.DEFAULT_STORES, m.DEFAULT_SETTINGS)
        self.assertIn("B0ONLYIT01", norm["IT"])
        self.assertNotIn("B0ONLYIT01", norm["FR"])
        self.assertNotIn("B0ONLYIT01", norm["DE"])
        self.assertNotIn("B0ONLYIT01", norm["ES"])

    def test_sqlite_storage_migration_and_gc_orphans(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_path = os.path.join(tmpdir, "bot_state.json")
            with open(legacy_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "prev_prices": {"switch_IT_B0HCPTNRZJ": 449.99, "switch_IT_B0EVICTED1": 430.0},
                        "asin_stats": {
                            "switch_IT_B0HCPTNRZJ": {"last_attempt": 100.0, "no_price": 0},
                            "switch_IT_B0EVICTED1": {"last_attempt": 100.0, "no_price": 2},
                        },
                        "last_discovery": {"switch_IT": 500.0, "old_IT": 400.0},
                    },
                    f,
                )

            with self._new_db(tmpdir) as db:
                db.migrate_from_legacy_json(legacy_path)
                self.assertEqual(db.get_prev_price("switch_IT_B0HCPTNRZJ"), 449.99)
                self.assertEqual(db.get_prev_price("switch_IT_B0EVICTED1"), 430.0)
                self.assertEqual(db.get_last_discovery("switch_IT"), 500.0)

                db.gc_orphans({"switch_IT_B0HCPTNRZJ"}, {"switch_IT"})
                self.assertEqual(db.get_prev_price("switch_IT_B0HCPTNRZJ"), 449.99)
                self.assertIsNone(db.get_prev_price("switch_IT_B0EVICTED1"))
                self.assertNotIn("switch_IT_B0EVICTED1", db.get_all_asin_stats())
                self.assertEqual(db.get_last_discovery("old_IT"), 0.0)

    def test_discovery_store_isolation_and_dead_slot_replacement(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT", "FR"]
            p["asins_by_store"] = {
                "IT": [f"B0ITDEAD0{i}" for i in range(8)],
                "FR": [],
            }
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            now_ts = time.time()
            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_FR", 9999999999.0)
                for i in range(8):
                    db.upsert_asin_stat(f"ps5_IT_B0ITDEAD0{i}", now_ts - 60, 2)

                data = {}
                checked_urls = []
                search_html = """
                <div data-component-type="s-search-result" data-asin="B0NEWVALID">
                    <h2>Sony PlayStation 5 Console</h2>
                    <span class="a-price"><span class="a-offscreen">499,00 €</span></span>
                </div>
                """

                def fake_fetch(s, u, referer=None):
                    checked_urls.append(u)
                    if "/s?" in u:
                        if "amazon.it" in u:
                            return search_html
                        return "<html><body>" + ("x" * 4500) + "</body></html>"
                    return PAGE.format(
                        title="Sony PlayStation 5 Console",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>',
                        details="",
                        seller="<a id=sellerProfileTriggerId>Amazon</a>",
                        buybox="<input id=add-to-cart-button>",
                    )

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                changed = m.scan(cfg, db, data)
                self.assertTrue(changed)
                merged = m.load_json(prod_path, {})
                by_store = merged["products"][0]["asins_by_store"]
                self.assertIn("B0NEWVALID", by_store["IT"])
                self.assertEqual(len(by_store["IT"]), 8)
                self.assertEqual(by_store["FR"], [])
                self.assertFalse(any("amazon.fr" in u and "B0NEWVALID" in u for u in checked_urls))
                self.assertEqual(len(data["discovered_asins"]), 1)
                self.assertEqual(data["discovered_asins"][0]["asin"], "B0NEWVALID")

    def test_scan_persists_seller_name_and_scan_metadata_in_data_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"summary": True}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("switch_IT", 9999999999.0)
                data = {}

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                    title="Nintendo Switch 2",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                    details="",
                    seller=(
                        '<div id="merchant-info">Spedito da Amazon e venduto da '
                        '<a id="sellerProfileTriggerId">MarioShop IT</a>.</div>'
                    ),
                    buybox="<input id=add-to-cart-button>",
                )
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertEqual(len(data["items"]), 1)
                self.assertEqual(data["items"][0]["seller_type"], "fba")
                self.assertEqual(data["items"][0].get("seller_name"), "MarioShop IT")
                self.assertTrue(data.get("scan_id"))
                self.assertTrue(data.get("summary_enabled"))
                self.assertFalse(data.get("watchdog_active"))

    def test_net_error_classification_in_raccolta(self):
        class BrokenSess:
            def __init__(self):
                self.telemetry = r.new_telemetry()

            def get(self, url, headers=None, timeout=None):
                raise r.requests.Timeout("timeout simulato")

        with patch.object(r.time, "sleep", lambda sec: None):
            esito_err = r.check_esito(
                BrokenSess(),
                "DE",
                copy.deepcopy(PRODUCT),
                "B0HCPTNRZJ",
                m.DEFAULT_STORES,
                {},
            )
        self.assertEqual(esito_err.kind, r.ESITO_NET_ERROR)

    def test_fair_round_robin_and_store_block_isolation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            ps5 = copy.deepcopy(PS5_PRODUCT)
            ps5["stores"] = ["IT"]
            ps5["asins_by_store"] = {"IT": ["B000000001", "B000000002", "B000000003"]}

            sw = copy.deepcopy(PRODUCT)
            sw["stores"] = ["IT", "DE", "FR"]
            sw["asins_by_store"] = {
                "IT": ["B0HCPTNRZJ", "B0HCPTNRZ2"],
                "DE": ["B0HCPTNRZJ", "B0HCPTNRZ2"],
                "FR": ["B0HCPTNRZJ", "B0HCPTNRZ2"],
            }

            decoder = {
                "id": "decoder",
                "name": "Decoder DVB-T2",
                "min": 20,
                "include": ["decoder"],
                "exclude": [],
                "stores": ["IT"],
                "soglie": {"base": [40, 40]},
                "regole": {},
                "asins_by_store": {"IT": []},
                "ignored_asins": [],
            }

            cfg = {"settings": {"summary": False}, "products": [ps5, sw, decoder]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                for k in ("ps5_IT", "switch_IT", "switch_DE", "switch_FR"):
                    db.set_last_discovery(k, 9999999999.0)
                data = {}
                calls = []

                def fake_session(store, domain, lang=None):
                    return (None, store in ("IT", "DE"))

                def fake_fetch(s, u, referer=None):
                    calls.append(u)
                    if "amazon.fr" in u:
                        return None
                    if "amazon.de" in u:
                        return PAGE.format(
                            title="Nintendo Switch 2",
                            geo="<div id=glow-ingress-block>Italia</div>",
                            price="",
                            details="",
                            seller="",
                            buybox="",
                        )
                    if "/s?" in u:
                        return "<html><body>" + ("x" * 4500) + "</body></html>"
                    if "B0HCPTNRZJ" in u:
                        return PAGE.format(
                            title="Nintendo Switch 2",
                            geo="<div id=glow-ingress-block>Italia</div>",
                            price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                            details="",
                            seller="<a id=sellerProfileTriggerId>Amazon</a>",
                            buybox="<input id=add-to-cart-button>",
                        )
                    return PAGE.format(
                        title="PlayStation 5",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price="",
                        details="",
                        seller="",
                        buybox="",
                    )

                r.create_italian_shipping_session = fake_session
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertTrue(any("B0HCPTNRZJ" in u and "amazon.it" in u for u in calls))
                self.assertTrue(any("/s?k=Decoder" in u for u in calls))
                metrics = data.get("store_metrics", {})
                self.assertEqual(metrics["IT"]["status"], "ok")
                self.assertEqual(metrics["DE"]["status"], "ok")
                self.assertEqual(metrics["DE"]["priced"], 0)
                self.assertEqual(metrics["FR"]["status"], "blocked")
                self.assertFalse(data.get("watchdog_active"))

    def test_store_status_partial_when_blocks_occur_after_successful_reads(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B000000001", "B000000002", "B000000003"]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_IT", 9999999999.0)
                data = {}

                def fake_fetch(s, u, referer=None):
                    if "B000000001" in u:
                        return PAGE.format(
                            title="PlayStation 5",
                            geo="<div id=glow-ingress-block>Italia</div>",
                            price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>',
                            details="",
                            seller="<a id=sellerProfileTriggerId>Amazon</a>",
                            buybox="<input id=add-to-cart-button>",
                        )
                    return None

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertEqual(data["store_status"]["IT"], "partial")
                self.assertEqual(data["store_metrics"]["IT"]["status"], "partial")
                self.assertEqual(data["store_metrics"]["IT"]["read"], 1)
                self.assertEqual(data["store_metrics"]["IT"]["blocks"], 2)

    def test_global_ip_watchdog_activates_when_all_stores_blocked(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT", "DE"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"], "DE": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"summary": True}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("switch_IT", 9999999999.0)
                db.set_last_discovery("switch_DE", 9999999999.0)
                data = {}

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, False)
                r.fetch_html_with_retry = lambda s, u, referer=None: None
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertTrue(data["watchdog_active"])
                block_until = float(db.get_meta("global_block_until", "0"))
                self.assertGreater(block_until, time.time() + 5 * 3600)

    def test_asin_cooldown_6h_and_pinned_immunity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins_by_store"] = {"DE": ["B000000001", "B0PINNED01"]}
            p["pinned_asins"] = ["B0PINNED01"]
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            now_ts = time.time()
            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_DE", 9999999999.0)
                db.upsert_asin_stat("ps5_DE_B000000001", now_ts - 60, 2)
                db.upsert_asin_stat("ps5_DE_B0PINNED01", now_ts - 60, 2)

                data = {
                    "items": [
                        {
                            "product": "ps5",
                            "store": "DE",
                            "asin": "B000000001",
                            "title": "PlayStation 5",
                            "price": 499.0,
                            "price_status": "confirmed",
                            "target": 500.0,
                            "condition": "new",
                            "seller_type": "amazon",
                            "checked_at": "2099-01-01 00:00 UTC",
                        }
                    ]
                }
                calls = []

                def fake_fetch(s, u, referer=None):
                    calls.append(u)
                    return PAGE.format(
                        title="PlayStation 5",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price="",
                        details="",
                        seller="",
                        buybox="",
                    )

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                dp_calls = [u for u in calls if "/dp/" in u]
                self.assertEqual(len(dp_calls), 1)
                self.assertIn("B0PINNED01", dp_calls[0])
                self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 1)

                by_asin = {x["asin"]: x for x in data["items"]}
                self.assertNotIn("B000000001", by_asin)
                self.assertIn("B0PINNED01", by_asin)
                self.assertEqual(db.get_all_asin_stats()["ps5_DE_B0PINNED01"]["no_price"], 3)

            e1 = {"last_attempt": 1000.0, "no_price": 1}
            self.assertFalse(plan.is_in_cooldown(e1, 1000.0 + 60))

            e2 = {"last_attempt": 1000.0, "no_price": 2}
            self.assertTrue(plan.is_in_cooldown(e2, 1000.0 + 5 * 3600))
            self.assertFalse(plan.is_in_cooldown(e2, 1000.0 + plan.COOLDOWN_NO_PRICE_SEC + 1))
            self.assertFalse(plan.is_in_cooldown(e2, 1000.0 + 60, is_pinned=True))

    def test_second_empty_read_hides_asin_and_skips_ocr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins_by_store"] = {"DE": ["B000000001"]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_DE", 9999999999.0)
                data = {}
                ocr_calls = []

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                    title="PlayStation 5",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price="",
                    details="",
                    seller="",
                    buybox="",
                )
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: ocr_calls.append(asin) or 499.0
                m.time.sleep = lambda sec: None

                # 1ª lettura vuota: resta visibile (con riferimento OCR) e no_price=1
                m.scan(cfg, db, data)
                self.assertEqual(db.get_all_asin_stats()["ps5_DE_B000000001"]["no_price"], 1)
                self.assertEqual(len(data["items"]), 1)
                self.assertEqual(ocr_calls, ["B000000001"])
                self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 0)

                # 2ª lettura vuota consecutiva: entra in pausa 6 ore, sparisce da items e non chiama OCR
                ocr_calls.clear()
                m.scan(cfg, db, data)
                self.assertEqual(db.get_all_asin_stats()["ps5_DE_B000000001"]["no_price"], 2)
                self.assertEqual(data["items"], [])
                self.assertEqual(ocr_calls, [])
                self.assertIsNone(db.get_prev_price("ps5_DE_B000000001"))
                self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 1)

                # 3° giro durante le 6 ore di pausa: resta nascosto e non genera placeholder
                m.scan(cfg, db, data)
                self.assertEqual(data["items"], [])
                self.assertEqual(ocr_calls, [])
                self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 1)

    def test_pianificatore_round_robin_and_oldest_attempt_first(self):
        p1 = {
            "id": "ps5",
            "name": "PlayStation 5",
            "stores": ["IT"],
            "asins_by_store": {"IT": ["B0OLDEST01", "B0NEWEST02", "B0PINNED03"]},
            "pinned_asins": ["B0PINNED03"],
            "ignored_asins": [],
        }
        p2 = {
            "id": "switch",
            "name": "Nintendo Switch 2",
            "stores": ["IT"],
            "asins_by_store": {"IT": ["B0SWITCH01"]},
            "pinned_asins": [],
            "ignored_asins": [],
        }
        asin_stats = {
            "ps5_IT_B0OLDEST01": {"last_attempt": 100.0, "no_price": 0},
            "ps5_IT_B0NEWEST02": {"last_attempt": 500.0, "no_price": 0},
            "ps5_IT_B0PINNED03": {"last_attempt": 900.0, "no_price": 0},
            "switch_IT_B0SWITCH01": {"last_attempt": 200.0, "no_price": 0},
        }
        last_disc = {"ps5_IT": 9999999999.0, "switch_IT": 9999999999.0}

        res = plan.build_plan(
            [p1, p2],
            {"IT": {"domain": "amazon.it"}},
            asin_stats,
            last_disc,
            now_ts=1000.0,
        )
        seq = [(j.product_id, j.asin) for j in res.jobs]
        self.assertEqual(
            seq,
            [
                ("ps5", "B0PINNED03"),
                ("switch", "B0SWITCH01"),
                ("ps5", "B0OLDEST01"),
                ("ps5", "B0NEWEST02"),
            ],
        )

    def test_twister_variant_asins_extraction_and_enqueue(self):
        twister_html = (
            PAGE.format(
                title="PlayStation 5 Standard",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>',
                details="",
                seller="<a id=sellerProfileTriggerId>Amazon</a>",
                buybox="<input id=add-to-cart-button>",
            )
            + '<script>var x = {"dimensionValuesDisplayData":{"B0DIGITAL1":["Digital"],"B0PRO99999":["Pro"]}};</script>'
        )
        extracted = r.extract_twister_asins(twister_html, current_asin="B0CLTBHXWQ")
        self.assertEqual(extracted, ["B0DIGITAL1", "B0PRO99999"])

        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0CLTBHXWQ"]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_IT", 9999999999.0)
                data = {}
                checked_urls = []

                def fake_fetch(s, u, referer=None):
                    checked_urls.append(u)
                    if "B0CLTBHXWQ" in u:
                        return twister_html
                    return PAGE.format(
                        title="PlayStation 5 Digital Edition",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price='<span class="a-price"><span class=a-offscreen>449,00 €</span></span>',
                        details="",
                        seller="<a id=sellerProfileTriggerId>Amazon</a>",
                        buybox="<input id=add-to-cart-button>",
                    )

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertTrue(any("B0DIGITAL1" in u for u in checked_urls))
                self.assertTrue(any("B0PRO99999" in u for u in checked_urls))
                merged = m.load_json(prod_path, {})
                it_asins = merged["products"][0]["asins_by_store"]["IT"]
                self.assertIn("B0DIGITAL1", it_asins)
                self.assertIn("B0PRO99999", it_asins)

    def test_or_synonyms_and_pro_variant_priority(self):
        self.assertTrue(m.title_ok("Console PS5 Slim 1TB", PS5_PRODUCT))
        self.assertTrue(m.title_ok("Sony PlayStation 5 Pro 2TB", PS5_PRODUCT))
        var, bundle, target = m.match_variant_and_bundle(
            PS5_PRODUCT, "Sony Playstation 5 PRO 2TB Digital, CUH-7021"
        )
        self.assertEqual(var, "pro")
        self.assertFalse(bundle)
        self.assertEqual(target, 850)

    def test_variant_matching_and_bundle_detection(self):
        self.assertFalse(m.title_ok("PlayStation 5 Disc Drive", PS5_PRODUCT))
        self.assertFalse(m.title_ok("Pacchetto Videogiochi PS5", PS5_PRODUCT))

        var_dig, bundle_dig, target_dig = m.match_variant_and_bundle(
            PS5_PRODUCT, "PlayStation 5 Digital Edition Console"
        )
        self.assertEqual(var_dig, "digital")
        self.assertFalse(bundle_dig)
        self.assertEqual(target_dig, 450)

        var_sw, bundle_sw, target_sw = m.match_variant_and_bundle(
            PRODUCT,
            "Nintendo Switch 2 + Mario Kart World",
            bundle_keywords=["mario kart", "zelda"],
        )
        self.assertEqual(var_sw, "base")
        self.assertTrue(bundle_sw)
        self.assertEqual(target_sw, 470)

    def test_find_everything_discovery_records_discovered_asins_in_data_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                data = {}
                search_html = """
                <div data-component-type="s-search-result" data-asin="B0DM8SFRJV">
                    <h2>Sony Playstation 5 PRO 2TB Digital, CUH-7021</h2>
                    <span class="a-price"><span class="a-offscreen">1.849,99 €</span></span>
                </div>
                """

                def fake_fetch(s, u, referer=None):
                    if "/s?" in u:
                        return search_html
                    return PAGE.format(
                        title="Sony Playstation 5 PRO 2TB Digital, CUH-7021",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price='<span class="a-price"><span class=a-offscreen>1.849,99 €</span></span>',
                        details="",
                        seller='<div id="merchant-info">Venduto da Terzi</div>',
                        buybox="<input id=add-to-cart-button>",
                    )

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = fake_fetch
                r.fetch_keepa_prices = lambda asins, kid: {}
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                merged = m.load_json(prod_path, {})
                self.assertIn("B0DM8SFRJV", merged["products"][0]["asins_by_store"]["IT"])
                self.assertEqual(len(data["discovered_asins"]), 1)
                self.assertEqual(data["discovered_asins"][0]["asin"], "B0DM8SFRJV")
                self.assertEqual(data["discovered_asins"][0]["variant"], "pro")

    def test_ocr_ceiling_independent_from_low_threshold(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            p["asins_by_store"] = {"IT": ["B0DM8SFRJV"]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("ps5_IT", 9999999999.0)
                data = {}
                captured_bounds = []

                def fake_ocr(asin, store, min_val=0.0, max_val=0.0):
                    captured_bounds.append((min_val, max_val))
                    return 1849.99

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                    title="Sony Playstation 5 PRO 2TB Digital",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price="",
                    details="",
                    seller="",
                    buybox="",
                )
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = fake_ocr
                m.time.sleep = lambda sec: None

                m.scan(cfg, db, data)
                self.assertEqual(captured_bounds, [(200.0, 5000.0)])
                self.assertEqual(data["items"][0]["price"], 1849.99)
                self.assertEqual(data["items"][0]["price_source"], "keepa_ocr")
                self.assertFalse(data["items"][0]["alert"])

    def test_not_found_and_waf_detection(self):
        r.fetch_html_with_retry = lambda s, u, referer=None: "NOT_FOUND"
        res = m.check(None, "FR", copy.deepcopy(PRODUCT), "B0HCPTNRZJ")
        self.assertEqual(res, "NOT_FOUND")
        self.assertTrue(r.is_bot_blocked("<script src='https://xx.awswaf.com/challenge.js'></script>"))

    def test_generic_captcha_word_not_blocked_without_specific_marker(self):
        valid_html = (
            "<html><body><span id='productTitle'>Nintendo Switch 2</span>"
            "<!-- optional captcha widget script -->" + ("x" * 4500) + "</body></html>"
        )
        self.assertFalse(r.is_bot_blocked(valid_html))
        self.assertTrue(r.is_bot_blocked("<form action='/errors/validateCaptcha'>Robot Check</form>"))

    def test_session_headers_keep_native_user_agent_and_warm_up_geo(self):
        captured_headers = []

        class DummyResp:
            status_code = 200
            text = "<html><span id='productTitle'>Nintendo Switch 2</span>" + ("a" * 4500) + "</html>"

        class DummySession:
            def __init__(self):
                self.headers = {"User-Agent": "ChromeImpersonated/131"}
                self.cookies = type("C", (), {"set": lambda *a, **k: None})()

            def get(self, url, headers=None, timeout=None):
                captured_headers.append(dict(headers or {}))
                return DummyResp()

            def post(self, url, data=None, headers=None, timeout=None):
                return DummyResp()

        with patch.object(r, "_new_http_session", return_value=DummySession()):
            sess, ok = r.create_italian_shipping_session("IT", "amazon.it")
            self.assertTrue(ok)
            self.assertEqual(len(captured_headers), 1)
            self.assertNotIn("Accept-Encoding", sess.headers)
            self.assertEqual(sess.headers["User-Agent"], "ChromeImpersonated/131")
            html = r.fetch_html_with_retry(sess, "https://www.amazon.it/dp/B0HCPTNRZJ")
            self.assertIsNotNone(html)
            self.assertNotIn("User-Agent", captured_headers[-1])

    def test_keepa_ocr_logs_warning_and_trips_breaker_on_403(self):
        class DummyGraphResp:
            def __init__(self, code):
                self.status_code = code
                self.content = b""

        dummy_pil = type("PIL", (), {"Image": object()})()
        dummy_tess = object()
        with patch.dict(
            sys.modules,
            {"PIL": dummy_pil, "PIL.Image": dummy_pil.Image, "pytesseract": dummy_tess},
        ):
            with patch.object(r.requests, "get", return_value=DummyGraphResp(503)):
                with self.assertLogs(r.logger, level="WARNING") as cm:
                    val = r.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT")
                    self.assertIsNone(val)
                    self.assertTrue(any("503" in line for line in cm.output))

            r.reset_keepa_ocr_breaker()
            with patch.object(r.requests, "get", return_value=DummyGraphResp(403)) as mock_get:
                self.assertIsNone(r.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT"))
                self.assertIsNone(r.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT"))
                self.assertEqual(mock_get.call_count, 1)

    def test_fallback_price_ignores_sponsored_and_checks_asin(self):
        sponsored_only = """
        <div id="sp_detail">{"asin":"B0OTHER999","priceAmount":399.99}</div>
        <div id="corePrice_feature_div"></div>
        """
        soup = BeautifulSoup(sponsored_only, "html.parser")
        self.assertIsNone(r.extract_fallback_price(soup, sponsored_only, expected_asin="B0HCPTNRZJ"))

        unscoped_outside_box = """
        <div id="otherWidget">{"priceAmount":389.99}</div>
        <div id="corePrice_feature_div"></div>
        """
        soup_unscoped = BeautifulSoup(unscoped_outside_box, "html.parser")
        self.assertIsNone(
            r.extract_fallback_price(soup_unscoped, unscoped_outside_box, expected_asin="B0HCPTNRZJ")
        )

        matching_box = """
        <div id="corePrice_feature_div">{"asin":"B0HCPTNRZJ","priceAmount":449.99}</div>
        """
        soup_ok = BeautifulSoup(matching_box, "html.parser")
        self.assertEqual(r.extract_fallback_price(soup_ok, matching_box, expected_asin="B0HCPTNRZJ"), 449.99)

    def test_back_in_stock_sets_was_unavailable_flag_in_data_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            data_path = os.path.join(tmpdir, "data.json")
            m.PRODUCTS_FILE = prod_path
            m.DATA_FILE = data_path

            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"summary": False}, "products": [p]}
            m.save_json(prod_path, cfg)

            with self._new_db(tmpdir) as db:
                db.set_last_discovery("switch_IT", 9999999999.0)
                db.set_prev_price("switch_IT_B0HCPTNRZJ", 449.99)
                data = {}

                r.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
                r.fetch_keepa_prices = lambda asins, kid: {}
                r.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: 445.0
                m.time.sleep = lambda sec: None

                no_offer_html = PAGE.format(
                    title="Nintendo Switch 2",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price="",
                    details="",
                    seller="",
                    buybox="",
                )
                r.fetch_html_with_retry = lambda s, u, referer=None: no_offer_html

                # 1ª lettura vuota: anti-flap preserva prev_price=449.99
                m.scan(cfg, db, data)
                self.assertEqual(db.get_prev_price("switch_IT_B0HCPTNRZJ"), 449.99)

                # 2ª lettura vuota consecutiva: conferma indisponibilità (prev_price=None) e pausa 6h
                m.scan(cfg, db, data)
                self.assertIsNone(db.get_prev_price("switch_IT_B0HCPTNRZJ"))

                # Simula scadenza cooldown prima del rientro in stock
                stat = db.get_all_asin_stats()["switch_IT_B0HCPTNRZJ"]
                db.upsert_asin_stat(
                    "switch_IT_B0HCPTNRZJ",
                    stat["last_attempt"] - (plan.COOLDOWN_NO_PRICE_SEC + 10),
                    stat["no_price"],
                )

                r.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                    title="Nintendo Switch 2",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )
                m.scan(cfg, db, data)
                self.assertEqual(db.get_prev_price("switch_IT_B0HCPTNRZJ"), 449.99)
                self.assertTrue(data["items"][0]["was_unavailable"])
                self.assertIsNone(data["items"][0]["prev_price"])
                self.assertTrue(data["items"][0]["alert"])

    def test_passive_runner_execute_cycle_handles_pending_commands_and_watchdog(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = pathlib.Path(tmpdir) / "products.json"
            data_path = pathlib.Path(tmpdir) / "data.json"
            db_path = os.path.join(tmpdir, "tracker.db")
            data_path.write_text("{}", encoding="utf-8")

            scan_calls = []
            push_calls = []

            def fake_scan(cfg, db, data, force_discover_pid=None):
                scan_calls.append(force_discover_pid)
                return True

            with patch.object(runner, "REPO_DIR", pathlib.Path(tmpdir)), \
                 patch.object(runner, "PRODUCTS_PATH", prod_path), \
                 patch.object(runner, "DATA_PATH", data_path), \
                 patch.object(runner, "git_pull_latest", return_value=True), \
                 patch.object(runner, "git_push_results", side_effect=lambda products_changed: push_calls.append(products_changed)), \
                 patch.object(runner, "TrackerDB", lambda: TrackerDB(db_path)), \
                 patch.object(m, "scan", side_effect=fake_scan):

                # 1. Watchdog IP attivo senza comandi pendenti -> salta scansione
                with TrackerDB(db_path) as db:
                    db.set_meta("global_block_until", str(time.time() + 3600))
                prod_path.write_text(json.dumps({"settings": {}, "products": []}), encoding="utf-8")
                runner.execute_cycle()
                self.assertEqual(scan_calls, [])

                # 2. Comando Telegram pending_discover -> bypassa il Watchdog e passa force_discover_pid
                prod_path.write_text(
                    json.dumps({"settings": {"pending_discover": "PS5"}, "products": []}),
                    encoding="utf-8",
                )
                runner.execute_cycle()
                self.assertEqual(scan_calls, ["ps5"])
                self.assertEqual(push_calls, [True])

    def test_docs_index_html_integrity_and_seller_name_wiring(self):
        index_path = pathlib.Path(__file__).parents[1] / "docs" / "index.html"
        if not index_path.exists():
            self.skipTest("docs/index.html non presente nel workspace")
        html = index_path.read_text(encoding="utf-8")
        soup = BeautifulSoup(html, "html.parser")
        dom_ids = {el.get("id") for el in soup.find_all(id=True)}

        referenced_ids = set(re.findall(r"\$\(\s*['\"]([a-zA-Z0-9_-]+)['\"]\s*\)", html))
        self.assertTrue(referenced_ids, "Nessun selettore $(id) trovato in docs/index.html")
        missing_ids = referenced_ids - dom_ids
        self.assertEqual(missing_ids, set(), f"ID mancanti nel DOM di docs/index.html: {missing_ids}")

        self.assertIn("formatSellerDisplay", html)
        self.assertIn("seller_name", html)
        self.assertIn("URL.revokeObjectURL", html)


if __name__ == "__main__":
    unittest.main()