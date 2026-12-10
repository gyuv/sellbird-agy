"""How Sellbird runs the Antigravity CLI (``agy``): isolated, tool-less, and
without loading the operator's workspace instructions or customisations.

Sellbird's prompts carry untrusted text (prospect replies, scraped pages) and
its output goes to third parties as email, so a brain call must see only what
Sellbird sends it. Every call runs ``agy`` with:

- ``--input-format stream-json`` and ``--output-format stream-json``: the prompt
  travels on ``stdin`` (never in ``argv`` where ``ps`` can read it), and every
  step is streamed as NDJSON so Sellbird can abort immediately if the model
  attempts any tool call or subagent invocation.
- ``--disable-slash-commands``: disables slash commands and skill expansion.
- ``--sandbox``: forces OS terminal containment.
- ``--settings <inline-json>``: session-only override (never saved to disk)
  setting ``agentMode: ""``, ``toolPermission: "strict"``,
  ``allowNonWorkspaceAccess: false``, ``enableTerminalSandbox: true``,
  ``disableSlashCommands: true``, and ``permissions.deny`` blocking every
  tool namespace (``command(*)``, ``read_file(*)``, ``write_file(*)``,
  ``read_url(*)``, ``execute_url(*)``, ``download_url(*)``, ``mcp(*)``).
- a fresh, empty temporary working directory (never the checkout, whose own
  ``GEMINI.md`` / ``.agents/`` is the interactive setup wizard and plugin),
  with ``PWD`` pointed at it.

Before any prompt is sent, ``agy --help`` must list every required isolation
flag; if any is missing, Sellbird refuses to call it (fail-closed).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import tempfile

logger = logging.getLogger("sellbird.agy")

REQUIRED_FLAGS = (
    "--input-format",
    "--output-format",
    "--disable-slash-commands",
    "--settings",
    "--print-timeout",
    "--sandbox",
)

# Inherited variables that could tie the call to an enclosing agent session
# or alter instruction/config discovery. Login/proxy/GEMINI_API_KEY variables
# are preserved.
STRIPPED_ENV = (
    "AGY_PROJECT_DIR",
    "ANTIGRAVITY_PROJECT_DIR",
    "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SSE_PORT",
    "CLAUDE_ENV_FILE",
    "CLAUDE_PROJECT_DIR",
    "CLAUDECODE",
    "OLDPWD",
)

ISOLATED_SETTINGS = {
    "agentMode": "",
    "toolPermission": "strict",
    "artifactReviewPolicy": "asks-for-review",
    "allowNonWorkspaceAccess": False,
    "enableTerminalSandbox": True,
    "disableSlashCommands": True,
    "permissions": {
        "allow": [],
        "ask": [],
        "deny": [
            "command(*)",
            "read_file(*)",
            "write_file(*)",
            "read_url(*)",
            "execute_url(*)",
            "download_url(*)",
            "mcp(*)",
        ],
    },
}

HELP_TIMEOUT_SECONDS = 30
USAGE_TIMEOUT_SECONDS = 30
KILL_REAP_SECONDS = 10.0
CACHE_TTL_OK = 300.0
CACHE_TTL_FAIL = 60.0

INSTALL_HINT = (
    "Install Antigravity CLI (`agy`) and sign in with `agy login` "
    "(https://antigravity.google/docs/install)."
)

_NON_RETRYABLE_AUTH_PATTERNS = (
    "authentication required",
    "not authenticated",
    "not logged in",
    "agy login",
    "unauthorized",
    "invalid api key",
)

_NON_RETRYABLE_REQUEST_PATTERNS = (
    "invalid model selection",
    "is not recognized as a known model",
)

_USAGE_LIMIT_PATTERNS = (
    "quota exceeded",
    "rate limit",
    "usage limit",
    "resource exhausted",
)

_capable: dict[tuple, bool] = {}


class AgyRuntimeError(Exception):
    """The Antigravity CLI can't be used safely until the operator acts."""

    def __init__(self, message: str, kind: str = "setup", retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


@dataclass
class AgyResult:
    text: str
    conversation_id: str = ""
    model: str = ""
    duration_ms: int = 0
    num_turns: int = 1
    usage: dict = field(default_factory=lambda: {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cost_usd": 0.0,
    })


def find_agy(env: dict | None = None) -> str | None:
    """Full path of the ``agy`` executable on PATH (including ~/.local/bin)."""
    env_map = os.environ if env is None else env
    path = env_map.get("PATH")
    found = shutil.which("agy", path=path)
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin"
    if local_bin.is_dir():
        extra = str(local_bin) + (os.pathsep + path if path else "")
        return shutil.which("agy", path=extra)
    return None


def runtime_env(cwd: str, base: dict | None = None) -> dict:
    """The child's environment: the operator's, minus session/instruction vars."""
    env = dict(os.environ if base is None else base)
    for key in STRIPPED_ENV:
        env.pop(key, None)
    env["PWD"] = cwd
    return env


@contextmanager
def isolated_cwd():
    """A fresh empty directory outside the checkout, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="sellbird-agy-",
                                     ignore_cleanup_errors=True) as tmp:
        yield str(Path(tmp).resolve())


def _fingerprint(executable: str) -> tuple:
    real = os.path.realpath(executable)
    try:
        st = os.stat(real)
        return (real, st.st_mtime_ns, st.st_size)
    except OSError:
        return (real, None, None)


def fingerprint(env: dict | None = None) -> tuple:
    """Changes when the installed CLI changes (used to re-check a pause)."""
    exe = find_agy(env)
    return _fingerprint(exe) if exe else ("", None, None)


def _probe_help(executable: str) -> str:
    """``agy --help`` output (no login, no model call)."""
    with isolated_cwd() as cwd:
        out = subprocess.run(
            [executable, "--help"],
            cwd=cwd, env=runtime_env(cwd), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=HELP_TIMEOUT_SECONDS,
        )
    out.check_returncode()
    return (out.stdout or "") + (out.stderr or "")


def missing_flags(help_text: str) -> list[str]:
    return [f for f in REQUIRED_FLAGS
            if not re.search(rf"(?<![\w-]){re.escape(f)}(?![\w-])", help_text)]


def check_cli(env: dict | None = None) -> str:
    """Path of an ``agy`` CLI supporting every isolation flag, or raise AgyRuntimeError."""
    exe = find_agy(env)
    if not exe:
        raise AgyRuntimeError(
            f"Antigravity CLI (`agy`) not found on PATH. {INSTALL_HINT}",
            kind="setup",
        )
    key = _fingerprint(exe)
    if _capable.get(key):
        return exe
    try:
        help_text = _probe_help(exe)
    except (OSError, subprocess.SubprocessError) as e:
        raise AgyRuntimeError(
            f"Could not run '{exe} --help' to check the Antigravity CLI ({type(e).__name__}). "
            "Sellbird sends no prompt until it can confirm the CLI isolates calls.",
            kind="setup",
        ) from e
    missing = missing_flags(help_text)
    if missing:
        raise AgyRuntimeError(
            f"This Antigravity CLI ({exe}) lacks {', '.join(missing)}, which Sellbird needs "
            "to keep tools, skills, and workspace rules out of its prompts. Update with "
            "'agy update' and Sellbird resumes on its own. No prompt was sent.",
            kind="setup",
        )
    _capable[key] = True
    return exe


def clear_cache() -> None:
    _capable.clear()


def build_command(
    executable: str,
    model: str = "",
    effort: str = "",
    timeout_seconds: float = 300,
) -> list[str]:
    """argv for one isolated, tool-less stream-json call. Prompt goes on stdin."""
    timeout_s = max(1, int(round(timeout_seconds)))
    cmd = [
        executable,
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--disable-slash-commands",
        "--sandbox",
        "--settings", json.dumps(ISOLATED_SETTINGS, separators=(",", ":")),
        "--print-timeout", f"{timeout_s}s",
    ]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    return cmd


def encode_stream_prompt(prompt: str) -> bytes:
    """Encode one prompt as an Antigravity ``stream-json`` user event line."""
    line = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
    return (line + "\n").encode("utf-8")


def _classify_error(message: str) -> tuple[str, bool]:
    low = (message or "").lower()
    if any(p in low for p in _NON_RETRYABLE_AUTH_PATTERNS):
        return "auth", False
    if any(p in low for p in _NON_RETRYABLE_REQUEST_PATTERNS):
        return "setup", False
    if any(p in low for p in _USAGE_LIMIT_PATTERNS):
        return "usage_limit", False
    return "transient", True


def parse_stream_events(raw_stdout: str, default_model: str = "") -> AgyResult:
    """Parse NDJSON output from ``agy --output-format stream-json``.

    Raises ``AgyRuntimeError`` if any tool or subagent step was attempted, if
    permission_mode became ``always-proceed``, or if the terminal ``result``
    reports an error or is missing.
    """
    model = default_model
    result_payload: dict | None = None

    for line in (raw_stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("event")
        if kind == "init":
            init = event.get("init") or {}
            if isinstance(init, dict):
                if init.get("permission_mode") == "always-proceed":
                    raise AgyRuntimeError(
                        "Antigravity session unexpectedly entered always-proceed mode; aborting.",
                        kind="isolation",
                    )
                if init.get("model"):
                    model = str(init["model"])
        elif kind == "step_update":
            step = event.get("step_update") or {}
            if isinstance(step, dict):
                step_type = str(step.get("step_type") or "")
                if step_type == "tool" or step.get("tool_info") or step.get("subagent_info"):
                    raise AgyRuntimeError(
                        f"Antigravity model attempted disallowed action ({step_type or 'tool'}); aborted.",
                        kind="isolation",
                    )
        elif kind == "result":
            res = event.get("result")
            if isinstance(res, dict):
                result_payload = res

    if result_payload is None:
        raise AgyRuntimeError(
            "Antigravity CLI returned no terminal result event.",
            kind="protocol",
            retryable=True,
        )

    status = str(result_payload.get("status") or "")
    if status != "SUCCESS":
        err = str(result_payload.get("error") or status or "unknown error")
        err_kind, retryable = _classify_error(err)
        raise AgyRuntimeError(
            f"Antigravity call failed ({status}): {err[:300]}",
            kind=err_kind,
            retryable=retryable,
        )

    usage_raw = result_payload.get("usage") or {}
    if not isinstance(usage_raw, dict):
        usage_raw = {}
    usage = {
        "input_tokens": int(usage_raw.get("input_tokens") or 0),
        "output_tokens": int(usage_raw.get("output_tokens") or 0),
        "cache_read_tokens": int(usage_raw.get("cache_read_tokens") or 0),
        "cache_creation_tokens": 0,
        "cost_usd": 0.0,
    }
    duration_ms = int(round(float(result_payload.get("duration_seconds") or 0.0) * 1000))
    return AgyResult(
        text=str(result_payload.get("response") or "").strip(),
        conversation_id=str(result_payload.get("conversation_id") or ""),
        model=model or "agy",
        duration_ms=duration_ms,
        num_turns=int(result_payload.get("num_turns") or 1),
        usage=usage,
    )


async def run_agy(
    prompt: str,
    *,
    model: str = "",
    effort: str = "",
    timeout: float = 300.0,
) -> AgyResult:
    """Execute one isolated, tool-less prompt via ``agy`` and return AgyResult."""
    executable = await asyncio.to_thread(check_cli)
    cmd = build_command(executable, model=model, effort=effort, timeout_seconds=timeout)
    payload = encode_stream_prompt(prompt)

    with isolated_cwd() as cwd:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            env=runtime_env(cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(payload),
                timeout=timeout,
            )
        except asyncio.TimeoutError as e:
            try:
                process.kill()
                await process.wait()
            except ProcessLookupError:
                pass
            raise AgyRuntimeError(
                f"Antigravity call timed out after {timeout:.0f}s.",
                kind="timeout",
                retryable=True,
            ) from e
        except BaseException:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=KILL_REAP_SECONDS)
            except Exception as e:
                logger.warning("Antigravity child not reaped on shutdown: %r", e)
            raise

    raw_out = (stdout or b"").decode("utf-8", errors="replace")
    raw_err = (stderr or b"").decode("utf-8", errors="replace").strip()

    if raw_out.strip():
        # Prefer parsing stream-json even on non-zero exit because agy puts
        # structured errors in the terminal `result` event.
        try:
            return parse_stream_events(raw_out, default_model=model)
        except AgyRuntimeError as e:
            if process.returncode == 0 or e.kind != "protocol":
                raise

    if process.returncode != 0:
        err_kind, retryable = _classify_error(raw_err)
        tail = raw_err[-300:] if len(raw_err) > 300 else raw_err
        raise AgyRuntimeError(
            f"Antigravity exited with code {process.returncode}: {tail}",
            kind=err_kind,
            retryable=retryable,
        )

    return parse_stream_events(raw_out, default_model=model)


def parse_usage_payload(raw_stdout: str, model: str = "") -> dict | None:
    """Parse ``agy usage --json`` stdout into Sellbird's quota window dict.

    Returns ``{"five_hour": {"utilization": float, "resets_at": str},
    "seven_day": ...}`` or ``None`` if unavailable.
    """
    try:
        payload = json.loads((raw_stdout or "").strip())
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return None
    cmd = payload.get("command") or {}
    data = cmd.get("data") if isinstance(cmd, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list) or not groups:
        return None

    selected_groups = groups
    if model:
        stripped = re.sub(r"-(?:none|low|medium|high|xhigh|max)$", "", model.lower())
        needles = {model.lower(), model.lower().replace("-", " "), stripped, stripped.replace("-", " ")}
        matched = [
            g for g in groups
            if isinstance(g, dict) and any(
                n in str(g.get("description") or "").lower()
                or n in str(g.get("name") or "").lower()
                for n in needles if n
            )
        ]
        if matched:
            selected_groups = matched

    window_map = {"5h": "five_hour", "weekly": "seven_day"}
    windows: dict[str, dict] = {}
    for group in selected_groups:
        if not isinstance(group, dict):
            continue
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            raw_win = str(bucket.get("window") or "").lower()
            key = window_map.get(raw_win, raw_win)
            if not key:
                continue
            rem = bucket.get("remaining_fraction")
            if not isinstance(rem, (int, float)):
                continue
            util = round(max(0.0, min(100.0, (1.0 - float(rem)) * 100.0)), 2)
            resets_at = str(bucket.get("reset_time") or "")
            existing = windows.get(key)
            if existing is None or util > existing["utilization"]:
                windows[key] = {"utilization": util, "resets_at": resets_at}
    return windows or None


class AgyQuotaClient:
    """Cached reader of Antigravity CLI subscription quota (``agy usage --json``)."""

    def __init__(self, model: str = ""):
        self.model = model
        self._cache: dict | None = None
        self._cache_at = 0.0
        self._cache_ttl = 0.0
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._cache = None
        self._cache_at = 0.0
        self._cache_ttl = 0.0

    async def get_utilization(self) -> dict | None:
        async with self._lock:
            now = time.monotonic()
            if self._cache_at and now - self._cache_at < self._cache_ttl:
                return self._cache
            result = await self._fetch()
            self._cache = result
            self._cache_at = now
            self._cache_ttl = CACHE_TTL_OK if result else CACHE_TTL_FAIL
            return result

    async def _fetch(self) -> dict | None:
        exe = find_agy()
        if not exe:
            return None
        try:
            with isolated_cwd() as cwd:
                proc = await asyncio.create_subprocess_exec(
                    exe, "usage", "--json",
                    cwd=cwd,
                    env=runtime_env(cwd),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, _ = await asyncio.wait_for(
                        proc.communicate(),
                        timeout=USAGE_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                        await proc.wait()
                    except ProcessLookupError:
                        pass
                    return None
        except OSError as e:
            logger.debug("agy usage check failed: %s", e)
            return None

        if proc.returncode != 0:
            return None
        return parse_usage_payload(
            (stdout or b"").decode("utf-8", errors="replace"),
            model=self.model,
        )
