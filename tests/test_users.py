import time
from app import users


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")


def test_unknown_user_has_no_roles(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    assert users.get_roles("does-not-exist@test.local") == []


def test_none_email_has_no_roles(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    assert users.get_roles(None) == []


def test_invite_user_creates_invited_entry(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    entry = users.invite_user("Lena@Test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")

    assert entry["email"] == "lena@test.local"
    assert entry["roles"] == [users.QUELLEN_PFLEGER]
    assert entry["status"] == "invited"
    assert users.get_user("lena@test.local") is not None


def test_invite_user_is_idempotent_and_merges_roles(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    users.invite_user("lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")
    users.invite_user("lena@test.local", users.USER_ADMIN, invited_by="root@test.local")

    entry = users.get_user("lena@test.local")
    assert set(entry["roles"]) == {users.QUELLEN_PFLEGER, users.USER_ADMIN}
    assert len(users.list_users()) == 1


def test_has_role_true_for_matching_role(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")

    assert users.has_role("lena@test.local", users.QUELLEN_PFLEGER) is True


def test_has_role_false_for_non_matching_role(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("uwe@test.local", users.USER_ADMIN, invited_by="root@test.local")

    assert users.has_role("uwe@test.local", users.QUELLEN_PFLEGER) is False


def test_system_admin_has_every_role(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("root@test.local", users.SYSTEM_ADMIN, invited_by="bootstrap")

    assert users.has_role("root@test.local", users.QUELLEN_PFLEGER) is True
    assert users.has_role("root@test.local", users.USER_ADMIN) is True


def test_mark_logged_in_updates_status_and_timestamp(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")

    users.mark_logged_in("lena@test.local")

    entry = users.get_user("lena@test.local")
    assert entry["status"] == "active"
    assert entry["last_login_at"] is not None


def test_ensure_bootstrap_admin_creates_system_admin(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    users.ensure_bootstrap_admin("root@test.local")

    assert users.has_role("root@test.local", users.SYSTEM_ADMIN) is True


def test_ensure_bootstrap_admin_is_idempotent(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    users.ensure_bootstrap_admin("root@test.local")
    users.ensure_bootstrap_admin("root@test.local")

    assert len(users.list_users()) == 1
    assert users.get_user("root@test.local")["roles"] == [users.SYSTEM_ADMIN]


def test_ensure_bootstrap_admin_does_nothing_when_empty(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    users.ensure_bootstrap_admin("")

    assert users.list_users() == []


def test_invite_user_stores_name(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    entry = users.invite_user(
        "lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local", name="Lena Beispiel"
    )

    assert entry["name"] == "Lena Beispiel"
    assert users.get_user("lena@test.local")["name"] == "Lena Beispiel"


def test_invite_user_without_name_defaults_to_none(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    entry = users.invite_user("lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")

    assert entry["name"] is None


def test_set_name_updates_existing_user(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("lena@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")

    entry = users.set_name("lena@test.local", "Lena Beispiel")

    assert entry["name"] == "Lena Beispiel"
    assert users.get_user("lena@test.local")["name"] == "Lena Beispiel"


def test_set_name_returns_none_for_unknown_user(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    assert users.set_name("does-not-exist@test.local", "Jemand") is None


def test_load_ignores_legacy_entries_without_valid_email_or_roles(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    users.USERS_FILE.write_text(
        '{"anon": {"name": "Anonym", "roles": []}, '
        '"lena.pflegerin": {"name": "Lena", "roles": ["quellen_pfleger"]}}'
    )

    # "anon" hat keine gültige E-Mail (kein "@"), "lena.pflegerin" ebenso -
    # beide alten Dev-Stub-Einträge werden beim Laden verworfen statt einen
    # Absturz auszulösen.
    assert users.list_users() == []
    assert users.get_roles("lena.pflegerin") == []


def test_set_roles_replaces_roles_in_canonical_order(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("a@test.local", users.QUELLEN_PFLEGER, invited_by="root")

    entry = users.set_roles("a@test.local", [users.USER_ADMIN, users.MCP_NUTZER, "unbekannt", users.MCP_NUTZER])

    assert entry["roles"] == [users.MCP_NUTZER, users.USER_ADMIN]
    assert users.get_roles("a@test.local") == [users.MCP_NUTZER, users.USER_ADMIN]


def test_set_roles_returns_none_for_unknown_user(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert users.set_roles("nobody@test.local", [users.MCP_NUTZER]) is None


def test_set_roles_sorts_antwort_pruefer_after_mcp_nutzer(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("a@test.local", users.QUELLEN_PFLEGER, invited_by="root")

    entry = users.set_roles("a@test.local", [users.USER_ADMIN, users.ANTWORT_PRUEFER, users.MCP_NUTZER])

    assert entry["roles"] == [users.MCP_NUTZER, users.ANTWORT_PRUEFER, users.USER_ADMIN]


def test_antwort_pruefer_has_no_other_role(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    users.invite_user("p@test.local", users.ANTWORT_PRUEFER, invited_by="root")

    assert users.has_role("p@test.local", users.ANTWORT_PRUEFER) is True
    assert users.has_role("p@test.local", users.QUELLEN_PFLEGER) is False
    assert users.has_role("p@test.local", users.USER_ADMIN) is False


def test_login_waits_for_role_change_and_keeps_revocation(tmp_path, monkeypatch):
    """Audit 1769eb37: ein Login während des Entzugs darf die Rolle nicht zurückschreiben."""
    import threading

    _isolate(tmp_path, monkeypatch)
    users.invite_user("weg@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")
    login_loaded, original_load = threading.Event(), users._load

    def slow_load():
        data = original_load()
        if threading.current_thread().name == "login":
            login_loaded.set()
            time.sleep(0.2)
        return data

    monkeypatch.setattr(users, "_load", slow_load)
    login = threading.Thread(target=users.mark_logged_in, args=("weg@test.local",), name="login")
    login.start()
    assert login_loaded.wait(5)
    users.set_roles("weg@test.local", [])
    login.join(5)
    assert users.get_roles("weg@test.local") == []
