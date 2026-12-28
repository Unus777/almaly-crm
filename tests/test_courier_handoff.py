"""Direct courier handoff on a disposable PostgreSQL cluster."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from api.access import connect
from scripts import logistics024
from tests import test_courier026 as base


class Handoff(unittest.TestCase):
    setUpClass = classmethod(base.Courier.setUpClass.__func__)
    snapshot = base.Courier.snapshot
    import_data = base.Courier.import_data

    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CRM_COURIER_026="1", CRM_ROUTES_025="1")
        )
        base.base.ExchangeTest.setUp(self)
        self.key = self.ozon["id"]
        with connect() as db:
            from api import courier_handoff

            courier_handoff.initialize(db)
            db.execute("TRUNCATE courier_handoff, courier_handoff_log")
            db.execute("TRUNCATE notifications CASCADE")
            logistics024.reconcile(db, self.data)
            db.execute("TRUNCATE courier_state026, courier_events026")
        self.import_data(initial=True)

    def board(self, role):
        res = self.http.get("/api/company/board", headers={"Authorization": "Bearer " + role})
        self.assertEqual(res.status_code, 200)
        return {r["id"]: r for r in res.json()["rows"]}

    def peers(self, role):
        return self.http.get(
            "/api/company/courier-peers", headers={"Authorization": "Bearer " + role}
        )

    def hand(self, role, to, code=200, key=None, **fields):
        res = self.http.post(
            "/api/company/courier/" + (key or self.key) + "/handoff",
            headers={"Authorization": "Bearer " + role},
            json={"to_id": to, **fields},
        )
        self.assertEqual(res.status_code, code, res.text[:300])
        return res.json()

    def test_peers_lists_only_other_active_couriers(self):
        res = self.peers("courier")
        self.assertEqual(res.status_code, 200)
        items = res.json()["couriers"]
        self.assertEqual([c["name"] for c in items], ["Михаил"])
        self.assertEqual(set(items[0]), {"id", "login", "name"})
        self.assertEqual(items[0]["id"], self.ids["courier2"])
        self.assertEqual(self.peers("director").status_code, 403)
        self.assertEqual(self.peers("office").status_code, 403)

    def test_direct_handoff_moves_trip_history_and_push(self):
        before = self.board("courier")[self.key]
        self.assertIn("courier026", before)
        out = self.hand("courier", self.ids["courier2"], reason="Не по пути")
        self.assertEqual(out["message"], "Заказ передан: Михаил")
        self.assertNotIn(self.key, self.board("courier"))
        got = self.board("courier2")[self.key]
        self.assertEqual(got["driver"], "Михаил")
        self.assertIn("courier026", got)
        for hidden in ("market", "payment", "different"):
            self.assertNotIn(hidden, got)
        # Director sees the new courier too.
        self.assertEqual(self.board("director")[self.key]["driver"], "Михаил")
        with connect() as db:
            log = db.execute("SELECT * FROM courier_handoff_log").fetchall()
            self.assertEqual(len(log), 1)
            self.assertEqual(log[0]["from_driver"], "Рашад")
            self.assertEqual(log[0]["to_driver"], "Михаил")
            self.assertEqual(log[0]["reason"], "Не по пути")
            ev = db.execute(
                "SELECT note FROM courier_events026 WHERE action='handoff'"
            ).fetchall()
            self.assertEqual(len(ev), 1)
            self.assertIn("Рашад передал рейс курьеру Михаил", ev[0]["note"])
            n = db.execute(
                "SELECT staff_id FROM notifications WHERE kind='courier.assigned' AND message LIKE 'Вам передан рейс%'"
            ).fetchall()
            self.assertEqual([str(x["staff_id"]) for x in n], [self.ids["courier2"]])
            state = db.execute(
                "SELECT owner_id FROM courier_state026 WHERE board_key=%s", (self.key,)
            ).fetchone()
            self.assertEqual(str(state["owner_id"]), self.ids["courier2"])

    def test_handoff_survives_source_refresh_and_can_go_back(self):
        self.hand("courier", self.ids["courier2"])
        self.import_data()  # source snapshot still says Рашад
        self.assertNotIn(self.key, self.board("courier"))
        self.assertEqual(self.board("courier2")[self.key]["driver"], "Михаил")
        self.hand("courier2", self.ids["courier"])
        self.import_data()
        self.assertEqual(self.board("courier")[self.key]["driver"], "Рашад")
        self.assertNotIn(self.key, self.board("courier2"))

    def test_replay_is_idempotent(self):
        rid = str(uuid4())
        self.hand("courier", self.ids["courier2"], request_id=rid)
        out = self.hand("courier", self.ids["courier2"], request_id=rid)
        self.assertTrue(out.get("replay"))
        with connect() as db:
            self.assertEqual(
                db.execute("SELECT count(*) n FROM courier_handoff_log").fetchone()["n"], 1
            )

    def test_rejects_self_foreign_non_courier_and_closed(self):
        self.hand("courier", self.ids["courier"], 422)
        self.hand("courier", self.ids["director"], 422)
        self.hand("courier", str(uuid4()), 422)
        self.hand("director", self.ids["courier2"], 403)
        # Mikhail cannot hand off Rashad's trip.
        self.hand("courier2", self.ids["courier"], 404)
        # Former owner cannot hand off again after the trip moved.
        self.hand("courier", self.ids["courier2"])
        self.hand("courier", self.ids["courier2"], 404)
        # Delivered trip cannot be handed off.
        self.ozon["status"] = "Доставлен"
        self.ozon["active"] = False
        self.import_data()
        self.hand("courier2", self.ids["courier"], 409)
        self.hand("courier2", self.ids["courier"], 404, key=str(uuid4()))


if __name__ == "__main__":
    unittest.main()
