"""Feed quote perp Hyperliquid publik (venue tidak kirim market data).

Sumber: POST https://api.hyperliquid.xyz/info l2Book (bid/ask) +
metaAndAssetCtxs (markPx, funding per jam). Fetcher diinjeksi supaya tes
mock nol jaringan. Gerbang: finite, tidak crossed, umur <= 15 dtk,
spread <= 20bp, mark menyimpang >1% dari mid = tahan. Feed gagal/stale =
nol order baru tick itu; last trade tidak pernah jadi cadangan.
Status live feed: BELUM DITES sampai preflight operator membaca respons
nyata; bentuk respons di bawah dari kontrak publik Hyperliquid dan
divalidasi keras (bentuk beda = FeedError, fail-closed).
"""
from __future__ import annotations

import json
import math
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .config import QUOTE_MAX_AGE_S, QUOTE_MAX_SPREAD_BP

COIN = {"BTC-PERP.HYPERLIQUID": "BTC", "ETH-PERP.HYPERLIQUID": "ETH"}
INFO_URL = "https://api.hyperliquid.xyz/info"


class FeedError(RuntimeError):
    pass


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    mark: float
    funding_hourly: float  # rate per jam, tanda apa adanya
    ts: float              # epoch detik saat quote diterima

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


def _num(name: str, raw: object) -> float:
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise FeedError(f"{name} bukan angka: {raw!r}") from exc
    if not math.isfinite(value):
        raise FeedError(f"{name} tidak finite: {raw!r}")
    return value


def validate_quote(q: Quote, now: float | None = None) -> Quote:
    now = time.time() if now is None else now
    for name in ("bid", "ask", "mark"):
        v = getattr(q, name)
        if not math.isfinite(v) or v <= 0:
            raise FeedError(f"{name} invalid: {v!r}")
    if not math.isfinite(q.funding_hourly):
        raise FeedError("funding tidak finite")
    if q.bid >= q.ask:
        raise FeedError(f"book crossed/locked: bid {q.bid} ask {q.ask}")
    age = now - q.ts
    if age < -2:
        raise FeedError(f"timestamp quote di masa depan: umur {age:.1f}dtk")
    if age > QUOTE_MAX_AGE_S:
        raise FeedError(f"quote stale: umur {age:.1f}dtk > {QUOTE_MAX_AGE_S}")
    spread_bp = (q.ask - q.bid) / q.mid * 10_000
    if spread_bp > QUOTE_MAX_SPREAD_BP:
        raise FeedError(f"spread {spread_bp:.1f}bp > {QUOTE_MAX_SPREAD_BP}bp")
    if abs(q.mark / q.mid - 1) > 0.01:
        raise FeedError("mark menyimpang >1% dari mid")
    return q


def parse_hyperliquid(symbol: str, book: object, ctxs: object,
                      ts: float) -> Quote:
    coin = COIN.get(symbol)
    if coin is None:
        raise FeedError(f"simbol tanpa mapping feed: {symbol}")
    try:
        levels = book["levels"]  # type: ignore[index]
        bid = _num("bid", levels[0][0]["px"])
        ask = _num("ask", levels[1][0]["px"])
        meta, contexts = ctxs  # type: ignore[misc]
        idx = [u["name"] for u in meta["universe"]].index(coin)
        ctx = contexts[idx]
        mark = _num("markPx", ctx["markPx"])
        funding = _num("funding", ctx["funding"])
    except FeedError:
        raise
    except Exception as exc:
        raise FeedError(f"bentuk respons feed tidak dikenal: {exc}") from exc
    return validate_quote(Quote(symbol, bid, ask, mark, funding, ts), now=ts)


def http_fetcher(url: str, body: dict) -> object:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": "kiwkiw-perps-pro/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


class HyperliquidFeed:
    def __init__(self, fetcher: Callable[[str, dict], object] = http_fetcher):
        self.fetcher = fetcher

    def quote(self, symbol: str) -> Quote:
        coin = COIN.get(symbol)
        if coin is None:
            raise FeedError(f"simbol tanpa mapping feed: {symbol}")
        book = self.fetcher(INFO_URL, {"type": "l2Book", "coin": coin})
        ctxs = self.fetcher(INFO_URL, {"type": "metaAndAssetCtxs"})
        return parse_hyperliquid(symbol, book, ctxs, time.time())
