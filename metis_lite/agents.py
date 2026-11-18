"""Start headless Claude Code and Codex runs on the owner's sign-ins, with caps, and measure them."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
SOL = "gpt-6.1-sol"
SOL_62 = "gpt-6.2-sol"
FORBIDDEN_MODELS = ("fable",)
# GPT-6.1 Sol list price in USD per million tokens: input, cached input, cache write, output.
SOL_PRICE = (2.00, 0.10, 2.50, 10.00)
REPO = Path(__file__).resolve().parent.parent


@dataclass
class RunResult:
    name: str
    model: str
    ok: bool
    seconds: float
    cost_usd: float
    output: Any = None
    error: str = ""
    turns: int = 0
    models_used: list[str] = field(default_factory=list)
    tool_calls: dict[str, int] = field(default_factory=dict)
    tokens: dict[str, int] = field(default_factory=dict)

    def line(self) -> str:
        state = "ok" if self.ok else f"FAILED ({self.error[:120]})"
        return f"{self.name}: {self.seconds / 60:.1f} min, ${self.cost_usd:.2f} list price, {self.model}, {state}"

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("output")
        return d


def clean_env() -> dict[str, str]:
    """The child's environment without API keys or the parent session's Claude Code variables."""
    drop = ("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDECODE", "OPENAI_API_KEY", "CODEX_API_KEY")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def _run(cmd: list[str], prompt: str, cwd: Path, env: dict[str, str], log: Path, timeout: float,
         watch: Callable[[Path], str] | None = None) -> tuple[int, str]:  # fmt: skip
    """Run one program with the prompt on its input. It is stopped at the time limit, or when watch() names a
    reason (a cap reached) while it runs."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "wb") as out, open(log.with_suffix(".err"), "wb") as err:
        try:
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err)
        except OSError as exc:
            return -1, f"could not start: {exc}"
        send_error: list[str] = []

        def send() -> None:  # in a thread, so a program that does not read its input cannot block the limits
            try:
                assert proc.stdin is not None
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
            except OSError as exc:
                send_error.append(f"could not send the prompt: {exc}")

        threading.Thread(target=send, daemon=True).start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    proc.wait(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    note = "timed out" if time.monotonic() > deadline else (watch(log) if watch else "")
                    if note:
                        return -9, note
        finally:  # on a cap, an error or an interrupt the program never outlives this call
            if proc.poll() is None:
                _kill(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=30)
    note = watch(log) if watch else ""  # a cap reached just before the program ended still counts
    if note:
        return -9, note
    return proc.returncode, send_error[0] if send_error and proc.returncode else ""


def run_claude(
    name: str, *, model: str, prompt: str, system_prompt: str, schema: dict[str, Any], cwd: Path,
    log_dir: Path, tools: list[str], max_turns: int, max_budget: float, timeout: float = 2400,
    mcp_config: Path | None = None, effort: str = "medium",
) -> RunResult:  # fmt: skip
    if any(bad in model for bad in FORBIDDEN_MODELS):
        raise ValueError("This model is not allowed.")
    log_dir.mkdir(parents=True, exist_ok=True)
    sys_file = log_dir / f"{name}.system.md"
    sys_file.write_text(system_prompt, encoding="utf-8")
    (log_dir / f"{name}.prompt.md").write_text(prompt, encoding="utf-8")
    env = clean_env()
    cmd = [
        "claude",
        "-p",
        "--restricted",
        "--strict-mcp-config",
        "--setting-sources=",
        "--disable-slash-commands",
    ]
    builtin = [t for t in tools if not t.startswith("mcp__")]
    cmd += ["--tools", ",".join(builtin)]
    if tools:
        cmd += ["--allowedTools", ",".join(tools)]
    if mcp_config:
        cmd += ["--mcp-config", str(mcp_config), "--settings", '{"disableAllHooks":true}']
        env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    else:
        cmd.append("--safe-mode")
    cmd += [
        "--permission-mode", "dontAsk", "--system-prompt-file", str(sys_file),
        "--json-schema", json.dumps(schema, separators=(",", ":")), "--model", model, "--effort", effort,
        "--max-turns", str(max_turns), "--max-budget-usd", f"{max_budget:.2f}",
        "--no-session-persistence", "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    start = time.monotonic()
    log = log_dir / f"{name}.jsonl"
    code, note = _run(cmd, prompt, cwd, env, log, timeout)
    res = RunResult(name, model, False, time.monotonic() - start, 0.0, error=note)
    final: dict[str, Any] = {}
    for line in log.read_bytes().decode("utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            if ev.get("apiKeySource") not in (None, "none"):
                res.error = f"not on the plan sign-in (apiKeySource {ev.get('apiKeySource')})"
                return res
        elif ev.get("type") == "assistant":
            for part in ev.get("message", {}).get("content", []):
                if part.get("type") == "tool_use":
                    res.tool_calls[part["name"]] = res.tool_calls.get(part["name"], 0) + 1
        elif ev.get("type") == "result":
            final = ev
    if final:
        res.cost_usd = float(final.get("total_cost_usd") or 0.0)
        res.turns = int(final.get("num_turns") or 0)
        res.models_used = list((final.get("modelUsage") or {}).keys())
        usage = final.get("usage") or {}
        res.tokens = {k: int(v) for k, v in usage.items() if isinstance(v, int)}
        res.output = final.get("structured_output")
        if final.get("is_error") or res.output is None:
            res.error = "; ".join(final.get("errors") or []) or str(final.get("subtype")) or "no structured output"
            if res.output is None and not final.get("is_error"):
                res.error = "the run ended without the structured result"
        else:
            res.ok = True
        if any(bad in m for m in res.models_used for bad in FORBIDDEN_MODELS):
            res.ok, res.error = False, "a forbidden model answered"
    elif not res.error:
        err = log.with_suffix(".err").read_text(encoding="utf-8", errors="replace")
        res.error = f"exit {code}: {err.strip()[:300]}"
    return res


def codex_cost(tokens: dict[str, int]) -> float:
    p_in, p_cached, p_write, p_out = SOL_PRICE
    cached = tokens.get("cached_input_tokens", 0)
    write = tokens.get("cache_write_input_tokens", 0)
    fresh = max(0, tokens.get("input_tokens", 0) - cached - write)
    out = tokens.get("output_tokens", 0)
    return (fresh * p_in + cached * p_cached + write * p_write + out * p_out) / 1e6


def _events(log: Path) -> list[dict[str, Any]]:
    out = []
    for line in log.read_bytes().decode("utf-8", errors="replace").splitlines():
        with contextlib.suppress(json.JSONDecodeError):
            ev = json.loads(line)
            if isinstance(ev, dict):
                out.append(ev)
    return out


def _tokens(events: list[dict[str, Any]]) -> dict[str, int]:
    tokens: dict[str, int] = {}
    for ev in events:
        if ev.get("type") == "turn.completed":
            for k, v in (ev.get("usage") or {}).items():
                tokens[k] = tokens.get(k, 0) + int(v)
    return tokens


def codex_watch(max_turns: int, max_budget: float) -> Callable[[Path], str]:
    """Codex has no turn or cost flag, so its event log is read while it runs and the run is stopped at a cap.
    Usage is reported when a turn ends; the time limit bounds the turn that is still running."""

    def watch(log: Path) -> str:
        events = _events(log)
        if sum(ev.get("type") == "turn.started" for ev in events) > max_turns:
            return f"stopped: more than {max_turns} turn(s)"
        if any(ev.get("type", "").startswith("item.") and (ev.get("item") or {}).get("type") not in
               (None, "agent_message", "reasoning") for ev in events):  # fmt: skip
            return "stopped: the checker tried to use a tool"
        if codex_cost(_tokens(events)) > max_budget:
            return f"stopped: over the ${max_budget:.2f} cost cap"
        return ""

    return watch


def run_codex(
    name: str, *, prompt: str, instructions: str, schema: dict[str, Any], work_dir: Path, log_dir: Path,
    timeout: float = 600, max_turns: int = 1, max_budget: float = 0.50, model: str = SOL,
) -> RunResult:  # fmt: skip
    est = (len(prompt) + len(instructions)) / 3 * SOL_PRICE[0] / 1e6  # input alone, at about 3 characters a token
    if est > max_budget / 2:
        return RunResult(name, model, False, 0.0, 0.0, error=f"the prompt alone would cost about ${est:.2f}")
    work_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    instr = log_dir / f"{name}.instructions.md"
    instr.write_text(instructions, encoding="utf-8")
    schema_file = log_dir / f"{name}.schema.json"
    schema_file.write_text(json.dumps(schema), encoding="utf-8")
    (log_dir / f"{name}.prompt.md").write_text(prompt, encoding="utf-8")
    out_file = log_dir / f"{name}.out.json"
    out_file.unlink(missing_ok=True)
    exe = shutil.which("codex") or "codex"
    disable = [
        "apps", "plugins", "hooks", "memories", "multi_agent", "image_generation", "goals", "skill_search",
        "browser_use", "computer_use", "tool_suggest", "view_image", "sleep_tool", "in_app_browser",
        "workspace_dependencies", "shell_tool", "unified_exec",
    ]  # fmt: skip
    cmd = [exe, "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
           "-s", "read-only", "-C", str(work_dir), "-m", model, "-c", "model_reasoning_effort=high",
           "-c", "approval_policy=never", "-c", "web_search=disabled", "-c", f"model_instructions_file={instr}",
           "-c", "skills.include_instructions=false", "-c", "skills.bundled.enabled=false",
           "-c", "agents.enabled=false"]  # fmt: skip
    for feature in disable:
        cmd += ["--disable", feature]
    cmd += ["--output-schema", str(schema_file), "-o", str(out_file), "-"]
    start = time.monotonic()
    log = log_dir / f"{name}.jsonl"
    code, note = _run(cmd, prompt, work_dir, clean_env(), log, timeout, codex_watch(max_turns, max_budget))
    res = RunResult(name, model, False, time.monotonic() - start, 0.0, error=note, models_used=[model])
    events = _events(log)
    res.tokens = _tokens(events)
    res.turns = sum(ev.get("type") == "turn.started" for ev in events)
    for ev in events:
        if ev.get("type") in ("turn.failed", "error") and not res.error:
            res.error = json.dumps(ev)[:300]
    res.cost_usd = codex_cost(res.tokens)
    if code == 0 and out_file.exists():
        try:
            res.output = json.loads(out_file.read_text(encoding="utf-8"))
            res.ok = True
        except json.JSONDecodeError:
            res.error = "the checker's answer was not valid JSON"
    elif not res.error:
        res.error = f"exit {code}"
    return res


def mcp_config(run_dir: Path, cache_dir: Path) -> Path:
    cfg = {
        "mcpServers": {
            "metis": {
                "command": sys.executable,
                "args": ["-m", "metis_lite.web", str(run_dir.resolve()), str(cache_dir.resolve())],
                "env": {"PYTHONPATH": str(REPO), "PYTHONIOENCODING": "utf-8"},
            }
        }
    }
    path = run_dir / "agents" / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return path
