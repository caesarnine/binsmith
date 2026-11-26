<h1 align="center">Binsmith</h1>
<p align="center">
  An agent that turns repeated tasks into small CLI tools in your <code>PATH</code>.
</p>
<p align="center">
  <img width="90%" height="90%" alt="Binsmith" src="https://github.com/user-attachments/assets/6d42d9d4-652c-45a5-b880-35bc0a62152a" />
</p>

Most chat agents start from scratch every session. Ask them to fetch a feed, clean up a CSV, or check a deploy status on Tuesday, and on Friday they'll write the same one-off curl pipeline all over again.

Binsmith keeps a `bin/` directory on its `PATH` and treats repeated work as scripts worth saving. Tell it something like *"write a `pr-stale` script that lists open PRs untouched for 7 days"*, and it writes an executable script into `bin/`, symlinks it onto your own `PATH`, and next week both you and the agent can run `pr-stale` directly or pipe it into other tools.

```bash
# Example tools accumulated over time
fetch-url https://news.ycombinator.com | html2md | summarize --bullets
brief                                  # morning digest
todo add "Review PR #42"
```

Binsmith is a plugin for [Lattis](https://github.com/caesarnine/lattis) and runs on the shared Lattis daemon (`~/.lattis/`), giving you a TUI, a Web UI with a live Toolkit inspector, and persistent threads across repos.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

Binsmith defaults to `google-gla:gemini-3-flash-preview`:

```bash
export GOOGLE_API_KEY=...
uvx binsmith
```

Using Anthropic or OpenAI instead? Set `BINSMITH_MODEL` (or switch live in the TUI with `/model set`):

```bash
export ANTHROPIC_API_KEY=...
export BINSMITH_MODEL=anthropic:claude-sonnet-4-5
uvx binsmith
```

This starts (or attaches to) the local Lattis daemon on `http://127.0.0.1:7700` and opens the TUI for your current directory with Binsmith selected.

Other ways to run it:

```bash
# Run the daemon in the foreground (API + Web UI at http://127.0.0.1:7700)
uvx binsmith daemon

# Create a project-local .binsmith/bin/ layered ahead of your global toolkit
uvx binsmith --project

# Attach to the global workspace instead of the current directory
uvx binsmith --global
```

If you open the Web UI at `http://127.0.0.1:7700`, grab the Bearer token from `~/.lattis/auth.token` (or pass `--no-auth` to `binsmith daemon` for local-only testing). The right-hand Inspector drawer has a **Toolkit** tab showing every global and project tool Binsmith has created.

> **Using `uvx` alongside standalone `lattis`:** Because `uvx` isolates each package in its own virtualenv, if a background `lattis` daemon is already running from `uvx lattis` (without Binsmith installed), stop it first (PID is in `~/.lattis/daemon.json`), or install both together with `uv tool install lattis --with binsmith`.

## How it works

Binsmith is just a system prompt and one `bash` tool:

- Commands run inside your current project directory, stream output live, and kill the whole process group on timeout or cancel.
- `<project>/.binsmith/bin` (if present) and `<toolkit>/bin` are prepended to `PATH`.
- Before each turn, Binsmith scans `bin/` (caching descriptions by mtime and size via `--describe`, with a docstring/comment fallback) so it knows what tools already exist.
- After commands run, global tools are symlinked into a writable directory on your `PATH` (preferring `~/.local/bin`, then `~/bin`), and symlinks for deleted scripts are pruned automatically.
- Toolkit state is published to the Lattis daemon so the Web UI updates as scripts are added or edited.

> **Shell access:** Binsmith executes `bash` commands directly in your current directory without an approval prompt (30s default timeout). Run it in a container or VM if you want sandboxing.

## Toolkit layout

By default, your global toolkit lives at `~/.lattis/plugins/binsmith/` (if you already have `~/.binsmith/workspace/` from an earlier version, Binsmith reuses it automatically):

```text
<toolkit>/
  bin/      # Executable scripts that persist across sessions and projects
  data/     # Persistent data files and tool_cache.json
  tmp/      # Scratch space ($TMPDIR)
```

`uvx binsmith --project` is a one-time initializer that creates `.binsmith/bin/` in the current repository. Once that folder exists, plain `binsmith` automatically layers it ahead of your global `bin/` on `PATH` (keeping the same daemon and thread history). Project-local tools are not symlinked into your global `PATH`.

## Script format & conventions

Tools are plain executable scripts you can read, edit, or commit to git. Python scripts use `uv` PEP 723 inline metadata so dependencies stay inside the file:

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx"]
# ///
"""Fetch a URL and extract text content."""
```

Binsmith is prompted to follow a few Unix habits so scripts compose well:

- Read from stdin and write clean text to stdout when it makes sense
- Support `--json` for structured output, plus `--help` and `--describe`
- Use stderr for progress/errors and return non-zero exit codes on failure
- Extend an existing tool with a flag instead of creating near-duplicates

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `BINSMITH_MODEL` | `google-gla:gemini-3-flash-preview` | Default model |
| `BINSMITH_HOME` | `~/.lattis/plugins/binsmith` (or existing `~/.binsmith/workspace`) | Override the global toolkit directory |
| `BINSMITH_LOGFIRE` | `0` | Enable Logfire telemetry (`1`/`true`) |
| `BINSMITH_LINK_BINS` | `1` | Symlink global tools into a `PATH` directory |
| `BINSMITH_BIN_DIR` | | Explicit directory to place symlinks in |

Symlink safety: Binsmith only auto-links into a writable directory under `$HOME` already on your `PATH`, skips its own `bin/` and active virtualenvs, and never overwrites or shadows an existing command.

Daemon storage, auth, and remote access (e.g. over Tailscale) are handled by Lattis (`LATTIS_HOME`, `LATTIS_API_TOKEN`, `LATTIS_CORS_ORIGINS`, etc.). See the [Lattis README](https://github.com/caesarnine/lattis#remote-usage).
