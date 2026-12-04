"""Architecture guards (ADR-0001, ADR-0008) and the S0 network-isolation safeguard.

Static checks over the source: Sentinel never imports other applications' packages; the core has no LLM client;
outbound network access and process execution exist only in the service-check runners (S2, ADR-0010), each module
limited to exactly what it needs; only the approved dependencies are declared.
"""

from __future__ import annotations

import ast
import socket
import threading
import tomllib
from pathlib import Path

import pytest

import infra_sentinel

SRC = Path(infra_sentinel.__file__).parent
CORE = SRC.parents[1]
SENTINEL = CORE.parent


def _python_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if ".venv" not in p.parts and "__pycache__" not in p.parts]


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def _violations(root: Path, forbidden: set[str]) -> list[str]:
    bad = []
    for path in _python_files(root):
        for module in _imports(path):
            if any(module == f or module.startswith(f + ".") for f in forbidden):
                bad.append(f"{path.relative_to(SENTINEL)}: {module}")
    return bad


def test_agent_and_deploy_tool_never_import_the_core() -> None:
    # The Node Agent runs on other machines and the deploy tool with another Python environment: both are standalone.
    assert _violations(SENTINEL / "agent", {"infra_sentinel", "fastapi", "pydantic", "uvicorn"}) == []
    assert _violations(SENTINEL / "deploy", {"infra_sentinel", "fastapi", "pydantic", "uvicorn"}) == []


def test_sources_are_found() -> None:
    assert len(_python_files(SRC)) >= 15 and len(_python_files(CORE / "tests")) >= 9


def test_sentinel_never_imports_other_applications() -> None:
    # Sentinel stays self-contained even when it shares a repository with other applications.
    assert _violations(SENTINEL, {"backend", "worker"}) == []


def test_core_has_no_llm_client() -> None:
    llm = {
        "openai",
        "anthropic",
        "litellm",
        "langchain",
        "langchain_core",
        "ollama",
        "cohere",
        "mistralai",
        "google.generativeai",
        "google.genai",
    }
    assert _violations(SRC, llm) == []


def test_ai_stays_out_of_the_monitoring_path() -> None:
    """ADR-0008 / ADR-0015: only the AI endpoints use the AI package; monitoring, incidents, notifications, readiness,
    the domain rules, the database layer and the board console never do (the console only reads stored text)."""
    importers = {v.split(":")[0] for v in _violations(SRC, {"infra_sentinel.ai"})}
    own = {str(p.relative_to(SENTINEL)) for p in (SRC / "ai").glob("*.py")}
    assert importers - own == {"core/src/infra_sentinel/api/ai.py"}
    # The AI package reaches the provider only through the notification HTTP helper (no client of its own).
    assert _violations(SRC / "ai", {"socket", "urllib", "http", "ssl", "subprocess", "httpx", "requests"}) == []


# The only modules allowed to reach the network or start a process (check runners and notification delivery), and
# exactly which client each may use.
CHECK_RUNNER_ALLOWANCES = {
    "checks/http.py": {"urllib.request", "urllib.error", "http.client"},
    "checks/tcp.py": {"socket"},
    "checks/dns.py": {"socket"},
    "checks/ping.py": {"subprocess"},
    "checks/reasons.py": {"socket", "ssl", "http.client"},  # exception types only: failures in plain words
    "notify/http.py": {"urllib.request", "urllib.error", "http.client"},  # notification delivery (S3, ADR-0011)
}


def _outside_allowances(violations: list[str]) -> list[str]:
    allowed = {
        f"core/src/infra_sentinel/{path}: {module}" for path, mods in CHECK_RUNNER_ALLOWANCES.items() for module in mods
    }
    return [v for v in violations if v not in allowed]


def test_outbound_network_only_in_runners_and_notifiers() -> None:
    clients = {
        "socket",
        "urllib.request",
        "http.client",
        "httpx",
        "requests",
        "aiohttp",
        "smtplib",
        "ftplib",
        "paramiko",
        "telnetlib",
        "ssl",
        "urllib.error",
    }
    assert _outside_allowances(_violations(SRC, clients)) == []
    # Every allowance is actually used (so the list cannot silently grow stale).
    used = set(_violations(SRC, clients | {"subprocess"}))
    assert len(used) == sum(len(m) for m in CHECK_RUNNER_ALLOWANCES.values())


def test_processes_only_in_the_ping_runner() -> None:
    assert _outside_allowances(_violations(SRC, {"subprocess", "pty", "multiprocessing"})) == []
    exec_calls = {"system", "popen", "execv", "execve", "execl", "execlp", "execvp", "spawnl", "spawnv", "fork"}
    bad = []
    for path in _python_files(SRC):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in exec_calls
            ):
                bad.append(f"{path.name}: os.{node.attr}")
    assert bad == []


def test_settings_never_load_dotenv_into_the_process() -> None:
    assert _violations(SRC, {"dotenv"}) == []
    assert not any("load_dotenv" in p.read_text(encoding="utf-8") for p in _python_files(SRC))


def test_only_approved_dependencies() -> None:
    project = tomllib.loads((CORE / "pyproject.toml").read_text(encoding="utf-8"))

    def names(specs: list[str]) -> set[str]:
        return {s.split(">")[0].split("=")[0].split("<")[0].strip() for s in specs}

    assert names(project["project"]["dependencies"]) == {"fastapi", "uvicorn", "pydantic-settings", "lameenc"}
    assert names(project["dependency-groups"]["dev"]) == {"pytest", "httpx"}


class TestNetworkGuard:
    def test_non_loopback_connection_is_blocked(self) -> None:
        # 192.0.2.1 is TEST-NET-1 (documentation only); the guard refuses before any packet is sent.
        with pytest.raises(RuntimeError, match="only use loopback"):
            socket.create_connection(("192.0.2.1", 80), timeout=0.1)

    def test_name_lookup_is_blocked(self) -> None:
        with pytest.raises(RuntimeError, match="only use loopback"):
            socket.getaddrinfo("example.com", 443)

    def test_udp_to_non_loopback_is_blocked(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, pytest.raises(RuntimeError):
            udp.sendto(b"x", ("192.0.2.1", 53))

    def test_loopback_mock_server_on_ephemeral_port_is_allowed(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            port = server.getsockname()[1]

            def answer() -> None:
                conn, _ = server.accept()
                with conn:
                    conn.sendall(b"pong")

            thread = threading.Thread(target=answer)
            thread.start()
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                assert client.recv(4) == b"pong"
            thread.join(timeout=2)
