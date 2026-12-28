"""Regresi QC STOP ronde5 bind deadlock. Mock, nol jaringan/order asli.

Receipt signed 12 field whitelist+nilai, order ack metadata 9 field
whitelist nilai fees0/extended_hours False/order_class simple,
alias/notional/leverage tetap tolak, bind.py journal raw ack sebelum
validasi + receipt hanya ack.receipt, existing tanpa receipt STOP
nol order kedua, symbol near-miss strip/upper blokir flatten,
cancelled partial flatten sisa qty exact intent tidak done,
reconcile filled wajib filled_qty penuh. Fixture bentuk asli
sibling synthetic (tests.test_qc_ronde2 bind_ack).
"""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import (HANDLE, ConfigError, bind_ack_problems,
                        bind_venue_problems, receipt_problems,
                        validate_bind_record)
from bot.state import StateError, default_state, load_state, save_state
from bot.venue import preflight_all
from scripts.bind import bind_payload
from tests.test_hostile_qc import BTC, COMMIT8, ETH, OPEN_T, MockFeed, \
    good_position
from tests.test_qc_ronde2 import (BIND_ORDER, BIND_RECEIPT,
                                  ORDER_METADATA, SYNTH_AGENT_ID, bind_ack)
from tests.test_qc_ronde4 import SeedBase, venue_order

CID = BIND_ORDER["client_order_id"]


class TestReceiptSigned12(unittest.TestCase):
    def _record(self, receipt):
        return {"handle": HANDLE, "order": dict(BIND_ORDER),
                "receipt": receipt}

    def test_bentuk_asli_synthetic_lulus(self):
        self.assertEqual(len(BIND_RECEIPT), 12)
        validate_bind_record(self._record(dict(BIND_RECEIPT)),
                             expected_agent_id=SYNTH_AGENT_ID)
        self.assertEqual(receipt_problems(BIND_RECEIPT, CID), [])

    def test_nilai_asing_tiap_field_ditolak(self):
        bad_values = {
            "version": 2, "log_origin": "evil/log",
            "key_id": "receipt-XYZ", "agent_id": "agt-1",
            "order_id": "ord_x", "seq": 0, "event_seq": "424242",
            "server_time": "2026-12-28T00:00:00",
            "body_hash": "C" * 64, "commitment": "d" * 63,
            "signature": base64.b64encode(bytes(32)).decode(),
            "client_order_id": "mf1:" + "b" * 40}
        for field, value in bad_values.items():
            receipt = {**BIND_RECEIPT, field: value}
            with self.assertRaises(ConfigError, msg=field):
                validate_bind_record(self._record(receipt))
        for receipt in ({**BIND_RECEIPT, "seq": True},
                        {**BIND_RECEIPT, "signature": "a b c"},
                        {k: v for k, v in BIND_RECEIPT.items()
                         if k != "commitment"},
                        {**BIND_RECEIPT, "status": "accepted"}):
            with self.assertRaises(ConfigError, msg=str(receipt)):
                validate_bind_record(self._record(receipt))
        with self.assertRaises(ConfigError):
            validate_bind_record(self._record(dict(BIND_RECEIPT)),
                                 expected_agent_id="agt_" + "z9" * 13)


class TestAckMetadata9(unittest.TestCase):
    def setUp(self):
        self.payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)

    def test_ack_bentuk_asli_lulus(self):
        ack = bind_ack(self.payload)
        self.assertEqual(len(ORDER_METADATA), 9)
        self.assertEqual(bind_ack_problems(ack, self.payload,
                                           SYNTH_AGENT_ID), [])

    def test_metadata_nilai_asing_dan_hilang_ditolak(self):
        mutations = [
            {"fees": "0.01"}, {"fees": "-1"}, {"fees": "x"},
            {"extended_hours": True}, {"extended_hours": "false"},
            {"order_class": "bracket"}, {"id": "x"},
            {"agent_id": "agt-1"}, {"seq": 0}, {"event_seq": True},
            {"accepted_at": "2026-12-28"}, {"updated_at": None},
            {"leverage": "20"}, {"notional": "100"},
            {"quantity": "0.0001"}, {"filled_quantity": "0"}]
        for mutate in mutations:
            ack = bind_ack(self.payload)
            ack["order"].update(mutate)
            self.assertTrue(bind_ack_problems(
                ack, self.payload, SYNTH_AGENT_ID), mutate)
        for field in ORDER_METADATA:
            ack = bind_ack(self.payload)
            del ack["order"][field]
            self.assertTrue(bind_ack_problems(
                ack, self.payload, SYNTH_AGENT_ID), field)

    def test_ack_top_level_dan_silang_receipt_order(self):
        for mutate in (
                lambda a: a.update({"extra": 1}),
                lambda a: a.pop("receipt"),
                lambda a: a.pop("order"),
                lambda a: a["receipt"].update({"seq": 2}),
                lambda a: a["receipt"].update({"event_seq": 1}),
                lambda a: a["receipt"].update(
                    {"order_id": "ord_" + "c3" * 13}),
                lambda a: a["receipt"].update(
                    {"agent_id": "agt_" + "c3" * 13}),
                lambda a: a.update({"receipt": a["order"]})):
            ack = bind_ack(self.payload)
            mutate(ack)
            self.assertTrue(bind_ack_problems(
                ack, self.payload, SYNTH_AGENT_ID), ack)


class BindBase(unittest.TestCase):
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


class TestBindJournal(BindBase):
    def test_raw_ack_terjournal_sebelum_validasi_gagal(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            bad_ack = {"order": {"asing": 1}, "receipt": {"id": "x"}}

            class T:
                def orders(self):
                    return []

                def place_order(self, p):
                    return bad_ack
            self.assertEqual(self._run_bind(root, T()), 4)
            journal = json.loads((root / "bind-journal.json").read_text())
            self.assertEqual(journal["raw_ack"], bad_ack)
            # Rerun: recovery vonis raw ack invalid = STOP, nol order.
            class T2:
                def orders(self):
                    raise AssertionError("venue tidak boleh dipanggil")

                def place_order(self, p):
                    raise AssertionError("order kedua dilarang")
            self.assertEqual(self._run_bind(root, T2()), 5)

    def test_recovery_raw_ack_valid_nol_order(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
            (root / "bind-journal.json").write_text(json.dumps({
                "payload": payload, "handle": HANDLE,
                "agent_id": SYNTH_AGENT_ID,
                "status": "ack_received_unvalidated",
                "raw_ack": bind_ack(payload)}))

            class T:
                def orders(self):
                    raise AssertionError("venue tidak boleh dipanggil")

                def place_order(self, p):
                    raise AssertionError("order kedua dilarang")
            self.assertEqual(self._run_bind(root, T()), 0)
            record = json.loads((root / "PREDICTED.json").read_text())
            validate_bind_record(record,
                                 expected_agent_id=SYNTH_AGENT_ID)

    def test_journal_tanpa_raw_ack_dan_identitas_beda_stop(self):
        payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
        for journal in (
                {"payload": payload, "handle": HANDLE,
                 "agent_id": SYNTH_AGENT_ID, "status": "ambiguous"},
                {"payload": {**payload, "qty": "9"}, "handle": HANDLE,
                 "agent_id": SYNTH_AGENT_ID, "raw_ack": bind_ack(payload)},
                {"payload": payload, "handle": HANDLE,
                 "agent_id": "agt_" + "z9" * 13,
                 "raw_ack": bind_ack(payload)}):
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)
                (root / "bind-journal.json").write_text(json.dumps(journal))

                class T:
                    def orders(self):
                        raise AssertionError("venue tidak boleh dipanggil")

                    def place_order(self, p):
                        raise AssertionError("order kedua dilarang")
                self.assertEqual(self._run_bind(root, T()), 5, journal)

    def test_ambiguous_rerun_nol_order_kedua(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            placed = []

            class T:
                def orders(self):
                    return []

                def place_order(self, p):
                    placed.append(p)
                    raise RuntimeError("timeout")
            self.assertEqual(self._run_bind(root, T()), 4)
            self.assertEqual(self._run_bind(root, T()), 5)
            self.assertEqual(len(placed), 1)

    def test_existing_semua_status_stop_nol_order(self):
        payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
        for status in ("accepted", "rejected", "filled", "cancelled",
                       "expired", "mystery"):
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)

                class T:
                    def orders(self):
                        return [{**payload, "status": status,
                                 "filled_qty": "0", **ORDER_METADATA}]

                    def place_order(self, p):
                        raise AssertionError("order kedua dilarang")
                self.assertEqual(self._run_bind(root, T()), 3, status)


class TestEngineAckMetadata(SeedBase):
    def _ack_mutate(self, mutate):
        orig = self.transport.place_order

        def place(payload):
            ack = orig(payload)
            ack["order"].update({**ORDER_METADATA,
                                 "filled_qty": "0"})
            mutate(ack["order"], payload)
            return ack
        self.transport.place_order = place
        self.engine.tick(OPEN_T)
        return load_state(self.cfg.state_file, COMMIT8)

    def test_ack_metadata_asli_lulus(self):
        state = self._ack_mutate(lambda o, p: None)
        self.assertIsNone(state["halted"])
        self.assertEqual(len(self.opens()), 2)

    def test_ack_leverage_extended_class_fees_halt(self):
        for mutate in ({"leverage": "20"}, {"notional": "100"},
                       {"quantity": "1"}, {"extended_hours": True},
                       {"order_class": "bracket"}, {"fees": "1"}):
            self.setUp()
            state = self._ack_mutate(
                lambda o, p, m=mutate: o.update(m))
            self.assertTrue(state["halted"], mutate)
            self.assertGreaterEqual(len(state["pending"]), 1, mutate)

    def test_venue_nonterminal_metadata_asing_halt_blokir(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.orders_list = [venue_order(
            effect="close", **{**ORDER_METADATA,
                               "extended_hours": True})]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.closes(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("extended_hours", state["halted"] or "")


class TestNearMiss(SeedBase):
    def test_order_near_miss_blokir_flatten_simbol_itu(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(),
            good_position(symbol=ETH, qty="0.03", market_value="90",
                          mark_price="3000", liquidation_price="100")]
        self.transport.orders_list = [venue_order(
            symbol=" btc-perp.hyperliquid ", effect="close")]
        self.engine.tick(OPEN_T)
        self.assertEqual([p["symbol"] for p in self.closes()], [ETH])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("near-miss", state["halted"] or "")

    def test_posisi_near_miss_blokir_flatten(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(),
            good_position(symbol="btc-perp.hyperliquid", qty="0.0005")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.closes(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("FATAL", state["halted"] or "")


class TestCancelledPartial(SeedBase):
    def test_cancelled_partial_open_flatten_sisa_intent_tidak_done(self):
        payload = self.seed("open")
        self.transport.orders_list = [{
            **payload, "status": "cancelled", "filled_qty": "0.0004",
            **ORDER_METADATA, "fees": "0.01"}]
        self.transport.positions_list = [good_position(qty="0.0004")]
        self.engine.tick(OPEN_T)
        closes = self.closes()
        self.assertEqual([(p["symbol"], p["qty"]) for p in closes],
                         [(BTC, "0.0004")])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertNotIn(f"w1-{BTC}-open", state["intents_done"])
        self.assertNotIn(payload["client_order_id"], state["pending"])
        self.assertEqual(state["sisa_flatten"][BTC]["qty"], "0.0004")
        self.assertIn("partial", state["halted"] or "")
        # Tick berikut posisi flat terbukti: sisa selesai, nol close.
        self.transport.positions_list = []
        self.transport.orders_list = []
        self.transport.sent = []
        self.engine.tick(OPEN_T)
        self.assertEqual(self.closes(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["sisa_flatten"], {})

    def test_cancelled_partial_close_flatten_sisa_exact(self):
        payload = self.seed("close")
        self.transport.orders_list = [{
            **payload, "status": "expired", "filled_qty": "0.0004",
            **ORDER_METADATA, "fees": "0.01"}]
        self.transport.positions_list = [good_position(qty="0.0006")]
        self.engine.tick(OPEN_T)
        closes = self.closes()
        self.assertEqual([(p["symbol"], p["qty"]) for p in closes],
                         [(BTC, "0.0006")])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertNotIn(f"w1-{BTC}-close", state["intents_done"])
        self.assertEqual(state["sisa_flatten"][BTC]["qty"], "0.0006")

    def test_cancelled_partial_fees_hilang_pending_utuh(self):
        payload = self.seed("open")
        self.transport.orders_list = [{
            **payload, "status": "cancelled", "filled_qty": "0.0004"}]
        self.transport.positions_list = [good_position(qty="0.0004")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.closes(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(payload["client_order_id"], state["pending"])
        self.assertIn("fees", state["halted"] or "")

    def test_sisa_flatten_rusak_state_error(self):
        state = default_state(COMMIT8)
        state["sisa_flatten"] = {BTC: {"qty": "0", "intent": "x"}}
        self.cfg.state_file.write_text(json.dumps(state))
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)


class TestReconcileFilledWajib(SeedBase):
    def test_filled_tanpa_atau_parsial_filled_qty_halt(self):
        for order_over in ({"status": "filled", "fees": "0"},
                           {"status": "filled", "filled_qty": "0.0004",
                            "fees": "0"},
                           {"status": "cancelled", "fees": "0"},
                           {"status": "rejected", "fees": "0"}):
            self.setUp()
            payload = self.seed("open")
            self.transport.orders_list = [{**payload, **order_over}]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn(payload["client_order_id"], state["pending"],
                          order_over)
            self.assertEqual(state["intents_done"], [], order_over)
            self.assertIn("filled_qty", state["halted"] or "",
                          order_over)

    def test_filled_penuh_done(self):
        payload = self.seed("open")
        self.transport.orders_list = [{
            **payload, "status": "filled", "filled_qty": "0.001",
            **ORDER_METADATA, "fees": "0.01"}]
        self.transport.positions_list = [good_position()]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(f"w1-{BTC}-open", state["intents_done"])
        self.assertEqual(state["fills"], 1)


class TestPreflightBindMetadata(SeedBase):
    def test_metadata_bagus_ok_asing_tidak_ok(self):
        row = {**BIND_ORDER, "status": "accepted", "filled_qty": "0",
               **ORDER_METADATA}
        self.transport.orders_list = [row]
        report = preflight_all(self.transport, MockFeed(), bind_cid=CID)
        self.assertTrue(report["ok"], report)
        for mutate in ({"fees": "1"}, {"extended_hours": True},
                       {"order_class": "bracket"}, {"leverage": "20"}):
            self.transport.orders_list = [{**row, **mutate}]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=CID)
            self.assertFalse(report["ok"], mutate)
        self.assertTrue(bind_venue_problems(
            {**row, "fees": "0.0001"}, CID))


if __name__ == "__main__":
    unittest.main()
