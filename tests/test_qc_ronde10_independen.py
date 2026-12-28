"""QC independen ronde10: hostile varian baru P0-A/P0-B + sisa celah.

Mock nol jaringan/order/bind/submit/commit. Tes berlabel SISA adalah
karakterisasi perilaku aktual untuk dinilai QC (bukan sertifikasi):
homoglyph Cyrillic, cid type-confusion terminal, account-error
flatten, signature offline. Sisanya assert fail-closed.
"""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import HANDLE
from bot.state import load_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base, MockFeed, \
    good_position
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import venue_order
from tests.test_qc_ronde7 import ACC, FOREIGN
from tests.test_qc_ronde9 import OTHER_BIND_CID, bind_row

RECEIPT_CID = BIND_ORDER["client_order_id"]
TAGGED = f"mf1.{COMMIT8}.1"
# Cyrillic small em U+043C / Cyrillic i U+0456: visual mf1:, bukan
# ternormalisasi NFKD/casefold ke mf1:.
HOMOGLYPH = ("\u043cf1:" + "b" * 40, "mf\u04561:" + "b" * 40)


class TestP0ABindLainVarian(Base):
    def test_bind_lain_terminal_plus_receipt_persis_halt(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            bind_row(status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")

    def test_bind_receipt_dobel_resting_plus_terminal_halt(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID),
            bind_row(cid=RECEIPT_CID, status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertTrue(state["halted"], state)

    def test_bind_lain_status_spasi_kapital_dan_cid_compat_halt(self):
        cids = [OTHER_BIND_CID, "mf1\uff1a" + "b" * 40,
                "mf\u00b9:" + "b" * 40, "mf\u2460:" + "b" * 40]
        for cid in cids:
            for status in (" Cancelled ", "FILLED ", " Rejected"):
                self.setUp()
                self.transport.orders_list = [bind_row(
                    cid=cid, status=status,
                    filled_qty="0.0001"
                    if status.strip() == "FILLED" else "0")]
                self.engine.tick(OPEN_T)
                self.assertEqual(self.opens(), [], (cid, status))
                state = load_state(self.cfg.state_file, COMMIT8)
                self.assertTrue(state["halted"], (cid, status))

    def test_bind_lain_terminal_tagged_banyak_tetap_halt(self):
        orders = [bind_row(status="expired")] + [
            venue_order(cid=f"mf1.{COMMIT8}.{n}", status="cancelled",
                        filled_qty="0") for n in (1, 2, 3, 4)]
        self.transport.orders_list = orders
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 4)
        self.assertIn("bind mf1: lain", state["halted"] or "")

    def test_preflight_bind_receipt_terminal_sesudah_bound(self):
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID, status="cancelled")]
        report = preflight_all(
            self.transport, MockFeed(), bind_cid=RECEIPT_CID,
            expected_agent_id=SYNTH_AGENT_ID)
        self.assertFalse(report["ok"], report)

    def test_sisa_homoglyph_cyrillic_terminal_untagged_bukan_halt(self):
        # SISA karakterisasi: homoglyph tidak halt, TAPI terhitung
        # untagged denominator (bukan numerator), tagging gate yang
        # menjaga. Kit bind asli selalu cid mf1: persis. Ronde11:
        # bind receipt hadir (absen = halt tersendiri), untagged
        # = bind receipt + homoglyph.
        for cid in HOMOGLYPH:
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID),
                bind_row(cid=cid, status="cancelled")]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["untagged_accepted"], 2, repr(cid))
            self.assertEqual(state["tagged_accepted"], 0, repr(cid))
            self.assertFalse(state["halted"], repr(cid))
            self.assertEqual(len(self.opens()), 2, repr(cid))
            self.setUp()
            self.transport.orders_list = [
                bind_row(cid=cid, status="cancelled")]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=None,
                                   expected_agent_id=None)
            self.assertTrue(report["ok"], (repr(cid), report))

    def test_cid_type_confusion_terminal_halt_ronde11(self):
        # Ronde11 P1 fix (dulu SISA karakterisasi lolos): cid
        # bukan-string (list/int/None) terminal bind-shaped =
        # halt entry engine, untagged denominator tetap terhitung
        # (bind receipt + baris asing), nol open.
        for cid in ([OTHER_BIND_CID], 12345, None):
            self.setUp()
            row = bind_row(status="cancelled")
            row["client_order_id"] = cid
            self.transport.orders_list = [
                bind_row(cid=RECEIPT_CID), row]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["untagged_accepted"], 2, repr(cid))
            self.assertEqual(state["tagged_accepted"], 0, repr(cid))
            self.assertIn("bukan string", state["halted"] or "",
                          repr(cid))
            self.assertEqual(self.opens(), [], repr(cid))


class TestP0BTaggedVarian(Base):
    def _tagged(self, status="cancelled", n=1, **over):
        order = venue_order(cid=f"mf1.{COMMIT8}.{n}", status=status,
                            filled_qty="0")
        order.update(over)
        return order

    def test_tagged_nonterminal_metadata_agent_saja_lalu_terminal(self):
        # Sisa builder: resting metadata 9 tidak dipaksa. Selama
        # hidup entry terblokir klasifikasi; begitu terminal tanpa
        # metadata, tagged jatuh 0 + halt. Numerator sementara tidak
        # bisa dipakai entry.
        order = self._tagged(status="accepted")
        for key in ("id", "seq", "event_seq", "accepted_at",
                    "updated_at", "order_class", "extended_hours",
                    "fees"):
            del order[key]
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertEqual(self.opens(), [])
        order["status"] = "cancelled"
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])

    def test_tagged_nonterminal_filled_qty_hilang_lalu_terminal(self):
        order = self._tagged(status="accepted")
        del order["filled_qty"]
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertEqual(self.opens(), [])
        order["status"] = "expired"
        self.transport.orders_list = [order]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])

    def test_tagged_partial_metadata_hilang_tidak_naik_halt(self):
        for drop in ("seq", "fees", "id"):
            self.setUp()
            order = self._tagged(status="partially_filled",
                                 filled_qty="0.0005", fees="0.01")
            del order[drop]
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["tagged_accepted"], 0, drop)
            self.assertTrue(state["halted"], drop)
            self.assertEqual(self.opens(), [], drop)

    def test_tagged_dobel_persis_sekali_dan_baris_asing_halt(self):
        bersih = self._tagged()
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID), dict(bersih), dict(bersih)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertFalse(state["halted"])
        # Baris kedua cid sama rejected metadata asing: dedupe tidak
        # menutupi, tagged jatuh + halt.
        self.setUp()
        asing = self._tagged(status="rejected", foo="x")
        self.transport.orders_list = [
            bind_row(cid=RECEIPT_CID), bersih, asing]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])

    def test_tagged_accepted_qty_raksasa_entry_tetap_blokir(self):
        self.transport.orders_list = [
            self._tagged(status="accepted", qty="1000")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 1)
        self.assertEqual(self.opens(), [])

    def test_seed_next_n_tagged_asing_halt_persisten(self):
        self.transport.orders_list = [
            self._tagged(n=999999, agent_id=FOREIGN)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertEqual(state["next_n"], 1000000)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])
        # Tick berikut orders bersih: halt persisten, nol entry,
        # next_n tidak mundur (cid tidak dipakai ulang).
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["next_n"], 1000000)
        self.assertTrue(state["halted"])
        self.assertEqual(self.opens(), [])

    def test_tagged_digit_bomb_entry_tahan_flatten_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        bomb = venue_order(cid=f"mf1.{COMMIT8}." + "9" * 5000,
                           status="cancelled", filled_qty="0")
        self.transport.orders_list = [bomb]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)


class TestSisaAccountErrorDanSignature(Base):
    def test_account_error_bind_lain_flatten_saja_state_bersih(self):
        # SISA karakterisasi arsitektur ronde7/8: account ERROR
        # (bukan terbukti asing) reconcile ditahan (state nol
        # kontaminasi, bind lain tidak dinilai), entry nol,
        # flatten qty-exact jalan.
        (self.root / "FLATTEN").write_text("1")
        self.transport.read_fail = {"account"}
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [bind_row(status="cancelled")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["tagged_accepted"], 0)
        self.assertEqual(state["untagged_accepted"], 0)
        self.assertEqual(state["next_n"], 2)  # flatten cid n=1 saja
        self.assertFalse(state["halted"])

    def test_account_error_posisi_short_asing_nol_kiriman(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.read_fail = {"account"}
        self.transport.positions_list = [
            good_position(qty="-0.001"),
            good_position(symbol="SOL-USD")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def _tamper_predicted(self, **receipt_over):
        path = self.root / "PREDICTED.json"
        data = json.loads(path.read_text())
        data["receipt"].update(receipt_over)
        if "client_order_id" in receipt_over:
            data["order"]["client_order_id"] = \
                receipt_over["client_order_id"]
        path.write_text(json.dumps(data))

    def test_sisa_signature_body_hash_tamper_venue_tetap_silang(self):
        # SISA: signature/body_hash tidak diverifikasi offline.
        # Yang menggerbangi: account agent + bind resting venue
        # persis. Tamper signature saja + venue cocok = jalan.
        self._tamper_predicted(
            signature=base64.b64encode(bytes([7] * 64)).decode(),
            body_hash="f" * 64)
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID)]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)

    def test_receipt_agent_tamper_nol_kiriman(self):
        self._tamper_predicted(agent_id=FOREIGN)
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID)]
        self.transport.positions_list = [good_position()]
        (self.root / "FLATTEN").write_text("1")
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_receipt_bind_cid_tamper_bind_venue_jadi_lain_halt(self):
        self._tamper_predicted(client_order_id=OTHER_BIND_CID)
        self.transport.orders_list = [bind_row(cid=RECEIPT_CID)]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("bind mf1: lain", state["halted"] or "")


class TestBindPyHomoglyphDanTypeConfusion(unittest.TestCase):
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
                             "status": "cancelled"}]

                def place_order(self, p):
                    placed.append(p)
                    return bind_ack(p)
            rc = bind_live(
                SimpleNamespace(live=True, repo_root=root,
                                handle=HANDLE),
                T(), ACC, SYNTH_AGENT_ID)
            return rc, placed

    def test_sisa_bind_homoglyph_existing_tetap_bind(self):
        # SISA karakterisasi: existing homoglyph dianggap cid asing
        # polos, bind jalan. Order homoglyph itu untagged resmi.
        for cid in HOMOGLYPH:
            rc, placed = self._run(cid)
            self.assertEqual(rc, 0, repr(cid))
            self.assertEqual(len(placed), 1, repr(cid))

    def test_bind_cid_type_confusion_stop_nol_order(self):
        for cid in ([OTHER_BIND_CID], 12345, None):
            rc, placed = self._run(cid)
            self.assertNotEqual(rc, 0, repr(cid))
            self.assertEqual(placed, [], repr(cid))


if __name__ == "__main__":
    unittest.main()
