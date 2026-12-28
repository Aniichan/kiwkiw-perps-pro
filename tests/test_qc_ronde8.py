"""Regresi builder ronde8 atas QC STOP + Copilot STOP. Mock, nol jaringan.

QC-1 reconcile sebelum identitas account = state kontaminasi orders
     agent lain (fills/tagged/untagged/next_n/pending/fees/intent).
QC-2 fill metadata 7 field (selain agent/fees) boleh hilang.
QC-3 ack/pending tanpa agent_id lolos echo.
CP-1 fill terhitung saat live tanpa expected agent.
CP-2 cid bind whitespace-only lolos bind kedua.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
"""
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import HANDLE, bind_venue_problems
from bot.engine import Engine
from bot.state import load_state, save_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import (BTC, COMMIT8, OPEN_T, Base,
                                   MockFeed, good_position,
                                   receipt_bind_row)
from tests.test_qc_ronde2 import (BIND_ORDER, ORDER_METADATA,
                                   SYNTH_AGENT_ID, bind_ack)
from tests.test_qc_ronde4 import SeedBase, venue_order
from tests.test_qc_ronde7 import ACC, BAD_ACCOUNTS, FOREIGN

META7 = ("accepted_at", "event_seq", "extended_hours", "id",
         "order_class", "seq", "updated_at")


def filled(n=1, **over):
    order = venue_order(cid=f"mf1.{COMMIT8}.{n}", status="filled",
                        filled_qty="0.001", **over)
    return order


class TestReconcileSesudahIdentitas(SeedBase):
    def _seed_state(self):
        payload = self.seed("open")
        state = load_state(self.cfg.state_file, COMMIT8)
        state.update({"fills": 2, "tagged_accepted": 2,
                      "untagged_accepted": 0, "next_n": 5,
                      "cum_fees_usd": 0.5, "start_equity": 100000.0,
                      "intents_done": [f"w1-{BTC}-close"]})
        save_state(self.cfg.state_file, state)
        return payload, load_state(self.cfg.state_file, COMMIT8)

    def _foreign_orders(self, payload):
        return [
            # Pending kita "filled" di orders agent lain.
            {**payload, "status": "filled", "filled_qty": "0.001",
             **ORDER_METADATA, "fees": "9"},
            filled(9, agent_id=FOREIGN),
            {"client_order_id": "asing-1", "status": "accepted"},
            venue_order(cid="asing-2", effect="close"),
        ]

    def _assert_utuh(self, before):
        after = load_state(self.cfg.state_file, COMMIT8)
        for key in ("fills", "tagged_accepted", "untagged_accepted",
                    "next_n", "cum_fees_usd", "start_equity",
                    "intents_done", "pending", "halted",
                    "sisa_flatten", "reject_streak"):
            self.assertEqual(after.get(key), before.get(key), key)

    def test_account_asing_reconcile_ditahan_state_nol_kontaminasi(self):
        for account in BAD_ACCOUNTS:
            self.setUp()
            payload, before = self._seed_state()
            self.transport.orders_list = self._foreign_orders(payload)
            self.transport.positions_list = [good_position()]
            self.transport.gates["out_of_class_fills"] = 7
            calls = []
            for name in ("orders", "positions", "window"):
                orig = getattr(self.transport, name)
                setattr(self.transport, name,
                        lambda n=name, o=orig: (calls.append(n), o())[1])
            self.transport.account = lambda a=account: dict(a)
            result = self.engine.tick(OPEN_T)
            self.assertEqual(self.transport.sent, [], account)
            self.assertIn("identitas", result.blocked or "", account)
            self.assertEqual(calls, [], account)
            self._assert_utuh(before)

    def test_account_error_reconcile_ditahan_flatten_jalan(self):
        payload, before = self._seed_state()
        self.transport.orders_list = self._foreign_orders(payload)
        self.transport.read_fail = {"account"}
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self._assert_utuh(before)
        # Flatten keselamatan tetap jalan, fills asing tidak terhitung.
        self.setUp()
        payload, before = self._seed_state()
        (self.root / "FLATTEN").write_text("1")
        self.transport.orders_list = self._foreign_orders(payload)
        self.transport.positions_list = [good_position()]
        self.transport.read_fail = {"account"}
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
        after = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(after["fills"], before["fills"])
        self.assertEqual(after["tagged_accepted"],
                         before["tagged_accepted"])
        self.assertEqual(after["untagged_accepted"],
                         before["untagged_accepted"])

    def test_receipt_hilang_reconcile_ditahan(self):
        payload, before = self._seed_state()
        self.transport.orders_list = self._foreign_orders(payload)
        (self.root / "PREDICTED.json").unlink()
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        self._assert_utuh(before)

    def test_identitas_terbukti_reconcile_jalan_kontrol(self):
        self.transport.orders_list = [receipt_bind_row(), filled(1)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 1)
        self.assertFalse(state["halted"])


class TestFillMetadataLengkap(SeedBase):
    def test_drop_tiap_metadata_fill_tidak_terhitung_halt(self):
        for drop in META7 + ("agent_id", "fees"):
            self.setUp()
            order = filled(1)
            del order[drop]
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["fills"], 0, drop)
            self.assertIn(drop, state["halted"] or "", drop)
            self.assertEqual(self.transport.sent, [], drop)

    def test_pending_filled_metadata_hilang_pending_utuh(self):
        for drop in META7:
            self.setUp()
            payload = self.seed("open")
            order = {**payload, "status": "filled",
                     "filled_qty": "0.001", **ORDER_METADATA}
            del order[drop]
            self.transport.orders_list = [order]
            self.transport.positions_list = [good_position()]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn(payload["client_order_id"],
                          state["pending"], drop)
            self.assertEqual(state["intents_done"], [], drop)
            self.assertEqual(state["fills"], 0, drop)
            self.assertTrue(state["halted"], drop)

    def test_ack_filled_metadata_hilang_halt_pending_utuh(self):
        orig = self.transport.place_order

        def bad_ack(payload):
            ack = orig(payload)
            ack["order"].update({"status": "filled",
                                 "filled_qty": payload["qty"]})
            del ack["order"]["seq"]
            return ack
        self.transport.place_order = bad_ack
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("seq", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)


class TestEchoAgentWajib(SeedBase):
    def test_ack_tanpa_agent_halt_pending_utuh(self):
        orig = self.transport.place_order

        def bad_ack(payload):
            ack = orig(payload)
            del ack["order"]["agent_id"]
            return ack
        self.transport.place_order = bad_ack
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("agent_id", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)

    def test_pending_tanpa_agent_pending_utuh_halt(self):
        for status, fq in (("accepted", "0"), ("filled", "0.001"),
                           ("rejected", "0"), ("cancelled", "0")):
            self.setUp()
            payload = self.seed("open")
            order = {**payload, "status": status, "filled_qty": fq,
                     **ORDER_METADATA}
            del order["agent_id"]
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn(payload["client_order_id"],
                          state["pending"], status)
            self.assertIn("agent_id", state["halted"] or "", status)
            self.assertEqual(state["fills"], 0, status)

    def test_nonterminal_dan_bind_tanpa_agent_tidak_dikecualikan(self):
        # Order venue hidup tanpa agent: halt + flatten simbol itu tahan.
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        order = venue_order(effect="close")
        del order["agent_id"]
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("agent_id", state["halted"] or "")
        # Bind resting tanpa agent bukan pengecualian bersih.
        self.setUp()
        bind_row = {**BIND_ORDER, "status": "accepted",
                    "filled_qty": "0", **ORDER_METADATA}
        del bind_row["agent_id"]
        self.assertTrue(any("agent_id" in p for p in
                            bind_venue_problems(
                                bind_row,
                                BIND_ORDER["client_order_id"],
                                expected_agent_id=SYNTH_AGENT_ID)))
        self.transport.orders_list = [bind_row]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        report = preflight_all(
            self.transport, MockFeed(),
            bind_cid=BIND_ORDER["client_order_id"],
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertFalse(report["ok"], report)
        self.assertTrue(any("agent_id" in p
                            for p in report["problems"]), report)

    def test_cid_whitespace_nonterminal_halt(self):
        self.transport.orders_list = [venue_order(cid="   ")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("whitespace", state["halted"] or "")


class TestFillTanpaExpected(Base):
    def test_live_tanpa_expected_fill_tidak_terhitung_state_utuh(self):
        cfg = replace(self.cfg, agent_id=None)
        (self.root / "PREDICTED.json").unlink()
        self.transport.account = lambda: {
            "agent_id": FOREIGN, "equity": "100000"}
        self.transport.orders_list = [filled(1, agent_id=FOREIGN)]
        Engine(cfg, self.transport, MockFeed()).tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 0)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertEqual(self.transport.sent, [])

    def test_tanpa_expected_fill_guard_langsung(self):
        # Dry tanpa cfg agent: expected kosong, fill metadata lengkap
        # pun tidak terhitung (tak terbukti milik agent ini) + halt.
        cfg = replace(self.cfg, live=False, agent_id=None)
        self.transport.orders_list = [filled(1)]
        Engine(cfg, self.transport, MockFeed()).tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 0)
        self.assertIn("expected agent", state["halted"] or "")


class TestDobelMetadataHilang(Base):
    def test_cid_dobel_baris_metadata_hilang_halt(self):
        lengkap = filled(1)
        kurang = filled(1)
        del kurang["accepted_at"]
        self.transport.orders_list = [lengkap, kurang]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("accepted_at", state["halted"] or "")
        self.assertLessEqual(state["fills"], 1)
        self.assertEqual(self.transport.sent, [])


class TestBindCidWhitespace(unittest.TestCase):
    def _run(self, cid):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "PREDICTED.json").write_text(json.dumps(
                {"handle": HANDLE, "order": BIND_ORDER,
                 "receipt": {}}))
            placed = []

            class T:
                def account(self):
                    return {"agent_id": SYNTH_AGENT_ID,
                            "equity": "100000"}

                def orders(self):
                    return [{"client_order_id": cid,
                             "status": "accepted"}]

                def place_order(self, p):
                    placed.append(p)
                    return bind_ack(p)
            rc = bind_live(
                SimpleNamespace(live=True, repo_root=root,
                                handle=HANDLE),
                T(), ACC, SYNTH_AGENT_ID)
            return rc, placed, (root / "bind-journal.json").exists()

    def test_cid_whitespace_only_stop_nol_order_kedua(self):
        for cid in (" ", "   ", "\t", "\n", " \t\n ", " "):
            rc, placed, journal = self._run(cid)
            self.assertNotEqual(rc, 0, repr(cid))
            self.assertEqual(placed, [], repr(cid))
            self.assertFalse(journal, repr(cid))

    def test_cid_zero_width_stop_nol_order_kedua(self):
        for cid in ("\u200b", "\ufeff", "\u200bmf1:" + "a" * 40,
                    "mf1\u200b:" + "a" * 40):
            rc, placed, journal = self._run(cid)
            self.assertNotEqual(rc, 0, repr(cid))
            self.assertEqual(placed, [], repr(cid))
            self.assertFalse(journal, repr(cid))

    def test_cid_asing_sah_bukan_bind_tetap_boleh_kontrol(self):
        rc, placed, _journal = self._run("operator-1")
        self.assertEqual(rc, 0)
        self.assertEqual(len(placed), 1)


if __name__ == "__main__":
    unittest.main()
