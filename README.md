<p align="center" style="bold">Binsmith</p>
<p align="center">
An agent that accumulates small CLI tools in a persistent workspace.
<img width="90%" height="90%" alt="Binsmith" src="https://github.com/user-attachments/assets/6d42d9d4-652c-45a5-b880-35bc0a62152a" />
</p>

Most chat-style agents are “stateless” in the sense that they don’t leave behind reusable artifacts. Binsmith turns repeated work into standalone scripts kept under `bin/` (persisting across sessions and projects), so later tasks compose existing tools instead of re-solving the same problem.

Binsmith is distributed as a [Lattis](https://github.com/caesarnine/lattis) plugin and connects directly to the shared Lattis daemon (`~/.lattis/`).

## Quick start

```bash
export GEMINI_API_KEY=... # see below for other providers
uvx binsmith
```

This connects to (or starts) the shared Lattis daemon on `http://127.0.0.1:7700` and opens the TUI for your current project directory with Binsmith as the default agent. The Web Workspace UI is available at `http://127.0.0.1:7700` (including a live **Toolkit** tab inside the right-hand Inspector drawer).

By default, Binsmith shares a single global toolkit across all workspaces (`~/.binsmith/workspace/` if already present, otherwise `~/.lattis/plugins/binsmith/`), while running `bash` commands inside whichever project workspace your thread belongs to.

To layer project-local tools ahead of your global toolkit in the current repository:

```bash
uvx binsmith --project
```

This initializes `.binsmith/bin/` in the current project and prepends it ahead of your global `bin/` on `PATH`—without splitting your daemon or thread history.

To run the daemon headless (Web UI + API, no TUI):

```bash
uvx binsmith daemon
# Open http://127.0.0.1:7700 for the Web Workspace UI
```

Or attach to the Global workspace instead of the current directory:

```bash
uvx binsmith --global
```

## What it does

Binsmith is an agent prompt + a persistent, self-growing toolkit:

- Runs shell commands asynchronously via a single **`bash`** tool with live streaming output and clean process-group cancellation
- Prepends `<project>/.binsmith/bin` (if present) and `<toolkit>/bin` to `PATH`
- Discovers forged tools on every turn (cached by `mtime` + `size`, running `--describe` with safe docstring/comment fallback)
- Symlinks global tools into a user-writable `PATH` directory (such as `~/.local/bin`) so you can use them directly in your own shell
- Exposes live toolkit state to Lattis GUIs (`GET /workspaces/{wid}/plugins/binsmith/state`)

Example (tools invented over time; names illustrative):

```bash
fetch-url https://news.ycombinator.com | html2md | summarize --bullets
brief
todo add "Review PR #42"
```

## Toolkit layout

```text
<toolkit>/          # ~/.lattis/plugins/binsmith/ (or ~/.binsmith/workspace/ if present)
  bin/              # Scripts Binsmith creates (persists across sessions & projects)
  data/             # Persistent data files + tool_cache.json
  tmp/              # Scratch space ($TMPDIR)
```

## Script format

Scripts are standalone and git-friendly. Python scripts use `uv` PEP 723 inline metadata so dependencies live right inside the script:

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""Fetch a URL and extract text content."""
```

## Tool conventions

Binsmith is prompted to keep tools composable and discoverable:

- Prefer stdin/stdout for data flow
- Produce clean text output by default
- Support `--json` when machine-readable output makes sense
- Support `--help` and `--describe`
- Exit `0` on success, non-zero on failure
- Reuse or extend existing tools instead of creating near-duplicates

## Remote usage

Run the daemon on an always-on machine (e.g., over Tailscale/VPN) and connect from anywhere using the Bearer token from `~/.lattis/auth.token`:

```bash
# On the server
uvx binsmith daemon --host 0.0.0.0 --port 7700

# From a client machine (TUI)
uvx binsmith --server http://your-server:7700 --token <token>

# Or open http://your-server:7700 in a browser for the Web Workspace UI
```

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `BINSMITH_MODEL` | `google-gla:gemini-3-flash-preview` | Default model |
| `BINSMITH_HOME` | `~/.lattis/plugins/binsmith` (or legacy `~/.binsmith/workspace`) | Override toolkit directory |
| `BINSMITH_LOGFIRE` | `0` | Enable Logfire telemetry |
| `BINSMITH_LINK_BINS` | `1` | Symlink global tools into a writable `PATH` directory |
| `BINSMITH_BIN_DIR` | | Override the symlink target directory |

Binsmith only links tools when it can find a writable `PATH` directory under `$HOME` (preferring `~/.local/bin`, then `~/bin`), avoids `workspace/bin` and `$VIRTUAL_ENV/bin`, and never overwrites or shadows existing commands on `PATH`.

Lattis configuration (`LATTIS_HOME`, `LATTIS_API_TOKEN`, `LATTIS_CORS_ORIGINS`, etc.) controls daemon storage, auth, and networking.

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- An API key for at least one model provider (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY`)

## Why the name

It forges tools into `bin/`.
