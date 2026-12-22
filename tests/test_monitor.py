import copy
import os
import pathlib
import sys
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
}
PS5_PRODUCT = {
    "id": "ps5",
    "name": "PlayStation 5",
    "min": 300,
    "min_manual": True,
    "include": ["playstation", "5"],
    "exclude": ["disc drive", "videogiochi"],
    "stores": ["IT"],
    "soglie": {"base": [579, 599], "digital": [529, 549]},
    "regole": {},
    "asins": [],
}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = m.c.fetch_html_with_retry
        self._orig_sess = m.c.create_italian_shipping_session
        self._orig_keepa = m.c.fetch_keepa_prices
        self._orig_tg = m.telegram
        self._orig_sleep = m.time.sleep

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch
        m.c.create_italian_shipping_session = self._orig_sess
        m.c.fetch_keepa_prices = self._orig_keepa
        m.telegram = self._orig_tg
        m.time.sleep = self._orig_sleep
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
        m.c.fetch_html_with_retry = lambda s, u: html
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

    def test_webhook_env_command_execution_and_idempotency(self):
        sent = []
        m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: sent.append(text) or True
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        os.environ["TELEGRAM_CHAT_ID"] = "12345"
        os.environ["TELEGRAM_COMMAND_TEXT"] = "/soglia ps5 510 530"
        os.environ["TELEGRAM_COMMAND_CHAT_ID"] = "12345"
        os.environ["TELEGRAM_UPDATE_ID"] = "999"

        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        state = {}
        m.read_commands(cfg, state, {})
        self.assertEqual(cfg["products"][0]["soglie"]["base"], [510.0, 530.0])
        self.assertEqual(cfg["products"][0]["min"], 300)
        self.assertEqual(state["last_update_id"], 999)
        self.assertEqual(len(sent), 1)

        os.environ["TELEGRAM_COMMAND_TEXT"] = "/soglia ps5 400 420"
        m.read_commands(cfg, state, {})
        self.assertEqual(cfg["products"][0]["soglie"]["base"], [510.0, 530.0])
        self.assertEqual(len(sent), 1)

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

        res_fr = self._run_check(
            geo="<div>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>390,75 €</span></span>',
            store="FR",
        )
        self.assertTrue(res_fr["vat_excluded"])
        self.assertEqual(res_fr["vat_rate"], 20)

    def test_dynamic_rule_commands_and_evaluation(self):
        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        state = {}
        m.command("/regola ps5 lettore +disco,blu-ray | -solo digitale | on", cfg, state, {})
        self.assertIn("lettore", cfg["products"][0]["regole"])
        res_ok = self._run_check(
            title="PlayStation 5 Slim Blu-Ray",
            price='<span class="a-price"><span class=a-offscreen>549,00 €</span></span>',
            prod=cfg["products"][0],
            asin="B0TESTPS51",
        )
        self.assertEqual(res_ok["tags"]["lettore"], "ok")
        self.assertTrue(res_ok["alert"])

        res_no = self._run_check(
            title="PlayStation 5 Solo Digitale",
            price='<span class="a-price"><span class=a-offscreen>499,00 €</span></span>',
            prod=cfg["products"][0],
            asin="B0TESTPS52",
        )
        self.assertEqual(res_no["tags"]["lettore"], "no")
        self.assertFalse(res_no["alert"])

    def test_dynamic_variant_threshold_and_delete_command(self):
        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        m.command("/soglia ps5 pro 749 799", cfg, {}, {})
        self.assertEqual(cfg["products"][0]["soglie"]["pro"], [749.0, 799.0])
        res = self._run_check(
            title="Sony PlayStation 5 Pro",
            price='<span class="a-price"><span class=a-offscreen>739,00 €</span></span>',
            prod=cfg["products"][0],
            asin="B0TESTPRO1",
        )
        self.assertEqual(res["variant"], "pro")
        self.assertEqual(res["target"], 749.0)
        self.assertFalse(res["bundle"])
        self.assertTrue(res["alert"])

        m.command("/soglia ps5 pro del", cfg, {}, {})
        self.assertNotIn("pro", cfg["products"][0]["soglie"])

    def test_ps5_digital_edition_is_console_not_bundle(self):
        res = self._run_check(
            title="SONY Console PlayStation 5 Edition Digital",
            price='<span class="a-price"><span class=a-offscreen>525,00 €</span></span>',
            prod=copy.deepcopy(PS5_PRODUCT),
            asin="B0BN48Z569",
        )
        self.assertFalse(res["bundle"])
        self.assertEqual(res["variant"], "digital")
        self.assertEqual(res["target"], 529)
        self.assertTrue(res["alert"])

    def test_auto_discovery_ignores_scalpers_and_unverified_rules(self):
        cfg = {"products": [copy.deepcopy(PS5_PRODUCT)]}
        state = {"summary": False}
        data = {}

        search_html = """
        <div data-component-type="s-search-result" data-asin="B0SCALPER1">
            <h2>PlayStation 5 Scalper</h2>
            <span class="a-price"><span class="a-offscreen">1.099,99 €</span></span>
        </div>
        <div data-component-type="s-search-result" data-asin="B0CLTBHXWQ">
            <h2>PlayStation 5 Slim</h2>
            <span class="a-price"><span class="a-offscreen">549,99 €</span></span>
        </div>
        """

        def fake_fetch(s, u):
            if "/s?" in u:
                return search_html
            if "B0SCALPER1" in u:
                return PAGE.format(
                    title="PlayStation 5 Scalper",
                    geo="<div id=glow-ingress-block>Italia</div>",
                    price='<span class="a-price"><span class=a-offscreen>1.099,99 €</span></span>',
                    details="",
                    seller="<a id=sellerProfileTriggerId>Amazon</a>",
                    buybox="<input id=add-to-cart-button>",
                )
            return PAGE.format(
                title="PlayStation 5 Slim",
                geo="<div id=glow-ingress-block>Italia</div>",
                price='<span class="a-price"><span class=a-offscreen>549,99 €</span></span>',
                details="",
                seller="<a id=sellerProfileTriggerId>Amazon</a>",
                buybox="<input id=add-to-cart-button>",
            )

        m.c.create_italian_shipping_session = lambda store, domain, lang=None: (None, True)
        m.c.fetch_html_with_retry = fake_fetch
        m.c.fetch_keepa_prices = lambda asins, kid: {}
        m.telegram = lambda text, silent=False, parse_mode="HTML", reply_markup=None: True
        m.time.sleep = lambda sec: None

        m.scan(cfg, state, data)
        self.assertNotIn("B0SCALPER1", cfg["products"][0]["asins"])
        self.assertIn("B0CLTBHXWQ", cfg["products"][0]["asins"])

        nd_item = {"condition": "new", "seller_type": "amazon", "price": 449.0, "target": 450, "tags": {"batteria": "n.d."}}
        self.assertFalse(m._is_valid_asin_item(nd_item, PRODUCT))

    def test_bee_001_model_and_extended_spec_tables(self):
        res = self._run_check(
            details='<table id="productDetails_detailBullets_sections1"><tr><td>Codice modello: BEE-001</td></tr></table>',
            asin="B0NEWASIN1",
        )
        self.assertEqual(res["tags"]["batteria"], "n.d.")

        res_osm = self._run_check(
            details='<table id="productDetails_detailBullets_sections1"><tr><td>Modello OSM</td></tr></table>',
            asin="B0NEWASIN2",
        )
        self.assertEqual(res_osm["tags"]["batteria"], "ok")

    def test_switch_sports_detected_as_bundle(self):
        res = self._run_check(
            title="Nintendo Switch 2 Switch Sports Resort",
            price='<span class="a-price"><span class=a-offscreen>465,00 €</span></span>',
        )
        self.assertTrue(res["bundle"])
        self.assertEqual(res["target"], 470)
        self.assertTrue(res["alert"])

    def test_price_parsing_formats(self):
        samples = {
            '<span class="a-price"><span class=a-offscreen>469.00 €</span></span>': 469.0,
            '<span class="a-price"><span class=a-offscreen>490,99 €</span></span>': 490.99,
            '<span class="a-price"><span class=a-offscreen>1.249,50 €</span></span>': 1249.5,
            '<span class="a-price"><span class=a-offscreen>1,249.50 €</span></span>': 1249.5,
            (
                '<span class="a-price a-text-price"><span class=a-offscreen>599,99 €</span></span>'
                '<span class="a-price priceToPay"><span class=a-offscreen>449,00 €</span></span>'
            ): 449.0,
        }
        for snippet, expected in samples.items():
            soup = BeautifulSoup(f"<div id=corePrice_feature_div>{snippet}</div>", "html.parser")
            self.assertEqual(m.price_of(soup), expected)


if __name__ == "__main__":
    unittest.main()
