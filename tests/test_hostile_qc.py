"""Tes hostile QC terbaru: 7 P0 + syarat terkait. Mock, nol jaringan.

P0-1 placeholder live, P0-2 leverage/likuidasi fail-open, P0-3 dobel
order 429/5xx, P0-4 flatten macet error baca, P0-5 pace tanpa buffer,
P0-6 preflight instruments belum terikat, P0-7 ack/window/tagging
fail-open, syarat ke-8: bind/preflight tetap bisa jalan sebelum receipt
ada + kode jalan persis commit final (worktree bersih).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.client import validate_instrument
from bot.config import Config, ConfigError, load_config
from bot.engine import (Engine, TransportAmbiguous, TransportRateLimited,
                        TransportReject)
from bot.feed import Quote, validate_quote
from bot.state import StateError, default_state, load_state, save_state
from bot.venue import HelperTransport, preflight_instruments

COMMIT8 = "abcd1234"
OPEN_T = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)
CLOSE_T = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)
MAKEUP_T = datetime(2027, 1, 2, 3, 0, tzinfo=timezone.utc)
BTC = "BTC-PERP.HYPERLIQUID"
ETH = "ETH-PERP.HYPERLIQUID"


SYNTH_AGENT = "agt_" + "a1" * 13  # = SYNTH_AGENT_ID ronde2/receipt
# Metadata order bentuk asli sibling synthetic: 9 field lengkap
# (ronde8 fill/ack sah wajib hadir semua, bukan agent+fees saja).
ORDER_METADATA = {
    "accepted_at": "2026-12-28T00:00:00.000000Z",
    "agent_id": SYNTH_AGENT, "event_seq": 424242,
    "extended_hours": False, "fees": "0",
    "id": "ord_" + "b2" * 13, "order_class": "simple", "seq": 1,
    "updated_at": "2026-12-28T00:00:00.000000Z"}


def make_cfg(root: Path) -> Config:
    # Record bound synthetic: identitas trading engine terikat
    # receipt ini (ronde7), bukan sekadar cfg.agent_id.
    (root / "PREDICTED.json").write_text(json.dumps({
        "handle": "kiwkiw-perps-pro",
        "order": {"client_order_id": "mf1:" + "a" * 40,
                  "symbol": "BTC-USD", "asset_class": "crypto",
                  "side": "buy", "type": "limit",
                  "time_in_force": "gtc", "qty": "0.0001",
                  "limit_price": "1"},
        "receipt": {
            "agent_id": SYNTH_AGENT, "body_hash": "c" * 64,
            "client_order_id": "mf1:" + "a" * 40,
            "commitment": "d" * 64, "event_seq": 424242,
            "key_id": "receipt-" + "e" * 12,
            "log_origin": "predicted.gg/log",
            "order_id": "ord_" + "b2" * 13, "seq": 1,
            "server_time": "2026-12-28T00:00:00.000000Z",
            "signature": __import__("base64").b64encode(
                bytes(range(64))).decode(), "version": 1}}))
    return Config(live=True, commit8=COMMIT8, handle="kiwkiw-perps-pro",
                  repo_root=root, state_file=root / "state.json",
                  kill_file=root / "KILL", lock_file=root / "bot.lock",
                  helper=root / "helper.py", python=sys.executable,
                  agent_id=SYNTH_AGENT)


RECEIPT_BIND_CID = "mf1:" + "a" * 40


def receipt_bind_row(**over):
    """Baris bind receipt resting persis di orders venue (ronde11:
    live bound tanpa baris ini = halt entry, jadi fixture mock
    venue realistis wajib memuatnya secara default)."""
    row = {"client_order_id": RECEIPT_BIND_CID, "symbol": "BTC-USD",
           "asset_class": "crypto", "side": "buy", "type": "limit",
           "time_in_force": "gtc", "qty": "0.0001",
           "limit_price": "1", "status": "accepted",
           "filled_qty": "0", **ORDER_METADATA}
    row.update(over)
    return row


def good_instruments():
    return [{"symbol": s, "instrument_type": "perp",
             "asset_class": "crypto", "tradable": True,
             "min_qty": "0.00001", "qty_increment": "0.00001",
             "max_leverage": "20"} for s in (BTC, ETH)]


def good_position(symbol=BTC, **over):
    pos = {"symbol": symbol, "qty": "0.001", "market_value": "90",
           "mark_price": "90000", "liquidation_price": "1000",
           "leverage": "0.001"}
    pos.update(over)
    return pos


class MockTransport:
    def __init__(self):
        # Venue live bound realistis: bind receipt resting selalu
        # terlihat di orders (ronde11 absen = halt entry). Tes
        # yang menguji absen/asing menimpa orders_list eksplisit.
        self.orders_list = [receipt_bind_row()]
        self.positions_list = []
        self.sent = []
        self.fail_mode = None
        self.read_fail = set()
        self.instruments_list = good_instruments()
        self.gates = {"pre_window_fills": 0, "out_of_class_fills": 0,
                      "liquidations": 0}

    def _maybe_fail(self, name):
        if name in self.read_fail:
            raise TransportAmbiguous(f"{name} 500")

    def account(self):
        self._maybe_fail("account")
        return {"agent_id": SYNTH_AGENT, "handle": "kiwkiw-perps-pro",
                "equity": "100000"}

    def positions(self):
        self._maybe_fail("positions")
        return list(self.positions_list)

    def orders(self):
        self._maybe_fail("orders")
        return list(self.orders_list)

    def instruments(self):
        self._maybe_fail("instruments")
        return list(self.instruments_list)

    def window(self):
        self._maybe_fail("window")
        return dict(self.gates)

    def place_order(self, payload):
        self.sent.append(dict(payload))
        if self.fail_mode == "429":
            raise TransportRateLimited("429 Retry-After=30")
        if self.fail_mode == "5xx":
            raise TransportAmbiguous("503 mungkin mendarat")
        if self.fail_mode == "reject":
            raise TransportReject("nope", "invalid_qty")
        if self.fail_mode == "ack_no_status":
            return {"order": {**payload, **ORDER_METADATA}}
        if self.fail_mode == "ack_rejected":
            return {"order": {**payload, "status": "rejected",
                              "filled_qty": "0", **ORDER_METADATA}}
        self.orders_list.append({**payload, "status": "accepted",
                                 "filled_qty": "0", **ORDER_METADATA})
        return {"order": {**payload, "status": "accepted",
                          "filled_qty": "0", **ORDER_METADATA}}


class MockFeed:
    def quote(self, symbol):
        import time
        px = 90000.0 if symbol.startswith("BTC") else 3000.0
        return validate_quote(Quote(symbol, px, px * 1.0005, px,
                                    0.00001, time.time()))


class Base(unittest.TestCase):
    def setUp(self):
        if getattr(self, "tmp", None) is not None:
            self.tmp.cleanup()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_cfg(self.root)
        self.transport = MockTransport()
        self.engine = Engine(self.cfg, self.transport, MockFeed())

    def tearDown(self):
        if getattr(self, "tmp", None) is not None:
            self.tmp.cleanup()
            self.tmp = None

    def opens(self):
        return [p for p in self.transport.sent
                if p["position_effect"] == "open"]

    def closes(self):
        return [p for p in self.transport.sent
                if p["position_effect"] == "close"]


class TestPlaceholderLive(unittest.TestCase):
    def _repo(self, root: Path, predicted: dict, sha="a" * 40):
        (root / ".git").mkdir()
        (root / ".git" / "HEAD").write_text(sha + "\n")
        (root / "PREDICTED.json").write_text(json.dumps(predicted))
        return sha[:8]

    def _env(self, commit8):
        return mock.patch.dict(os.environ, {
            "PATH": os.environ.get("PATH", ""), "HOME": str(Path.home()),
            "BOT_LIVE": "1", "BOT_COMMIT8": commit8,
            "BOT_AGENT_HANDLE": "kiwkiw-perps-pro"}, clear=True)

    def test_placeholder_live_ditolak_preflight_boleh(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            c8 = self._repo(root, {
                "handle": "kiwkiw-perps-pro",
                "order": {"client_order_id":
                          "mf1:PLACEHOLDER_BIND_NONCE_44_CHAR_BELUM_BIND"},
                "receipt": {}})
            with self._env(c8):
                with self.assertRaises(ConfigError) as ctx:
                    load_config(root)
                self.assertIn("placeholder", str(ctx.exception))
                # Syarat ke-8: preflight/bind sebelum receipt tetap bisa.
                cfg = load_config(root, allow_unbound=True)
                self.assertTrue(cfg.live)

    def test_receipt_kosong_dan_nonce_sampah_ditolak(self):
        for predicted in (
                {"handle": "kiwkiw-perps-pro",
                 "order": {"client_order_id": "mf1:" + "a" * 40},
                 "receipt": {}},
                {"handle": "kiwkiw-perps-pro",
                 "order": {"client_order_id": "mf1:BUKAN_NONCE"},
                 "receipt": {"id": "x"}}):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                c8 = self._repo(root, predicted)
                with self._env(c8):
                    with self.assertRaises(ConfigError):
                        load_config(root)

    def test_bound_bersih_lulus_kotor_ditolak(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "PREDICTED.json").write_text(json.dumps({
                "handle": "kiwkiw-perps-pro",
                "order": {"client_order_id": "mf1:" + "a" * 40,
                          "symbol": "BTC-USD", "asset_class": "crypto",
                          "side": "buy", "type": "limit",
                          "time_in_force": "gtc", "qty": "0.0001",
                          "limit_price": "1"},
                # Receipt bersih = signed 12 field synthetic (ronde5:
                # receipt echo order adalah kontrak deadlock lama).
                "receipt": {
                    "agent_id": "agt_" + "a1" * 13,
                    "body_hash": "c" * 64,
                    "client_order_id": "mf1:" + "a" * 40,
                    "commitment": "d" * 64, "event_seq": 424242,
                    "key_id": "receipt-" + "e" * 12,
                    "log_origin": "predicted.gg/log",
                    "order_id": "ord_" + "b2" * 13, "seq": 1,
                    "server_time": "2026-12-28T00:00:00.000000Z",
                    "signature": __import__("base64").b64encode(
                        bytes(range(64))).decode(),
                    "version": 1}}))
            (root / ".gitignore").write_text("state.json\nKILL\nFLATTEN\n")
            (root / "README.md").write_text("x\n")
            env = {**os.environ, "GIT_AUTHOR_NAME": "t",
                   "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                   "GIT_COMMITTER_EMAIL": "t@t"}
            subprocess.run(["git", "-C", str(root), "init", "-q"],
                           check=True, env=env)
            subprocess.run(["git", "-C", str(root), "add", "-A"],
                           check=True, env=env)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "x"],
                           check=True, env=env)
            sha = subprocess.run(["git", "-C", str(root), "rev-parse",
                                  "HEAD"], capture_output=True, text=True,
                                 check=True).stdout.strip()
            with self._env(sha[:8]):
                self.assertTrue(load_config(root).live)
                (root / "state.json").write_text("{}")  # diabaikan git
                self.assertTrue(load_config(root).live)
                (root / "README.md").write_text("diubah sesudah commit\n")
                with self.assertRaises(ConfigError) as ctx:
                    load_config(root)
                self.assertIn("kotor", str(ctx.exception))


class TestLeverageLiqFailClosed(Base):
    def test_leverage_hilang_sampah_nol_flatten(self):
        for bad in (None, "sampah", "0", "-1", "NaN", "5"):
            self.setUp()
            pos = good_position()
            if bad is None:
                del pos["leverage"]
            else:
                pos["leverage"] = bad
            self.transport.positions_list = [pos]
            self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], bad)
            self.assertEqual(len(self.closes()), 1, bad)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("leverage", state["halted"] or "")
            self.tearDown()

    def test_likuidasi_hilang_flatten(self):
        pos = good_position()
        del pos["liquidation_price"]
        self.transport.positions_list = [pos]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_jarak_30_entry_tahan_tanpa_flatten_20_flatten(self):
        self.transport.positions_list = [
            good_position(liquidation_price="63000")]  # jarak 30%
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(self.closes(), [])
        self.assertIn("likuidasi", result.blocked or "")
        self.setUp()
        self.transport.positions_list = [
            good_position(liquidation_price="72000")]  # jarak 20%
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)

    def test_qty_sampah_bukan_posisi_nol(self):
        self.transport.positions_list = [good_position(qty="sampah")]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("qty", state["halted"] or "")


class TestDobel4295xx(Base):
    def test_429_pending_bertahan_retry_id_sama(self):
        self.transport.fail_mode = "429"
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(state["pending"]), 1)
        self.assertEqual(state["reject_streak"], 0)
        first = dict(self.transport.sent[0])
        self.transport.fail_mode = None
        self.engine.tick(OPEN_T)  # orders venue kosong: retry id sama
        self.assertEqual(self.transport.sent[1], first)
        cids = [p["client_order_id"] for p in self.transport.sent]
        self.assertEqual(cids[0], cids[1])

    def test_5xx_mendarat_tidak_resend(self):
        self.transport.fail_mode = "5xx"
        self.engine.tick(OPEN_T)
        first = dict(self.transport.sent[0])
        # Ternyata mendarat di venue sebagai accepted.
        self.transport.orders_list = [{**first, "status": "accepted"}]
        self.transport.fail_mode = None
        self.engine.tick(OPEN_T)
        resent = [p for p in self.transport.sent[1:]
                  if p["client_order_id"] == first["client_order_id"]]
        self.assertEqual(resent, [])

    def test_ack_tanpa_status_halt_pending_bertahan(self):
        self.transport.fail_mode = "ack_no_status"
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(state["pending"]), 1)
        self.assertIn("ack status", state["halted"] or "")

    def test_ack_rejected_journal_dibuang_streak(self):
        self.transport.fail_mode = "ack_rejected"
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["pending"], {})
        self.assertGreaterEqual(state["reject_streak"], 1)

    def test_pending_tamper_karantina_tidak_dikirim(self):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1",
                   "symbol": "SOL-PERP.HYPERLIQUID",
                   "asset_class": "crypto", "side": "buy", "type": "market",
                   "time_in_force": "gtc", "qty": "1",
                   "position_effect": "open"}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload, "intent": "w1-x-open",
                             "sent": True}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)
        self.engine.tick(OPEN_T)
        self.assertEqual(
            [p for p in self.transport.sent
             if p["symbol"].startswith("SOL")], [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("karantina", state["halted"] or "")


class TestVenueKlasifikasi(Base):
    def _helper(self, body: str, exit_code=0):
        (self.root / "helper.py").write_text(
            "import sys\n"
            f"sys.stdout.write({body!r})\n"
            f"raise SystemExit({exit_code})\n")
        return HelperTransport(self.cfg)

    def test_envelope_429_5xx_bukan_reject(self):
        for status, exc in ((429, TransportRateLimited),
                            (500, TransportAmbiguous),
                            (503, TransportAmbiguous),
                            (408, TransportAmbiguous),
                            (400, TransportReject),
                            (422, TransportReject)):
            transport = self._helper(json.dumps(
                {"status": status, "body": {"retry_after": "30"}}))
            with self.assertRaises(exc, msg=str(status)):
                transport.place_order({"x": 1})

    def test_exit_nonzero_kode_tak_dikenal_ambigu(self):
        transport = self._helper(json.dumps({"code": "aneh_banget"}), 1)
        with self.assertRaises(TransportAmbiguous):
            transport.place_order({"x": 1})
        transport = self._helper(json.dumps({"code": "invalid_qty"}), 1)
        with self.assertRaises(TransportReject):
            transport.place_order({"x": 1})
        transport = self._helper(json.dumps({"code": "429"}), 1)
        with self.assertRaises(TransportRateLimited):
            transport.place_order({"x": 1})

    def test_bentuk_baca_salah_fail_closed(self):
        cases = [
            ("orders", json.dumps([{"client_order_id": "x"}])),  # bare list
            ("orders", json.dumps({"items": [], "has_more": True})),
            ("positions", json.dumps({"asing": []})),
            ("account", json.dumps([1, 2])),
            ("window", json.dumps({"status": 403, "body": {}})),
        ]
        for method, body in cases:
            transport = self._helper(body)
            with self.assertRaises(TransportAmbiguous, msg=method + body):
                getattr(transport, method)()
        transport = self._helper(json.dumps(
            {"items": [], "has_more": False}))
        self.assertEqual(transport.orders(), [])


class TestFlattenErrorBaca(Base):
    def test_flatten_jalan_saat_orders_account_window_error(self):
        for name in ("orders", "account", "window", "instruments"):
            self.setUp()
            (self.root / "FLATTEN").write_text("1")
            self.transport.positions_list = [good_position()]
            self.transport.read_fail = {name}
            self.engine.tick(OPEN_T)
            self.assertEqual(len(self.closes()), 1, name)
            self.assertEqual(self.opens(), [], name)
            self.tearDown()

    def test_positions_error_tidak_crash_tidak_order(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.read_fail = {"positions"}
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        self.assertTrue(any("positions" in a for a in result.actions))

    def test_pending_close_tidak_dobel_saat_orders_error(self):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": "sell", "type": "market",
                   "time_in_force": "gtc", "qty": "0.001",
                   "position_effect": "close"}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload, "intent": "flatten-x",
                             "sent": True}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.read_fail = {"orders"}
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])


class TestPaceBuffer(Base):
    def _seed_fills(self, fills):
        state = default_state(COMMIT8)
        state["fills"] = fills
        state["tagged_accepted"] = fills
        save_state(self.cfg.state_file, state)

    def test_makeup_hanya_simbol_yang_dibutuhkan(self):
        for fills, expected_opens in ((8, 2), (9, 1), (10, 1),
                                      (11, 0), (12, 0)):
            self.setUp()
            self._seed_fills(fills)
            self.engine.tick(MAKEUP_T)
            self.assertEqual(len(self.opens()), expected_opens, fills)
            self.tearDown()

    def test_pace_tak_terkejar_entry_berhenti_close_jalan(self):
        self.transport.positions_list = [good_position()]
        late = datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc)
        result = self.engine.tick(late)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)  # close makeup/jendela
        self.assertIn("pace", " ".join(result.actions) + (result.blocked or ""))

    def test_tagging_untagged4_tak_terkejar(self):
        self.transport.orders_list = [receipt_bind_row()] + [
            {"client_order_id": "", "status": "accepted"}] * 4
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertIn("untagged", result.blocked or "")


class TestInstrumentsTerikat(Base):
    def test_instrument_buruk_entry_stop(self):
        variants = []
        base = good_instruments()
        for mutate in (
                lambda i: i.update(tradable=False),
                lambda i: i.update(instrument_type="spot"),
                lambda i: i.update(asset_class="stock"),
                lambda i: i.update(min_qty="1"),
                lambda i: i.update(min_notional="100000"),
                lambda i: i.pop("max_leverage"),
                lambda i: i.update(default_leverage="5"),
                lambda i: (i.pop("min_qty"), i.pop("qty_increment"))):
            inst = [dict(x) for x in base]
            for x in inst:
                mutate(x)
            variants.append(inst)
        for inst in variants:
            self.setUp()
            self.transport.instruments_list = inst
            result = self.engine.tick(OPEN_T)
            self.assertEqual(self.opens(), [], inst)
            self.assertIsNotNone(result.blocked)
            self.tearDown()

    def test_tanpa_instruments_close_tetap_jalan(self):
        class NoInst(MockTransport):
            instruments = None
        self.transport = NoInst()
        self.engine = Engine(self.cfg, self.transport, MockFeed())
        self.transport.positions_list = [good_position()]
        self.engine.tick(CLOSE_T)
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.opens(), [])

    def test_qty_increment_bulat_turun(self):
        inst = good_instruments()
        for x in inst:
            x["qty_increment"] = "0.0001"
        self.transport.instruments_list = inst
        self.engine.tick(OPEN_T)
        for p in self.opens():
            steps = float(p["qty"]) / 0.0001
            self.assertAlmostEqual(steps, round(steps), places=6)

    def test_preflight_ok_dan_problems(self):
        report = preflight_instruments(self.transport)
        self.assertTrue(report["ok"], report)
        self.transport.instruments_list[0]["tradable"] = False
        report = preflight_instruments(self.transport)
        self.assertFalse(report["ok"])
        self.assertTrue(any("tradable" in p for p in report["problems"]))
        self.assertEqual(validate_instrument(good_instruments()[0], BTC), [])


class TestWindowStateFailClosed(Base):
    def test_window_gates_hilang_entry_stop_flatten_jalan(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.gates = {"window_fills": 3}
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.opens(), [])

    def test_state_pending_tamper_ditolak(self):
        state = default_state(COMMIT8)
        state["pending"] = {"mf1.x.1": {"payload": {}, "intent": "a"}}
        save_state(self.cfg.state_file, state)
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)


if __name__ == "__main__":
    unittest.main()


class TestRetryOpenGerbang(Base):
    def _seed_pending(self, effect, side):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": side, "type": "market",
                   "time_in_force": "gtc", "qty": "0.001",
                   "position_effect": effect}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload,
                             "intent": f"w1-{BTC}-{effect}",
                             "sent": False}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)

    def test_retry_open_ditahan_kill_close_jalan(self):
        (self.root / "KILL").write_text("1")
        self._seed_pending("open", "buy")
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        self.setUp()
        (self.root / "KILL").write_text("1")
        self._seed_pending("close", "sell")
        self.transport.positions_list = [good_position()]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
