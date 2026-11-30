# Oracle MCP — local, scoped governance

Install neither a service nor a Cherry entry automatically. This checkout is the
local source; first use the approved sibling Intel checkout and locked extras:

```bash
cd /home/alin/_repos/oracle-trading
UV_NO_ENV_FILE=1 uv sync --frozen --all-extras --all-groups
UV_NO_ENV_FILE=1 .venv/bin/oracle-mcp --help
```

## Cherry Studio configuration (stdio preferred)

In **Settings → MCP Servers**, add a named local **STDIO** server. Use the absolute
command path, no shell, and these arguments/environment. Equivalent import JSON:

```json
{
  "mcpServers": {
    "oracle-mcp": {
      "type": "stdio",
      "command": "/home/alin/_repos/oracle-trading/.venv/bin/oracle-mcp",
      "args": ["--transport", "stdio"],
      "env": {
        "UV_NO_ENV_FILE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "ORACLE_PAPER_READ_DSN": ""
      }
    }
  }
}
```

The executable and args were verified by a real MCP initialization/list-tools
handshake from a foreign cwd. Cherry registration itself was **not** performed.
Start with the DSN blank. Only if approved for that account, inject the dedicated
`oracle_reader` DSN using a private environment/launcher, not inline in shared JSON.
The reader transaction and role grant check are shared with Intel; the effect is
limited to SELECT. The server never accepts SQL, provides a writer fallback, or
fetches new market data. Configure only with access to this trusted checkout; the
verification tool executes its checked-in scripts/tests, not arbitrary commands.

SSE is optional, loopback only: `.venv/bin/oracle-mcp --transport sse --port 8765`.
Set a distinct, private `ORACLE_MCP_SSE_TOKEN` (24 or more URL-safe characters) in the
process environment. A reviewed local client uses `http://127.0.0.1:8765/sse` with
`Authorization: Bearer <private token>` on both the stream and messages requests.
Do not publish the endpoint or token. No permanent listener was started for this
refactor.

## Operating boundaries

- Health, markout and radar tools expose local snapshots. Unobserved/missing data
  stays unavailable/null. No tool closes an AC or changes mode. Radar contacts only
  the five watchlist repositories via GitHub metadata when its **separate** timer
  script is invoked. MCP reads its reports but does not trigger the radar.
- Verification selects exactly Ruff, strict mypy, `lint-imports`, `pytest -m "not integration"`,
  or audit. Python tools must be installed in the project's venv. Linux user/mount/
  network namespace support and `ip`/`mount` are needed; there is no unsafe fallback.
  The child environment is sanitized; raw subprocess/driver diagnostics are not tools' output.
- ADR drafts are confined to `docs/ADR/drafts/`; plans to `reports/proposals/`. Plans
  are non-executable `PRUNE`, `HARDEN` or `EXTRACT` records for a verifiably open gap:
  300 estimated LOC max, no new core dependencies, three per UTC ISO week.
  No tool overwrites a draft, executes a plan, talks to a broker, or authorizes a trade.
