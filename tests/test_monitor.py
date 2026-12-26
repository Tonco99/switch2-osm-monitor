import copy
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
import monitor as m
import pianificatore as plan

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
    "asins": ["B0HCPTNRZJ"],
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
    "asins": [],
    "ignored_asins": [],
}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = m.c.fetch_html_with_retry
        self._orig_sess = m.c.create_italian_shipping_session
        self._orig_keepa = m.c.fetch_keepa_prices
        self._orig_ocr = m.c.fetch_keepa_chart_ocr
        self._orig_tg = m.telegram
        self._orig_sleep = m.time.sleep
        self._orig_shuffle = m.random.shuffle
        self._orig_products = m.PRODUCTS
        m.random.shuffle = lambda seq: None

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch
        m.c.create_italian_shipping_session = self._orig_sess
        m.c.fetch_keepa_prices = self._orig_keepa
        m.c.fetch_keepa_chart_ocr = self._orig_ocr
        m.telegram = self._orig_tg
        m.time.sleep = self._orig_sleep
        m.random.shuffle = self._orig_shuffle
        m.PRODUCTS = self._orig_products
        for k in (
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "TELEGRAM_COMMAND_TEXT",
            "TELEGRAM_COMMAND_CHAT_ID",
            "TELEGRAM_UPDATE_ID",
            "GITHUB_EVENT_NAME",
        ):
            os.environ.pop(k, None)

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
        m.c.fetch_html_with_retry = lambda s, u, referer=None: html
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

    def test_filtro_condizione_and_html_help_no_pre(self):
        cfg = {"products": [copy.deepcopy(PRODUCT)]}
        msg = m.command("/filtro switch condizione usato", cfg, {}, {})
        self.assertIn("condizione=usato", msg)
        self.assertEqual(cfg["products"][0]["filters"]["condizione"], "usato")

        help_html = m.command("/aiuto", cfg, {}, {})
        self.assertNotIn("<pre>", help_html)
        self.assertIn("<blockquote expandable>", help_html)

    def test_fair_round_robin_and_store_block_isolation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            ps5 = copy.deepcopy(PS5_PRODUCT)
            ps5["stores"] = ["IT"]
            ps5["asins"] = ["B000000001", "B000000002", "B000000003"]

            sw = copy.deepcopy(PRODUCT)
            sw["stores"] = ["IT", "DE", "FR"]
            sw["asins"] = ["B0HCPTNRZJ", "B0HCPTNRZ2"]

            decoder = {
                "id": "decoder",
                "name": "Decoder DVB-T2",
                "min": 20,
                "include": ["decoder"],
                "exclude": [],
                "stores": ["IT"],
                "soglie": {"base": [40, 40]},
                "regole": {},
                "asins": [],
                "ignored_asins": [],
            }

            cfg = {"settings": {"max_asins": 16, "summary": False}, "products": [ps5, sw, decoder]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"ps5": 9999999999.0, "switch": 9999999999.0}}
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

            m.c.create_italian_shipping_session = fake_session
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            # 3 PS5 senza prezzo non fermano Switch né la ricerca garantita sul decoder
            self.assertTrue(any("B0HCPTNRZJ" in u and "amazon.it" in u for u in calls))
            self.assertTrue(any("/s?k=Decoder" in u for u in calls))
            # Store senza prezzi ma senza blocchi resta "ok", mentre FR bloccato non ferma IT e DE
            metrics = data.get("store_metrics", {})
            self.assertEqual(metrics["IT"]["status"], "ok")
            self.assertEqual(metrics["DE"]["status"], "ok")
            self.assertEqual(metrics["DE"]["priced"], 0)
            self.assertEqual(metrics["FR"]["status"], "blocked")

    def test_asin_cooldown_3h_6h_and_pinned_immunity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins"] = ["B000000001", "B0PINNED01"]
            p["pinned_asins"] = ["B0PINNED01"]
            cfg = {"settings": {"max_asins": 16, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)

            now_ts = time.time()
            # 2 letture senza offerta su entrambi: B000000001 va in pausa 3h, B0PINNED01 no
            state = {
                "last_discovery": {"ps5": 9999999999.0},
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
            self.assertTrue(by_asin["B000000001"]["stale"])
            self.assertEqual(state["asin_stats"]["ps5_DE_B0PINNED01"]["no_price"], 3)

            # Verifica soglie pure 3h (dopo 2 vuoti) e 6h (dopo 4 vuoti)
            e2 = {"last_attempt": 1000.0, "no_price": 2}
            self.assertTrue(plan.is_in_cooldown(e2, 1000.0 + 2 * 3600))
            self.assertFalse(plan.is_in_cooldown(e2, 1000.0 + 3 * 3600 + 1))

            e4 = {"last_attempt": 1000.0, "no_price": 4}
            self.assertTrue(plan.is_in_cooldown(e4, 1000.0 + 5 * 3600))
            self.assertFalse(plan.is_in_cooldown(e4, 1000.0 + 6 * 3600 + 1))
            self.assertFalse(plan.is_in_cooldown(e4, 1000.0 + 60, is_pinned=True))

    def test_pianificatore_round_robin_and_oldest_attempt_first(self):
        p1 = {
            "id": "ps5",
            "name": "PlayStation 5",
            "stores": ["IT"],
            "asins": ["B0OLDEST01", "B0NEWEST02", "B0PINNED03"],
            "pinned_asins": ["B0PINNED03"],
            "ignored_asins": [],
        }
        p2 = {
            "id": "switch",
            "name": "Nintendo Switch 2",
            "stores": ["IT"],
            "asins": ["B0SWITCH01"],
            "pinned_asins": [],
            "ignored_asins": [],
        }
        state = {
            "last_discovery": {"ps5": 9999999999.0, "switch": 9999999999.0},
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
            {"max_asins": 16},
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

    def test_or_synonyms_and_pro_variant_priority(self):
        self.assertTrue(m.title_ok("Console PS5 Slim 1TB", PS5_PRODUCT))
        self.assertTrue(m.title_ok("Sony PlayStation 5 Pro 2TB", PS5_PRODUCT))
        var, bundle, target = m.match_variant_and_bundle(
            PS5_PRODUCT, "Sony Playstation 5 PRO 2TB Digital, CUH-7021"
        )
        self.assertEqual(var, "pro")
        self.assertFalse(bundle)
        self.assertEqual(target, 850)

    def test_find_everything_discovery_ignores_high_price_and_third_party(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            cfg = {"settings": {"max_asins": 16, "summary": False}, "products": [p]}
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

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent_silent.append((text, silent, reply_markup)) or True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            merged = m.load(prod_path, {})
            self.assertIn("B0DM8SFRJV", merged["products"][0]["asins"])
            self.assertEqual(len(sent_silent), 1)
            self.assertTrue(sent_silent[0][1])
            self.assertIn("B0DM8SFRJV", sent_silent[0][0])

    def test_ocr_ceiling_independent_from_low_threshold(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["soglie"] = {"base": [1, 1], "digital": [1, 1], "pro": [1, 1]}
            p["asins"] = ["B0DM8SFRJV"]
            cfg = {"settings": {"max_asins": 16, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"last_discovery": {"ps5": 9999999999.0}}
            data = {}
            captured_bounds = []

            def fake_ocr(asin, store, min_val=0.0, max_val=0.0):
                captured_bounds.append((min_val, max_val))
                return 1849.99

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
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
        m.c.fetch_html_with_retry = lambda s, u, referer=None: "NOT_FOUND"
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

    def test_session_headers_keep_native_user_agent_and_no_br_override(self):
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
            self.assertNotIn("Accept-Encoding", sess.headers)
            self.assertEqual(sess.headers["User-Agent"], "ChromeImpersonated/131")
            html = m.c.fetch_html_with_retry(sess, "https://www.amazon.it/dp/B0HCPTNRZJ")
            self.assertIsNotNone(html)
            self.assertNotIn("User-Agent", captured_headers[-1])

    def test_keepa_ocr_logs_warning_on_http_error(self):
        class DummyGraphResp:
            status_code = 503
            content = b""

        dummy_pil = type("PIL", (), {"Image": object()})()
        dummy_tess = object()
        with patch.dict(
            sys.modules,
            {"PIL": dummy_pil, "PIL.Image": dummy_pil.Image, "pytesseract": dummy_tess},
        ):
            with patch.object(m.c.requests, "get", return_value=DummyGraphResp()):
                with self.assertLogs(m.c.logger, level="WARNING") as cm:
                    val = m.c.fetch_keepa_chart_ocr("B0HCPTNRZJ", "IT")
                    self.assertIsNone(val)
                    self.assertTrue(any("503" in line for line in cm.output))

    def test_unlimited_products_and_comma_exclude_and_ignore(self):
        cfg = {"settings": {"max_products": 0}, "products": [copy.deepcopy(PS5_PRODUCT)]}
        for i in range(6):
            r = m.command(f"/aggiungi Prodotto Test {i} | 100 | 120", cfg, {}, {})
            self.assertIn("Aggiunto", r)
        self.assertEqual(len(cfg["products"]), 7)

        m.command("/escludi ps5 hdd, graugear", cfg, {}, {})
        self.assertIn("hdd", cfg["products"][0]["exclude"])
        self.assertIn("graugear", cfg["products"][0]["exclude"])

        cfg["products"][0]["asins"] = ["B0BSLTXBPP", "B0CQMPN7DY"]
        m.command("/segui ps5 B0BSLTXBPP", cfg, {}, {})
        self.assertIn("B0BSLTXBPP", cfg["products"][0].get("pinned_asins", []))

        m.command("/ignora ps5 B0BSLTXBPP", cfg, {}, {})
        self.assertNotIn("B0BSLTXBPP", cfg["products"][0]["asins"])
        self.assertNotIn("B0BSLTXBPP", cfg["products"][0].get("pinned_asins", []))
        self.assertIn("B0BSLTXBPP", cfg["products"][0]["ignored_asins"])

    def test_webhook_env_command_execution_and_idempotency(self):
        sent = []
        m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent.append(text) or True
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        os.environ["TELEGRAM_CHAT_ID"] = "12345"
        os.environ["TELEGRAM_COMMAND_TEXT"] = "/soglia ps5 490 520"
        os.environ["TELEGRAM_COMMAND_CHAT_ID"] = "12345"
        os.environ["TELEGRAM_UPDATE_ID"] = "999"

        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        state = {}
        data = {}
        m.read_commands(cfg, state, data)
        self.assertEqual(cfg["products"][0]["soglie"]["base"], [490.0, 520.0])
        self.assertEqual(cfg["products"][0]["min"], 200)
        self.assertIn(999, state["processed_updates"])
        self.assertEqual(len(sent), 1)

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
            p["asins"] = ["B0HCPTNRZJ"]
            cfg = {"settings": {"max_asins": 16, "summary": False}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"prev_prices": {"switch_IT_B0HCPTNRZJ": 449.99}, "alerted": {"switch_IT_B0HCPTNRZJ": 449.99}}
            data = {}
            sent = []

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: 445.0
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent.append(text) or True
            m.time.sleep = lambda sec: None

            m.c.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price="",
                details="",
                seller="",
                buybox="",
            )
            m.scan(cfg, state, data)
            self.assertIsNone(state["prev_prices"]["switch_IT_B0HCPTNRZJ"])
            self.assertEqual(len(sent), 0)

            m.c.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
                details="",
                seller="<a id=sellerProfileTriggerId>Amazon</a>",
                buybox="<input id=add-to-cart-button>",
            )
            m.scan(cfg, state, data)
            self.assertEqual(state["prev_prices"]["switch_IT_B0HCPTNRZJ"], 449.99)
            self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()