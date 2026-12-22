import copy
import pathlib
import sys
import unittest
from bs4 import BeautifulSoup

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
import monitor as m

PAGE = (
    "<span id=productTitle>Nintendo Switch 2</span>{geo}"
    "<div id=corePrice_feature_div>{price}</div>"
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


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self._orig_fetch = m.c.fetch_html_with_retry

    def tearDown(self):
        m.c.fetch_html_with_retry = self._orig_fetch

    def _run_check(
        self,
        geo="<div id=glow-ingress-block>Torino 10121</div>",
        price='<span class="a-price"><span class=a-offscreen>449,99 €</span></span>',
        seller="<a id=sellerProfileTriggerId>Amazon</a>",
        buybox="<input id=add-to-cart-button>",
        prod=None,
    ):
        html = PAGE.format(geo=geo, price=price, seller=seller, buybox=buybox)
        m.c.fetch_html_with_retry = lambda s, u: html
        return m.check(None, "IT", prod or copy.deepcopy(PRODUCT), "B0HCPTNRZJ")

    def test_italian_price_alerts(self):
        res = self._run_check()
        self.assertEqual(res["price"], 449.99)
        self.assertTrue(res["verified"])
        self.assertTrue(res["alert"])

    def test_unconfirmed_delivery_has_no_price(self):
        res = self._run_check(geo="")
        self.assertIsNone(res["price"])
        self.assertEqual(res["raw_price"], 449.99)
        self.assertFalse(res["alert"])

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
