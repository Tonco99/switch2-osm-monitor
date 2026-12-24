import copy
import json
import os
import pathlib
import sys
import tempfile
import unittest
from bs4 import BeautifulSoup

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
import monitor as m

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
    "min": 300,
    "min_manual": True,
    "include": ["playstation", "5"],
    "exclude": ["disc drive", "videogiochi"],
    "stores": ["IT"],
    "soglie": {"base": [500, 540], "digital": [450, 480]},
    "regole": {},
    "asins": [],
    "ignored_asins": [],
}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = m.c.fetch_html_with_retry
        self._orig_sess = m.c.create_italian_shipping_session
        self._orig_keepa = m.c.fetch_keepa_prices
        self._orig_tg = m.telegram
        self._orig_sleep = m.time.sleep
        self._orig_products = m.PRODUCTS

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch
        m.c.create_italian_shipping_session = self._orig_sess
        m.c.fetch_keepa_prices = self._orig_keepa
        m.telegram = self._orig_tg
        m.time.sleep = self._orig_sleep
        m.PRODUCTS = self._orig_products
        for k in (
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

    def test_estimated_price_never_alerts(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>368,84 €</span></span>',
            store="IT",
        )
        self.assertEqual(res["price"], 449.98)
        self.assertEqual(res["price_status"], "estimated")
        self.assertFalse(res["alert"])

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

    def test_dedup_and_drop_empty_cards_and_circuit_breaker(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p = copy.deepcopy(PS5_PRODUCT)
            p["stores"] = ["DE"]
            p["asins"] = ["B000000001", "B000000002", "B000000003", "B000000004"]
            cfg = {"settings": {"max_asins": 8, "no_buybox_limit": 3}, "products": [p]}
            m.save(prod_path, cfg)
            state = {"summary": False}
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
            self.assertEqual(data["store_status"]["DE"], "skipped")
            # Circuit-breaker interrotto dopo 3 ASIN senza buybox (non chiama il 4°)
            dp_calls = [u for u in calls if "/dp/" in u]
            self.assertEqual(len(dp_calls), 3)
            # Le card senza prezzo e seller unknown sono scartate; resta solo 1 voce deduplicata
            self.assertEqual(len(data["items"]), 1)
            self.assertEqual(data["items"][0]["asin"], "B000000001")
            self.assertEqual(data["items"][0]["url"], "https://www.amazon.de/dp/B000000001")

    def test_not_found_and_waf_detection(self):
        m.c.fetch_html_with_retry = lambda s, u, referer=None: "NOT_FOUND"
        res = m.check(None, "FR", copy.deepcopy(PRODUCT), "B0HCPTNRZJ")
        self.assertEqual(res, "NOT_FOUND")
        self.assertTrue(m.c.is_bot_blocked("<script src='https://xx.awswaf.com/challenge.js'></script>"))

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
        m.command("/ignora ps5 B0BSLTXBPP", cfg, {}, {})
        self.assertNotIn("B0BSLTXBPP", cfg["products"][0]["asins"])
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
        self.assertIn(999, data["processed_updates"])
        self.assertEqual(len(sent), 1)

        state = {}
        os.environ["TELEGRAM_COMMAND_TEXT"] = "/soglia ps5 400 420"
        m.read_commands(cfg, state, data)
        self.assertEqual(cfg["products"][0]["soglie"]["base"], [490.0, 520.0])
        self.assertEqual(len(sent), 1)

    def test_strict_soglia_validation(self):
        cfg = {"products": [copy.deepcopy(PRODUCT)]}
        bad = m.command("/soglia switch mario kart 480", cfg, {}, {})
        self.assertIn("Uso:", bad)
        self.assertNotIn("kart", cfg["products"][0]["soglie"])

    def test_us_export_price_is_estimated_with_store_country_vat(self):
        expected = {
            "IT": (449.98, 22),
            "FR": (442.61, 20),
            "DE": (438.92, 19),
            "ES": (446.30, 21),
        }
        for store, (exp_price, exp_vat) in expected.items():
            res = self._run_check(
                geo="<div id=glow-ingress-block>Deliver to United States</div>",
                price='<span class="a-price"><span class=a-offscreen>368,84 €</span></span>',
                store=store,
            )
            self.assertEqual(res["price"], exp_price)
            self.assertEqual(res["vat_rate"], exp_vat)
            self.assertEqual(res["price_status"], "estimated")
            self.assertFalse(res["verified"])
            self.assertFalse(res["alert"])

    def test_retail_gross_price_with_us_geo_is_not_inflated_by_vat(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>514,99 €</span></span>',
            details="<div id=ab-banner>Prezzi IVA esclusa per Amazon Business</div>",
            store="IT",
        )
        self.assertEqual(res["price"], 514.99)
        self.assertEqual(res["price_status"], "unconfirmed")
        self.assertFalse(res["alert"])

    def test_unknown_destination_never_alerts(self):
        res = self._run_check(geo="<div id=glow-ingress-block>Deliver to New York 10001</div>")
        self.assertEqual(res["price_status"], "unconfirmed")
        self.assertFalse(res["alert"])

    def test_net_looking_price_with_italian_delivery_is_not_shown_as_certain(self):
        for raw in ("362,81 €", "429,67 €", "449,42 €"):
            res = self._run_check(
                geo="<div id=glow-ingress-block>Enviar a Italia</div>",
                price=f'<span class="a-price"><span class=a-offscreen>{raw}</span></span>',
                details="<div>Los precios incluyen el IVA.</div>",
                store="ES",
            )
            self.assertEqual(res["price_status"], "unconfirmed")
            self.assertFalse(res["alert"])

    def test_explicit_ht_price_is_estimated_with_fr_vat(self):
        res = self._run_check(
            geo="<div id=glow-ingress-block>Livrer en Italie</div>",
            price='<span class="a-price"><span class=a-offscreen>399,99 €</span></span>',
            details="<div id=taxInclusiveMessage>Prix HT</div>",
            store="FR",
        )
        self.assertEqual(res["price_status"], "estimated")
        self.assertEqual(res["vat_rate"], 20)
        self.assertEqual(res["price"], 479.99)
        self.assertFalse(res["alert"])

    def test_glow_html_entity_csrf_and_used_title_boundaries(self):
        html_encoded = 'data-a-modal="{&quot;ajaxHeaders&quot;:{&quot;anti-csrftoken-a2z&quot;:&quot;tok123&quot;}}"'
        self.assertEqual(m.c._extract_glow_csrf(html_encoded), "tok123")
        self.assertIsNotNone(m.c.USED_TITLE_RE.search("Usato - Nintendo Switch 2"))
        self.assertIsNotNone(m.c.USED_TITLE_RE.search("Nintendo Switch 2 (Renewed)"))
        self.assertIsNone(m.c.USED_TITLE_RE.search("Nintendo Switch 2 Console"))

    def test_dynamic_rule_commands_and_evaluation(self):
        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        state = {}
        m.command("/regola ps5 lettore +disco,blu-ray | -solo digitale | on", cfg, state, {})
        self.assertIn("lettore", cfg["products"][0]["regole"])
        res_ok = self._run_check(
            title="PlayStation 5 Slim Blu-Ray",
            price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>',
            prod=cfg["products"][0],
            asin="B0TESTPS51",
        )
        self.assertEqual(res_ok["tags"]["lettore"], "ok")
        self.assertTrue(res_ok["alert"])

    def test_auto_discovery_and_safe_merge(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
            m.save(prod_path, cfg)
            state = {"summary": False}
            data = {}

            search_html = """
            <div data-component-type="s-search-result" data-asin="B0CLTBHXWQ">
                <h2>PlayStation 5 Slim</h2>
                <span class="a-price"><span class="a-offscreen">499,99 €</span></span>
            </div>
            """

            def fake_fetch(s, u, referer=None):
                if "/s?" in u:
                    return search_html
                return PAGE.format(
                    title="PlayStation 5 Slim",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>499,99 €</span></span>',
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = fake_fetch
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            disk_cfg = m.load(prod_path, {})
            disk_cfg["products"][0]["soglie"]["base"] = [480, 510]
            m.save(prod_path, disk_cfg)

            m.scan(cfg, state, data)
            merged = m.load(prod_path, {})
            self.assertEqual(merged["products"][0]["soglie"]["base"], [480, 510])
            self.assertIn("B0CLTBHXWQ", merged["products"][0]["asins"])

    def test_price_parsing_formats(self):
        samples = {
            '<span class="a-price"><span class=a-offscreen>469.00 €</span></span>': 469.0,
            '<span class="a-price"><span class=a-offscreen>490,99 €</span></span>': 490.99,
            '<span class="a-price"><span class=a-offscreen>1.249,50 €</span></span>': 1249.5,
        }
        for snippet, expected in samples.items():
            soup = BeautifulSoup(f"<div id=corePrice_feature_div>{snippet}</div>", "html.parser")
            self.assertEqual(m.price_of(soup), expected)


    def test_export_soglie_and_multi_product_stale_on_no_buybox(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prod_path = os.path.join(tmpdir, "products.json")
            m.PRODUCTS = prod_path
            p1 = copy.deepcopy(PRODUCT)
            p1["stores"] = ["DE"]
            p1["asins"] = ["B000000011", "B000000012", "B000000013"]
            p2 = copy.deepcopy(PS5_PRODUCT)
            p2["stores"] = ["DE"]
            p2["asins"] = ["B000000021"]
            cfg = {"settings": {"max_asins": 8, "no_buybox_limit": 3}, "products": [p1, p2]}
            m.save(prod_path, cfg)
            state = {"summary": False, "store_rot": 0, "prod_rot": 0}
            data = {
                "items": [
                    {
                        "product": "ps5",
                        "store": "DE",
                        "asin": "B000000021",
                        "title": "PlayStation 5 Slim",
                        "price": 499.0,
                        "price_status": "confirmed",
                        "target": 500.0,
                        "condition": "new",
                        "seller_type": "amazon",
                        "checked_at": "2099-01-01 00:00 UTC",
                    }
                ]
            }

            m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
            m.c.fetch_html_with_retry = lambda s, u, referer=None: PAGE.format(
                title="Nintendo Switch 2",
                geo="<div id=glow-ingress-block>Italia</div>",
                price="",
                details="",
                seller="",
                buybox="",
            )
            m.c.fetch_keepa_prices = lambda asins, kid: {}
            m.c.fetch_keepa_chart_ocr = lambda asin, store, min_val=0.0, max_val=0.0: None
            m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
            m.time.sleep = lambda sec: None

            m.scan(cfg, state, data)
            by_id = {p["id"]: p for p in data["products"]}
            self.assertEqual(by_id["ps5"]["soglie"], {"base": [500, 540], "digital": [450, 480]})
            self.assertTrue(any(x["product"] == "ps5" and x["asin"] == "B000000021" and x["stale"] for x in data["items"]))


    def test_pinned_asin_survives_invalid_title_and_nan_threshold_rejected(self):
        p = copy.deepcopy(PRODUCT)
        p["pinned_asins"] = ["B0PINNED01"]
        p["asins"] = ["B0PINNED01"]
        res = self._run_check(title="Custodia per Nintendo Switch 2", prod=p, asin="B0PINNED01")
        self.assertIsInstance(res, dict)
        self.assertEqual(res["asin"], "B0PINNED01")

        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        bad = m.command("/soglia ps5 nan", cfg, {}, {})
        self.assertIn("non valide", bad)

        used_only_html = PAGE.format(
            title="PlayStation 5",
            geo="<div id=glow-ingress-block>Italia</div>",
            price='<span class="a-price"><span class=a-offscreen>499,00 ?</span></span>',
            details="",
            seller="",
            buybox="<div id=usedOnlyBuybox></div>",
        )
        self.assertEqual(m.c.detect_condition(m.BeautifulSoup(used_only_html, "html.parser"), "PlayStation 5"), "used")


if __name__ == "__main__":
    unittest.main()
