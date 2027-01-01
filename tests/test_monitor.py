import copy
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
import amazon as amz
import monitor as m
import pianificatore as plan
import raccolta as r

PAGE = (
    "<span id=productTitle>{title}</span>{geo}"
    "<div id=corePrice_feature_div>{price}</div>"
    "{details}"
    "{seller}"
    "{buybox}"
)
VAT_INCL_TAG = '<div id="taxInclusiveMessage">I prezzi includono l\'IVA.</div>'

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
        self._orig_fetch = m.c.fetch_html_with_retry
        self._orig_sess = m.c.create_italian_shipping_session
        self._orig_keepa = m.c.fetch_keepa_prices
        self._orig_ocr = m.c.fetch_keepa_chart_ocr
        self._orig_r_fetch = r.fetch_html_with_retry
        self._orig_r_sess = r._new_http_session
        self._orig_tg = m.telegram
        self._orig_sleep = m.time.sleep
        self._orig_shuffle = m.random.shuffle
        self._orig_products = m.PRODUCTS
        self._orig_state = m.STATE
        self._orig_data = m.DATA
        m.random.shuffle = lambda seq: None
        r.set_proxy_enabled(True)
        amz.reset_keepa_ocr_breaker()

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch
        m.c.create_italian_shipping_session = self._orig_sess
        m.c.fetch_keepa_prices = self._orig_keepa
        m.c.fetch_keepa_chart_ocr = self._orig_ocr
        r.fetch_html_with_retry = self._orig_r_fetch
        r._new_http_session = self._orig_r_sess
        m.telegram = self._orig_tg
        m.time.sleep = self._orig_sleep
        m.random.shuffle = self._orig_shuffle
        m.PRODUCTS = self._orig_products
        m.STATE = self._orig_state
        m.DATA = self._orig_data
        r.set_proxy_enabled(True)
        amz.reset_keepa_ocr_breaker()
        for k in (
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "AMAZON_PROXY_URL",
            "ACTION",
            "TARGET_PID",
            "TRIGGER_SOURCE",
            "GITHUB_EVENT_NAME",
        ):
            os.environ.pop(k, None)

    def _run_check(
        self,
        title="Nintendo Switch 2",
        geo="<div id=glow-ingress-block>Italia</div>",
        price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>' + VAT_INCL_TAG,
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
        m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: html
        return m.check(
            None,
            store,
            prod or copy.deepcopy(PRODUCT),
            asin,
            defaults={"bundle_keywords": ["mario kart", "sports", "zelda"]},
        )

    def test_italian_price_alerts(self):
        res = self._run_check()
        self.assertEqual(res["price"], 449.99)
        self.assertEqual(res["price_status"], "confirmed")
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])

    def test_dom_net_price_is_promoted_with_vat(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>368,84 €</span></span>',
            store="IT",
        )
        self.assertEqual(res["price"], 449.98)
        self.assertEqual(res["price_status"], "confirmed")
        self.assertEqual(res["net_price"], 368.84)
        self.assertTrue(res["vat_excluded"])
        self.assertTrue(res["alert"])

    def test_us_ip_italian_delivery_amazon_vs_third_party_vat(self):
        # Consegna USA senza dicitura IVA: il prezzo esposto è netto -> aggiunge IVA 22%
        res_us = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>392,62 €</span></span>',
            seller="<a id=sellerProfileTriggerId>Amazon</a>",
            store="IT",
        )
        self.assertEqual(res_us["price"], 479.0)
        self.assertEqual(res_us["net_price"], 392.62)
        self.assertTrue(res_us["vat_excluded"])
        self.assertFalse(res_us["alert"])

        # Consegna Italia: il prezzo esposto è già lordo sia per Amazon sia per venditori terzi
        for seller_html in (
            "<a id=sellerProfileTriggerId>Amazon</a>",
            "<a id=sellerProfileTriggerId>Negozio Terzo</a>",
        ):
            res_it = self._run_check(
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>449,00 €</span></span>',
                seller=seller_html,
                store="IT",
            )
            self.assertEqual(res_it["price"], 449.0)
            self.assertIsNone(res_it["net_price"])
            self.assertFalse(res_it["vat_excluded"])
            self.assertTrue(res_it["alert"])

    def test_explicit_vat_included_prevents_double_vat(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>538,90 €</span></span>'
            '<div id="taxInclusiveMessage">I prezzi includono l\'IVA.</div>',
            store="IT",
        )
        self.assertEqual(res["price"], 538.90)
        self.assertIsNone(res["net_price"])
        self.assertFalse(res["vat_excluded"])

    def test_foreign_round_price_360_not_treated_as_vat_included(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Livrer en France</div>",
            price='<span class="a-price"><span class=a-offscreen>360,00 €</span></span>',
            store="FR",
        )
        self.assertEqual(res["price"], 432.0)
        self.assertEqual(res["net_price"], 360.0)
        self.assertEqual(res["price_status"], "confirmed")
        self.assertTrue(res["vat_excluded"])

    def test_es_us_delivery_net_price_with_spurious_or_inconsistent_vat_marker(self):
        # 1. Dicitura IVA fuori dai nodi prezzo (es. in #apex_desktop) ignorata e IVA 21% applicata
        res_apex = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>437,19 €</span></span>',
            buybox='<div id="apex_desktop">Todos los precios incluyen el IVA.</div><input id=add-to-cart-button>',
            store="ES",
        )
        self.assertEqual(res_apex["price"], 529.0)
        self.assertEqual(res_apex["net_price"], 437.19)
        self.assertTrue(res_apex["vat_excluded"])

        # 2. Su ES con consegna USA, prezzo netto (.19) con "IVA incluido" nel box prezzo viene ivato al 21%
        res_es_net = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>437,19 €</span></span>'
            '<div id="taxInclusiveMessage">Los precios incluyen el IVA.</div>',
            store="ES",
        )
        self.assertEqual(res_es_net["price"], 529.0)
        self.assertEqual(res_es_net["net_price"], 437.19)
        self.assertTrue(res_es_net["vat_excluded"])

        # 3. Su ES con consegna USA, prezzo già lordo (.00) con "IVA incluido" non viene doppiamente ivato
        res_es_gross = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>529,00 €</span></span>'
            '<div id="taxInclusiveMessage">Los precios incluyen el IVA.</div>',
            store="ES",
        )
        self.assertEqual(res_es_gross["price"], 529.0)
        self.assertIsNone(res_es_gross["net_price"])
        self.assertFalse(res_es_gross["vat_excluded"])

        # 4. Su FR con consegna USA e "TVA incluse" esplicita, il prezzo resta invariato
        res_fr = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>476,16 €</span></span>'
            '<div id="taxInclusiveMessage">Tous les prix incluent la TVA.</div>',
            store="FR",
        )
        self.assertEqual(res_fr["price"], 476.16)
        self.assertIsNone(res_fr["net_price"])
        self.assertFalse(res_fr["vat_excluded"])

    def test_save_with_used_box_does_not_mark_new_item_as_used(self):
        res = self._run_check(
            buybox=(
                '<div id="buybox">'
                '<div id="newAccordionRow"><input id="add-to-cart-button"></div>'
                '<div id="usedAccordionRow">Risparmia con usato: 399,00 €</div>'
                '</div>'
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
        res_amz = self._run_check(
            seller="<a id=sellerProfileTriggerId>Amazon</a>",
        )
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

        res_third = self._run_check(
            seller="<a id=sellerProfileTriggerId>Negozio Terzo</a>",
        )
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

    def test_discovery_store_isolation_and_dead_slot_replacement(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT", "FR"]
            p["asins_by_store"] = {
                "IT": [f"B0ITDEAD0{i}" for i in range(8)],
                "FR": [],
            }
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)

            now_ts = time.time()
            # Tutti gli 8 slot IT sono occupati da ASIN senza buybox (no_price=2)
            state = {
                "last_discovery": {"ps5_FR": 9999999999.0},
                "asin_stats": {
                    f"ps5_IT_B0ITDEAD0{i}": {"last_attempt": now_ts - 60, "no_price": 2}
                    for i in range(8)
                },
            }
            data = {}
            checked_urls = []

            search_html = """
            <div data-component-type="s-search-result" data-asin="B0NEWVALID">
                <h2>Sony PlayStation 5 Console</h2>
                <span class="a-price"><span class="a-offscreen">499,00 €</span></span>
            </div>
            """

            def fake_fetch(s, u, referer=None, use_proxy=False):
                checked_urls.append(u)
                if "/s?" in u:
                    if "amazon.it" in u:
                        return search_html
                    return "<html><body>" + ("x" * 4500) + "</body></html>"
                return PAGE.format(
                    title="Sony PlayStation 5 Console",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>' + VAT_INCL_TAG,
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            merged = m.load(prod_path, {})
            by_store = merged["products"][0]["asins_by_store"]
            # Il nuovo ASIN valido sostituisce uno slot morto su IT ma NON viene copiato su FR
            self.assertIn("B0NEWVALID", by_store["IT"])
            self.assertEqual(len(by_store["IT"]), 8)
            self.assertEqual(by_store["FR"], [])
            self.assertFalse(any("amazon.fr" in u and "B0NEWVALID" in u for u in checked_urls))

    def test_scan_persists_seller_name_in_data_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"switch_IT": 9999999999.0}}
            data = {}

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>' + VAT_INCL_TAG,
                details="",
                seller=(
                    '<div id="merchant-info">Spedito da Amazon e venduto da '
                    '<a id="sellerProfileTriggerId">MarioShop IT</a>.</div>'
                ),
                buybox="<input id=add-to-cart-button>",
            )
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            self.assertEqual(len(data["items"]), 1)
            self.assertEqual(data["items"][0]["seller_type"], "fba")
            self.assertEqual(data["items"][0].get("seller_name"), "MarioShop IT")

    def test_gc_state_purges_evicted_asin_and_history_avoids_vat_spike(self):
        # 1. Evita falso rincaro in history quando passa da prezzo netto a prezzo ivato
        prev_item = {
            "price": 368.84,
            "price_status": "confirmed",
            "vat_excluded": False,
            "history": [{"t": "2026-12-26 10:00 UTC", "p": 368.84}],
        }
        cur_item = {
            "price": 449.98,
            "net_price": 368.84,
            "price_status": "confirmed",
            "vat_excluded": True,
            "checked_at": "2026-12-27 10:00 UTC",
        }
        m._update_item_history(cur_item, prev_item)
        self.assertEqual(cur_item["history"], [{"t": "2026-12-27 10:00 UTC", "p": 449.98}])

        # 2. _gc_state elimina le chiavi orfane di ASIN rimossi da asins_by_store anche se erano in old items
        p = copy.deepcopy(PRODUCT)
        p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
        state = {
            "prev_prices": {"switch_IT_B0HCPTNRZJ": 449.99, "switch_IT_B0EVICTED1": 430.0},
            "asin_stats": {
                "switch_IT_B0HCPTNRZJ": {"last_attempt": 100.0, "no_price": 0},
                "switch_IT_B0EVICTED1": {"last_attempt": 100.0, "no_price": 2},
            },
            "alerted": {"switch_IT_B0EVICTED1": 430.0},
        }
        stale_items = [
            {"product": "switch", "store": "IT", "asin": "B0HCPTNRZJ"},
            {"product": "switch", "store": "IT", "asin": "B0EVICTED1"},
        ]
        m._gc_state(state, [p], stale_items)
        self.assertIn("switch_IT_B0HCPTNRZJ", state["prev_prices"])
        self.assertNotIn("switch_IT_B0EVICTED1", state["prev_prices"])
        self.assertNotIn("switch_IT_B0EVICTED1", state["asin_stats"])
        self.assertNotIn("switch_IT_B0EVICTED1", state["alerted"])

    def test_amazon_wrapper_preserves_proxy_calls_and_net_error_classification(self):
        os.environ["AMAZON_PROXY_URL"] = "https://proxy.example.invalid/?url="

        class DummyResp:
            status_code = 200
            text = (
                PAGE.format(
                    title="Nintendo Switch 2",
                    geo="<div id=glow-ingress-block>Milano 20100</div>",
                    price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )
                + (" " * 4500)
            )

        class DummySess:
            def __init__(self):
                self.telemetry = r.new_telemetry()

            def get(self, url, headers=None, timeout=None):
                return DummyResp()

        esito = amz.check_esito(
            DummySess(),
            "IT",
            copy.deepcopy(PRODUCT),
            "B0HCPTNRZJ",
            m.DEFAULT_STORES,
            {},
            use_proxy=True,
        )
        self.assertEqual(esito.kind, r.ESITO_PRICED)
        self.assertEqual(esito.proxy_calls, 1)

        class BrokenSess:
            def __init__(self):
                self.telemetry = r.new_telemetry()

            def get(self, url, headers=None, timeout=None):
                raise r.requests.Timeout("timeout simulato")

        with patch.object(r.time, "sleep", lambda sec: None):
            esito_err = amz.check_esito(
                BrokenSess(),
                "DE",
                copy.deepcopy(PRODUCT),
                "B0HCPTNRZJ",
                m.DEFAULT_STORES,
                {},
                use_proxy=False,
            )
        self.assertEqual(esito_err.kind, r.ESITO_NET_ERROR)

    def test_fair_round_robin_and_store_block_isolation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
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

            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [ps5, sw, decoder]}
            m.save(prod_path, cfg)
            state = {
                "last_discovery": {
                    "ps5_IT": 9999999999.0,
                    "switch_IT": 9999999999.0,
                    "switch_DE": 9999999999.0,
                    "switch_FR": 9999999999.0,
                }
            }
            data = {}
            calls = []

            def fake_session(store, domain, lang=None):
                return (None, store in ("IT", "DE"))

            def fake_fetch(s, u, referer=None, use_proxy=False):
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
                        price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>' + VAT_INCL_TAG,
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

            m.c.create_italian_shipping_session = fake_session
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            self.assertTrue(any("B0HCPTNRZJ" in u and "amazon.it" in u for u in calls))
            self.assertTrue(any("/s?k=Decoder" in u for u in calls))
            metrics = data.get("store_metrics", {})
            self.assertEqual(metrics["IT"]["status"], "ok")
            self.assertEqual(metrics["DE"]["status"], "ok")
            self.assertEqual(metrics["DE"]["priced"], 0)
            self.assertEqual(metrics["FR"]["status"], "blocked")

    def test_store_status_partial_when_blocks_occur_after_successful_reads(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B000000001", "B000000002", "B000000003"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"ps5_IT": 9999999999.0}}
            data = {}

            def fake_fetch(s, u, referer=None, use_proxy=False):
                if "B000000001" in u:
                    return PAGE.format(
                        title="PlayStation 5",
                        geo="<div id=glow-ingress-block>Italia</div>",
                        price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>' + VAT_INCL_TAG,
                        details="",
                        seller="<a id=sellerProfileTriggerId>Amazon</a>",
                        buybox="<input id=add-to-cart-button>",
                    )
                return None

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            self.assertEqual(data["store_status"]["IT"], "partial")
            self.assertEqual(data["store_metrics"]["IT"]["status"], "partial")
            self.assertEqual(data["store_metrics"]["IT"]["read"], 1)
            self.assertEqual(data["store_metrics"]["IT"]["blocks"], 2)

    def test_asin_cooldown_3days_and_pinned_immunity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins_by_store"] = {"DE": ["B000000001", "B0PINNED01"]}
            p["pinned_asins"] = ["B0PINNED01"]
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)

            now_ts = time.time()
            # 2 letture senza offerta su entrambi: B000000001 va in pausa 6 ore, B0PINNED01 no
            state = {
                "last_discovery": {"ps5_DE": 9999999999.0},
                "asin_stats": {
                    "ps5_DE_B000000001": {"last_attempt": now_ts - 60, "no_price": 2},
                    "ps5_DE_B0PINNED01": {"last_attempt": now_ts - 60, "no_price": 2},
                },
            }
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

            def fake_fetch(s, u, referer=None, use_proxy=False):
                calls.append(u)
                return PAGE.format(
                    title="PlayStation 5",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price="",
                    details="",
                    seller="",
                    buybox="",
                )

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            dp_calls = [u for u in calls if "/dp/" in u]
            self.assertEqual(len(dp_calls), 1)
            self.assertIn("B0PINNED01", dp_calls[0])
            self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 1)

            by_asin = {x["asin"]: x for x in data["items"]}
            self.assertNotIn("B000000001", by_asin)
            self.assertIn("B0PINNED01", by_asin)
            self.assertEqual(state["asin_stats"]["ps5_DE_B0PINNED01"]["no_price"], 3)

            # Verifica durata cooldown unica a 6 ore (21.600 s) dopo 2 vuoti
            e1 = {"last_attempt": 1000.0, "no_price": 1}
            self.assertFalse(plan.is_in_cooldown(e1, 1000.0 + 60))

            e2 = {"last_attempt": 1000.0, "no_price": 2}
            self.assertTrue(plan.is_in_cooldown(e2, 1000.0 + 5 * 3600))
            self.assertFalse(plan.is_in_cooldown(e2, 1000.0 + plan.COOLDOWN_NO_PRICE_SEC + 1))
            self.assertFalse(plan.is_in_cooldown(e2, 1000.0 + 60, is_pinned=True))

    def test_second_empty_read_hides_asin_and_skips_ocr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins_by_store"] = {"DE": ["B000000001"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)

            state = {"last_discovery": {"ps5_DE": 9999999999.0}}
            data = {}
            ocr_calls = []
            sent = []

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: PAGE.format(
                title="PlayStation 5",
                geo="<div id=glow-ingress-block>Italia</div>",
                price="",
                details="",
                seller="",
                buybox="",
            )
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: ocr_calls.append(asin) or 499.0
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent.append(text) or True
            m.time.sleep = lambda sec: None

            # 1ª lettura vuota: resta visibile (con riferimento OCR) e no_price=1
            m.scan(cfg, state, data)
            self.assertEqual(state["asin_stats"]["ps5_DE_B000000001"]["no_price"], 1)
            self.assertEqual(len(data["items"]), 1)
            self.assertEqual(ocr_calls, ["B000000001"])
            self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 0)

            # 2ª lettura vuota consecutiva: entra in pausa 6 ore, sparisce da items e non chiama OCR
            ocr_calls.clear()
            m.scan(cfg, state, data)
            self.assertEqual(state["asin_stats"]["ps5_DE_B000000001"]["no_price"], 2)
            self.assertEqual(data["items"], [])
            self.assertEqual(ocr_calls, [])
            self.assertIsNone(state["prev_prices"]["ps5_DE_B000000001"])
            self.assertEqual(data["store_metrics"]["DE"]["paused_asins"], 1)

            # 3° giro durante le 6 ore di pausa: resta nascosto e non genera placeholder
            m.scan(cfg, state, data)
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
        state = {
            "last_discovery": {"ps5_IT": 9999999999.0, "switch_IT": 9999999999.0},
            "asin_stats": {
                "ps5_IT_B0OLDEST01": {"last_attempt": 100.0, "no_price": 0},
                "ps5_IT_B0NEWEST02": {"last_attempt": 500.0, "no_price": 0},
                "ps5_IT_B0PINNED03": {"last_attempt": 900.0, "no_price": 0},
                "switch_IT_B0SWITCH01": {"last_attempt": 200.0, "no_price": 0},
            },
        }
        res = plan.build_plan(
            [p1, p2],
            {"IT": {"domain": "amazon.it"}},
            state,
            {},
            {"proxy_enabled": False},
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

    def test_proxy_monthly_budget_and_hybrid_it_fallback(self):
        # 1. Verifica calcolo budget mensile e reset al cambio mese
        st_budget = {"proxy_usage": {"month": "2026-11", "count": 999}}
        b_new_month = plan.get_proxy_budget(st_budget, {"proxy_enabled": True}, now_ts=1764547200.0)
        self.assertTrue(b_new_month.allowed)
        self.assertEqual(b_new_month.monthly_count, 0)

        st_capped = {"proxy_usage": {"month": plan.month_key(1000.0), "count": 950}}
        b_auto = plan.get_proxy_budget(st_capped, {"proxy_enabled": True}, now_ts=1000.0, is_manual=False)
        self.assertFalse(b_auto.allowed)
        b_manual = plan.get_proxy_budget(st_capped, {"proxy_enabled": True}, now_ts=1000.0, is_manual=True)
        self.assertTrue(b_manual.allowed)

        # 2. Verifica routing ibrido IT: 1° tentativo gratuito senza buybox -> 2° tentativo via proxy IT con prezzo
        os.environ["AMAZON_PROXY_URL"] = "https://proxy.example.invalid/?url="
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"proxy_enabled": True, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"switch_IT": 9999999999.0}}
            data = {}
            proxy_calls = []

            class DummyResp:
                def __init__(self, html_text):
                    self.status_code = 200
                    self.text = html_text

            class DummySess:
                def __init__(self):
                    self.telemetry = r.new_telemetry()

                def get(self, url, headers=None, timeout=None):
                    is_p = "proxy.example.invalid" in url
                    proxy_calls.append((is_p, url))
                    pad = " " * 4500
                    if not is_p:
                        return DummyResp(
                            PAGE.format(
                                title="Nintendo Switch 2",
                                geo="<div id=glow-ingress-block>Deliver to United States</div>",
                                price="",
                                details="",
                                seller="",
                                buybox="",
                            )
                            + pad
                        )
                    return DummyResp(
                        PAGE.format(
                            title="Nintendo Switch 2",
                            geo="<div id=glow-ingress-block>Milano 20100</div>",
                            price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                            details="",
                            seller="<a id=sellerProfileTriggerId>Amazon</a>",
                            buybox="<input id=add-to-cart-button>",
                        )
                        + pad
                    )

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (DummySess(), True)
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            dp_proxy_flags = [is_p for is_p, u in proxy_calls if "/dp/" in u]
            self.assertEqual(dp_proxy_flags, [False, True])
            self.assertTrue(state["asin_stats"]["switch_IT_B0HCPTNRZJ"].get("use_proxy"))
            self.assertEqual(data["items"][0]["price"], 449.99)
            self.assertFalse(data["items"][0]["vat_excluded"])
            self.assertGreaterEqual(sum(1 for is_p, _ in proxy_calls if is_p), 1)

    def test_twister_variant_asins_extraction_and_enqueue(self):
        twister_html = (
            PAGE.format(
                title="PlayStation 5 Standard",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>' + VAT_INCL_TAG,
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
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0CLTBHXWQ"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"ps5_IT": 9999999999.0}}
            data = {}
            checked_urls = []

            def fake_fetch(s, u, referer=None, use_proxy=False):
                checked_urls.append(u)
                if "B0CLTBHXWQ" in u:
                    return twister_html
                return PAGE.format(
                    title="PlayStation 5 Digital Edition",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>449,00 €</span></span>' + VAT_INCL_TAG,
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            self.assertTrue(any("B0DIGITAL1" in u for u in checked_urls))
            self.assertTrue(any("B0PRO99999" in u for u in checked_urls))
            merged = m.load(prod_path, {})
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

    def test_find_everything_discovery_ignores_high_price_and_third_party(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {}
            data = {}
            sent_silent = []

            search_html = """
            <div data-component-type="s-search-result" data-asin="B0DM8SFRJV">
                <h2>Sony Playstation 5 PRO 2TB Digital, CUH-7021</h2>
                <span class="a-price"><span class="a-offscreen">1.849,99 €</span></span>
            </div>
            """

            def fake_fetch(s, u, referer=None, use_proxy=False):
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

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent_silent.append((text, silent, reply_markup)) or True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            merged = m.load(prod_path, {})
            self.assertIn("B0DM8SFRJV", merged["products"][0]["asins_by_store"]["IT"])
            self.assertEqual(len(sent_silent), 1)
            self.assertTrue(sent_silent[0][1])
            self.assertIn("B0DM8SFRJV", sent_silent[0][0])

    def test_ocr_ceiling_independent_from_low_threshold(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            p["asins_by_store"] = {"IT": ["B0DM8SFRJV"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"ps5_IT": 9999999999.0}}
            data = {}
            captured_bounds = []

            def fake_ocr(asin, store, min_val=0.0, max_val=0.0):
                captured_bounds.append((min_val, max_val))
                return 1849.99

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: PAGE.format(
                title="Sony Playstation 5 PRO 2TB Digital",
                geo="<div id=glow-ingress-block>Italia</div>",
                price="",
                details="",
                seller="",
                buybox="",
            )
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = fake_ocr
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            self.assertEqual(captured_bounds, [(200.0, 5000.0)])
            self.assertEqual(data["items"][0]["price"], 1849.99)
            self.assertEqual(data["items"][0]["price_source"], "keepa_ocr")
            self.assertFalse(data["items"][0]["alert"])

    def test_not_found_and_waf_detection(self):
        m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: "NOT_FOUND"
        res = m.check(None, "FR", copy.deepcopy(PRODUCT), "B0HCPTNRZJ")
        self.assertEqual(res, "NOT_FOUND")
        self.assertTrue(m.c.is_bot_blocked("<script src='https://xx.awswaf.com/challenge.js'></script>"))

    def test_generic_captcha_word_not_blocked_without_specific_marker(self):
        valid_html = (
            "<html><body><span id='productTitle'>Nintendo Switch 2</span>"
            "<!-- optional captcha widget script -->" + ("x" * 4500) + "</body></html>"
        )
        self.assertFalse(m.c.is_bot_blocked(valid_html))
        self.assertTrue(m.c.is_bot_blocked("<form action='/errors/validateCaptcha'>Robot Check</form>"))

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

        with patch.object(m.c, "_new_http_session", return_value=DummySession()):
            sess, ok = m.c.create_italian_shipping_session("IT", "amazon.it")
            self.assertTrue(ok)
            self.assertEqual(len(captured_headers), 1)
            self.assertNotIn("Accept-Encoding", sess.headers)
            self.assertEqual(sess.headers["User-Agent"], "ChromeImpersonated/131")
            html = m.c.fetch_html_with_retry(sess, "https://www.amazon.it/dp/B0HCPTNRZJ")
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
            with patch.object(m.c.requests, "get", return_value=DummyGraphResp(503)):
                with self.assertLogs(m.c.logger, level="WARNING") as cm:
                    val = m.c.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT")
                    self.assertIsNone(val)
                    self.assertTrue(any("503" in line for line in cm.output))

            amz.reset_keepa_ocr_breaker()
            with patch.object(m.c.requests, "get", return_value=DummyGraphResp(403)) as mock_get:
                self.assertIsNone(m.c.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT"))
                self.assertIsNone(m.c.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT"))
                self.assertEqual(mock_get.call_count, 1)

    def test_fallback_price_ignores_sponsored_and_checks_asin(self):
        sponsored_only = """
        <div id="sp_detail">{"asin":"B0OTHER999","priceAmount":399.99}</div>
        <div id="corePrice_feature_div"></div>
        """
        soup = BeautifulSoup(sponsored_only, "html.parser")
        self.assertIsNone(m.c.extract_fallback_price(soup, sponsored_only, expected_asin="B0HCPTNRZJ"))

        unscoped_outside_box = """
        <div id="otherWidget">{"priceAmount":389.99}</div>
        <div id="corePrice_feature_div"></div>
        """
        soup_unscoped = BeautifulSoup(unscoped_outside_box, "html.parser")
        self.assertIsNone(
            m.c.extract_fallback_price(soup_unscoped, unscoped_outside_box, expected_asin="B0HCPTNRZJ")
        )

        matching_box = """
        <div id="corePrice_feature_div">{"asin":"B0HCPTNRZJ","priceAmount":449.99}</div>
        """
        soup_ok = BeautifulSoup(matching_box, "html.parser")
        self.assertEqual(m.c.extract_fallback_price(soup_ok, matching_box, expected_asin="B0HCPTNRZJ"), 449.99)

    def test_back_in_stock_alerts_after_unavailable_and_ignores_ocr(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PRODUCT)
            p["stores"] = ["IT"]
            p["asins_by_store"] = {"IT": ["B0HCPTNRZJ"]}
            cfg = {"settings": {"proxy_enabled": False, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {
                "last_discovery": {"switch_IT": 9999999999.0},
                "prev_prices": {"switch_IT_B0HCPTNRZJ": 449.99},
                "alerted": {"switch_IT_B0HCPTNRZJ": 449.99},
            }
            data = {}
            sent = []

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: 445.0
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent.append(text) or True
            m.time.sleep = lambda sec: None

            no_offer_html = PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price="",
                details="",
                seller="",
                buybox="",
            )
            m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: no_offer_html

            # 1ª lettura vuota: non azzera ancora prev_prices (anti-flap) e OCR non genera alert
            m.scan(cfg, state, data)
            self.assertEqual(state["prev_prices"]["switch_IT_B0HCPTNRZJ"], 449.99)
            self.assertEqual(len(sent), 0)

            # 2ª lettura vuota consecutiva: conferma indisponibilità (prev_prices -> None) ed entra in cooldown 6h
            m.scan(cfg, state, data)
            self.assertIsNone(state["prev_prices"]["switch_IT_B0HCPTNRZJ"])
            self.assertEqual(len(sent), 0)

            # Simula la scadenza del cooldown di 6 ore prima del rientro in stock
            state["asin_stats"]["switch_IT_B0HCPTNRZJ"]["last_attempt"] -= (
                plan.COOLDOWN_NO_PRICE_SEC + 10
            )

            m.c.fetch_html_with_retry = lambda s, u, referer=None, use_proxy=False: PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>' + VAT_INCL_TAG,
                details="",
                seller="<a id=sellerProfileTriggerId>Amazon</a>",
                buybox="<input id=add-to-cart-button>",
            )
            m.scan(cfg, state, data)
            self.assertEqual(state["prev_prices"]["switch_IT_B0HCPTNRZJ"], 449.99)
            self.assertEqual(len(sent), 1)

    def test_main_cron_cooldown_and_manual_action_env(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            m.PRODUCTS = os.path.join(tmpdir, "products.json")
            m.STATE = os.path.join(tmpdir, "bot_state.json")
            m.DATA = os.path.join(tmpdir, "data.json")
            m.save(m.PRODUCTS, {"settings": {"pending_scan": False}, "products": []})
            m.save(m.STATE, {"last_scan": time.time() - 60})

            scanned = []
            with patch.object(m, "scan", side_effect=lambda cfg, st, dt: scanned.append(dict(st))):
                os.environ["GITHUB_EVENT_NAME"] = "repository_dispatch"
                os.environ["ACTION"] = "cron"
                os.environ["TRIGGER_SOURCE"] = "cron"
                m.main()
                self.assertEqual(len(scanned), 0)

                os.environ["ACTION"] = "discover"
                os.environ["TARGET_PID"] = "ps5"
                os.environ["TRIGGER_SOURCE"] = "telegram"
                m.main()
                self.assertEqual(len(scanned), 1)
                self.assertEqual(scanned[0]["discover"], "ps5")
                self.assertTrue(scanned[0]["manual_scan"])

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