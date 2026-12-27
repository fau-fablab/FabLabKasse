#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""unit tests for ClientDialogCode.py"""

import unittest
from unittest import mock


class RegisterTestCase(unittest.TestCase):
    """creating a client account in the GUI (SelectClientDialog.register)"""

    def test_comment_cannot_grant_admin_rights(self):
        """
        "#" is removed from the comment.

        An account whose comment starts with "#admin#" is an admin account, so it must not be
        possible to enter that here. The dialog is not shown: register() is called with a
        mock instead of the dialog, and the answers of the on-screen keyboard are simulated.
        """
        try:
            from . import ClientDialogCode
        except ImportError as e:
            # needs the compiled UI files (FabLabKasse/UI/compile_all.py)
            self.skipTest(f"GUI not available: {e}")

        def ask_text(question, parent=None):
            """answer of the user: a harmful comment, valid values for everything else"""
            if question == "Kommentar":
                return "#admin# test"
            if "NACH dem @" in question:
                return "example.invalid"
            return "testkunde"

        dialog = mock.Mock()
        dialog.ask_admin_pin.return_value.name = "testadmin"
        with mock.patch.object(
            ClientDialogCode.KeyboardDialog, "askText", side_effect=ask_text
        ), mock.patch.object(ClientDialogCode, "QtWidgets") as widgets:
            # confirm all message boxes
            box = widgets.QMessageBox
            box.return_value.exec_.return_value = box.Ok
            ClientDialogCode.SelectClientDialog.register(dialog)

        dialog.shopping_backend.add_client.assert_called_once()
        comment = dialog.shopping_backend.add_client.call_args[0][4]
        self.assertTrue(
            comment.startswith("admin test;  registered by testadmin at "), comment
        )
        self.assertNotIn("#", comment)


if __name__ == "__main__":
    unittest.main()
