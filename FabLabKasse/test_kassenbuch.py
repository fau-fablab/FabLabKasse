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
from .kassenbuch import included_ust, main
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
            result = subprocess.run(cmd_bytes, encoding="UTF-8", capture_output=True)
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
    """test the column for the included tax (Umsatzsteuer)"""

    UST_FROM = datetime(2027, 1, 1)
    BEFORE = datetime(2026, 12, 31, 23, 59, 59)

    def setUp(self):
        """create a database with one sale before and one after the tax starts"""
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.db_file = tempdir.name + "/test.sqlite3"
        self.kasse = Kasse(self.db_file)
        self.addCleanup(self.kasse.con.close)
        for date in [self.BEFORE, self.UST_FROM]:
            rechnung = Rechnung(datum=date)
            rechnung.add_position("Testartikel", Decimal("0.50"), anzahl=2)
            rechnung.store(self.kasse.cur)
            self.kasse.buchen(
                [
                    Buchung("FAUCard", Decimal(1), rechnung=rechnung.id, datum=date),
                    Buchung("Besucher", Decimal(-1), rechnung=rechnung.id, datum=date),
                ]
            )
        # a transfer is not a sale
        self.kasse.buchen(
            [
                Buchung("A", Decimal(1), kommentar="Umbuchung", datum=self.UST_FROM),
                Buchung("B", Decimal(-1), kommentar="Umbuchung", datum=self.UST_FROM),
            ]
        )

    def export(self, what, *options):
        """return the rows of the CSV export, without empty lines"""
        output = io.StringIO()
        args = parse_args(["export", what, os.devnull, *options])
        args.outfile.close()
        args.outfile = output
        cfg = mock.Mock()
        cfg.get.return_value = self.db_file
        cwd = os.getcwd()
        try:
            with mock.patch(
                "FabLabKasse.kassenbuch.parse_args", return_value=args
            ), mock.patch(
                "FabLabKasse.kassenbuch.scriptHelper.getConfig", return_value=cfg
            ):
                main()
        finally:
            os.chdir(cwd)
        return [row for row in csv.reader(io.StringIO(output.getvalue())) if row]

    def test_included_ust(self):
        """test calculation and rounding"""
        for amount, ust in [
            ("1.00", "0.16"),
            ("119.00", "19.00"),
            ("-1.00", "-0.16"),
            ("0.00", "0.00"),
            ("-0.01", "0.00"),
            ("0.595", "0.10"),  # exactly 0.095
        ]:
            result = included_ust(Decimal(amount), self.UST_FROM, self.UST_FROM)
            self.assertEqual(str(result), ust)
        self.assertIsNone(included_ust(Decimal(1), self.BEFORE, self.UST_FROM))

    def test_export(self):
        """test the CSV exports with and without tax"""
        for what, expected in [
            ("invoices", ["Ust (19%)", "-----", "0,16"]),
            (
                "book",
                ["Ust (19%)", "-----", "-----", "0,16", "-0,16", "-----", "-----"],
            ),
        ]:
            without_ust = self.export(what)
            with_ust = self.export(what, "--ust-from", "2027-01-01")
            self.assertEqual([row[-1] for row in with_ust], expected)
            self.assertEqual([row[:-1] for row in with_ust], without_ust)

    def test_show(self):
        """test the text output with and without tax"""
        # the date must be in the past, regardless of when this test is run
        snapshot_time = datetime(2027, 2, 1)

        def show(**kwargs):
            return self.kasse.to_string(snapshot_time=snapshot_time, **kwargs)

        self.assertNotIn("Ust", show())
        self.assertNotIn("-----", show())

        lines = show(ust_invoices_from=self.UST_FROM).split("\n")
        self.assertEqual(len([l for l in lines if "Ust (19%)" in l]), 1)
        lines = [l for l in lines if "Testartikel" in l]
        self.assertTrue(lines[0].endswith(" 1.00 EUR        -----"))
        self.assertTrue(lines[1].endswith(" 1.00 EUR     0.16 EUR"))

        lines = show(ust_bookings_from=self.UST_FROM).split("\n")
        self.assertEqual(len([l for l in lines if "Ust (19%)" in l]), 1)
        self.assertEqual(len([l for l in lines if "----- Rechnung: 1" in l]), 2)
        self.assertEqual(len([l for l in lines if " 0.16 Rechnung: 2" in l]), 2)
        self.assertEqual(len([l for l in lines if "----- Umbuchung" in l]), 2)
