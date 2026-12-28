"""Regresi builder ronde12 atas sisa P1 ronde11. Mock, nol jaringan.

P1 cid terminal kosong/whitespace/invisible bind-shaped lolos
   engine + preflight (opens=2): ronde11 hanya menutup cid bukan
   string; string ""/"   "/invisible-only (dan invisible tersisip)
   status terminal jatuh ke continue polos. Fix: cid terminal
   bukan string ATAU mengandung invisible/format/control/
   whitespace ATAU kosong sesudah normalisasi = halt entry engine
   + preflight tidak ok pra/sesudah bound, flatten qty-exact
   tetap jalan. Kontrol cid string asing sah terminal tetap jalan.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
Nol order/bind/submit/commit: transport mock semua.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.state import load_state
from bot.venue import preflight_all
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde9 import INVISIBLE, bind_row

RECEIPT_CID = BIND_ORDER["client_order_id"]

# Kosong, whitespace ASCII/Unicode, invisible-only semua kelas
# ronde9, campuran whitespace+invisible, combining-only (kosong
# sesudah normalisasi), dan invisible/whitespace tersisip di cid
# yang ternormalisasi bukan mf1: (bukan near-miss bind).
BAD_CIDS = (["", " ", "   ", "\t", "\n", " \t\n ", "\u00a0",
             "\u2003", "\u3000", " \u2060 ", "\u2060\u200b",
             "\u0301", "\u0301\u0302", "operator\u2060-1",
             "operator -1", " operator-1", "operator-1 "]
            + list(INVISIBLE))


class TestCidTerminalKosongInvisible(Base):
    def test_engine_semua_cid_status_terminal_halt(self):
        for cid in BAD_CIDS:
            for status in ("cancelled", "expired", "filled",
                           "rejected", "canceled"):
                self.setUp()
                row = bind_row(
                    cid=cid, status=status,
                    filled_qty="0.0001" if status == "filled"
                    else "0")
                self.transport.orders_list = [
                    bind_row(cid=RECEIPT_CID), row]
                self.engine.tick(OPEN_T)
                state = load_state(self.cfg.state_file, COMMIT8)
                self.assertEqual(self.opens(), [],
                                 (repr(cid), status))
                self.assertIn("kosong/whitespace/invisible",
                              state["halted"] or "",
                              (repr(cid), status))

    def test_engine_perp_shaped_juga_halt(self):
        # Bukan cuma bind-shaped: baris perp terminal cid kosong/
        # invisible vonis sama (isi tak terbukti).
        for cid in ("", "   ", "\u2060"):
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID),
                venue_order(cid=cid, status="cancelled",
                            filled_qty="0")]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], repr(cid))
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("kosong/whitespace/invisible",
                          state["halted"] or "", repr(cid))

    def test_flatten_tetap_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            bind_row(cid="\u2060", status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_preflight_pra_dan_sesudah_bound_tidak_ok(self):
        for cid in BAD_CIDS:
            row = bind_row(cid=cid, status="cancelled")
            self.setUp()
            self.transport.orders_list = [row]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=None,
                                   expected_agent_id=None)
            self.assertFalse(report["ok"], (repr(cid), report))
            self.assertTrue(
                any("kosong/whitespace/invisible" in p
                    for p in report["problems"]),
                (repr(cid), report))
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID), row]
            report = preflight_all(
                self.transport, MockFeed(), bind_cid=RECEIPT_CID,
                expected_agent_id=SYNTH_AGENT_ID)
            self.assertFalse(report["ok"], (repr(cid), report))
            self.assertTrue(
                any("kosong/whitespace/invisible" in p
                    for p in report["problems"]),
                (repr(cid), report))

    def test_kontrol_cid_string_sah_terminal_jalan(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid="operator-1", status="cancelled",
                        filled_qty="0")]
        report = preflight_all(
            self.transport, MockFeed(), bind_cid=RECEIPT_CID,
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertTrue(report["ok"], report)
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertFalse(state["halted"])


if __name__ == "__main__":
    unittest.main()
