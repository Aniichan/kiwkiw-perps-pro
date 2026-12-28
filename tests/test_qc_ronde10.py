"""Regresi builder ronde10 atas 2 P0 QC independen ronde9. Mock.

P0-A bind mf1: lain terminal (cancelled/expired/filled/canceled,
     termasuk invisible) tidak halt entry + preflight pra-bind
     lolos. Fix: bind lain status apa pun (rejected/mystery/hilang
     ikut) halt entry engine + preflight tidak ok pra/sesudah
     bound; bind receipt sendiri tidak resting persis halt;
     flatten qty-exact tetap jalan.
P0-B tagged agent persis tapi metadata/identitas asing tetap
     menaikkan tagged_accepted. Fix: identitas lengkap wajib
     (race persis + qty/filled_qty konsisten + nol field asing +
     metadata 9 hadir sah terminal/partial), dinilai per baris
     mentah; selain itu tidak naik + halt.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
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
from tests.test_qc_ronde9 import OTHER_BIND_CID, bind_row

RECEIPT_CID = BIND_ORDER["client_order_id"]
TAGGED = f"mf1.{COMMIT8}.1"


class TestBindLainTerminal(Base):
    def test_bind_lain_semua_status_halt_entry(self):
        for status in ("cancelled", "expired", "filled", "canceled",
                       "rejected", "mystery", "CANCELLED", ""):
            self.setUp()
            row = bind_row(status=status,
                           filled_qty="0.0001"
                           if status == "filled" else "0")
            if status == "":
                del row["status"]
            self.transport.orders_list = [row]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], status)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("bind mf1: lain", state["halted"] or "",
                          status)

    def test_bind_lain_terminal_near_miss_halt(self):
        for cid in ("\u2060" + OTHER_BIND_CID, "MF1:" + "b" * 40,
                    " " + OTHER_BIND_CID,
                    "\uff4d\uff46\uff11\uff1a" + "b" * 40,
                    "mf1\u0301:" + "b" * 40):
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=cid, status="expired")]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], repr(cid))
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertTrue(state["halted"], repr(cid))

    def test_bind_receipt_terminal_halt_entry(self):
        for status, fq in (("cancelled", "0"), ("expired", "0"),
                           ("filled", "0.0001"), ("rejected", "0")):
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID, status=status,
                         filled_qty=fq)]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], status)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("bind receipt", state["halted"] or "",
                          status)

    def test_bind_lain_terminal_flatten_tetap_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [bind_row(status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")

    def test_preflight_bind_lain_terminal_pra_dan_sesudah_bound(self):
        for bind_cid in (None, RECEIPT_CID):
            for status in ("cancelled", "expired", "filled",
                           "rejected"):
                self.setUp()
                orders = [bind_row(
                    status=status,
                    filled_qty="0.0001" if status == "filled"
                    else "0")]
                if bind_cid:
                    orders.insert(0, bind_row(cid=bind_cid))
                self.transport.orders_list = orders
                report = preflight_all(
                    self.transport, MockFeed(), bind_cid=bind_cid,
                    expected_agent_id=SYNTH_AGENT_ID
                    if bind_cid else None)
                self.assertFalse(report["ok"],
                                 (bind_cid, status, report))
                self.assertTrue(
                    any("bind mf1: lain" in p
                        for p in report["problems"]),
                    (bind_cid, status, report))

    def test_preflight_pra_bind_terminal_asing_sah_kontrol(self):
        # Order terminal bukan bind di venue pra-bind bukan masalah.
        self.transport.orders_list = [venue_order(
            cid="operator-1", status="cancelled", filled_qty="0")]
        report = preflight_all(self.transport, MockFeed(),
                               bind_cid=None, expected_agent_id=None)
        self.assertTrue(report["ok"], report)


class TestTaggedIdentitasLengkap(Base):
    def _run(self, order):
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        return load_state(self.cfg.state_file, COMMIT8)

    def _tagged(self, status="cancelled", **over):
        order = venue_order(cid=TAGGED, status=status,
                            filled_qty="0")
        order.update(over)
        return order

    def test_tagged_terminal_metadata_hilang_per_field(self):
        for key in ("id", "seq", "event_seq", "accepted_at",
                    "updated_at", "order_class", "extended_hours",
                    "fees", "agent_id"):
            self.setUp()
            order = self._tagged()
            del order[key]
            state = self._run(order)
            self.assertEqual(state["tagged_accepted"], 0, key)
            self.assertTrue(state["halted"], key)
            self.assertEqual(self.opens(), [], key)

    def test_tagged_terminal_identitas_asing_varian(self):
        cases = [
            self._tagged(leverage="20"),
            self._tagged(limit_price="1"),
            self._tagged(notional="100"),
            self._tagged(quantity="0.001"),
            self._tagged(filled_quantity="0"),
            self._tagged(foo="x"),
            self._tagged(symbol="SOL-USD"),
            self._tagged(symbol=" btc-perp.hyperliquid "),
            self._tagged(asset_class="spot"),
            self._tagged(type="limit"),
            self._tagged(time_in_force="day"),
            self._tagged(side="sell"),  # effect open + sell
            self._tagged(position_effect="close"),  # close + buy
            self._tagged(qty="0"),
            self._tagged(qty="-1"),
            self._tagged(qty=True),
            self._tagged(qty="sampah"),
            self._tagged(filled_qty="9"),
            self._tagged(filled_qty="0.001"),  # cancelled penuh
            self._tagged(filled_qty="-0.1"),
            self._tagged(filled_qty=True),
            self._tagged(fees="0.01"),  # fq 0 tapi fees nonzero
            self._tagged(fees="-5"),
            self._tagged(extended_hours=True),
            self._tagged(order_class="bracket"),
            self._tagged(id="x"),
            self._tagged(seq=0),
            self._tagged(event_seq="7"),
            self._tagged(accepted_at="kemarin"),
            self._tagged(status="mystery"),
            self._tagged(status="filled", filled_qty="0"),
            self._tagged(status="filled", filled_qty="0.0005"),
            self._tagged(status="expired", filled_qty="0.001"),
            self._tagged(status="rejected", filled_qty="0.001"),
        ]
        hilang_fq = self._tagged()
        del hilang_fq["filled_qty"]
        cases.append(hilang_fq)
        hilang_status = self._tagged()
        del hilang_status["status"]
        cases.append(hilang_status)
        for order in cases:
            self.setUp()
            state = self._run(order)
            self.assertEqual(state["tagged_accepted"], 0, order)
            self.assertEqual(state["fills"], 0, order)
            self.assertTrue(state["halted"], order)
            self.assertEqual(self.opens(), [], order)

    def test_tagged_baris_asing_tidak_ditutupi_dedupe(self):
        bersih = self._tagged()
        asing = self._tagged(foo="x")
        for orders in ([bersih, asing], [asing, bersih]):
            self.setUp()
            self.transport.orders_list = orders
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["tagged_accepted"], 0, orders)
            self.assertTrue(state["halted"], orders)
            self.assertEqual(self.opens(), [], orders)

    def test_tagged_nonterminal_identitas_asing_tidak_naik(self):
        for over in ({"leverage": "20"}, {"symbol": "SOL-USD"},
                     {"qty": "sampah"}, {"filled_qty": "0.001"},
                     {"fees": "1"}):
            self.setUp()
            state = self._run(self._tagged(status="accepted",
                                           **over))
            self.assertEqual(state["tagged_accepted"], 0, over)
            self.assertTrue(state["halted"], over)
            self.assertEqual(self.opens(), [], over)

    def test_kontrol_tagged_lengkap_tetap_terhitung(self):
        # Cancelled lengkap + bind receipt resting: jalan.
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID), self._tagged()]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])
        self.assertEqual(len(self.opens()), 2)
        # Rejected lengkap: tidak terhitung, tidak halt.
        self.setUp()
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            self._tagged(status="rejected")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertFalse(state["halted"])
        # Cancelled partial lengkap (fq<qty, fees nyata): terhitung.
        self.setUp()
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            self._tagged(filled_qty="0.0005", fees="0.01")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])


if __name__ == "__main__":
    unittest.main()
