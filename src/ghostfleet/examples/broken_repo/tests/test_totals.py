import unittest

from invoice import apply_discount, invoice_total, line_total


class LineTotalTests(unittest.TestCase):
    def test_multiplies_unit_price_by_quantity(self):
        self.assertEqual(line_total(250, 4), 1000)

    def test_rejects_negative_quantity(self):
        with self.assertRaises(ValueError):
            line_total(250, -1)


class DiscountTests(unittest.TestCase):
    def test_no_discount_keeps_amount(self):
        self.assertEqual(apply_discount(1999, 0), 1999)

    def test_ten_percent_discount(self):
        self.assertEqual(apply_discount(2000, 10), 1800)

    def test_full_discount_is_zero(self):
        self.assertEqual(apply_discount(2000, 100), 0)


class InvoiceTests(unittest.TestCase):
    def test_invoice_with_discount(self):
        self.assertEqual(invoice_total([(1000, 2), (500, 1)], discount_percent=20), 2000)


if __name__ == "__main__":
    unittest.main()
