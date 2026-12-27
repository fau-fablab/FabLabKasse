#!/usr/bin/env python3
# (c) 2026 FAU FabLab, license: GPL v3 or later, see the other files
"""unit tests for the cart and product tree (shopping/backend/offline_base.py)"""

import unittest
from configparser import ConfigParser
from decimal import Decimal
from unittest import mock

from FabLabKasse.shopping.backend.abstract import Category, Product
from FabLabKasse.shopping.backend.offline_base import OfflineCategoryTree, Order


def product(prod_id=1, price="1", rounding="0.01", unit="Euro"):
    """
    a Product with made-up name

    :param prod_id: product number
    :param price: price per unit in EUR, as str
    :param rounding: smallest step of the quantity, as str; "0": any quantity
    :param unit: name of the unit
    """
    return Product(
        prod_id=prod_id,
        name=f"Artikel {prod_id}",
        price=Decimal(price),
        unit=unit,
        location="-",
        categ_id=0,
        qty_rounding=Decimal(rounding),
    )


class SpecialProductsTest(unittest.TestCase):
    """products for overpayment (9999) and payout_impossible (9994), checked at startup"""

    def tree(self, *products):
        """
        create the product tree, as at the start of the program

        :param products: all products of the tree
        """
        cfg = ConfigParser()
        cfg["payup_methods"] = {
            "overpayment_product_id": "9999",
            "payout_impossible_product_id": "9994",
        }
        with mock.patch(
            "FabLabKasse.shopping.backend.offline_base.scriptHelper.getConfig",
            return_value=cfg,
        ):
            return OfflineCategoryTree(
                0,
                [Category(categ_id=0, name="root")],
                list(products),
                generate_root_category=False,
            )

    def test_valid(self):
        """any step that divides 0.01 is allowed, also no rounding at all"""
        for rounding in ["0", "0.01", "0.001", "0.005"]:
            with self.subTest(rounding):
                self.tree(product(9999, rounding=rounding), product(9994))

    def test_only_whole_units(self):
        """was the case for 9999 in the ERP: crash after paying a few cents too much"""
        with self.assertRaisesRegex(ValueError, "9999.*overpayment.*steps of 1"):
            self.tree(product(9999, rounding="1.0", unit="Stück"), product(9994))
        with self.assertRaisesRegex(ValueError, "9994.*payout_impossible"):
            self.tree(product(9999), product(9994, rounding="0.02"))

    def test_wrong_price(self):
        """
        the price must be 1 EUR per unit, because the quantity is an amount of money
        """
        with self.assertRaisesRegex(ValueError, "costs 2 €"):
            self.tree(product(9999, price="2"), product(9994))

    def test_missing(self):
        """both products must exist"""
        with self.assertRaisesRegex(AssertionError, "missing product for overpayment"):
            self.tree(product(9994))


class OrderTest(unittest.TestCase):
    """quantities and sums of the cart"""

    def test_quantity_rounded_up(self):
        """the quantity is rounded up to the next step of the product"""
        order = Order()
        order.add_order_line(product(rounding="1"), Decimal("1.2"))
        self.assertEqual(order.get_order_lines()[0].qty, 2)
        order.add_order_line(product(rounding="0.01"), Decimal("0.12"))
        self.assertEqual(order.get_order_lines()[1].qty, Decimal("0.12"))

    def test_fraction_of_a_cent(self):
        """0.12 ml at 0.01 € cost 0.12 cents, exactly"""
        order = Order()
        order.add_order_line(product(price="0.01"), Decimal("0.12"))
        self.assertEqual(order.get_order_lines()[0].price_subtotal, Decimal("0.0012"))


if __name__ == "__main__":
    unittest.main()
