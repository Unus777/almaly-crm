import unittest
from typing import ClassVar

from scripts.delivery021 import _check_packing
from scripts.packing022 import parse_cells


class PackingCellsTest(unittest.TestCase):
    cells: ClassVar = [
        ("Лист УУЦБ-0012", 50),
        ("Вес", 780),
        ("1", 36),
        ("VHP600001 Аляска", 129),
        ("77,760", 515),
        ("1,000", 590),
        ("4,000", 659),
        ("1 555,20", 771),
        ("0", 804),
        ("2", 36),
        ("VHP600002", 129),
        ("1,440", 515),
        ("2,000", 738),
        ("28,800", 774),
        ("ИТОГО:", 419),
        ("Всего наименований 2, паллет 1, упаковок 4, штук 2, вес 1 584 кг", 100),
    ]

    def test_pallet_boxes_and_loose_pieces_with_wrapped_weight(self):
        result = parse_cells(self.cells)
        self.assertEqual(result["cb"], "УУЦБ-0012")
        self.assertEqual(
            [result[k] for k in ("pallets", "count", "pieces", "kg")], [1, 4, 2, 1584]
        )
        self.assertEqual(
            result["packs"],
            "1 палл. + 4 уп · VHP600001 Аляска; 2 шт · VHP600002 | Всего упаковок: 4 | Вес 1С: 1584 кг",
        )
        _check_packing(result["cb"], result["packs"])

    def test_preserve_legacy_guard_even_when_boxes_zero(self):
        cells = [
            (v.replace("упаковок 4", "упаковок 0"), x)
            for i, (v, x) in enumerate(self.cells)
            if i != 6
        ]
        result = parse_cells(cells)
        self.assertIn("0 уп + 1 палл.", result["packs"])
        self.assertEqual(result["count"], 0)
        _check_packing(result["cb"], result["packs"])

    def test_only_warehouse_reads_position_variant_and_preserves_column_area(self):
        cells = [(value.replace("наименований", "позиций").replace("УУЦБ", "УУ ЦБ"), x) for value, x in self.cells]
        self.assertNotIn("packs", parse_cells(cells))
        self.assertNotIn("m2", parse_cells(self.cells)["items"][0])
        parsed = parse_cells(cells, warehouse=True)
        self.assertEqual(parsed["cb"], "УУЦБ-0012")
        self.assertEqual([it["m2"] for it in parsed["items"]], [77.76, 1.44])
        self.assertEqual(parsed["packs"], parse_cells(self.cells)["packs"])

    def test_mismatch_and_multiple_invoices_never_make_a_cargo(self):
        self.assertEqual(parse_cells(self.cells + [("ЦБ-32", 20)]), {})
        for i in (0, 3, 5, 6, 7, 9, 12, 13, 14):
            self.assertFalse(
                parse_cells(self.cells[:i] + self.cells[i + 1 :]).get("packs"), i
            )
