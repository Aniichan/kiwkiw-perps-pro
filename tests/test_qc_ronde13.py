"""Regresi builder ronde13 atas temuan QC ronde12. Mock, nol jaringan.

QC ronde12 (probe hostile 832 cek, 18 gagal): combining mark
Mn/Me TERSISIP di cid terminal masih lolos (opens=2), termasuk
cid tagged sendiri + combining; bind mock rc0 placed=1. Akar:
cid_normalized membuang Mn/Me (combining-only kosong + near-miss
mf1: tertangkap), tapi cid_invisible_codepoints di bot/config.py
belum memasukkan Mn/Me umum, jadi cid ternormalisasi tidak kosong
dan bukan mf1: (mis. operator<U+0301>-1) dianggap polos sah.
Fix akar bersama: kategori Mn/Me masuk daftar invisible cid,
semua jalur pemakai helper (engine terminal/non-terminal,
preflight venue, scripts/bind.py) vonis sama. Kontrol cid polos
tetap jalan, flatten qty-exact tetap jalan.
Builder tidak mensertifikasi sendiri: QC independen wajib ulang.
Nol order/bind/submit/commit: transport mock semua.
"""
import json
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import (HANDLE, cid_invisible_codepoints,
                        cid_normalized)
from bot.state import load_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde7 import ACC
from tests.test_qc_ronde9 import bind_row

RECEIPT_CID = BIND_ORDER["client_order_id"]
# Wakil Mn (U+0301 acute, U+20D0 harpoon, U+FE20 ligature half)
# dan Me (U+20DD enclosing circle, U+0488 Cyrillic enclosing).
MARKS = ("\u0301", "\u20d0", "\ufe20", "\u20dd", "\u0488")
TAGGED = f"mf1.{COMMIT8}.1"
# Cid tersisip combining: asing polos, tagged sendiri (awal/
# tengah/akhir), receipt bind + combining, bind lain + combining.
BAD_CIDS = []
for _m in MARKS:
    BAD_CIDS += [
        "operator" + _m + "-1",
        _m + "operator-1",
        "operator-1" + _m,
        TAGGED + _m,
        "mf1." + COMMIT8 + _m + ".1",
        "mf1" + _m + f".{COMMIT8}.1",
        RECEIPT_CID + _m,
        "mf1:" + "b" * 20 + _m + "b" * 20,
    ]


class TestSweepCombiningMnMe(unittest.TestCase):
    def test_semua_codepoint_mn_me_terdeteksi(self):
        # Sweep seluruh codepoint Mn+Me (bukan wakil saja):
        # semuanya wajib terdeteksi invisible + hilang di
        # normalisasi, tersisip di cid polos pun terdeteksi.
        lolos = [cp for cp in range(0x110000)
                 if unicodedata.category(chr(cp)) in ("Mn", "Me")
                 and (not cid_invisible_codepoints(chr(cp))
                      or cid_normalized(chr(cp))
                      or not cid_invisible_codepoints(
                          "operator" + chr(cp) + "-1"))]
        self.assertEqual(lolos, [])
        for mark in MARKS:
            self.assertIn(unicodedata.category(mark), ("Mn", "Me"))
            self.assertEqual(
                cid_invisible_codepoints("operator" + mark + "-1"),
                [f"U+{ord(mark):04X}"])

    def test_kontrol_cid_polos_tidak_terdeteksi(self):
        for cid in ("operator-1", TAGGED, RECEIPT_CID,
                    "abc_DEF.9", "caf\u00e9-1"):
            self.assertEqual(cid_invisible_codepoints(cid), [], cid)


class TestEngineCombining(Base):
    def test_terminal_semua_cid_status_halt(self):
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
                self.assertTrue(state["halted"],
                                (repr(cid), status))
                self.assertEqual(state["tagged_accepted"], 0,
                                 (repr(cid), status))
                self.assertEqual(state["fills"], 0,
                                 (repr(cid), status))

    def test_terminal_perp_shaped_juga_halt(self):
        for cid in BAD_CIDS:
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID),
                venue_order(cid=cid, status="cancelled",
                            filled_qty="0")]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], repr(cid))
            state = load_state(self.cfg.state_file, COMMIT8)
            # Receipt/bind + combining halt sebagai bind mf1: lain
            # (near-miss ternormalisasi) sebelum cabang invisible;
            # dua-duanya STOP entry, bukan lolos.
            self.assertTrue(
                "kosong/whitespace/invisible" in
                (state["halted"] or "")
                or "bind mf1: lain" in (state["halted"] or ""),
                (repr(cid), state["halted"]))
            self.assertEqual(state["tagged_accepted"], 0, repr(cid))

    def test_nonterminal_halt(self):
        for cid in BAD_CIDS:
            for status in ("accepted", "open", "pending", "new",
                           "working", "partially_filled", "partial",
                           "mystery"):
                self.setUp()
                fq = "0.0005" if "partial" in status else "0"
                self.transport.orders_list = [
                    bind_row(cid=RECEIPT_CID),
                    venue_order(cid=cid, status=status,
                                filled_qty=fq)]
                self.engine.tick(OPEN_T)
                self.assertEqual(self.opens(), [],
                                 (repr(cid), status))
                state = load_state(self.cfg.state_file, COMMIT8)
                self.assertTrue(state["halted"],
                                (repr(cid), status))
                self.assertEqual(state["tagged_accepted"], 0,
                                 (repr(cid), status))

    def test_flatten_tetap_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid="operator\u0301-1", status="cancelled",
                        filled_qty="0")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_kontrol_cid_polos_terminal_jalan(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid="operator-1", status="cancelled",
                        filled_qty="0"),
            venue_order(cid=TAGGED, status="cancelled",
                        filled_qty="0")]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertFalse(state["halted"])
        self.assertEqual(state["tagged_accepted"], 1)


class TestPreflightCombining(Base):
    def test_terminal_pra_dan_sesudah_bound_tidak_ok(self):
        for cid in BAD_CIDS:
            row = bind_row(cid=cid, status="cancelled")
            self.setUp()
            self.transport.orders_list = [row]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=None,
                                   expected_agent_id=None)
            self.assertFalse(report["ok"], (repr(cid), report))
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID), row]
            report = preflight_all(
                self.transport, MockFeed(), bind_cid=RECEIPT_CID,
                expected_agent_id=SYNTH_AGENT_ID)
            self.assertFalse(report["ok"], (repr(cid), report))

    def test_nonterminal_pra_dan_sesudah_bound_tidak_ok(self):
        for cid in BAD_CIDS:
            row = venue_order(cid=cid, status="accepted",
                              filled_qty="0")
            self.setUp()
            self.transport.orders_list = [row]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=None,
                                   expected_agent_id=None)
            self.assertFalse(report["ok"], (repr(cid), report))
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID), row]
            report = preflight_all(
                self.transport, MockFeed(), bind_cid=RECEIPT_CID,
                expected_agent_id=SYNTH_AGENT_ID)
            self.assertFalse(report["ok"], (repr(cid), report))
            self.assertTrue(
                any("invisible" in p or "bind mf1: lain" in p
                    for p in report["problems"]),
                (repr(cid), report))

    def test_kontrol_cid_polos_preflight_ok(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            venue_order(cid="operator-1", status="cancelled",
                        filled_qty="0")]
        report = preflight_all(
            self.transport, MockFeed(), bind_cid=RECEIPT_CID,
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertTrue(report["ok"], report)


class TestBindMockCombining(unittest.TestCase):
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

    def test_existing_combining_stop_nol_order_kedua(self):
        for cid in BAD_CIDS:
            rc, placed, journal = self._run(cid)
            self.assertNotEqual(rc, 0, repr(cid))
            self.assertEqual(placed, [], repr(cid))
            self.assertFalse(journal, repr(cid))

    def test_kontrol_cid_polos_tetap_boleh(self):
        rc, placed, _journal = self._run("operator-1")
        self.assertEqual(rc, 0)
        self.assertEqual(len(placed), 1)


if __name__ == "__main__":
    unittest.main()
