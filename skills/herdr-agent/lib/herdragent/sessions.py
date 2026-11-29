import os

from .herdr import SOCKET_ENV, HerdrError, agent_info, herdr, on_socket, session_list

SERVER_NOT_RUNNING = "server_not_running"

_current = {}


def norm(path):
    return os.path.realpath(os.path.expanduser(path)) if path else ""


def current_socket(env=None):
    env = os.environ if env is None else env
    if env.get(SOCKET_ENV):
        return norm(env[SOCKET_ENV])
    if "default" not in _current:
        try:
            default = next((s for s in session_list() if s.get("default")), {})
        except HerdrError:
            default = {}
        _current["default"] = norm(default.get("socket_path"))
    return _current["default"]


def meta_socket(meta):
    sock = (meta or {}).get("herdr_socket")
    return norm(sock) if isinstance(sock, str) and sock else None


def in_current(meta, current=None):
    """True for agents of the current Herdr session and for old metas without a recorded socket.
    With the current socket unknown, every agent counts as current (0.2.0 behaviour)."""
    sock = meta_socket(meta)
    current = current_socket() if current is None else current
    return sock is None or not current or sock == current


def session_running(sock):
    """False only when that session's server verifiably does not run, None when unsure."""
    try:
        with on_socket(sock):
            herdr("agent", "list", timeout=15)
        return True
    except HerdrError as e:
        return False if e.code == SERVER_NOT_RUNNING else None


def running_sockets(current=None):
    current = current_socket() if current is None else current
    return [norm(s.get("socket_path")) for s in session_list()
            if s.get("running") and s.get("socket_path") and norm(s.get("socket_path")) != current]


def alive_elsewhere(meta, current=None):
    """For an old meta (no recorded socket): True when its agent lives in another running Herdr
    session, False when no running session knows it, None when a query failed."""
    try:
        socks = running_sockets(current)
    except HerdrError:
        return None
    for sock in socks:
        try:
            with on_socket(sock):
                if agent_info(meta["id"]) is not None:
                    return True
        except HerdrError as e:
            if e.code != SERVER_NOT_RUNNING:
                return None
    return False
