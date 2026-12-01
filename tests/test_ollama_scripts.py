"""Offline coverage for local-only Ollama setup and process management."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import dotenv
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def script_environment(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("app.sh", "setup-ollama.sh"):
        shutil.copy2(PROJECT_ROOT / "scripts" / name, scripts / name)
    (tmp_path / ".env").write_text(
        "LLM_PROVIDER=ollama\nOLLAMA_MODEL=qwen3.5:9b-q4_K_M\nEXPERIMENT_END_DATE=2099-12-31\n"
    )
    (tmp_path / "services").mkdir()
    shutil.copy2(PROJECT_ROOT / "services" / "trading_freeze.py", tmp_path / "services" / "trading_freeze.py")
    shutil.copy2(PROJECT_ROOT / "settings.py", tmp_path / "settings.py")
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    mock_command = (
        f"#!{sys.executable}\n"
        + """
import json
import os
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
root = Path(os.environ["FAKE_ROOT"])
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"command": name, "args": sys.argv[1:]}) + "\\n")
args = sys.argv[1:]
if name == "tmux":
    if args[0] == "has-session":
        sys.exit(0 if os.environ.get("FAKE_SESSION") == "1" and not (root / "stopped").exists() else 1)
    if args[0] == "new-session":
        (root / "started").touch()
    if args[0] == "send-keys" and args[-1] == "C-c":
        (root / "stopped").touch()
    if args[0] == "list-windows":
        print(os.environ.get("FAKE_WINDOWS", "server"))
elif name == "curl":
    if args[-1].endswith("/api/tags"):
        sys.exit(0 if (root / "started").exists() or os.environ.get("FAKE_EXTERNAL") == "1" else 1)
elif name == "ollama":
    if args[0] == "--version":
        print("ollama version test")
    elif args[0] != "pull":
        sys.exit(9)
"""
    )
    for name in ("tmux", "curl", "ollama", "sleep"):
        command = bin_path / name
        command.write_text(mock_command)
        command.chmod(0o755)
    env = {
        "PATH": f"{bin_path}:/usr/bin:/bin",
        "FAKE_ROOT": str(tmp_path),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(Path(dotenv.__file__).resolve().parents[1]),
    }
    return tmp_path, env


def run_script(script_environment, name, *args, **overrides):
    root, env = script_environment
    result = subprocess.run(
        ["/bin/bash", str(root / "scripts" / name), *args],
        cwd=root,
        env=env | overrides,
        capture_output=True,
        text=True,
        timeout=10,
    )
    log = root / "calls.jsonl"
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls


def test_app_starts_managed_ollama_with_cloud_disabled_and_lightweight_readiness(script_environment):
    result, calls = run_script(script_environment, "app.sh", "start")

    assert result.returncode == 0, result.stderr
    sessions = [call for call in calls if call["command"] == "tmux" and call["args"][0] == "new-session"]
    assert len(sessions) == 1
    assert {"command": "tmux", "args": ["has-session", "-t", "=taaveti"]} in calls
    assert "exec env OLLAMA_NO_CLOUD=1 OLLAMA_CONTEXT_LENGTH=131072 ollama serve" in sessions[0]["args"][-1]
    urls = [call["args"][-1] for call in calls if call["command"] == "curl"]
    assert any(url.endswith("/api/cycle/status") for url in urls)
    assert not any(url.endswith("/api/health") for url in urls)
    assert not any(call["command"] == "ollama" for call in calls)


@pytest.mark.parametrize("name,args", [("app.sh", ("start",)), ("setup-ollama.sh", ())])
def test_managed_context_window_can_be_overridden(script_environment, name, args):
    result, calls = run_script(script_environment, name, *args, OLLAMA_CONTEXT_LENGTH="65536")

    assert result.returncode == 0, result.stderr
    sessions = [call for call in calls if call["command"] == "tmux" and call["args"][0] == "new-session"]
    assert "OLLAMA_NO_CLOUD=1 OLLAMA_CONTEXT_LENGTH=65536" in sessions[0]["args"][-1]


@pytest.mark.parametrize("name,args", [("app.sh", ("start",)), ("setup-ollama.sh", ())])
def test_invalid_context_window_is_rejected_before_starting_a_server(script_environment, name, args):
    result, calls = run_script(script_environment, name, *args, OLLAMA_CONTEXT_LENGTH="0; unsafe")

    assert result.returncode == 1
    assert "OLLAMA_CONTEXT_LENGTH must be a positive integer" in result.stdout + result.stderr
    assert not any(call["command"] == "tmux" and call["args"][0] == "new-session" for call in calls)


def test_app_does_not_restart_external_ollama_and_discloses_cloud_setting(script_environment):
    result, calls = run_script(script_environment, "app.sh", "start", FAKE_EXTERNAL="1")

    assert result.returncode == 0, result.stderr
    assert "owner must configure OLLAMA_NO_CLOUD=1" in result.stdout
    assert not any("ollama serve" in argument for call in calls for argument in call["args"])


def test_frozen_app_starts_only_the_web_server_without_contacting_ollama(script_environment):
    result, calls = run_script(script_environment, "app.sh", "start", EXPERIMENT_END_DATE="2000-01-01")

    assert result.returncode == 0, result.stderr
    sessions = [call for call in calls if call["command"] == "tmux" and call["args"][0] == "new-session"]
    assert sessions == [{"command": "tmux", "args": ["new-session", "-d", "-s", "taaveti", "-n", "server"]}]
    assert not any(call["command"] == "ollama" or call["args"][-1].endswith("/api/tags") for call in calls)


def test_app_status_does_not_invoke_inference(script_environment):
    result, calls = run_script(script_environment, "app.sh", "status", FAKE_SESSION="1")

    assert result.returncode == 0, result.stderr
    urls = [call["args"][-1] for call in calls if call["command"] == "curl"]
    assert urls == ["http://127.0.0.1:8080/api/cycle/status"]


@pytest.mark.parametrize("windows", ["server", "server\nollama"])
def test_app_stop_gracefully_interrupts_only_owned_processes(script_environment, windows):
    result, calls = run_script(script_environment, "app.sh", "stop", FAKE_SESSION="1", FAKE_WINDOWS=windows)

    assert result.returncode == 0, result.stderr
    interrupts = [call["args"] for call in calls if call["command"] == "tmux" and call["args"][0] == "send-keys"]
    expected = [["send-keys", "-t", "taaveti:server", "C-c"]]
    if "ollama" in windows:
        expected.append(["send-keys", "-t", "taaveti:ollama", "C-c"])
    assert interrupts == expected
    assert calls[-1] == {"command": "tmux", "args": ["kill-session", "-t", "=taaveti"]}
    assert not any(call["command"] in {"curl", "ollama"} for call in calls)


@pytest.mark.parametrize("args", [(), ("local",)])
def test_setup_defaults_to_local_qwen_without_cloud_signin_or_inference(script_environment, args):
    result, calls = run_script(script_environment, "setup-ollama.sh", *args)

    assert result.returncode == 0, result.stderr
    ollama_calls = [call["args"] for call in calls if call["command"] == "ollama"]
    assert ollama_calls == [["--version"], ["pull", "qwen3.5:9b-q4_K_M"]]
    sessions = [call for call in calls if call["command"] == "tmux" and call["args"][0] == "new-session"]
    assert sessions[0]["args"][-1] == "exec env OLLAMA_NO_CLOUD=1 OLLAMA_CONTEXT_LENGTH=131072 ollama serve"
    root, _ = script_environment
    configuration = (root / ".env").read_text()
    assert "OLLAMA_MODEL=qwen3.5:9b-q4_K_M" in configuration
    assert "LLM_REQUEST_TIMEOUT_SECONDS=600" in configuration
    assert "OLLAMA_REASONING_EFFORT=none" in configuration


def test_setup_preserves_explicit_request_preferences(script_environment):
    root, _ = script_environment
    with (root / ".env").open("a") as configuration:
        configuration.write("LLM_REQUEST_TIMEOUT_SECONDS=90\nOLLAMA_REASONING_EFFORT=high\n")

    result, _ = run_script(script_environment, "setup-ollama.sh", FAKE_EXTERNAL="1")

    assert result.returncode == 0, result.stderr
    configuration = (root / ".env").read_text()
    assert configuration.count("LLM_REQUEST_TIMEOUT_SECONDS=") == 1
    assert "LLM_REQUEST_TIMEOUT_SECONDS=90" in configuration
    assert configuration.count("OLLAMA_REASONING_EFFORT=") == 1
    assert "OLLAMA_REASONING_EFFORT=high" in configuration


@pytest.mark.parametrize("args", [(), ("local",)])
def test_setup_rejects_cloud_models_without_explicit_cloud_mode(script_environment, args):
    result, calls = run_script(script_environment, "setup-ollama.sh", *args, MODEL="gpt-oss:20b-cloud")

    assert result.returncode == 2
    assert "explicit cloud mode" in result.stderr
    assert calls == []


def test_setup_rejects_unknown_mode_before_external_commands(script_environment):
    result, calls = run_script(script_environment, "setup-ollama.sh", "invalid")

    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert calls == []


def test_setup_preserves_an_existing_unhealthy_tmux_session(script_environment):
    result, calls = run_script(script_environment, "setup-ollama.sh", FAKE_SESSION="1")

    assert result.returncode == 1
    assert "already exists; inspect it first" in result.stderr
    assert not any(call["command"] == "tmux" and call["args"][0] == "kill-session" for call in calls)
