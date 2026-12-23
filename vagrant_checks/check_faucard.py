#!/usr/bin/env python3
"""
FAUCard payments against the MagnaCarta emulator, run inside the Vagrant VM.

Needs the optional plugin in FabLabKasse/faucardPayment/magpos (private repository
FablabKasse_MagnaCarta), otherwise the check is skipped.

The payment dialog reacts to every state of the card reader by itself (it closes after a
successful payment and after "balance too low"), so a payment needs no clicks. This
script opens the real dialog (Qt offscreen) via PayupFAUCard, like the GUI does, and checks
the result, the paid amount and the MagPosLog entry.

Scenarios:
1. normal payment of 2,50 EUR (card balance 78,90 EUR)
2. payment of 100,00 EUR: balance too low, must fail
3. card removed while the amount is being deducted (emulator setting
   SIMULATE_UNSUCCESSFUL_BOOKING): the payment keeps waiting for the card, as designed; the
   user presses "Abbrechen", the payment must end without a deduction

Everything runs in a temporary directory, with its own config.ini (from
config.ini.example), MagPosLog database and copy of the emulator. The developer's
config.ini, databases and plugin checkout are not touched.

Prints lines "PASS: name | detail" / "FAIL: ..." / "SKIP: ...", exit code 1 if anything failed.
"""

import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from configparser import ConfigParser
from decimal import Decimal
from pathlib import Path

REPO = Path("/home/vagrant/FabLabKasse")
APP = REPO / "FabLabKasse"
EMULATOR_SOURCE = APP / "faucardPayment" / "magpos" / "emulator"
TIMEOUT = 120  # seconds per payment

failed = False


def report(ok: bool, name: str, detail: str = "") -> None:
    global failed
    failed |= not ok
    print(
        f"{'PASS' if ok else 'FAIL'}: FAUCard: {name}"
        + (f" | {detail}" if detail else ""),
        flush=True,
    )


class Emulator:
    """the emulator, started from a copy in the temporary directory"""

    def __init__(self, workdir: Path, settings: dict):
        self.dir = workdir / "emulator"
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.copytree(EMULATOR_SOURCE, self.dir)
        source = (self.dir / "emulator.py").read_text()
        for key, value in settings.items():
            source, n = re.subn(
                rf"^{key} = .*$", f"{key} = {value}", source, flags=re.M
            )
            assert n == 1, f"emulator setting {key} not found"
        (self.dir / "emulator.py").write_text(source)
        self.device = self.dir / "fake-serial-dev"
        self.proc = subprocess.Popen(
            ["bash", str(self.dir / "run_emulator.sh")],
            stdout=open(workdir / f"emulator-{len(settings)}.log", "w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        for _ in range(100):
            if self.device.exists():
                break
            time.sleep(0.1)
        else:
            self.stop()
            raise RuntimeError("emulator did not create its serial device")

    def stop(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        self.proc.wait()


def main() -> int:
    if not (EMULATOR_SOURCE / "run_emulator.sh").exists():
        print(
            "SKIP: FAUCard payments | plugin not installed "
            "(FabLabKasse/faucardPayment/magpos, private repository FablabKasse_MagnaCarta)"
        )
        return 0

    workdir = Path(tempfile.mkdtemp(prefix="faucard-check-"))
    try:
        return run_checks(workdir)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_checks(workdir: Path) -> int:
    # own configuration: the code reads ./config.ini and stores the MagPosLog in the
    # current directory
    cfg = ConfigParser()
    cfg.read(APP / "config.ini.example", encoding="utf-8")
    cfg.set("magna_carta", "device_port", str(workdir / "emulator" / "fake-serial-dev"))
    cfg.set("magna_carta", "log_file", str(workdir / "magposlog.sqlite3"))
    with open(workdir / "config.ini", "w", encoding="utf-8") as f:
        cfg.write(f)
    os.chdir(workdir)
    sys.path.insert(0, str(REPO))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    from qtpy import QtCore, QtWidgets
    from FabLabKasse.faucardPayment import FAUcardPaymentThread
    from FabLabKasse.faucardPayment.faucard import PayupFAUCard, finish_log

    # without the plugin, the code silently falls back to a dummy interface
    module = FAUcardPaymentThread.magpos.__name__
    report("dinterface" not in module, "real MagnaCarta plugin is used", module)
    if "dinterface" in module:
        return 1

    app = QtWidgets.QApplication(sys.argv)
    backend = type("Backend", (), {"format_money": lambda self, x: f"{x:.2f} EUR"})()

    def pay(amount: Decimal, cancel_after: int = 0):
        """
        run one payment. cancel_after: press "Abbrechen" this many seconds after the
        reader started deducting the amount ("Buche ... ab"), as a user would
        """
        payment = PayupFAUCard(None, amount, backend)
        texts = []
        state = {"deducting_since": None, "clicked": False}

        def record(original):
            def wrapper(text):
                texts.append(" ".join(str(text).split()))
                return original(text)

            return wrapper

        def maybe_cancel():
            if state["clicked"]:
                return
            if state["deducting_since"] is None:
                if any(t.startswith("Buche") for t in texts):
                    state["deducting_since"] = time.time()
            elif time.time() - state["deducting_since"] >= cancel_after:
                state["clicked"] = True
                texts.append("CLICK Abbrechen")
                payment.dialog.pushButton_abbrechen.click()

        payment.dialog.label_status.setText = record(
            payment.dialog.label_status.setText
        )
        poll = QtCore.QTimer()
        if cancel_after:
            poll.timeout.connect(maybe_cancel)
            poll.start(500)
        watchdog = QtCore.QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(
            lambda: (texts.append("TIMEOUT"), payment.dialog.reject_final())
        )
        watchdog.start(TIMEOUT * 1000)
        start = time.time()
        ok = payment.executePayment()
        watchdog.stop()
        poll.stop()
        if cancel_after and not state["clicked"]:
            texts.append("NEVER REACHED DEDUCTION")
        paid = payment.getPaidAmount() if ok else None
        return ok, paid, texts, time.time() - start

    def last_log():
        con = sqlite3.connect(workdir / "magposlog.sqlite3")
        row = con.execute(
            "SELECT cardnumber, amount, oldbalance, newbalance, status, info "
            "FROM MagPosLog ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()
        return row

    # 1. normal payment
    emu = Emulator(workdir, {})
    try:
        ok, paid, texts, duration = pay(Decimal("2.50"))
        report(
            ok,
            "payment of 2.50 EUR succeeds",
            f"{duration:.0f}s, dialog: {' / '.join(texts[-3:])}",
        )
        report(paid == Decimal("2.50"), "paid amount is 2.50", str(paid))
        if ok:
            finish_log()
        row = last_log()
        report(
            row is not None and row[2] == 7890 and row[3] == 7640,
            "MagPosLog: balance 78.90 -> 76.40",
            str(row),
        )

        # 2. balance too low (the card now has 76.40)
        ok, paid, texts, duration = pay(Decimal("100.00"))
        report(
            not ok and "TIMEOUT" not in texts,
            "payment of 100.00 EUR is refused",
            f"{duration:.0f}s, dialog: {' / '.join(texts[-2:])}",
        )
        report(
            any("Guthaben" in t for t in texts),
            "dialog says the balance is too low",
        )
    finally:
        emu.stop()

    # 3. card removed while the amount is being deducted, user cancels
    name = "card removed during deduction, user cancels: no deduction"
    emu = Emulator(workdir, {"SIMULATE_UNSUCCESSFUL_BOOKING": "True"})
    try:
        ok, paid, texts, duration = pay(Decimal("1.00"), cancel_after=8)
        row = last_log()
        deducted = row is not None and row[3] is not None and row[3] != row[2]
        clean = not any(t in texts for t in ("TIMEOUT", "NEVER REACHED DEDUCTION"))
        report(
            not ok and clean and not deducted and duration < 90,
            name,
            f"{duration:.0f}s, MagPosLog {row}, dialog: {' / '.join(texts[-3:])}",
        )
    except Exception as e:
        report(False, name, f"crash: {type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        emu.stop()
    del app
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
