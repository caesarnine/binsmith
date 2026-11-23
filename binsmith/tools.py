from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypedDict

ToolScope = Literal["project", "global"]


@dataclass(frozen=True)
class DiscoveredTool:
    name: str
    description: str
    path: Path
    scope: ToolScope = "global"


class _ToolCacheEntry(TypedDict, total=False):
    description: str
    mtime_ns: int
    size: int


_TOOL_CACHE_VERSION = 1
_SKIP_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml"}


def _tool_cache_path(workspace: Path) -> Path:
    return workspace / "data" / "tool_cache.json"


def _load_tool_cache(path: Path) -> dict[str, _ToolCacheEntry]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}

    if not isinstance(payload, dict) or payload.get("version") != _TOOL_CACHE_VERSION:
        return {}

    tools = payload.get("tools")
    if not isinstance(tools, dict):
        return {}

    out: dict[str, _ToolCacheEntry] = {}
    for name, entry in tools.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        description = entry.get("description")
        mtime_ns = entry.get("mtime_ns")
        size = entry.get("size")
        if not isinstance(description, str) or not isinstance(mtime_ns, int) or not isinstance(size, int):
            continue
        out[name] = {"description": description, "mtime_ns": mtime_ns, "size": size}
    return out


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=str(path.parent),
        delete=False,
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2, sort_keys=True)
        tmp.write("\n")
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)


def _save_tool_cache(path: Path, tools: dict[str, _ToolCacheEntry]) -> None:
    payload = {"version": _TOOL_CACHE_VERSION, "tools": tools}
    _atomic_write_json(path, payload)


def _run_tool_describe(path: Path, *, cwd: Path, timeout: float) -> str | None:
    try:
        result = subprocess.run(
            [str(path), "--describe"],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )
    except (subprocess.TimeoutExpired, PermissionError, OSError):
        return None

    if result.returncode != 0:
        return None

    output = (result.stdout or "").rstrip("\n")
    return output if output.strip() else None


def _extract_tool_description_from_file(path: Path, *, max_bytes: int = 8192) -> str:
    try:
        with path.open("rb") as handle:
            blob = handle.read(max_bytes)
    except OSError:
        return ""
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError:
        return ""

    lines = text.splitlines()
    if not lines:
        return ""

    start = 1 if lines and lines[0].startswith("#!") else 0
    end = min(len(lines), start + 60)

    in_pep723_block = False
    for i in range(start, end):
        line = lines[i].strip()
        if not line:
            continue

        # Skip PEP 723 inline script metadata blocks (`# /// script` ... `# ///`)
        if line.startswith("# ///"):
            in_pep723_block = not in_pep723_block
            continue
        if in_pep723_block:
            continue

        if line.startswith('"""') or line.startswith("'''"):
            delim = line[:3]
            remainder = line[3:]
            if delim in remainder:
                candidate = remainder.split(delim, 1)[0].strip()
                if candidate:
                    return candidate
                continue

            collected: list[str] = []
            if remainder.strip():
                collected.append(remainder)
            for j in range(i + 1, min(len(lines), start + 200)):
                candidate_line = lines[j]
                if delim in candidate_line:
                    collected.append(candidate_line.split(delim, 1)[0])
                    break
                collected.append(candidate_line)
            for candidate in collected:
                candidate = candidate.strip()
                if candidate:
                    return candidate
            continue

        if line.startswith("# ") and not line.startswith("#!/"):
            return line[2:].strip()

    return ""


def _is_discoverable_tool(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.name.startswith("."):
        return False
    if path.suffix in _SKIP_SUFFIXES:
        return False
    return True


def _discover_in_bin_dir(
    bin_dir: Path,
    *,
    cache_path: Path | None,
    cwd: Path,
    scope: ToolScope,
    timeout: float,
) -> list[DiscoveredTool]:
    if not bin_dir.exists() or not bin_dir.is_dir():
        return []

    cached = _load_tool_cache(cache_path) if cache_path is not None else {}
    updated_cache: dict[str, _ToolCacheEntry] = {}
    tools: list[DiscoveredTool] = []

    for path in sorted(bin_dir.iterdir()):
        if not _is_discoverable_tool(path):
            continue

        name = path.name
        try:
            stat = path.stat()
        except OSError:
            continue

        cache_entry = cached.get(name)
        if (
            cache_entry
            and cache_entry.get("mtime_ns") == stat.st_mtime_ns
            and cache_entry.get("size") == stat.st_size
        ):
            description = cache_entry.get("description", "") or ""
        else:
            described = _run_tool_describe(path, cwd=cwd, timeout=timeout)
            if described is not None:
                description = described
            else:
                description = _extract_tool_description_from_file(path)

        updated_cache[name] = {
            "description": description,
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
        }
        tools.append(DiscoveredTool(name=name, description=description, path=path, scope=scope))

    if cache_path is not None and updated_cache != cached:
        _save_tool_cache(cache_path, updated_cache)

    return tools


def discover_tools(workspace: Path, timeout: float = 2.0) -> list[tuple[str, str]]:
    """Discover tools in a single workspace bin directory."""
    found = _discover_in_bin_dir(
        workspace / "bin",
        cache_path=_tool_cache_path(workspace),
        cwd=workspace,
        scope="global",
        timeout=timeout,
    )
    return [(t.name, t.description) for t in found]


def discover_tools_layered(
    global_workspace: Path,
    *,
    project_bin_dir: Path | None = None,
    timeout: float = 2.0,
) -> list[DiscoveredTool]:
    """
    Discover tools across an optional project-local bin dir and the global toolkit.

    Project-local tools take precedence on name collisions (matching PATH order).
    """
    by_name: dict[str, DiscoveredTool] = {}

    global_tools = _discover_in_bin_dir(
        global_workspace / "bin",
        cache_path=_tool_cache_path(global_workspace),
        cwd=global_workspace,
        scope="global",
        timeout=timeout,
    )
    for tool in global_tools:
        by_name[tool.name] = tool

    if project_bin_dir is not None and project_bin_dir.exists():
        project_tools = _discover_in_bin_dir(
            project_bin_dir,
            cache_path=None,
            cwd=project_bin_dir.parent,
            scope="project",
            timeout=timeout,
        )
        for tool in project_tools:
            by_name[tool.name] = tool

    return sorted(by_name.values(), key=lambda t: t.name)


def format_tools_section(tools: list[tuple[str, str]] | list[DiscoveredTool]) -> str:
    """Format the tools section for the system prompt."""
    if not tools:
        return (
            "No tools in `bin/` yet — this is a fresh toolkit.\n\n"
            "As you work, create reusable tools here. Each tool you build "
            "becomes available for future tasks."
        )

    tool_count = len(tools)
    lines = [f"**{tool_count} tool{'s' if tool_count != 1 else ''} available:**\n"]

    for item in tools:
        if isinstance(item, DiscoveredTool):
            name, description = item.name, item.description
            scope_tag = " *(project)*" if item.scope == "project" else ""
        else:
            name, description = item
            scope_tag = ""

        if description:
            formatted = description.strip()
            if "\n" in formatted:
                formatted = "\n  ".join(formatted.splitlines())
            lines.append(f"- `{name}`{scope_tag} — {formatted}")
        else:
            lines.append(f"- `{name}`{scope_tag} — *(no description, consider adding --describe support)*")

    lines.append("")
    lines.append(
        "Run `<tool> --help` for usage. Remember: use existing tools before writing one-off commands."
    )

    return "\n".join(lines)
