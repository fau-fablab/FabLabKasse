#!/usr/bin/env python3
"""
Starts the real FabLabKasse GUI and operates it like a user: clicks on articles, number pad
and dialogs. Used by check_purchases.py, one process per purchase.

usage: gui_driver.py SCENARIO_JSON   (in a directory with config.ini)

The program itself runs unchanged, as with "python3 -m FabLabKasse.gui". Only two things
are different: a timer performs the user's actions, and the reboot after system updates is
switched off (it would depend on the machine the test runs on).

The scenario is a dict:
  cart     list of [code, quantity, how], how = "plu" (type the number) or "click"
           (choose category and article)
  total    expected text of the total, e.g. "6,05 €"
  payment  faucard / cash / client
  paid     amount to type in (cash)
  client, pin
  cancel   faucard: "early" (while waiting for the card), "late" (after the command to deduct
           was sent) or "card_removed" (while the deduction keeps failing)
  emulator_log   log file of the FAUCard emulator
  expect   "done" (cart empty afterwards) or "cart_kept" (payment ended, cart unchanged)

Prints the steps. Exit code 0 if everything could be operated as expected. Otherwise the
reason is printed. Screenshots are stored in the directory screenshots.
"""

import json
import os
import re
import runpy
import sys
import time
import traceback
from pathlib import Path

from qtpy import QtCore, QtTest, QtWidgets

STEP_TIMEOUT = 20  # seconds
PAYMENT_TIMEOUT = 120


class Failed(Exception):
    """the GUI does not behave as expected; the text says what was wrong"""

    pass


class Driver:
    """
    Performs the steps of a scenario in the running GUI.

    The steps are generators: run() and the methods it calls yield a condition, see until(), and
    continue when it is met. tick() checks this regularly from a timer. So the GUI is never
    blocked, and the steps also continue while a dialog is open.
    """

    def __init__(self, scenario):
        """
        start the timer

        :param scenario: dict, see the description at the top of this file
        """
        self.s = scenario
        self.start = time.monotonic()
        self.steps = self.run()
        self.condition = None
        self.timer = QtCore.QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(40)

    # --------------------------------------------------------- engine
    def tick(self):
        """
        Continue self.steps when the condition it waits for is met. This also runs inside the
        event loops of modal dialogs. Clicks are sent from a separate timer (see click()),
        because a click that opens a dialog only returns when the dialog is closed.
        """
        try:
            self.check_crash()
            if self.condition is not None:
                check, deadline, what = self.condition
                if not check():
                    if time.monotonic() > deadline:
                        raise Failed(f"timeout while waiting for: {what}")
                    return
            self.condition = next(self.steps)
        except StopIteration:
            self.end(0)
        except Failed as e:
            self.log(f"FAILED: {e}")
            self.end(1)
        except Exception:
            self.log("FAILED: " + traceback.format_exc())
            self.end(1)

    def end(self, code):
        """
        end the program at once

        :param code: exit code; if it is not 0, a screenshot is stored
        """
        self.timer.stop()
        if code:
            self.screenshot("failed")
        sys.stdout.flush()
        # the payment thread may still be running, or a dialog may be open
        os._exit(code)

    def log(self, text):
        """print a step with the time since the start"""
        print(f"{time.monotonic() - self.start:6.1f}s {text}", flush=True)

    def check_crash(self):
        """
        look for the message box that the program shows after an unhandled exception

        :raise Failed: if it is open, with the exception
        """
        box = QtWidgets.QApplication.activeModalWidget()
        if (
            isinstance(box, QtWidgets.QMessageBox)
            and "wegen eines Fehlers" in box.text()
        ):
            raise Failed("the program crashed:\n" + box.detailedText())

    def screenshot(self, name):
        """
        store a picture of each visible window

        :param name: start of the file names
        """
        for i, w in enumerate(QtWidgets.QApplication.topLevelWidgets()):
            if w.isVisible():
                w.grab().save(f"screenshots/{name}-{i}-{type(w).__name__}.png")

    @staticmethod
    def until(check, what, timeout=STEP_TIMEOUT):
        """
        condition for "yield": wait until it is met

        :param check: function without arguments, true when the condition is met
        :param what: description for the error message
        :param timeout: seconds after which this counts as failure
        """
        return check, time.monotonic() + timeout, what

    # --------------------------------------------------------- user actions
    def usable(self, widget):
        """could a user click this now? (visible, enabled, not blocked by a dialog)"""
        modal = QtWidgets.QApplication.activeModalWidget()
        return (
            widget.isVisible()
            and widget.isEnabled()
            and (modal is None or modal is widget.window())
        )

    def click(self, widget, what, pos=None):
        """
        wait until a widget can be clicked, then click on it

        :param widget: the widget
        :param what: description for the error message
        :param pos: position inside the widget; None: the center
        """
        yield self.until(lambda: self.usable(widget), f"{what} can be clicked")
        done = []

        def mouse_click():
            """only returns when a dialog opened by the click is closed"""
            done.append(True)
            args = [] if pos is None else [QtCore.Qt.NoModifier, pos]
            QtTest.QTest.mouseClick(widget, QtCore.Qt.LeftButton, *args)

        QtCore.QTimer.singleShot(0, mouse_click)
        yield self.until(lambda: done, f"click on {what}")

    def click_item(self, view, column, text):
        """
        click on the row of a list or table that contains text, scroll there if necessary

        :param view: the list or table
        :param column: number of the column to search
        :param text: complete text of the cell
        """

        def find():
            """current position of the text in the model, None if it is not there"""
            model = view.model()
            for row in range(model.rowCount() if model else 0):
                index = model.index(row, column)
                if str(index.data()) == text:
                    return index
            return None

        yield self.until(lambda: find() is not None, f"'{text}' is in the list")
        view.scrollTo(find())
        yield self.until(
            lambda: not view.visualRect(find()).isEmpty(), f"'{text}' is visible"
        )
        yield from self.click(view.viewport(), text, view.visualRect(find()).center())

    def type_number(self, window, text, comma):
        """
        type on the number pad of a window

        :param window: the window with the keys
        :param text: digits, may contain a comma
        :param comma: name of the key for the comma in this window; None if there is none
        """
        for c in text:
            name = comma if c == "," else f"pushButton_{c}"
            yield from self.click(getattr(window, name), f"key '{c}'")

    def dialog(self, name, timeout=STEP_TIMEOUT):
        """
        wait for a dialog

        :param name: name of its class
        :param timeout: see until()
        :return: the dialog
        """

        def current():
            """class name of the dialog that is open"""
            return type(QtWidgets.QApplication.activeModalWidget()).__name__

        yield self.until(lambda: current() == name, f"dialog {name}", timeout)
        self.log(f"dialog {name}")
        return QtWidgets.QApplication.activeModalWidget()

    def message(self, text, button):
        """
        wait for a message box and answer it

        :param text: text that must be part of the message
        :param button: button to click, e.g. QMessageBox.Ok
        :raise Failed: if the message is a different one
        """
        box = yield from self.dialog("QMessageBox")
        if text not in box.text():
            raise Failed(f"expected a message with '{text}', got '{box.text()}'")
        self.log(f"message '{' '.join(box.text().split())}'")
        yield from self.click(box.button(button), "button of the message")

    # --------------------------------------------------------- the purchase
    def main_window(self):
        """the main window, None if it is not open yet"""
        for w in QtWidgets.QApplication.topLevelWidgets():
            if type(w).__name__ == "Kassenterminal" and w.isVisible():
                return w
        return None

    def run(self):
        """
        the whole purchase: fill the cart, check the total, pay, check the cart afterwards

        :raise Failed: if anything is not as given in the scenario
        """
        s = self.s
        yield self.until(self.main_window, "main window")
        self.win = win = self.main_window()
        type(win).autoRebootOnUpdates = lambda self: None
        yield self.until(
            lambda: win.list_categories.model() is not None
            and win.list_categories.model().rowCount() > 0,
            "categories are shown",
        )
        self.log("GUI is ready")

        for article in s["cart"]:
            yield from self.add_article(*article)
        yield self.until(
            lambda: win.summe.text().replace("\xa0", " ") == s["total"],
            f"total {s['total']} (shown: {win.summe.text()})",
        )
        self.log(f"cart: {self.cart()}, total {win.summe.text()}")
        cart_before = self.cart()
        self.screenshot("cart")

        yield from self.click(win.pushButton_payup, "Bezahlen")
        choice = yield from self.dialog("PaymentMethodDialog")
        title = {
            "faucard": "FAUCard",
            "cash": "Bargeld (Vertrauenskasse)",
            "client": "Kundenkonto + PIN",
        }[s["payment"]]
        button = [
            b
            for b in choice.findChildren(QtWidgets.QPushButton)
            if b.text() == title and b.isVisible()
        ]
        if len(button) != 1:
            raise Failed(f"payment method '{title}' not offered")
        yield from self.click(button[0], title)
        yield from getattr(self, "pay_" + s["payment"])()

        yield self.until(
            lambda: QtWidgets.QApplication.activeModalWidget() is None,
            "all dialogs are closed",
        )
        if s["expect"] == "done":
            yield self.until(lambda: self.cart() == [], "cart is empty")
        elif self.cart() != cart_before:
            raise Failed(f"cart changed: {self.cart()}")
        # give the program time for anything it does after the dialogs
        deadline = time.monotonic() + 0.5
        yield self.until(lambda: time.monotonic() > deadline, "end")
        self.log(f"end, cart: {self.cart()}")

    def cart(self):
        """the table with the cart: the first three columns of each row, as shown"""
        model = self.win.table_order.model()
        return [
            [str(model.index(row, col).data()) for col in (0, 1, 2)]
            for row in range(model.rowCount())
        ]

    def add_article(self, code, quantity, how):
        """
        put an article in the cart and enter its quantity

        :param code: product number (how = "plu") or [category, article] (how = "click")
        :param quantity: as typed, e.g. "0,12"
        :param how: "plu" or "click"
        """
        win = self.win
        rows = win.table_order.model().rowCount()
        if how == "click":
            category, name = code
            yield from self.click(win.pushButton_start, "Start")
            yield from self.click_item(win.list_categories, 0, category)
            yield from self.click_item(win.table_products, 1, name)
        else:
            yield from self.type_number(win, code, None)
            yield from self.click(win.pushButton_OK, "OK")
        yield self.until(
            lambda: win.table_order.model().rowCount() == rows + 1,
            f"article {code} is in the cart",
        )
        yield from self.type_number(win, quantity, "pushButton_decimal_point")
        yield self.until(
            lambda: win.lineEdit.text() == quantity, f"quantity {quantity} is shown"
        )
        yield from self.click(win.pushButton_OK, "OK")

    def pay_cash(self):
        """enter the paid amount in the dialog for cash"""
        dialog = yield from self.dialog("PayupManualDialog")
        yield from self.type_number(dialog, self.s["paid"], "pushButton_comma")
        yield self.until(
            lambda: dialog.lineEdit.text() == self.s["paid"] + " €",
            f"paid amount {self.s['paid']} is shown",
        )
        yield from self.click(dialog.pushButton_done, "Fertig")

    def pay_client(self):
        """enter client number and PIN, confirm the payment and the new balance"""
        dialog = yield from self.dialog("SelectClientDialog")
        yield from self.click(dialog.lineEdit_client, "Kundennummer")
        yield from self.type_number(dialog, self.s["client"], None)
        yield from self.click(dialog.lineEdit_pin, "PIN")
        yield from self.type_number(dialog, self.s["pin"], None)
        yield from self.click(dialog.pushButton_done, "Fertig")
        yield from self.message("Willst du auf das Konto", QtWidgets.QMessageBox.Ok)
        yield self.until(
            lambda: QtWidgets.QApplication.activeModalWidget() is not dialog
            and not dialog.isVisible(),
            "client dialog is closed",
        )
        yield from self.message("Dein neuer Kontostand", QtWidgets.QMessageBox.Ok)

    def pay_faucard(self):
        """
        wait for the card payment, or cancel it at the time given in the scenario

        The emulator acts as the card reader. The dialog closes by itself.
        """
        dialog = yield from self.dialog("FAUcardPaymentDialog")
        shown = []

        def status():
            """text of the dialog, without the dots of the activity indicator"""
            text = re.sub(
                r"\.+$", "", " ".join(dialog.label_status.text().split())
            ).strip()
            if text not in shown[-1:]:
                shown.append(text)
                self.log(f"card: {text}")
            return text

        def emulator_got(command):
            """whether the card reader received this command"""
            status()
            return command in Path(self.s["emulator_log"]).read_text(errors="replace")

        cancel = self.s.get("cancel")
        if cancel == "early":
            yield self.until(
                lambda: status().startswith("Warte auf Karte"),
                "reader waits for the card",
                PAYMENT_TIMEOUT,
            )
        elif cancel in ("late", "card_removed"):
            yield self.until(
                lambda: emulator_got("decrease card balance"),
                "amount is being deducted",
                PAYMENT_TIMEOUT,
            )
        if cancel == "card_removed":
            deadline = time.monotonic() + 8
            yield self.until(
                lambda: status() is not None and time.monotonic() > deadline,
                "several failed deductions",
            )
        if cancel:
            yield from self.click(dialog.pushButton_abbrechen, "Abbrechen")
            self.log("clicked Abbrechen")
        yield self.until(
            lambda: not (dialog.isVisible() and status() is not None),
            "FAUCard dialog closes",
            PAYMENT_TIMEOUT,
        )


def main():
    """start the GUI with the driver"""
    scenario = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    class Application(QtWidgets.QApplication):
        """starts the driver early, so that it also sees error messages at startup"""

        def __init__(self, *args):
            """create the driver together with the application"""
            super().__init__(*args)
            self.driver = Driver(scenario)

    QtWidgets.QApplication = Application
    sys.argv = ["gui.py"]
    runpy.run_module("FabLabKasse.gui", run_name="__main__")


if __name__ == "__main__":
    main()
