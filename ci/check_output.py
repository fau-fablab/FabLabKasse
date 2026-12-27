#!/usr/bin/env python3
"""
Regression test: the complete output of kassenbuch.py for a fixed database must be the same
as the saved output in fixtures/expected/. So every change of the output is noticed, also
where no other test looks.

If a change is intended, save the new output with "ci/check_output.py --update" (in the
Vagrant VM or another system set up by install_debian.sh) and commit it: the difference is
then visible in the pull request.

usage: check_output.py [--update]
Prints lines "PASS: name" / "FAIL: name", for failures with the difference. Exit code 1 on
failure.
"""

import difflib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from configparser import RawConfigParser
from datetime import datetime
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent / "FabLabKasse"
EXPECTED = HERE / "fixtures" / "expected"
sys.path.insert(0, str(HERE.parent))

UST = {
    "2020-01-01_percent": "19",
    "2020-01-01_text": "davon Ust (19%)",
    "2020-01-01_intern_percent": "0",
    "2020-01-01_intern_text": "Nicht steuerbarer Innenumsatz",
    "2021-07-01_percent": "8.4",
    "2021-07-01_text": "davon Ust (8,4%)",
    "2021-07-01_intern_percent": "0",
    "2021-07-01_intern_text": "Nicht steuerbarer Innenumsatz",
    "text_no_tax_before_first_date": "Keine USt, weil vor Stichtag 1.1.2020",
}

# file name, arguments of kassenbuch.py; exports are written to export.csv
COMMANDS = {
    "show.txt": ["show"],
    "show-2020.txt": ["show", "--from", "2020-01-01", "--until", "2020-12-31"],
    "export-invoices.csv": ["export", "invoices", "export.csv"],
    "export-book.csv": ["export", "book", "export.csv"],
    "receipt-before-tax.txt": ["receipt", "1"],
    "receipt-tax.txt": ["receipt", "3"],
    "receipt-intern.txt": ["receipt", "5"],
}


def make_database(path: Path, cfg) -> None:
    """
    fixtures/old_database.sql (invoices 1, 2 without tax) and invoices with tax

    The data must stay the same: fixtures/expected/ contains the output for exactly these sales.

    :param path: database file, must not exist yet
    :param cfg: configuration with the tax rates in UST
    """
    from FabLabKasse.kassenbuch import Buchung, Kasse, Kunde, Rechnung, Steuerregeln

    con = sqlite3.connect(path)
    con.executescript((HERE / "fixtures" / "old_database.sql").read_text("utf-8"))
    con.close()
    Steuerregeln.setzen(Steuerregeln.from_config(cfg))
    kasse = Kasse(str(path))
    kasse.cur.execute("UPDATE kunde SET steuer_tag = 'intern' WHERE id = 2")

    def sale(date, positions, account=None, client=None):
        """
        store a sale like the GUI does

        :param date: date and time of the sale
        :param positions: [(product number, article, price, quantity, unit)]
        :param account: account that received the money; None if client is given
        :param client: number of the client account that pays
        """
        rechnung = Rechnung(datum=date)
        for ref, article, price, quantity, unit in positions:
            rechnung.add_position(
                article,
                Decimal(price),
                anzahl=Decimal(quantity),
                einheit=unit,
                produkt_ref=ref,
            )
        if client:
            kunde = Kunde.load_from_id(client, kasse.cur)
            rechnung.store(kasse.cur, steuer_tag=kunde.steuer_tag)
            kunde.add_buchung(-rechnung.summe, rechnung=rechnung.id, datum=date)
            kunde.store(kasse.cur)
            kasse.con.commit()
            return
        rechnung.store(kasse.cur)
        kasse.buchen(
            [
                Buchung(account, rechnung.summe, rechnung=rechnung.id, datum=date),
                Buchung("Besucher", -rechnung.summe, rechnung=rechnung.id, datum=date),
            ]
        )

    cart = [
        ("0601", "Universalkonzentrat für Ultraschallreiniger", "0.01", "0.12", "ml"),
        ("1234", "Klettband, doppelseitig 16mm schwarz", "2.5", "2", "Meter"),
        ("9996", "Rundung", "1", "-0.0012", "Euro"),
    ]
    sale(datetime(2020, 2, 3, 10, 15), cart, "FAUKarte")  # 3
    sale(datetime(2020, 2, 3, 11, 0), cart, "Handkasse")  # 4
    sale(datetime(2020, 3, 1, 9, 30), cart, client=2)  # 5, intern
    sale(datetime(2020, 3, 1, 9, 45), cart, client=3)  # 6
    date = datetime(2020, 3, 31, 20, 0)
    kasse.buchen(
        [
            Buchung("Handkasse", Decimal(-5), kommentar="Einzahlung Bank", datum=date),
            Buchung("Bank", Decimal(5), kommentar="Einzahlung Bank", datum=date),
        ]
    )
    sale(datetime(2021, 7, 1, 0, 0), cart, "FAUKarte")  # 7, next tax rate
    kasse.con.close()


def main() -> int:
    """
    compare (or with --update: save) the output of all COMMANDS

    :return: exit code, 1 if an output differs
    """
    update = sys.argv[1:] == ["--update"]
    cfg = RawConfigParser()
    cfg.read(APP / "config.ini.example", encoding="utf-8")
    cfg["general"]["db_file"] = "test.sqlite3"
    cfg["umsatzsteuer"] = UST
    status = 0
    workdir = Path(tempfile.mkdtemp(prefix="output-"))
    try:
        # a copy, because kassenbuch.py always uses the config.ini next to it
        app = workdir / "FabLabKasse"
        shutil.copytree(
            APP, app, ignore=shutil.ignore_patterns("*.sqlite3", "config.ini", "out")
        )
        with open(app / "config.ini", "w", encoding="utf-8") as f:
            cfg.write(f)
        make_database(app / "test.sqlite3", cfg)
        env = dict(
            os.environ,
            LANG="de_DE.UTF-8",
            PYTHONIOENCODING="UTF-8",
            PYTHONPATH=str(workdir),
        )
        env.pop("LC_ALL", None)
        for name, args in COMMANDS.items():
            proc = subprocess.run(
                [sys.executable, "kassenbuch.py", *args],
                cwd=app,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
            )
            output = proc.stdout.decode("utf-8")
            if proc.returncode != 0:
                output += "exit code != 0\n" + proc.stderr.decode("utf-8")
            elif args[0] == "export":
                output = (app / "export.csv").read_bytes().decode("utf-8")
            # line ends of the CSV files; time of the report
            output = output.replace("\r\n", "\n")
            output = re.sub(r"(?m)^(Kassenstand am) [-0-9 :.]+:$", r"\1 NOW:", output)
            file = EXPECTED / name
            if update:
                EXPECTED.mkdir(exist_ok=True)
                file.write_text(output, encoding="utf-8")
                print(f"saved {file}")
                continue
            expected = file.read_text(encoding="utf-8")
            if output == expected:
                print(f"PASS: output: kassenbuch.py {' '.join(args)}")
                continue
            status = 1
            for line in difflib.unified_diff(
                expected.splitlines(),
                output.splitlines(),
                "expected",
                "now",
                lineterm="",
            ):
                print("    " + line)
            print(f"FAIL: output: kassenbuch.py {' '.join(args)} | differs, see above")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
