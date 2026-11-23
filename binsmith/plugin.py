from __future__ import annotations

import asyncio
import os
import signal
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

import logfire
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from binsmith.env import AGENT_MODEL, first_env, read_bool_env, read_env
from binsmith.linker import get_linked_tool_names, link_workspace_bins
from binsmith.tools import discover_tools_layered, format_tools_section
from binsmith.workspace import ensure_workspace
from lattis.plugins import (
    AgentPlugin,
    AgentRunContext,
    EmitToolOutputFn,
    NotifyStateChangedFn,
    PluginStateContext,
    list_known_models,
)

BINSMITH_MODEL = "BINSMITH_MODEL"
BINSMITH_LOGFIRE = "BINSMITH_LOGFIRE"
BINSMITH_HOME = "BINSMITH_HOME"

MAX_LLM_OUTPUT_CHARS = 32_768


def _truncate_for_llm(text: str, *, limit: int = MAX_LLM_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return f"{text[:head]}\n\n... ({omitted} chars omitted) ...\n\n{text[-tail:]}"


def resolve_toolkit_workspace(plugin_data_dir: Path) -> Path:
    """
    Resolve Binsmith's global toolkit directory.

    Precedence:
    1. `BINSMITH_HOME` environment variable
    2. Existing legacy `~/.binsmith/workspace` (preserves tools forged under v0.x)
    3. Lattis daemon plugin directory (`~/.lattis/plugins/binsmith/`)
    """
    override = read_env(BINSMITH_HOME)
    if override:
        return Path(override).expanduser().resolve(strict=False)
    legacy = Path.home() / ".binsmith" / "workspace"
    if legacy.exists():
        return legacy
    return plugin_data_dir


def resolve_project_bin_dir(project_root: Path, toolkit_workspace: Path) -> Path | None:
    """Return `<project_root>/.binsmith/bin` if it exists and differs from the global bin dir."""
    candidate = project_root / ".binsmith" / "bin"
    if not candidate.is_dir():
        return None
    try:
        if candidate.resolve(strict=False) == (toolkit_workspace / "bin").resolve(strict=False):
            return None
    except OSError:
        pass
    return candidate


class BashExecutionResult(BaseModel):
    """Result of a bash command execution."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_ms: Optional[int] = None
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


class BashExecutor:
    """Execute bash commands asynchronously with live streaming and process-group cleanup."""

    async def execute(
        self,
        command: str,
        *,
        cwd: Path | None = None,
        timeout: int = 30,
        env: dict[str, str] | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> BashExecutionResult:
        start = time.perf_counter()
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "-c",
                command,
                cwd=str(cwd) if cwd is not None else None,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except Exception as exc:  # pragma: no cover - defensive
            duration_ms = int((time.perf_counter() - start) * 1000)
            return BashExecutionResult(
                exit_code=-1,
                stdout="",
                stderr=str(exc),
                duration_ms=duration_ms,
            )

        async def _drain(
            stream: asyncio.StreamReader | None,
            sink: list[str],
            stream_name: str,
        ) -> None:
            if stream is None:
                return
            while True:
                data = await stream.read(4096)
                if not data:
                    break
                text = data.decode("utf-8", errors="replace")
                sink.append(text)
                if on_output is not None:
                    on_output(text, stream_name)

        timed_out = False
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    _drain(proc.stdout, stdout_chunks, "stdout"),
                    _drain(proc.stderr, stderr_chunks, "stderr"),
                    proc.wait(),
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            timed_out = True
            _kill_process_group(proc)
            try:
                await proc.wait()
            except Exception:
                pass
        except asyncio.CancelledError:
            _kill_process_group(proc)
            try:
                await proc.wait()
            except Exception:
                pass
            raise

        duration_ms = int((time.perf_counter() - start) * 1000)
        stdout = _truncate_for_llm("".join(stdout_chunks))
        stderr = _truncate_for_llm("".join(stderr_chunks))
        exit_code = -1 if timed_out else (proc.returncode if proc.returncode is not None else -1)

        return BashExecutionResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            timed_out=timed_out,
        )


SYSTEM_PROMPT = """\
You are Binsmith, a toolkit-focused AI agent that builds and refines a personal toolbox over time.

## Your Environment

- **Project root (current working directory)**: `{project_root}`
- **Toolkit workspace**: `{workspace}` — files here persist across sessions and projects
- **Your toolkit**: `{workspace}/bin/` — scripts you create live here and are always in your PATH
- **Scratch space**: `{workspace}/tmp/` — use this for temporary files (also set as $TMPDIR)
- **Full shell access**: Run any command, install packages, write files, make network requests

## Your Toolkit

{tools_section}

## How You Work

### 1. Toolkit-First Thinking

Before solving any problem, ask: **do I already have a tool for this?**

- Check the toolkit listing above
- If a tool exists, use it
- If a tool is *close*, improve it rather than working around it

### 2. Build Tools for Repeated Work

If you do something more than once, make it a tool:

```bash
# Bad: one-off command buried in history
curl -s "api.weather.com/v1?q=Seattle" | jq '.current.temp'

# Good: reusable tool
weather Seattle
```

Tools are investments. A few minutes now saves time forever.

### 3. Unix Philosophy

Build small tools that compose:

```bash
# Each tool does one thing well
fetch-url https://example.com      # Fetches and extracts text
jq -r '.users[].email'             # Extracts JSON fields
dedupe                             # Removes duplicates

# Compose with pipes
fetch-url "$api/users" | jq -r '.users[].email' | dedupe | sort
```

**Tool design principles:**
- Read from stdin when it makes sense (enables piping)
- Output clean text to stdout (one item per line when applicable)
- Always support a `--json` flag for machine-readable output; keep the schema stable
- Use stderr for status/progress messages
- Exit 0 on success, non-zero on failure
- Support `--help` and `--describe` flags

### 4. Improve, Don't Duplicate

When a tool doesn't quite fit, extend it with a flag instead of creating overlapping copies.

## Creating Tools

When creating tools in `{workspace}/bin/`, follow this pattern so they're discoverable:

**Python (with inline dependencies):**
```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "httpx",
# ]
# ///
\"\"\"One-line description shown in toolkit listing.\"\"\"
import argparse
import sys

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--describe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    if args.describe:
        print(__doc__.strip())
        return

if __name__ == "__main__":
    main()
```

**Bash:**
```bash
#!/bin/bash
# One-line description shown in toolkit listing

set -euo pipefail

[[ "${{1:-}}" == "--describe" ]] && {{ sed -n '2s/^# //p' "$0"; exit 0; }}
[[ "${{1:-}}" == "--help" ]] && {{ echo "Usage: $(basename "$0") [args]"; exit 0; }}
```

After creating: `chmod +x {workspace}/bin/your-tool`

## Workspace Structure

```
{workspace}/
  bin/      # Your toolkit (executable, self-documenting)
  data/     # Persistent data files
  tmp/      # Scratch space
```
"""


class BashInput(BaseModel):
    command: str = Field(description="The bash command to execute.")
    timeout: int = Field(default=30, description="Timeout in seconds.")


@dataclass
class AgentDeps:
    workspace_id: str
    thread_id: str
    workspace: Path
    project_root: Path
    project_bin_dir: Path | None = None
    executor: BashExecutor = field(default_factory=BashExecutor)
    emit_tool_output: EmitToolOutputFn | None = None
    notify_state_changed: NotifyStateChangedFn | None = None


def _configure_telemetry() -> None:
    enabled = read_bool_env(BINSMITH_LOGFIRE)
    if not enabled:
        return
    logfire.configure(send_to_logfire=True, console=False)
    logfire.instrument_pydantic_ai()


DEFAULT_MODEL = first_env(BINSMITH_MODEL, AGENT_MODEL) or "google-gla:gemini-3-flash-preview"


def _build_agent(model_name: str) -> Agent[AgentDeps, str]:
    agent = Agent(
        model_name,
        deps_type=AgentDeps,
    )

    @agent.instructions
    def dynamic_instructions(ctx: RunContext[AgentDeps]) -> str:
        project_bin = resolve_project_bin_dir(ctx.deps.project_root, ctx.deps.workspace)
        tools = discover_tools_layered(ctx.deps.workspace, project_bin_dir=project_bin)
        tools_section = format_tools_section(tools)
        return SYSTEM_PROMPT.format(
            project_root=ctx.deps.project_root,
            workspace=ctx.deps.workspace,
            tools_section=tools_section,
        )

    @agent.tool(docstring_format="google", require_parameter_descriptions=True)
    async def bash(ctx: RunContext[AgentDeps], input: BashInput) -> BashExecutionResult:
        """
        Execute a bash command in the project root.

        Args:
            ctx: Runtime context.
            input: The command to run and optional timeout.

        Returns:
            Command output including stdout, stderr, and exit code.
        """
        env = os.environ.copy()
        path_parts: list[str] = []
        project_bin = resolve_project_bin_dir(ctx.deps.project_root, ctx.deps.workspace)
        if project_bin is not None:
            path_parts.append(str(project_bin))
        path_parts.append(str(ctx.deps.workspace / "bin"))
        if env.get("PATH"):
            path_parts.append(env["PATH"])
        env["PATH"] = os.pathsep.join(path_parts)

        tmp_path = str(ctx.deps.workspace / "tmp")
        env["TMPDIR"] = tmp_path
        env["TEMP"] = tmp_path
        env["TMP"] = tmp_path

        tool_call_id = ctx.tool_call_id

        def _on_output(chunk: str, stream: str) -> None:
            if ctx.deps.emit_tool_output is not None and tool_call_id:
                ctx.deps.emit_tool_output(tool_call_id, chunk, stream)

        result = await ctx.deps.executor.execute(
            input.command,
            cwd=ctx.deps.project_root,
            timeout=input.timeout,
            env=env,
            on_output=_on_output,
        )

        # Keep PATH links and GUI toolkit state fresh immediately after each shell command
        link_workspace_bins(ctx.deps.workspace)
        if ctx.deps.notify_state_changed is not None:
            ctx.deps.notify_state_changed()

        return result

    return agent


@lru_cache(maxsize=8)
def get_agent(model_name: str | None = None) -> Agent[AgentDeps, str]:
    resolved = model_name or DEFAULT_MODEL
    _configure_telemetry()
    return _build_agent(resolved)


def _create_agent(model: str) -> Agent[AgentDeps, str]:
    return get_agent(model)


def _create_deps(ctx: AgentRunContext) -> AgentDeps:
    toolkit_ws = ensure_workspace(resolve_toolkit_workspace(ctx.plugin_data_dir))
    project_bin = resolve_project_bin_dir(ctx.project_root, toolkit_ws)
    return AgentDeps(
        workspace_id=ctx.workspace_id,
        thread_id=ctx.thread_id,
        workspace=toolkit_ws,
        project_root=ctx.project_root,
        project_bin_dir=project_bin,
        emit_tool_output=ctx.emit_tool_output,
        notify_state_changed=ctx.notify_state_changed,
    )


def _on_complete(ctx: AgentRunContext, _result: Any) -> None:
    toolkit_ws = ensure_workspace(resolve_toolkit_workspace(ctx.plugin_data_dir))
    link_workspace_bins(toolkit_ws)
    ctx.notify_state_changed()


def _get_state(ctx: PluginStateContext) -> dict[str, Any]:
    toolkit_ws = ensure_workspace(resolve_toolkit_workspace(ctx.plugin_data_dir))
    project_bin = resolve_project_bin_dir(ctx.project_root, toolkit_ws)
    tools = discover_tools_layered(toolkit_ws, project_bin_dir=project_bin)
    link_dir, linked_names = get_linked_tool_names(toolkit_ws)
    return {
        "toolkit_dir": str(toolkit_ws),
        "bin_dir": str(toolkit_ws / "bin"),
        "project_bin_dir": str(project_bin) if project_bin else None,
        "link_dir": str(link_dir) if link_dir else None,
        "tools": [
            {
                "name": tool.name,
                "description": tool.description,
                "path": str(tool.path),
                "scope": tool.scope,
                "linked": tool.scope == "global" and tool.name in linked_names,
            }
            for tool in tools
        ],
    }


plugin = AgentPlugin(
    id="binsmith",
    name="Binsmith",
    create_agent=_create_agent,
    create_deps=_create_deps,
    on_complete=_on_complete,
    get_state=_get_state,
    default_model=DEFAULT_MODEL,
    list_models=lambda: list_known_models(default_model=DEFAULT_MODEL),
)
