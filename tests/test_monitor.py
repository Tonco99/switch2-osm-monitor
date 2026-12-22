import copy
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
    "include": ["switch 2"],
    "exclude": [],
    "soglie": {"base": [450, 470]},
    "battery": True,
    "asins": ["B0HCPTNRZJ"],
}
PS5_PRODUCT = {
    "id": "ps5",
    "include": ["playstation", "5"],
    "exclude": ["disc drive"],
    "soglie": {"base": [579, 599], "digital": [529, 549]},
    "asins": [],
}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = m.c.fetch_html_with_retry

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch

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
    ):
        html = PAGE.format(
            title=title, geo=geo, price=price, details=details, seller=seller, buybox=buybox
        )
        m.c.fetch_html_with_retry = lambda s, u: html
        return m.check(None, "IT", prod or copy.deepcopy(PRODUCT), asin)

    def test_italian_price_alerts(self):
        res = self._run_check()
        self.assertEqual(res["price"], 449.99)
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])

    def test_explicit_non_italian_delivery_keeps_price_visible_but_blocks_alert(self):
        res = self._run_check(geo="<div id=glow-ingress-block>United Kingdom</div>")
        self.assertEqual(res["price"], 449.99)
        self.assertFalse(res["verified"])
        self.assertFalse(res["alert"])

    def test_us_export_net_price_marks_vat_excluded(self):
        res = self._run_check(
            geo="<div>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>394,26 €</span></span>',
        )
        self.assertEqual(res["price"], 394.26)
        self.assertTrue(res["vat_excluded"])
        self.assertFalse(res["alert"])

    def test_retail_price_with_us_marker_is_not_treated_as_vat_excluded(self):
        res = self._run_check(
            geo="<div>Deliver to United States</div>",
            price='<span class="a-price"><span class=a-offscreen>505,90 €</span></span>',
        )
        self.assertEqual(res["price"], 505.90)
        self.assertFalse(res["vat_excluded"])

    def test_ps5_digital_edition_is_console_not_bundle(self):
        res = self._run_check(
            title="SONY Console PlayStation 5 Edition Digital",
            price='<span class="a-price"><span class=a-offscreen>525,00 €</span></span>',
            prod=copy.deepcopy(PS5_PRODUCT),
            asin="B0BN48Z569",
        )
        self.assertFalse(res["bundle"])
        self.assertEqual(res["target"], 529)
        self.assertTrue(res["alert"])

    def test_bee_001_model_does_not_mark_battery_as_no(self):
        res = self._run_check(
            details='<div id="feature-bullets">Codice modello: BEE-001</div>',
            asin="B0NEWASIN1",
        )
        self.assertEqual(res["battery"], "non verificata")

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

    def test_tabular_third_party_seller_excluded_by_amazon_filter(self):
        res = self._run_check(
            seller='<div id="tabular-buybox"><span>Venditore</span><span>GameStore SRL</span></div>'
        )
        self.assertEqual(res["seller_type"], "third")
        self.assertFalse(res["alert"])

    def test_soglia_command_updates_min_threshold(self):
        cfg = {"products": [copy.deepcopy(PRODUCT)]}
        m.command("/soglia switch 200 220", cfg, {}, {})
        self.assertEqual(cfg["products"][0]["min"], 100.0)


if __name__ == "__main__":
    unittest.main()
