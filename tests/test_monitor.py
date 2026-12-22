import pathlib, sys, unittest
sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
import monitor as m

PAGE = ('<span id=productTitle>Nintendo Switch 2</span>{geo}<div id=corePrice_feature_div><span class="a-price">'
        '<span class=a-offscreen>449,99 €</span></span></div><a id=sellerProfileTriggerId>Amazon</a><input id=add-to-cart-button>')
PRODUCT = {"id": "switch", "include": ["switch 2"], "exclude": [], "soglie": {"base": [450, 470]}, "battery": True, "asins": ["B0HCPTNRZJ"]}

class CheckTest(unittest.TestCase):
    def check(self, geo):
        m.c.fetch_html_with_retry = lambda s, u: PAGE.format(geo=geo)
        return m.check(None, "IT", PRODUCT, "B0HCPTNRZJ")

    def test_italian_price_alerts(self):
        self.assertTrue(self.check("<div id=glow-ingress-block>Torino 10121</div>")["alert"])

    def test_unconfirmed_delivery_has_no_price(self):
        x = self.check("")
        self.assertIsNone(x["price"])
        self.assertFalse(x["alert"])

if __name__ == "__main__":
    unittest.main()
