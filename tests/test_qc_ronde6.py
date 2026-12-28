"""Regresi QC ronde6. Mock, nol jaringan/order asli.

1. Payload bind = default starter kit resmi current (hash tercatat
   di bot/config.py, diverifikasi builder 28 Des 2026 dari kit.json
   manifest vs tarball).
2. Identitas bind pra-kirim: format UUID/agt_, handle, account
   venue agent_id == --agent-id sebelum journal/POST.
3. Fill tagged simbol/kelas asing tidak terhitung pace + halt.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import (HANDLE, KIT_BIND_PY_SHA256, KIT_BUNDLE_SHA256,
                        validate_bind_record)
from bot.state import load_state
from scripts.bind import bind_live, bind_payload, identity_problems
from tests.test_hostile_qc import COMMIT8, ETH, OPEN_T
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import SeedBase, venue_order

ACC = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
REPO = Path(__file__).resolve().parent.parent


class TestKitPayload(unittest.TestCase):
    def test_payload_persis_default_kit_resmi(self):
        payload = bind_payload(ACC, SYNTH_AGENT_ID)
        kit_default = {
            "symbol": "BTC-USD", "asset_class": "crypto",
            "side": "buy", "type": "limit", "qty": "0.0001",
            "limit_price": "1", "time_in_force": "gtc"}
        self.assertEqual(
            {k: payload[k] for k in kit_default}, kit_default)
        self.assertRegex(payload["client_order_id"],
                         r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(set(payload),
                         set(kit_default) | {"client_order_id"})

    def test_hash_kit_tercatat_dan_tidak_basi(self):
        self.assertEqual(
            KIT_BUNDLE_SHA256,
            "e28e9e41d05f76fc0e5a3fa76d2ead9b7ba183b988f1780cdb2e1"
            "ebe7c6ffe3f")
        self.assertEqual(
            KIT_BIND_PY_SHA256,
            "078387d5e10b74af528e962769352fbfd2972ff2f174aae61f9d6"
            "c6314db8814")
        for name in ("scripts/bind.py", "README.md"):
            text = (REPO / name).read_text()
            self.assertNotIn("BELUM terverifikasi", text, name)
            self.assertIn("kit resmi current", text, name)


class BindIdentityBase(unittest.TestCase):
    def _root(self, td, handle=HANDLE):
        root = Path(td)
        (root / "PREDICTED.json").write_text(json.dumps(
            {"handle": handle, "order": BIND_ORDER, "receipt": {}}))
        return root

    def _cfg(self, root, handle=HANDLE):
        return SimpleNamespace(live=True, repo_root=root, handle=handle)


class TestBindIdentity(BindIdentityBase):
    def test_format_identitas(self):
        self.assertEqual(identity_problems(ACC, SYNTH_AGENT_ID), [])
        for acc, agt in (("acc-1", SYNTH_AGENT_ID), (ACC.upper(),
                         SYNTH_AGENT_ID), ("", SYNTH_AGENT_ID),
                         (ACC, "agt_example"), (ACC, SYNTH_AGENT_ID + "x"),
                         (None, SYNTH_AGENT_ID), (ACC, None)):
            self.assertTrue(identity_problems(acc, agt), (acc, agt))

    def test_identitas_format_salah_nol_venue_journal_order(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)

            class T:
                def account(self):
                    raise AssertionError("venue tidak boleh dipanggil")

                def orders(self):
                    raise AssertionError("venue tidak boleh dipanggil")

                def place_order(self, p):
                    raise AssertionError("order dilarang")
            self.assertEqual(
                bind_live(self._cfg(root), T(), "acc-1",
                          SYNTH_AGENT_ID), 2)
            self.assertFalse((root / "bind-journal.json").exists())

    def test_account_agent_lain_stop_nol_journal_order(self):
        for account in (
                {"agent_id": "agt_" + "z9" * 13, "equity": "100000"},
                {"equity": "100000"},
                {"agent_id": SYNTH_AGENT_ID, "equity": "0"},
                {"agent_id": SYNTH_AGENT_ID, "equity": "NaN"},
                {"agent_id": SYNTH_AGENT_ID, "equity": "100000",
                 "handle": "agent-lain"},
                {}, "asing"):
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)
                placed = []

                class T:
                    def account(self):
                        return self._account

                    def orders(self):
                        raise AssertionError(
                            "orders sesudah identitas gagal dilarang")

                    def place_order(self, p):
                        placed.append(p)
                T._account = account
                self.assertEqual(
                    bind_live(self._cfg(root), T(), ACC,
                              SYNTH_AGENT_ID), 2, account)
                self.assertEqual(placed, [])
                self.assertFalse((root / "bind-journal.json").exists())

    def test_account_error_dan_tanpa_account_stop(self):
        class Boom:
            def account(self):
                raise RuntimeError("helper mati")

            def orders(self):
                raise AssertionError("dilarang")

            def place_order(self, p):
                raise AssertionError("dilarang")

        class NoAccount:
            def orders(self):
                raise AssertionError("dilarang")

            def place_order(self, p):
                raise AssertionError("dilarang")
        for transport in (Boom(), NoAccount()):
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)
                self.assertEqual(
                    bind_live(self._cfg(root), transport, ACC,
                              SYNTH_AGENT_ID), 2)
                self.assertFalse((root / "bind-journal.json").exists())

    def test_handle_cfg_dan_predicted_salah_stop(self):
        class T:
            def account(self):
                raise AssertionError("dilarang")

            def orders(self):
                raise AssertionError("dilarang")

            def place_order(self, p):
                raise AssertionError("dilarang")
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            self.assertEqual(
                bind_live(self._cfg(root, handle="lain"), T(), ACC,
                          SYNTH_AGENT_ID), 2)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td, handle="lain")

            class T2:
                def account(self):
                    return {"agent_id": SYNTH_AGENT_ID,
                            "equity": "100000"}

                def orders(self):
                    raise AssertionError("dilarang")

                def place_order(self, p):
                    raise AssertionError("dilarang")
            self.assertEqual(
                bind_live(self._cfg(root), T2(), ACC,
                          SYNTH_AGENT_ID), 2)
            self.assertFalse((root / "bind-journal.json").exists())

    def test_identitas_cocok_bind_jalan(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            calls = []

            class T:
                def account(self):
                    calls.append("account")
                    return {"agent_id": SYNTH_AGENT_ID,
                            "equity": "100000", "handle": HANDLE}

                def orders(self):
                    calls.append("orders")
                    return []

                def place_order(self, p):
                    calls.append("place")
                    return bind_ack(p)
            self.assertEqual(
                bind_live(self._cfg(root), T(), ACC, SYNTH_AGENT_ID), 0)
            self.assertEqual(calls, ["account", "orders", "place"])
            record = json.loads((root / "PREDICTED.json").read_text())
            validate_bind_record(record,
                                 expected_agent_id=SYNTH_AGENT_ID)


class TestForeignFill(SeedBase):
    def _filled(self, n=1, **over):
        order = venue_order(cid=f"mf1.{COMMIT8}.{n}", status="filled",
                            filled_qty=over.pop("qty", "0.001"),
                            qty=over.pop("qty2", "0.001"), **over)
        return order

    def test_fill_simbol_asing_tidak_terhitung_halt(self):
        for over in ({"symbol": "SOL-PERP.HYPERLIQUID"},
                     {"symbol": "BTC-USD"},
                     {"symbol": " btc-perp.hyperliquid "},
                     {"asset_class": "stock"},
                     {"type": "limit", "limit_price": "1"},
                     {"time_in_force": "day"},
                     {"side": "sell"},  # open+sell = short asing
                     {"position_effect": "close"}):  # close+buy
            self.setUp()
            self.transport.orders_list = [self._filled(**over)]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["fills"], 0, over)
            self.assertIn("identitas asing", state["halted"] or "", over)
            self.assertEqual(self.opens(), [], over)

    def test_fill_sah_terhitung_dan_asing_tidak_menggelembungkan(self):
        self.transport.orders_list = [
            self._filled(1),
            self._filled(2, symbol=ETH, qty="0.03", qty2="0.03"),
            self._filled(3, symbol="SOL-PERP.HYPERLIQUID"),
            self._filled(4, symbol="BTC-USD")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 2)
        self.assertIn("identitas asing", state["halted"] or "")

    def test_fill_close_sah_terhitung(self):
        self.transport.orders_list = [
            self._filled(1, effect="close")]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 1)


if __name__ == "__main__":
    unittest.main()
