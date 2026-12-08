[English](README.md) | [Tiếng Việt](README.vi.md)

# solana-dev-tracer

Trace where a Solana token developer's funds come from and where they go, then draw the result as an offline interactive bubble map.

[![tests](https://github.com/ducle20032024/solana-dev-tracer/actions/workflows/tests.yml/badge.svg)](https://github.com/ducle20032024/solana-dev-tracer/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
[![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![Example bubble map built from synthetic data, with an English reading guide](docs/sample-map.en.png)

*Example data: every address in the image is synthetic, not a real wallet. The map page itself has a Vietnamese interface. The English glossary under the screenshot is hand-written documentation added outside the app (rebuild with `python tools/make_sample_map_en.py`). It is not program output and not Grok output. The unmodified screenshot is [`docs/sample-map.png`](docs/sample-map.png). Open [`docs/sample-map.html`](docs/sample-map.html) in a browser, or rebuild it with `python tools/make_sample_map.py`.*

> Read-only research tool. It only reads public blockchain data. It never signs or sends a transaction and never asks for a private key or seed phrase. **Not financial advice.**

## Built with Grok

The author does not code. This tool was specified in plain language and built, reviewed and tested by Grok-based assistants, with tests, CI and privacy scans as gates (see [docs/BUILT_WITH_GROK.md](docs/BUILT_WITH_GROK.md)). At runtime, an **optional** `--grok-explain` flag (off by default) asks Grok to explain a finished map in plain language; see [Optional: Grok explanation](#optional-grok-explanation). A one-page walkthrough is in [docs/GUIDE_EN.md](docs/GUIDE_EN.md).

## Why / What it does

Meme-coin rugs are rarely one wallet. A developer is often funded, splits SOL across fresh wallets, launches, then moves funds through a few hops to an exchange. On a block explorer that history is hundreds of rows. This tool follows the money and puts the links on one map.

- **Multi-hop tracing, both directions.** Follows SOL, WSOL, USDC and USDT upstream (who funded the developer) and downstream (where the money went). A branch stops at a known exchange, a known service, a busy hub wallet, or a safety cap.
- **Flags and shared wallets.** Rule-based flags (red / orange / yellow) mark splits to many fresh wallets, cash-outs toward an exchange, dormant wallets that wake up, large recent transfers, and wallets reached from two or more developers you list. You can pin or override any flag by hand.
- **New-coin alerts.** Detects when a listed developer, or a wallet in its cluster, creates a new token (pump.fun and other launchpads) and writes the event to `alerts.csv`.
- **Offline bubble map and home page.** One HTML map per developer, a merged overview, and `output/index.html` with alerts, run-to-run diffs and wallet search. Maps use [vis-network](https://visjs.github.io/vis-network/) and run without a network connection.
- **Incremental and credit-aware.** A local SQLite cache means later runs only fetch new transactions. A credit budget helps protect a free-tier Helius key. Windows users can double-click `run.bat`; Linux and macOS can use `run.sh`.

## Quick start

You need **Python 3.10 or newer**. A Helius API key is recommended ([dashboard.helius.dev](https://dashboard.helius.dev), free tier is enough to try). Without a key the tool falls back to the public Solana RPC, which is very slow and only good for a short test.

**Windows** (Command Prompt):

```bat
git clone https://github.com/ducle20032024/solana-dev-tracer.git
cd solana-dev-tracer
copy .env.example .env
notepad .env
run.bat
```

In `.env`, set `HELIUS_API_KEY=` (or `RPC_URL=`). Then `run.bat` creates `.venv`, installs dependencies, and opens a menu.

**Linux / macOS:**

```bash
git clone https://github.com/ducle20032024/solana-dev-tracer.git
cd solana-dev-tracer
cp .env.example .env   # then set HELIUS_API_KEY=
chmod +x run.sh && ./run.sh
```

`run.sh` creates `.venv` if needed and copies `.env.example` to `.env` when `.env` is missing. Never commit `.env`.

On the first run, `dev_wallets.json` and a few other files are created from `*.example` templates. Put the developer wallets you want to trace in `dev_wallets.json`. The example file only contains synthetic placeholders.

```json
{
  "<developer wallet address>": {"label": "Dev of token XYZ", "depth": 0}
}
```

Useful commands (or pass the same flags to `run.bat` / `run.sh`):

| Command | Effect |
|---|---|
| `python trace.py --open` | Trace every listed developer and open the overview |
| `python trace.py --wallet <addr>` | Trace only this developer |
| `python trace.py --holders <mint> --hours 72` | Holder scan for one token |
| `python trace.py --offline` | Redraw from the local cache, no network |
| `python trace.py --grok-explain` | Also save a plain-language Grok explanation next to each map (optional, off by default; needs `XAI_API_KEY`) |
| `python trace.py --help` | Every option |

The on-screen interface and the full guide ([`docs/HUONG_DAN_CHI_TIET.md`](docs/HUONG_DAN_CHI_TIET.md)) are in Vietnamese.

## How it works

```mermaid
flowchart LR
  A[Dev wallets you list] --> B[Read-only RPC]
  B --> C["Trace SOL, WSOL, USDC, USDT both ways"]
  C --> D{"Stop at exchange, known service, busy hub, or cap"}
  D --> E["Flags, shared wallets, new-coin alerts"]
  E --> F[Offline HTML bubble map]
```

Results go to `output/` (git-ignored): `index.html`, `tong_hop.html`, `vi_chung.csv`, `alerts.csv`, per-developer map folders, and holder-scan reports.

## Optional: Grok explanation

By default this project makes **no** call to the xAI or Grok API. If you add `--grok-explain`, then after a map is saved the tool asks Grok (xAI) to explain it in plain language:

```bash
python trace.py --grok-explain              # Vietnamese (default)
python trace.py --grok-explain --grok-lang en
```

- **Setup.** Put `XAI_API_KEY=` in `.env` (see `.env.example`) or in the environment. `XAI_MODEL=` overrides the default model `grok-4.7`. The key is never printed or logged; error text is masked.
- **What is sent.** One `POST` to `https://api.x.ai/v1/chat/completions` with a compact summary of **public on-chain data only**: wallet addresses, SOL amounts, hop depth, counts and flag colours of the largest wallets and transfers. The request is capped at about 12 KB, so large maps are truncated. Your label files, wallet labels and notes, flag reasons, local paths, run settings and keys are **not** sent. A one-line notice is printed before every call.
- **What you get.** A Markdown file next to the map, for example `output/<developer>/<map>.grok-en.md`. It is a plain-language reading of the data, not proof of anything.
- **If anything fails** (no key, network error, timeout, bad reply) the explanation is skipped and the map is unaffected.
- The unit tests mock the HTTP call. This option has not been live-tested with a real xAI key, so try it on one small map first.

The rest of the tool only reads public chain data through your RPC. It was designed and built with Grok-powered AI coding agents; the result is plain Python you can read and run locally.

Third-party: `vendor/vis-network.min.js` is [vis-network](https://github.com/visjs/vis-network), dual-licensed under Apache-2.0 and MIT.

## Safety and privacy

- **Research only, not financial advice.** Nothing this tool produces is a recommendation to buy or sell any token. "Shared funder", "split" and "exchange deposit" are behaviour patterns, not proof. Two developers can share a funder by coincidence (for example a popular bot or a bridge). Always check a flag on an explorer before you act on it.
- Keys stay in `.env` (already git-ignored). `.env.example` has placeholders only. Never commit `.env` or a private wallet list (`dev_wallets.json` is git-ignored and filled in from an example on first run).
- Sample maps, fixtures and example wallet files in this repository are de-identified or synthetic. They are not real user wallets or real coin names.
- The tool only reads public chain data through your RPC (Helius, another RPC you set, or the public Solana endpoints). It does not sign transactions and does not ask for a private key. The only other network call is the optional, off-by-default `--grok-explain` described above.
- Exchange and service lists only cover wallets with a public source. Unknown deposit addresses look like ordinary wallets. Coverage also depends on your RPC plan: on a free tier, very busy wallets may be sampled, and the map is marked **CHƯA QUÉT HẾT** (not fully scanned) when a cap is hit. Only Solana is supported, and only SOL, WSOL, USDC and USDT transfers are followed.

## Tests and CI

```bash
pip install -r requirements-dev.txt
pytest -q
```

All RPC calls are mocked: tests run offline and do not need an API key. On this tree the suite reports **585 passed, 4 skipped**. The four skipped tests need Playwright for optional HTML-map checks; GitHub Actions does not install Playwright, so they skip in CI too.

CI is [`.github/workflows/tests.yml`](.github/workflows/tests.yml): `ruff check --select E9,F .` and `pytest -q` on Python **3.10** and **3.12**.

## Roadmap

There is no separate public roadmap file. Sensible next steps, with no promise of dates:

- Keep traces, flags and maps current as launchpads and RPC APIs change.
- Optional English UI (the menus and detailed guide are Vietnamese today).
- Optional Windows runner in CI (CI today is Ubuntu only).

## License

[MIT](LICENSE). Copyright (c) 2026 ducle20032024. Use at your own risk.
