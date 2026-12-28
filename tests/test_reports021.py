"""Isolated API checks for the optional three-point reporting scope."""

import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from api import auth, cashbooks
from api.access import Session

VISIBLE = ["balashikha", "office", "tver"]
HIDDEN = ["lyublino", "yauza"]


class Reports021Test(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CRM_REPORTS_021="1"))
        self.db = Mock()
        self.user = Session(self.db, uuid4(), {"director"}, [])
        self.books = [{"code": code} for code in VISIBLE + HIDDEN]
        self.cursor = self.db.execute.return_value
        self.cursor.fetchall.return_value = self.books

    @staticmethod
    def summary_row(_user, book, _year, _month):
        code = book["code"]
        return cashbooks.BookSummary(
            code=code,
            name=code,
            kind="showroom",
            transfers_electronic=False,
            closed=False,
            revenue=100 if code in HIDDEN else 1,
        )

    def test_summary_excludes_closed_points_before_calculation(self):
        self.assertEqual([b["code"] for b in cashbooks.cashbooks(self.user)], VISIBLE)
        with patch.object(cashbooks, "report", side_effect=self.summary_row) as report:
            result = cashbooks.summary(2026, 12, self.user)
            self.assertEqual(report.call_count, 3)
            self.assertEqual(result.totals.revenue, 3)
            self.assertEqual([b.code for b in result.cashbooks], VISIBLE)

    def test_no_access_by_code_even_for_director(self):
        for code in HIDDEN:
            for endpoint, args in (
                (cashbooks.entries, (code, 2026, 12)),
                (cashbooks.add_entry, (code, Mock())),
                (cashbooks.configure_month, (code, 2026, 12, Mock())),
            ):
                with self.assertRaises(HTTPException) as error:
                    endpoint(*args, self.user)
                self.assertEqual(error.exception.status_code, 404)
        self.db.execute.assert_not_called()

    def test_correction_by_entry_id_stops_after_book_lookup(self):
        for code in HIDDEN:
            self.cursor.fetchone.return_value = {"code": code}
            for endpoint in (
                cashbooks.request_correction,
                cashbooks.decide_correction,
                cashbooks.correct_entry,
            ):
                self.db.reset_mock()
                with self.assertRaises(HTTPException) as error:
                    endpoint(uuid4(), Mock(), self.user)
                self.assertEqual(error.exception.status_code, 404)
                self.db.execute.assert_called_once()
                self.assertIn("SELECT b.code", self.db.execute.call_args.args[0])

    def test_hidden_memberships_are_private_even_in_admin_responses(self):
        original = {"cashbooks": VISIBLE + HIDDEN}
        self.cursor.fetchone.return_value = original
        self.cursor.fetchall.return_value = [original]
        self.assertEqual(auth.me(self.user)["cashbooks"], VISIBLE)
        self.assertEqual(auth.staff_list(self.user)[0]["cashbooks"], VISIBLE)
        saved = auth.save_staff(
            self.db, auth.StaffEdit(display_name="Demo"), self.user.id
        )
        self.assertEqual(saved["cashbooks"], VISIBLE)
        self.assertEqual(original["cashbooks"], VISIBLE + HIDDEN)
        self.assertFalse(
            any("DELETE " in call.args[0] for call in self.db.execute.call_args_list)
        )

    def test_hidden_membership_alone_does_not_grant_other_access(self):
        self.user.roles = {"sales"}
        self.cursor.fetchall.return_value = [{"code": "yauza"}]
        self.cursor.fetchone.return_value = {"cashbooks": ["yauza"]}
        self.assertEqual(auth.me(self.user)["cashbooks"], [])
        self.assertEqual(cashbooks.cashbooks(self.user), [])
        self.assertEqual(cashbooks.summary(2026, 12, self.user).totals.revenue, 0)

    def test_flag_off_keeps_historical_scope(self):
        self.cursor.fetchone.return_value = {"cashbooks": VISIBLE + HIDDEN}
        for value in ("0", "true", ""):
            os.environ["CRM_REPORTS_021"] = value
            self.assertEqual(cashbooks.cashbooks(self.user), self.books)
            self.assertEqual(auth.me(self.user)["cashbooks"], VISIBLE + HIDDEN)
