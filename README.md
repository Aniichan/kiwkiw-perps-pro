# kiwkiw-perps-pro

Agent: Kiwkiw Perps Pro!

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Aniichan/kiwkiw-perps-pro/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Aniichan/kiwkiw-perps-pro/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Bot probe paper-trading perpetuals predicted.gg untuk race
`predicted-perps-week-01` di make.fun: eksposur sangat kecil, leverage
efektif 1x, kontrol likuidasi/funding/fee di depan. Tujuan terukur
probe mekanik (fills, tagging, flatten, rem terukur), bukan janji menang.

## Run it

```sh
python3 main.py
```

Entrypoint menyalin `PREDICTED.json` (bukti bind agent) ke `/output/`.
Trading dijalankan bot Python di VM operator:

```bash
python3 -m unittest discover -s tests   # unit+hostile, mock, nol jaringan
python3 run_bot.py --once               # satu tick dry-run (default)
BOT_LIVE=1 BOT_COMMIT8=<HEAD8 final> python3 run_bot.py --preflight
BOT_LIVE=1 BOT_COMMIT8=<HEAD8 final> python3 run_bot.py --live --once
python3 scripts/bind.py --makefun-account-id <id> --agent-id <id>  # dry-run
```

## Desain probe

- Race: window 27 Des 2026 06:48 WIB - 3 Jan 2027 06:48 WIB, gate
  `window_fills >= 10`, `pre_window_fills == 0`,
  `out_of_class_fills == 0` (perp saja), tagged `mf1.<commit8>.<n>`
  >= 80%, rank MPPM gamma=10, zona bayar hanya MPPM > 0.
- Size: notional efektif gross <= 0,2% equity venue, <= 0,1%/simbol,
  cap absolut $200 beku, maks 2 simbol long-only
  (BTC/ETH-PERP.HYPERLIQUID, wajib terbukti tradable+perp saat preflight).
- Leverage: OrderRequest venue tidak punya field leverage; leverage
  turunan notional dan terbaca balik di posisi venue. Leverage/jarak
  likuidasi tidak terbaca atau leverage > 1 = fail-closed: halt entry
  + flatten qty-exact. Jarak likuidasi < 50% entry tahan, < 25% flatten.
- Pace: target 12 fills = 2 simbol x 3 jendela holding >= 12 jam x
  open+close, plus jendela makeup 2 Jan hanya untuk simbol yang
  dibutuhkan mengejar target bila leg gagal (buffer pace). Pace tak
  terkejar gate 10 = entry berhenti. Flat >= 6 jam sebelum deadline,
  nol open baru < 12 jam sebelum deadline. Tanpa splitting manufaktur.
- Instruments terikat entry tiap tick (bukan cuma preflight): simbol
  wajib perp+crypto+tradable, min_qty/min_notional + qty_increment +
  leverage cap terbukti (baris dobel/alias konflik = STOP, alias null
  tidak menutupi alias lain), qty Decimal dibulatkan turun ke
  increment dan tidak pernah rounding naik melewati cap gross
  (gross menghitung max(market_value, qty x mark) + reserve pending
  open); min venue di atas cap probe = STOP, size tidak dinaikkan.
  Preflight exit 0 hanya bila instruments+equity+positions+orders+
  purity window+feed bersih dan receipt bind terbukti di orders venue.
- Stop skala probe: rugi kumulatif >= 0,05% equity, fee > 0,02%
  equity, gerak merugikan >= 10% dari entry, funding proyeksi
  > 10bp notional per jendela, reject beruntun 2x.
- Feed Hyperliquid publik (l2Book + mark/funding): stale > 15 dtk,
  crossed, spread > 20bp, atau mark menyimpang > 1% = nol order baru.
- Idempotensi: journal payload+tag ditulis+fsync sebelum kirim, satu
  kiriman per maksud, pending memblokir plan sejenis, 429/408/5xx/
  timeout = journal dipertahankan (bukan reject), berhenti + reconcile
  orders tuntas, retry hanya payload+id persis sama; ack tanpa status
  eksplisit = halt. Orders venue non-terminal per simbol (selain bind
  resting persis) memblokir retry/flatten/window-close/open baru simbol
  itu, isi tak terbukti/status asing = halt, tanpa simbol terbaca =
  blokir semua kiriman. Payload probe hanya market qty-exact (notional
  tanpa qty dan market+limit_price ditolak), ack/reconcile wajib echo
  persis termasuk filled_qty konsisten status (filled penuh tapi
  status resting, atau filled tanpa filled_qty, = halt). Seed nomor
  tag dari orders venue, lock satu proses, state corrupt/tamper
  (termasuk quarantined_pending rusak) = tombstone/karantina.
- Flatten keselamatan tidak macet oleh error baca orders/account/
  window/instruments/feed/kill/halt/state corrupt (pengecualian:
  order venue non-terminal simbol itu terbaca hidup = flatten ditahan
  anti close kedua/flip sampai terminal/reconcile): positions dibaca
  independen, error baca lain hanya memblokir entry, state corrupt
  dikarantina utuh lalu flatten-only dengan entry halted (reset
  manual), qty venue notasi ilmiah (1e-3) dan posisi dobel simbol
  sama di-flatten qty total exact. Positions tidak terbaca =
  tidak menebak qty, entry STOP, retry tick berikut. Retry open
  ditahan KILL/FLATTEN/forced-flat/no-open-12j/cutoff jendela;
  ack wajib menggemakan symbol/side/qty/position_effect persis.
- Kill: file `KILL` menghentikan entry (reconcile tetap jalan);
  file `FLATTEN` menutup semua posisi qty-exact venue.
- Nol env API key: key agent hanya di Secure Vault/helper, bot tidak
  pernah melihatnya. Dry-run default; live trading wajib commit8 ==
  HEAD repo, handle == `PREDICTED.json`, receipt bind signed asli
  persis 12 field whitelist + nilai terbukti (receipt palsu
  {"id": ...} dan receipt bentuk echo order ditolak, placeholder
  ditolak), dan worktree bersih (kode jalan persis commit yang ditag).
  Ack/order venue whitelist echo payload + filled_qty + metadata
  9 field (fees 0 saat belum fill, extended_hours False, order_class
  simple); alias quantity/filled_quantity, notional, leverage, dan
  field asing ditolak. Bind: journal raw ack ditulis+fsync sebelum
  validasi, receipt hanya dari ack.receipt, existing mf1: di venue
  tanpa receipt = STOP nol order kedua (receipt tidak bisa
  direkonstruksi dari orders), rerun hanya recovery raw ack journal.
  Payload bind terverifikasi kit resmi current 28 Des 2026
  (bundle_sha256 e28e9e41…ffe3f; starter/python/bind.py sha256
  manifest == tarball 078387d5…8814; default BTC-USD crypto buy
  limit 0.0001 @ $1 gtc). Identitas pra-kirim: account UUID +
  agent agt_ + handle + account venue agent_id == --agent-id
  wajib terbukti sebelum journal/POST, selain itu STOP nol order.
  Fill tagged simbol/kelas asing tidak terhitung pace + halt.
  Identitas trading terikat receipt: expected agent hanya dari
  receipt.agent_id (nol env override); identitas account dibaca
  SEBELUM reconcile — account agent_id asing/hilang, handle asing,
  receipt tak terikat, atau account error = reconcile ditahan
  (state nol kontaminasi orders agent lain), account asing/unbound
  = nol kiriman apa pun tick itu (open/retry/close/flatten),
  preflight sama. Fill tagged terhitung hanya identitas lengkap
  (expected terikat receipt + agent persis receipt + metadata
  9 field hadir semua dan sah + nol field asing market), selain
  itu tidak terhitung + halt; ack/pending echo wajib agent_id
  persis receipt (hilang = beda, pending utuh). Existing bind
  near-miss mf1: sesudah normalisasi NFKD + buang semua invisible/
  format/control/whitespace Unicode (U+2060 dkk), cid mengandung
  karakter itu, cid whitespace-only, dan dry-run bind identitas
  sampah ditolak STOP nol order kedua. Bind resting yang
  dikecualikan engine/preflight hanya cid receipt persis; bind
  mf1: lain status apa pun (terminal cancelled/expired/filled
  termasuk near-miss invisible) = halt entry + preflight tidak
  ok pra/sesudah bound (flatten qty-exact tetap jalan), bind
  receipt sendiri tidak resting persis juga halt. Cid terminal
  bukan string atau kosong/whitespace/invisible (termasuk
  tersisip/kosong sesudah normalisasi) bind-shaped juga halt
  entry + preflight tidak ok pra/sesudah bound. Combining mark
  Mn/Me tersisip di cid mana pun (asing/tagged sendiri/receipt,
  terminal maupun non-terminal) vonis sama di engine/preflight/
  bind: halt/STOP, cid polos tetap jalan, flatten tetap jalan.
  tagged_accepted hanya naik untuk identitas lengkap (agent
  persis receipt + race persis + qty/filled_qty konsisten status
  + nol field asing + metadata 9 hadir sah untuk terminal/
  partial, dinilai per baris mentah); tagged metadata/identitas
  asing atau tak lengkap tidak naik + halt.
  Symbol near-miss strip/upper di order/posisi venue memblokir
  flatten simbol itu; cancelled/expired partial men-flatten sisa
  qty-exact venue dengan intent tidak done; reconcile filled wajib
  filled_qty penuh. Preflight feed wajib lolos validate_quote
  penuh (crossed/stale/spread/mark), bukan hanya symbol cocok.

Status: handle `kiwkiw-perps-pro`, BELUM BIND pada commit awal
(placeholder), belum submit/order race; commit final dengan receipt
asli dibekukan sebelum order race pertama.

---
<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
