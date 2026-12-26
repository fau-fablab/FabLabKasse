#!/usr/bin/env python3
# (c) 2026 FAU FabLab, license: GPL v3 or later, see the other files
"""unit tests for shopping/payment_methods.py: what is done with the cart after a payment"""

import unittest
from configparser import ConfigParser
from decimal import Decimal
from unittest import mock

try:
    from FabLabKasse.shopping.backend.dummy import ShoppingBackend
    from FabLabKasse.shopping.payment_methods import AbstractPaymentMethod
except ImportError as e:
    # the GUI needs the compiled UI files (FabLabKasse/UI/compile_all.py)
    raise unittest.SkipTest(f"GUI not available: {e}")

OVERPAYMENT, NOT_PAID_BACK = 9999, 9994


class Payment(AbstractPaymentMethod):
    """payment without a dialog"""

    result = (True, Decimal(0), Decimal(0))

    def _show_dialog(self):
        self.successful, self.amount_paid, self.amount_returned = self.result


class CartTestCase(unittest.TestCase):
    """a cart with one article for 1.004 €, in the dummy backend"""

    def setUp(self):
        cfg = ConfigParser()
        cfg["payup_methods"] = {
            "overpayment_product_id": str(OVERPAYMENT),
            "payout_impossible_product_id": str(NOT_PAID_BACK),
        }
        patch = mock.patch("FabLabKasse.scriptHelper.getConfig", return_value=cfg)
        patch.start()
        self.addCleanup(patch.stop)
        self.backend = ShoppingBackend(cfg)
        # [articles of the order] for each order that was stored
        self.stored = []
        self.backend._store_payment = lambda method: self.stored.append(self.lines())
        self.order = self.backend.create_order()
        self.backend.set_current_order(self.order)
        # price 0.01 per unit, and fractions of a cent: 100.4 * 0.01 = 1.004
        self.backend.add_order_line(2001, Decimal("100.4"))

    def lines(self):
        return [(l.product.prod_id, l.qty) for l in self.backend.get_order_lines()]


class PaymentMethodTest(CartTestCase):
    def pay(self, successful, paid, returned="0"):
        total = self.backend.get_current_total()
        self.assertEqual(total, 1)
        payment = Payment(None, self.backend, total, None)
        payment.result = (successful, Decimal(paid), Decimal(returned))
        payment.execute_and_store()
        return payment

    def test_exact(self):
        self.pay(True, "1.00")
        self.assertEqual(self.stored, [[(2001, Decimal("100.4"))]])

    def test_overpayment(self):
        """a few cents too much are added as donation"""
        self.pay(True, "1.30")
        self.assertEqual(
            self.stored, [[(2001, Decimal("100.4")), (OVERPAYMENT, Decimal("0.3"))]]
        )
        self.assertEqual(self.backend.get_current_total(), Decimal("1.30"))

    def test_too_little(self):
        with self.assertRaises(AssertionError):
            self.pay(True, "0.99")
        self.assertEqual(self.stored, [])

    def test_cancelled(self):
        payment = self.pay(False, "0")
        self.assertFalse(payment.print_receipt)
        self.assertEqual(self.stored, [])
        self.assertEqual(self.lines(), [(2001, Decimal("100.4"))])

    def test_cancelled_not_paid_back(self):
        """the rest is stored as separate order with receipt, the cart is kept"""
        payment = self.pay(False, "0.50")
        self.assertTrue(payment.print_receipt)
        self.assertEqual(self.stored, [[(NOT_PAID_BACK, Decimal("0.5"))]])
        self.assertNotEqual(payment.receipt_order_id, self.order)
        self.assertEqual(self.backend.get_current_order(), self.order)
        self.assertEqual(self.lines(), [(2001, Decimal("100.4"))])


class TotalTest(CartTestCase):
    """rounding of the cart total to cents, see get_current_total()"""

    def test_rounding(self):
        # the cart already contains 1.004 €
        for qty, total in [("0.09", "1.00"), ("0.1", "1.01"), ("1.1", "1.02")]:
            with self.subTest(qty):
                self.backend.add_order_line(2001, Decimal(qty))
                self.assertEqual(self.backend.get_current_total(), Decimal(total))
                self.backend.delete_order_line(
                    self.backend.get_order_lines()[-1].order_line_id
                )


if __name__ == "__main__":
    unittest.main()
