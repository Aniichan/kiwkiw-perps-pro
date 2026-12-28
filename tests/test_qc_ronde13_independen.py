"""QC independen ronde13 (bukan builder). Mock, nol jaringan/order.

Varian Mn/Me beda dari builder (U+0300/U+064B/U+0E31/U+20E5 Mn,
U+20DE/U+20E2/U+A670 Me), posisi sisip awal/tengah/akhir +
mf1:/tagged/receipt, status terminal/non-terminal, preflight
pra/sesudah bound, bind mock (termasuk baris kedua + status
terminal), kontrol polos, flatten. Mc dinilai P2 terpisah di
laporan QC: spacing mark berglyph terlihat, diperlakukan sama
cid asing terlihat (tag tidak naik, mf1:...<Mc> tetap near-miss
halt); perilaku operator<Mc>-1 tidak dikunci tes ini agar
hardening Mc kelak tidak ditahan karakterisasi.
Probe penuh QC: 2525 cek 0 gagal (matriks lengkap di laporan).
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
                        cid_is_bind_near_miss, cid_normalized)
from bot.state import load_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde7 import ACC
from tests.test_qc_ronde9 import bind_row

RECEIPT = BIND_ORDER["client_order_id"]
TAGGED = f"mf1.{COMMIT8}.1"
MARKS = ("\u0300", "\u064b", "\u0e31", "\u20e5",
         "\u20de", "\u20e2", "\ua670")
MC = ("\u093e", "\u302e", "\U0001d165", "\ua9c0", "\U00016ff0")


def variants(mark):
    return [mark, mark + "operator-1", "oper" + mark + "ator-1",
            "operator-1" + mark, "mf1" + mark + ":" + "b" * 40,
            "mf1:" + "b" * 20 + mark + "b" * 20,
            "mf1:" + "b" * 40 + mark, TAGGED + mark,
            "mf1." + COMMIT8 + mark + ".1",
            RECEIPT + mark, RECEIPT[:10] + mark + RECEIPT[10:]]


class TestSweepIndependen(unittest.TestCase):
    def test_sweep_mn_me_dan_mc(self):
        mnme = [cp for cp in range(0x110000)
                if unicodedata.category(chr(cp)) in ("Mn", "Me")]
        self.assertEqual(len(mnme), 1998)
        self.assertEqual(
            [cp for cp in mnme
             if not cid_invisible_codepoints(chr(cp))
             or cid_normalized(chr(cp))], [])
        mc = [cp for cp in range(0x110000)
              if unicodedata.category(chr(cp)) == "Mc"]
        self.assertEqual(len(mc), 452)
        # P2: Mc tidak terflag, tapi tidak pernah kosong sesudah
        # normalisasi (bukan cid tak terlihat).
        self.assertTrue(all(cid_normalized(chr(cp)) for cp in mc))
        for mark in MC:
            self.assertEqual(unicodedata.category(mark), "Mc")
            # Mc sesudah awalan mf1: tetap near-miss bind.
            self.assertTrue(cid_is_bind_near_miss(
                "mf1:" + "b" * 40 + mark))


class TestEngineIndependen(Base):
    def _case(self, cid, status, shape):
        self.setUp()
        fq = "0.0005" if "partial" in status else "0"
        row = bind_row(cid=cid, status=status, filled_qty=fq) \
            if shape == "bind" else venue_order(
                cid=cid, status=status, filled_qty=fq)
        self.transport.orders_list = [bind_row(cid=RECEIPT), row]
        self.engine.tick(OPEN_T)
        return load_state(self.cfg.state_file, COMMIT8)

    def test_mn_me_semua_posisi_status_halt(self):
        for mark in MARKS:
            self.assertIn(unicodedata.category(mark), ("Mn", "Me"))
            for cid in variants(mark):
                self.assertTrue(cid_invisible_codepoints(cid),
                                repr(cid))
                for status in ("cancelled", "canceled", "expired",
                               "filled", "rejected"):
                    state = self._case(cid, status, "bind")
                    self.assertEqual(self.opens(), [],
                                     (repr(cid), status))
                    self.assertTrue(state["halted"],
                                    (repr(cid), status))
                    self.assertEqual(state["tagged_accepted"], 0,
                                     (repr(cid), status))
                state = self._case(cid, "cancelled", "venue")
                self.assertEqual(self.opens(), [], repr(cid))
                self.assertTrue(state["halted"], repr(cid))
                for status in ("accepted", "partially_filled",
                               "mystery"):
                    state = self._case(cid, status, "venue")
                    self.assertEqual(self.opens(), [],
                                     (repr(cid), status))
                    self.assertTrue(state["halted"],
                                    (repr(cid), status))
                    self.assertEqual(state["tagged_accepted"], 0,
                                     (repr(cid), status))

    def test_mc_tagged_tidak_naik_dan_bind_suffix_halt(self):
        for mark in MC:
            state = self._case(TAGGED + mark, "cancelled", "venue")
            self.assertEqual(state["tagged_accepted"], 0, repr(mark))
            state = self._case("mf1:" + "b" * 40 + mark,
                               "cancelled", "bind")
            self.assertEqual(self.opens(), [], repr(mark))
            self.assertTrue(state["halted"], repr(mark))

    def test_flatten_dan_kontrol_polos(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [
            bind_row(cid=RECEIPT),
            venue_order(cid="operator\u0300-1", status="cancelled",
                        filled_qty="0")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)
        self.setUp()
        self.transport.orders_list = [
            bind_row(cid=RECEIPT),
            venue_order(cid="operator-1", status="cancelled",
                        filled_qty="0"),
            venue_order(cid=TAGGED, status="cancelled",
                        filled_qty="0")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(self.opens()), 2)
        self.assertFalse(state["halted"])
        self.assertEqual(state["tagged_accepted"], 1)


class TestPreflightBindIndependen(Base):
    def _preflight(self, cid, status, shape, bound):
        self.setUp()
        row = bind_row(cid=cid, status=status) if shape == "bind" \
            else venue_order(cid=cid, status=status, filled_qty="0")
        self.transport.orders_list = \
            [bind_row(cid=RECEIPT), row] if bound else [row]
        return preflight_all(
            self.transport, MockFeed(),
            bind_cid=RECEIPT if bound else None,
            expected_agent_id=SYNTH_AGENT_ID if bound else None)

    def _bind(self, rows):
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
                    return rows

                def place_order(self, payload):
                    placed.append(payload)
                    return bind_ack(payload)
            rc = bind_live(
                SimpleNamespace(live=True, repo_root=root,
                                handle=HANDLE),
                T(), ACC, SYNTH_AGENT_ID)
            return rc, placed, (root / "bind-journal.json").exists()

    def test_mn_me_preflight_dan_bind_stop(self):
        for mark in MARKS:
            for cid in variants(mark):
                for bound in (False, True):
                    self.assertFalse(
                        self._preflight(cid, "cancelled", "bind",
                                        bound)["ok"],
                        (repr(cid), bound))
                    self.assertFalse(
                        self._preflight(cid, "accepted", "venue",
                                        bound)["ok"],
                        (repr(cid), bound))
                for status in ("accepted", "cancelled", "filled",
                               "mystery"):
                    rc, placed, journal = self._bind(
                        [{"client_order_id": cid, "status": status}])
                    self.assertNotEqual(rc, 0, (repr(cid), status))
                    self.assertEqual(placed, [], (repr(cid), status))
                    self.assertFalse(journal, (repr(cid), status))
                rc, placed, _journal = self._bind([
                    {"client_order_id": "operator-1",
                     "status": "cancelled"},
                    {"client_order_id": cid, "status": "cancelled"}])
                self.assertNotEqual(rc, 0, repr(cid))
                self.assertEqual(placed, [], repr(cid))

    def test_kontrol_polos_preflight_dan_bind(self):
        self.assertTrue(self._preflight(
            "operator-1", "cancelled", "venue", True)["ok"])
        rc, placed, _journal = self._bind(
            [{"client_order_id": "operator-1",
              "status": "cancelled"}])
        self.assertEqual(rc, 0)
        self.assertEqual(len(placed), 1)


if __name__ == "__main__":
    unittest.main()
