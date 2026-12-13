from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.runtime_config import RuntimeConfig, load_runtime_config  # noqa: E402

_MAX_RESPONSE_BYTES = 64 * 1024
_STARTUP_TIMEOUT_SECONDS = 4


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward the configured API bearer token to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _request(
    config: RuntimeConfig,
    suffix: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any] | None]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        config.anythingllm_base_url + suffix,
        data=data,
        headers={
            "Authorization": f"Bearer {config.anythingllm_api_key}",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
        method=method,
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=_STARTUP_TIMEOUT_SECONDS) as response:
            payload = response.read(_MAX_RESPONSE_BYTES + 1)
            status = response.status
    except urllib.error.HTTPError as exc:
        return exc.code, None
    if len(payload) > _MAX_RESPONSE_BYTES:
        return status, None
    try:
        parsed = json.loads(payload.decode("utf-8")) if payload else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None
    return status, parsed if isinstance(parsed, dict) else None


def _workspace_slug(config: RuntimeConfig) -> str:
    return urllib.parse.quote(config.anythingllm_workspace_slug, safe="")


def _workspace_exists(config: RuntimeConfig) -> bool:
    status, payload = _request(
        config,
        f"/api/v1/workspace/{_workspace_slug(config)}",
    )
    return status == 200 and isinstance(payload, dict)


def initialize(config: RuntimeConfig) -> str:
    """Validate the configured instance and create the configured workspace if authorized."""
    if config.anythingllm_config_error:
        return "configuration locale invalide; initialisation ignorée"
    if not config.anythingllm_base_url:
        return "URL de base absente; connecteur facultatif ignoré"
    if not config.anythingllm_api_key:
        return (
            "jeton Developer API absent; crée-le dans les réglages AnythingLLM puis renseigne "
            "ANYTHINGLLM_DEVELOPER_API_KEY dans .env"
        )

    auth_status, auth = _request(config, "/api/v1/auth")
    if auth_status in {301, 302, 303, 307, 308}:
        return "redirection bloquée; vérifie l'URL de base"
    if auth_status in {401, 403}:
        return "authentification refusée; vérifie le jeton Developer API"
    if auth_status != 200 or auth is None:
        return "instance indisponible ou réponse invalide; MCP démarré sans le connecteur"
    if auth.get("authenticated") is not True:
        return "authentification refusée; vérifie le jeton Developer API"

    slug = config.anythingllm_workspace_slug
    allowed_workspaces = auth.get("workspaces")
    if isinstance(allowed_workspaces, list):
        slugs = {
            item.get("slug") for item in allowed_workspaces if isinstance(item, dict)
        }
        if slug not in slugs:
            return (
                f"le jeton n'est pas limité à l'espace '{slug}'; configure un jeton autorisé "
                "pour cet espace"
            )
        return f"espace '{slug}' prêt (jeton limité à cet espace)"

    workspace_status, _ = _request(
        config,
        f"/api/v1/workspace/{_workspace_slug(config)}",
    )
    if workspace_status == 200:
        return f"espace '{slug}' prêt"
    if workspace_status in {301, 302, 303, 307, 308}:
        return "redirection bloquée; vérifie l'URL de base"
    if workspace_status != 404:
        if workspace_status in {401, 403}:
            return "le jeton est valide mais ne peut pas lire cet espace"
        return "instance indisponible ou espace illisible; MCP démarré sans le connecteur"

    scopes = auth.get("scopes")
    can_create_workspace = scopes is None or (
        isinstance(scopes, list) and "workspace" in scopes
    )
    if not can_create_workspace:
        return (
            f"l'espace '{slug}' n'existe pas et le jeton n'a pas la portée workspace; "
            "crée l'espace ou renouvelle le jeton avec cette portée"
        )

    create_status, _ = _request(
        config,
        "/api/v1/workspace/new",
        method="POST",
        body={"name": slug},
    )
    if create_status in {200, 201} and _workspace_exists(config):
        return f"espace '{slug}' créé automatiquement"
    # A second MCP process may have created the workspace concurrently.
    if _workspace_exists(config):
        return f"espace '{slug}' prêt"
    if create_status in {401, 403}:
        return "création refusée; le jeton doit avoir la portée workspace"
    if create_status in {301, 302, 303, 307, 308}:
        return "redirection bloquée; vérifie l'URL de base"
    return "création de l'espace impossible; vérifie les droits et la configuration AnythingLLM"


def main() -> int:
    config = load_runtime_config(BASE_DIR)
    try:
        result = initialize(config)
    except (OSError, TimeoutError, urllib.error.URLError, ValueError):
        result = "instance indisponible; MCP démarré sans le connecteur"
    print(f"AnythingLLM : {result}.", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
