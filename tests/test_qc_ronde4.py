"""Regresi QC independen ronde4. Mock, nol jaringan/order asli.

Akar P0 orders venue non-terminal per simbol+effect blokir retry/
flatten/window-close/open baru, isi tak terbukti halt; bind
filled_qty hilang STOP + alias/field asing ditolak; P1 payload
notional tanpa qty crash, quarantined_pending rusak crash,
reconcile echo beda non-terminal halt, preflight feed validate;
P2 market limit_price, bind rejected echo, ack filled penuh halt,
status/handle basi.
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.client import PayloadError, validate_payload
from bot.config import HANDLE, ConfigError, validate_bind_record
from bot.feed import Quote
from bot.state import StateError, default_state, load_state, save_state
from bot.venue import preflight_all
from tests.test_hostile_qc import (BTC, CLOSE_T, COMMIT8, ETH, OPEN_T,
                                   Base, MockFeed, good_position,
                                   receipt_bind_row)
from tests.test_qc_ronde2 import (BIND_ORDER, BIND_RECEIPT,
                                   ORDER_METADATA, SYNTH_AGENT_ID,
                                   bind_ack)

REPO = Path(__file__).resolve().parent.parent


def venue_order(symbol=BTC, effect="open", cid="asing-1", qty="0.001",
                status="accepted", **over):
    order = {"client_order_id": cid, "symbol": symbol,
             "asset_class": "crypto",
             "side": "buy" if effect == "open" else "sell",
             "type": "market", "time_in_force": "gtc", "qty": qty,
             "position_effect": effect, "status": status,
             "filled_qty": "0", **ORDER_METADATA}
    order.update(over)
    return order


class SeedBase(Base):
    def seed(self, effect="open", symbol=BTC, qty="0.001", intent=None):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1",
                   "symbol": symbol, "asset_class": "crypto",
                   "side": "buy" if effect == "open" else "sell",
                   "type": "market", "time_in_force": "gtc", "qty": qty,
                   "position_effect": effect}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload,
                             "intent": intent or f"w1-{symbol}-{effect}",
                             "sent": True}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)
        return payload


class TestVenueNonterminal(SeedBase):
    def test_flatten_diblokir_close_venue_hidup(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [receipt_bind_row(),
                                      venue_order(effect="close")]
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        self.assertIn("non-terminal", result.blocked or "")

    def test_open_baru_diblokir_open_venue_hidup(self):
        self.transport.orders_list = [venue_order(effect="open")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])

    def test_window_close_diblokir_close_venue_hidup(self):
        state = default_state(COMMIT8)
        state["positions_plan"] = {BTC: {
            "entry_price": 90000, "window": 1,
            "opened_at": "2026-12-29T02:00:00+00:00"}}
        state["fills"] = state["tagged_accepted"] = 2
        save_state(self.cfg.state_file, state)
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [venue_order(effect="close")]
        self.engine.tick(CLOSE_T)
        self.assertEqual(self.closes(), [])

    def test_retry_open_dan_close_diblokir_order_venue_lain(self):
        self.seed("open")
        self.transport.orders_list = [venue_order(effect="open")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(state["pending"]), 1)
        self.setUp()
        self.seed("close")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [venue_order(effect="close")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_isi_tak_terbukti_tanpa_simbol_blokir_semua_halt(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(),
            good_position(symbol=ETH, qty="0.03", market_value="90",
                          mark_price="3000", liquidation_price="100")]
        self.transport.orders_list = [
            {"client_order_id": "asing-1", "status": "accepted"}]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("isi tak terbukti", state["halted"] or "")
        self.assertIn("untagged", state["halted"] or "")

    def test_status_asing_halt_flatten_simbol_lain_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(),
            good_position(symbol=ETH, qty="0.03", market_value="90",
                          mark_price="3000", liquidation_price="100")]
        self.transport.orders_list = [
            venue_order(effect="close", status="mystery")]
        self.engine.tick(OPEN_T)
        self.assertEqual([p["symbol"] for p in self.closes()], [ETH])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("status asing", state["halted"] or "")

    def test_bind_resting_persis_tidak_memblokir_entry(self):
        self.transport.orders_list = [
            {**BIND_ORDER, "status": "accepted", "filled_qty": "0",
             **ORDER_METADATA}]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.opens()), 2)

    def test_order_venue_simbol_lain_flatten_tetap_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [
            venue_order(symbol=ETH, effect="close", qty="0.03")]
        self.engine.tick(OPEN_T)
        self.assertEqual([p["symbol"] for p in self.closes()], [BTC])

    def test_market_limit_price_venue_halt(self):
        self.transport.orders_list = [
            venue_order(effect="open", limit_price="1")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("limit_price", state["halted"] or "")


class TestBindFilledAlias(unittest.TestCase):
    def _record(self, receipt, **over):
        record = {"handle": HANDLE, "order": dict(BIND_ORDER),
                  "receipt": receipt}
        record.update(over)
        return record

    def test_receipt_signed_alias_field_asing_stop(self):
        # Ronde5: receipt = signed 12 field; echo order bukan receipt.
        good = dict(BIND_RECEIPT)
        validate_bind_record(self._record(good))
        missing = {k: v for k, v in good.items() if k != "signature"}
        for receipt in (missing,
                        {**good, "filled_quantity": "0"},
                        {**good, "filled_qty": "0"},
                        {**good, "leverage": "20"},
                        {**good, "id": "x"},
                        {**BIND_ORDER, "status": "accepted",
                         "filled_qty": "0"}):
            with self.assertRaises(ConfigError, msg=str(receipt)):
                validate_bind_record(self._record(receipt))
        with self.assertRaises(ConfigError):
            validate_bind_record(self._record(good, status="bound"))
        # Order venue bind: filled_qty hilang/alias tetap STOP.
        from bot.config import bind_venue_problems
        row = {**BIND_ORDER, "status": "accepted", "filled_qty": "0",
               **ORDER_METADATA}
        self.assertEqual(bind_venue_problems(
            row, BIND_ORDER["client_order_id"]), [])
        for bad in ({k: v for k, v in row.items()
                     if k != "filled_qty"},
                    {**row, "filled_quantity": "0"},
                    {**row, "leverage": "20"},
                    {**row, "notional": "100"}):
            self.assertTrue(bind_venue_problems(
                bad, BIND_ORDER["client_order_id"]), bad)

class TestBindRejectedEcho(unittest.TestCase):
    def _run_bind(self, root, transport):
        import scripts.bind as bind
        if not hasattr(transport, "account"):
            transport.account = lambda: {
                "agent_id": SYNTH_AGENT_ID, "equity": "100000"}
        cfg = SimpleNamespace(live=True, repo_root=root)
        argv = ["bind.py", "--makefun-account-id", "11111111-2222-4333-8444-555555555555",
                "--agent-id", SYNTH_AGENT_ID, "--live"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("bot.config.load_config", return_value=cfg), \
                mock.patch("bot.venue.HelperTransport",
                           return_value=transport):
            return bind.main()

    def _root(self, td):
        root = Path(td)
        (root / "PREDICTED.json").write_text(json.dumps(
            {"handle": HANDLE, "order": BIND_ORDER, "receipt": {}}))
        return root

    def test_rejected_echo_beda_stop_nol_order(self):
        from scripts.bind import bind_payload
        payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
        base = {**payload, "status": "rejected", "filled_qty": "0"}
        variants = [{**base, "qty": "0.001"},
                    {**base, "filled_qty": "0.0001"},
                    {k: v for k, v in base.items()
                     if k != "filled_qty"},
                    {**base, "filled_quantity": "0"},
                    {**base, "symbol": "ETH-USD"}]
        for row in variants:
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)
                placed = []

                class T:
                    def orders(self):
                        return [dict(row)]

                    def place_order(self, p):
                        placed.append(p)
                        raise AssertionError("order baru dilarang")
                self.assertEqual(self._run_bind(root, T()), 3, row)
                self.assertEqual(placed, [])

    def test_rejected_existing_tanpa_receipt_stop_nol_order(self):
        # Ronde5: existing mf1: status apa pun tanpa receipt = STOP
        # nol order kedua, rejected echo persis pun tidak retry.
        from scripts.bind import bind_payload
        payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            placed = []

            class T:
                def orders(self):
                    return [{**payload, "status": "rejected",
                             "filled_qty": "0", **ORDER_METADATA}]

                def place_order(self, p):
                    placed.append(p)
                    raise AssertionError("order baru dilarang")
            self.assertEqual(self._run_bind(root, T()), 3)
            self.assertEqual(placed, [])

class TestPayloadQuarantineEchoPreflight(SeedBase):
    def test_payload_notional_dan_market_limit_ditolak(self):
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": "buy",
                   "type": "market", "time_in_force": "gtc",
                   "position_effect": "open"}
        with self.assertRaises(PayloadError):
            validate_payload({**payload, "notional": "100"}, COMMIT8)
        with self.assertRaises(PayloadError):
            validate_payload({**payload, "qty": "0.001",
                              "limit_price": "1"}, COMMIT8)

    def test_pending_notional_karantina_tidak_crash(self):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": "buy",
                   "type": "market", "time_in_force": "gtc",
                   "notional": "100", "position_effect": "open"}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload,
                             "intent": f"w1-{BTC}-open", "sent": True}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)
        self.engine.tick(OPEN_T)  # dulu crash KeyError qty
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(payload["client_order_id"],
                      state["quarantined_pending"])
        self.assertIn("notional", state["halted"] or "")

    def test_quarantined_pending_rusak_state_error_flatten_jalan(self):
        state = default_state(COMMIT8)
        state["quarantined_pending"] = ["rusak"]
        self.cfg.state_file.write_text(json.dumps(state))
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.engine.tick(OPEN_T)  # karantina state, flatten-only
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.opens(), [])

    def test_reconcile_echo_beda_nonterminal_halt(self):
        payload = self.seed("open")
        self.transport.orders_list = [
            venue_order(symbol=ETH, effect="open", qty="0.03",
                        cid=payload["client_order_id"])]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(payload["client_order_id"], state["pending"])
        self.assertIn("isi beda", state["halted"] or "")

    def test_preflight_feed_crossed_dan_stale_tidak_ok(self):
        self.transport.orders_list = []  # pra-bind venue kosong
        class CrossedFeed:
            def quote(self, symbol):
                px = 90000.0 if symbol.startswith("BTC") else 3000.0
                return Quote(symbol, px * 1.01, px, px, 0.00001,
                             time.time())

        class StaleFeed:
            def quote(self, symbol):
                px = 90000.0 if symbol.startswith("BTC") else 3000.0
                return Quote(symbol, px, px * 1.0005, px, 0.00001,
                             time.time() - 100)
        for feed in (CrossedFeed(), StaleFeed()):
            report = preflight_all(self.transport, feed)
            self.assertFalse(report["ok"], report)
            self.assertTrue(any("feed" in p
                                for p in report["problems"]), report)
        report = preflight_all(self.transport, MockFeed())
        self.assertTrue(report["ok"], report)

    def test_preflight_bind_filled_hilang_tidak_ok(self):
        self.transport.orders_list = [
            {**BIND_ORDER, "status": "accepted"}]
        report = preflight_all(self.transport, MockFeed(),
                               bind_cid=BIND_ORDER["client_order_id"])
        self.assertFalse(report["ok"], report)
        self.assertTrue(any("filled_qty" in p
                            for p in report["problems"]), report)


class TestAckFilledPenuh(SeedBase):
    def _ack(self, mutate):
        def place(payload):
            self.transport.sent.append(dict(payload))
            order = {**payload, "status": "accepted", "filled_qty": "0",
                     **ORDER_METADATA}
            mutate(order, payload)
            return {"order": order}
        self.transport.place_order = place
        self.engine.tick(OPEN_T)
        return load_state(self.cfg.state_file, COMMIT8)

    def test_ack_filled_penuh_status_resting_halt(self):
        state = self._ack(lambda o, p: o.update(
            {"filled_qty": p["qty"]}))
        self.assertIn("filled_qty", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)

    def test_ack_status_filled_tanpa_filled_qty_halt(self):
        def mutate(order, payload):
            order["status"] = "filled"
            del order["filled_qty"]
        state = self._ack(mutate)
        self.assertIn("filled_qty", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)

    def test_ack_rejected_filled_positif_journal_tidak_dibuang(self):
        state = self._ack(lambda o, p: o.update(
            {"status": "rejected", "filled_qty": p["qty"]}))
        self.assertIn("filled_qty", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)

    def test_ack_market_limit_price_halt(self):
        state = self._ack(lambda o, p: o.update({"limit_price": "1"}))
        self.assertIn("limit_price", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)


class TestStatusHandleTidakBasi(unittest.TestCase):
    def test_readme_predicted_handle_status_konsisten(self):
        readme = (REPO / "README.md").read_text()
        predicted = json.loads((REPO / "PREDICTED.json").read_text())
        self.assertEqual(predicted["handle"], HANDLE)
        self.assertIn(f"/{HANDLE}/", readme)
        self.assertIn("BELUM BIND", readme)
        self.assertIn("non-terminal", readme)
        self.assertIn("filled_qty", readme)


if __name__ == "__main__":
    unittest.main()
