# Built with Grok

This page explains how `solana-dev-tracer` was made. In short: **the author does not write code.** They describe what they want in plain language, and Grok-based assistants do the programming, reviewing and testing. The author decides, runs the tool, and reports what they see.

## How the work is steered

The author works only with plain-language requests, in a chat. Typical requests look like this (generic examples, not real messages and not real data):

- "I want to paste a developer's wallet and see where the money came from and where it went, as a map I can open in a browser."
- "Stop following the money when it reaches a known exchange. Don't guess past that."
- "If a scan hit a limit, say so on the map instead of pretending it is complete."
- "Add an optional button that asks Grok to explain the map in plain language. It must be off by default and must not send my notes or keys."
- "Before this goes public, make sure no real wallets, coin names or keys are anywhere in the repo."

The assistants turn requests like these into code, tests and documentation. When something is unclear, they ask a question or state an assumption, and the author answers in plain words.

## Two assistants, one writes and one reviews

Work goes through a simple loop with two assistants:

1. **Writer.** One assistant makes the change on a local copy: code, tests, docs.
2. **Reviewer.** A second assistant reads the result with fresh eyes. It checks the diff, runs the checks, and lists problems.
3. **Must-fixes block.** Anything the reviewer marks as a *must-fix* stops the change. The writer fixes it and the reviewer checks again. Smaller suggestions are noted but do not block.
4. Only after the reviewer approves does the author decide whether the change is published.

The point is that the person who wrote a change is never the only one who checked it, and the author does not need to read the code to get that safety.

## Gates every change must pass

- **Tests.** The unit test suite runs fully offline. Every RPC and HTTP call is mocked, so tests need no network and no API keys.
- **CI.** GitHub Actions runs `ruff` (syntax and undefined-name checks) and `pytest` on Python 3.10 and 3.12.
- **Privacy scans.** Tests scan the whole repository for key-shaped strings and for a denylist stored as one-way hashes, so the test itself never spells out a forbidden name. A separate scan checks the git history before anything is published.
- **Synthetic data only.** Sample maps, fixtures, screenshots and example files use made-up wallets, amounts and names. No real wallets, coin names, user statistics or keys belong in the public repository.

## What Grok does at runtime

Nothing by default. With the optional `--grok-explain` flag, the tool sends a compact summary of **public** on-chain data (wallet addresses, SOL amounts, hop depth, counts; about 12 KB at most) to `https://api.x.ai/v1/chat/completions` and saves a plain-language explanation next to the map, in English or Vietnamese (`--grok-lang`). Label files, notes, flag reasons, local paths and keys are never sent, the key is never printed, and any error just skips the explanation. A one-line notice is shown before each call.

The unit tests mock the xAI API. This option has not been live-tested with a real xAI key, so try it on one small map first.

## Limits

This is research tooling and **not financial advice**. Patterns such as "shared funder", "split" or "exchange deposit" are hints, not proof of anything about a person.
