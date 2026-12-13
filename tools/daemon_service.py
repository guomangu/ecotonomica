from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from tools.git_worktree import validate_project_name


def unit_name(project_name: str) -> str:
    validate_project_name(project_name)
    return f"codex-swarm-{project_name}.service"


def unit_directory() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    root = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return root / "systemd" / "user"


def _quote_unit_argument(value: str) -> str:
    if any(char in value for char in "\0\r\n"):
        raise ValueError("Argument systemd invalide.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _escape_unit_path(value: str) -> str:
    if not Path(value).is_absolute() or any(char in value for char in "\0\r\n"):
        raise ValueError("Le chemin du service systemd doit être absolu et tenir sur une ligne.")
    escaped: list[str] = []
    for char in value:
        if char == "%":
            escaped.append("%%")
        elif char in " \\\"\t":
            escaped.append("".join(f"\\x{byte:02x}" for byte in char.encode("utf-8")))
        else:
            escaped.append(char)
    return "".join(escaped)


def render_unit(
    project_name: str,
    run_id: str,
    *,
    systemd_inhibit: Path,
    python_bin: Path,
    runner: Path,
    base_dir: Path,
    path: str,
    home: str,
    codex_home: str | None = None,
    xdg_config_home: str | None = None,
    max_hours: float | None = None,
) -> str:
    validate_project_name(project_name)
    if not run_id or any(char not in "0123456789abcdef" for char in run_id.lower()):
        raise ValueError("Identifiant d’exécution invalide.")

    command = [
        str(systemd_inhibit),
        "--what=sleep",
        "--mode=block",
        "--why=Codex autonomous development " + project_name,
        "--",
        str(python_bin),
        "-u",
        str(runner),
        "--project",
        project_name,
        "--run-id",
        run_id,
    ]
    if max_hours is not None:
        command.extend(("--max-hours", str(max_hours)))

    lines = [
        "[Unit]",
        f"Description=Codex autonomous development swarm for {project_name}",
        "After=default.target",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={_escape_unit_path(str(base_dir))}",
        "ExecStart=" + " ".join(_quote_unit_argument(part) for part in command),
        "StandardOutput=journal",
        "StandardError=journal",
        f"Environment={_quote_unit_argument('HOME=' + home)}",
        f"Environment={_quote_unit_argument('PATH=' + path)}",
        "Environment=PYTHONUNBUFFERED=1",
        "UMask=0077",
        "Restart=on-failure",
        "RestartForceExitStatus=SIGTERM SIGINT",
        "RestartSec=30s",
        "TimeoutStartSec=45s",
        "TimeoutStopSec=60s",
        "KillMode=control-group",
    ]
    if codex_home:
        lines.append(f"Environment={_quote_unit_argument('CODEX_HOME=' + codex_home)}")
    if xdg_config_home:
        lines.append(f"Environment={_quote_unit_argument('XDG_CONFIG_HOME=' + xdg_config_home)}")
    lines.extend(("", "[Install]", "WantedBy=default.target", ""))
    return "\n".join(lines)


def install_unit(project_name: str, contents: str) -> Path:
    path = unit_directory()
    path.mkdir(parents=True, exist_ok=True)
    target = path / unit_name(project_name)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=path, text=True)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        temporary.replace(target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return target


def systemctl(*arguments: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("systemctl")
    if not executable:
        raise RuntimeError("systemctl est introuvable; le démon continu exige systemd utilisateur.")
    environment = os.environ.copy()
    runtime_directory = environment.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not environment.get("XDG_RUNTIME_DIR") and Path(runtime_directory).is_dir():
        environment["XDG_RUNTIME_DIR"] = runtime_directory
    bus = Path(runtime_directory) / "bus"
    if not environment.get("DBUS_SESSION_BUS_ADDRESS") and bus.exists():
        environment["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    try:
        return subprocess.run(
            [executable, "--user", *arguments],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"systemctl --user {arguments[0]} a dépassé {timeout:g} s.") from exc


def require_persistent_user_manager() -> None:
    loginctl = shutil.which("loginctl")
    if not loginctl:
        raise RuntimeError("loginctl est introuvable; impossible de garantir le service hors session.")
    try:
        linger = subprocess.run(
            [loginctl, "show-user", str(os.getuid()), "--property=Linger", "--value"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("La vérification de Linger par loginctl a expiré.") from exc
    if linger.returncode or linger.stdout.strip().lower() != "yes":
        try:
            enable = subprocess.run(
                [loginctl, "enable-linger", str(os.getuid())],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            linger = subprocess.run(
                [loginctl, "show-user", str(os.getuid()), "--property=Linger", "--value"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("L’activation ou la vérification de Linger par loginctl a expiré.") from exc
        if linger.returncode or linger.stdout.strip().lower() != "yes":
            detail = enable.stderr.strip() or enable.stdout.strip()
            suffix = f" Détail : {detail}" if detail else ""
            raise RuntimeError(
                "Le mode Linger systemd est désactivé et n’a pas pu être activé. "
                "Active-le avec `loginctl enable-linger $USER` pour garder le service "
                f"actif après déconnexion.{suffix}"
            )

    manager = systemctl("show", "default.target", "--property=LoadState", "--value")
    if manager.returncode or manager.stdout.strip() != "loaded":
        detail = manager.stderr.strip() or manager.stdout.strip() or "gestionnaire indisponible"
        raise RuntimeError(f"Le gestionnaire systemd utilisateur n’est pas disponible : {detail}")


def verify_sleep_inhibitor() -> Path:
    executable = shutil.which("systemd-inhibit")
    if not executable:
        raise RuntimeError("systemd-inhibit est introuvable; le service ne peut pas empêcher la veille.")
    try:
        result = subprocess.run(
            [
                executable,
                "--what=sleep",
                "--mode=block",
                "--why=Codex autonomous development permission check",
                "--",
                "/usr/bin/true",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("La vérification de l’inhibiteur systemd de veille a expiré.") from exc
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or "inhibition refusée"
        raise RuntimeError(f"L’inhibiteur systemd de veille n’est pas autorisé : {detail}")
    return Path(executable)


def sleep_inhibitor_active(project_name: str) -> bool:
    validate_project_name(project_name)
    executable = shutil.which("systemd-inhibit")
    if not executable:
        return False
    try:
        result = subprocess.run(
            [executable, "--list", "--no-pager"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return False
    expected = f"Codex autonomous development {project_name}"
    return result.returncode == 0 and any(expected in line for line in result.stdout.splitlines())


def unit_properties(project_name: str) -> dict[str, str] | None:
    try:
        result = systemctl(
            "show",
            unit_name(project_name),
            "--property=LoadState",
            "--property=UnitFileState",
            "--property=ActiveState",
            "--property=SubState",
            "--property=MainPID",
            "--property=NRestarts",
            "--property=Result",
            "--property=ExecMainCode",
            "--property=ExecMainStatus",
        )
    except RuntimeError:
        return None
    properties = dict(
        line.partition("=")[::2]
        for line in result.stdout.splitlines()
        if "=" in line
    )
    return properties or None
