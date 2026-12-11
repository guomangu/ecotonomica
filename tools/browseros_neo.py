from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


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


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Détecte ou lance BrowserOS Neo sans ouvrir de page de test."
    )
    parser.add_argument("action", choices=("status", "ensure-running"))
    parser.add_argument("--timeout", type=float, default=15.0, help="Délai de détection après lancement.")
    args = parser.parse_args()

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
        return 0
    if args.action == "status":
        print(f"BrowserOS Neo installé ({app.path}), mais aucun processus actif n'a été détecté.")
        return 1

    pid, error = _launch(app, max(0.0, args.timeout))
    if error:
        print(error, file=sys.stderr)
        return 4
    print(f"BrowserOS Neo lancé (PID {pid}); le lanceur n'a transmis aucune URL de test.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
