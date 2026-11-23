from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from binsmith.linker import get_linked_tool_names, link_workspace_bins
from binsmith.plugin import BashExecutor, _build_agent, plugin as binsmith_plugin
from binsmith.tools import discover_tools, discover_tools_layered
from lattis.agents.registry import AgentRegistry
from lattis.client.inprocess import create_inprocess_client
from lattis.protocol.schemas import ItemDeltaEvent, PluginStateUpdatedEvent, RunCompletedEvent


def test_discover_tools_skips_pep723_and_dotfiles(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    bin_dir = ws / "bin"
    bin_dir.mkdir(parents=True)

    # Non-executable uv script (so --describe cannot execute and header fallback runs)
    script = bin_dir / "greet"
    script.write_text(
        '#!/usr/bin/env -S uv run --script\n'
        '# /// script\n'
        '# requires-python = ">=3.12"\n'
        '# dependencies = ["httpx"]\n'
        '# ///\n'
        '"""Greet someone nicely."""\n'
        'print("hi")\n',
        encoding="utf-8",
    )

    # Dotfile should be ignored
    (bin_dir / ".hidden").write_text("# secret\n", encoding="utf-8")

    tools = discover_tools(ws)
    assert tools == [("greet", "Greet someone nicely.")]


def test_discover_tools_layered_project_precedence(tmp_path: Path) -> None:
    global_ws = tmp_path / "global_ws"
    (global_ws / "bin").mkdir(parents=True)
    (global_ws / "bin" / "shared").write_text("#!/bin/bash\n# Global version\n", encoding="utf-8")
    (global_ws / "bin" / "only-global").write_text("#!/bin/bash\n# Global only\n", encoding="utf-8")

    project_bin = tmp_path / "proj" / ".binsmith" / "bin"
    project_bin.mkdir(parents=True)
    (project_bin / "shared").write_text("#!/bin/bash\n# Project override\n", encoding="utf-8")
    (project_bin / "only-proj").write_text("#!/bin/bash\n# Project only\n", encoding="utf-8")

    tools = discover_tools_layered(global_ws, project_bin_dir=project_bin)
    by_name = {t.name: (t.scope, t.description) for t in tools}
    assert by_name == {
        "only-global": ("global", "Global only"),
        "only-proj": ("project", "Project only"),
        "shared": ("project", "Project override"),
    }


def test_linker_links_reports_and_prunes(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    bin_dir = ws / "bin"
    bin_dir.mkdir(parents=True)
    link_dir = tmp_path / "user_bin"
    link_dir.mkdir()

    tool = bin_dir / "my-tool"
    tool.write_text("#!/bin/bash\necho hi\n", encoding="utf-8")
    tool.chmod(0o755)

    monkeypatch.setenv("BINSMITH_LINK_BINS", "1")
    monkeypatch.setenv("BINSMITH_BIN_DIR", str(link_dir))
    monkeypatch.setenv("PATH", f"{link_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    link_workspace_bins(ws)
    resolved_dir, linked = get_linked_tool_names(ws)
    assert resolved_dir == link_dir.resolve(strict=False)
    assert linked == {"my-tool"}

    tool.unlink()
    link_workspace_bins(ws)
    _, linked_after = get_linked_tool_names(ws)
    assert linked_after == set()


def test_async_bash_executor_streams_and_times_out(tmp_path: Path) -> None:
    async def _run() -> None:
        executor = BashExecutor()
        chunks: list[tuple[str, str]] = []

        res = await executor.execute(
            "echo hello-out; echo hello-err >&2",
            cwd=tmp_path,
            on_output=lambda chunk, stream: chunks.append((stream, chunk)),
        )
        assert res.ok
        assert "hello-out" in res.stdout
        assert "hello-err" in res.stderr
        assert any(stream == "stdout" and "hello-out" in c for stream, c in chunks)
        assert any(stream == "stderr" and "hello-err" in c for stream, c in chunks)

        timed = await executor.execute("sleep 5", cwd=tmp_path, timeout=1)
        assert timed.timed_out is True
        assert timed.exit_code == -1

    asyncio.run(_run())


def test_binsmith_end_to_end_in_lattis_daemon(tmp_path: Path, monkeypatch) -> None:
    async def _run() -> None:
        toolkit_dir = tmp_path / "binsmith_toolkit"
        link_dir = tmp_path / "user_bin"
        link_dir.mkdir()
        monkeypatch.setenv("BINSMITH_HOME", str(toolkit_dir))
        monkeypatch.setenv("BINSMITH_LINK_BINS", "1")
        monkeypatch.setenv("BINSMITH_BIN_DIR", str(link_dir))

        # Wrap Binsmith's real agent definition (including its real `bash` tool & instructions)
        # with a deterministic FunctionModel so we test everything end-to-end without API keys.
        forge_cmd = (
            f"cat <<'EOF' > {toolkit_dir}/bin/say-hi\n"
            "#!/bin/bash\n"
            "# Prints a friendly greeting\n"
            '[[ "${1:-}" == "--describe" ]] && { echo "Prints a friendly greeting"; exit 0; }\n'
            'echo "hi-from-tool"\n'
            "EOF\n"
            f"chmod +x {toolkit_dir}/bin/say-hi && say-hi"
        )

        async def stream_model(messages: list[ModelMessage], info: AgentInfo):
            last = messages[-1]
            if any(getattr(p, "part_kind", "") == "tool-return" for p in last.parts):
                yield "Forged and tested say-hi!"
                return
            import json

            yield {
                0: DeltaToolCall(
                    name="bash",
                    json_args=json.dumps({"command": forge_cmd, "timeout": 15}),
                    tool_call_id="tc-bash-1",
                )
            }

        def make_test_binsmith_agent(_model: str) -> Agent:
            real_agent = _build_agent("test")
            real_agent.model = FunctionModel(stream_function=stream_model)
            return real_agent

        test_plugin = replace(
            binsmith_plugin,
            create_agent=make_test_binsmith_agent,
            default_model="test-binsmith",
            validate_model=lambda _m: None,
        )
        registry = AgentRegistry(agents={"binsmith": test_plugin}, default_agent="binsmith")

        client, daemon = create_inprocess_client(home_dir=tmp_path / "lattis_home", registry=registry)
        try:
            proj = tmp_path / "project"
            proj.mkdir()
            ws = await client.register_workspace(str(proj))
            thread = await client.create_thread(ws.id)

            events = []

            async def listen() -> None:
                async for ev in daemon.ctx.bus.subscribe(workspace_id=ws.id):
                    events.append(ev)
                    if isinstance(ev, RunCompletedEvent):
                        break

            listener = asyncio.create_task(listen())
            await asyncio.sleep(0.01)

            await client.start_run(thread.id, "Create a say-hi tool")
            await asyncio.wait_for(listener, timeout=10.0)

            # Live stdout delta was streamed over EventBus
            tool_deltas = [
                ev.data.delta
                for ev in events
                if isinstance(ev, ItemDeltaEvent) and ev.data.channel == "tool_output"
            ]
            assert any("hi-from-tool" in d for d in tool_deltas)
            assert any(isinstance(ev, PluginStateUpdatedEvent) for ev in events)

            # Plugin state reports the newly forged tool + linked status
            pstate = await client.get_plugin_state(ws.id, "binsmith")
            assert pstate.state is not None
            names = {t["name"]: t for t in pstate.state["tools"]}
            assert "say-hi" in names
            assert names["say-hi"]["description"] == "Prints a friendly greeting"
            assert names["say-hi"]["linked"] is True
        finally:
            await client.close()
            await daemon.aclose()

    asyncio.run(_run())
