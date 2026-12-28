"""QC independen ronde9 (bukan builder). Mock, nol jaringan/order.

Serang ulang 3 P0 builder dengan varian baru:
P0-1 cid invisible: Mn/Me combining + fullwidth + circled near-miss
     mf1: resting wajib halt; agent_id varian invisible/kapital/
     spasi/tipe asing wajib tagged 0 + halt.
Celah baru sekelas yang QC temukan (ekspektasi fail-closed):
A. Bind mf1: LAIN terminal (cancelled/expired/filled/canceled,
   termasuk invisible) di engine TIDAK halt: opens jalan. Bukti
   dobel bind pernah accepted; bind_live + preflight (bind_cid
   terisi) menolak status apa pun, engine + preflight pra-bind
   meloloskan terminal. Wajib halt entry + preflight tidak ok.
B. Tagged terminal agent PERSIS tapi identitas tak lengkap/asing
   (metadata 9 hilang, field leverage/id/fees asing, simbol/asset
   asing, filled_qty>qty, qty sampah, status asing/hilang) tetap
   menaikkan tagged_accepted tanpa halt: numerator kontaminasi
   sekelas P0-3, hanya agent_id yang dicek. Wajib tidak naik+halt.
Kontrol sah tetap jalan (bind receipt resting, tagged cancelled
identitas lengkap agent persis).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.state import load_state
from bot.venue import preflight_all
from tests.test_hostile_qc import COMMIT8, OPEN_T, SYNTH_AGENT, Base, \
    MockFeed
from tests.test_qc_ronde2 import BIND_ORDER
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde9 import OTHER_BIND_CID, bind_row


class TestSerangUlangP0(Base):
    def test_bind_lain_resting_near_miss_baru_halt(self):
        for cid in ("mf1\u0301:" + "b" * 40, "mf1\u20d0:" + "b" * 40,
                    "\uff4d\uff46\uff11\uff1a" + "b" * 40,
                    "mf1:\u0301" + "b" * 40,
                    "\u24dcf1:" + "b" * 40):
            self.setUp()
            self.transport.orders_list = [bind_row(cid=cid)]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], repr(cid))
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertTrue(state["halted"], repr(cid))

    def test_tagged_agent_varian_asing_tidak_naik_halt(self):
        for agent in (SYNTH_AGENT + "\u2060", SYNTH_AGENT.upper(),
                      " " + SYNTH_AGENT, SYNTH_AGENT + "\u0301",
                      123, True, [SYNTH_AGENT]):
            self.setUp()
            self.transport.orders_list = [venue_order(
                cid=f"mf1.{COMMIT8}.1", status="cancelled",
                filled_qty="0", agent_id=agent)]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["tagged_accepted"], 0, repr(agent))
            self.assertTrue(state["halted"], repr(agent))
            self.assertEqual(self.opens(), [], repr(agent))

    def test_kontrol_sah_tetap_jalan(self):
        self.transport.orders_list = [
            bind_row(cid=BIND_ORDER["client_order_id"]),
            venue_order(cid=f"mf1.{COMMIT8}.1", status="cancelled",
                        filled_qty="0")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])
        self.assertEqual(len(self.opens()), 2)


class TestCelahBindLainTerminal(Base):
    def test_bind_lain_terminal_halt_entry(self):
        for status in ("cancelled", "expired", "filled", "canceled"):
            self.setUp()
            self.transport.orders_list = [bind_row(
                status=status,
                filled_qty="0.0001" if status == "filled" else "0")]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], status)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertTrue(state["halted"], status)

    def test_bind_lain_invisible_terminal_dan_plus_receipt_halt(self):
        for orders in (
                [bind_row(cid="\u2060" + OTHER_BIND_CID,
                          status="cancelled")],
                [bind_row(cid=BIND_ORDER["client_order_id"]),
                 bind_row(status="cancelled")]):
            self.setUp()
            self.transport.orders_list = orders
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [])
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertTrue(state["halted"])

    def test_preflight_pra_bind_bind_lain_terminal_tidak_ok(self):
        for cid in (OTHER_BIND_CID, "\u2060" + OTHER_BIND_CID):
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=cid, status="cancelled")]
            report = preflight_all(
                self.transport, MockFeed(), bind_cid=None,
                expected_agent_id=None)
            self.assertFalse(report["ok"], (repr(cid), report))


class TestCelahTaggedIdentitasTakLengkap(Base):
    def _tagged_cancelled(self, **over):
        order = venue_order(cid=f"mf1.{COMMIT8}.1",
                            status="cancelled", filled_qty="0")
        order.update(over)
        return order

    def test_tagged_terminal_identitas_asing_tidak_naik_halt(self):
        hilang = self._tagged_cancelled()
        for key in ("id", "seq", "event_seq", "accepted_at",
                    "updated_at", "order_class", "extended_hours",
                    "fees"):
            hilang.pop(key, None)
        cases = [
            hilang,
            self._tagged_cancelled(id="x", fees="-5",
                                   leverage="20",
                                   order_class="bracket"),
            self._tagged_cancelled(symbol="SOL-USD",
                                   asset_class="spot"),
            self._tagged_cancelled(filled_qty="9"),
            self._tagged_cancelled(qty="sampah"),
            self._tagged_cancelled(status="mystery"),
            {k: v for k, v in self._tagged_cancelled().items()
             if k != "status"},
        ]
        for order in cases:
            self.setUp()
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["tagged_accepted"], 0, order)
            self.assertTrue(state["halted"], order)
            self.assertEqual(self.opens(), [], order)


if __name__ == "__main__":
    unittest.main()
