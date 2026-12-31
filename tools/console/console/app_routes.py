"""Every app path the console calls, in one stdlib-only table."""

_API = "/api/v1"
_SESSIONS = f"{_API}/agent/sessions"

ROUTES: dict[str, tuple[str, str]] = {
    "auth_setup": ("POST", f"{_API}/auth/setup"),
    "auth_login": ("POST", f"{_API}/auth/login"),
    "auth_me": ("GET", f"{_API}/auth/me"),
    "graph": ("GET", f"{_API}/agent/graph"),
    "version": ("GET", f"{_API}/version/"),
    "projects_list": ("GET", f"{_API}/projects/"),
    "project_create": ("POST", f"{_API}/projects/"),
    "project_delete": ("DELETE", f"{_API}/projects/{{project_id}}"),
    "workflow_get": ("GET", f"{_API}/projects/{{project_id}}/workflow"),
    "session_create": ("POST", f"{_SESSIONS}/"),
    "session_fork": ("POST", f"{_SESSIONS}/{{session_id}}/fork"),
    "session_message": ("POST", f"{_SESSIONS}/{{session_id}}/messages"),
    "admin_sessions": ("GET", f"{_API}/admin/sessions"),
    "admin_session_delete": ("DELETE", f"{_API}/admin/sessions/{{session_id}}"),
    "run_get": ("GET", f"{_API}/runs/{{run_id}}"),
    "run_config": ("GET", f"{_API}/runs/{{run_id}}/config"),
    "run_cancel": ("POST", f"{_API}/runs/{{run_id}}/cancel"),
    "session_view": ("GET", f"{_SESSIONS}/{{session_id}}"),
    "session_stream": ("GET", f"{_SESSIONS}/{{session_id}}/stream"),
    "session_study": ("GET", f"{_SESSIONS}/{{session_id}}/study"),
    "board": ("GET", f"{_API}/projects/{{project_id}}/boards/{{scope_kind}}"),
    "chart": ("GET", f"{_API}/projects/{{project_id}}/charts/by-address"),
    "document": ("GET", f"{_API}/projects/{{project_id}}/documents/{{document_id}}"),
    "networks_upload": ("POST", f"{_API}/projects/{{project_id}}/networks/upload"),
    "networks_list": ("GET", f"{_API}/projects/{{project_id}}/networks"),
}


def route(name: str, **params: str) -> str:
    """Return the path of `name` with `params` filled in; `KeyError` if unknown."""
    return ROUTES[name][1].format(**params)
