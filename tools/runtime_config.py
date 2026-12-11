from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_ALLOWED_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}


@dataclass(frozen=True)
class RuntimeConfig:
    model: str
    reasoning_effort: str
    max_threads: int
    max_depth: int
    duration_hours: float | None
    web_search: bool
    success_pause_seconds: float
    failure_pause_seconds: float
    idle_pause_seconds: float
    benchmark_repositories: tuple[str, ...]


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, raw_value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError(f"Entrée .env invalide à la ligne {line_number}.")
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            if value[0] == '"':
                try:
                    value = json.loads(value)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Valeur citée invalide à la ligne {line_number}.") from exc
            else:
                value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def _float_value(values: dict[str, str], key: str, default: float) -> float:
    try:
        number = float(values.get(key, str(default)).strip())
    except ValueError as exc:
        raise ValueError(f"{key} doit être un nombre.") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{key} doit être un nombre positif fini.")
    return number


def load_runtime_config(root: Path) -> RuntimeConfig:
    """Load a non-executable .env file; real process variables take precedence."""
    values = _read_env_file(root / ".env")
    keys = {
        "CODEX_MODEL",
        "CODEX_REASONING_EFFORT",
        "SWARM_MAX_THREADS",
        "SWARM_MAX_DEPTH",
        "SWARM_DURATION_HOURS",
        "SWARM_WEB_SEARCH",
        "SWARM_SUCCESS_PAUSE_SECONDS",
        "SWARM_FAILURE_PAUSE_SECONDS",
        "SWARM_IDLE_PAUSE_SECONDS",
        "SWARM_BENCHMARK_REPOSITORIES",
    }
    values.update({key: os.environ[key] for key in keys if key in os.environ})

    model = values.get("CODEX_MODEL", "gpt-6-luna").strip()
    if not _MODEL_RE.fullmatch(model):
        raise ValueError("CODEX_MODEL contient des caractères invalides.")
    effort = values.get("CODEX_REASONING_EFFORT", "high").strip().lower()
    if effort not in _ALLOWED_EFFORTS:
        raise ValueError(f"CODEX_REASONING_EFFORT doit être l'une de {sorted(_ALLOWED_EFFORTS)}.")

    try:
        max_threads = int(values.get("SWARM_MAX_THREADS", "4").strip())
        max_depth = int(values.get("SWARM_MAX_DEPTH", "2").strip())
    except ValueError as exc:
        raise ValueError("SWARM_MAX_THREADS et SWARM_MAX_DEPTH doivent être des entiers.") from exc
    if not 1 <= max_threads <= 32:
        raise ValueError("SWARM_MAX_THREADS doit être compris entre 1 et 32.")
    if not 1 <= max_depth <= 8:
        raise ValueError("SWARM_MAX_DEPTH doit être compris entre 1 et 8.")

    raw_duration = values.get("SWARM_DURATION_HOURS", "").strip()
    duration = None
    if raw_duration:
        try:
            duration = float(raw_duration)
        except ValueError as exc:
            raise ValueError("SWARM_DURATION_HOURS doit être vide ou un nombre positif.") from exc
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("SWARM_DURATION_HOURS doit être vide ou un nombre positif fini.")

    raw_search = values.get("SWARM_WEB_SEARCH", "true").strip().lower()
    if raw_search not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("SWARM_WEB_SEARCH doit valoir true ou false.")
    web_search = raw_search in {"true", "1", "yes"}

    repos = tuple(
        repo.strip()
        for repo in values.get("SWARM_BENCHMARK_REPOSITORIES", "").split(",")
        if repo.strip()
    )
    return RuntimeConfig(
        model=model,
        reasoning_effort=effort,
        max_threads=max_threads,
        max_depth=max_depth,
        duration_hours=duration,
        web_search=web_search,
        success_pause_seconds=_float_value(values, "SWARM_SUCCESS_PAUSE_SECONDS", 5),
        failure_pause_seconds=_float_value(values, "SWARM_FAILURE_PAUSE_SECONDS", 30),
        idle_pause_seconds=_float_value(values, "SWARM_IDLE_PAUSE_SECONDS", 3600),
        benchmark_repositories=repos,
    )


def build_codex_command(codex_path: str, config: RuntimeConfig, arguments: list[str]) -> list[str]:
    """Apply the same .env model profile to the root session and its inheriting subagents."""
    command = [
        codex_path,
        "--model",
        config.model,
        "-c",
        f"model_reasoning_effort={json.dumps(config.reasoning_effort)}",
        "-c",
        f"agents.default_subagent_model={json.dumps(config.model)}",
        "-c",
        f"agents.default_subagent_reasoning_effort={json.dumps(config.reasoning_effort)}",
        "-c",
        f"agents.max_concurrent_threads_per_session={config.max_threads}",
        "-c",
        f"agents.max_depth={config.max_depth}",
    ]
    if config.web_search:
        command.append("--search")
    command.extend(arguments)
    return command
