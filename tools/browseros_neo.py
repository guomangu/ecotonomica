from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit


MCP_SERVER_NAME = "browseros-neo"
MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_RESPONSE_LIMIT_BYTES = 2 * 1024 * 1024
REQUIRED_BROWSEROS_TOOLS = frozenset({"name_session", "tabs", "run", "snapshot", "navigate", "act"})


class BrowserOsDiagnosticError(RuntimeError):
    """A safe, user-facing BrowserOS MCP diagnostic failure."""


@dataclass(frozen=True)
class DesktopApp:
    path: Path
    desktop_id: str
    name: str
    exec_tokens: tuple[str, ...]

    @property
    def executable(self) -> str | None:
        for token in self.exec_tokens:
            if token in {"env", "/usr/bin/env"}:
                continue
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token):
                continue
            if token.startswith("%"):
                continue
            return token
        return None


def _applications_directories() -> list[Path]:
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    candidates = [data_home / "applications"]
    candidates.extend(Path(item) / "applications" for item in data_dirs.split(":") if item)
    result: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser()
        if resolved not in result and resolved.is_dir():
            result.append(resolved)
    return result


def _parse_desktop_entry(path: Path, applications_dir: Path) -> DesktopApp | None:
    in_main_section = False
    fields: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_main_section = line == "[Desktop Entry]"
            continue
        if not in_main_section or not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key] = value

    name = fields.get("Name", "").strip()
    if name.casefold() not in {"browseros neo", "browserclaw"}:
        return None
    if fields.get("Hidden", "false").casefold() == "true":
        return None
    if fields.get("NoDisplay", "false").casefold() == "true":
        return None
    try:
        relative = path.relative_to(applications_dir).as_posix()
        exec_tokens = tuple(shlex.split(fields.get("Exec", "")))
    except (ValueError, OSError):
        return None

    desktop_id = relative.replace("/", "-")
    if desktop_id.endswith(".desktop"):
        desktop_id = desktop_id[:-8]
    return DesktopApp(path, desktop_id, name, exec_tokens)


def find_browseros_neo() -> DesktopApp | None:
    for applications_dir in _applications_directories():
        try:
            entries = sorted(applications_dir.rglob("*.desktop"))
        except OSError:
            continue
        for path in entries:
            app = _parse_desktop_entry(path, applications_dir)
            if app:
                return app
    appimage_path = os.environ.get("BROWSEROS_NEO_APPIMAGE")
    if appimage_path:
        candidate = Path(appimage_path).expanduser()
        if candidate.is_file():
            return DesktopApp(
                candidate,
                "browseros_neo",
                "BrowserOS Neo",
                (str(candidate),),
            )
    return None


def _proc_cmdlines() -> list[tuple[int, tuple[str, ...]]]:
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return []
    processes: list[tuple[int, tuple[str, ...]]] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = tuple(part.decode("utf-8", errors="replace") for part in raw.split(b"\0") if part)
        if args:
            processes.append((pid, args))
    return processes


def find_running_pid(app: DesktopApp) -> int | None:
    executable = app.executable
    executable_name = Path(executable).name.casefold() if executable else ""
    generic_launcher = executable_name in {"env", "flatpak", "gtk-launch"}
    product_tokens = {"browseros_neo", "browseros-neo", "browserclaw", app.desktop_id.casefold()}
    if executable_name:
        product_tokens.add(executable_name)
    if app.name.casefold() == "browserclaw":
        product_tokens.add("browserclaw")

    for pid, args in _proc_cmdlines():
        normalized = [arg.casefold() for arg in args]
        basenames = {Path(arg).name.casefold() for arg in args}
        if executable_name and not generic_launcher and executable_name in basenames:
            return pid
        if any(token and token in normalized for token in product_tokens):
            return pid
        if any("/browseros-claw-server" in arg for arg in normalized):
            return pid
    return None


def _desktop_exec(app: DesktopApp) -> list[str]:
    # Field codes are supplied by a user file/URL open action. This launcher
    # starts the browser without creating or navigating to another tab.
    command = []
    for token in app.exec_tokens:
        cleaned = re.sub(r"%[fFuUdDnNickvm]", "", token)
        if cleaned:
            command.append(cleaned)
    if command and command[0] in {"env", "/usr/bin/env"}:
        command = [
            token
            for token in command[1:]
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token)
        ]
    return command


def _wait_for_running(app: DesktopApp, timeout_seconds: float) -> int | None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        pid = find_running_pid(app)
        if pid:
            return pid
        time.sleep(0.25)
    return find_running_pid(app)


def _launch(app: DesktopApp, timeout_seconds: float) -> tuple[int | None, str | None]:
    gtk_launch = shutil.which("gtk-launch")
    launch_error: str | None = None
    if gtk_launch:
        try:
            completed = subprocess.run(
                [gtk_launch, app.desktop_id],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if completed.returncode == 0:
                launch_error = None
            else:
                launch_error = (completed.stderr or completed.stdout).strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            launch_error = str(exc)
        pid = _wait_for_running(app, min(timeout_seconds, 4.0))
        if pid:
            return pid, None

    command = _desktop_exec(app)
    executable = app.executable
    if not command:
        return None, f"Aucune commande de lancement exploitable dans {app.path}."

    if not gtk_launch:
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            launch_error = str(exc)
        pid = _wait_for_running(app, min(timeout_seconds, 4.0))
        if pid:
            return pid, None

    if executable and executable.casefold().endswith(".appimage"):
        env = os.environ.copy()
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            return None, f"Lancement AppImage impossible : {exc}; gtk-launch : {launch_error or 'indisponible'}"
        pid = _wait_for_running(app, timeout_seconds)
        if pid:
            return pid, None

    details = f"gtk-launch : {launch_error}" if launch_error else "aucun processus actif détecté"
    return None, f"BrowserOS Neo ne s'est pas lancé ({details})."


def _read_codex_mcp_entry() -> tuple[dict[str, object] | None, str | None]:
    codex = shutil.which("codex")
    if not codex:
        return None, "Codex CLI absent du PATH."
    try:
        completed = subprocess.run(
            [codex, "mcp", "list", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, "Impossible de lire la configuration MCP de Codex."
    if completed.returncode != 0:
        return None, "Codex n'a pas pu lister sa configuration MCP."
    try:
        entries = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        return None, "La sortie de configuration MCP de Codex est illisible."
    if not isinstance(entries, list):
        return None, "La sortie de configuration MCP de Codex n'est pas une liste."
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == MCP_SERVER_NAME:
            return entry, None
    return None, "L'entrée browseros-neo est absente de la configuration MCP Codex."


def _codex_cli_version() -> str | None:
    codex = shutil.which("codex")
    if not codex:
        return None
    try:
        completed = subprocess.run(
            [codex, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = (completed.stdout or completed.stderr).strip().splitlines()
    return value[0][:120] if completed.returncode == 0 and value else None


def _local_http_url(entry: dict[str, object]) -> tuple[SplitResult | None, str | None]:
    if entry.get("enabled") is False:
        return None, "L'entrée browseros-neo est désactivée dans Codex."
    transport = entry.get("transport")
    if not isinstance(transport, dict) or transport.get("type") != "streamable_http":
        return None, "L'entrée browseros-neo n'utilise pas Streamable HTTP."
    value = transport.get("url")
    if not isinstance(value, str):
        return None, "L'URL MCP browseros-neo est absente."
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None, "L'URL MCP browseros-neo est invalide."
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path
    ):
        return None, "Le diagnostic ne contacte que l'endpoint HTTP local de BrowserOS."
    if port is not None and not 1 <= port <= 65535:
        return None, "Le port de l'endpoint MCP browseros-neo est invalide."
    return parsed, None


def _decode_mcp_messages(body: bytes, content_type: str) -> list[dict[str, object]]:
    if len(body) > MCP_RESPONSE_LIMIT_BYTES:
        raise BrowserOsDiagnosticError("La réponse MCP dépasse la limite de diagnostic.")
    text = body.decode("utf-8", errors="replace")
    if "application/json" in content_type.casefold():
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BrowserOsDiagnosticError("La réponse JSON-RPC est invalide.") from exc
        if isinstance(value, dict):
            return [value]
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        return []

    messages: list[dict[str, object]] = []
    data_lines: list[str] = []

    def flush_event() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines)
        data_lines.clear()
        if not payload:
            return
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return
        if isinstance(value, dict):
            messages.append(value)
        elif isinstance(value, list):
            messages.extend(item for item in value if isinstance(item, dict))

    for line in text.splitlines():
        if not line:
            flush_event()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    flush_event()
    return messages


def _read_bounded_response(response: http.client.HTTPResponse) -> bytes:
    result = bytearray()
    while len(result) <= MCP_RESPONSE_LIMIT_BYTES:
        chunk = response.read(min(64 * 1024, MCP_RESPONSE_LIMIT_BYTES + 1 - len(result)))
        if not chunk:
            return bytes(result)
        result.extend(chunk)
    raise BrowserOsDiagnosticError("La réponse MCP dépasse la limite de diagnostic.")


def _mcp_request(
    connection: http.client.HTTPConnection,
    target: str,
    request: dict[str, object],
    protocol: str,
    session_id: str | None = None,
) -> tuple[int, dict[str, str], list[dict[str, object]]]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": protocol,
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    connection.request("POST", target, body=json.dumps(request), headers=headers)
    response = connection.getresponse()
    body = _read_bounded_response(response)
    response_headers = {name.casefold(): value for name, value in response.getheaders()}
    messages = _decode_mcp_messages(body, response_headers.get("content-type", ""))
    return response.status, response_headers, messages


def _rpc_result(messages: list[dict[str, object]], request_id: int) -> dict[str, object]:
    message = next((item for item in messages if item.get("id") == request_id), None)
    if not isinstance(message, dict):
        raise BrowserOsDiagnosticError("Le serveur MCP n'a pas répondu à la requête.")
    error = message.get("error")
    if isinstance(error, dict):
        # Do not echo raw server messages; they can contain endpoint details.
        raise BrowserOsDiagnosticError("Le serveur MCP a refusé la requête de diagnostic.")
    result = message.get("result")
    if not isinstance(result, dict):
        raise BrowserOsDiagnosticError("La réponse MCP n'a pas le format attendu.")
    return result


def _probe_mcp_tools(endpoint: SplitResult) -> set[str]:
    host = endpoint.hostname
    if not host:
        raise BrowserOsDiagnosticError("L'hôte de l'endpoint MCP est absent.")
    port = endpoint.port or 80
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise BrowserOsDiagnosticError("L'hôte de l'endpoint MCP local est injoignable.") from None
    if not addresses or any(
        not ipaddress.ip_address(address[4][0].split("%", 1)[0]).is_loopback
        for address in addresses
    ):
        raise BrowserOsDiagnosticError("Le diagnostic ne contacte que l'endpoint HTTP local de BrowserOS.")
    target = endpoint.path + (f"?{endpoint.query}" if endpoint.query else "")
    connection = http.client.HTTPConnection(host, port, timeout=3)
    session_id: str | None = None
    protocol = MCP_PROTOCOL_VERSION
    try:
        status, headers, messages = _mcp_request(
            connection,
            target,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol,
                    "capabilities": {},
                    "clientInfo": {"name": "ecotonomica-browseros-diagnostic", "version": "1.0"},
                },
            },
            protocol,
        )
        session_id = headers.get("mcp-session-id")
        if status != 200:
            raise BrowserOsDiagnosticError(f"Initialisation MCP refusée (HTTP {status}).")
        initialized = _rpc_result(messages, 1)
        negotiated = initialized.get("protocolVersion")
        if isinstance(negotiated, str) and negotiated:
            protocol = negotiated
        notify_status, _, _ = _mcp_request(
            connection,
            target,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            protocol,
            session_id,
        )
        if notify_status not in {200, 202, 204}:
            raise BrowserOsDiagnosticError(f"Initialisation MCP incomplète (HTTP {notify_status}).")
        status, _, messages = _mcp_request(
            connection,
            target,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            protocol,
            session_id,
        )
        if status != 200:
            raise BrowserOsDiagnosticError(f"Inventaire des outils refusé (HTTP {status}).")
        result = _rpc_result(messages, 2)
        tools = result.get("tools")
        if not isinstance(tools, list):
            raise BrowserOsDiagnosticError("L'inventaire MCP ne contient pas de liste d'outils.")
        return {
            item["name"]
            for item in tools
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
    except (OSError, TimeoutError, http.client.HTTPException):
        raise BrowserOsDiagnosticError("L'endpoint MCP local ne répond pas correctement.") from None
    finally:
        if session_id:
            try:
                delete_headers = {"Mcp-Session-Id": session_id, "MCP-Protocol-Version": protocol}
                connection.request("DELETE", target, headers=delete_headers)
                cleanup = connection.getresponse()
                cleanup.read(4096)
            except (OSError, TimeoutError, http.client.HTTPException):
                pass
        connection.close()


def _wait_for_browseros_mcp(timeout_seconds: float) -> tuple[set[str] | None, str | None]:
    """Wait until BrowserOS completes MCP initialization and exposes required tools."""
    entry, entry_error = _read_codex_mcp_entry()
    if entry_error:
        return None, entry_error
    assert entry is not None
    endpoint, endpoint_error = _local_http_url(entry)
    if endpoint_error:
        return None, endpoint_error
    assert endpoint is not None

    deadline = time.monotonic() + max(0.0, timeout_seconds)
    last_error = "Le serveur MCP BrowserOS n'est pas encore prêt."
    while True:
        try:
            names = _probe_mcp_tools(endpoint)
            missing = REQUIRED_BROWSEROS_TOOLS - names
            if not missing:
                return names, None
            last_error = "Outils BrowserOS requis absents du catalogue : " + ", ".join(sorted(missing))
        except BrowserOsDiagnosticError as exc:
            last_error = str(exc)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, last_error
        time.sleep(min(0.5, remaining))


def diagnose_browseros() -> int:
    """Check the local app, Codex registration, and BrowserOS MCP tool catalog."""
    version = _codex_cli_version()
    if version:
        print(f"Codex CLI: {version}")
    app = find_browseros_neo()
    pid = find_running_pid(app) if app else None
    print("BrowserOS Neo process: " + (f"RUNNING (PID {pid})" if pid else "NOT DETECTED"))

    entry, entry_error = _read_codex_mcp_entry()
    if entry_error:
        print("Codex MCP entry: NOT READY (" + entry_error + ")")
        print("BrowserOS active-session tools: NOT CHECKED by this local CLI.")
        return 1
    assert entry is not None
    auth_status = entry.get("auth_status")
    print("Codex MCP entry: ENABLED (browseros-neo)")
    if isinstance(auth_status, str) and auth_status.casefold() == "unsupported":
        print("Codex auth status: unsupported; this describes auth capability, not endpoint health.")

    endpoint, endpoint_error = _local_http_url(entry)
    if endpoint_error:
        print("Local MCP endpoint: NOT PROBED (" + endpoint_error + ")")
        print("BrowserOS active-session tools: NOT CHECKED by this local CLI.")
        return 1
    assert endpoint is not None
    try:
        names = _probe_mcp_tools(endpoint)
    except BrowserOsDiagnosticError as exc:
        print("BrowserOS MCP handshake: FAILED (" + str(exc) + ")")
        print("BrowserOS active-session tools: NOT CHECKED by this local CLI.")
        return 1

    available = len(REQUIRED_BROWSEROS_TOOLS & names)
    print(f"BrowserOS MCP handshake: READY ({len(names)} tools; required {available}/{len(REQUIRED_BROWSEROS_TOOLS)})")
    missing = sorted(REQUIRED_BROWSEROS_TOOLS - names)
    if missing:
        print("Required tools missing from server catalog: " + ", ".join(missing))
    print("BrowserOS active-session tools: NOT CHECKED by this local CLI.")
    print(
        "A healthy server catalog does not prove that this Codex thread loaded those tools. "
        "Check the thread's tool inventory; if absent, restart Codex and open a fresh local thread."
    )
    return 0 if pid and available == len(REQUIRED_BROWSEROS_TOOLS) else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Détecte ou lance BrowserOS Neo sans ouvrir de page de test."
    )
    parser.add_argument("action", choices=("status", "ensure-running", "diagnose"))
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Délai maximum par étape : lancement du processus puis disponibilité du serveur MCP.",
    )
    args = parser.parse_args()

    if args.action == "diagnose":
        return diagnose_browseros()

    app = find_browseros_neo()
    if not app:
        print(
            "BrowserOS Neo introuvable : aucun lanceur XDG nommé BrowserOS neo ou BrowserClaw.",
            file=sys.stderr,
        )
        return 3

    pid = find_running_pid(app)
    if pid:
        print(f"BrowserOS Neo déjà ouvert (PID {pid}); réutilise cette instance et ses onglets.")
        if args.action == "status":
            return 0
    if args.action == "status":
        print(f"BrowserOS Neo installé ({app.path}), mais aucun processus actif n'a été détecté.")
        return 1

    if not pid:
        pid, error = _launch(app, max(0.0, args.timeout))
        if error or not pid:
            print(error or "BrowserOS Neo ne s'est pas lancé.", file=sys.stderr)
            return 4
        print(f"BrowserOS Neo lancé (PID {pid}); le lanceur n'a transmis aucune URL de test.")

    names, error = _wait_for_browseros_mcp(max(0.0, args.timeout))
    if error:
        print(f"BrowserOS Neo est ouvert (PID {pid}), mais son MCP n'est pas prêt : {error}", file=sys.stderr)
        return 5
    assert names is not None
    print(
        f"BrowserOS MCP prêt ({len(names)} outils; "
        f"{len(REQUIRED_BROWSEROS_TOOLS & names)}/{len(REQUIRED_BROWSEROS_TOOLS)} requis)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
