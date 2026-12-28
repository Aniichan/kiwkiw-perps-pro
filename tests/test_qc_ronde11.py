"""Regresi builder ronde11 atas 2 P0 + 1 P1 Copilot ronde10. Mock.

P0-1 bind cid receipt absen dari orders venue: engine lolos
     opens=2 halted=None (orders kosong/terminal asing), preflight
     benar menolak. Fix: halt entry + venue_entry_block, flatten
     qty-exact tetap jalan, retry open pending ikut tahan.
P0-2 konflik dobel cid sama: cancelled fq=0 + filled penuh cid
     sama tetap tagged_accepted=1 fills=1 dari pemenang dedupe.
     Fix: konflik kunci apa pun masuk tagged_bad, tagged/fills
     tidak naik, pending cid konflik tidak diselesaikan.
P1   cid list/int/None bind-shaped terminal lolos halt engine +
     preflight. Fix: cid bukan string terminal = halt entry
     engine + preflight tidak ok pra/sesudah bound.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
Nol order/bind/submit/commit: transport mock semua.
"""
import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.engine import Engine
from bot.state import load_state
from bot.venue import preflight_all
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID
from tests.test_qc_ronde4 import SeedBase, venue_order
from tests.test_qc_ronde9 import OTHER_BIND_CID, bind_row

RECEIPT_CID = BIND_ORDER["client_order_id"]
TAGGED = f"mf1.{COMMIT8}.1"


class TestBindReceiptAbsen(Base):
    def test_orders_kosong_halt_entry(self):
        self.transport.orders_list = []
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("absen dari orders venue", state["halted"] or "")
        self.assertIn("absen dari orders venue", result.blocked or "")

    def test_terminal_asing_saja_halt_entry(self):
        self.transport.orders_list = [venue_order(
            cid="operator-1", status="cancelled", filled_qty="0")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("absen dari orders venue", state["halted"] or "")
        self.assertEqual(state["untagged_accepted"], 1)

    def test_tagged_bersih_saja_tetap_halt_bind_absen(self):
        self.transport.orders_list = [venue_order(
            cid=TAGGED, status="cancelled", filled_qty="0")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("absen dari orders venue", state["halted"] or "")
        self.assertEqual(state["tagged_accepted"], 1)

    def test_bind_lain_saja_alasan_spesifik_menang(self):
        self.transport.orders_list = [bind_row(status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")

    def test_receipt_near_miss_invisible_bukan_bind_hadir(self):
        self.transport.orders_list = [
            bind_row(cid="\u2060" + RECEIPT_CID)]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertTrue(state["halted"])

    def test_flatten_tetap_jalan_orders_kosong(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = []
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("absen dari orders venue", state["halted"] or "")

    def test_kontrol_bind_hadir_jalan(self):
        # Fixture default: bind receipt resting di orders venue.
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertFalse(state["halted"])

    def test_dry_run_tanpa_bind_tidak_halt_absen(self):
        cfg = replace(self.cfg, live=False, agent_id=None)
        self.transport.orders_list = []
        Engine(cfg, self.transport, MockFeed()).tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertNotIn("absen dari orders venue",
                         state["halted"] or "")

    def test_divergensi_preflight_engine_orders_kosong_sama(self):
        self.transport.orders_list = []
        report = preflight_all(
            self.transport, MockFeed(), bind_cid=RECEIPT_CID,
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertFalse(report["ok"], report)
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])


class TestBindAbsenRetryPending(SeedBase):
    def test_retry_open_pending_tahan_bind_absen(self):
        self.seed(effect="open")
        self.transport.orders_list = []
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(TAGGED, state["pending"])
        self.assertIn("absen dari orders venue", state["halted"] or "")


class TestKonflikDobelCidTaggedBad(Base):
    def _run(self, rows):
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID)] + rows
        self.engine.tick(OPEN_T)
        return load_state(self.cfg.state_file, COMMIT8)

    def _filled(self, **over):
        order = venue_order(cid=TAGGED, status="filled",
                            filled_qty="0.001", fees="0.01")
        order.update(over)
        return order

    def _cancelled(self, **over):
        order = venue_order(cid=TAGGED, status="cancelled",
                            filled_qty="0")
        order.update(over)
        return order

    def test_repro_cancelled_plus_filled_dua_urutan(self):
        for rows in ([self._cancelled(), self._filled()],
                     [self._filled(), self._cancelled()]):
            self.setUp()
            state = self._run(rows)
            self.assertEqual(state["tagged_accepted"], 0, rows)
            self.assertEqual(state["fills"], 0, rows)
            self.assertIn("konflik dobel", state["halted"] or "")
            self.assertEqual(self.opens(), [], rows)

    def test_konflik_kunci_varian_semua_tagged_bad(self):
        hilang_seq = self._filled()
        del hilang_seq["seq"]
        cases = [
            [self._filled(), self._filled(fees="0.02")],
            [self._filled(), self._filled(qty="0.002",
                                          filled_qty="0.002")],
            [self._filled(),
             self._filled(symbol="ETH-PERP.HYPERLIQUID")],
            [self._filled(), self._filled(id="ord_" + "c3" * 13)],
            [self._filled(), self._filled(seq=2)],
            [self._filled(), self._filled(event_seq=424243)],
            [self._filled(), self._filled(
                accepted_at="2026-12-28T01:00:00.000000Z")],
            [self._filled(), hilang_seq],
            [self._cancelled(),
             self._cancelled(filled_qty="0.0005", fees="0.01")],
            [self._cancelled(), self._cancelled(
                status="expired")],
            [self._cancelled(), self._cancelled(
                status="rejected")],
        ]
        for rows in cases:
            self.setUp()
            state = self._run(rows)
            self.assertEqual(state["tagged_accepted"], 0, rows)
            self.assertEqual(state["fills"], 0, rows)
            self.assertTrue(state["halted"], rows)
            self.assertEqual(self.opens(), [], rows)

    def test_dobel_persis_kontrol_tetap_terhitung(self):
        state = self._run([self._cancelled(), self._cancelled()])
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])
        self.setUp()
        state = self._run([self._filled(), self._filled()])
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertEqual(state["fills"], 1)
        self.assertFalse(state["halted"])


class TestKonflikPendingTidakSelesai(SeedBase):
    def test_pending_konflik_utuh_intent_fees_fills_nol(self):
        self.seed(effect="open")
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid=TAGGED, status="cancelled",
                        filled_qty="0"),
            venue_order(cid=TAGGED, status="filled",
                        filled_qty="0.001", fees="0.01")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(TAGGED, state["pending"])
        self.assertEqual(state["intents_done"], [])
        self.assertEqual(state["cum_fees_usd"], 0)
        self.assertEqual(state["fills"], 0)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertEqual(self.opens(), [])


class TestCidTypeConfusionTerminal(Base):
    CID_TYPES = ([OTHER_BIND_CID], 12345, None, True,
                 {"cid": OTHER_BIND_CID}, 1.5)

    def test_engine_semua_tipe_status_terminal_halt(self):
        for cid in self.CID_TYPES:
            for status in ("cancelled", "expired", "filled",
                           "rejected"):
                self.setUp()
                row = bind_row(
                    status=status,
                    filled_qty="0.0001" if status == "filled"
                    else "0")
                row["client_order_id"] = cid
                self.transport.orders_list = [
                    bind_row(cid=RECEIPT_CID), row]
                self.engine.tick(OPEN_T)
                state = load_state(self.cfg.state_file, COMMIT8)
                self.assertEqual(self.opens(), [], (cid, status))
                self.assertIn("bukan string", state["halted"] or "",
                              (cid, status))

    def test_engine_cid_hilang_terminal_halt(self):
        row = bind_row(status="cancelled")
        del row["client_order_id"]
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID), row]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bukan string", state["halted"] or "")

    def test_flatten_tetap_jalan_cid_type_confusion(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        row = bind_row(status="cancelled")
        row["client_order_id"] = [OTHER_BIND_CID]
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID), row]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_preflight_pra_dan_sesudah_bound_tidak_ok(self):
        for cid in self.CID_TYPES:
            row = bind_row(status="cancelled")
            row["client_order_id"] = cid
            self.setUp()
            self.transport.orders_list = [row]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=None,
                                   expected_agent_id=None)
            self.assertFalse(report["ok"], (cid, report))
            self.assertTrue(
                any("bukan string" in p for p in report["problems"]),
                (cid, report))
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID), row]
            report = preflight_all(
                self.transport, MockFeed(), bind_cid=RECEIPT_CID,
                expected_agent_id=SYNTH_AGENT_ID)
            self.assertFalse(report["ok"], (cid, report))
            self.assertTrue(
                any("bukan string" in p for p in report["problems"]),
                (cid, report))

    def test_kontrol_cid_string_terminal_asing_jalan(self):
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

    def test_nonterminal_cid_list_perp_flatten_tetap_blokir(self):
        # Perilaku lama dipertahankan: order hidup perp cid bukan
        # string = isi tak terbukti + blokir flatten simbol itu.
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid=["asing-1"], status="accepted")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertTrue(state["halted"])


if __name__ == "__main__":
    unittest.main()
