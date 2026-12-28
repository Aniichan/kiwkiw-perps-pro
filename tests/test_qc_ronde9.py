"""Regresi builder ronde9 atas 3 P0 QC ronde8. Mock, nol jaringan.

P0-1 cid invisible Unicode (U+2060 dkk) lolos bind kedua: near-miss
     bind semua invisible/format/control ditolak, bukan hanya
     whitespace/zero-width lama.
P0-2 bind mf1: lain resting tidak menghentikan entry di engine:
     tick live halt entry bila ada bind mf1: resting selain cid
     receipt persis (flatten qty-exact tetap jalan).
P0-3 tagged terminal agent asing menaikkan tagged_accepted: hanya
     agent_id persis receipt/expected yang terhitung, asing/hilang
     tidak naik + halt.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
"""
import json
import sys
import tempfile
import unicodedata
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import (HANDLE, cid_invisible_codepoints,
                        cid_is_bind_near_miss, cid_normalized)
from bot.engine import Engine
from bot.state import load_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, ORDER_METADATA, \
    SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde7 import ACC, FOREIGN

OTHER_BIND_CID = "mf1:" + "b" * 40
INVISIBLE = ("\u2060", "\u2061", "\u2064", "\u180e", "\u00ad",
             "\u061c", "\u200e", "\u200f", "\u202a", "\u202e",
             "\u2066", "\u2069", "\ufe0f", "\u034f", "\u17b4",
             "\u2800", "\u3164", "\uffa0", "\x00", "\x1f", "\x7f",
             "\x85", "\u2028", "\u2029")


def bind_row(cid=OTHER_BIND_CID, status="accepted", **over):
    row = {**BIND_ORDER, "client_order_id": cid, "status": status,
           "filled_qty": "0", **ORDER_METADATA}
    row.update(over)
    return row


class TestBindCidInvisible(unittest.TestCase):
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

    def test_invisible_only_dan_near_miss_stop_nol_order_kedua(self):
        cids = []
        for ch in INVISIBLE:
            cids += [ch, ch + "mf1:" + "a" * 40,
                     "mf1" + ch + ":" + "a" * 40,
                     "mf1:" + ch + "a" * 40,
                     "operator" + ch + "-1"]
        # Fullwidth/compatibility + combining near-miss mf1: juga.
        cids += ["\uff4d\uff46\uff11\uff1a" + "a" * 40,
                 "m\u0301f1:" + "a" * 40]
        for cid in cids:
            rc, placed, journal = self._run(cid)
            self.assertNotEqual(rc, 0, repr(cid))
            self.assertEqual(placed, [], repr(cid))
            self.assertFalse(journal, repr(cid))

    def test_cid_asing_sah_tetap_boleh_kontrol(self):
        rc, placed, _journal = self._run("operator-1")
        self.assertEqual(rc, 0)
        self.assertEqual(len(placed), 1)


class TestEngineBindLainResting(Base):
    def test_bind_lain_resting_sempurna_halt_entry(self):
        for status in ("accepted", "open", "pending", "new",
                       "working", "partially_filled", "partial",
                       "mystery"):
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=BIND_ORDER["client_order_id"]),
                bind_row(status=status)]
            result = self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], status)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("bind mf1: lain", state["halted"] or "",
                          status)
            self.assertIn("bind mf1: lain", result.blocked or "",
                          status)

    def test_bind_lain_plus_bind_receipt_persis_tetap_halt(self):
        self.transport.orders_list = [
            bind_row(cid=BIND_ORDER["client_order_id"]), bind_row()]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")

    def test_bind_near_miss_invisible_kapital_spasi_halt_entry(self):
        for cid in ("\u2060" + OTHER_BIND_CID,
                    "mf1\u2060:" + "b" * 40,
                    "MF1:" + "b" * 40, " " + OTHER_BIND_CID,
                    "\u00ad" + OTHER_BIND_CID):
            self.setUp()
            self.transport.orders_list = [bind_row(cid=cid)]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], repr(cid))
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertTrue(state["halted"], repr(cid))

    def test_bind_receipt_persis_kontrol_entry_jalan(self):
        self.transport.orders_list = [
            bind_row(cid=BIND_ORDER["client_order_id"])]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertFalse(state["halted"])

    def test_bind_lain_flatten_qty_exact_tetap_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [bind_row()]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")


class TestTaggedAgentAsing(Base):
    def _tagged(self, status, n=1, **over):
        fq = "0.001" if status == "filled" else "0"
        return venue_order(cid=f"mf1.{COMMIT8}.{n}", status=status,
                           filled_qty=fq, **over)

    def test_tagged_terminal_asing_hilang_tidak_naik_halt(self):
        for status in ("filled", "cancelled", "expired", "rejected"):
            for agent in (FOREIGN, None):
                self.setUp()
                order = self._tagged(status)
                if agent is None:
                    del order["agent_id"]
                else:
                    order["agent_id"] = agent
                self.transport.orders_list = [order]
                self.engine.tick(OPEN_T)
                state = load_state(self.cfg.state_file, COMMIT8)
                self.assertEqual(state["tagged_accepted"], 0,
                                 (status, agent))
                self.assertEqual(state["fills"], 0, (status, agent))
                self.assertIn("agent_id", state["halted"] or "",
                              (status, agent))
                self.assertEqual(self.opens(), [], (status, agent))

    def test_tagged_nonterminal_asing_tidak_naik_halt(self):
        self.transport.orders_list = [
            self._tagged("accepted", agent_id=FOREIGN)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])

    def test_campuran_persis_dan_asing_hanya_persis_terhitung(self):
        self.transport.orders_list = [
            self._tagged("cancelled", n=1),
            self._tagged("cancelled", n=2, agent_id=FOREIGN)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertIn("agent_id", state["halted"] or "")
        self.assertEqual(self.opens(), [])

    def test_tagged_persis_receipt_kontrol_terhitung(self):
        self.transport.orders_list = [
            bind_row(cid=BIND_ORDER["client_order_id"]),
            self._tagged("cancelled")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])

    def test_tanpa_expected_tagged_tidak_terhitung_halt(self):
        cfg = replace(self.cfg, live=False, agent_id=None)
        self.transport.orders_list = [self._tagged("cancelled")]
        Engine(cfg, self.transport, MockFeed()).tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertIn("expected agent", state["halted"] or "")
        self.assertEqual(self.transport.sent, [])


class TestCidNormalizationSweep(unittest.TestCase):
    def test_semua_kategori_invisible_terdeteksi(self):
        # Sweep seluruh codepoint: Cc/Cf/Zl/Zp/Zs/Cn/Co/Cs wajib
        # terdeteksi invisible. Near-miss mf1: diuji per wakil
        # kategori + daftar INVISIBLE (sweep near-miss penuh
        # 800rb+ codepoint terlalu berat RAM/CPU suite).
        lolos = [cp for cp in range(0x110000)
                 if unicodedata.category(chr(cp)) in (
                     "Cc", "Cf", "Zl", "Zp", "Zs", "Cn", "Co", "Cs")
                 and not cid_invisible_codepoints(chr(cp))]
        self.assertEqual(lolos, [])
        wakil = INVISIBLE + ("\u0378", "\ue000", "\ud800")
        for ch in wakil:
            self.assertTrue(cid_invisible_codepoints(ch), repr(ch))
            self.assertTrue(cid_is_bind_near_miss(
                ch + "mf1:" + "a" * 40), repr(ch))
            self.assertEqual(cid_normalized(ch), "", repr(ch))

    def test_cid_polos_tidak_terdeteksi_kontrol(self):
        for cid in ("operator-1", "mf1.abcd1234.1", "abc_DEF.9"):
            self.assertEqual(cid_invisible_codepoints(cid), [], cid)
            self.assertFalse(cid_is_bind_near_miss(cid), cid)


class TestPreflightBindLainInvisible(Base):
    def test_preflight_bind_lain_invisible_tidak_ok(self):
        self.transport.orders_list = [
            bind_row(cid=BIND_ORDER["client_order_id"]),
            bind_row(cid="\u2060" + OTHER_BIND_CID)]
        report = preflight_all(
            self.transport, MockFeed(),
            bind_cid=BIND_ORDER["client_order_id"],
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertFalse(report["ok"], report)
        self.assertTrue(any("bind mf1: lain" in p
                            or "invisible" in p
                            for p in report["problems"]), report)


if __name__ == "__main__":
    unittest.main()
