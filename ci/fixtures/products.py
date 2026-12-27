"""Made-up product list for check_purchases.py, in the format of the ERP export"""

import json
from pathlib import Path

# code, name, price in EUR, unit, step of the quantity, category
PRODUCTS = [
    # one of the articles that cost fractions of a cent
    ("0601", "Universalkonzentrat für Ultraschallreiniger", 0.01, "ml", 0.01, 11),
    ("0077", "Sperrholz 3 mm", 0.35, "Stück", 1.0, 10),
    ("1234", "Klettband, doppelseitig 16mm schwarz", 2.5, "Meter", 0.01, 10),
    ("1235", "Laserzeit", 25.0, "Stunde", 0.01, 10),
    ("9994", "nicht auszahlbarer Rest", 1.0, "Euro", 0.01, 1),
    ("9999", "Werkstattbenutzung allgemein", 1.0, "Euro", 0.01, 1),
]
CATEGORIES = [(1, "Alle Produkte", False), (10, "Material", 1), (11, "Chemie", 1)]


def write(directory: Path, overpayment_step: float = 0.01) -> None:
    """
    write products.json and categories.json

    :param directory: where to write the files
    :param overpayment_step: smallest step of the quantity of article 9999. It must be possible
        to buy it in cents; another value is used to test that the program refuses it.
    """
    products = {
        code: {
            "code": code,
            "name": name,
            "lst_price": price,
            "_uom_str": unit,
            "_uom_rounding": overpayment_step if code == "9999" else step,
            "_location_str": "Testregal",
            "categ_id": [category, ""],
        }
        for code, name, price, unit, step, category in PRODUCTS
    }
    categories = [
        {"id": i, "name": name, "parent_id": parent and [parent, ""]}
        for i, name, parent in CATEGORIES
    ]
    for name, data in [("products", products), ("categories", categories)]:
        (directory / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
