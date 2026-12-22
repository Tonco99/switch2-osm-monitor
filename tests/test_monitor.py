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
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])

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

        # Simula Re-run con state resettato ma data.processed_updates presente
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

    def test_amazon_seller_with_us_glow_header_still_verifies_eu_retail_price(self):
        res = self._run_check(geo="<div id=glow-ingress-block>Deliver to United States</div>")
        self.assertEqual(res["price"], 449.99)
        self.assertFalse(res["vat_excluded"])
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])

    def test_us_export_net_price_marks_vat_excluded_per_store_rate(self):
        res = self._run_check(
            geo="<div>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>394,26 €</span></span>',
            store="IT",
        )
        self.assertTrue(res["vat_excluded"])
        self.assertEqual(res["vat_rate"], 22)
        self.assertFalse(res["alert"])

    def test_cross_border_fr_ht_price_399_99_detected_without_tva_incluse(self):
        prod_fr = copy.deepcopy(PRODUCT)
        prod_fr["stores"] = ["FR"]
        res_ht = self._run_check(
            geo="<div id=glow-ingress-block>Livrer en Italie</div>",
            price='<span class="a-price"><span class=a-offscreen>399,99 €</span></span>',
            details="<div id=taxInclusiveMessage>Prix HT</div>",
            prod=prod_fr,
            store="FR",
        )
        self.assertTrue(res_ht["vat_excluded"])
        self.assertEqual(res_ht["vat_rate"], 20)
        self.assertFalse(res_ht["alert"])

        res_ttc = self._run_check(
            geo="<div id=glow-ingress-block>Livrer en Italie</div>",
            price='<span class="a-price"><span class=a-offscreen>399,99 €</span></span>',
            details="<div id=taxInclusiveMessage>Tous les prix incluent la TVA</div>",
            prod=prod_fr,
            store="FR",
        )
        self.assertFalse(res_ttc["vat_excluded"])
        self.assertTrue(res_ttc["alert"])

    def test_keepa_postcheck_catches_net_price(self):
        self.assertTrue(m.is_net_eu_price(399.99, False, "FR", keepa_amazon=479.99))
        self.assertFalse(m.is_net_eu_price(399.99, False, "FR", keepa_amazon=399.99))

    def test_es_net_prices_caught_even_with_template_iva_incluido(self):
        prod_es = copy.deepcopy(PRODUCT)
        prod_es["stores"] = ["ES"]
        for raw_p, gross_es in (("362,81 €", 439.0), ("429,67 €", 519.9), ("449,42 €", 543.8)):
            res = self._run_check(
                geo="<div id=glow-ingress-block>Enviar a Italia</div>",
                price=f'<span class="a-price"><span class=a-offscreen>{raw_p}</span></span>',
                details="<div>Los precios incluyen el IVA.</div>",
                prod=prod_es,
                store="ES",
            )
            self.assertTrue(res["vat_excluded"], f"Failed to detect ES net price {raw_p}")
            self.assertEqual(res["vat_rate"], 21)
            self.assertFalse(res["alert"])
            self.assertAlmostEqual(round(res["price"] * 1.21, 2), gross_es)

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

            # Simula modifica concorrente del Worker su disco durante la scansione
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


if __name__ == "__main__":
    unittest.main()
