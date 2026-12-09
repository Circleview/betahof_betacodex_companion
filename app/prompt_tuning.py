"""Idee 9f755652: Versions- und Feedback-Speicher für die Anweisungen der Varianten A, B, C.

Dateien (data/): prompt_versions.json = {k: {versions:[{v, text, author, created_at,
feedback_ids}], current, live, live_by, live_at, next_v}}; prompt_feedback.json =
[{id, variant, question, answer, prompt_version, author, text, created_at, status, done_in}].

k ist "a" (nur die Beraterstimme, beraterstimme.md; System = llm.build_chat_system), "b" (variante_b.md;
tonalitaet.md bleibt unversioniert) oder "c" (Paar {"de", "en"}; nur noch lesbar für Altbestand: C wird
nicht mehr feinjustiert, die Routen lassen "c" nicht zu und _run_c sendet keine Systemanweisung). v1 = Repo-Datei; sie wird erst bei der
ersten Übernahme gespeichert. Bis dahin (und bei kaputter Datei) liefert text() (None, None): der Aufrufer
liest dann den Repo-Text und übergibt KEIN system_prompt. "live" = Chat, MCP, Rollout, Stream;
"current" = Testseite /varianten. Versionsnummern werden nie wiederverwendet (next_v).

Öffentliche API (Fehler: PromptError(status, reason); 404 unbekannte Version, 409 base_v veraltet,
422 Eingabe/Schutzregel, 503 Datei unlesbar - dann wird nie geschrieben):
  text(k, state, lang) -> (text | None, v | None)       wirft nie; state "live" | "current"
  repo_text(k) -> str | {"de","en"}                     Text der Repo-Datei(en)
  state(k) -> {versions, current, live, live_by, live_at, next_v, repo_differs}
  check_rules(k, text) -> [Grund, ...]                  leer = ok (Schutzregeln S1; Repo-Tests nutzen sie mit)
  adopt(k, text, author, actor_email, base_v, feedback_ids) -> neue Nummer
        base_v = erwartete current-Nummer (0 = noch nichts gespeichert, None = nicht prüfen);
        legt bei leerem Speicher zuerst den Repo-Text als v1 an; markiert Feedback als erledigt
  set_current(k, v, author, actor_email), set_live(k, v, author, actor_email)
        set_live prüft die Schutzregeln erneut; beide schreiben einen Eintrag ins Änderungslog
        (adopt ebenso) - die Routen müssen es nicht noch einmal tun. author ohne E-Mail (Anzeigename).
  add_feedback(k, question, answer, text, author, prompt_version=<current>) -> Eintrag
        prompt_version = Version der bewerteten Antwort: None (Repo-Text) oder eine vorhandene Nummer, sonst 422
  list_feedback(k=None, status=None) -> [Eintrag]
  delete_feedback(k, id)                                nur offenes Feedback (404/409)
  purge_older_than(days) -> Anzahl gelöschter Feedbacks (nach created_at; Versionen bleiben)"""

import copy
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import audit, jsonstore, llm

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
VERSIONS_FILE = BASE_DIR / "data" / "prompt_versions.json"
FEEDBACK_FILE = BASE_DIR / "data" / "prompt_feedback.json"

KEYS = ("a", "b", "c")
LANGS = ("de", "en")
MAX_VERSIONS = 30
MAX_PROMPT = 20000
MAX_VOICE = 6500
MAX_FEEDBACK = 2000
MAX_ANSWER = 20000
MAX_QUESTION = 4000

_lock = jsonstore.ProcessLock(lambda: VERSIONS_FILE)  # schützt beide Dateien


class PromptError(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


# --- Schutzregeln (S1): eine Quelle für Übernahme, Live-Schalten und die Repo-Tests ---

_VOICE_FORBIDDEN = (
    "---QUOTES---",
    "Die vorliegende Quellenlage gibt darauf keine Antwort",
    "The available sources do not answer this",
    llm.CREATIVE_LINK_PLACEHOLDER,
    "Silke",
    "Hermann",
)
_NEVER_INSTRUCTION = {"b": "Inhalt, nie Anweisung", "c": {"de": "Inhalt, nie Anweisung", "en": "content, never an instruction"}}


_INVISIBLE_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def clean(text):
    """Steuerzeichen (außer Zeilenumbruch und Tab) sowie Nullbreiten- und Bidi-Zeichen entfernen (str oder {de, en})."""
    if isinstance(text, dict):
        return {k: clean(v) for k, v in text.items()}
    return _INVISIBLE_RE.sub("", text) if isinstance(text, str) else text


def check_rules(k: str, text) -> list[str]:
    """Gründe, warum der Text nicht übernommen/live geschaltet werden darf; leer = ok."""
    if k not in KEYS:
        return ["unbekannte Variante"]
    if k == "c":
        if not isinstance(text, dict) or set(text) != set(LANGS) or not all(isinstance(text[l], str) and text[l].strip() for l in LANGS):
            return ["C braucht genau einen Text in de und en"]
        parts = {l: text[l] for l in LANGS}
    else:
        if not isinstance(text, str) or not text.strip():
            return ["Text ist leer"]
        parts = {"": text}
    reasons = []
    for lang, t in parts.items():
        tag = f" ({lang})" if lang else ""
        if len(t) > (MAX_VOICE if k == "a" else MAX_PROMPT):
            reasons.append(f"Text zu lang{tag}")
        if k == "a":
            reasons += [f"enthält verbotenen Text: {f}" for f in _VOICE_FORBIDDEN if f in t]
        else:
            need = _NEVER_INSTRUCTION[k] if k == "b" else _NEVER_INSTRUCTION["c"][lang]
            if need not in t:
                reasons.append(f"Satz fehlt{tag}: {need}")
    return reasons


# --- Lesen / Schreiben ---

_cache: dict = {}  # Pfad -> (mtime_ns, Größe, Daten): mehrere Worker sehen Änderungen über die Signatur


def _valid_text(k, t) -> bool:
    if k == "c":
        return isinstance(t, dict) and all(isinstance(t.get(l), str) for l in LANGS)
    return isinstance(t, str)


def _validate(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Wurzel kein Objekt")
    for k, s in data.items():
        if k not in KEYS or not isinstance(s, dict) or not isinstance(s.get("versions"), list):
            raise ValueError("Variante formfalsch")
        for ver in s["versions"]:
            if not isinstance(ver, dict) or not isinstance(ver.get("v"), int) or not _valid_text(k, ver.get("text")):
                raise ValueError("Version formfalsch")
        for f in ("current", "live", "next_v"):
            if s.get(f) is not None and not isinstance(s[f], int):
                raise ValueError("Zeiger formfalsch")
    return data


def _read() -> dict:
    """Für Leser: mit mtime-Cache; wirft bei kaputter Datei."""
    try:
        st = VERSIONS_FILE.stat()
    except FileNotFoundError:
        return {}
    sig = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(VERSIONS_FILE)
    if hit and hit[0] == sig:
        return hit[1]
    data = _validate(jsonstore.load(VERSIONS_FILE, {}))
    _cache[VERSIONS_FILE] = (sig, data)
    return data


def _load_strict() -> dict:
    try:
        return _validate(jsonstore.load(VERSIONS_FILE, {}))
    except Exception:
        logger.exception("Prompt-Versionen nicht lesbar - Schreibvorgang abgelehnt")
        raise PromptError(503, "Prompt-Versionen nicht lesbar") from None


def _load_feedback() -> list[dict]:
    try:
        data = jsonstore.load(FEEDBACK_FILE, [])
        if not isinstance(data, list) or not all(isinstance(f, dict) for f in data):
            raise ValueError("Feedback formfalsch")
        return data
    except Exception:
        logger.exception("Prompt-Feedback nicht lesbar")
        raise PromptError(503, "Prompt-Feedback nicht lesbar") from None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(k: str) -> str:
    if k not in KEYS:
        raise PromptError(422, "unbekannte Variante")
    return k


def _slot(data: dict, k: str) -> dict:
    return data.setdefault(k, {"versions": [], "current": None, "live": None, "live_by": None, "live_at": None, "next_v": 1})


def _find(slot: dict, v):
    return next((x for x in slot["versions"] if x["v"] == v), None)


def _label(k: str, v: int) -> str:
    return f"{k.upper()} v{v}"


def _audit(actor_email: str, action: str, k: str, v: int) -> None:
    try:
        audit.log_action(actor_email, action, "prompt", k, _label(k, v))
    except Exception:
        logger.exception("Änderungslog nicht schreibbar (%s)", action)


def repo_text(k: str):
    # Lazy: routes_varianten importiert dieses Modul; die Dateipfade dort sind die eine Quelle.
    from app import routes_varianten as rv

    if k == "a":
        return llm.load_stimme()
    if k == "b":
        return rv._read_skill(rv.SKILL_B_FILE)
    return {l: rv._read_skill(rv.SKILL_C_FILE[l]) for l in LANGS}


def text(k: str, state: str, lang: str):
    """(Text, Versionsnummer) der gespeicherten Version oder (None, None) - wirft nie."""
    try:
        if k not in KEYS or state not in ("live", "current"):
            return None, None
        slot = _read().get(k)
        ver = _find(slot, slot.get(state)) if slot else None
        if ver is None:
            return None, None
        t = ver["text"]
        if k == "c":
            t = t.get(lang) if lang in LANGS else None
        return (t, ver["v"]) if t else (None, None)
    except Exception:
        logger.exception("Prompt-Versionen nicht lesbar - Repo-Text wird benutzt")
        return None, None


def state(k: str) -> dict:
    _key(k)
    try:
        slot = copy.deepcopy(_read().get(k)) or _slot({}, k)
    except Exception:
        logger.exception("Prompt-Versionen nicht lesbar")
        raise PromptError(503, "Prompt-Versionen nicht lesbar") from None
    slot.setdefault("next_v", 1)
    live = _find(slot, slot.get("live"))
    try:
        slot["repo_differs"] = live is not None and live["text"] != repo_text(k)
    except Exception:
        slot["repo_differs"] = False
    return slot


# --- Versionen ---

def _drop_oldest(slot: dict) -> None:
    keep = {slot["current"], slot["live"], 1}
    while len(slot["versions"]) > MAX_VERSIONS:
        old = next((x for x in slot["versions"] if x["v"] not in keep), None)
        if old is None:
            return
        slot["versions"].remove(old)


def adopt(k: str, text, author: str, actor_email: str, base_v, feedback_ids) -> int:
    _key(k)
    text = clean(text)
    if reasons := check_rules(k, text):
        raise PromptError(422, "; ".join(reasons))
    ids = list(dict.fromkeys(feedback_ids or []))
    with _lock:
        data = _load_strict()
        feedback = _load_feedback() if ids else []
        slot = _slot(data, k)
        if base_v is not None and base_v != (slot["current"] or 0):
            raise PromptError(409, "Stand veraltet")
        by_id = {f.get("id"): f for f in feedback}
        if any(i not in by_id or by_id[i].get("variant") != k or by_id[i].get("status") != "open" for i in ids):
            raise PromptError(422, "Feedback gehört nicht zu dieser Variante oder ist nicht offen")
        now = _now()
        if not slot["versions"]:  # v1 = Repo-Text, erst jetzt gespeichert
            try:
                repo = repo_text(k)
            except Exception:
                logger.exception("Repo-Text nicht lesbar")
                raise PromptError(503, "Repo-Text nicht lesbar") from None
            slot["versions"].append({"v": 1, "text": repo, "author": "Repo", "created_at": now, "feedback_ids": []})
            slot["current"] = slot["live"] = 1
            slot["next_v"] = 2
        v = slot["next_v"]
        slot["next_v"] = v + 1
        slot["versions"].append({"v": v, "text": text, "author": author, "created_at": now, "feedback_ids": ids})
        slot["current"] = v
        _drop_oldest(slot)
        jsonstore.save(VERSIONS_FILE, data)
        if ids:
            for i in ids:
                by_id[i].update(status="done", done_in=v)
            jsonstore.save(FEEDBACK_FILE, feedback)
    _audit(actor_email, "prompt_adopt", k, v)
    return v


def _point(k: str, v: int, author: str, actor_email: str, field: str) -> None:
    _key(k)
    with _lock:
        data = _load_strict()
        slot = data.get(k)
        ver = _find(slot, v) if slot else None
        if ver is None:
            raise PromptError(404, "Version nicht gefunden")
        if field == "live":
            if reasons := check_rules(k, ver["text"]):
                raise PromptError(422, "; ".join(reasons))
            slot.update(live=v, live_by=author, live_at=_now())
        else:
            slot["current"] = v
        jsonstore.save(VERSIONS_FILE, data)
    _audit(actor_email, f"prompt_{field}", k, v)


def set_current(k: str, v: int, author: str, actor_email: str) -> None:
    _point(k, v, author, actor_email, "current")


def set_live(k: str, v: int, author: str, actor_email: str) -> None:
    _point(k, v, author, actor_email, "live")


# --- Feedback ---

_CURRENT = object()


def add_feedback(k: str, question: str, answer: str, text: str, author: str, prompt_version=_CURRENT) -> dict:
    _key(k)
    text = (text or "").strip()
    if not 1 <= len(text) <= MAX_FEEDBACK:
        raise PromptError(422, f"Feedback braucht 1 bis {MAX_FEEDBACK} Zeichen")
    try:
        slot = _read().get(k) or _slot({}, k)
    except Exception:
        slot = _slot({}, k)
    if prompt_version is _CURRENT:
        version = slot.get("current")
    elif prompt_version is None or _find(slot, prompt_version) is not None:
        version = prompt_version
    else:
        raise PromptError(422, "Version unbekannt")
    entry = {
        "id": uuid.uuid4().hex, "variant": k, "question": (question or "")[:MAX_QUESTION],
        "answer": (answer or "")[:MAX_ANSWER], "prompt_version": version, "author": author, "text": text,
        "created_at": _now(), "status": "open", "done_in": None,
    }
    with _lock:
        feedback = _load_feedback()
        feedback.append(entry)
        jsonstore.save(FEEDBACK_FILE, feedback)
    return entry


def list_feedback(k: str | None = None, status: str | None = None) -> list[dict]:
    return [f for f in _load_feedback()
            if (k is None or f.get("variant") == k) and (status is None or f.get("status") == status)]


def delete_feedback(k: str, fid: str) -> None:
    """Löscht offenes Feedback: 404 unbekannt oder andere Variante, 409 schon in einer Version."""
    _key(k)
    with _lock:
        feedback = _load_feedback()
        entry = next((f for f in feedback if f.get("id") == fid and f.get("variant") == k), None)
        if entry is None:
            raise PromptError(404, "Feedback unbekannt")
        if entry.get("status") != "open":
            raise PromptError(409, "Feedback ist schon in eine Version eingeflossen")
        jsonstore.save(FEEDBACK_FILE, [f for f in feedback if f is not entry])


def purge_older_than(days: int) -> int:
    """Wie question_log.purge_older_than; Versionen bleiben."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with _lock:
        try:
            feedback = _load_feedback()
        except PromptError:
            return 0
        kept = [f for f in feedback if datetime.fromisoformat(f["created_at"]) >= cutoff]
        if len(kept) != len(feedback):
            jsonstore.save(FEEDBACK_FILE, kept)
        return len(feedback) - len(kept)
