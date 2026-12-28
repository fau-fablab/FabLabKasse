#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PYTHON_ARGCOMPLETE_OK


# FabLabKasse, a Point-of-Sale Software for FabLabs and other public and
# trust-based workshops.
# Copyright (C) 2015  Julian Hammer <julian.hammer@fablab.fau.de>
#                     Maximilian Gaukler <max@fablab.fau.de>
#                     Patrick Kanzler <patrick.kanzler@fablab.fau.de>
#                     Timo Voigt <timo@fablab.fau.de>
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with
# this program. If not, see <http://www.gnu.org/licenses/>.

"""
Kassenbuch Backend mit doppelter Buchführung.
"""

from __future__ import print_function
from __future__ import absolute_import

import sqlite3
import argparse
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import math
import dateutil.parser
import csv
import io
import codecs
import re
import textwrap
import sys
import os
import random
import doctest
from configparser import ConfigParser
from typing import Callable, Dict, List, Mapping, Optional, Tuple, Union

import locale

locale.setlocale(locale.LC_ALL, "de_DE.utf8")  # or else locale.currency will fail

try:
    import argcomplete
except ImportError:
    pass  # it's also working without argcomplete

import escpos.printer as escpos_printer

# WORKAROUND For absolute imports to work even if kassenbuch.py is called as a script - adapted from https://stackoverflow.com/a/49375740
if "FabLabKasse" not in sys.modules:
    sys.path.append(os.path.dirname(os.path.realpath(__file__)) + "/../")

from FabLabKasse import scriptHelper

# format for serializing the date to SQLite
DATE_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

# shown instead of an amount if the line does not include tax
UST_NONE = "-----"
# decimal places of the tax stored with each position of an invoice
UST_POSITION_PLACES = 6
# most positions per invoice: keeps the sum of the taxes stored per position (each rounded
# to UST_POSITION_PLACES) within 0.0005 EUR of the exact tax of the invoice
MAX_POSITIONS = 999
# Largest amount (in EUR) for which the tax is calculated. Larger amounts are refused, so that
# sums of amounts calculated with Decimal (default precision: 28 digits) are always exact.
UST_MAX_AMOUNT = Decimal(10**9)


class KassenbuchDataError(Exception):
    """the data in the database is inconsistent, e.g. an invoice without payment"""


class ZahlungsartError(KassenbuchDataError):
    """the payment of an invoice is missing, ambiguous or does not match its total"""


class UstError(KassenbuchDataError):
    """the tax cannot be calculated exactly, e.g. because an amount is too large"""


def date2str(date: datetime) -> str:
    """
    Serialize datetime to string for storing in SQLite DB
    """
    assert isinstance(date, datetime)
    return date.strftime(DATE_FORMAT)


def str2date(datestr: str) -> datetime:
    """
    Deserialize datetime from string stored in SQLite DB
    """
    return datetime.strptime(datestr, DATE_FORMAT)


def moneyfmt(value, places=2, curr="", sep=".", dp=",", pos="", neg="-", trailneg=""):
    """Convert Decimal to a money formatted string.
    ::

        :param places:  required number of places after the decimal point
        :param curr:    optional currency symbol before the sign (may be blank)
        :param sep:     optional grouping separator (comma, period, space, or blank)
        :param dp:      decimal point indicator (comma or period)
                        only specify as blank when places is zero
        :param pos:     optional sign for positive numbers: '+', space or blank
        :param neg:     optional sign for negative numbers: '-', '(', space or blank
        :param trailneg:optional trailing minus indicator:  '-', ')', space or blank

        >>> d = Decimal('-1234567.8901')
        >>> moneyfmt(d, curr='$')
        '-$1.234.567,89'
        >>> moneyfmt(d, places=0, sep=',', dp='', neg='', trailneg='-')
        '1,234,568-'
        >>> moneyfmt(d, curr='$', neg='(', trailneg=')')
        '($1.234.567,89)'
        >>> moneyfmt(Decimal(123456789), sep=' ')
        '123 456 789,00'
        >>> moneyfmt(Decimal('-0.02'), neg='<', trailneg='>')
        '<0,02>'

        Based on https://docs.python.org/2/library/decimal.html
    """
    q = Decimal(10) ** -places  # 2 places --> '0.01'
    sign, digits, exp = value.quantize(q).as_tuple()
    result = []
    digits = list(map(str, digits))
    build, next = result.append, digits.pop
    if sign:
        build(trailneg)
    for i in range(places):
        build(next() if digits else "0")
    build(dp)
    if not digits:
        build("0")
    i = 0
    while digits:
        build(next())
        i += 1
        if i == 3 and digits:
            i = 0
            build(sep)
    build(curr)
    build(neg if sign else pos)
    return "".join(reversed(result))


def round_cents(value: Fraction) -> Decimal:
    """
    Round to cents: down if the next digit is at most 4, up if it is greater than 4.

    This is the rule for calculating the tax ("Ergibt sich bei der Steuerberechnung kein
    voller Centbetrag, ist der Centbetrag abzurunden, wenn die nachfolgende Ziffer
    höchstens 4 ist, bzw. aufzurunden, wenn die unmittelbar folgende Ziffer größer als 4
    ist.", https://datenbank.nwb.de/Dokument/378652_14___5/). Negative values are rounded
    symmetrically (away from zero), so that the tax of a cancellation invoice
    (Stornorechnung) exactly cancels the tax of the original invoice.

    The calculation is exact and does not depend on the decimal context.

    >>> round_cents(Fraction("0.095"))
    Decimal('0.10')
    >>> round_cents(Fraction("-0.095"))
    Decimal('-0.10')
    >>> round_cents(Fraction("-0.004"))
    Decimal('0.00')
    >>> round_cents(Fraction("0.005")), round_cents(Fraction("-0.005"))
    (Decimal('0.01'), Decimal('-0.01'))
    """
    return round_places(value, 2)


def round_places(value: Fraction, places: int) -> Decimal:
    """
    round to the given number of decimal places, like :func:`round_cents`

    :param value: exact value
    :param places: number of decimal places, at least 1
    :return: Decimal with exactly this number of places; never "-0.00"

    >>> round_places(Fraction(19, 119), 6), round_places(Fraction(-1, 3), 6)
    (Decimal('0.159664'), Decimal('-0.333333'))
    """
    factor = 10**places
    units = math.floor(abs(value) * factor + Fraction(1, 2))
    sign = "-" if value < 0 and units != 0 else ""
    return Decimal(f"{sign}{units // factor}.{units % factor:0{places}}")


def exact_amount(value: Union[Decimal, int, Fraction]) -> Fraction:
    """
    exact value of an amount of money, for calculating the tax

    :param value: Decimal, int or Fraction
    :raise UstError: if the amount is not finite or larger than UST_MAX_AMOUNT

    float is refused on purpose, because it cannot represent most amounts exactly.

    :return: the same value as Fraction, not rounded
    """
    if isinstance(value, (Decimal, int)):
        if not Decimal(value).is_finite():
            raise UstError(f"invalid amount: {value}")
        value = Fraction(value)
    if not isinstance(value, Fraction):
        raise UstError(f"invalid type of amount: {value!r}")
    if abs(value) > UST_MAX_AMOUNT:
        raise UstError(
            f"amount {float(value)} is larger than {UST_MAX_AMOUNT}, "
            "the tax is not calculated for such amounts"
        )
    return value


UST_SECTION = "umsatzsteuer"
UST_DISPLAY_SETTINGS = (
    "export_invoices",
    "export_book",
    "show_invoices",
    "show_bookings",
    "receipt",
)
# texts shown instead of the tax for invoices before the first rate
UST_TEXT_SETTINGS = (
    # mail text and "show": replaces the whole line "davon Ust (19%): -----"
    "text_no_tax_before_first_date",
    # CSV export of invoices: replaces "-----" in the line "Summe"
    "export_text_no_tax_before_first_date",
)


def _read_ust_text(section: Mapping[str, str], key: str, error: str) -> str:
    """
    read a text setting: one line, not empty, one pair of surrounding quotes is removed

    :param section: mapping {key: value} of the settings, not interpolated
    :param key: name of the setting to read
    :param error: start of the error message: where the setting is
    :return: the text without surrounding spaces and quotes
    :raise ValueError: if the text is empty or has more than one line

    >>> _read_ust_text({"t": '"Keine USt"'}, "t", "config.ini")
    'Keine USt'
    """
    value = section[key].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    if not value:
        raise ValueError(f"{error}: '{key}' must not be empty")
    if "\n" in value:
        raise ValueError(f"{error}: '{key}' must be a single line")
    return value


# keys of the tax rates: DATE_percent, DATE_text, DATE_TAG_percent, DATE_TAG_text
UST_RATE_KEY = re.compile(r"(\d{4}-\d{2}-\d{2})(?:_(.+?))?_(percent|text)")


class Steuersatz(object):
    """
    one tax rate: "DATE_percent" and "DATE_text" (or "DATE_TAG_percent" and
    "DATE_TAG_text") in section [umsatzsteuer] of config.ini, see :class:`Steuerregeln`

    :param percent: rate in percent, e.g. 19 or 8.4; 0 means the price includes no tax
    :param text: shown under the total of an invoice: followed by the amount, e.g.
        "davon Ust (19%): 0,80 EUR"; alone if the rate is 0, e.g.
        "Nicht steuerbarer Innenumsatz"
    """

    def __init__(self, percent: Union[Decimal, int, str], text: str) -> None:
        """
        :param percent: see class; Decimal, int or a str that Decimal() accepts
        :param text: see class
        :raise ValueError: if the rate is not in the range 0 <= percent < 100, if it is between 0
            and 1 (most likely a fraction such as 0.19 instead of 19), or if the text is empty
        """
        percent = Decimal(percent)
        if not (percent.is_finite() and 0 <= percent < 100):
            raise ValueError(
                f"tax rate must be at least 0 and less than 100 (percent), not {percent}"
            )
        if 0 < percent < 1:
            raise ValueError(
                f"tax rate {percent} % is too small: the rate is given in percent "
                f"(did you mean {(percent * 100).normalize():f}?)"
            )
        if not text:
            raise ValueError("the text of a tax rate must not be empty")
        self.percent = percent
        self.text = text

    @property
    def percent_text(self) -> str:
        """the rate as text, e.g. "8.4" or "20"

        >>> Steuersatz(Decimal("8.40"), "x").percent_text, Steuersatz(20, "x").percent_text
        ('8.4', '20')
        """
        return f"{self.percent.normalize():f}"

    def __repr__(self):
        """short form for error messages and tests"""
        return f"Steuersatz({self.percent}, {self.text!r})"


class Steuerblock(object):
    """
    the tax rates from a date on: all keys of one date in section [umsatzsteuer]

    :param start: first day; the rates apply from 00:00 of that day until the next date
    :param standard: rate for accounts without one of the tags of this date, and for
        payments that do not come from a client account (FAUKarte, cash, ...)
    :param tags: [(tag, rate)]: rate for client accounts with this tax tag, see
        :attr:`Kunde.steuer_tag`
    """

    def __init__(
        self,
        start: datetime,
        standard: Steuersatz,
        tags: Optional[List[Tuple[str, Steuersatz]]] = None,
    ) -> None:
        """
        :param start: see class
        :param standard: see class
        :param tags: see class; None: no tags
        :raise TypeError: if start is not a datetime
        :raise ValueError: if a tag contains characters other than letters, digits, "_", "." and
            "-", or is listed twice (upper and lower case are the same)
        """
        if not isinstance(start, datetime):
            raise TypeError(f"first day of a tax rate must be a datetime: {start!r}")
        self.start = start
        self.standard = standard
        self.tags: List[Tuple[str, Steuersatz]] = list(tags or [])
        seen = set()
        for tag, _ in self.tags:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", tag):
                raise ValueError(
                    f"tag '{tag}' may only contain letters, digits, '_', '.' and '-'"
                )
            if tag.casefold() in seen:
                raise ValueError(f"tag '{tag}' is listed twice from {start:%Y-%m-%d}")
            seen.add(tag.casefold())

    def auswahl(self, tag: Optional[str] = None) -> Tuple[Optional[str], Steuersatz]:
        """
        tag and rate for a client account with the given tax tag

        :param tag: tax tag of the client account that pays (case is ignored), None for
            accounts without tag and if not paid from a client account
        :return: (tag, rate), tag None for the rate without tag

        An unknown tag gets the rate without tag here. Typos are found earlier, by
        :meth:`Steuerregeln.tag_pruefen`.
        """
        if tag is not None:
            for name, satz in self.tags:
                if name.casefold() == tag.casefold():
                    return name, satz
        return None, self.standard

    def satz(self, tag: Optional[str] = None) -> Steuersatz:
        """
        rate for an account with the given tax tag, see :meth:`auswahl`

        :param tag: tax tag of the client account that pays, or None
        """
        return self.auswahl(tag)[1]

    def __repr__(self):
        """short form for error messages and tests"""
        return f"Steuerblock({self.start:%Y-%m-%d}, {self.standard!r}, {self.tags!r})"


def _read_ust_rates(
    raw: Dict[str, str], keys: List[str], error: str
) -> List[Steuerblock]:
    """
    read the tax rates from the keys DATE_percent, DATE_text, DATE_TAG_percent and
    DATE_TAG_text of section [umsatzsteuer], see config.ini.example

    :param raw: all values of the section, not interpolated
    :param keys: the keys of the tax rates, in the order of the file

    :param error: start of all error messages: where the settings are
    :return: one block per date, sorted by date
    :raise ValueError: if a date or number is invalid, a rate has no text (or the other way
        round), a date has no rate without tag, or see :class:`Steuersatz` and
        :class:`Steuerblock`
    """
    # {date: {tag or None: {"percent": ..., "text": ...}}}, in the order of the file
    dates: Dict[str, Dict[Optional[str], Dict[str, str]]] = {}
    for key in keys:
        match = UST_RATE_KEY.fullmatch(key)
        if match is None:
            raise ValueError(f"{error}: unknown setting '{key}'")
        date, tag, kind = match.groups()
        dates.setdefault(date, {}).setdefault(tag, {})[kind] = key
    blocks: List[Steuerblock] = []
    for date, entries in dates.items():
        try:
            start = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"{error}: '{date}' is not a valid date (YYYY-MM-DD)")
        if None not in entries:
            raise ValueError(
                f"{error}: '{date}_percent' and '{date}_text' are missing, every date "
                "needs the rate and text without tag"
            )
        rates: List[Tuple[Optional[str], Steuersatz]] = []
        for tag, kinds in entries.items():
            prefix = date if tag is None else f"{date}_{tag}"
            for kind in ("percent", "text"):
                if kind not in kinds:
                    raise ValueError(
                        f"{error}: '{prefix}_{kind}' is missing, "
                        f"'{prefix}_percent' and '{prefix}_text' belong together"
                    )
            value = raw[kinds["percent"]].strip()
            try:
                percent = Decimal(value)
            except InvalidOperation:
                raise ValueError(
                    f"{error}: '{kinds['percent']}' is not a number: '{value}'"
                    + (", use a dot, e.g. 8.4" if "," in value else "")
                )
            text = _read_ust_text(raw, kinds["text"], error)
            try:
                rates.append((tag, Steuersatz(percent, text)))
            except ValueError as e:
                raise ValueError(f"{error}: '{kinds['percent']}': {e}")
        standard = [satz for tag, satz in rates if tag is None][0]
        try:
            blocks.append(
                Steuerblock(
                    start,
                    standard,
                    [(tag, satz) for tag, satz in rates if tag is not None],
                )
            )
        except ValueError as e:
            raise ValueError(f"{error}: {e}")
    return sorted(blocks, key=lambda b: b.start)


def _read_ust_section(
    cfg: ConfigParser,
) -> Tuple[List[Steuerblock], Dict[str, bool], Dict[str, str]]:
    """
    read section [umsatzsteuer] of config.ini, see config.ini.example

    Values are read without interpolation, so that texts may contain "%".

    :return: (tax rates by date, display settings, texts); all empty if the section
        does not exist
    :raise ValueError: if the settings are invalid

    :param cfg: ConfigParser with the content of config.ini
    """
    if not cfg.has_section(UST_SECTION):
        return [], {}, {}
    display: Dict[str, bool] = {}
    texts: Dict[str, str] = {}
    rate_keys: List[str] = []
    error = f"config.ini, section [{UST_SECTION}]"
    raw = {key: cfg.get(UST_SECTION, key, raw=True) for key in cfg[UST_SECTION]}
    for key in raw:
        if key in UST_DISPLAY_SETTINGS:
            try:
                display[key] = cfg[UST_SECTION].getboolean(key)
            except ValueError as e:
                raise ValueError(f"{error}: {e}")
        elif key in UST_TEXT_SETTINGS:
            texts[key] = _read_ust_text(raw, key, error)
        elif UST_RATE_KEY.fullmatch(key):
            rate_keys.append(key)
        elif key in ("steuersaetze", "percent", "from") or re.fullmatch(
            r"\d{4}-\d{2}-\d{2}", key
        ):
            raise ValueError(
                f"{error}: the setting '{key}' was replaced by one key per rate and text, "
                "e.g. '2027-01-01_percent = 19' and '2027-01-01_text = davon Ust (19%)', "
                "see config.ini.example"
            )
        else:
            raise ValueError(f"{error}: unknown setting '{key}'")
    blocks = _read_ust_rates(raw, rate_keys, error)
    if not blocks:
        raise ValueError(
            f"{error}: no tax rate given, e.g. '2027-01-01_percent = 19' and "
            "'2027-01-01_text = davon Ust (19%)', see config.ini.example"
        )
    return blocks, display, texts


class Steuerregeln(object):
    """
    The tax rates (Umsatzsteuer) included in the prices, depending on the date and on
    the tax tag of the client account that paid (:attr:`Kunde.steuer_tag`).

    The rates are applied once, when an invoice is stored (:meth:`Rechnung.store`): each
    position stores its rate, text and tax. Changes of config.ini or of the tax tag of a
    client account therefore do not change invoices that are already stored. The rules
    returned by :meth:`aktuell` are read once from config.ini.

    :param blocks: tax rates from a date on, see :class:`Steuerblock`. Before the first
        date, the prices include no tax (shown as :data:`UST_NONE`).
    :param text_no_tax_before_first_date: shown under the total of an invoice before the
        first date, instead of the line "davon Ust (19%): -----"; None: that line
    :param export_text_no_tax_before_first_date: shown in the CSV export of invoices for an
        invoice before the first date, instead of :data:`UST_NONE`; None: UST_NONE
    """

    _aktuell: Optional["Steuerregeln"] = None

    def __init__(
        self,
        blocks: List[Steuerblock],
        text_no_tax_before_first_date: Optional[str] = None,
        export_text_no_tax_before_first_date: Optional[str] = None,
    ) -> None:
        """
        :param blocks: tax rates by date, in any order; []: no invoice includes tax
        :param text_no_tax_before_first_date: line under the total of invoices before the first
            date; None: "davon Ust (...): -----"
        :param export_text_no_tax_before_first_date: the same for the CSV export; None: "-----"
        :raise ValueError: if two blocks start on the same date, or if a tag is missing in a later
            block. A tag must be repeated for every later date, so that it is not forgotten when
            the rates change.

        Also sets :attr:`title`, the title of the tax columns, e.g. "Ust (19%)". It contains every
        rate above 0.
        """
        self.text_no_tax_before_first_date = text_no_tax_before_first_date
        self.export_text_no_tax_before_first_date = export_text_no_tax_before_first_date
        self.blocks: List[Steuerblock] = sorted(blocks, key=lambda b: b.start)
        for a, b in zip(self.blocks, self.blocks[1:]):
            if a.start == b.start:
                raise ValueError(f"two sets of tax rates from {a.start:%Y-%m-%d}")
            later = {tag.casefold() for tag, _ in b.tags}
            for tag, _ in a.tags:
                if tag.casefold() not in later:
                    raise ValueError(
                        f"tag '{tag}' has a rate from {a.start:%Y-%m-%d}, so it also needs "
                        f"one from {b.start:%Y-%m-%d}: "
                        f"'{b.start:%Y-%m-%d}_{tag}_percent' and "
                        f"'{b.start:%Y-%m-%d}_{tag}_text'"
                    )
        # column title, e.g. "Ust (19%, 7%)": every rate above 0, in order of appearance
        distinct: List[str] = []
        for block in self.blocks:
            for satz in [block.standard] + [satz for _, satz in block.tags]:
                if satz.percent and satz.percent_text not in distinct:
                    distinct.append(satz.percent_text)
        if distinct:
            self.title = "Ust (" + ", ".join(f"{p}%" for p in distinct) + ")"
        else:
            self.title = "Ust"

    @classmethod
    def from_config(cls, cfg: ConfigParser) -> "Steuerregeln":
        """
        read the rules from section [umsatzsteuer] of config.ini

        Without the section, there are no rates: no invoice includes tax.

        :raise ValueError: if the settings are invalid

        :param cfg: ConfigParser with the content of config.ini
        :return: new rules; they are not in effect until passed to :meth:`setzen`
        """
        blocks, _, texts = _read_ust_section(cfg)
        try:
            return cls(blocks, **texts)
        except ValueError as e:
            raise ValueError(f"config.ini, section [{UST_SECTION}]: {e}")

    @classmethod
    def aktuell(cls) -> "Steuerregeln":
        """
        the rules in effect: read from config.ini on first use, or set by :meth:`setzen`

        :raise ValueError: if the settings in config.ini are invalid
        """
        if cls._aktuell is None:
            cls._aktuell = cls.from_config(scriptHelper.getConfig())
        return cls._aktuell

    @classmethod
    def setzen(cls, regeln: Optional["Steuerregeln"]) -> None:
        """
        set the rules in effect, e.g. after reading config.ini or in tests

        :param regeln: rules, or None to read them from config.ini again on next use
        """
        cls._aktuell = regeln

    @property
    def first_date(self) -> Optional[datetime]:
        """first day with a tax rate, None if there is none"""
        return self.blocks[0].start if self.blocks else None

    @property
    def tags(self) -> List[str]:
        """all tax tags, in order of appearance"""
        # a tag stays in all later blocks, see __init__
        return [tag for tag, _ in self.blocks[-1].tags] if self.blocks else []

    def tag_pruefen(self, tag: Optional[str]) -> Optional[str]:
        """
        check a tax tag of a client account

        :return: the tag as written in config.ini, None if there is no tag (None or "")
        :raise UstError: if there is no rate for this tag, e.g. because of a typo
        """
        if not tag:
            return None
        for name in self.tags:
            if name.casefold() == tag.casefold():
                return name
        raise UstError(
            f"unknown tax tag '{tag}', known tags in config.ini, section "
            f"[{UST_SECTION}]: {', '.join(self.tags) or 'none'}"
        )

    def block(self, date: datetime) -> Optional[Steuerblock]:
        """
        the tax rates that apply at the given date

        :param date: date and time, e.g. of an invoice
        :return: the last block that starts at or before this date, None before the first date
        """
        result = None
        for block in self.blocks:
            if date < block.start:
                break
            result = block
        return result

    def satz(self, date: datetime, tag: Optional[str] = None) -> Optional[Steuersatz]:
        """
        tax rate at the given date, or None before the first date

        :param tag: tax tag of the client account that pays, see
            :meth:`Steuerblock.auswahl`

        :param date: date and time of the sale

        >>> regeln = Steuerregeln([Steuerblock(datetime(2027, 1, 1),
        ...     Steuersatz(19, "davon Ust (19%)"),
        ...     [("intern", Steuersatz(0, "Nicht steuerbarer Innenumsatz"))])])
        >>> regeln.satz(datetime(2027, 1, 1)), regeln.satz(datetime(2026, 12, 31, 23, 59))
        (Steuersatz(19, 'davon Ust (19%)'), None)
        >>> regeln.satz(datetime(2027, 1, 1), "intern")
        Steuersatz(0, 'Nicht steuerbarer Innenumsatz')
        """
        block = self.block(date)
        return None if block is None else block.satz(tag)

    def included(
        self,
        amount: Union[Decimal, int, Fraction],
        date: datetime,
        tag: Optional[str] = None,
    ) -> Optional[Decimal]:
        """
        tax included in amount at the given date, rounded to cents (see :func:`round_cents`)

        :param amount: Decimal, int or (exact) Fraction, see :func:`exact_amount`
        :param tag: see :meth:`satz`
        :raise UstError: if the amount is invalid or too large

        :return: tax, or None if the amount includes no tax (before the first date, or
            at a rate of 0)

        :param date: date and time of the sale

        This is the tax at the current rules. The tax of a stored invoice is :attr:`Rechnung.ust`.

        >>> regeln = Steuerregeln([Steuerblock(datetime(2027, 1, 1),
        ...     Steuersatz(19, "davon Ust (19%)"))])
        >>> regeln.included(Decimal("1.00"), datetime(2027, 1, 1))
        Decimal('0.16')
        >>> regeln.included(Decimal("1.00"), datetime(2026, 12, 31))
        """
        satz = self.satz(date, tag)
        if satz is None or not satz.percent:
            return None
        return round_cents(included_tax(exact_amount(amount), satz.percent))


def included_tax(gross: Fraction, percent: Decimal) -> Fraction:
    """
    exact tax included in a gross amount: gross * percent / (100 + percent)

    :param gross: amount including the tax
    :param percent: tax rate in percent, e.g. 19
    :return: exact tax, not rounded

    >>> included_tax(Fraction(119), Decimal(19))
    Fraction(19, 1)
    """
    rate = Fraction(percent)
    return gross * rate / (100 + rate)


class UstAnzeige(object):
    """
    In which outputs (kassenbuch.py, receipt) the included tax is shown, from section
    [umsatzsteuer] of config.ini. These settings only change the output, not the tax,
    see :class:`Steuerregeln`.
    """

    def __init__(
        self,
        export_invoices: bool = False,
        export_book: bool = False,
        show_invoices: bool = False,
        show_bookings: bool = False,
        receipt: bool = False,
    ) -> None:
        """
        By default, the tax is shown nowhere.

        :param export_invoices: columns with the tax in "kassenbuch.py export invoices"
        :param export_book: column with the tax in "kassenbuch.py export book"
        :param show_invoices: tax under each invoice in "kassenbuch.py show"
        :param show_bookings: column with the tax of the bookings in "kassenbuch.py show"
        :param receipt: tax on the receipt (printed, stored, and "kassenbuch.py receipt")
        """
        self.export_invoices = export_invoices
        self.export_book = export_book
        self.show_invoices = show_invoices
        self.show_bookings = show_bookings
        self.receipt = receipt

    @classmethod
    def from_config(cls, cfg: ConfigParser) -> "UstAnzeige":
        """
        read the settings from section [umsatzsteuer] of config.ini

        Without the section, the tax is shown nowhere. With it, every setting that is not given
        is on.

        :param cfg: ConfigParser with the content of config.ini
        :raise ValueError: if the settings are invalid
        """
        blocks, display, _ = _read_ust_section(cfg)
        if not blocks:
            return cls()
        return cls(**{key: display.get(key, True) for key in UST_DISPLAY_SETTINGS})


def load_tests(loader, tests, ignore):
    """loader function to load the doctests in this module into unittest"""
    tests.addTests(doctest.DocTestSuite("FabLabKasse.kassenbuch"))
    return tests


class NoDataFound(Exception):
    pass


class Rechnung(object):
    """
    An invoice: one sale with its positions (table rechnung, positions in table position).

    How it was paid is not stored here, but in the bookings that refer to it: :class:`Buchung`
    (cash, FAUKarte) or :class:`Kundenbuchung` (client account), see :attr:`zahlungsart`.

    Usual order: create it, :meth:`add_position` for each article, :meth:`store`, then store the
    bookings. Stored invoices are never changed.
    """

    __slots__ = ["id", "datum", "positionen", "_zahlungsart"]

    def __init__(self, id=None, datum=None):
        """
        :param id: number of the invoice; None if it is not stored yet
        :param datum: date and time (datetime) of the sale, None: now. It determines the tax rate.
        """
        self.id = id
        # payment method, set by _load_zahlungsarten() when loaded from the database:
        # a description, or the error found (raised when the payment method is used)
        self._zahlungsart: Union[None, str, ZahlungsartError] = None

        if not datum:
            self.datum = datetime.now()
        else:
            self.datum = datum
        assert isinstance(self.datum, datetime)
        self.positionen = []

    @property
    def summe(self):
        s = Decimal(0)
        for pos in self.positionen:
            s += self.summe_position(pos)

        return s

    def add_position(
        self, artikel, einzelpreis, anzahl=Decimal(1), einheit="", produkt_ref=None
    ):
        """
        add an article to an invoice that is not stored yet

        :param artikel: name of the article
        :param einzelpreis: price per unit in EUR including tax, may have fractions of a cent
        :param anzahl: quantity, may be a fraction; negative for corrections such as "Rundung"
        :param einheit: unit, e.g. "Stück"
        :param produkt_ref: product number as text, e.g. "0077"

        The tax is not known here yet, it is set by :meth:`ust_festlegen`.
        """
        self.positionen.append(
            {
                "id": None,
                "rechnung": None,
                "anzahl": Decimal(anzahl),
                "einheit": einheit,
                "artikel": artikel,
                "einzelpreis": Decimal(einzelpreis),
                "produkt_ref": produkt_ref,
                # tax, fixed by ust_festlegen() when the invoice is stored
                "ust_prozent": None,
                "ust_betrag": None,
                "ust_text": None,
                "ust_tag": None,
            }
        )

    def summe_position(self, pos):
        return pos["anzahl"] * pos["einzelpreis"]

    def summe_exact(self) -> Fraction:
        """
        exact total, for calculating the tax

        :raise UstError: if an amount is too large (see :func:`exact_amount`), or if
            :attr:`summe` (calculated with Decimal) is not exact

        :return: the total as Fraction, not rounded
        """
        exact = sum(
            (
                exact_amount(p["anzahl"]) * exact_amount(p["einzelpreis"])
                for p in self.positionen
            ),
            Fraction(0),
        )
        if exact_amount(self.summe) != exact:
            raise UstError(f"invoice {self.id}: total {self.summe} was rounded")
        return exact

    def ust_festlegen(self, steuer_tag: Optional[str] = None) -> None:
        """
        fix the tax of each position, from the rates at the date of the invoice (see
        :class:`Steuerregeln`). Called by :meth:`store`, at the time of the sale.

        Each position gets the rate in percent, its text, the tag used (None without
        tag) and the tax included in the position, with :data:`UST_POSITION_PLACES`
        decimal places. Before the first date, these are None.

        :param steuer_tag: tax tag of the client account that pays (see
            :attr:`Kunde.steuer_tag`); None if not paid from a client account
        :raise UstError: if an amount is too large (see :func:`exact_amount`), there are
            more than :data:`MAX_POSITIONS` positions, or the tag is unknown
        """
        if len(self.positionen) > MAX_POSITIONS:
            raise UstError(
                f"invoice with {len(self.positionen)} positions, at most {MAX_POSITIONS} "
                "are allowed"
            )
        regeln = Steuerregeln.aktuell()
        steuer_tag = regeln.tag_pruefen(steuer_tag)
        block = regeln.block(self.datum)
        for p in self.positionen:
            if block is None:
                p.update(ust_prozent=None, ust_betrag=None, ust_text=None, ust_tag=None)
                continue
            tag, satz = block.auswahl(steuer_tag)
            gross = exact_amount(p["anzahl"]) * exact_amount(p["einzelpreis"])
            p.update(
                ust_prozent=satz.percent,
                ust_betrag=round_places(
                    included_tax(gross, satz.percent), UST_POSITION_PLACES
                ),
                ust_text=satz.text,
                ust_tag=tag,
            )

    def ust_posten(self) -> List[Tuple[str, Decimal, Optional[Decimal]]]:
        """
        tax of the invoice per tax rate and text, from the values stored with its
        positions (see :meth:`ust_festlegen`)

        The tax is calculated from the summed totals of the positions with the same rate
        and text, then rounded to cents: the rounded tax of each position would not add
        up to the tax of the invoice.

        :return: [(text, rate in percent, tax, or None at a rate of 0)], in the order of
            the positions; [] if the invoice includes no tax (before the first date)
        :raise KassenbuchDataError: if the positions of an invoice after the first date
            have no stored tax (stored by an older version), or only some of them
        :raise UstError: see :meth:`summe_exact`
        """
        stored = [p["ust_prozent"] is not None for p in self.positionen]
        if not any(stored):
            first_date = Steuerregeln.aktuell().first_date
            if self.positionen and first_date and self.datum >= first_date:
                raise KassenbuchDataError(
                    f"invoice {self.id} from {self.datum:%Y-%m-%d %H:%M} has no stored "
                    f"tax, although tax rates apply from {first_date:%Y-%m-%d} "
                    "(stored by an older version of FabLabKasse?)"
                )
            return []
        if not all(stored):
            raise KassenbuchDataError(
                f"invoice {self.id}: only some of its positions have a stored tax"
            )
        self.summe_exact()  # raises if the Decimal total was rounded
        groups: Dict[Tuple[Decimal, str], Fraction] = {}
        for p in self.positionen:
            key = (p["ust_prozent"], p["ust_text"])
            groups[key] = groups.get(key, Fraction(0)) + exact_amount(
                p["anzahl"]
            ) * exact_amount(p["einzelpreis"])
        return [
            (
                text,
                percent,
                round_cents(included_tax(gross, percent)) if percent else None,
            )
            for (percent, text), gross in groups.items()
        ]

    @property
    def ust(self) -> Optional[Decimal]:
        """
        tax included in the invoice, see :meth:`ust_posten`

        :return: sum of the taxes, or None if the invoice includes no tax (before the
            first date, or only at a rate of 0)
        """
        taxes = [tax for _, _, tax in self.ust_posten() if tax is not None]
        return sum(taxes, Decimal("0.00")) if taxes else None

    def ust_zeilen(self) -> List[str]:
        """
        lines under the total, e.g. ["davon Ust (19%): 0,80 EUR"]: one per tax rate and
        text; at a rate of 0 only the text, e.g. "Nicht steuerbarer Innenumsatz"

        :raise KassenbuchDataError, UstError: see :meth:`ust_posten`
        """
        posten = self.ust_posten()
        if not posten:
            regeln = Steuerregeln.aktuell()
            if regeln.text_no_tax_before_first_date is not None:
                return [regeln.text_no_tax_before_first_date]
            return [f"davon {regeln.title}: {UST_NONE}"]
        return [
            text if tax is None else f"{text}: {moneyfmt(tax)} EUR"
            for text, _, tax in posten
        ]

    def ust_csv(
        self, fmt: Callable[[Decimal], str], no_tax_text: Optional[str] = None
    ) -> List[Tuple[str, str]]:
        """
        tax for the CSV export: one (value, text) per tax rate and text

        :param fmt: function that formats an amount (Decimal) as string
        :param no_tax_text: value before the first date; None: UST_NONE
        :return: value: the formatted tax, at a rate of 0 the text; text: the text of the
            rate, "" before the first date
        """
        posten = self.ust_posten()
        if not posten:
            return [(UST_NONE if no_tax_text is None else no_tax_text, "")]
        return [(text if tax is None else fmt(tax), text) for text, _, tax in posten]

    @property
    def zahlungsart(self) -> str:
        """
        how the invoice was paid, e.g. "bezahlt mit FAUKarte" or "gebucht auf Kunde 123"

        Every invoice must have exactly one payment that matches its total: either a
        booking on an account other than "Besucher" (e.g. FAUKarte, Handkasse), or a
        booking on a client account. This is how FabLabKasse stores payments.

        :raise ZahlungsartError: if the invoice has no payment, more than one, or a
            booking whose amount does not match the invoice total, or if the invoice was
            not loaded from the database
        """
        if self._zahlungsart is None:
            raise ZahlungsartError(
                f"invoice {self.id}: payment method unknown, "
                "the invoice was not loaded from the database"
            )
        if isinstance(self._zahlungsart, ZahlungsartError):
            raise self._zahlungsart
        return self._zahlungsart

    @staticmethod
    def _load_zahlungsarten(cur: sqlite3.Cursor, rechnungen: List["Rechnung"]) -> None:
        """
        find the payment of each of the given invoices, see :attr:`zahlungsart`

        Errors are not raised here, but stored and raised when :attr:`zahlungsart` is
        used, so that invoices with inconsistent payments can still be loaded.

        Bookings on "Besucher" are ignored: they are the other side of each payment.

        :param cur: sqlite cursor of the database that contains the invoices
        :param rechnungen: invoices with their positions, already loaded from this database
        """
        if not rechnungen:
            return
        rechnung_by_id = {r.id: r for r in rechnungen}
        payments: Dict[int, List[str]] = {r.id: [] for r in rechnungen}
        errors: Dict[int, ZahlungsartError] = {}
        # a single invoice: only its rows. Many: all rows at once, which is faster than
        # one query per invoice (kundenbuchung has no index on rechnung).
        where = "AND rechnung = ? "
        params: Tuple = (rechnungen[0].id,)
        if len(rechnungen) > 1:
            where, params = "", ()
        cur.execute(
            "SELECT rechnung, konto, betrag FROM buchung "
            "WHERE rechnung IS NOT NULL AND konto != 'Besucher' "
            + where
            + "ORDER BY id",
            params,
        )
        for rechnung, konto, betrag in cur.fetchall():
            if rechnung not in payments:
                continue
            summe = rechnung_by_id[rechnung].summe
            if Decimal(betrag) != summe:
                errors.setdefault(
                    rechnung,
                    ZahlungsartError(
                        f"invoice {rechnung}: booking of {betrag} on {konto} "
                        f"does not match the invoice total {summe}"
                    ),
                )
            payments[rechnung].append(f"bezahlt mit {konto}")
        cur.execute(
            "SELECT rechnung, kunde, betrag FROM kundenbuchung "
            "WHERE typeof(rechnung) = 'integer' " + where + "ORDER BY id",
            params,
        )
        for rechnung, kunde, betrag in cur.fetchall():
            # Rows with a different amount are ignored: older versions of
            # "kassenbuch.py client payup/charge" wrongly stored comments as invoice number.
            if (
                rechnung in payments
                and Decimal(betrag) == -rechnung_by_id[rechnung].summe
            ):
                payments[rechnung].append(f"gebucht auf Kunde {kunde}")
        for rechnung, texts in payments.items():
            r = rechnung_by_id[rechnung]
            if rechnung in errors:
                r._zahlungsart = errors[rechnung]
            elif len(texts) != 1:
                r._zahlungsart = ZahlungsartError(
                    f"invoice {rechnung} has "
                    + (
                        f"{len(texts)} payments ({', '.join(texts)})"
                        if texts
                        else "no payment"
                    )
                    + ", expected exactly one"
                )
            else:
                r._zahlungsart = texts[0]

    def to_string(self, show_ust: bool = False) -> str:
        """
        the invoice as text, as in "kassenbuch.py show"

        :param show_ust: show the included tax below the total, see :meth:`ust_zeilen`

        The payment method is shown for invoices loaded from the database.

        :raise ZahlungsartError: see :attr:`zahlungsart`
        :raise KassenbuchDataError, UstError: see :meth:`ust_posten`
        """
        s = f"Rechnungsnr.: {self.id}\nDatum: {self.datum:%Y-%m-%d %H:%M}\n"
        if self._zahlungsart is not None:
            s += f"Zahlungsart: {self.zahlungsart}\n"

        for p in self.positionen:
            s += "    {anzahl:>7.2f} {einheit:<8} {artikel:<45} {einzelpreis:>8.3f} EUR {gesamtpreis:>8.2f} EUR\n".format(
                gesamtpreis=self.summe_position(p), **p
            )

        s += "Summe: " + moneyfmt(self.summe) + " EUR\n"
        if show_ust:
            s += "".join(line + "\n" for line in self.ust_zeilen())
        return s

    def _load_positionen(self, cur):
        """
        load the positions of this invoice from the database, with their stored tax

        The tax values are None if nothing is stored: before the first tax rate, or if the invoice
        was stored by a version without this feature.

        :param cur: sqlite cursor
        """
        cur.execute(
            "SELECT id, rechnung, anzahl, einheit, artikel, einzelpreis, produkt_ref, "
            "ust_prozent, ust_betrag, ust_text, ust_tag FROM position WHERE rechnung=?",
            (self.id,),
        )
        for row in cur:
            self.positionen.append(
                {
                    "id": row[0],
                    "rechnung": row[1],
                    "anzahl": Decimal(row[2]),
                    "einheit": str(row[3]),
                    "artikel": str(row[4]),
                    "einzelpreis": Decimal(row[5]),
                    "produkt_ref": row[6],
                    "ust_prozent": None if row[7] is None else Decimal(row[7]),
                    "ust_betrag": None if row[8] is None else Decimal(row[8]),
                    "ust_text": row[9],
                    "ust_tag": row[10],
                }
            )

        self.positionen.sort(key=lambda p: p["id"])

    @classmethod
    def load_from_id(cls, id, cur, load_zahlungsart=True):
        """
        load an invoice with its positions from the database

        :param id: number of the invoice
        :param cur: sqlite cursor
        :param load_zahlungsart: find the payment method (see :attr:`zahlungsart`); False
            if the caller does this for many invoices at once (see :meth:`Kasse.get_rechnungen`)
        :raise NoDataFound: if there is no invoice with this number
        """
        cur.execute("SELECT id, datum FROM rechnung WHERE id = ?", (id,))
        row = cur.fetchone()

        if row is None:
            raise NoDataFound()

        return cls.load_from_row(row, cur, load_zahlungsart)

    @classmethod
    def load_from_row(cls, row, cur, load_zahlungsart=True):
        """
        load an invoice of which the row in table rechnung was already read

        :param row: (id, datum) from table rechnung
        :param cur: sqlite cursor, for loading the positions and payments
        :param load_zahlungsart: see :meth:`load_from_id`
        """
        datum = str2date(row[1])
        b = cls(id=row[0], datum=datum)
        b._load_positionen(cur)
        if load_zahlungsart:
            cls._load_zahlungsarten(cur, [b])
        return b

    def store(self, cur: sqlite3.Cursor, steuer_tag: Optional[str] = None) -> None:
        """
        store the invoice as a new invoice, with the tax fixed by :meth:`ust_festlegen`

        :param steuer_tag: tax tag of the client account that pays (see
            :attr:`Kunde.steuer_tag`); None if not paid from a client account
        :raise UstError: see :meth:`ust_festlegen`; nothing is stored then

        :param cur: sqlite cursor. There is no commit: the caller does it after storing the
            payment, so that there is never an invoice without payment.
        """
        self.ust_festlegen(steuer_tag)
        cur.execute("INSERT INTO rechnung (datum) VALUES (?)", (date2str(self.datum),))
        self.id = cur.lastrowid

        for pos in self.positionen:
            pos["rechnung"] = self.id
            cur.execute(
                "INSERT INTO position (rechnung, anzahl, einheit, artikel, einzelpreis, "
                + "produkt_ref, ust_prozent, ust_betrag, ust_text, ust_tag) "
                + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pos["rechnung"],
                    str(pos["anzahl"]),
                    pos["einheit"],
                    pos["artikel"],
                    str(pos["einzelpreis"]),
                    pos["produkt_ref"],
                    None if pos["ust_prozent"] is None else str(pos["ust_prozent"]),
                    None if pos["ust_betrag"] is None else str(pos["ust_betrag"]),
                    pos["ust_text"],
                    pos["ust_tag"],
                ),
            )
            pos["id"] = cur.lastrowid

    def receipt(self, header="", footer="", export=False, show_ust=True):
        """
        the receipt as text, 42 characters wide

        :param header: text above the receipt, each line is centered
        :param footer: text below the receipt, each line is centered
        :param export: shorter form with one line per article, without header, footer, total and tax
        :param show_ust: show the included tax below the total (not with export)
        :raise KassenbuchDataError, UstError: see :meth:`ust_posten`
        """
        r = ""
        if export:
            separator = " "
            r += "         Rechnnung Nr. {id}:\n         {datum:%Y-%m-%d}\n".format(
                id=self.id, datum=self.datum
            )

        else:
            separator = "\n"
            for l in header.split("\n"):
                r += "{0:^42.42}\n".format(l)
            r += "\n"

            r += "{datum:%Y-%m-%d} {id:>31}\n".format(id=self.id, datum=self.datum)

            # Insert Line
            r += "-" * 42 + "\n"
            r += "ANZAHL   EINHEIT               EINZELPREIS"
            r += separator
            r += "ARTIKEL                              PREIS\n"
            r += "-" * 42 + "\n"

        for p in self.positionen:
            if not export:
                r += "\n"
            r += "{anzahl_fmt:>8} {einheit:<14.14} {einzelpreis_fmt:>18}".format(
                einzelpreis_fmt=moneyfmt(p["einzelpreis"], places=3),
                anzahl_fmt="{:.2f}".format(p["anzahl"]).replace(".", ","),
                **p,
            )
            r += separator
            r += "{artikel:<29.29}  {gesamtpreis:>11}\n".format(
                gesamtpreis=moneyfmt(self.summe_position(p), places=3), **p
            )

        if not export:
            # Insert double line
            r += "=" * 42 + "\n"

            r += "{0:<28}  EUR {1:>7} \n".format("Gezahlt", moneyfmt(self.summe))
            # tax (not for invoices before the first date)
            for text, _, tax in self.ust_posten() if show_ust else []:
                if tax is None:
                    r += "".join(line + "\n" for line in textwrap.wrap(text, 42))
                else:
                    r += "{0:<28.28}  EUR {1:>7} \n".format(text, moneyfmt(tax))
            r += "\n"

            # Add Footer
            for l in footer.split("\n"):
                r += "{0:^42.42}\n".format(l)

        return r

    def beleg_text(self, cfg: ConfigParser) -> str:
        """
        the receipt as sent to the printer (without the logo), with header and footer
        from config.ini, see :meth:`Kasse.beleg_speichern`. The included tax is shown
        unless switched off by "receipt = off" in section [umsatzsteuer].

        :param cfg: ConfigParser with the content of config.ini
        :raise ValueError: if the settings in section [umsatzsteuer] are invalid

        "ẞ" is replaced by "ß".
        """
        return self.receipt(
            header=cfg.get("receipt", "header", fallback=""),
            footer=cfg.get("receipt", "footer", fallback=""),
            show_ust=UstAnzeige.from_config(cfg).receipt,
        ).replace("ẞ", "ß")

    def print_receipt(self, cfg: ConfigParser, text: Optional[str] = None) -> None:
        """
        print the receipt on the network printer given in section [receipt] of config.ini

        This does not record that it was printed, see :meth:`Kasse.beleg_gedruckt` and
        :meth:`Kasse.beleg_speichern`.

        :param cfg: ConfigParser with the content of config.ini
        :param text: the text to print, see :meth:`beleg_text`; None: beleg_text(cfg)
        """
        if text is None:
            text = self.beleg_text(cfg)
        printer = escpos_printer.Network(
            cfg.get("receipt", "host"),
            cfg.getint("receipt", "port"),
            profile=cfg.get("receipt", "profile"),
            magic_encode_args={"defaultsymbol": " "},
        )
        try:
            printer.image(cfg.get("receipt", "logo"))
            printer.text("\n")
            printer.text(text)
            printer.cut(mode="PART")
        finally:
            printer.close()


class Buchung(object):
    """
    One booking on one account, e.g. "Handkasse" (table buchung).

    Every transaction has at least two bookings whose amounts add up to 0, see
    :meth:`Kasse.buchen`. A sale is booked as +total on the account that received the money and
    -total on "Besucher". Client accounts are separate, see :class:`Kundenbuchung`.
    """

    __slots__ = ["id", "datum", "konto", "rechnung", "betrag", "kommentar", "_kasse"]

    def __init__(
        self,
        konto: str,
        betrag: Decimal,
        rechnung: Optional[int] = None,
        kommentar: Optional[str] = None,
        id: Optional[int] = None,
        datum: Optional[datetime] = None,
    ) -> None:
        """
        :param konto: name of the account
        :param betrag: amount in EUR (Decimal), may be negative
        :param rechnung: number of the invoice, if this booking belongs to a sale
        :param kommentar: reason of the booking, required if there is no invoice
        :param id: id in the database; None if it is not stored yet
        :param datum: date and time, None: now. All bookings of a transaction need the same date.
        :raise ValueError: if there is neither an invoice nor a comment
        """
        self.id = id
        if not datum:
            self.datum = datetime.now()
        else:
            self.datum = datum
        assert isinstance(self.datum, datetime), "unexpected type of date: " + repr(
            datum
        )
        self.konto = konto
        self.rechnung = rechnung
        self.betrag = betrag
        self.kommentar = kommentar
        # set by Kasse.get_buchungen(), for finding the tax of the invoice
        self._kasse: Optional["Kasse"] = None

        if not rechnung and not kommentar:
            raise ValueError(
                "Brauche zwingend Rechnungsreferenz oder Kommentar zu jeder Buchung."
            )

    @classmethod
    def load_from_id(cls, id, cur):
        cur.execute(
            "SELECT id, datum, konto, rechnung, betrag, kommentar FROM buchung WHERE id = ?",
            (id,),
        )
        row = cur.fetchone()

        if row is None:
            raise NoDataFound()

        return cls.load_from_row(row)

    @classmethod
    def load_from_row(cls, row):
        b = cls(
            id=row[0],
            datum=str2date(row[1]),
            konto=row[2],
            rechnung=row[3],
            betrag=Decimal(row[4]),
            kommentar=row[5],
        )
        return b

    def _store(self, cur):
        cur.execute(
            "INSERT INTO buchung (datum, konto, rechnung, betrag, kommentar) VALUES "
            + "(?, ?, ?, ?, ?)",
            (
                date2str(self.datum),
                self.konto,
                self.rechnung,
                str(self.betrag),
                self.kommentar,
            ),
        )
        self.id = cur.lastrowid

    @property
    def beschreibung(self):
        s = ""
        if self.rechnung:
            s += "Rechnung: " + str(self.rechnung)
            if self.kommentar:
                s += "(" + self.kommentar + ")"
        elif self.kommentar:
            s += self.kommentar
        else:
            s = "KEINE BESCHREIBUNG"
        return s

    @property
    def ust(self) -> Optional[Decimal]:
        """
        tax included in the amount: the stored tax of its invoice (see
        :attr:`Rechnung.ust`), negative for a negative amount

        None for bookings without an invoice (e.g. transfers), these are not sales, and
        for invoices without tax (before the first date, or only at a rate of 0).

        :raise KassenbuchDataError: if the booking was not loaded by
            :meth:`Kasse.get_buchungen`, or see :meth:`Rechnung.ust_posten`
        """
        if not self.rechnung:
            return None
        if self._kasse is None:
            raise KassenbuchDataError(
                f"booking {self.id}: tax unknown, the booking was not loaded from the "
                "database"
            )
        tax = self._kasse.ust_der_rechnung(self.rechnung)
        if tax is None:
            return None
        return -tax if self.betrag < 0 else tax

    def to_string(self, show_ust: bool = False) -> str:
        """
        the booking as one line of a table, for the column titles see :attr:`header` and
        :meth:`header_ust`

        :param show_ust: add a column with the included tax, see :attr:`ust`. Like the amount, it
            is shown without sign; "-----" if there is no tax.
        """
        formatstr = ""

        if self.betrag > 0:
            # Sollbuchung
            formatstr = "{datum:%Y-%m-%d %H:%M}              {konto:<13}       {betrag:>7.2f} {beschreibung}"
        else:
            # Habenbuchung
            formatstr = "{datum:%Y-%m-%d %H:%M} {konto:<13}            {betrag:>7.2f}         {beschreibung}"

        beschreibung = self.beschreibung
        if show_ust:
            amount = self.ust
            ust_str = UST_NONE if amount is None else f"{abs(amount):.2f}"
            beschreibung = f"{ust_str:>11} {beschreibung}"

        return formatstr.format(
            datum=self.datum,
            konto=self.konto,
            beschreibung=beschreibung,
            betrag=abs(self.betrag),
        )

    header = (
        "DATUM            SOLLKONTO    HABENKONTO    SOLL    HABEN   BESCHREIBUNG\n"
    )

    @staticmethod
    def header_ust() -> str:
        """column titles for to_string(show_ust=True)"""
        title = Steuerregeln.aktuell().title
        return Buchung.header.replace("BESCHREIBUNG", f"{title} BESCHREIBUNG")

    def __repr__(self):
        s = "<%s(id=%s, datum=%s, konto=%s, rechnung=%s, betrag=%s, kommentar=%s)>" % (
            self.__class__.__name__,
            self.id,
            self.datum.__repr__(),
            self.konto,
            self.rechnung,
            self.betrag.__repr__(),
            self.kommentar,
        )
        return s.__repr__()


class Kasse(object):
    """
    The database (sqlite) with all invoices, bookings, client accounts and receipts.

    :param sqlite_file: file name of the database, see :meth:`__init__`
    """

    def __init__(self, sqlite_file=":memory:"):
        """
        open the database, and create missing tables, columns and indexes

        A database of an older version is converted this way: new columns are added, existing rows
        are not changed and have NULL there.

        :param sqlite_file: file name, it is created if it does not exist; default: a temporary
            database in memory
        """
        self.con = sqlite3.connect(sqlite_file)
        self.cur = self.con.cursor()
        self.con.text_factory = str

        # Documentation of the database: SQLite stores the comments of CREATE TABLE and
        # ADD COLUMN and shows them with ".schema". Only /* */ works for ADD COLUMN. A
        # table that already exists keeps its old text without comments.
        #
        # In all tables: dates are local time as text (DATE_FORMAT); amounts of money are
        # EUR as text (Decimal), never as float.
        cur = self.cur
        cur.execute(
            """CREATE TABLE IF NOT EXISTS buchung(
            /* bookings on the accounts of the Kasse (double-entry: the bookings of one
               transaction add up to 0). Purchases on client accounts are not here, see
               kundenbuchung. */
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum, /* date and time */
            konto, /* account, e.g. FAUKarte, Handkasse, Besucher */
            rechnung INT, /* rechnung.id if this is the payment of an invoice, else NULL */
            betrag TEXT, /* amount in EUR, signed */
            kommentar TEXT /* reason of a booking without invoice, e.g. a transfer */
            )"""
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS rechnung(
            /* invoices: one per sale, never changed afterwards. The lines are in position,
               the payment in buchung or (client account) in kundenbuchung. */
            id INTEGER PRIMARY KEY AUTOINCREMENT, /* invoice number */
            datum /* date and time of the sale, determines the tax rate */
            )"""
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS position(
            /* lines of the invoices */
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rechnung INT, /* rechnung.id */
            anzahl TEXT, /* quantity (Decimal), negative e.g. for rounding down */
            einheit TEXT, /* unit, e.g. Meter */
            artikel TEXT, /* name of the product at the time of the sale */
            einzelpreis TEXT, /* price per unit in EUR including tax, not rounded to cents;
                                 total of the line = anzahl * einzelpreis */
            produkt_ref TEXT /* product number, e.g. 9996 = rounding */
            )"""
        )
        # tax, fixed at the sale by Rechnung.ust_festlegen()
        self._add_columns(
            "position",
            ust_prozent="""TEXT /* tax rate in percent at the sale, e.g. 19 or 8.4; 0 = no
                tax; NULL = sold before the first tax rate, or stored by a version of the
                program without this column */""",
            ust_betrag="""TEXT /* tax included in this line, in EUR, rounded to 6 decimal
                places. Only for information and debugging: do NOT add these up to get the
                tax of an invoice. That is calculated from the exact total of all lines with
                the same rate, then rounded to cents (Rechnung.ust_posten). */""",
            ust_text="""TEXT /* text of the tax rate at the sale, shown on the invoice, e.g.
                davon Ust (19%) */""",
            ust_tag="""TEXT /* tax tag used at the sale (kunde.steuer_tag); NULL = rate
                without tag */""",
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS beleg(
            /* receipts as text: one row per sale, and one more per reprint with
               "kassenbuch.py receipt --print" */
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rechnung INT, /* rechnung.id */
            datum, /* date and time when this row was stored */
            gedruckt INT, /* 1 = sent to the printer, 0 = only stored */
            text TEXT /* the receipt as sent to the printer, without the logo */
            )"""
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS bargeld(
            /* cash counts: number of coins and notes of each value */
            datum, /* date and time */
            cent_1 INT,
            cent_2 INT,
            cent_5 INT,
            cent_10 INT,
            cent_20 INT,
            cent_50 INT,
            euro_1 INT,
            euro_2 INT,
            euro_5 INT,
            euro_10 INT,
            euro_20 INT,
            euro_50 INT,
            euro_100 INT,
            euro_200 INT,
            euro_500 INT,
            kommentar TEXT)"""
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS kunde(
            /* client accounts */
            id INTEGER PRIMARY KEY AUTOINCREMENT, /* client number */
            name UNIQUE NOT NULL,
            pin, /* 4 digits as text. With a minus in front (-1234), the account is
                    deactivated and keeps its PIN. 0000 = deactivated without a PIN.
                    Anything else is invalid and also counts as deactivated */
            schuldengrenze, /* highest debt in EUR, -1 = unlimited */
            email,
            telefon,
            adresse,
            kommentar /* free text; if it starts with #admin#, the account may create
                         other accounts in the GUI */
            )"""
        )
        self._add_columns(
            "kunde",
            steuer_tag="""TEXT /* tax tag: selects the tax rate for purchases on this
                account, TAG in the keys DATE_TAG_percent and DATE_TAG_text of config.ini;
                NULL = rate without tag. Changing it only affects future sales. */""",
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS kundenbuchung(
            /* bookings on client accounts: purchases, payments, manual charges */
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum, /* date and time */
            kunde, /* kunde.id */
            rechnung INT, /* rechnung.id if this is a purchase, else NULL */
            betrag TEXT, /* amount in EUR: negative = purchase or charge, positive = paid in */
            kommentar TEXT /* reason of a booking without invoice */
            )"""
        )
        cur.execute(
            """CREATE TABLE IF NOT EXISTS statistik(
            /* not used by the program */
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            datum,
            gruppe,
            user,
            rechnung INT,
            betrag)"""
        )

        # search indexes for faster execution
        cur.execute("CREATE INDEX IF NOT EXISTS buchungDateIndex ON buchung(datum)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS buchungRechnungIndex ON buchung(rechnung)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS rechnungDateIndex ON rechnung(datum)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS positionRechnungIndex ON position(rechnung)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS bargeldDateIndex ON bargeld(datum)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS kundenbuchungDateIndex ON kundenbuchung(datum)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS kundenbuchungKundeIndex ON kundenbuchung(kunde)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS statistikDateIndex ON statistik(datum)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS statistikRechnungIndex ON statistik(rechnung)"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS belegRechnungIndex ON beleg(rechnung)")
        self.con.commit()
        # tax of invoices, see ust_der_rechnung()
        self._ust_cache: Dict[int, Optional[Decimal]] = {}

    def _add_columns(self, table: str, **columns: str) -> None:
        """
        add missing columns to an existing table, for databases of older versions

        :param table: name of the table
        :param columns: name="TYPE /* comment */" for each column. SQLite stores the comment and
            shows it with ".schema"; comments with "--" do not work here.
        """
        self.cur.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in self.cur.fetchall()}
        for name, definition in columns.items():
            if name not in existing:
                self.cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def steuer_tags_pruefen(self) -> None:
        """
        check the tax tags of all client accounts, e.g. after changing config.ini

        The GUI calls this at startup, so that an unknown tag is not only noticed when a customer
        pays.

        :raise UstError: if an account has a tag without a rate in config.ini
        """
        self.cur.execute(
            "SELECT id, steuer_tag FROM kunde WHERE steuer_tag IS NOT NULL ORDER BY id"
        )
        for kunde, tag in self.cur.fetchall():
            try:
                Steuerregeln.aktuell().tag_pruefen(tag)
            except UstError as e:
                raise UstError(f"client account {kunde}: {e}")

    def ust_der_rechnung(self, rechnung_id: int) -> Optional[Decimal]:
        """
        tax of an invoice (see :attr:`Rechnung.ust`), None for an invoice that does not
        exist. Stored invoices do not change, so the result is kept.

        :param rechnung_id: number of the invoice
        :raise KassenbuchDataError, UstError: see :meth:`Rechnung.ust_posten`
        """
        if rechnung_id not in self._ust_cache:
            try:
                r = Rechnung.load_from_id(rechnung_id, self.cur, load_zahlungsart=False)
                self._ust_cache[rechnung_id] = r.ust
            except NoDataFound:
                self._ust_cache[rechnung_id] = None
        return self._ust_cache[rechnung_id]

    def beleg_speichern(self, rechnung_id: int, text: str, gedruckt: bool) -> int:
        """
        store the text of a receipt (see :meth:`Rechnung.beleg_text`), without commit

        :param rechnung_id: number of the invoice
        :param text: the text as sent to the printer
        :param gedruckt: whether it was printed
        :return: id of the entry, see :meth:`beleg_gedruckt`
        """
        self.cur.execute(
            "INSERT INTO beleg (rechnung, datum, gedruckt, text) VALUES (?, ?, ?, ?)",
            (rechnung_id, date2str(datetime.now()), int(gedruckt), text),
        )
        return self.cur.lastrowid

    def beleg_gedruckt(self, beleg_id: int) -> None:
        """
        mark a stored receipt as printed, and commit

        :param beleg_id: id of the entry, as returned by :meth:`beleg_speichern`
        """
        self.cur.execute("UPDATE beleg SET gedruckt = 1 WHERE id = ?", (beleg_id,))
        self.con.commit()

    def belege(self, rechnung_id: int) -> List[Tuple[datetime, bool, str]]:
        """
        stored receipts of an invoice

        :param rechnung_id: number of the invoice
        :return: [(date, printed, text)], oldest first; [] if there are none, e.g. for sales
            before receipts were stored
        """
        self.cur.execute(
            "SELECT datum, gedruckt, text FROM beleg WHERE rechnung = ? ORDER BY id",
            (rechnung_id,),
        )
        return [(str2date(d), bool(g), t) for d, g, t in self.cur.fetchall()]

    @staticmethod
    def _date_query_generator(from_table=None, from_date=None, until_date=None):
        """
        returns a string for a SQL query to rechnung or buchung

        :param from_table: which table should be queried
        :param from_date: datetime start date (included)
        :param until_date: datetime end date (not included)
        :type from_date: datetime.datetime | None
        :type until_date: datetime.datetime | None
        :return: query string
        """
        known_tables = ["buchung", "rechnung"]
        if from_table not in known_tables:
            raise NotImplementedError(f"unimplemented table {from_table}")

        query = f"SELECT id FROM {from_table}"
        if from_date and until_date:
            query = (
                query
                + f" WHERE datum >= '{date2str(from_date)}' AND datum < '{date2str(until_date)}'"
            )
        elif from_date:
            query = query + f" WHERE datum >= '{date2str(from_date)}'"
        elif until_date:
            query = query + f" WHERE datum < '{date2str(until_date)}'"

        query = query + " ORDER BY datum ASC"
        return query

    @property
    def buchungen(self):
        return self.get_buchungen()

    def get_buchungen(self, from_date=None, until_date=None):
        """
        get accounting records between the given dates.

        If a date is ``None``, no filter will be applied.

        :param from_date: start datetime (included)
        :param until_date: end datetime (not included)
        :type from_date: datetime.datetime | None
        :type until_date: datetime.datetime | None

        :return: list of :class:`Buchung`, sorted by date. They know this Kasse, which
            :attr:`Buchung.ust` needs.
        """
        buchungen = []

        query = Kasse._date_query_generator(
            from_table="buchung", from_date=from_date, until_date=until_date
        )
        self.cur.execute(query)
        for row in self.cur.fetchall():
            b = Buchung.load_from_id(row[0], self.cur)
            b._kasse = self
            buchungen.append(b)

        return buchungen

    @property
    def rechnungen(self):
        return self.get_rechnungen()

    def get_rechnungen(
        self,
        from_date: Optional[datetime] = None,
        until_date: Optional[datetime] = None,
    ) -> List["Rechnung"]:
        """
        get invoices between the given dates.

        If a date is ``None``, no filter will be applied.

        :param from_date: start datetime (included)
        :param until_date: end datetime (not included)
        :type from_date: datetime.datetime | None
        :type until_date: datetime.datetime | None

        :return: list of :class:`Rechnung` with their payment methods, sorted by date
        """
        rechnungen = []

        query = Kasse._date_query_generator(
            from_table="rechnung", from_date=from_date, until_date=until_date
        )
        self.cur.execute(query)
        for row in self.cur.fetchall():
            rechnungen.append(
                Rechnung.load_from_id(row[0], self.cur, load_zahlungsart=False)
            )
        Rechnung._load_zahlungsarten(self.cur, rechnungen)

        return rechnungen

    @property
    def kunden(self):
        kunden = []

        self.cur.execute("SELECT id FROM kunde")
        for row in self.cur.fetchall():
            kunden.append(Kunde.load_from_id(row[0], self.cur))

        return kunden

    def buchen(self, buchungen):
        saldo = Decimal()
        konten = []
        daten = set()
        for b in buchungen:
            assert isinstance(b.betrag, (Decimal, int)), "amount must be Decimal"
            assert (
                b.betrag % Decimal("0.01") == 0
            ), "amount must be a multiple of 0.01 - half cents are not allowed"
            saldo += b.betrag
            konten.append(b.konto)
            daten.add(b.datum)

        assert (
            len(konten) >= 2
        ), "Ein Buchungsfall muss mindestens zwei Konten umfassen."
        assert saldo == 0, "Ein Buchungsfall muss ein Saldo von genau Null haben."
        assert (
            len(daten) == 1
        ), "Alle Buchungen in einem Buchungsfall muessen das selbe Datum haben."

        for b in buchungen:
            b._store(self.cur)
        self.con.commit()

    def to_string(
        self,
        from_date=None,
        until_date=None,
        snapshot_time=None,
        show_receipts=True,
        show_ust_bookings=False,
        show_ust_invoices=False,
    ):
        # TODO saldo vorher und nachher mit ausgeben
        """
        get detailled accounting information as text

        :param from_date: see :meth:`get_buchungen`
        :param until_date: see :meth:`get_buchungen`
        :param snapshot_time: to guard against race-conditions, fetch ``datetime.datetime.now()``
                              at the startup of your script and pass it to :meth:`to_string` and
                              :meth:`summary_to_string`. It will be used if `until_date` is not set.
        :type snapshot_time: datetime.datetime | None
        :param boolean show_receipts: output receipts
        :param boolean show_ust_bookings: show the tax included in each booking, and its sum
            per account. Purchases on client accounts have no bookings, so their tax is not
            in these sums.
        :param boolean show_ust_invoices: show the tax included in each invoice (receipt)

        :raise KassenbuchDataError: if the payment or the tax of an invoice is inconsistent
        """

        s = ""
        if not snapshot_time:
            snapshot_time = datetime.now()
        filter_until_date = until_date or snapshot_time
        if until_date and until_date > snapshot_time:
            # the guard against race conditions doesn't work here -- exit.
            raise Exception(
                "The requested end date is in the future. If you called kassenbuch.py, "
                "please omit the parameter <until>. If you want to, you can also "
                "specify an exact time shortly in the past like '2015-12-31 12:49:00', "
                "if you use quotes for the shell argument."
            )

        if from_date:
            s += self.summary_to_string(from_date) + "\n\n\n"
        s += "Buchungen:\n"
        s += Buchung.header_ust() if show_ust_bookings else Buchung.header
        buchungen = self.get_buchungen(from_date, filter_until_date)
        for b in buchungen:
            s += b.to_string(show_ust=show_ust_bookings) + "\n"

        if show_receipts:
            rechnungen = self.get_rechnungen(from_date, filter_until_date)
            s += "\n\nRechnungen:\n"
            for r in rechnungen:
                s += r.to_string(show_ust=show_ust_invoices) + "\n"

        konto_saldi = {}
        # sum of the tax column of the bookings; accounts without any tax are missing
        konto_ust: Dict[str, Decimal] = {}
        for b in buchungen:
            konto_saldi[b.konto] = konto_saldi.get(b.konto, Decimal(0)) + b.betrag
            if show_ust_bookings and b.ust is not None:
                konto_ust[b.konto] = konto_ust.get(b.konto, Decimal(0)) + b.ust

        s += "\nKonten:\n"
        s += "KONTO               "
        title = "SALDOAENDERUNG" if from_date or until_date else "SALDO"
        if show_ust_bookings:
            title = f"{title:<14} {Steuerregeln.aktuell().title:>14}"
        s += title + "\n"

        for konto, saldo in konto_saldi.items():
            s += "{0:<16} {1:>8.2f} EUR".format(konto, saldo)
            if show_ust_bookings:
                ust = f"{konto_ust[konto]:.2f} EUR" if konto in konto_ust else UST_NONE
                s += f"      {ust:>14}"
            s += "\n"

        s += "\n\n\n" + self.summary_to_string(filter_until_date)

        return s

    def summary_to_string(self, date=None, snapshot_time=None):
        """
        Output account totals at given date.

        :type date: datetime.datetime | None
        :type snapshot_time: datetime.datetime | None
        :rtype: str
        """
        string = ""
        date = date or snapshot_time or datetime.now()

        buchungen = self.get_buchungen(from_date=None, until_date=date)

        string += "Kassenstand am {0}:\n".format(date)
        if not buchungen:
            string += "(noch keine Buchungen an diesem Datum -- 0 EUR)\n"
            return string
        else:
            string += (
                "(letzte darin enthaltene Buchung ist '{title}' vom {end})\n".format(
                    title=buchungen[-1].beschreibung, end=buchungen[-1].datum
                )
            )

        konto_haben = {}
        konto_soll = {}
        konto_saldi = {}
        for b in buchungen:
            if b.betrag > 0:
                konto_haben[b.konto] = konto_haben.get(b.konto, Decimal(0)) + b.betrag
            else:
                konto_soll[b.konto] = konto_soll.get(b.konto, Decimal(0)) - b.betrag

            konto_saldi[b.konto] = konto_saldi.get(b.konto, Decimal(0)) + b.betrag

        string += "{:<16} {:>10} {:>10} {:>10}\n".format(
            "KONTO", "HABEN", "SOLL", "SALDO"
        )
        for konto, saldo in konto_saldi.items():
            string += "{0:<16} {1:>10.2f} {2:>10.2f} {3:>10.2f} EUR\n".format(
                konto,
                konto_haben.get(konto, Decimal(0)),
                konto_soll.get(konto, Decimal(0)),
                saldo,
            )
        return string


class Kunde(object):
    """
    A client account (table kunde), on which customers can pay with client number and PIN.

    The balance (:attr:`summe`) is the sum of its bookings, see :class:`Kundenbuchung`.
    """

    def __init__(
        self,
        name,
        pin="0000",
        schuldengrenze=None,
        email=None,
        telefon=None,
        adresse=None,
        kommentar=None,
        id=None,
        steuer_tag=None,
    ):
        """
        :param name: unique name of the account
        :param pin: 4 digits as text; with a minus in front or "0000", the account is deactivated,
            see :attr:`deaktiviert`
        :param schuldengrenze: highest debt in EUR (Decimal), -1: unlimited
        :param email: e-mail address
        :param telefon: phone number
        :param adresse: postal address
        :param kommentar: free text; "#admin#" at the start makes this an admin account, which can
            create other accounts in the GUI
        :param id: client number; None if it is not stored yet
        :param steuer_tag: tax tag, selects the tax rate for purchases on this account, see
            :class:`Steuerblock`; None: rate without tag
        """
        self.id = id
        self.name = name
        self.pin = pin
        self.schuldengrenze = schuldengrenze
        self.email = email
        self.telefon = telefon
        self.adresse = adresse
        self.kommentar = kommentar
        self.steuer_tag = steuer_tag

        self.buchungen = []

    @property
    def deaktiviert(self) -> bool:
        """
        True if the account is deactivated: it cannot be used for payments in the GUI.

        This is stored in :attr:`pin`: a minus in front of the PIN ("-1234") means
        deactivated. "0000" also means deactivated, but there is no PIN to go back to.

        Only exactly four digits are active. Everything else, e.g. a typo from editing the
        database by hand (" -1234"), counts as deactivated.

        Manual bookings ("kassenbuch.py client charge" and "payup") are still possible, e.g. to
        settle the balance.
        """
        return not re.fullmatch("[0-9]{4}", str(self.pin)) or str(self.pin) == "0000"

    @property
    def pin_ohne_vorzeichen(self) -> Optional[str]:
        """
        the PIN without the minus of a deactivated account

        :return: 4 digits, "0000" if the account has no PIN, None if the stored PIN is invalid
        """
        match = re.fullmatch("-?([0-9]{4})", str(self.pin))
        return match.group(1) if match else None

    def deaktivieren(self) -> None:
        """
        deactivate the account, keep the PIN; no effect if already deactivated

        This only changes the object, see :meth:`store`.
        """
        if not self.deaktiviert:
            self.pin = f"-{self.pin}"

    def aktivieren(self) -> None:
        """
        reactivate the account with its old PIN; no effect if it is active

        :raise ValueError: if the account has no PIN (0000) or an invalid one

        This only changes the object, see :meth:`store`.
        """
        pin = self.pin_ohne_vorzeichen
        if pin is None or pin == "0000":
            raise ValueError("account has no valid PIN")
        self.pin = pin

    @classmethod
    def load_from_id(cls, id, cur):
        """
        load a client account with its bookings

        :param id: client number
        :param cur: sqlite cursor
        :raise NoDataFound: if there is no account with this number
        """
        cur.execute(
            "SELECT id, name, pin, schuldengrenze, email, telefon, adresse, kommentar, "
            + "steuer_tag FROM kunde WHERE id = ?",
            (id,),
        )
        row = cur.fetchone()

        if row is None:
            raise NoDataFound()

        return cls.load_from_row(row, cur)

    @classmethod
    def load_from_name(cls, name, cur):
        """
        load a client account with its bookings

        :param name: exact name of the account
        :param cur: sqlite cursor
        :raise NoDataFound: if there is no account with this name
        """
        cur.execute(
            "SELECT id, name, pin, schuldengrenze, email, telefon, adresse, kommentar, "
            + "steuer_tag FROM kunde WHERE name = ?",
            (name,),
        )
        row = cur.fetchone()

        if row is None:
            raise NoDataFound()

        return cls.load_from_row(row, cur)

    @classmethod
    def load_from_row(cls, row, cur):
        """
        load a client account of which the row was already read

        :param row: (id, name, pin, schuldengrenze, email, telefon, adresse, kommentar,
            steuer_tag) from table kunde
        :param cur: sqlite cursor, for loading the bookings
        """
        b = cls(
            id=row[0],
            name=row[1],
            pin=row[2],
            schuldengrenze=Decimal(row[3]),
            email=row[4],
            telefon=row[5],
            adresse=row[6],
            kommentar=row[7],
            steuer_tag=row[8],
        )

        b._load_buchungen(cur)

        return b

    def store(self, cur: sqlite3.Cursor) -> None:
        """
        store the account and its bookings: as a new account if :attr:`id` is None, else
        overwrite the existing one

        The tax tag is not checked here, see :meth:`Steuerregeln.tag_pruefen`.

        :param cur: sqlite cursor, there is no commit
        :return: client number
        :raise sqlite3.IntegrityError: if the name is already used by another account
        """
        if self.id is None:
            cur.execute(
                "INSERT INTO kunde (name, pin, schuldengrenze, email, telefon, adresse, "
                + "kommentar, steuer_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.name,
                    self.pin,
                    str(self.schuldengrenze),
                    self.email,
                    self.telefon,
                    self.adresse,
                    self.kommentar,
                    self.steuer_tag,
                ),
            )
            self.id = cur.lastrowid
        else:
            cur.execute(
                "UPDATE kunde SET name=?, pin=?, schuldengrenze=?, email=?, telefon=?, "
                + "adresse=?, kommentar=?, steuer_tag=? WHERE id=?",
                (
                    self.name,
                    self.pin,
                    str(self.schuldengrenze),
                    self.email,
                    self.telefon,
                    self.adresse,
                    self.kommentar,
                    self.steuer_tag,
                    self.id,
                ),
            )

        for b in self.buchungen:
            b.store(cur)

        return self.id

    def _load_buchungen(self, cur: sqlite3.Cursor) -> None:
        """loads all transactions of a client (by id) and discards current transactions

        This function loads all transactions of a client. The id of the client is specified in
        :py:attr:`FabLabKasse.kassenbuch.Kunde.id`. It discards the content of
        :py:attr:`FabLabKasse.kassenbuch.Kunde.buchungen`.
        :param cur: sqlite cursor to database
        :type cur: sqlite3.Cursor
        """
        self.buchungen = []

        if self.id is None:
            return

        cur.execute(
            "SELECT id, datum, kunde, rechnung, betrag, kommentar FROM kundenbuchung "
            + "WHERE kunde=? ORDER BY id ASC",
            (self.id,),
        )

        for row in cur:
            self.buchungen.append(Kundenbuchung.load_from_row(row))

    def add_buchung(self, betrag, rechnung=None, kommentar=None, datum=None):
        self.buchungen.append(
            Kundenbuchung(
                self.id, betrag, rechnung=rechnung, kommentar=kommentar, datum=datum
            )
        )

    @property
    def summe(self):
        summe = Decimal(0)

        for b in self.buchungen:
            summe += b.betrag

        return summe

    def to_string(self, short=False, cur=None):
        """
        the account as text, as in "kassenbuch.py client show"

        This includes the PIN, without the minus of a deactivated account, and the status. An
        invalid PIN is shown in quotes, so that spaces are visible.

        :param short: True: only the data of the account; False: also its bookings
        :param cur: sqlite cursor; if given (and not short), the invoices of the bookings are
            loaded and shown as well
        """
        summary = """Kunde: {name} (#{id}):
    Schuldengrenze: {schuldengrenze:.2f} EUR
    Mail:           {email}
    Telefon:        {telefon}
    Adresse:        {adresse}
    Kommentar:      {kommentar}
    Steuer-Tag:     {steuer_tag}
    PIN:            {pin}
    Status:         {status}""".format(
            id=self.id,
            name=self.name,
            schuldengrenze=self.schuldengrenze,
            email=self.email,
            telefon=self.telefon,
            adresse=self.adresse,
            kommentar=self.kommentar,
            steuer_tag=self.steuer_tag or "-",
            # repr() makes spaces visible
            pin=self.pin_ohne_vorzeichen or f"{self.pin!r} (ungültig)",
            status="deaktiviert" if self.deaktiviert else "aktiv",
        )

        if short:
            return summary
        else:
            details = Kundenbuchung.header
            details += "\n".join((b.to_string() for b in self.buchungen))
            details += "\n\n"
            # output receipts if a SQL cursor object is given
            if cur:
                rechnungen = [
                    Rechnung.load_from_id(b.rechnung, cur)
                    for b in self.buchungen
                    if isinstance(b.rechnung, int)
                ]
                details += "\n\n".join(r.to_string() for r in rechnungen)
            return summary + "\n\n" + details

    def __repr__(self):
        s = "<%s(id=%s, name=%s, pin=%s" % (
            self.__class__.__name__,
            self.id,
            str(self.name),
            self.pin,
        )
        if self.schuldengrenze is not None:
            s += ", schuldengrenze=%s" % self.schuldengrenze.__repr__()
        if self.email is not None:
            s += ", email=%s" % self.email
        if self.telefon is not None:
            s += ", telefon=%s" % self.telefon
        if self.adresse is not None:
            s += ", adresse=%s" % self.adresse
        if self.kommentar is not None:
            s += ", kommentar=%s" % self.kommentar
        s += ")>"
        return s


class Kundenbuchung(object):
    def __init__(
        self, kunde, betrag, rechnung=None, kommentar=None, id=None, datum=None
    ):
        self.id = id
        if not datum:
            self.datum = datetime.now()
        else:
            self.datum = datum
        self.kunde = kunde
        self.rechnung = rechnung
        self.betrag = betrag
        self.kommentar = kommentar

        if not rechnung and not kommentar:
            raise ValueError(
                "Brauche zwingend Rechnungsreferenz oder Kommentar zu jeder Buchung."
            )

    @classmethod
    def load_from_id(cls, id, cur):
        cur.execute(
            "SELECT id, datum, kunde, rechnung, betrag, kommentar FROM kundenbuchung "
            + "WHERE id = ?",
            (id,),
        )
        row = cur.fetchone()

        if row is None:
            raise NoDataFound()

        return cls.load_from_row(row)

    @classmethod
    def load_from_row(cls, row):
        b = cls(
            id=row[0],
            datum=str2date(row[1]),
            kunde=row[2],
            rechnung=row[3],
            betrag=Decimal(row[4]),
            kommentar=row[5],
        )
        return b

    def store(self, cur):
        if self.id is None:
            cur.execute(
                "INSERT INTO kundenbuchung (datum, kunde, rechnung, betrag, kommentar) "
                + "VALUES (?, ?, ?, ?, ?)",
                (
                    date2str(self.datum),
                    self.kunde,
                    self.rechnung,
                    str(self.betrag),
                    self.kommentar,
                ),
            )
            self.id = cur.lastrowid
        else:
            cur.execute(
                "UPDATE kundenbuchung SET datum=?, kunde=?, rechnung=?, betrag=?, "
                + "kommentar=? WHERE id=?",
                (
                    date2str(self.datum),
                    self.kunde,
                    self.rechnung,
                    str(self.betrag),
                    self.kommentar,
                    self.id,
                ),
            )

        return self.id

    @property
    def beschreibung(self):
        s = ""
        if self.rechnung:
            s += "Rechnung: " + str(self.rechnung)
            if self.kommentar:
                s += "(" + self.kommentar + ")"
        elif self.kommentar:
            s += self.kommentar
        else:
            s = "KEINE BESCHREIBUNG"
        return s

    def to_string(self):
        formatstr = ""

        formatstr = "{datum:%Y-%m-%d %H:%M}    {betrag:>8.2f}    {beschreibung}"

        return formatstr.format(
            datum=self.datum, beschreibung=self.beschreibung, betrag=self.betrag
        )

    header = "DATUM              BETRAG       BESCHREIBUNG\n"

    def __repr__(self):
        s = "<%s(id=%s, datum=%s, kunde=%s, rechnung=%s, betrag=%s, kommentar=%s)>" % (
            self.__class__.__name__,
            self.id,
            self.datum.__repr__(),
            self.kunde,
            self.rechnung,
            self.betrag.__repr__(),
            self.kommentar,
        )
        return s


def parse_date(value):
    """
    parse date from string or None

    :type value: basestr | None
    :rtype: datetime.datetime | None
    """
    if isinstance(value, str) and value != "":
        value = value.lower().strip()
        if value in ["now", "today"]:
            return datetime.today()
        elif value == "yesterday":
            return datetime.today() - timedelta(1)
        else:
            return dateutil.parser.parse(value)
    if not value:
        return None
    else:
        raise ValueError("cannot parse date value")


def argparse_parse_date(date):
    """
    a wrapper for parings dates for argparse

    :type date: see :meth:`parse_date`
    :rtype: see :meth:`parse_date`
    """
    try:
        return parse_date(date)
    except ValueError as e:
        raise argparse.ArgumentTypeError(e.message)


def date_argcomplete(prefix, **kwargs):
    """tab completion for date"""
    years = range(2010, datetime.today().year + 1)
    months = range(1, 13)
    days = range(1, 32)
    lst = [
        "{y}-{m}-{d}".format(y=y, m=m, d=d) for y in years for m in months for d in days
    ]
    lst += ["yesterday", "today", "now"]
    return [d for d in lst if d.startswith(prefix)]


def argparse_parse_currency(amount):
    """parse currencies for argparse"""
    try:
        amount = amount.replace(",", ".").replace("€", "")
        amount = amount.replace("EUR", "").strip()
        return Decimal(amount)
    except InvalidOperation as e:
        raise argparse.ArgumentTypeError(e.message)


def argparse_parse_client(value):
    """get a client out of the database by name or id"""
    cfg = scriptHelper.getConfig()
    k = Kasse(cfg.get("general", "db_file"))
    try:
        return Kunde.load_from_id(int(value), k.cur)
    except (ValueError, NoDataFound):
        pass  # ok, maybe it's not an ID but a name:
    try:
        return Kunde.load_from_name(value, k.cur)
    except NoDataFound:
        raise argparse.ArgumentTypeError(
            "Konnte keinen Kunde unter '{0}' finden.".format(value)
        )


def client_argcomplete(prefix, **kwargs):
    """tab completion for clients"""
    cfg = scriptHelper.getConfig()
    k = Kasse(cfg.get("general", "db_file"))
    lst = [c.name for c in k.kunden if c.name.startswith(prefix)]
    lst += [str(c.id) for c in k.kunden if str(c.id).startswith(prefix)]
    return lst


def argparse_parse_receipt(rid):
    """get the receipt from its id"""
    cfg = scriptHelper.getConfig()
    k = Kasse(cfg.get("general", "db_file"))
    try:
        return Rechnung.load_from_id(int(rid), k.cur)
    except (ValueError, NoDataFound):
        raise argparse.ArgumentTypeError(
            "Konnte keine Rechnung mit der ID '{0}' finden.".format(rid)
        )


def receipt_argcomplete(prefix, **kwargs):
    """tab completion for receipts"""
    cfg = scriptHelper.getConfig()
    k = Kasse(cfg.get("general", "db_file"))
    return [str(r.id) for r in k.rechnungen if str(r.id).startswith(prefix)]


def parse_args(argv=sys.argv[1:]):
    """
    Parse arguments

    :param argv: list of arguments without the program name
    :return: the parse arguments as object (see argparse doc)
    :rtype: object
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ensure-dummy-db",
        action="store_true",
        dest="ensure_dummy_db",
        help="Check that the database used is a dummy database. Otherwise exit with error.",
    )
    subparsers = parser.add_subparsers(title="actions", dest="action")

    DATE_HELP = "datetime e.g. ISO formatted, (2016-12-31 [13:37:42])"
    # show
    parser_show = subparsers.add_parser(
        "show",
        help="show receipts",
    )
    parser_show.add_argument(
        "--hide-receipts",
        action="store_true",
        dest="hide_receipts",
        default=False,
        help="Don't show receipts in summary output, just the account balances",
    )
    parser_show.add_argument(
        "--from",
        action="store",
        type=argparse_parse_date,
        metavar="date",
        dest="from_date",
        help=DATE_HELP,
    ).completer = date_argcomplete
    parser_show.add_argument(
        "--until",
        action="store",
        type=argparse_parse_date,
        metavar="date",
        dest="until_date",
        help=DATE_HELP,
    ).completer = date_argcomplete
    # export
    parser_export = subparsers.add_parser(
        "export",
        help="export books or invoices",
    )
    parser_export.add_argument(
        "what",
        action="store",
        choices=["book", "invoices"],
        help="what do you want to export (book|invoices)",
    )
    parser_export.add_argument(
        "outfile",
        action="store",
        type=argparse.FileType(mode="w", encoding="utf8"),
        default="-",
        help="the output file, - for stdout. keep in mind that this uses utf-8 even for stdout",
    )
    parser_export.add_argument(
        "--from",
        action="store",
        type=argparse_parse_date,
        metavar="date",
        dest="from_date",
        help=DATE_HELP,
    ).completer = date_argcomplete
    parser_export.add_argument(
        "--until",
        action="store",
        type=argparse_parse_date,
        metavar="date",
        dest="until_date",
        help=DATE_HELP,
    ).completer = date_argcomplete
    parser_export.add_argument(
        "--format",
        action="store",
        dest="format",
        metavar="fileformat",
        default="csv",
        choices=["csv"],
        help="format for the output file (default csv)",
    )
    # summary
    parser_summary = subparsers.add_parser(
        "summary",
        help="show the summary",
    )
    parser_summary.add_argument(
        "--until",
        action="store",
        type=argparse_parse_date,
        metavar="date",
        dest="until_date",
        help=DATE_HELP,
    ).completer = date_argcomplete
    # transfer
    parser_transfer = subparsers.add_parser(
        "transfer",
        help="transfer money from one resource to another",
    )
    parser_transfer.add_argument(
        "source",
        action="store",
        type=str,  # TODO What is a valid source? -> provide tab completion
        help="the source",
    )
    parser_transfer.add_argument(
        "destination",
        action="store",
        type=str,  # TODO What is a valid dest? -> provide tab completion
        help="the destination",
    )
    parser_transfer.add_argument(
        "amount",
        action="store",
        type=argparse_parse_currency,
        help="the amount",
    )
    parser_transfer.add_argument(
        "comment",
        action="store",
        type=str,
        nargs="+",
        help="a comment",
    )
    # receipt
    parser_receipt = subparsers.add_parser(
        "receipt",
        help="View and print receipts (Rechnungen)",
    )
    parser_receipt.add_argument(
        "--print",
        action="store_true",
        dest="print_receipt",
        default=False,
        help="print it with a connected printer",
    )
    parser_receipt.add_argument(
        "--export",
        action="store_true",
        dest="export",
        default=False,
        help="export?",
    )
    parser_receipt.add_argument(
        "receipt",
        metavar="id",
        action="store",
        type=argparse_parse_receipt,
        help="the receipt ID (Rechnungsnummer)",
    ).completer = receipt_argcomplete
    # client
    parser_client = subparsers.add_parser(
        "client",
        help="Add, show, edit, disable, list clients",
    )
    client_subparsers = parser_client.add_subparsers(
        title="actions", dest="client_action"
    )
    # client create
    parser_client_create = client_subparsers.add_parser(
        "create",
        help="Create/add a new client in interactive mode",
    )
    # client list
    parser_client_list = client_subparsers.add_parser(
        "list",
        help="List all existing clients",
    )
    parser_client_list.add_argument(
        "--maxbalance",
        "-m",
        metavar="MAX",
        type=Decimal,
        help="Restricts output to clients with a balance of MAX or below.",
    )
    parser_client_list.add_argument(
        "--inactive",
        "-i",
        metavar="N",
        type=int,
        help="Restricts output to clients with no activity for atleast N days.",
    )
    parser_client_list.add_argument(
        "--remove-zeros",
        "-z",
        action="store_true",
        default=False,
        help="Removes all clients with exactly zero balance.",
    )
    parser_client_list.add_argument(
        "--active-only",
        action="store_true",
        default=False,
        help="Removes all deactivated clients.",
    )
    # client edit
    parser_client_edit = client_subparsers.add_parser(
        "edit",
        help="Edit an existing client",
    )
    parser_client_edit.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete

    # client disable
    parser_client_disable = client_subparsers.add_parser(
        "disable",
        help="Disable an existing client (keeps the PIN, undo with 'client enable')",
    )
    parser_client_disable.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete
    # client enable
    parser_client_enable = client_subparsers.add_parser(
        "enable",
        help="Enable a disabled client again, with its old PIN",
    )
    parser_client_enable.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete
    # client show
    parser_client_show = client_subparsers.add_parser(
        "show",
        help="Shows details for an existing client "
        + "(--transactions for transactions)",
    )
    parser_client_show.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete
    parser_client_show.add_argument(
        "--transactions",
        action="store_true",
        dest="transactions",
        default=False,
        help="Show transactions of the client",
    )  # replaces old 'client summary'
    # client charge
    parser_client_charge = client_subparsers.add_parser(
        "charge",
        help="Charge the credit of an client (remove money from account)",
    )
    parser_client_charge.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete
    parser_client_charge.add_argument(
        "amount",
        action="store",
        type=argparse_parse_currency,
        help="The amount to charge in Euro",
    )
    parser_client_charge.add_argument(
        "comment",
        action="store",
        type=str,
        nargs="+",
        help="A comment for this charging",
    )
    # client payup
    parser_client_payup = client_subparsers.add_parser(
        "payup",
        help="Pay up the credit of an client (add money to account)",
    )
    parser_client_payup.add_argument(
        "client",
        action="store",
        type=argparse_parse_client,
        help="The name or id of the client",
    ).completer = client_argcomplete
    parser_client_payup.add_argument(
        "amount",
        action="store",
        type=argparse_parse_currency,
        help="The amount to payup in Euro",
    )
    parser_client_payup.add_argument(
        "comment",
        action="store",
        type=str,
        nargs="+",
        help="A comment for this payup",
    )

    if "argcomplete" in globals():
        argcomplete.autocomplete(parser)

    args = parser.parse_args(argv)

    return args


def show_or_export(
    args: argparse.Namespace, k: "Kasse", anzeige: UstAnzeige, startup_time: datetime
) -> None:
    """
    the actions "show" and "export" of main()

    :param args: parsed command line arguments, see :func:`parse_args`
    :param k: the database
    :param anzeige: in which outputs the tax is shown
    :param startup_time: time when the program was started. "show" ignores everything after
        that, so that the report is consistent if there is a sale in the meantime.
    :raise KassenbuchDataError: if the data is inconsistent
    """
    if args.action == "show":
        print(
            k.to_string(
                from_date=args.from_date,
                until_date=args.until_date,
                snapshot_time=startup_time,
                show_receipts=not args.hide_receipts,
                show_ust_bookings=anzeige.show_bookings,
                show_ust_invoices=anzeige.show_invoices,
            )
        )
        return
    ust_book = anzeige.export_book
    ust_invoices = anzeige.export_invoices
    ust_title = Steuerregeln.aktuell().title
    export_no_tax_text = Steuerregeln.aktuell().export_text_no_tax_before_first_date

    def currency(amount: Decimal) -> str:
        """amount in the format of the system language, e.g. "1,00", without EUR"""
        return locale.currency(amount, symbol=False)

    def book_ust_column(b: Buchung) -> str:
        """tax of a booking for the CSV file, "-----" if there is none"""
        amount = b.ust
        return UST_NONE if amount is None else currency(amount)

    if args.what == "book":
        # TODO Use csv.DictWriter
        writer = csv.writer(args.outfile)
        # Header
        writer.writerow(
            ["DATUM", "KONTO", "BETRAG", "RECH.NR.", "KOMMENTAR"]
            + ([ust_title] if ust_book else [])
        )
        # Content
        for b in k.get_buchungen(args.from_date, args.until_date):
            writer.writerow(
                [
                    str(b.datum),
                    str(b.konto),
                    locale.currency(b.betrag, symbol=False),
                    str(b.rechnung),
                    str(b.kommentar),
                ]
                + ([book_ust_column(b)] if ust_book else [])
            )
    elif args.what == "invoices":
        writer = csv.writer(args.outfile)
        # Header
        writer.writerow(
            [
                "RECH.NR.",
                "DATUM",
                "ARTIKEL",
                "ANZAHL",
                "EINHEIT",
                "EINZELPREIS",
                "SUMME",
                "PRODUKT NR.",
                "ZAHLUNGSART",
            ]
            + ([ust_title, "UST POSITION", "UST TEXT"] if ust_invoices else [])
        )
        # Content
        for r in k.get_rechnungen(args.from_date, args.until_date):
            for p in r.positionen:
                writer.writerow(
                    [
                        str(r.id),
                        str(r.datum),
                        p["artikel"],
                        str(p["anzahl"]),
                        p["einheit"],
                        locale.currency(p["einzelpreis"], symbol=False),
                        locale.currency(r.summe_position(p), symbol=False),
                        p["produkt_ref"],
                        r.zahlungsart,
                    ]
                    # the tax of the invoice is in the line "Summe" below; the stored
                    # tax of the position is only for information, with more places
                    + (
                        [
                            "",
                            ""
                            if p["ust_betrag"] is None
                            else f"{p['ust_betrag']:.{UST_POSITION_PLACES}f}".replace(
                                ".", ","
                            ),
                            p["ust_text"] or "",
                        ]
                        if ust_invoices
                        else []
                    )
                )
            if ust_invoices:
                # extra line with the total and the tax of the whole invoice, one per
                # tax rate and text
                for value, text in r.ust_csv(currency, export_no_tax_text):
                    writer.writerow(
                        [
                            str(r.id),
                            str(r.datum),
                            "Summe",
                            "",
                            "",
                            "",
                            currency(r.summe),
                            "",
                            r.zahlungsart,
                            value,
                            "",
                            text,
                        ]
                    )
            writer.writerow([])


def main():
    """
    kassenbuch.py on the command line: parse the arguments and run the desired action

    Exits with an error message and exit code 1 if config.ini or the data is invalid.
    """
    args = parse_args()

    # go to script dir (configs are relative path names)
    os.chdir(os.path.dirname(os.path.realpath(__file__)))

    cfg = scriptHelper.getConfig()
    k = Kasse(cfg.get("general", "db_file"))

    # r = Rechnung()
    # r.add_position("Plexiglas 5mm gruen", Decimal("0.015"), anzahl=100, einheit='qcm', produkt_ref='1000')
    # r.add_position("Papier A4", Decimal("0.1"), anzahl=1, einheit='Seiten', produkt_ref='1001'))
    # r.add_position("Laserzeit (Plastik)", Decimal("0.1"), anzahl=30.2, einheit='min', produkt_ref='1002'))
    # r.store(k.cur)
    # b1 = Buchung("Barkasse", Decimal(4.57), rechnung=r.id)
    # b2 = Buchung("Besucher", Decimal(-2.57), rechnung=r.id, datum=b1.datum)
    # b3 = Buchung("Gutschein_10", Decimal(-2.00), rechnung=r.id, datum=b1.datum)
    # k.buchen([b1,b2,b3])

    # set current date to guard against race conditions
    startup_time = datetime.now()
    # TODO does not help if until argument is given that is greater than the current date
    # (and doesn't work at timezone jumps etc.)

    if args.ensure_dummy_db:
        db_file = cfg.get("general", "db_file")
        if db_file != "development.sqlite3":
            print(
                f"Error: Refusing to run on production database. The argument '--ensure-dummy-db' was used, but the database is not 'development.sqlite3' but '{db_file}'."
            )
            sys.exit(1)

    if "comment" in args:
        args.comment = " ".join(args.comment)

    def ust_anzeige() -> UstAnzeige:
        """
        read the tax rules and where to show the tax from config.ini, exit with an error
        message if they are invalid

        :return: in which outputs the tax is shown; the rules are set with
            :meth:`Steuerregeln.setzen`
        """
        try:
            Steuerregeln.setzen(Steuerregeln.from_config(cfg))
            return UstAnzeige.from_config(cfg)
        except ValueError as e:
            print(f"[!] {e}", file=sys.stderr)
            sys.exit(1)

    if args.action in ("show", "export"):
        try:
            show_or_export(args, k, ust_anzeige(), startup_time)
        except KassenbuchDataError as e:
            print(f"[!] error in the data: {e}", file=sys.stderr)
            sys.exit(1)
    elif args.action == "summary":
        print(k.summary_to_string(date=args.until_date, snapshot_time=startup_time))
    elif args.action == "transfer":

        b1 = Buchung(args.source, -args.amount, kommentar=args.comment)
        b2 = Buchung(
            args.destination, args.amount, kommentar=args.comment, datum=b1.datum
        )
        k.buchen([b1, b2])
        print("[i] done")

    elif args.action == "receipt":
        anzeige = ust_anzeige()
        try:
            print(
                args.receipt.receipt(
                    header=cfg.get("receipt", "header"),
                    footer=cfg.get("receipt", "footer"),
                    export=args.export,
                    show_ust=anzeige.receipt,
                )
            )
            if args.print_receipt:
                text = args.receipt.beleg_text(cfg)
                args.receipt.print_receipt(cfg, text)
                # record of the reprint
                k.beleg_speichern(args.receipt.id, text, gedruckt=True)
                k.con.commit()
        except KassenbuchDataError as e:
            print(f"[!] error in the data: {e}", file=sys.stderr)
            sys.exit(1)

    elif args.action == "client":

        if "client" in args:
            kunde = args.client
        elif args.client_action == "create":
            kunde = Kunde("")  # will be filled in later

        if args.client_action == "create" or args.client_action == "edit":
            edit = args.client_action == "edit"  # to shorten expressions
            ust_anzeige()  # read the tax rules, exit if they are invalid

            def fetch_input(
                explanation, default_input=None, allowed_regexp=None, extra_checks=None
            ):
                """
                Fetches an input from stdin or uses the default
                if no input was given and checks it
                :param explanation: the explanation text of this input
                :param default_input: the default value for this input or None
                :param allowed_regexp: a regexp to check if input is allowed
                :param extra_checks: a function or lambda expression that
                        requires an input as str and returns a bool
                :type default_input: basestr | None
                :type explanation: basestr
                :type allowed_regexp: basestr | None
                :type extra_checks: function | None
                """
                default_str = (
                    " [{0}]".format(str(default_input))
                    if default_input is not None
                    else ""
                )
                allowed_regexp = allowed_regexp if allowed_regexp is not None else r".*"
                extra_checks = extra_checks if extra_checks else lambda x: True

                while True:
                    question = "{e}{d}: ".format(e=explanation, d=default_str)
                    input_str = input(question)

                    if input_str == "" and default_input is not None:
                        input_str = str(default_input)

                    if not re.match(allowed_regexp, input_str):
                        print("[!] Eingabe ungültig!", file=sys.stderr)
                        continue  # retry
                    elif extra_checks(input_str):
                        return input_str  # success
                    else:
                        continue  # retry

            # Name
            def check_name_unique(name):
                """
                Check function for fetch_input
                checks if the given client name is unique (or unchanged)
                :param name: the name to check if it is unique
                :type name: basestr
                :rtype : bool
                """
                if edit and kunde and name == kunde.name:
                    return True  # kunde keeps old name -> that's allowed
                if (
                    k.cur.execute(
                        "SELECT id FROM kunde WHERE name=?", (name,)
                    ).fetchone()
                    is not None
                ):
                    print("[!] Name ist bereits in Verwendung.", file=sys.stderr)
                    return False
                return True

            default = kunde.name if edit else None
            kunde.name = fetch_input(
                explanation="Name (ohne Leer- und Sonderzeichen!)",
                default_input=default,
                allowed_regexp=r"^[a-zA-Z0-9\/_-]{1,}$",
                extra_checks=check_name_unique,
            )

            # PIN
            print(
                "[i] zufaellige PIN-Vorschlaege: {0:04} {1:04} {2:04}".format(
                    random.randint(1, 9999),
                    random.randint(1, 9999),
                    random.randint(1, 9999),
                )
            )

            old_pin = kunde.pin_ohne_vorzeichen if edit else None

            def check_pin_not_lost(pin):
                """
                Check function for fetch_input; refuses 0000 if it would discard an existing PIN

                :param pin: the input, 4 digits
                :rtype: bool
                """
                if pin == "0000" and edit and old_pin != "0000":
                    print(
                        "[!] 0000 ist keine gültige PIN. Konto deaktivieren: "
                        + f"kassenbuch.py client disable {kunde.id}",
                        file=sys.stderr,
                    )
                    return False
                return True

            # a deactivated account stays deactivated, except if it had no PIN until now
            keep_disabled = edit and kunde.deaktiviert and old_pin != "0000"
            if edit and old_pin is None:
                print(f"[!] Die gespeicherte PIN {kunde.pin!r} ist ungültig.")
            if keep_disabled:
                print(
                    "[i] Konto ist deaktiviert und bleibt es. Aktivieren: "
                    + f"kassenbuch.py client enable {kunde.id}"
                )
            kunde.pin = fetch_input(
                explanation=(
                    "PIN (4 Ziffern)"
                    if edit and old_pin != "0000"
                    else "PIN (4 Ziffern, 0000: deaktiviert)"
                ),
                default_input=old_pin,
                allowed_regexp=r"^[0-9]{4}$",
                extra_checks=check_pin_not_lost,
            )
            if keep_disabled:
                kunde.deaktivieren()

            # Schuldengrenze
            def check_number_decimal(n):
                """
                Check function for fetch_input; checks if n is a Decimal
                :param n: the number to check
                :type n: str
                :rtype : bool
                """
                try:
                    Decimal(n)
                    return True
                except InvalidOperation:
                    print(
                        "[!] Formatierung ungültig.\n \
                                Korrekt wäre z.B. '100.23' oder '-1'.",
                        file=sys.stderr,
                    )
                    return False

            def check_number_greater_zero_or_minus_one(n):
                """
                Check function for fetch_input; checks if n >= 0 or == -1
                :param n: the number to check
                :type n: str
                :rtype : bool
                """
                if Decimal(n) >= Decimal("0") or Decimal(n) == Decimal("-1"):
                    return True
                else:
                    print(
                        "[!] Schuldengrenze muss >= 0 oder = -1 sein", file=sys.stderr
                    )
                    return False

            default = kunde.schuldengrenze if edit else None
            kunde.schuldengrenze = Decimal(
                fetch_input(
                    explanation="Schuldengrenze (>=0: beschraenkt oder -1: unbeschraenkt)",
                    default_input=default,
                    allowed_regexp=r"^[0-9-+,.]+$",
                    extra_checks=lambda n: check_number_decimal(n)
                    and check_number_greater_zero_or_minus_one(n),
                )
            )

            # Email
            default = kunde.email if edit else None
            kunde.email = fetch_input(
                explanation="Email",
                default_input=default,
                allowed_regexp=r"^[A-Za-z0-9\.\+_-]+@[A-Za-z0-9\._-]+\.[a-zA-Z]*$",
            )

            # Telefon
            default = kunde.telefon if edit else None
            kunde.telefon = fetch_input(
                explanation="Telefonnummer (optional; Ziffern, Leer, Raute, ... )",
                default_input=default,
                allowed_regexp=r"^[0-9 \+\-#\*\(\)/]*$",
            )

            # Adresse
            default = kunde.adresse if edit else None
            kunde.adresse = fetch_input(
                explanation="Adresse (optional; nur eine Zeile)", default_input=default
            )

            # Kommentar
            default = kunde.kommentar if edit else None
            kunde.kommentar = fetch_input(
                explanation="Kommentar (optional; nur eine Zeile)",
                default_input=default,
            )

            # tax tag, only if there are any in config.ini
            regeln = Steuerregeln.aktuell()

            def check_steuer_tag(tag):
                """
                Check function for fetch_input; checks if the tax tag is known

                :param tag: the input; "-" means no tag
                :rtype: bool
                """
                try:
                    regeln.tag_pruefen(None if tag == "-" else tag)
                    return True
                except UstError as e:
                    print(f"[!] {e}", file=sys.stderr)
                    return False

            if regeln.tags or kunde.steuer_tag:
                tag = fetch_input(
                    explanation="Steuer-Tag ({}; - = keiner)".format(
                        ", ".join(regeln.tags)
                    ),
                    default_input=kunde.steuer_tag or "-",
                    extra_checks=check_steuer_tag,
                )
                kunde.steuer_tag = regeln.tag_pruefen(None if tag == "-" else tag)

            try:
                kunde.store(k.cur)
            except sqlite3.IntegrityError:
                print("[!] Name ist bereits in Verwendung.", file=sys.stderr)
                sys.exit(2)

            k.con.commit()
            print("[i] Gespeichert. Kundennummer lautet: {0}".format(kunde.id))

        elif args.client_action == "show":

            try:
                print(kunde.to_string(short=not args.transactions, cur=k.cur))
            except KassenbuchDataError as e:
                print(f"[!] error in the data: {e}", file=sys.stderr)
                sys.exit(1)

            print("Kontostand: " + moneyfmt(kunde.summe) + " EUR")

        elif args.client_action == "charge":

            kunde.add_buchung(-args.amount, kommentar=args.comment)
            kunde.store(k.cur)

            k.con.commit()

        elif args.client_action == "payup":

            kunde.add_buchung(args.amount, kommentar=args.comment)
            kunde.store(k.cur)

            k.con.commit()

        elif args.client_action == "disable":

            kunde.deaktivieren()
            kunde.store(k.cur)

            k.con.commit()

            print(
                "[i] Kundenkonto "
                + format(kunde.id)
                + " deaktiviert. Kontostand: "
                + moneyfmt(kunde.summe)
                + " EUR"
            )

        elif args.client_action == "enable":

            try:
                kunde.aktivieren()
            except ValueError:
                if kunde.pin_ohne_vorzeichen is None:
                    message = (
                        f"[!] Die gespeicherte PIN {kunde.pin!r} ist ungültig. Neue PIN "
                        + f"vergeben mit kassenbuch.py client edit {kunde.id}, danach "
                        + "das Konto aktivieren."
                    )
                else:
                    message = (
                        "[!] Das Konto hat keine PIN (0000). Neue PIN vergeben, dann ist "
                        + f"es wieder aktiv: kassenbuch.py client edit {kunde.id}"
                    )
                print(message, file=sys.stderr)
                sys.exit(1)
            kunde.store(k.cur)

            k.con.commit()

            print(
                f"[i] Kundenkonto {kunde.id} aktiv. Kontostand: "
                + f"{moneyfmt(kunde.summe)} EUR"
            )

        elif args.client_action == "list":

            print(
                """
KdNr|                     Name|  Kontostand|  Grenze| Letzte Zahlung | Letzte Buchung | Status      |
----+-------------------------+------------+--------+----------------+----------------+-------------+"""
            )

            for k in k.kunden:
                last_payment = sorted(
                    [b.datum for b in k.buchungen if b.betrag > 0], reverse=True
                )[:1]
                last_charge = sorted(
                    [b.datum for b in k.buchungen if b.betrag < 0], reverse=True
                )[:1]

                # Using a skip flag, to allow overlapping filtering, where any filter will allow
                # an entry to pass
                skip = True
                if args.inactive is not None and last_charge:
                    # skip sufficiently active clients
                    if (datetime.now() - last_charge[0]).days >= args.inactive:
                        skip = False
                if args.maxbalance is not None and k.summe < args.maxbalance:
                    # skip clients with sufficient balance
                    skip = False
                if args.maxbalance is None and args.inactive is None:
                    # Let everything pass if not filters were given
                    skip = False
                if args.remove_zeros and abs(k.summe) < 0.005:
                    skip = True
                if args.active_only and k.deaktiviert:
                    skip = True
                if skip:
                    continue

                if not last_payment:
                    last_payment = "n/a"
                else:
                    last_payment = last_payment[0].strftime("%Y-%m-%d")
                if not last_charge:
                    last_charge = "n/a"
                else:
                    last_charge = last_charge[0].strftime("%Y-%m-%d")

                print(
                    "{0:>4}|{1:>25}|{2:>8} EUR|{3:>8}| {4:>14} | {5:>14} | {6:<11} |".format(
                        k.id,
                        k.name,
                        moneyfmt(k.summe),
                        moneyfmt(k.schuldengrenze),
                        last_payment,
                        last_charge,
                        "deaktiviert" if k.deaktiviert else "aktiv",
                    )
                )
    elif args.action is None:
        # no args given, show help
        parse_args("-h")
        sys.exit(0)
    else:
        print(
            "[!] This should not have happend. Option not implemented.", file=sys.stderr
        )
        print(args, file=sys.stderr)


if __name__ == "__main__":
    main()
