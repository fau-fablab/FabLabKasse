#!/usr/bin/env python3
"""
Purchases in the real GUI, from the cart to the receipt. This automates Max' manual test:
put articles in the cart (one costs fractions of a cent), pay, then look at the Kassenbuch
and at what the receipt printer got.

- FAUCard: normal, cancelled early, cancelled too late, card removed, balance too low
- cash: exact amount, a few cents too much
- client accounts: 1 (tax tag fablab), FAU-internal (intern), without tag
- the tax rate in config.ini is changed: old invoices stay the same, new ones use it
- wrong unit of the article for overpayment: the program must refuse to start

gui_driver.py operates the GUI. Each purchase starts the GUI anew, all use the same database,
which starts as one of an older version (fixtures/old_database.sql).

Everything runs in a temporary copy of the repository with its own config.ini, database,
product list, dummy printer (tools/dummy-printserver.py) and FAUCard emulator. Qt runs
"offscreen", so no display is needed and a running Kasse GUI is not disturbed.
The FAUCard purchases need the plugin in FabLabKasse/faucardPayment/magpos (private
repository FablabKasse_MagnaCarta), otherwise they are skipped.

usage: check_purchases.py RESULTS_DIR [NAME...]   (NAME: only these purchases)
Prints lines "PASS: name | detail" / "FAIL: ..." / "SKIP: ...", exit code 1 on failure.
"""

import csv
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from configparser import RawConfigParser
from decimal import ROUND_HALF_UP, Decimal
from itertools import zip_longest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
APP = REPO / "FabLabKasse"
EMULATOR = APP / "faucardPayment" / "magpos" / "emulator"
sys.path.insert(0, str(HERE / "fixtures"))
sys.path.insert(0, str(REPO))
import products  # noqa: E402

CENT = Decimal("0.01")
CARD_BALANCE = 7890  # of the emulator, in cents

# 0.12 ml * 0.01 € + 3 * 0.35 € + 2 m * 2.50 € = 6.0512 €, rounded to 6.05 €
CART = [
    ["0601", "0,12", "plu"],
    [["Material", "Sperrholz 3 mm"], "3", "click"],
    ["1234", "2", "plu"],
]
TOTAL = Decimal("6.05")

NORMAL = ("davon Ust (19%)", Decimal(19))
SCENARIOS = [
    # name, scenario for gui_driver.py, expected result
    ("FAUCard", dict(payment="faucard"), dict(paid_with="FAUKarte")),
    (
        "FAUCard, cancelled early",
        dict(payment="faucard", cancel="early", expect="cart_kept"),
        None,
    ),
    (
        "FAUCard, cancelled too late",
        # after the deduction, the purchase must be completed
        dict(payment="faucard", cancel="late"),
        dict(paid_with="FAUKarte"),
    ),
    (
        "FAUCard, card removed, then cancelled",
        dict(payment="faucard", cancel="card_removed", expect="cart_kept"),
        None,
    ),
    (
        "FAUCard, balance too low",
        dict(
            payment="faucard",
            cart=[["1235", "4", "plu"]],
            total="100,00 €",
            expect="cart_kept",
        ),
        None,
    ),
    ("cash, exact", dict(payment="cash", paid="6,05"), dict(paid_with="Handkasse")),
    (
        "cash, 30 cents too much",
        dict(payment="cash", paid="6,35"),
        dict(paid_with="Handkasse", total=Decimal("6.35"), donation=Decimal("0.30")),
    ),
    (
        "client 1 (fablab)",
        dict(payment="client", client="1", pin="1111"),
        dict(client=1, tax=("Fablab-interner Verbrauch", Decimal(0)), tag="fablab"),
    ),
    (
        "client FAU-internal",
        dict(payment="client", client="2", pin="2222"),
        dict(client=2, tax=("Nicht steuerbarer Innenumsatz", Decimal(0)), tag="intern"),
    ),
    (
        "client without tag",
        dict(payment="client", client="3", pin="3333"),
        dict(client=3),
    ),
]

failed = False


def report(ok: bool, name: str, detail: str = "") -> bool:
    """
    print the result of a check and remember failures for the exit code

    :param ok: whether the check passed
    :param name: name of the check
    :param detail: reason or further information, is printed in one line
    :return: ok
    """
    global failed
    failed |= not ok
    detail = " ".join(str(detail).split())
    print(
        f"{'PASS' if ok else 'FAIL'}: purchase: {name}"
        + (f" | {detail}" if detail else ""),
        flush=True,
    )
    return ok


def euro(amount: Decimal) -> str:
    """
    amount as shown by the program, e.g. "6,05"
    """
    return f"{amount:.2f}".replace(".", ",")


class Kasse:
    """
    temporary Kasse: configuration, database, printer, card reader

    Attributes: dir (directory with the copied program and config.ini), db (database), maglog
    (database of the card reader log), printed (what the printer got), shots (screenshots).
    """

    def __init__(self, workdir: Path):
        """
        copy the program, create its data and start the dummy printer

        :param workdir: empty directory; the caller deletes it and stops self.printer at the end
        """
        # a copy, because kassenbuch.py always uses the config.ini next to it
        shutil.copytree(
            REPO,
            workdir / "FabLabKasse",
            ignore=shutil.ignore_patterns(
                ".git",
                ".vagrant",
                "test-results",
                "out",
                "*.sqlite3",
                "*.log*",
                "config.ini",
                "__pycache__",
            ),
        )
        workdir = self.dir = workdir / "FabLabKasse" / "FabLabKasse"
        self.shots = workdir / "screenshots"
        self.shots.mkdir()
        self.db = workdir / "test.sqlite3"
        self.maglog = workdir / "magposlog.sqlite3"
        self.printed = workdir / "printer.log"
        self.env = dict(
            os.environ,
            LANG="de_DE.UTF-8",
            PYTHONIOENCODING="UTF-8",
            PYTHONPATH=str(workdir.parent),
            QT_QPA_PLATFORM="offscreen",
        )
        self.env.pop("LC_ALL", None)
        products.write(workdir)
        con = sqlite3.connect(self.db)
        con.executescript((HERE / "fixtures" / "old_database.sql").read_text("utf-8"))
        con.close()
        with socket.socket() as s:
            s.bind(("localhost", 0))
            self.port = s.getsockname()[1]
        self.write_config("19")
        subprocess.run(
            [sys.executable, "compile_all.py"],
            cwd=workdir / "UI",
            env=self.env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.printer = subprocess.Popen(
            [
                sys.executable,
                "-u",
                APP / "tools" / "dummy-printserver.py",
                str(self.port),
            ],
            stdout=open(self.printed, "w"),
            stderr=subprocess.STDOUT,
        )

    def write_config(self, percent: str) -> None:
        """
        write config.ini: the example with the data of this test

        :param percent: tax rate without tag, e.g. "19"
        """
        cfg = RawConfigParser()
        cfg.read(APP / "config.ini.example", encoding="utf-8")
        cfg["general"].update(db_file=str(self.db), receipt="yes")
        cfg["backend"].update(
            backend="legacy_offline_kassenbuch",
            categories_json=(self.dir / "categories.json").as_uri(),
            products_json=(self.dir / "products.json").as_uri(),
        )
        cfg["idle_reset"]["enabled"] = "false"  # needs an X server
        cfg["receipt"].update(
            host="localhost", port=str(self.port), logo=str(APP / "logo_demo.png")
        )
        cfg["magna_carta"].update(
            device_port=str(self.dir / "emulator" / "fake-serial-dev"),
            log_file=str(self.maglog),
        )
        cfg["umsatzsteuer"] = {
            "2020-01-01_percent": percent,
            "2020-01-01_text": f"davon Ust ({percent}%)",
            "2020-01-01_intern_percent": "0",
            "2020-01-01_intern_text": "Nicht steuerbarer Innenumsatz",
            "2020-01-01_fablab_percent": "0",
            "2020-01-01_fablab_text": "Fablab-interner Verbrauch",
            "receipt": "on",
            # as in FabLabKasse-interna; without it, these invoices show "davon Ust (19%): -----",
            # where the rate in the label follows the current config.ini
            "text_no_tax_before_first_date": "Keine USt, weil vor Stichtag",
        }
        with open(self.dir / "config.ini", "w", encoding="utf-8") as f:
            cfg.write(f)

    def query(self, sql: str, *args) -> list:
        """run an SQL query on the database, returns all rows"""
        con = sqlite3.connect(self.db)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def content(self) -> dict:
        """everything stored about sales: {table: rows}"""
        tables = ["rechnung", "position", "buchung", "kundenbuchung", "beleg"]
        return {t: self.query(f"SELECT * FROM {t} ORDER BY id") for t in tables}

    def kassenbuch(self, *args) -> str:
        """
        run kassenbuch.py like on the command line

        :param args: command line arguments
        :return: its output
        :raise RuntimeError: if it fails
        """
        proc = subprocess.run(
            [sys.executable, "kassenbuch.py", *args],
            cwd=self.dir,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"kassenbuch.py {' '.join(args)}: " + proc.stderr.decode("utf-8")
            )
        return proc.stdout.decode("utf-8")

    def invoices_shown(self) -> dict:
        """{invoice number: its text in "kassenbuch.py show"}"""
        text = self.kassenbuch("show").split("Rechnungen:")[1].split("Konten:")[0]
        blocks = re.split(r"(?m)^Rechnungsnr\.: ", text)[1:]
        return {int(b.split()[0]): b.strip() for b in blocks}

    def start_emulator(self, card_removed: bool) -> subprocess.Popen:
        """
        start the emulator of the FAUCard reader and wait until it is ready

        :param card_removed: every deduction fails, as if the card was removed too early
        :return: the process, to be stopped with stop_group()
        """
        directory = self.dir / "emulator"
        shutil.rmtree(directory, ignore_errors=True)
        shutil.copytree(EMULATOR, directory)
        if card_removed:
            source = (directory / "emulator.py").read_text()
            source, n = re.subn(
                r"(?m)^SIMULATE_UNSUCCESSFUL_BOOKING = .*$",
                "SIMULATE_UNSUCCESSFUL_BOOKING = True",
                source,
            )
            assert n == 1, "emulator setting not found"
            (directory / "emulator.py").write_text(source)
        proc = subprocess.Popen(
            ["bash", directory / "run_emulator.sh"],
            stdout=open(self.dir / "emulator.log", "w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        for _ in range(100):
            if (directory / "fake-serial-dev").exists():
                return proc
            time.sleep(0.1)
        stop_group(proc)
        raise RuntimeError("emulator did not create its serial device")

    def gui(self, scenario: dict) -> subprocess.CompletedProcess:
        """
        one purchase in the GUI

        :param scenario: see gui_driver.py; missing values: cart = CART, its total, and that the
            purchase is completed
        :return: the finished process of gui_driver.py; its output lists the steps
        :raise subprocess.TimeoutExpired: if it takes much too long
        """
        scenario = dict(
            dict(cart=CART, total=f"{euro(TOTAL)} €", expect="done"),
            emulator_log=str(self.dir / "emulator.log"),
            **scenario,
        )
        (self.dir / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
        emulator = None
        if scenario["payment"] == "faucard":
            emulator = self.start_emulator(scenario.get("cancel") == "card_removed")
        try:
            return subprocess.run(
                [sys.executable, "../ci/gui_driver.py", "scenario.json"],
                cwd=self.dir,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=open(self.dir / "gui-stderr.log", "w"),
                timeout=400,
            )
        finally:
            if emulator is not None:
                stop_group(emulator)


def stop_group(proc: subprocess.Popen) -> None:
    """
    stop a process and all processes it started

    :param proc: started with start_new_session=True
    """
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    proc.wait()


def card_log(kasse: Kasse) -> tuple:
    """
    the last FAUCard payment in the log of the card reader

    :return: (status, old balance, new balance), balances in cents
    """
    con = sqlite3.connect(kasse.maglog)
    try:
        return con.execute(
            "SELECT status, oldbalance, newbalance FROM MagPosLog ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()


def check_sale(kasse: Kasse, before: dict, scenario: dict, expected: dict) -> list:
    """
    compare the database, kassenbuch.py and the printer with the expectation

    :param before: Kasse.content() before the purchase
    :param scenario: see gui_driver.py
    :param expected: "paid_with" (account) or "client" (number); optional: "total" and
        "donation" (Decimal), "tax" (text, percent), "tag" (tax tag). Default: TOTAL, NORMAL.
    :return: list of differences, [] if everything is as expected
    """
    errors = []

    def expect(what, actual, wanted):
        """add an error if the actual value is not the wanted one"""
        if actual != wanted:
            errors.append(f"{what}: {actual!r} instead of {wanted!r}")

    total = expected.get("total", TOTAL)
    text, percent = expected.get("tax", NORMAL)
    tax = (total * percent / (100 + percent)).quantize(CENT, ROUND_HALF_UP)
    after = kasse.content()
    new = {t: rows[len(before[t]) :] for t, rows in after.items()}
    for table, rows in before.items():
        expect(f"old rows of {table}", after[table][: len(rows)], rows)
    expect("number of new invoices", len(new["rechnung"]), 1)
    if errors:
        return errors
    number = new["rechnung"][0][0]

    # positions, with the stored tax
    positions = kasse.query(
        "SELECT produkt_ref, anzahl, einzelpreis, ust_prozent, ust_betrag, ust_text, ust_tag "
        "FROM position WHERE rechnung = ? ORDER BY id",
        number,
    )
    lines = [(p[0], Decimal(p[1])) for p in positions]
    wanted = [("0601", Decimal("0.12")), ("0077", Decimal(3)), ("1234", Decimal(2))]
    if "donation" in expected:
        wanted.append(("9999", expected["donation"]))
    wanted.append(("9996", Decimal("-0.0012")))  # rounding to cents
    expect("positions", lines, wanted)
    expect("sum", sum(Decimal(p[1]) * Decimal(p[2]) for p in positions), total)
    expect("stored rates", {Decimal(p[3]) for p in positions}, {percent})
    expect("stored texts", {p[5] for p in positions}, {text})
    expect("stored tags", {p[6] for p in positions}, {expected.get("tag")})
    stored = sum(Decimal(p[4]) for p in positions)
    if abs(stored - tax) > CENT:
        errors.append(f"stored tax {stored} is not about {tax}")

    # payment
    bookings = [(r[2], r[3], Decimal(r[4])) for r in new["buchung"]]
    client_bookings = [(r[2], r[3], Decimal(r[4])) for r in new["kundenbuchung"]]
    if "client" in expected:
        expect("bookings", bookings, [])
        expect(
            "client bookings", client_bookings, [(expected["client"], number, -total)]
        )
        paid = f"Zahlungsart: gebucht auf Kunde {expected['client']}"
    else:
        account = expected["paid_with"]
        expect(
            "bookings",
            sorted(bookings),
            sorted([(account, number, total), ("Besucher", number, -total)]),
        )
        expect("client bookings", client_bookings, [])
        paid = f"Zahlungsart: bezahlt mit {account}"
    if scenario["payment"] == "faucard":
        cents = int(total * 100)
        status, old, balance = card_log(kasse)
        expect("card balance", (old, balance), (CARD_BALANCE, CARD_BALANCE - cents))

    # kassenbuch.py show and export
    tax_line = f"{text}: {euro(tax)} EUR" if percent else text
    shown = kasse.invoices_shown()[number].splitlines()
    for line in [paid, f"Summe: {euro(total)} EUR", tax_line]:
        if line not in [x.strip() for x in shown]:
            errors.append(f"'{line}' missing in show: {shown}")
    csv_file = kasse.dir / "invoices.csv"
    csv_file.unlink(missing_ok=True)
    kasse.kassenbuch("export", "invoices", str(csv_file))
    with open(csv_file, encoding="utf-8", newline="") as f:
        content = f.read()
    rows = list(csv.reader(content.splitlines()))
    wanted_cells = {"Summe", euro(total), euro(tax) if percent else text}
    if not any(str(number) in row and wanted_cells <= set(row) for row in rows):
        errors.append(f"no row with {wanted_cells} for invoice {number} in the CSV")

    # receipt: printed for cash and FAUCard, only stored for client accounts
    expect("receipts", len(new["beleg"]), 1)
    printed = "client" not in expected
    if new["beleg"]:
        _, invoice, _, was_printed, receipt = new["beleg"][0]
        expect("invoice of the receipt", invoice, number)
        expect("receipt marked as printed", bool(was_printed), printed)
        for part in [text] + ([euro(tax)] if percent else []):
            if part not in receipt:
                errors.append(f"'{part}' missing in the stored receipt")
    paper = kasse.printed.read_text(errors="replace")[kasse.paper_before :]
    if printed:
        for part in [text, euro(total), "Klettband"]:
            if part not in paper:
                errors.append(f"'{part}' missing on the printed receipt")
    else:
        expect("printer output", paper, "")
    return errors


def purchase(kasse: Kasse, name: str, scenario: dict, expected, results: Path) -> bool:
    """
    do one purchase in the GUI, check everything and report the result

    The steps are written to the results. After a failure, also the screenshots, logs and
    databases.

    :param name: name of the check
    :param scenario: see gui_driver.py
    :param expected: see check_sale(); None: nothing may be stored or deducted
    :param results: directory for the results
    :return: whether everything was as expected
    """
    before = kasse.content()
    kasse.paper_before = len(kasse.printed.read_text(errors="replace"))
    for f in kasse.shots.iterdir():
        f.unlink()
    start = time.monotonic()
    try:
        gui = kasse.gui(scenario)
        output = gui.stdout.decode("utf-8", errors="replace")
        errors = []
        if gui.returncode != 0:
            stderr = (kasse.dir / "gui-stderr.log").read_text(errors="replace")
            reason = output[output.find("FAILED") :] if "FAILED" in output else stderr
            errors.append("GUI: " + reason[-1500:])
        elif expected is None:
            if kasse.content() != before:
                errors.append("something was stored although nothing was paid")
            _, old, new = card_log(kasse)
            if new is not None and new != old:
                errors.append(f"card balance changed from {old} to {new}")
        else:
            time.sleep(0.2)  # the dummy printer writes its last output
            errors = check_sale(kasse, before, scenario, expected)
    except subprocess.TimeoutExpired as e:
        output = (e.stdout or b"").decode("utf-8", errors="replace")
        errors = [f"timeout: {e}"]
    duration = f"{time.monotonic() - start:.0f}s"

    slug = re.sub(r"\W+", "-", name.lower()).strip("-")
    (results / f"purchase-{slug}.log").write_text(
        output + "\n" + "\n".join(errors) + "\n", encoding="utf-8"
    )
    if errors:
        # everything needed to find the reason
        target = results / f"failed-{slug}"
        target.mkdir(exist_ok=True)
        for f in [*kasse.dir.iterdir(), *kasse.shots.iterdir()]:
            if (
                f.suffix in (".png", ".log", ".sqlite3", ".csv")
                and f.stem != "logo_demo"
            ):
                shutil.copy(f, target)
    elif name == "cash, exact":
        for f in kasse.shots.glob("cart-*-Kassenterminal.png"):
            shutil.copy(f, results / "gui-cart.png")
    return report(not errors, name, "; ".join(errors)[:900] or duration)


def changes(old: dict, new: dict) -> str:
    """
    differences between the old invoices and their text now

    :param old: {number: text}, see Kasse.invoices_shown()
    :param new: the same, later; invoices that are only in new are ignored
    :return: description, "" if there are none
    """
    return "; ".join(
        f"invoice {n}: '{a}' -> '{b}'"
        for n in old
        for a, b in zip_longest(old[n].splitlines(), new.get(n, "").splitlines())
        if a != b
    )


def check_rate_change(kasse: Kasse, results: Path) -> None:
    """
    new rate in config.ini: only affects new invoices

    :param results: directory for the results
    """
    stored, shown = kasse.content(), kasse.invoices_shown()
    kasse.write_config("16")
    diff = changes(shown, kasse.invoices_shown())
    report(
        kasse.content() == stored and not diff,
        "tax rate changed from 19 to 16 %: old invoices unchanged",
        diff or f"{len(shown)} invoices",
    )
    purchase(
        kasse,
        "cash, after the change of the tax rate",
        dict(payment="cash", paid="6,05"),
        dict(paid_with="Handkasse", tax=("davon Ust (16%)", Decimal(16))),
        results,
    )
    diff = changes(shown, kasse.invoices_shown())
    report(
        not diff,
        "old invoices still unchanged after a purchase with the new rate",
        diff,
    )


def check_wrong_unit(kasse: Kasse) -> None:
    """
    article 9999 (overpayment) only in whole units, as it once was in the ERP: must be
    refused at startup, not crash after the customer has paid
    """
    products.write(kasse.dir, overpayment_step=1.0)
    before = kasse.content()
    try:
        gui = kasse.gui(dict(payment="cash", paid="6,35"))
        output = gui.stdout.decode("utf-8", errors="replace")
        refused = "must cost 1 € per unit" in output and "GUI is ready" not in output
        report(
            refused and kasse.content() == before,
            "article 9999 only sold in whole units: refused at startup",
            "" if refused else output[-500:],
        )
    finally:
        products.write(kasse.dir)


def main() -> int:
    """
    convert the old database, then run all checks (or only those given as arguments)

    :return: exit code, 1 if a check failed
    """
    results = Path(sys.argv[1]).resolve()
    results.mkdir(parents=True, exist_ok=True)
    only = sys.argv[2:]
    workdir = Path(tempfile.mkdtemp(prefix="purchases-"))
    kasse = Kasse(workdir)
    try:
        # the first start of a new version adds the new columns to the old database
        old = {t: kasse.query(f"SELECT * FROM {t}") for t in ("rechnung", "buchung")}
        from FabLabKasse.kassenbuch import Kasse as Kassenbuch

        Kassenbuch(str(kasse.db)).con.close()
        con = sqlite3.connect(kasse.db)
        con.execute("UPDATE kunde SET steuer_tag = 'fablab' WHERE id = 1")
        con.execute("UPDATE kunde SET steuer_tag = 'intern' WHERE id = 2")
        con.commit()
        con.close()
        shown = kasse.invoices_shown()
        report(
            all(kasse.query(f"SELECT * FROM {t}") == rows for t, rows in old.items())
            and sorted(shown) == [1, 2]
            and "Summe: 3,28 EUR" in shown[1]
            and "gebucht auf Kunde 3" in shown[2],
            "database of an older version is converted, old invoices are shown",
        )
        plugin = (EMULATOR / "run_emulator.sh").exists()
        for name, scenario, expected in SCENARIOS:
            if only and name not in only:
                continue
            if scenario["payment"] == "faucard" and not plugin:
                print(f"SKIP: purchase: {name} | FAUCard plugin not installed")
                continue
            purchase(kasse, name, scenario, expected, results)
        if not only or "rate" in only:
            check_rate_change(kasse, results)
            check_wrong_unit(kasse)
        check = kasse.query("PRAGMA integrity_check")
        report(check == [("ok",)], "database is intact at the end", check)
    finally:
        kasse.printer.terminate()
        kasse.printer.wait()
        shutil.rmtree(workdir, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
