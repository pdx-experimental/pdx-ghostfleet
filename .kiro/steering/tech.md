---
inclusion: always
---

# Tech and conventions

- Windows 11, PowerShell. Use `;` to chain commands. Use `.venv\Scripts\python.exe`.
- Python 3.12, `src/ghostfleet` layout, pydantic v2 models for all contracts, `httpx` for providers, SQLite (stdlib) for domain ledgers only. Job state belongs to the Engine.
- Providers implement small protocols in `providers/base.py`. Adding a provider means one adapter file plus one registry entry, with no change to scheduler code.
- Every provider has a Mock implementation that works offline. The full demo must pass in Mock mode with no keys.
- Property-based tests (Hypothesis) are required for: router policy, quota and spend ledger, Work Order to Engine plan compiler.
- Run tests with `.venv\Scripts\python.exe -m pytest`. Lint with `ruff`.
- Keep commits small and frequent. Commit messages describe the behavior added.
- `pdx-local-ai` is reached only through its MCP stdio tools. Never read or write its SQLite files.
