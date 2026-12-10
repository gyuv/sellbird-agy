"""Tests for Antigravity CLI (``agy``) brain runtime, quota client, MCP install,
connect integration, state tracking, and bundled Antigravity plugin."""

import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

import sellbird.agy_runtime as agy_rt
import sellbird.brain as brain_mod
import sellbird.dashboard as dash
import sellbird.humanize as humanize_mod
from sellbird import connect
from sellbird import mcp_install as mi
from sellbird.brain import Brain
from sellbird.config import BrainConfig, SellbirdConfig, UsageConfig
from sellbird.paths import PROJECT_ROOT
from sellbird.state import StateManager

NOW = datetime(2026, 12, 10, 14, 0, 0)

BASE = {
    "persona": {"name": "H", "company": "A", "role": "B", "email": "e", "linkedin": "", "tone": "t"},
    "product": {"name": "P", "description": "D", "pricing": "$1", "key_benefits": [],
                "objection_responses": {}},
    "icp": {"industries": [], "company_size": "", "titles": [], "geography": []},
}


@pytest_asyncio.fixture
async def state():
    with tempfile.TemporaryDirectory() as tmpdir:
        sm = StateManager(os.path.join(tmpdir, "test.db"))
        await sm.init_db()
        yield sm


# ── Config defaults & validation ──


def test_agy_is_default_brain_provider():
    cfg = SellbirdConfig(**BASE)
    assert cfg.brain.provider == "agy"
    assert BrainConfig().provider == "agy"
    assert BrainConfig(provider="agy", reasoning_effort="max").reasoning_effort == "max"
    assert BrainConfig(provider="agy", reasoning_effort="none").reasoning_effort == "none"


def test_usage_config_max_daily_quota_percent_alias():
    u = UsageConfig(max_daily_quota_percent=65.0)
    assert u.max_daily_claude_percent == 65.0


# ── Isolation flags, env, cwd, and CLI probe ──


def test_build_command_enforces_isolation_and_hides_prompt():
    cmd = agy_rt.build_command("/usr/local/bin/agy", model="gemini-4-hydrogen-high",
                               effort="medium", timeout_seconds=120)
    assert cmd[0] == "/usr/local/bin/agy"
    assert cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert "--disable-slash-commands" in cmd
    assert "--sandbox" in cmd
    assert cmd[cmd.index("--print-timeout") + 1] == "120s"
    assert cmd[cmd.index("--model") + 1] == "gemini-4-hydrogen-high"
    assert cmd[cmd.index("--effort") + 1] == "medium"

    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings["agentMode"] == ""
    assert settings["toolPermission"] == "strict"
    assert settings["allowNonWorkspaceAccess"] is False
    assert settings["enableTerminalSandbox"] is True
    assert settings["disableSlashCommands"] is True
    assert set(settings["permissions"]["deny"]) >= {
        "command(*)", "read_file(*)", "write_file(*)",
        "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)",
    }


def test_missing_flags_and_missing_cli_fail_closed(monkeypatch):
    monkeypatch.setattr(agy_rt, "find_agy", lambda env=None: None)
    with pytest.raises(agy_rt.AgyRuntimeError, match="not found"):
        agy_rt.check_cli()

    monkeypatch.setattr(agy_rt, "find_agy", lambda env=None: "/usr/local/bin/agy")
    monkeypatch.setattr(agy_rt, "_probe_help", lambda exe: "--output-format json")
    with pytest.raises(agy_rt.AgyRuntimeError, match="--input-format"):
        agy_rt.check_cli()


def test_runtime_env_strips_session_vars_and_keeps_login():
    base = {
        "HOME": "/home/op",
        "PATH": "/usr/bin",
        "GEMINI_API_KEY": "fake-key",
        "AGY_PROJECT_DIR": "/some/project",
        "CLAUDECODE": "1",
        "OLDPWD": "/old",
    }
    env = agy_rt.runtime_env("/tmp/empty-dir", base=base)
    assert env["PWD"] == "/tmp/empty-dir"
    assert env["GEMINI_API_KEY"] == "fake-key"
    assert "AGY_PROJECT_DIR" not in env
    assert "CLAUDECODE" not in env
    assert "OLDPWD" not in env


# ── Stream-JSON parsing & tool-call abort ──


def test_parse_stream_events_success():
    ndjson = "\n".join([
        json.dumps({
            "event": "init",
            "conversation_id": "conv-123",
            "init": {"cwd": "/tmp/x", "permission_mode": "request-review", "model": "gemini-4-hydrogen-high"},
        }),
        json.dumps({
            "event": "step_update",
            "step_update": {"step_index": 0, "state": "DONE", "step_type": "user_input"},
        }),
        json.dumps({
            "event": "step_update",
            "step_update": {"step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": "Hello"},
        }),
        json.dumps({
            "event": "result",
            "result": {
                "conversation_id": "conv-123",
                "status": "SUCCESS",
                "response": "Hello\n",
                "duration_seconds": 2.5,
                "num_turns": 1,
                "usage": {
                    "input_tokens": 120,
                    "output_tokens": 15,
                    "thinking_tokens": 5,
                    "cache_read_tokens": 80,
                    "total_tokens": 135,
                },
            },
        }),
    ])
    res = agy_rt.parse_stream_events(ndjson)
    assert res.text == "Hello"
    assert res.conversation_id == "conv-123"
    assert res.model == "gemini-4-hydrogen-high"
    assert res.duration_ms == 2500
    assert res.num_turns == 1
    assert res.usage == {
        "input_tokens": 120,
        "output_tokens": 15,
        "cache_read_tokens": 80,
        "cache_creation_tokens": 0,
        "cost_usd": 0.0,
    }


def test_parse_stream_events_aborts_on_tool_or_always_proceed():
    tool_stream = "\n".join([
        json.dumps({"event": "init", "init": {"permission_mode": "request-review"}}),
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "run_command"}}),
    ])
    with pytest.raises(agy_rt.AgyRuntimeError) as exc:
        agy_rt.parse_stream_events(tool_stream)
    assert exc.value.kind == "isolation"

    turbo_stream = json.dumps({"event": "init", "init": {"permission_mode": "always-proceed"}})
    with pytest.raises(agy_rt.AgyRuntimeError) as exc2:
        agy_rt.parse_stream_events(turbo_stream)
    assert exc2.value.kind == "isolation"


# ── Quota parsing ──


def test_parse_usage_payload_maps_windows_and_model():
    sample = json.dumps({
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "description": "Models within this group: Gemini 4 Hydrogen",
                        "buckets": [
                            {"window": "weekly", "remaining_fraction": 0.85, "reset_time": "2026-12-14T14:18:31Z"},
                            {"window": "5h", "remaining_fraction": 0.96, "reset_time": "2026-12-10T18:04:52Z"},
                        ],
                    },
                    {
                        "name": "Other Models",
                        "description": "Models within this group: Other",
                        "buckets": [
                            {"window": "weekly", "remaining_fraction": 0.10, "reset_time": "2026-12-14T14:18:31Z"},
                        ],
                    },
                ]
            },
        },
    })
    matched = agy_rt.parse_usage_payload(sample, model="gemini-4-hydrogen-high")
    assert matched == {
        "seven_day": {"utilization": 15.0, "resets_at": "2026-12-14T14:18:31Z"},
        "five_hour": {"utilization": 4.0, "resets_at": "2026-12-10T18:04:52Z"},
    }
    worst = agy_rt.parse_usage_payload(sample, model="")
    assert worst["seven_day"]["utilization"] == 90.0


# ── Brain(provider="agy") integration ──


class _FakeAgyProcess:
    def __init__(self, stdout_bytes: bytes, stderr_bytes: bytes = b"", returncode: int = 0, cwd: str = ""):
        self._stdout = stdout_bytes
        self._stderr = stderr_bytes
        self.returncode = returncode
        self.cwd = cwd
        self.cwd_contents = None
        self.stdin_data = None

    async def communicate(self, data=None):
        self.stdin_data = data
        if self.cwd:
            self.cwd_contents = os.listdir(self.cwd)
        return self._stdout, self._stderr


@pytest.mark.asyncio
async def test_brain_agy_runs_isolated_and_records_usage(state, monkeypatch):
    captured = {}
    ndjson = "\n".join([
        json.dumps({"event": "init", "init": {"permission_mode": "request-review", "model": "gemini-4-hydrogen-high"}}),
        json.dumps({"event": "result", "result": {
            "conversation_id": "conv-agy-1",
            "status": "SUCCESS",
            "response": '{"intent": "interested"}',
            "duration_seconds": 1.25,
            "num_turns": 1,
            "usage": {"input_tokens": 50, "output_tokens": 12, "cache_read_tokens": 10},
        }}),
    ]).encode("utf-8")

    async def fake_exec(*cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        proc = _FakeAgyProcess(ndjson, cwd=kwargs["cwd"])
        captured["proc"] = proc
        return proc

    monkeypatch.setattr(agy_rt.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.chdir(PROJECT_ROOT)

    brain = Brain(state, BrainConfig(provider="agy"))
    assert await brain.preflight() == ""
    out = await brain.think_json("Secret prospect text", agent="handler", task="classify")
    assert out == {"intent": "interested"}

    assert captured["proc"].cwd_contents == []
    assert not Path(captured["kwargs"]["cwd"]).exists()
    assert "Secret prospect text" not in " ".join(captured["cmd"])
    sent = json.loads(captured["proc"].stdin_data.decode("utf-8").strip())
    assert sent["event"] == "user"
    assert "Secret prospect text" in sent["message"]["content"]

    assert await state.get_usage_today("agy") == 1
    assert await state.get_usage_today("claude") == 0
    summary = await state.get_state_summary()
    assert summary["agy_calls"] == 1
    assert summary["usage_today_by_provider"]["agy"] == 1
    rows = await state.usage_by_provider(days=1)
    assert rows[0]["provider"] == "agy"
    assert rows[0]["output_tokens"] == 12


@pytest.mark.asyncio
async def test_brain_agy_auth_error_pauses_without_retry(state, monkeypatch):
    calls = 0
    err_ndjson = json.dumps({
        "event": "result",
        "result": {"status": "ERROR", "error": "authentication required: run agy login"},
    }).encode("utf-8")

    async def fake_exec(*cmd, **kwargs):
        nonlocal calls
        calls += 1
        return _FakeAgyProcess(err_ndjson, returncode=1, cwd=kwargs["cwd"])

    monkeypatch.setattr(agy_rt.asyncio, "create_subprocess_exec", fake_exec)
    brain = Brain(state, BrainConfig(provider="agy"))
    assert await brain.think("hi", max_retries=2) == ""
    assert calls == 1
    assert "authentication required" in brain.paused_reason
    stored = json.loads(await state.get_setting(brain_mod.BRAIN_STATUS_KEY))
    assert stored["provider"] == "agy" and stored["status"] == "paused"


# ── MCP install & connect for agy ──


def test_mcp_install_and_connect_for_agy(tmp_path):
    (tmp_path / ".gemini" / "config").mkdir(parents=True)
    cfg = tmp_path / ".gemini" / "config" / "mcp_config.json"
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "node", "args": ["x.js"]}}}),
                   encoding="utf-8")

    assert connect.detect(home=tmp_path, env={}, which=lambda _: None) == ["agy"]

    lines = []
    code = connect.run_command("agy", yes=True, home=tmp_path, env={},
                               which=lambda _: None, out=lines.append, now=NOW)
    assert code == 0
    doc = json.loads(cfg.read_text(encoding="utf-8"))
    assert doc["mcpServers"]["other"] == {"command": "node", "args": ["x.js"]}
    assert doc["mcpServers"]["sellbird"] == mi.server_entry()

    # Re-running is a no-op
    assert mi.plan_agy(home=tmp_path, which=lambda _: None).action == "none"

    # Foreign sellbird entry is refused
    cfg.write_text(json.dumps({"mcpServers": {"sellbird": {"command": "npx", "args": ["foreign"]}}}),
                   encoding="utf-8")
    assert mi.plan_agy(home=tmp_path, which=lambda _: None).action == "refuse"


def test_mcp_uninstall_agy_removes_only_sellbird(tmp_path):
    cfg_dir = tmp_path / ".gemini" / "config"
    cfg_dir.mkdir(parents=True)
    cfg = cfg_dir / "mcp_config.json"
    other = {"command": "node", "args": ["keep.js"]}
    cfg.write_text(json.dumps({"mcpServers": {"other": other, "sellbird": mi.server_entry()}}),
                   encoding="utf-8")
    change = mi.plan_uninstall_agy(home=tmp_path, which=lambda _: None)
    assert change.action == "remove"
    msg = mi.apply_change(change, now=NOW)
    assert "Antigravity CLI" in msg
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"mcpServers": {"other": other}}


# ── Dashboard status & usage for agy ──


def test_dashboard_status_and_usage_report_agy(tmp_path, monkeypatch):
    db_file = tmp_path / "sellbird.db"

    async def seed():
        sm = StateManager(str(db_file))
        await sm.init_db()
        await sm.increment_usage("agy")
        await sm.record_usage_event(
            agent="writer", task="draft", session_id="s-agy",
            model="gemini-4-hydrogen-high", input_tokens=100, output_tokens=25,
            source="agy_stream_json", provider="agy",
        )

    asyncio.run(seed())
    monkeypatch.setattr(dash, "DB_PATH", db_file)
    monkeypatch.setattr(dash, "_active_brain", lambda: BrainConfig(provider="agy"))
    dash._quota_clients.clear()

    class _StubQuota:
        async def get_utilization(self):
            return {"five_hour": {"utilization": 4.0, "resets_at": "2026-12-10T18:04:52Z"}}

    monkeypatch.setattr(dash, "_quota_client_for", lambda p, m="": _StubQuota())
    token = dash.token_store.get()
    with TestClient(dash.app, base_url="http://127.0.0.1:5555") as client:
        headers = {"Authorization": f"Bearer {token}"}
        st = client.get("/api/stats", headers=headers).json()
        assert st["agy_calls_today"] == 1
        assert st["brain_provider"] == "agy"

        usage = client.get("/api/usage", headers=headers).json()
        assert usage["provider"] == "agy"
        assert usage["quota_status"] == "available"
        assert usage["quota"]["five_hour"]["utilization"] == 4.0


# ── Humanizer fallback path & Antigravity plugin/docs ──


def test_humanize_reads_antigravity_skill_path(tmp_path, monkeypatch):
    skill = tmp_path / "humanizer.md"
    skill.write_text("---\nname: humanizer\n---\nKeep it human.", encoding="utf-8")
    monkeypatch.setattr(humanize_mod, "SKILL_PATH", skill)
    assert humanize_mod.load_skill() == "Keep it human."


def test_antigravity_plugin_and_gemini_md_present():
    plugin_root = PROJECT_ROOT / ".agents" / "plugins" / "sellbird"
    manifest = json.loads((plugin_root / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "sellbird"
    assert (plugin_root / manifest["logo"]).is_file()
    assert (plugin_root / "rules" / "AGENTS.md").is_file()
    skills_dir = plugin_root / "skills"
    skill_dirs = [p for p in skills_dir.iterdir() if p.is_dir()]
    assert len(skill_dirs) >= 5
    for d in skill_dirs:
        content = (d / "SKILL.md").read_text(encoding="utf-8")
        assert f"name: {d.name}" in content
    gemini_md = (PROJECT_ROOT / "GEMINI.md").read_text(encoding="utf-8")
    assert "sellbird recommended" in gemini_md and "agy" in gemini_md
