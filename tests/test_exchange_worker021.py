"""Synthetic exchange jobs. No credential files, database or external servers."""

import json
import os
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch
from uuid import uuid4

import api as package
from scripts import exchange021 as worker

DELIVERY = {"url": "test", "key": "private"}
PORTAL = {"url": "test", "code": "private"}
COURIERS = [{"id": "c1", "name": "Курьер"}]


class ExchangeWorkerTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CRM_EXCHANGE_021="1", CRM_DATABASE_URL="test")
        )
        self.clock = self.enterContext(
            patch.object(worker.time, "monotonic", return_value=100)
        )
        for name, cfg in (("DELIVERY", DELIVERY), ("PORTAL", PORTAL)):
            path = self.enterContext(patch.object(worker, name))
            path.read_bytes.return_value = json.dumps(cfg).encode()
            path.is_file.return_value = True
        self.events = []
        self.db = Mock()
        self.db.transaction.side_effect = self.transaction
        self.db.execute.return_value.fetchone.return_value = {"acquired": True}
        self.connect = self.enterContext(
            patch.object(worker, "connect", return_value=nullcontext(self.db))
        )
        self.api = Mock()
        self.enterContext(patch.object(package, "exchange021", self.api, create=True))
        self.api.claim.return_value = None
        self.delivery = self.enterContext(
            patch.object(worker.delivery021, "couriers", return_value=COURIERS)
        )
        self.assign = self.enterContext(patch.object(worker.delivery021, "assign"))
        self.draft = self.enterContext(patch.object(worker.delivery021, "draft"))
        self.inspect = self.enterContext(
            patch.object(worker.portal021, "inspect_order", return_value="work")
        )
        self.status = self.enterContext(patch.object(worker.portal021, "set_status"))

    @contextmanager
    def transaction(self):
        self.events.append("begin")
        yield
        self.events.append("commit")

    def job(self, action, channel="Заявки", **payload):
        self.task = {
            "id": uuid4(),
            "action": action,
            "row": {"channel": channel, "name": "private"},
            "payload": payload,
        }
        self.api.claim.return_value = self.task
        self.api.finish.reset_mock()
        return self.task["row"]

    def outcome(self, state, posting=None):
        self.api.finish.assert_called_once()
        db, identifier, actual, detail, number = self.api.finish.call_args.args
        self.assertEqual(
            (db, identifier, actual, number), (self.db, self.task["id"], state, posting)
        )
        self.assertTrue(detail)
        self.assertNotIn("private", detail)

    def test_flag_and_session_lock(self):
        with patch.dict(os.environ, CRM_EXCHANGE_021="0"):
            self.assertEqual(worker.cycle(50), 50)
            self.connect.assert_not_called()
            with self.assertRaises(SystemExit):
                worker.main()
        with patch.dict(os.environ, CRM_DATABASE_URL=""):
            with self.assertRaises(SystemExit):
                worker.main()
            self.connect.assert_not_called()
        self.db.execute.return_value.fetchone.return_value = {"acquired": False}
        self.assertEqual(worker.cycle(50), 50)
        self.db.execute.assert_called_once_with(
            "SELECT pg_try_advisory_lock(27012101) AS acquired"
        )
        self.api.claim.assert_not_called()
        self.delivery.assert_not_called()

    def test_registry_interval_and_idle_reconciliation(self):
        deadline = worker.cycle()
        self.assertEqual(deadline, 280)
        self.clock.return_value = 279
        self.assertEqual(worker.cycle(deadline), deadline)
        self.delivery.assert_called_once_with(DELIVERY)
        self.api.registry.assert_called_once_with(self.db, COURIERS)
        self.clock.return_value = 280
        self.assertEqual(worker.cycle(deadline), 460)
        self.assertEqual(self.api.registry.call_count, 2)
        self.assertEqual(self.api.reconcile.call_count, 3)
        self.assertEqual(self.api.claim.call_count, 3)
        self.api.finish.assert_not_called()

    def test_registry_failure_keeps_previous_list(self):
        self.delivery.side_effect = worker.delivery021.Uncertain("private")
        self.assertEqual(worker.cycle(), 280)
        self.api.registry.assert_not_called()
        self.api.claim.assert_called_once_with(self.db)

    def test_assign_commits_before_network_and_finishes_separately(self):
        payload = {"number": "DL-0123", "cid": "", "ver": "1", "target": "c1"}
        self.job("assign", "Дилер", **payload)

        def step(name, value=None):
            def invoke(*args, **kwargs):
                self.events.append(name)
                return value

            return invoke

        self.delivery.side_effect = step("couriers", COURIERS)
        self.api.registry.side_effect = step("registry")
        self.api.reconcile.side_effect = step("reconcile")
        self.api.claim.side_effect = step("claim", self.task)
        self.assign.side_effect = step("assign", {"posting": payload["number"]})
        self.api.finish.side_effect = step("finish")
        worker.cycle()
        self.assertEqual(
            self.events,
            [
                "begin",
                "commit",
                "couriers",
                "begin",
                "registry",
                "commit",
                "begin",
                "reconcile",
                "claim",
                "commit",
                "assign",
                "begin",
                "finish",
                "commit",
            ],
        )
        self.assign.assert_called_once_with(DELIVERY, **payload)
        self.outcome("verifying", "DL-0123")

    def test_status_requires_track_confirmation(self):
        for action, target in (("take", "work"), ("ship", "done")):
            row = self.job(action)
            self.status.return_value = target
            worker.cycle()
            self.status.assert_called_with(PORTAL, row=row, target=target)
            self.outcome("confirmed")
        self.status.return_value = "work"
        self.job("ship")
        worker.cycle()
        self.outcome("review")
        self.draft.assert_not_called()

    def test_portal_draft_rechecks_status_before_write(self):
        row = self.job("draft", reference="marker")
        self.draft.return_value = {"posting": "DL-0001", "sheet_written": True}
        self.inspect.return_value = "done"
        worker.cycle()
        self.inspect.assert_called_once_with(PORTAL, row=row)
        self.draft.assert_not_called()
        self.outcome("conflict")
        self.job("draft", reference="marker")
        self.inspect.return_value = "work"
        worker.cycle()
        self.draft.assert_called_once_with(DELIVERY, reference="marker")
        self.outcome("verifying", "DL-0001")

    def test_local_draft_partial_success_keeps_number(self):
        self.job("draft", "Дилер", reference="marker")
        self.draft.return_value = {"posting": "DL-0002", "sheet_written": False}
        worker.cycle()
        self.inspect.assert_not_called()
        self.draft.assert_called_once_with(DELIVERY, reference="marker")
        self.outcome("review", "DL-0002")

    def test_unknown_channel_or_action_cannot_write(self):
        for action in ("draft", "delete"):
            self.job(action, "Ozon")
            worker.cycle()
            self.outcome("conflict")
        for mock in (self.draft, self.assign, self.status, self.inspect):
            mock.assert_not_called()

    def test_conflicts_and_uncertainty_are_distinct_and_sanitized(self):
        for action, op, error, state in (
            (
                "assign",
                self.assign,
                worker.delivery021.Rejected("delivery_conflict"),
                "conflict",
            ),
            ("assign", self.assign, worker.delivery021.Rejected("private"), "conflict"),
            ("draft", self.draft, worker.delivery021.Uncertain("private"), "review"),
            ("take", self.status, worker.portal021.Uncertain("private"), "review"),
            ("draft", self.inspect, worker.portal021.Conflict("private"), "conflict"),
            ("ship", self.status, RuntimeError("private"), "review"),
        ):
            self.job(action)
            op.reset_mock()
            op.side_effect = error
            worker.cycle()
            op.assert_called_once()
            self.outcome(state)
            op.side_effect = None

    def test_finish_failure_never_replays_current_job(self):
        self.job("take")
        self.status.return_value = "work"
        self.api.finish.side_effect = RuntimeError("private")
        with self.assertRaises(RuntimeError):
            worker.cycle()
        self.status.assert_called_once()
        self.api.claim.assert_called_once()

    def test_inconsistent_adapter_acknowledgements_need_review(self):
        self.job("assign", "Дилер", number="DL-0123")
        self.assign.return_value = {"posting": "DL-0124"}
        worker.cycle()
        self.outcome("review")
        self.job("draft", "Дилер")
        self.draft.return_value = {"posting": "DL-0123", "sheet_written": "false"}
        worker.cycle()
        self.outcome("review")

    def test_process_waits_three_seconds_and_logs_no_error_payloads(self):
        with (
            patch.object(worker, "cycle", side_effect=RuntimeError("private")),
            patch.object(worker.os, "umask"),
            patch.object(worker.time, "sleep", side_effect=KeyboardInterrupt) as sleep,
            patch("builtins.print") as output,
            self.assertRaises(KeyboardInterrupt),
        ):
            worker.main()
        sleep.assert_called_once_with(3)
        self.assertNotIn("private", str(output.mock_calls))
