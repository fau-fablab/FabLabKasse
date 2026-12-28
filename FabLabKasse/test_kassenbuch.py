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
from .kassenbuch import Steuerregeln, Steuerblock, Steuersatz, UstAnzeige
from .kassenbuch import round_cents, main
from .kassenbuch import UstError, ZahlungsartError, KassenbuchDataError, date2str
from hypothesis import given, reproduce_failure
from hypothesis.strategies import text, datetimes
import dateutil
from datetime import datetime, timedelta
from decimal import Decimal
import subprocess
import sqlite3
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


# 19 % from 2027-01-01, as in config.ini
FLAT_19 = {"2027-01-01_percent": "19", "2027-01-01_text": "davon Ust (19%)"}


def ust19(**texts) -> Steuerregeln:
    """
    rules with 19 % from 2027-01-01, like FLAT_19

    :param texts: further arguments of Steuerregeln, e.g. text_no_tax_before_first_date
    """
    return Steuerregeln(
        [Steuerblock(datetime(2027, 1, 1), Steuersatz(19, "davon Ust (19%)"))],
        **texts,
    )


def ust19_intern(**texts) -> Steuerregeln:
    """
    like ust19(), and no tax for client accounts with tag "intern"

    :param texts: further arguments of Steuerregeln
    """
    return Steuerregeln(
        [
            Steuerblock(
                datetime(2027, 1, 1),
                Steuersatz(19, "davon Ust (19%)"),
                [("intern", Steuersatz(0, "Nicht steuerbarer Innenumsatz"))],
            )
        ],
        **texts,
    )


class KassenbuchTestCase(unittest.TestCase):
    """unittests for kassenbuch.py"""

    def setUp(self):
        """switch off the tax: these tests must not depend on config.ini"""
        # storing an invoice fixes its tax: no tax rates here, independent of config.ini
        Steuerregeln.setzen(Steuerregeln([]))
        self.addCleanup(Steuerregeln.setzen, None)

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

        Needs a config.ini with the database development.sqlite3, and adds bookings to it.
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

            # date filter
            call_kb(f"export book {d}/book.csv --from yesterday")
            self.assertTrue(comment in Path(f"{d}/book.csv").read_text())
            for date_filter in ["--from 2999-01-01", "--until 2000-01-01"]:
                for what in ["book", "invoices"]:
                    call_kb(f"export {what} {d}/{what}.csv {date_filter}")
                    lines = Path(f"{d}/{what}.csv").read_text().splitlines()
                    self.assertEqual(len(lines), 1, "only the header is expected")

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
    """
    test showing the included tax (Umsatzsteuer) and the payment method

    Each test has its own database file, see setUp(). UST_FROM is the first moment with tax,
    BEFORE is one second earlier.
    """

    UST_FROM = datetime(2027, 1, 1)
    BEFORE = datetime(2026, 12, 31, 23, 59, 59)

    def setUp(self):
        """
        create a database with invoices before and after the tax starts

        Invoices: 1 before the tax starts (FAUKarte); 2 with three small positions (FAUKarte);
        3 on the client account "testkunde" (its number is self.kunde_id); 4 in cash.
        There is also a transfer between two accounts, which is not a sale.
        """
        Steuerregeln.setzen(ust19())
        # read from config.ini again in other tests
        self.addCleanup(Steuerregeln.setzen, None)
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.db_file = tempdir.name + "/test.sqlite3"
        self.kasse = Kasse(self.db_file)
        self.addCleanup(self.kasse.con.close)
        cur = self.kasse.cur

        def rechnung(date, prices):
            """store an invoice with one "Testartikel" for each price"""
            r = Rechnung(datum=date)
            for price in prices:
                r.add_position("Testartikel", Decimal(price))
            r.store(cur)
            self.kasse.con.commit()
            return r

        def pay_faucard(r, konto="FAUKarte"):
            """store the bookings for the payment of invoice r on an account"""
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
        """
        configuration with the test database and the given [umsatzsteuer] settings

        :param ust_settings: {key: value}; none: config.ini without section [umsatzsteuer]
        """
        cfg = ConfigParser()
        cfg["general"] = {"db_file": self.db_file}
        if ust_settings:
            # read as text, like config.ini: multi-line values are indented, "%" is kept
            lines = ["[umsatzsteuer]"]
            for key, value in ust_settings.items():
                lines.append(f"{key} = " + value.replace("\n", "\n    "))
            cfg.read_string("\n".join(lines))
        return cfg

    def ust_config(self, **settings) -> ConfigParser:
        """configuration with 19 % from 2027-01-01 and the given further settings"""
        return self.config(**FLAT_19, **settings)

    def export(self, what, cfg):
        """
        run "kassenbuch.py export"

        :param what: "invoices" or "book"
        :param cfg: configuration, see config()
        :return: rows of the CSV file as lists of str, without empty lines
        """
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
        ust = ust19()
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
        ust7 = Steuerregeln(
            [Steuerblock(self.UST_FROM, Steuersatz(7, "davon Ust (7%)"))]
        )
        self.assertEqual(
            ust7.included(Decimal("59.72"), self.UST_FROM), Decimal("3.91")
        )
        self.assertEqual(ust7.title, "Ust (7%)")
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
        """
        the tax of a cancellation invoice exactly cancels the tax of the original

        :param amount: any amount, chosen by hypothesis
        """
        ust = ust19()
        tax = ust.included(amount, self.UST_FROM)
        self.assertEqual(ust.included(-amount, self.UST_FROM), -tax)
        # and the tax differs from the exact value by at most half a cent
        exact = Fraction(amount) * 19 / 119
        self.assertLessEqual(abs(Fraction(tax) - exact), Fraction(1, 200))

    def test_exact_amounts(self):
        """amounts that are too large, or invoice totals that Decimal rounded, are refused"""
        ust = ust19()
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
        r.ust_festlegen()  # as when stored
        with self.assertRaisesRegex(UstError, "rounded"):
            r.ust

    def test_config(self):
        """test reading the settings from config.ini"""
        # without section [umsatzsteuer]: no tax, and no tax column
        regeln = Steuerregeln.from_config(self.config())
        self.assertEqual(regeln.blocks, [])
        self.assertIsNone(regeln.included(Decimal(1), datetime(2030, 1, 1)))
        self.assertFalse(any(vars(UstAnzeige.from_config(self.config())).values()))
        # with it: every output shows the tax unless switched off
        regeln = Steuerregeln.from_config(self.ust_config())
        self.assertEqual(
            [
                (b.start, b.standard.percent, b.standard.text, b.tags)
                for b in regeln.blocks
            ],
            [(self.UST_FROM, Decimal(19), "davon Ust (19%)", [])],
        )
        self.assertEqual(regeln.title, "Ust (19%)")
        self.assertTrue(all(vars(UstAnzeige.from_config(self.ust_config())).values()))
        anzeige = UstAnzeige.from_config(self.ust_config(show_bookings="off"))
        self.assertFalse(anzeige.show_bookings)
        self.assertTrue(anzeige.show_invoices)
        for invalid, regex in [
            ({**FLAT_19, "export_book": "vielleicht"}, "Not a boolean"),
            ({"2027-01-01": "19"}, "'2027-01-01' was replaced by one key per rate"),
            ({"percent": "19", "from": "2027-01-01"}, "replaced by one key per rate"),
            ({"steuersaetze": "gueltig_ab: 2027-01-01"}, "replaced by one key per"),
            ({"01.01.2027": "19"}, "unknown setting '01.01.2027'"),
            ({**FLAT_19, "2027-01-01_prozent": "19"}, "unknown setting"),
            ({"show_invoices": "on"}, "no tax rate"),
            (
                {**FLAT_19, "text_no_tax_before_first_date": ""},
                "'text_no_tax_before_first_date' must not be empty",
            ),
            (
                {**FLAT_19, "export_text_no_tax_before_first_date": '" "'},
                "'export_text_no_tax_before_first_date' must not be empty",
            ),
            (
                {**FLAT_19, "text_no_tax_before_first_date": "a\nb"},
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
            """output of "kassenbuch.py show" with the tax of the invoices"""
            return self.kasse.to_string(
                snapshot_time=snapshot_time,
                show_ust_bookings=True,
                show_ust_invoices=True,
            )

        default_show = show()
        default_csv = self.export("invoices", self.ust_config())
        default_book = self.export("book", self.ust_config())

        # mail text: exactly the line "davon Ust (19%): -----" is replaced
        Steuerregeln.setzen(ust19(text_no_tax_before_first_date=text))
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
                self.assertEqual(row[-3:], ["-----", "", ""])
                row[-3] = csv_text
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
        Steuerregeln.setzen(ust19(export_text_no_tax_before_first_date=csv_text))
        self.assertEqual(show(), default_show)

    def stored(self, date, price="1.00", steuer_tag=None) -> Rechnung:
        """
        store an invoice with one position, as at a sale, and load it again

        :param date: date and time of the sale
        :param price: price of the position
        :param steuer_tag: tax tag of the client account that pays, None if there is none
        """
        r = Rechnung(datum=date)
        r.add_position("Testartikel", Decimal(price))
        r.store(self.kasse.cur, steuer_tag=steuer_tag)
        self.kasse.con.commit()
        return Rechnung.load_from_id(r.id, self.kasse.cur, load_zahlungsart=False)

    def test_rate_history(self):
        """each invoice and booking includes the tax at the rate of its date"""
        regeln = Steuerregeln(
            [
                Steuerblock(datetime(2028, 7, 1), Steuersatz(16, "davon Ust (16%)")),
                Steuerblock(self.UST_FROM, Steuersatz(19, "davon Ust (19%)")),
                Steuerblock(datetime(2029, 1, 1), Steuersatz(0, "Keine Umsatzsteuer")),
                Steuerblock(
                    datetime(2030, 1, 1),
                    Steuersatz(Decimal("16.3"), "davon Ust (16,3%)"),
                ),
            ]
        )
        # a rate of 0 is not listed in the title
        self.assertEqual(regeln.title, "Ust (19%, 16%, 16.3%)")
        for date, expected in [
            (self.BEFORE, None),
            (self.UST_FROM, Decimal("0.16")),
            (datetime(2028, 6, 30, 23, 59, 59), Decimal("0.16")),
            (datetime(2028, 7, 1), Decimal("0.14")),  # 1.00 * 16/116 = 0.1379...
            (datetime(2029, 1, 1), None),
            (datetime(2030, 1, 1), Decimal("0.14")),  # 1.00 * 16.3/116.3 = 0.1401...
            (datetime(2040, 1, 1), Decimal("0.14")),
        ]:
            self.assertEqual(regeln.included(Decimal("1.00"), date), expected, date)
        self.assertEqual(
            regeln.included(Decimal("5.00"), datetime(2030, 1, 1)), Decimal("0.70")
        )

        Steuerregeln.setzen(regeln)
        r = self.stored(datetime(2028, 7, 1))
        self.assertEqual(r.ust, Decimal("0.14"))
        # stored with the position: rate, text, tag and the unrounded tax
        p = r.positionen[0]
        self.assertEqual(
            (p["ust_prozent"], p["ust_betrag"], p["ust_text"], p["ust_tag"]),
            (Decimal(16), Decimal("0.137931"), "davon Ust (16%)", None),
        )
        self.assertIn("davon Ust (16%): 0,14 EUR\n", r.to_string(show_ust=True))
        self.assertNotIn("Ust", r.to_string())
        # bookings show the tax of their invoice
        self.kasse.buchen(
            [
                Buchung("FAUKarte", Decimal("1.00"), rechnung=r.id, datum=r.datum),
                Buchung("Besucher", Decimal("-1.00"), rechnung=r.id, datum=r.datum),
            ]
        )
        self.assertEqual(
            [b.ust for b in self.kasse.buchungen if b.rechnung == r.id],
            [Decimal("0.14"), Decimal("-0.14")],
        )
        # not loaded from the database: the tax of the invoice is not known
        b = Buchung("FAUKarte", Decimal("1.00"), rechnung=r.id, datum=r.datum)
        with self.assertRaisesRegex(KassenbuchDataError, "not loaded"):
            b.ust
        self.assertIsNone(Buchung("A", Decimal("1.00"), kommentar="Umbuchung").ust)

        r = self.stored(self.BEFORE)
        self.assertIsNone(r.ust)
        self.assertIsNone(r.positionen[0]["ust_prozent"])
        self.assertIn(
            "davon Ust (19%, 16%, 16.3%): -----\n", r.to_string(show_ust=True)
        )
        # rate 0: the text alone, no amount
        r = self.stored(datetime(2029, 1, 1))
        self.assertIsNone(r.ust)
        self.assertEqual(r.positionen[0]["ust_betrag"], Decimal(0))
        self.assertIn(
            "Summe: 1,00 EUR\nKeine Umsatzsteuer\n", r.to_string(show_ust=True)
        )
        self.assertEqual(
            r.ust_csv(str, "vorher"), [("Keine Umsatzsteuer", "Keine Umsatzsteuer")]
        )
        r = self.stored(datetime(2030, 1, 1), "5.00")
        self.assertIn("davon Ust (16,3%): 0,70 EUR\n", r.to_string(show_ust=True))

    def test_per_invoice(self):
        """the tax is rounded per invoice from the summed positions, not per position"""
        Steuerregeln.setzen(ust19())
        r = Rechnung(datum=self.UST_FROM)
        for _ in range(3):
            r.add_position("Testartikel", Decimal("0.10"))
        r.store(self.kasse.cur)
        r = Rechnung.load_from_id(r.id, self.kasse.cur, load_zahlungsart=False)
        # each position 0.015966..., rounded 0.02; the invoice 0.30 * 19/119 = 0.0478...
        self.assertEqual(
            [p["ust_betrag"] for p in r.positionen], [Decimal("0.015966")] * 3
        )
        self.assertEqual(r.ust, Decimal("0.05"))
        self.assertEqual(r.ust_zeilen(), ["davon Ust (19%): 0,05 EUR"])
        # positions with different rates (not possible at the Kasse today): one line
        # per rate and text, each rounded from its own sum
        r.positionen[2].update(ust_prozent=Decimal(7), ust_text="davon Ust (7%)")
        self.assertEqual(
            r.ust_zeilen(),
            ["davon Ust (19%): 0,03 EUR", "davon Ust (7%): 0,01 EUR"],
        )
        self.assertEqual(r.ust, Decimal("0.04"))
        # only some positions with a stored tax: error
        r.positionen[2].update(ust_prozent=None)
        with self.assertRaisesRegex(KassenbuchDataError, "only some"):
            r.ust

    def test_flat_config(self):
        """test reading the keys DATE_percent, DATE_text, DATE_TAG_percent, DATE_TAG_text"""
        regeln = Steuerregeln.from_config(
            self.config(
                **{
                    # dates are sorted, tags keep the order of the file
                    "2028-07-01_percent": "16",
                    "2028-07-01_text": "davon Ust (16%)",
                    "2028-07-01_intern_percent": "0",
                    "2028-07-01_intern_text": "Nicht steuerbarer Innenumsatz",
                    "2028-07-01_ermaessigt_percent": "8.4",
                    "2028-07-01_ermaessigt_text": "davon Ust (8,4%): Satz 1:2",
                    "2028-07-01_fau_intern_percent": "0",
                    "2028-07-01_fau_intern_text": "Nicht steuerbar",
                    "2027-01-01_percent": "19",
                    "2027-01-01_text": "davon Ust (19%)",
                    "2027-01-01_FAU_intern_percent": "0",
                    "2027-01-01_FAU_intern_text": '"Nicht steuerbarer Innenumsatz"',
                }
            )
        )
        self.assertEqual(regeln.title, "Ust (19%, 16%, 8.4%)")
        self.assertEqual(
            [
                [(b.start, b.standard.percent, b.standard.text)]
                + [(tag, satz.percent, satz.text) for tag, satz in b.tags]
                for b in regeln.blocks
            ],
            [
                [
                    (self.UST_FROM, Decimal(19), "davon Ust (19%)"),
                    # keys are read in lower case; "_" is allowed in a tag
                    ("fau_intern", Decimal(0), "Nicht steuerbarer Innenumsatz"),
                ],
                [
                    (datetime(2028, 7, 1), Decimal(16), "davon Ust (16%)"),
                    ("intern", Decimal(0), "Nicht steuerbarer Innenumsatz"),
                    # "%" and ":" in the text are kept
                    ("ermaessigt", Decimal("8.4"), "davon Ust (8,4%): Satz 1:2"),
                    ("fau_intern", Decimal(0), "Nicht steuerbar"),
                ],
            ],
        )
        july = datetime(2028, 7, 1)
        # 5.00 * 8.4 / 108.4 = 0.387...
        self.assertEqual(
            regeln.included(Decimal("5.00"), july, "ermaessigt"), Decimal("0.39")
        )
        self.assertIsNone(regeln.included(Decimal("5.00"), july, "Intern"))
        self.assertEqual(
            regeln.satz(self.UST_FROM, "FAU_Intern").text,
            "Nicht steuerbarer Innenumsatz",
        )
        # known tag, but not yet listed at this date: rate without tag
        self.assertEqual(
            regeln.satz(self.UST_FROM, "ermaessigt").text, "davon Ust (19%)"
        )
        self.assertEqual(regeln.tags, ["intern", "ermaessigt", "fau_intern"])
        self.assertEqual(regeln.tag_pruefen("INTERN"), "intern")
        self.assertIsNone(regeln.tag_pruefen(None))
        self.assertIsNone(regeln.tag_pruefen(""))
        with self.assertRaisesRegex(UstError, "unknown tax tag 'intren', known tags"):
            regeln.tag_pruefen("intren")

        def rate(percent, text="davon Ust", tag=""):
            """
            the two keys of one tax rate from 2027-01-01

            :param tag: "" or "_" and the tag, e.g. "_intern"
            """
            return {f"2027-01-01{tag}_percent": percent, f"2027-01-01{tag}_text": text}

        for invalid, regex in [
            ({"2027-01-01_percent": "19"}, "'2027-01-01_text' is missing"),
            ({"2027-01-01_text": "x"}, "'2027-01-01_percent' is missing"),
            (
                {**FLAT_19, "2027-01-01_intern_percent": "0"},
                "'2027-01-01_intern_text' is missing",
            ),
            (
                {**FLAT_19, **rate("0", tag="_intern"), "2028-07-01_intern_text": "x"},
                "'2028-07-01_percent' and '2028-07-01_text' are missing",
            ),
            (
                {"2027-13-01_percent": "19", "2027-13-01_text": "x"},
                "'2027-13-01' is not a valid date",
            ),
            (rate("19,0"), "not a number: '19,0', use a dot"),
            (rate("neunzehn"), "not a number"),
            (rate("0.19"), "did you mean 19"),
            (rate("-1"), "at least 0"),
            (rate("100"), "less than 100"),
            (rate("NaN"), "at least 0"),
            (rate("19", ""), "'2027-01-01_text' must not be empty"),
            ({**FLAT_19, **rate("0", tag="_#intern#")}, "may only contain"),
            # a tag must be listed again for every later date
            (
                {
                    **FLAT_19,
                    **rate("0", tag="_intern"),
                    "2028-07-01_percent": "16",
                    "2028-07-01_text": "davon Ust (16%)",
                },
                r"config.ini, section \[umsatzsteuer\]: tag 'intern' has a rate from "
                "2027-01-01, so it also needs one from 2028-07-01: "
                "'2028-07-01_intern_percent' and '2028-07-01_intern_text'",
            ),
            ({**FLAT_19, **rate("0", tag="_a b")}, "may only contain"),
        ]:
            with self.assertRaisesRegex(ValueError, regex, msg=invalid):
                Steuerregeln.from_config(self.config(**invalid))

    def test_tags(self):
        """the tax rate depends on the tax tag of the client account, at the time of the sale"""
        intern = Steuersatz(0, "Nicht steuerbarer Innenumsatz")
        Steuerregeln.setzen(
            Steuerregeln(
                [
                    Steuerblock(
                        self.UST_FROM,
                        Steuersatz(19, "davon Ust (19%)"),
                        [
                            ("intern", intern),
                            (
                                "ermaessigt",
                                Steuersatz(Decimal("8.4"), "davon Ust (8,4%)"),
                            ),
                        ],
                    ),
                    Steuerblock(
                        datetime(2030, 1, 1),
                        Steuersatz(16, "davon Ust (16%)"),
                        [
                            ("intern", intern),
                            ("ermaessigt", Steuersatz(5, "davon Ust (5%)")),
                        ],
                    ),
                ],
                text_no_tax_before_first_date="Keine USt, weil vor Stichtag 1.1.2027",
            )
        )
        year2030 = datetime(2030, 1, 1)
        for date, tag, line, stored_tag in [
            (self.UST_FROM, None, "davon Ust (19%): 0,24 EUR", None),
            (self.UST_FROM, "", "davon Ust (19%): 0,24 EUR", None),
            (self.UST_FROM, "intern", "Nicht steuerbarer Innenumsatz", "intern"),
            (self.UST_FROM, "INTERN", "Nicht steuerbarer Innenumsatz", "intern"),
            (self.UST_FROM, "ermaessigt", "davon Ust (8,4%): 0,12 EUR", "ermaessigt"),
            (year2030, None, "davon Ust (16%): 0,21 EUR", None),
            (year2030, "ermaessigt", "davon Ust (5%): 0,07 EUR", "ermaessigt"),
            (self.BEFORE, "intern", "Keine USt, weil vor Stichtag 1.1.2027", None),
        ]:
            r = self.stored(date, "1.50", tag)
            self.assertEqual(r.ust_zeilen(), [line], (date, tag))
            self.assertEqual(r.positionen[0]["ust_tag"], stored_tag)
        # unknown tag: error, nothing is stored
        count = len(self.kasse.rechnungen)
        for tag in ["intren", "#intern#"]:
            with self.assertRaisesRegex(UstError, "unknown tax tag"):
                self.stored(self.UST_FROM, "1.50", tag)
        self.assertEqual(len(self.kasse.rechnungen), count)

    def test_kunde_steuer_tag(self):
        """the tax tag is a separate field of the client account, not in the comment"""
        cur = self.kasse.cur
        kunde = Kunde.load_from_id(self.kunde_id, cur)
        self.assertIsNone(kunde.steuer_tag)
        self.assertIn("Steuer-Tag:     -\n", kunde.to_string(short=True))
        kunde.steuer_tag = "intern"
        kunde.store(cur)
        self.kasse.con.commit()
        kunde = Kunde.load_from_name("testkunde", cur)
        self.assertEqual(kunde.steuer_tag, "intern")
        self.assertIn("Steuer-Tag:     intern\n", kunde.to_string(short=True))
        # check of all accounts, e.g. when the GUI starts
        with self.assertRaisesRegex(
            UstError, f"client account {self.kunde_id}: unknown tax tag 'intern'"
        ):
            self.kasse.steuer_tags_pruefen()
        Steuerregeln.setzen(ust19_intern())
        self.kasse.steuer_tags_pruefen()

    def run_main(self, args, cfg):
        """
        run main() of kassenbuch.py

        :param args: list of command line arguments
        :param cfg: configuration, see config()
        :return: (stdout, stderr)
        :raise SystemExit: if main() exits with an error
        """
        cwd = os.getcwd()
        regeln = Steuerregeln.aktuell()
        try:
            with mock.patch(
                "FabLabKasse.kassenbuch.scriptHelper.getConfig", return_value=cfg
            ), mock.patch("sys.stdout", io.StringIO()) as out, mock.patch(
                "sys.stderr", io.StringIO()
            ) as err, mock.patch(
                "FabLabKasse.kassenbuch.parse_args", return_value=parse_args(args)
            ):
                main()
        finally:
            os.chdir(cwd)
            Steuerregeln.setzen(regeln)
        return out.getvalue(), err.getvalue()

    def test_client_edit_steuer_tag(self):
        """setting and removing the tax tag with "kassenbuch.py client edit" """
        cfg = self.ust_config(
            **{"2027-01-01_intern_percent": "0", "2027-01-01_intern_text": "keine"}
        )

        def edit(cfg, *last):
            """edit the account: PIN 1234, keep the rest, then the given answers"""
            answers = ["", "1234", "", "a@example.invalid", "", "", "", *last]
            with mock.patch("builtins.input", side_effect=answers) as fake_input:
                _, err = self.run_main(["client", "edit", str(self.kunde_id)], cfg)
            self.assertEqual(fake_input.call_count, len(answers))
            kunde = Kunde.load_from_id(self.kunde_id, self.kasse.cur)
            return kunde.steuer_tag, err

        self.assertEqual(edit(cfg, ""), (None, ""))
        tag, err = edit(cfg, "intren", "Intern")
        self.assertEqual(tag, "intern")
        self.assertIn("unknown tax tag 'intren'", err)
        self.assertEqual(edit(cfg, ""), ("intern", ""))  # keep
        self.assertEqual(edit(cfg, "-"), (None, ""))  # remove
        # no tags in config.ini: not asked
        self.assertEqual(edit(self.ust_config()), (None, ""))

    def kunde_neu_laden(self):
        """load the test client from the database"""
        return Kunde.load_from_id(self.kunde_id, self.kasse.cur)

    def set_pin(self, pin):
        """
        set the PIN of the test client directly, as when the database is edited by hand

        :param pin: value to store, may be invalid
        """
        kunde = self.kunde_neu_laden()
        kunde.pin = pin
        kunde.store(self.kasse.cur)
        self.kasse.con.commit()

    def test_kunde_deaktiviert(self):
        """a minus in front of the PIN deactivates an account and keeps the PIN"""
        for pin in ["1234", "0123", "0001"]:
            kunde = Kunde("x", pin=pin)
            self.assertFalse(kunde.deaktiviert)
            for _ in range(2):  # the second time has no effect
                kunde.deaktivieren()
                self.assertEqual(kunde.pin, "-" + pin)
                self.assertTrue(kunde.deaktiviert)
                self.assertEqual(kunde.pin_ohne_vorzeichen, pin)
            for _ in range(2):
                kunde.aktivieren()
                self.assertEqual(kunde.pin, pin)
                self.assertFalse(kunde.deaktiviert)
        kunde = Kunde("x", pin="0000")
        self.assertTrue(kunde.deaktiviert)
        kunde.deaktivieren()
        self.assertEqual(kunde.pin, "0000")
        with self.assertRaises(ValueError):
            kunde.aktivieren()

    # what may end up in the database when it is edited by hand
    INVALID_PINS = [
        " -1234",
        "-1234 ",
        "- 1234",
        "--1234",
        "\u20131234",  # en dash
        " 1234",
        "1234 ",
        "1234\n",
        "\u0661\u0662\u0663\u0664",  # digits, but not 0-9
        "123",
        "12345",
        "",
        123,  # 0123 without quotes in SQL
        -123,
        None,
    ]

    def test_invalid_pin(self):
        """
        accounts with an invalid PIN are deactivated and cannot be enabled

        Tests the values in INVALID_PINS. They are never corrected or changed.
        """
        cfg = self.ust_config()
        client = str(self.kunde_id)
        for pin in self.INVALID_PINS:
            with self.subTest(pin=pin):
                self.set_pin(pin)
                kunde = self.kunde_neu_laden()
                self.assertTrue(kunde.deaktiviert)
                self.assertIsNone(kunde.pin_ohne_vorzeichen)
                kunde.deaktivieren()
                self.assertEqual(kunde.pin, pin)
                out, _ = self.run_main(["client", "show", client], cfg)
                self.assertIn(f"PIN:            {pin!r} (ungültig)", out)
                self.assertIn("Status:         deaktiviert", out)
                out, _ = self.run_main(["client", "list"], cfg)
                self.assertRegex(out, r"testkunde\|.*\| deaktiviert \|")
                with self.assertRaises(SystemExit):
                    self.run_main(["client", "enable", client], cfg)
                self.assertEqual(self.kunde_neu_laden().pin, pin)

    def test_client_disable_enable(self):
        """client disable/enable/show/list: only the PIN changes"""
        cfg = self.ust_config(
            **{"2027-01-01_intern_percent": "0", "2027-01-01_intern_text": "keine"}
        )
        self.set_pin("0123")
        self.kasse.cur.execute("UPDATE kunde SET steuer_tag = 'intern'")
        self.kasse.con.commit()

        def rows():
            """everything stored about clients and invoices"""
            tables = ["kunde", "kundenbuchung", "rechnung", "position"]
            return [
                self.kasse.cur.execute(f"SELECT * FROM {t}").fetchall() for t in tables
            ]

        client = str(self.kunde_id)
        before = rows()
        out, _ = self.run_main(["client", "disable", client], cfg)
        self.assertIn("deaktiviert", out)
        kunde = self.kunde_neu_laden()
        self.assertEqual(kunde.pin, "-0123")
        self.assertEqual(kunde.steuer_tag, "intern")
        out, _ = self.run_main(["client", "show", client], cfg)
        self.assertIn("PIN:            0123\n    Status:         deaktiviert", out)
        out, _ = self.run_main(["client", "list"], cfg)
        self.assertRegex(out, r"testkunde\|.*\| deaktiviert \|")
        out, _ = self.run_main(["client", "list", "--active-only"], cfg)
        self.assertNotIn("testkunde", out)

        self.run_main(["client", "enable", client], cfg)
        self.assertEqual(rows(), before)
        out, _ = self.run_main(["client", "list", "--active-only"], cfg)
        self.assertRegex(out, r"testkunde\|.*\| aktiv       \|")

        # without a PIN, the account cannot be enabled
        self.set_pin("0000")
        with self.assertRaises(SystemExit):
            self.run_main(["client", "enable", client], cfg)
        self.assertEqual(self.kunde_neu_laden().pin, "0000")

    def test_client_edit_pin(self):
        """
        client edit keeps the status and does not discard the PIN

        Each case: PIN stored before, answers to the question for the PIN (invalid ones are asked
        again), PIN stored afterwards.
        """
        cfg = self.ust_config(
            **{"2027-01-01_intern_percent": "0", "2027-01-01_intern_text": "keine"}
        )
        for stored, answers, expected in [
            ("1234", [""], "1234"),
            ("1234", ["5678"], "5678"),
            ("1234", ["0000", ""], "1234"),  # 0000 is refused, asks again
            ("-0123", [""], "-0123"),
            ("-0123", ["5678"], "-5678"),
            ("-0123", ["0000", "-1234", ""], "-0123"),
            ("0000", [""], "0000"),
            ("0000", ["5678"], "5678"),
            # invalid: no default, stays deactivated
            (" -1234", ["", " -1234", "0000", "5678"], "-5678"),
            ("1234 ", ["", "1234"], "-1234"),
            (123, ["0123"], "-0123"),
        ]:
            with self.subTest(stored=stored, answers=answers):
                self.set_pin(stored)
                remaining = list(answers)

                def fake_input(question):
                    """
                    replaces input(): answers the questions of "client edit"

                    :param question: text of the question; "" as answer keeps the old value
                    """
                    if question.startswith("PIN"):
                        return remaining.pop(0)
                    return "a@example.invalid" if "mail" in question.lower() else ""

                with mock.patch("builtins.input", side_effect=fake_input):
                    self.run_main(["client", "edit", str(self.kunde_id)], cfg)
                self.assertEqual(remaining, [])
                self.assertEqual(self.kunde_neu_laden().pin, expected)

    def test_client_pin_login(self):
        """no input is accepted as PIN of a deactivated account"""
        from .shopping.backend.offline_base import Client

        self.assertTrue(Client(pin="1234").test_pin("1234"))
        for pin in ["-1234", "0000"]:
            for entered in ["1234", "-1234", "0000", ""]:
                self.assertFalse(Client(pin=pin).test_pin(entered))

    def test_max_positions(self):
        """an invoice has at most 999 positions; the stored taxes then add up closely"""
        r = Rechnung(datum=self.UST_FROM)
        for _ in range(999):
            r.add_position("Testartikel", Decimal("0.03"))
        r.store(self.kasse.cur)
        exact = Fraction(r.summe) * 19 / 119
        stored = Fraction(sum(p["ust_betrag"] for p in r.positionen))
        self.assertLess(abs(stored - exact), Fraction(5, 10000))
        self.assertLess(abs(stored - Fraction(r.ust)), Fraction(6, 1000))
        count = len(self.kasse.rechnungen)
        r = Rechnung(datum=self.UST_FROM)
        for _ in range(1000):
            r.add_position("Testartikel", Decimal("0.03"))
        with self.assertRaisesRegex(UstError, "1000 positions, at most 999"):
            r.store(self.kasse.cur)
        self.assertEqual(len(self.kasse.rechnungen), count)

    def test_schema_documentation(self):
        """the database contains the documentation of its columns"""
        self.kasse.cur.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
        schema = dict(self.kasse.cur.fetchall())
        self.assertIn("do NOT add these up", schema["position"])
        self.assertIn("steuer_tag TEXT /* tax tag", schema["kunde"])
        for table in ["buchung", "rechnung", "beleg", "bargeld", "kundenbuchung"]:
            self.assertIn("/*", schema[table])

    def test_stored_tax_does_not_change(self):
        """changing config.ini or the tag of the client after the sale changes nothing"""
        Steuerregeln.setzen(ust19_intern())
        cur = self.kasse.cur
        # sale on the client account, as in the GUI (_store_client_payment)
        kunde = Kunde.load_from_id(self.kunde_id, cur)
        kunde.steuer_tag = "intern"
        kunde.store(cur)
        r = Rechnung(datum=self.UST_FROM)
        r.add_position("Testartikel", Decimal("5.00"))
        r.store(cur, steuer_tag=kunde.steuer_tag)
        kunde.add_buchung(-r.summe, rechnung=r.id)
        kunde.store(cur)
        self.kasse.con.commit()
        snapshot_time = datetime(2027, 2, 1)

        def outputs():
            """everything that shows the tax of the invoice, freshly loaded"""
            kasse = Kasse(self.db_file)  # without cached taxes
            self.addCleanup(kasse.con.close)
            return (
                kasse.to_string(
                    snapshot_time=snapshot_time,
                    show_ust_bookings=True,
                    show_ust_invoices=True,
                ),
                Rechnung.load_from_id(r.id, kasse.cur).receipt(),
            )

        before = outputs()
        self.assertIn("Summe: 5,00 EUR\nNicht steuerbarer Innenumsatz\n", before[0])
        self.assertIn("davon Ust (19%): 0,16 EUR\n", before[0])
        # the tag is removed and the rate changed (for the same date)
        cur.execute("UPDATE kunde SET steuer_tag = NULL WHERE id = ?", (self.kunde_id,))
        self.kasse.con.commit()
        Steuerregeln.setzen(
            Steuerregeln(
                [Steuerblock(self.UST_FROM, Steuersatz(16, "davon Ust (16%)"))]
            )
        )
        # only the column title of the bookings follows the current rates
        after = outputs()
        self.assertEqual(after[0].replace("Ust (16%)", "Ust (19%)"), before[0])
        self.assertEqual(after[1], before[1])
        # new sales use the new rules
        self.assertEqual(
            self.stored(self.UST_FROM, "5.00").ust_zeilen(),
            ["davon Ust (16%): 0,69 EUR"],
        )

    def test_migration(self):
        """an older database gets the new columns; its invoices have no stored tax"""
        path = self.db_file + ".old"
        con = sqlite3.connect(path)
        con.execute(
            "CREATE TABLE rechnung(id INTEGER PRIMARY KEY AUTOINCREMENT, datum)"
        )
        con.execute(
            "CREATE TABLE position(id INTEGER PRIMARY KEY AUTOINCREMENT, rechnung INT, "
            "anzahl TEXT, einheit TEXT, artikel TEXT, einzelpreis TEXT, produkt_ref TEXT)"
        )
        con.execute(
            "CREATE TABLE kunde(id INTEGER PRIMARY KEY AUTOINCREMENT, name UNIQUE NOT NULL, "
            "pin, schuldengrenze, email, telefon, adresse, kommentar)"
        )
        con.execute(
            "INSERT INTO kunde VALUES (1, 'alt', '1234', '5', '', '', '', '#admin# x')"
        )
        for rid, date in [(1, self.BEFORE), (2, datetime(2027, 1, 2, 10))]:
            con.execute("INSERT INTO rechnung VALUES (?, ?)", (rid, date2str(date)))
            con.execute(
                "INSERT INTO position (rechnung, anzahl, einheit, artikel, einzelpreis) "
                "VALUES (?, '1', '', 'Alt', '1.00')",
                (rid,),
            )
        con.commit()
        con.close()
        for _ in range(2):  # a second start changes nothing
            kasse = Kasse(path)
            self.addCleanup(kasse.con.close)
            kasse.cur.execute("PRAGMA table_info(position)")
            columns = [row[1] for row in kasse.cur.fetchall()]
            self.assertEqual(
                columns[-4:], ["ust_prozent", "ust_betrag", "ust_text", "ust_tag"]
            )
            self.assertEqual(kasse.belege(1), [])
            kunde = Kunde.load_from_id(1, kasse.cur)
            self.assertEqual((kunde.kommentar, kunde.steuer_tag), ("#admin# x", None))
        Steuerregeln.setzen(ust19())
        r1 = Rechnung.load_from_id(1, kasse.cur, load_zahlungsart=False)
        self.assertEqual(r1.ust_zeilen(), ["davon Ust (19%): -----"])
        # after the first date without stored tax: error, no recalculation
        r2 = Rechnung.load_from_id(2, kasse.cur, load_zahlungsart=False)
        with self.assertRaisesRegex(
            KassenbuchDataError,
            "invoice 2 from 2027-01-02 10:00 has no stored tax, although tax rates "
            "apply from 2027-01-01",
        ):
            r2.ust_zeilen()
        with self.assertRaises(KassenbuchDataError):
            r2.receipt()
        self.assertEqual(kasse.ust_der_rechnung(1), None)

    def test_receipt(self):
        """the receipt shows the tax under the total, unchanged without tax"""
        cur = self.kasse.cur
        paid = "{0:<28}  EUR {1:>7} \n".format
        text = Rechnung.load_from_id(4, cur).receipt()
        self.assertIn(
            paid("Gezahlt", "1,00")
            + "{0:<28.28}  EUR {1:>7} \n\n".format("davon Ust (19%)", "0,16"),
            text,
        )
        # before the first date: as before
        text = Rechnung.load_from_id(1, cur).receipt()
        self.assertIn(paid("Gezahlt", "2,50") + "\n", text)
        self.assertNotIn("Ust", text)
        # rate 0: the text alone, wrapped to the width of the receipt
        long_text = "Nicht steuerbarer Innenumsatz nach Paragraph 2 Abs. 2 UStG XY"
        Steuerregeln.setzen(
            Steuerregeln(
                [
                    Steuerblock(
                        self.UST_FROM,
                        Steuersatz(19, "davon Ust (19%)"),
                        [("intern", Steuersatz(0, long_text))],
                    )
                ]
            )
        )
        text = self.stored(self.UST_FROM, "1.00", "intern").receipt()
        self.assertIn(
            paid("Gezahlt", "1,00")
            + "Nicht steuerbarer Innenumsatz nach\nParagraph 2 Abs. 2 UStG XY\n\n",
            text,
        )
        self.assertTrue(all(len(line) <= 42 for line in text.split("\n")))
        self.assertNotIn("0,00", text)

    def test_beleg(self):
        """the receipt text is recorded once at the sale and once per reprint"""
        k = self.kasse
        cfg = self.ust_config()
        cfg["receipt"] = {"header": "FAU FabLab", "footer": "Danke!"}
        r = Rechnung.load_from_id(4, k.cur)
        text = r.beleg_text(cfg)
        self.assertTrue(text.startswith("{0:^42}\n".format("FAU FabLab")))
        self.assertIn("davon Ust (19%)", text)
        # switched off: the receipt is the same as before the tax was introduced
        cfg["umsatzsteuer"]["receipt"] = "off"
        self.assertNotIn("Ust", r.beleg_text(cfg))
        self.assertEqual(
            r.beleg_text(cfg),
            "".join(l + "\n" for l in text.split("\n") if "Ust" not in l)[:-1],
        )
        cfg["umsatzsteuer"]["receipt"] = "on"
        beleg_id = k.beleg_speichern(4, text, gedruckt=False)
        k.con.commit()
        self.assertEqual([(g, t) for _, g, t in k.belege(4)], [(False, text)])
        k.beleg_gedruckt(beleg_id)
        self.assertEqual([(g, t) for _, g, t in k.belege(4)], [(True, text)])
        self.assertEqual(k.belege(1), [])

        # reprint with "kassenbuch.py receipt --print 4"
        with mock.patch.object(Rechnung, "print_receipt") as print_receipt:
            out, _ = self.run_main(["receipt", "--print", "4"], cfg)
        self.assertIn("davon Ust (19%)", out)
        print_receipt.assert_called_once()
        belege = k.belege(4)
        self.assertEqual([g for _, g, _ in belege], [True, True])
        self.assertEqual(belege[1][2], print_receipt.call_args[0][1])
        self.assertIn("davon Ust (19%)", belege[1][2])
        # also switched off in the output of "receipt"
        cfg["umsatzsteuer"]["receipt"] = "off"
        out, _ = self.run_main(["receipt", "4"], cfg)
        self.assertNotIn("Ust", out)
        self.assertEqual(len(k.belege(4)), 2)

    def test_backend(self):
        """the GUI backend stores the tax with the tags of the client, and the receipt"""
        try:
            from .shopping.backend import legacy_offline_kassenbuch as backend
            from .shopping.payment_methods import FAUCardPayment
        except ImportError as e:
            # the GUI needs the compiled UI files (FabLabKasse/UI/compile_all.py)
            self.skipTest(f"GUI not available: {e}")

        Steuerregeln.setzen(ust19_intern())
        cfg = self.ust_config()
        cfg["receipt"] = {"header": "FAU FabLab", "footer": "Danke!"}
        b = backend.ShoppingBackend.__new__(backend.ShoppingBackend)
        b._kasse = self.kasse
        b._cfg = cfg
        order = mock.Mock(spec=[])

        def new_rechnung():
            """replaces the conversion of the cart to an invoice"""
            # the GUI uses the current time; here a date with tax
            r = Rechnung(datum=self.UST_FROM)
            r.add_position("Testartikel", Decimal("5.00"))
            return r

        # only active clients can be selected
        pins = [("1234", True), ("-1234", False), ("0000", False)]
        for pin, listed in pins + [(pin, False) for pin in self.INVALID_PINS]:
            self.set_pin(pin)
            self.assertEqual(self.kunde_id in b.list_clients(), listed)

        with mock.patch.object(
            b, "_rechnung_from_order_lines", side_effect=new_rechnung
        ), mock.patch.object(b, "_get_current_order_obj", return_value=order):
            # FAUCard
            method = mock.Mock(spec=FAUCardPayment)
            method.amount_paid, method.amount_returned = Decimal(5), Decimal(0)
            b._store_payment(method)
            rid = order.rechnung_for_receipt.id
            r = Rechnung.load_from_id(rid, self.kasse.cur)
            self.assertEqual(r.zahlungsart, "bezahlt mit FAUKarte")
            self.assertEqual(r.ust_zeilen(), ["davon Ust (19%): 0,80 EUR"])
            self.assertEqual(
                [(g, t) for _, g, t in self.kasse.belege(rid)],
                [(False, r.beleg_text(cfg))],
            )
            # printed in the GUI
            with mock.patch.object(
                b, "_get_order_by_id", return_value=order
            ), mock.patch.object(Rechnung, "print_receipt"), mock.patch.object(
                backend.scriptHelper, "getConfig", return_value=cfg
            ):
                b.print_receipt(id(order))
            self.assertEqual([g for _, g, _ in self.kasse.belege(rid)], [True])
            # client account with tag
            cur = self.kasse.cur
            cur.execute(
                "UPDATE kunde SET steuer_tag = 'intern' WHERE id = ?",
                (self.kunde_id,),
            )
            client = mock.Mock(client_id=self.kunde_id)
            b._store_client_payment(client)
        rid = max(r.id for r in self.kasse.rechnungen)
        r = Rechnung.load_from_id(rid, self.kasse.cur)
        self.assertEqual(r.zahlungsart, f"gebucht auf Kunde {self.kunde_id}")
        self.assertEqual(r.ust_zeilen(), ["Nicht steuerbarer Innenumsatz"])
        self.assertEqual([g for _, g, _ in self.kasse.belege(rid)], [False])
        self.assertIn("Nicht steuerbarer Innenumsatz", self.kasse.belege(rid)[0][2])

    def test_rules_from_config(self):
        """the rules are read from config.ini once, on first use"""
        Steuerregeln.setzen(None)
        with mock.patch(
            "FabLabKasse.kassenbuch.scriptHelper.getConfig",
            return_value=self.config(
                **{"2027-01-01_percent": "7", "2027-01-01_text": "davon Ust (7%)"}
            ),
        ) as get_config:
            r = self.stored(self.UST_FROM)
            self.assertEqual(r.ust, Decimal("0.07"))
            self.assertEqual(r.ust_zeilen(), ["davon Ust (7%): 0,07 EUR"])
            self.assertEqual(Steuerregeln.aktuell().title, "Ust (7%)")
            # invoices stored before keep their rate
            self.assertEqual(
                Rechnung.load_from_id(4, self.kasse.cur).ust, Decimal("0.16")
            )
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
            """
            the invoices can be loaded, but every use of the payment method is an error

            :param regex: expected error message
            :param rid: number of the wrong invoice
            """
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
        # the stored tax of each position, an extra line per invoice with total and tax
        rows = self.export("invoices", self.ust_config())
        self.assertEqual(
            rows[0], without_ust[0] + ["Ust (19%)", "UST POSITION", "UST TEXT"]
        )
        totals = [row for row in rows if row[2] == "Summe"]
        self.assertEqual(
            [(row[0], row[6], *row[-3:]) for row in totals],
            [
                ("1", "2,50", "-----", "", ""),
                ("2", "0,30", "0,05", "", "davon Ust (19%)"),
                ("3", "1,50", "0,24", "", "davon Ust (19%)"),
                ("4", "1,00", "0,16", "", "davon Ust (19%)"),
            ],
        )
        positions = [row for row in rows[1:] if row[2] != "Summe"]
        self.assertEqual(
            [row[-3:] for row in positions],
            [["", "", ""]] * 2
            + [["", "0,015966", "davon Ust (19%)"]] * 3
            + [
                ["", "0,319328", "davon Ust (19%)"],
                ["", "-0,079832", "davon Ust (19%)"],
                ["", "0,159664", "davon Ust (19%)"],
            ],
        )
        self.assertEqual([row[:-3] for row in positions], without_ust[1:])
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
            """complete text output, with or without the tax"""
            return self.kasse.to_string(
                snapshot_time=snapshot_time,
                show_ust_bookings=bookings,
                show_ust_invoices=invoices,
            )

        def positions(text):
            """the lines with articles"""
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

        # tax per account: sum of the bookings; "-----" for an account without tax
        accounts = text[text.index("\nKonten:\n") :].split("\n\n")[0]
        self.assertEqual(
            accounts.strip("\n").split("\n"),
            [
                "Konten:",
                "KONTO               SALDO               Ust (19%)",
                "FAUKarte             2.80 EUR            0.05 EUR",
                "Besucher            -3.80 EUR           -0.21 EUR",
                "Handkasse            1.00 EUR            0.16 EUR",
                "A                    1.00 EUR               -----",
                "B                   -1.00 EUR               -----",
            ],
        )

        text = show(invoices=False)
        self.assertNotIn("davon", text)
        self.assertIn("Ust (19%) BESCHREIBUNG", text)
        text = show(bookings=False)
        self.assertNotIn("Ust (19%) BESCHREIBUNG", text)
        self.assertIn("davon Ust (19%)", text)
