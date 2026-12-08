# Quick guide (English)

A one-page walkthrough of `solana-dev-tracer`. The on-screen messages and the long guide ([`HUONG_DAN_CHI_TIET.md`](HUONG_DAN_CHI_TIET.md)) are in Vietnamese; this page is the English summary. Research only, **not financial advice**.

## 1. What it does

Give it the wallet of a token developer. It reads public Solana transactions, follows SOL, WSOL, USDC and USDT **upstream** (who funded the wallet) and **downstream** (where the money went), and stops at known exchanges, known services and very busy hub wallets. The result is an offline, interactive bubble map you open in a browser.

## 2. Set up (about 5 minutes)

1. Install Python 3.10 or newer.
2. Get a free Helius API key at [dashboard.helius.dev](https://dashboard.helius.dev). Without a key the tool falls back to the public Solana RPC, which is much slower.
3. Copy `.env.example` to `.env` and fill in `HELIUS_API_KEY=`. Never share or commit `.env`.
4. Windows: double-click `run.bat`. Linux/macOS: `chmod +x run.sh && ./run.sh`. Either one creates a virtual environment, installs the requirements and opens a menu.

## 3. Trace a developer

1. On the first run, `dev_wallets.json` is created from `dev_wallets.example.json`. Replace the example entry with the wallet you want to trace:
   `{"<developer wallet address>": {"label": "Dev of token XYZ", "depth": 0}}`
2. Run `python trace.py --open` (or use the menu).
3. Open `output/index.html` for the overview, or the map file inside `output/<developer>/`.

## 4. Read the map

- **Big bubbles** moved more SOL. **Arrows** are transfers; hover for amounts and counts.
- **Exchange** bubbles are where a branch stops at a known exchange wallet.
- **Split** (dashed border): one wallet sent funds to many fresh wallets.
- **Shared** wallet (star): reached from two or more developers. This can be a coincidence, for example a popular bot or bridge.
- **Flags** (red / orange / yellow) mark rule-based patterns. They are hints, not proof. Check them on a block explorer.
- A map marked **CHƯA QUÉT HẾT** (not fully scanned) hit a cap; results may be incomplete.

## 5. Optional: a plain-language explanation from Grok

```bash
python trace.py --grok-explain --grok-lang en
```

Off by default. It needs `XAI_API_KEY` in `.env` or the environment (`XAI_MODEL` overrides the default `grok-4.7`). It sends only a compact summary of **public** on-chain data (addresses, SOL amounts, hop depth, counts) to `api.x.ai`, about 12 KB at most. No label files, notes, local paths or keys are sent, and a notice is printed first. The reply is saved as `<map>.grok-en.md` next to the map. If anything fails, the explanation is skipped and the map is untouched.

## 6. Other useful commands

| Command | Effect |
|---|---|
| `python trace.py --wallet <addr>` | Trace one developer only |
| `python trace.py --holders <mint> --hours 72` | Holder scan for one token |
| `python trace.py --offline` | Redraw from the local cache, no network |
| `python trace.py --help` | Every option |

## 7. Privacy and safety

The tool only reads public chain data. It never signs or sends a transaction and never asks for a private key or seed phrase. Keep `.env`, `dev_wallets.json` and `output/` private; they are git-ignored.
