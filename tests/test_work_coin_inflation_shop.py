"""Integration coverage for the non-CB Shop emission ceiling."""

import unittest

from tests import test_shop


class ShopCoinInflationTests(unittest.TestCase):
    def test_topup_cap_applies_to_preview_and_confirmation(self):
        fixture = test_shop.ShopTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        shop = fixture.shop
        cap = shop.MAX_SHOP_TOPUP_COIN
        fixture.set_state(balance_rp=(cap + 1) * 1_000)
        amount = cap * 1_000
        ok, message, quote = shop.preview_shop(fixture.token, "topup", str(amount))
        self.assertTrue(ok, message)
        self.assertEqual(quote.terms["coin"], cap)
        for invalid in (amount + 1_000, True, 1_000.0, "1e3"):
            with self.subTest(invalid=invalid):
                self.assertFalse(shop.preview_shop(fixture.token, "topup", invalid)[0])
        oversized = shop.ShopQuote(
            "oversized", fixture.token, quote.expires, {**quote.terms, "amount": amount + 1_000},
        )
        before = fixture.profiles()
        result = shop.confirm_shop(fixture.token, oversized, amount + 1_000)
        self.assertEqual(result[1], shop.SHOP_TOPUP_CAP_ERROR)
        self.assertEqual(fixture.profiles(), before)
        self.assertTrue(shop.confirm_shop(fixture.token, quote, str(amount))[0])
