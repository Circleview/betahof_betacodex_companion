import functools
from datetime import datetime, timezone
from pathlib import Path

from app import jsonstore

BASE_DIR = Path(__file__).resolve().parent.parent
USERS_FILE = BASE_DIR / "data" / "users.json"

QUELLEN_PFLEGER = "quellen_pfleger"
USER_ADMIN = "user_admin"
SYSTEM_ADMIN = "system_admin"
# 2026-09-24: Zugriff auf den Kreativ-Modus per MCP (app/mcp_keys.py) -
# an dieser Rolle hängen die persönlichen MCP-Schlüssel.
MCP_NUTZER = "mcp_nutzer"
# 2026-12-08 (Idee 621f83fa): darf Antworten blind bewerten (/api/answer-review*);
# nur System-Admins vergeben sie (ADMIN_ROLES), die Fragen der Rolle werden nicht geloggt.
ANTWORT_PRUEFER = "antwort_pruefer"
ALL_ROLES = [QUELLEN_PFLEGER, MCP_NUTZER, ANTWORT_PRUEFER, USER_ADMIN, SYSTEM_ADMIN]
# Rollen, die nur System-Admins vergeben oder entziehen dürfen.
ADMIN_ROLES = (ANTWORT_PRUEFER, USER_ADMIN, SYSTEM_ADMIN)


# Ein Login darf einen gleichzeitigen Rollenentzug nicht mit dem alten Stand
# überschreiben (Audit 1769eb37). Nicht schachteln: die Sperre ist nicht reentrant.
_lock = jsonstore.ProcessLock(lambda: USERS_FILE)


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _lock:
            return fn(*args, **kwargs)

    return wrapper


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _load() -> dict:
    data = jsonstore.load(USERS_FILE, {}, tolerant=True)
    # Defensiv: eine veraltete/vergessene users.json (z.B. aus dem alten
    # Dev-Rollen-Stub) soll nie zum Absturz führen - Einträge ohne die
    # erwartete Form (kein gültiger E-Mail-Key, keine "roles"-Liste) werden
    # einfach ignoriert statt einen KeyError zu werfen.
    return {
        email: entry
        for email, entry in data.items()
        if isinstance(entry, dict) and "@" in email and isinstance(entry.get("roles"), list)
    }


def _save(users: dict) -> None:
    jsonstore.save(USERS_FILE, users)


def get_user(email: str) -> dict | None:
    users = _load()
    return users.get(_normalize_email(email))


def list_users() -> list[dict]:
    users = _load()
    return sorted(users.values(), key=lambda u: u["email"])


def get_roles(email: str | None) -> list[str]:
    if not email:
        return []
    user = get_user(email)
    return user["roles"] if user else []


def has_role(email: str | None, role: str) -> bool:
    roles = get_roles(email)
    return SYSTEM_ADMIN in roles or role in roles


@_locked
def invite_user(email: str, role: str, invited_by: str, name: str | None = None) -> dict:
    email = _normalize_email(email)
    users = _load()
    now = datetime.now(timezone.utc).isoformat()
    entry = users.get(email)
    if entry is None:
        entry = {
            "email": email,
            "name": (name or "").strip() or None,
            "roles": [],
            "status": "invited",
            "invited_by": invited_by,
            "invited_at": now,
            "last_login_at": None,
        }
    if role not in entry["roles"]:
        entry["roles"].append(role)
    users[email] = entry
    _save(users)
    return entry


@_locked
def set_roles(email: str, roles: list[str]) -> dict | None:
    """Ersetzt die Rollen eines Kontos komplett (Nutzerwunsch 2026-09-24:
    ein Konto, mehrere einzeln vergeb- und entziehbare Rollen). Reihenfolge
    wie ALL_ROLES, Duplikate/Unbekanntes fallen weg - Berechtigungsprüfung
    liegt beim Aufrufer (app/main.py)."""
    email = _normalize_email(email)
    users = _load()
    entry = users.get(email)
    if entry is None:
        return None
    entry["roles"] = [r for r in ALL_ROLES if r in roles]
    users[email] = entry
    _save(users)
    return entry


@_locked
def delete_user(email: str) -> bool:
    email = _normalize_email(email)
    users = _load()
    if users.pop(email, None) is None:
        return False
    _save(users)
    return True


def count_with_role(role: str) -> int:
    return sum(1 for u in _load().values() if role in u["roles"])


@_locked
def set_name(email: str, name: str) -> dict | None:
    """Backlog #98: nachträgliches Setzen/Ändern des Namens - eigene
    Funktion statt Wiederverwendung von invite_user(), da das Setzen eines
    Namens (durch user_admin) unabhängig von einer (erneuten) Rollen-
    Einladung sein soll."""
    email = _normalize_email(email)
    users = _load()
    entry = users.get(email)
    if entry is None:
        return None
    entry["name"] = name.strip() or None
    users[email] = entry
    _save(users)
    return entry


@_locked
def mark_logged_in(email: str) -> None:
    email = _normalize_email(email)
    users = _load()
    entry = users.get(email)
    if entry is None:
        return
    entry["status"] = "active"
    entry["last_login_at"] = datetime.now(timezone.utc).isoformat()
    users[email] = entry
    _save(users)


def ensure_bootstrap_admin(email: str) -> None:
    email = _normalize_email(email)
    if not email:
        return
    users = _load()
    entry = users.get(email)
    if entry is not None and SYSTEM_ADMIN in entry.get("roles", []):
        return
    invite_user(email, SYSTEM_ADMIN, invited_by="bootstrap")
