#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# FabLabKasse, a Point-of-Sale Software for FabLabs and other public and trust-based workshops.
# Copyright (C) 2015  Patrick Kanzler <patrick.kanzler@fablab.fau.de>
#
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU
# General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without
# even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program. If not,
# see <http://www.gnu.org/licenses/>.

"""unittests for kassenbuch.py"""
from __future__ import unicode_literals

import unittest
from .kassenbuch import (
    Kasse,
    Kunde,
    Buchung,
    Rechnung,
    NoDataFound,
    parse_args,
)
from .kassenbuch import argparse_parse_date, argparse_parse_currency
from .kassenbuch import Steuerregeln, UstAnzeige, round_cents, main
from .kassenbuch import UstError, ZahlungsartError
from hypothesis import given, reproduce_failure
from hypothesis.strategies import text, datetimes
import dateutil
from datetime import datetime, timedelta
from decimal import Decimal
import subprocess
import os
import random
import tempfile
from pathlib import Path
import csv
import io
from unittest import mock
from configparser import ConfigParser
from decimal import localcontext, ROUND_DOWN
from fractions import Fraction
from hypothesis.strategies import decimals


class KassenbuchTestCase(unittest.TestCase):
    """unittests for kassenbuch.py"""

    def test_argparse(self):
        """
        test the argparser
        """
        # test show
        args = parse_args("show".split(" "))
        self.assertEqual(args.action, "show")
        self.assertFalse(args.hide_receipts)
        self.assertIsNone(args.from_date)
        self.assertIsNone(args.until_date)
        args = parse_args("show --hide-receipts".split(" "))
        self.assertEqual(args.action, "show")
        self.assertTrue(args.hide_receipts)
        self.assertIsNone(args.from_date)
        self.assertIsNone(args.until_date)
        args = parse_args(["show", "--hide-receipts", "--from", "2016-12-31 13:37:42"])
        self.assertEqual(args.action, "show")
        self.assertTrue(args.hide_receipts)
        self.assertEqual(args.from_date, dateutil.parser.parse("2016-12-31 13:37:42"))
        self.assertIsNone(args.until_date)
        args = parse_args(
            "show --hide-receipts " "--from 2016-12-31 " "--until 2017-1-23".split(" ")
        )
        self.assertEqual(args.action, "show")
        self.assertTrue(args.hide_receipts)
        self.assertEqual(args.from_date, dateutil.parser.parse("2016-12-31"))
        self.assertEqual(args.until_date, dateutil.parser.parse("2017-1-23"))

        # test ensure_dummy_db
        args = parse_args("--ensure-dummy-db show".split(" "))
        self.assertTrue(args.ensure_dummy_db)
        args = parse_args("show".split(" "))
        self.assertFalse(args.ensure_dummy_db)
        # TODO more tests: Everytime you fix a bug in argparser, add a test

    def test_shell_interface(self):
        """
        test calling kassenbuch.py from shell
        """

        def call_kb(command: str) -> str:
            """
            call kassenbuch.py --ensure-dummy-db $command

            command is a single string containing the space-separated arguments

            Return value is the script output.

            Raise an exception if the script doesn't return with 0.

            Note that this requires that the database name in config.ini is set to "development.sqlite3"
            """
            path_to_here = os.path.dirname(os.path.realpath(__file__))
            cmd = [
                path_to_here + "/kassenbuch.py",
                "--ensure-dummy-db",
            ] + command.split(" ")
            cmd_bytes = [x.encode("UTF-8") for x in cmd]
            # the client commands only find config.ini in the current directory
            result = subprocess.run(
                cmd_bytes, encoding="UTF-8", capture_output=True, cwd=path_to_here
            )
            self.assertEqual(result.returncode, 0, "Command failed: " + repr(result))
            return result.stdout

        call_kb("summary")
        call_kb("show")
        call_kb("client list")
        randstr = str(random.randint(0, int(1e30)))
        comment = "My Comment Äöü " + randstr
        call_kb("transfer TestA TestB 123.45 " + comment)
        result_show = call_kb("show")
        self.assertTrue(comment in result_show)
        with tempfile.TemporaryDirectory() as d:
            call_kb(f"export book {d}/book.csv")
            self.assertTrue(comment in Path(f"{d}/book.csv").read_text())
            call_kb(f"export invoices {d}/invoices.csv")
            # output of invoices is currently not tested

        # client charge / payup: the comment must not be stored as invoice number
        kasse = Kasse(
            os.path.dirname(os.path.realpath(__file__)) + "/development.sqlite3"
        )
        client_id = Kunde("test_" + randstr, schuldengrenze=Decimal(0)).store(kasse.cur)
        kasse.con.commit()
        call_kb(f"client payup {client_id} 5 {comment}")
        call_kb(f"client charge {client_id} 2 42")
        client = Kunde.load_from_id(client_id, kasse.cur)
        kasse.con.close()
        self.assertEqual(
            [(b.betrag, b.rechnung, b.kommentar) for b in client.buchungen],
            [(Decimal(5), None, comment), (Decimal(-2), None, "42")],
        )

    def test_parsing(self):
        """test argument parsing helper"""
        self.assertEqual(argparse_parse_currency(" 13,37€ "), Decimal("13.37"))
        self.assertAlmostEqual(
            argparse_parse_date("today"), datetime.today(), delta=timedelta(minutes=5)
        )
        self.assertAlmostEqual(
            argparse_parse_date("yesterday"),
            datetime.today() - timedelta(1),
            delta=timedelta(minutes=5),
        )
        self.assertEqual(
            argparse_parse_date("2016-12-31 13:37:42"),
            dateutil.parser.parse("2016-12-31 13:37:42"),
        )

    def test_accounting_database_setup(self):
        """tests the creation of the accounting database"""
        kasse = Kasse(sqlite_file=":memory:")
        kasse.con.commit()
        # TODO check the database instead of the functions of Kasse
        self.assertFalse(kasse.kunden)
        self.assertFalse(kasse.rechnungen)
        self.assertFalse(kasse.buchungen)

    @given(clientname=text())
    def test_accounting_database_client_creation(self, clientname):
        """very basically test the creation of a new client"""
        kasse = Kasse(sqlite_file=":memory:")
        self.assertFalse(kasse.kunden)
        # TODO thouroughly test client creation, this seems to be fishy somewhere
        bob = Kunde(clientname, schuldengrenze=0)
        bob.store(cur=kasse.cur)
        kasse.con.commit()
        try:
            Kunde.load_from_name(clientname, kasse.cur)
        except NoDataFound:
            self.fail("client entry in database has not been created")
        # TODO test integrity checking (no double creation of same ID)
        # TODO code crashes when reading Kunde with "None" in e.g. schuldengrenze

    @given(
        from_date=datetimes(),
        until_date=datetimes(),
    )
    def test_datestring_generator(self, from_date, until_date):
        """test the datestring_generator in Kasse"""
        # Test removed because it was just a 1:1 copy of the code.
        # This function is not tested separately, but indirectly via the test of get_rechnungen.
        pass

    @given(
        rechnung_date=datetimes(min_value=datetime(1900, 1, 1)),
        from_date=datetimes(min_value=datetime(1900, 1, 1)),
        until_date=datetimes(min_value=datetime(1900, 1, 1)),
    )
    def test_get_rechnungen(self, rechnung_date, from_date, until_date):
        """test the get_rechnungen function"""
        kasse = Kasse(sqlite_file=":memory:")
        rechnung = Rechnung(datum=rechnung_date)
        rechnung.store(kasse.cur)
        kasse.con.commit()

        query = kasse.get_rechnungen(from_date, until_date)
        if from_date <= rechnung_date < until_date:
            self.assertTrue(query)
        else:
            self.assertFalse(query)

    @given(
        buchung_date=datetimes(min_value=datetime(1900, 1, 1)),
        from_date=datetimes(min_value=datetime(1900, 1, 1)),
        until_date=datetimes(min_value=datetime(1900, 1, 1)),
    )
    def test_get_buchungen(self, buchung_date, from_date, until_date):
        """test the get_buchungen function"""
        kasse = Kasse(sqlite_file=":memory:")
        rechnung = Rechnung(datum=buchung_date)
        rechnung.store(kasse.cur)
        buchung = Buchung(
            konto="somewhere",
            betrag="0",
            rechnung=rechnung.id,
            kommentar="Passing By And Thought I'd Drop In",
            datum=buchung_date,
        )
        buchung._store(kasse.cur)
        kasse.con.commit()

        query = kasse.get_buchungen(from_date, until_date)
        if from_date <= buchung_date < until_date:
            self.assertTrue(query)
        else:
            self.assertFalse(query)


class UstTestCase(unittest.TestCase):
    """test showing the included tax (Umsatzsteuer) and the payment method"""

    UST_FROM = datetime(2027, 1, 1)
    BEFORE = datetime(2026, 12, 31, 23, 59, 59)

    def setUp(self):
        """create a database with invoices before and after the tax starts"""
        Steuerregeln.setzen(Steuerregeln({self.UST_FROM: Decimal(19)}))
        # read from config.ini again in other tests
        self.addCleanup(Steuerregeln.setzen, None)
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.db_file = tempdir.name + "/test.sqlite3"
        self.kasse = Kasse(self.db_file)
        self.addCleanup(self.kasse.con.close)
        cur = self.kasse.cur

        def rechnung(date, prices):
            r = Rechnung(datum=date)
            for price in prices:
                r.add_position("Testartikel", Decimal(price))
            r.store(cur)
            self.kasse.con.commit()
            return r

        def pay_faucard(r, konto="FAUKarte"):
            self.kasse.buchen(
                [
                    Buchung(konto, r.summe, rechnung=r.id, datum=r.datum),
                    Buchung("Besucher", -r.summe, rechnung=r.id, datum=r.datum),
                ]
            )

        # 1: before the tax starts
        pay_faucard(rechnung(self.BEFORE, ["1.50", "1.00"]))
        # 2: rounding per line differs from rounding the total
        pay_faucard(rechnung(self.UST_FROM, ["0.10", "0.10", "0.10"]))
        # 3: paid on a client account, with a negative position
        r3 = rechnung(self.UST_FROM, ["2.00", "-0.50"])
        kunde = Kunde("testkunde", schuldengrenze=Decimal(100))
        kunde.store(cur)
        self.kunde_id = kunde.id
        kunde.add_buchung(-r3.summe, rechnung=r3.id)
        # wrong entry as written by older versions of "client payup" with comment "3"
        kunde.add_buchung(Decimal(5), rechnung=3)
        kunde.store(cur)
        # 4: paid in cash
        pay_faucard(rechnung(self.UST_FROM, ["1.00"]), konto="Handkasse")
        # a transfer is not a sale
        self.kasse.buchen(
            [
                Buchung("A", Decimal(1), kommentar="Umbuchung", datum=self.UST_FROM),
                Buchung("B", Decimal(-1), kommentar="Umbuchung", datum=self.UST_FROM),
            ]
        )
        self.kasse.con.commit()

    def config(self, **ust_settings) -> ConfigParser:
        """configuration with the test database and the given [umsatzsteuer] settings"""
        cfg = ConfigParser()
        cfg["general"] = {"db_file": self.db_file}
        if ust_settings:
            cfg["umsatzsteuer"] = ust_settings
        return cfg

    def ust_config(self, **settings) -> ConfigParser:
        """configuration with 19 % from 2027-01-01 and the given further settings"""
        return self.config(**{"2027-01-01": "19"}, **settings)

    def export(self, what, cfg):
        """return the rows of the CSV export, without empty lines"""
        output = io.StringIO()
        args = parse_args(["export", what, os.devnull])
        args.outfile.close()
        args.outfile = output
        cwd = os.getcwd()
        # main() sets the rules from cfg; restore those of the test afterwards
        regeln = Steuerregeln.aktuell()
        try:
            with mock.patch(
                "FabLabKasse.kassenbuch.parse_args", return_value=args
            ), mock.patch(
                "FabLabKasse.kassenbuch.scriptHelper.getConfig", return_value=cfg
            ):
                main()
        finally:
            os.chdir(cwd)
            Steuerregeln.setzen(regeln)
        return [row for row in csv.reader(io.StringIO(output.getvalue())) if row]

    def test_round_cents(self):
        """test calculation and rounding, also symmetric for negative amounts"""
        ust = Steuerregeln({self.UST_FROM: Decimal(19)})
        for amount, expected in [
            ("1.00", "0.16"),
            ("119.00", "19.00"),
            ("-1.00", "-0.16"),
            ("0.00", "0.00"),
            ("-0.01", "0.00"),
            ("0.595", "0.10"),  # exactly 0.095
            ("-0.595", "-0.10"),
            ("19.89", "3.18"),  # receipt from REWE
            ("1234567.89", "197115.88"),
            # rounding rule: down if the digit after the cents is at most 4, else up
            ("0.0595", "0.01"),  # tax 0.0095
            ("0.05355", "0.01"),  # tax 0.00855
            ("0.0297", "0.00"),  # tax 0.004742...
            ("0.02975", "0.00"),  # tax 0.00475
            ("0.11305", "0.02"),  # tax 0.01805
            ("-0.0297", "0.00"),
            ("-0.05355", "-0.01"),
        ]:
            self.assertEqual(
                str(ust.included(Decimal(amount), self.UST_FROM)), expected
            )
        # 7 %, receipt from REWE
        ust7 = Steuerregeln({self.UST_FROM: Decimal("7.0")})
        self.assertEqual(
            ust7.included(Decimal("59.72"), self.UST_FROM), Decimal("3.91")
        )
        self.assertEqual(ust7.title, "Ust (7.0%)")
        # independent of the decimal context
        with localcontext() as ctx:
            ctx.prec = 3
            ctx.rounding = ROUND_DOWN
            self.assertEqual(
                ust.included(Decimal("1234567.89"), self.UST_FROM),
                Decimal("197115.88"),
            )
        self.assertEqual(round_cents(Fraction(-1, 1000)).as_tuple().sign, 0)

    @given(decimals(min_value=-(10**9), max_value=10**9, places=4))
    def test_storno(self, amount):
        """the tax of a cancellation invoice exactly cancels the tax of the original"""
        ust = Steuerregeln({self.UST_FROM: Decimal(19)})
        tax = ust.included(amount, self.UST_FROM)
        self.assertEqual(ust.included(-amount, self.UST_FROM), -tax)
        # and the tax differs from the exact value by at most half a cent
        exact = Fraction(amount) * 19 / 119
        self.assertLessEqual(abs(Fraction(tax) - exact), Fraction(1, 200))

    def test_exact_amounts(self):
        """amounts that are too large, or invoice totals that Decimal rounded, are refused"""
        ust = Steuerregeln({self.UST_FROM: Decimal(19)})
        self.assertEqual(
            ust.included(Decimal(10**9), self.UST_FROM), Decimal("159663865.55")
        )
        for invalid in [Decimal(10**9) + Decimal("0.01"), Decimal("NaN"), 1.5]:
            with self.assertRaises(UstError, msg=invalid):
                ust.included(invalid, self.UST_FROM)
        r = Rechnung(datum=self.UST_FROM)
        r.add_position("A", Decimal("1.00"))
        self.assertEqual(r.summe_exact(), 1)
        # 37 significant digits: the Decimal product is rounded (precision 28)
        r.add_position(
            "B", Decimal("1.234567890123456789"), anzahl=Decimal("1.234567890123456789")
        )
        with self.assertRaisesRegex(UstError, "rounded"):
            r.ust

    def test_config(self):
        """test reading the settings from config.ini"""
        # without section [umsatzsteuer]: no tax, and no tax column
        regeln = Steuerregeln.from_config(self.config())
        self.assertEqual(regeln.rates, [])
        self.assertIsNone(regeln.included(Decimal(1), datetime(2030, 1, 1)))
        self.assertFalse(any(vars(UstAnzeige.from_config(self.config())).values()))
        # with it: every output shows the tax unless switched off
        regeln = Steuerregeln.from_config(self.ust_config())
        self.assertEqual(regeln.rates, [(self.UST_FROM, Decimal(19))])
        self.assertEqual(regeln.title, "Ust (19%)")
        self.assertTrue(all(vars(UstAnzeige.from_config(self.ust_config())).values()))
        anzeige = UstAnzeige.from_config(self.ust_config(show_bookings="off"))
        self.assertFalse(anzeige.show_bookings)
        self.assertTrue(anzeige.show_invoices)
        for invalid, regex in [
            ({"2027-01-01": "19", "export_book": "vielleicht"}, "Not a boolean"),
            ({"2027-01-01": "neunzehn"}, "invalid line 2027-01-01"),
            ({"2027-01-01": "119"}, "between 0 and 100"),
            ({"2027-01-01": "-1"}, "between 0 and 100"),
            ({"01.01.2027": "19"}, "unknown setting '01.01.2027'"),
            ({"percent": "19", "from": "2027-01-01"}, "replaced by one line per"),
            ({"show_invoices": "on"}, "no tax rate"),
            (
                {"2027-01-01": "19", "text_no_tax_before_first_date": ""},
                "'text_no_tax_before_first_date' must not be empty",
            ),
            (
                {"2027-01-01": "19", "export_text_no_tax_before_first_date": '" "'},
                "'export_text_no_tax_before_first_date' must not be empty",
            ),
            (
                {"2027-01-01": "19", "text_no_tax_before_first_date": "a\nb"},
                "must be a single line",
            ),
        ]:
            with self.assertRaisesRegex(ValueError, regex, msg=invalid):
                Steuerregeln.from_config(self.config(**invalid))

    def test_config_texts(self):
        """test reading the texts for invoices before the first rate"""
        regeln = Steuerregeln.from_config(self.ust_config())
        self.assertIsNone(regeln.text_no_tax_before_first_date)
        self.assertIsNone(regeln.export_text_no_tax_before_first_date)
        for value in [
            "Keine USt, weil vor Stichtag 1.1.2027",
            '"Keine USt, weil vor Stichtag 1.1.2027"',
            "'Keine USt, weil vor Stichtag 1.1.2027'",
            ' " Keine USt, weil vor Stichtag 1.1.2027 " ',
        ]:
            regeln = Steuerregeln.from_config(
                self.ust_config(
                    text_no_tax_before_first_date=value,
                    export_text_no_tax_before_first_date=value,
                )
            )
            self.assertEqual(
                regeln.text_no_tax_before_first_date,
                "Keine USt, weil vor Stichtag 1.1.2027",
                msg=value,
            )
            self.assertEqual(
                regeln.export_text_no_tax_before_first_date,
                "Keine USt, weil vor Stichtag 1.1.2027",
                msg=value,
            )
        # quotes inside the text are kept
        regeln = Steuerregeln.from_config(
            self.ust_config(text_no_tax_before_first_date='Keine "USt"')
        )
        self.assertEqual(regeln.text_no_tax_before_first_date, 'Keine "USt"')

    def test_texts_no_tax(self):
        """the configured texts replace "-----" only for invoices before the first rate"""
        snapshot_time = datetime(2027, 2, 1)
        text = "Keine USt, weil vor Stichtag 1.1.2027"
        csv_text = "keine USt, vor Stichtag"

        def show():
            return self.kasse.to_string(
                snapshot_time=snapshot_time,
                show_ust_bookings=True,
                show_ust_invoices=True,
            )

        default_show = show()
        default_csv = self.export("invoices", self.ust_config())
        default_book = self.export("book", self.ust_config())

        # mail text: exactly the line "davon Ust (19%): -----" is replaced
        Steuerregeln.setzen(
            Steuerregeln(
                {self.UST_FROM: Decimal(19)}, text_no_tax_before_first_date=text
            )
        )
        self.assertEqual(
            show(), default_show.replace("davon Ust (19%): -----\n", text + "\n")
        )
        self.assertEqual(default_show.count("davon Ust (19%): -----\n"), 1)
        # bookings still show "-----"
        self.assertEqual(
            len([l for l in show().split("\n") if "----- Rechnung: 1" in l]), 2
        )
        # the CSV has its own setting
        self.assertEqual(
            self.export(
                "invoices", self.ust_config(text_no_tax_before_first_date=text)
            ),
            default_csv,
        )

        # CSV: only "-----" in the line "Summe" of invoice 1 is replaced
        rows = self.export(
            "invoices",
            self.ust_config(export_text_no_tax_before_first_date=csv_text),
        )
        expected = [list(row) for row in default_csv]
        for row in expected:
            if row[0] == "1" and row[2] == "Summe":
                self.assertEqual(row[-1], "-----")
                row[-1] = csv_text
        self.assertEqual(rows, expected)
        self.assertEqual(
            self.export(
                "book",
                self.ust_config(
                    text_no_tax_before_first_date=text,
                    export_text_no_tax_before_first_date=csv_text,
                ),
            ),
            default_book,
        )
        # the mail text has its own setting
        Steuerregeln.setzen(
            Steuerregeln(
                {self.UST_FROM: Decimal(19)},
                export_text_no_tax_before_first_date=csv_text,
            )
        )
        self.assertEqual(show(), default_show)

    def test_rate_history(self):
        """each invoice and booking includes the tax at the rate of its date"""
        regeln = Steuerregeln(
            {
                datetime(2028, 7, 1): Decimal(16),
                self.UST_FROM: Decimal(19),
                datetime(2029, 1, 1): Decimal(0),
            }
        )
        self.assertEqual(regeln.title, "Ust (19%, 16%, 0%)")
        for date, expected in [
            (self.BEFORE, None),
            (self.UST_FROM, Decimal("0.16")),
            (datetime(2028, 6, 30, 23, 59, 59), Decimal("0.16")),
            (datetime(2028, 7, 1), Decimal("0.14")),  # 1.00 * 16/116 = 0.1379...
            (datetime(2029, 1, 1), Decimal("0.00")),
            (datetime(2040, 1, 1), Decimal("0.00")),
        ]:
            self.assertEqual(regeln.included(Decimal("1.00"), date), expected, date)

        Steuerregeln.setzen(regeln)
        r = Rechnung(datum=datetime(2028, 7, 1))
        r.add_position("Testartikel", Decimal("1.00"))
        self.assertEqual(r.ust, Decimal("0.14"))
        self.assertIn("davon Ust (16%): 0,14 EUR\n", r.to_string(show_ust=True))
        self.assertNotIn("Ust", r.to_string())
        r = Rechnung(datum=self.BEFORE)
        r.add_position("Testartikel", Decimal("1.00"))
        self.assertIsNone(r.ust)
        self.assertIn("davon Ust (19%, 16%, 0%): -----\n", r.to_string(show_ust=True))
        b = Buchung("FAUKarte", Decimal("1.00"), rechnung=1, datum=datetime(2028, 7, 1))
        self.assertEqual(b.ust, Decimal("0.14"))
        self.assertIsNone(Buchung("A", Decimal("1.00"), kommentar="Umbuchung").ust)

    def test_rules_from_config(self):
        """the rules are read from config.ini once, on first use"""
        Steuerregeln.setzen(None)
        with mock.patch(
            "FabLabKasse.kassenbuch.scriptHelper.getConfig",
            return_value=self.config(**{"2027-01-01": "7"}),
        ) as get_config:
            r = Rechnung.load_from_id(4, self.kasse.cur)
            self.assertEqual(r.ust, Decimal("0.07"))
            self.assertEqual(r.ust_title, "Ust (7%)")
            self.assertEqual(Steuerregeln.aktuell().title, "Ust (7%)")
        get_config.assert_called_once_with()

    def test_zahlungsart(self):
        """test finding the payment method of invoices"""
        self.assertEqual(
            {r.id: r.zahlungsart for r in self.kasse.rechnungen},
            {
                1: "bezahlt mit FAUKarte",
                2: "bezahlt mit FAUKarte",
                3: f"gebucht auf Kunde {self.kunde_id}",
                4: "bezahlt mit Handkasse",
            },
        )
        # a single invoice, as for "client show" and "receipt"
        cur = self.kasse.cur
        for rid, expected in [
            (3, f"gebucht auf Kunde {self.kunde_id}"),
            (4, "bezahlt mit Handkasse"),
        ]:
            self.assertEqual(Rechnung.load_from_id(rid, cur).zahlungsart, expected)
        kunde = Kunde.load_from_id(self.kunde_id, cur)
        self.assertIn(
            f"Zahlungsart: gebucht auf Kunde {self.kunde_id}", kunde.to_string(cur=cur)
        )
        # not loaded from the database: unknown, not shown
        r = Rechnung(datum=self.UST_FROM)
        r.add_position("Testartikel", Decimal("1.00"))
        with self.assertRaisesRegex(ZahlungsartError, "not loaded from the database"):
            r.zahlungsart
        self.assertNotIn("Zahlungsart", r.to_string())

    def test_zahlungsart_errors(self):
        """an invoice without payment, with two payments or a wrong amount is an error"""
        cur = self.kasse.cur

        def check(regex, rid):
            # loading works, the error is raised when the payment method is used
            rechnungen = self.kasse.rechnungen
            with self.assertRaisesRegex(ZahlungsartError, regex):
                [r.zahlungsart for r in rechnungen]
            with self.assertRaisesRegex(ZahlungsartError, regex):
                Rechnung.load_from_id(rid, cur).zahlungsart
            # show and export stop with an error message
            for action in [
                lambda: self.export("invoices", self.ust_config()),
                lambda: self.export("invoices", self.config()),
            ]:
                with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                    action()
            with self.assertRaises(ZahlungsartError):
                self.kasse.to_string(snapshot_time=datetime(2027, 2, 1))

        r = Rechnung(datum=self.UST_FROM)
        r.add_position("Testartikel", Decimal("2.00"))
        r.store(cur)
        self.kasse.con.commit()
        check(f"invoice {r.id} has no payment", r.id)
        self.kasse.buchen(
            [
                Buchung("FAUKarte", Decimal(2), rechnung=r.id, datum=r.datum),
                Buchung("Besucher", Decimal(-2), rechnung=r.id, datum=r.datum),
                Buchung("Handkasse", Decimal(2), rechnung=r.id, datum=r.datum),
                Buchung("Besucher", Decimal(-2), rechnung=r.id, datum=r.datum),
            ]
        )
        check(f"invoice {r.id} has 2 payments", r.id)
        self.kasse.buchen(
            [
                Buchung("FAUKarte", Decimal(1), rechnung=1, datum=r.datum),
                Buchung("Besucher", Decimal(-1), rechnung=1, datum=r.datum),
            ]
        )
        check("invoice 1: booking of 1(.00)? on FAUKarte does not match", 1)

    def test_export_invoices(self):
        """test the CSV export of invoices"""
        without_ust = self.export("invoices", self.config())
        self.assertEqual(without_ust[0][-1], "ZAHLUNGSART")
        self.assertEqual(
            [row[-1] for row in without_ust[1:]],
            ["bezahlt mit FAUKarte"] * 5
            + [f"gebucht auf Kunde {self.kunde_id}"] * 2
            + ["bezahlt mit Handkasse"],
        )
        # positions without tax, an extra line per invoice with total and tax
        rows = self.export("invoices", self.ust_config())
        self.assertEqual(rows[0], without_ust[0] + ["Ust (19%)"])
        totals = [row for row in rows if row[2] == "Summe"]
        self.assertEqual(
            [(row[0], row[6], row[-1]) for row in totals],
            [
                ("1", "2,50", "-----"),
                ("2", "0,30", "0,05"),
                ("3", "1,50", "0,24"),
                ("4", "1,00", "0,16"),
            ],
        )
        positions = [row for row in rows[1:] if row[2] != "Summe"]
        self.assertEqual([row[-1] for row in positions], [""] * 8)
        self.assertEqual([row[:-1] for row in positions], without_ust[1:])
        # switched off
        rows = self.export("invoices", self.ust_config(export_invoices="off"))
        self.assertEqual(rows, without_ust)

    def test_export_book(self):
        """test the CSV export of bookings"""
        without_ust = self.export("book", self.config())
        rows = self.export("book", self.ust_config())
        self.assertEqual(
            [row[-1] for row in rows],
            [
                "Ust (19%)",
                "-----",
                "-----",
                "0,05",
                "-0,05",
                "0,16",
                "-0,16",
                "-----",
                "-----",
            ],
        )
        self.assertEqual([row[:-1] for row in rows], without_ust)
        self.assertEqual(
            self.export("book", self.ust_config(export_book="off")), without_ust
        )

    def test_invalid_config_exits(self):
        """the export stops with an error if the settings are invalid"""
        cfg = self.config(**{"01.01.2027": "19"})
        with self.assertRaises(SystemExit):
            self.export("book", cfg)

    def test_show(self):
        """test the text output"""
        # the date must be in the past, regardless of when this test is run
        snapshot_time = datetime(2027, 2, 1)

        def show(bookings=True, invoices=True):
            return self.kasse.to_string(
                snapshot_time=snapshot_time,
                show_ust_bookings=bookings,
                show_ust_invoices=invoices,
            )

        def positions(text):
            return [l for l in text.split("\n") if "Testartikel" in l]

        without_ust = self.kasse.to_string(snapshot_time=snapshot_time)
        self.assertNotIn("Ust", without_ust)
        self.assertEqual(without_ust.count("Zahlungsart: bezahlt mit FAUKarte"), 2)
        self.assertIn(f"Zahlungsart: gebucht auf Kunde {self.kunde_id}", without_ust)
        self.assertIn("Zahlungsart: bezahlt mit Handkasse", without_ust)

        text = show()
        # positions unchanged, tax below the total
        self.assertEqual(positions(text), positions(without_ust))
        for total in ["-----", "0,05 EUR", "0,24 EUR", "0,16 EUR"]:
            self.assertIn(f"davon Ust (19%): {total}\n", text)
        self.assertNotIn("SUMME    Ust (19%)", text)
        self.assertIn("Ust (19%) BESCHREIBUNG", text)
        self.assertEqual(
            len([l for l in text.split("\n") if "----- Umbuchung" in l]), 2
        )

        text = show(invoices=False)
        self.assertNotIn("davon", text)
        self.assertIn("Ust (19%) BESCHREIBUNG", text)
        text = show(bookings=False)
        self.assertNotIn("Ust (19%) BESCHREIBUNG", text)
        self.assertIn("davon Ust (19%)", text)
