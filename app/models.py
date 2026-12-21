from typing import Annotated, Literal, Optional

from app import source_tracking
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, field_validator


class SourceIn(BaseModel):
    title: str
    authors: list[str] = []
    date: Optional[str] = None
    url: Optional[str] = None
    listen_url: Optional[str] = None
    text: str
    pdf_upload_id: Optional[str] = None
    audio_upload_id: Optional[str] = None
    restricted: bool = False
    summary: Optional[str] = None
    key_terms: Optional[list[str]] = None
    relevance_score: Optional[int] = None
    # Idee ff895248: Token aus /api/extract-url (Web-Bilder der Vorschau).
    image_token: Optional[str] = None
    # Idee 134c868a: nur beim Bearbeiten (PUT) ausgewertet; None = unverändert.
    text_lang: Optional[str] = None
    title_en: Optional[str] = None


class SourceOut(BaseModel):
    id: str
    title: str
    authors: list[str] = []
    date: Optional[str] = None
    url: Optional[str] = None
    listen_url: Optional[str] = None
    imported_at: str
    chunk_count: int
    text: str
    restricted: bool = False
    summary: str = ""
    summary_ai_generated: bool = True
    key_terms: list[str] = []
    key_terms_ai_generated: bool = True
    has_pdf: bool = False
    has_audio: bool = False
    # Nutzerwunsch 2026-11-19: Anzahl Bilder der Quelle (auch ausgeblendete),
    # nur für Quellen-Pfleger:innen, sonst 0.
    image_count: int = 0
    relevance_score: Optional[int] = None
    processing_status: Optional[str] = None
    processing_step: Optional[str] = None
    processing_error: Optional[str] = None
    # Backlog (2026-08-02): Ergebnis der wöchentlichen Hintergrund-
    # Link-Prüfung (app/main.py: _run_url_health_check_once), direkt im
    # sources.json-Eintrag persistiert statt live pro Seitenaufruf
    # berechnet. None = noch nie geprüft (z.B. ganz neue Quelle vor dem
    # ersten Lauf) - bewusst NICHT wie "kaputt" behandeln.
    url_reachable: Optional[bool] = None
    url_reason_code: Optional[str] = None
    url_status_code: Optional[int] = None
    url_checked_at: Optional[str] = None
    # Idee 134c868a: Textsprache (ISO-Code) + englischer Titel; *_ai_generated
    # wie bei summary (False = von Hand gepflegt, KI überschreibt nicht mehr).
    text_lang: Optional[str] = None
    title_en: Optional[str] = None
    text_lang_ai_generated: bool = True
    title_en_ai_generated: bool = True


class BrokenLinksCountOut(BaseModel):
    count: int


class ImportJobOut(BaseModel):
    id: str
    title: str
    processing_status: str
    processing_step: Optional[str] = None
    processing_error: Optional[str] = None


# Feldgrenze muss zu ASK_HISTORY_MAX_FIELD_CHARS in static/question.js passen.
class HistoryTurnIn(BaseModel):
    question: str = Field(max_length=8000)
    answer: str = Field(max_length=8000)


class DevVergleichIn(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    variants: list[Literal["basis", "stimme", "sonnet"]] = Field(["basis", "stimme"], min_length=1, max_length=3)
    # Verlauf je Spalte; die Suche läuft mit dem Verlauf der Spalte "basis".
    histories: dict[Literal["basis", "stimme", "sonnet"], list[HistoryTurnIn]] = {}

    @field_validator("variants")
    @classmethod
    def _no_duplicates(cls, v):
        if len(set(v)) != len(v):
            raise ValueError("doppelte Variante")
        return v

    @field_validator("histories")
    @classmethod
    def _history_limit(cls, v):
        if any(len(turns) > 50 for turns in v.values()):
            raise ValueError("Verlauf zu lang (max. 50)")
        return v


class QuestionIn(BaseModel):
    # Idee 2070893d: Eingabegrenzen (Kosten/Missbrauch) - Frage wie die
    # Verlaufsfelder max. 8000 Zeichen, top_k höchstens 10 Treffer.
    question: str = Field(max_length=8000)
    top_k: int = Field(5, ge=1, le=10)
    turnstile_token: str = ""
    # Backlog #97: vom Frontend gesetzt (conversationHistory.length === 0
    # zum Zeitpunkt des Absendens) - der Server kennt sonst keine
    # Konversation, jede Anfrage steht für sich (siehe app/main.py ask()).
    is_first_message: bool = False
    # Backlog (2026-08-03): vorherige Turns der laufenden Konversation, damit
    # das Modell nicht bei jeder Folgefrage bei null anfängt (siehe
    # app/main.py ask() - wird dort defensiv blockweise gekappt (Turn- und
    # Byte-Grenze, siehe _trim_history). Idee 2070893d: max_length = ASK_HISTORY_MAX_TURNS,
    # 51 Turns ergeben 422).
    history: list[HistoryTurnIn] = Field(default_factory=list, max_length=50)
    # Idee 56580b6e: zufällige Kennung der Konversation (crypto.randomUUID()
    # im Browser), fasst die Einträge im Fragen-Log zu einem Chat zusammen.
    # Der Server prüft das Format in app/main.py (_valid_conversation_id).
    conversation_id: str | None = Field(None, max_length=64)
    # Idee f0284ebb: Eingabeart, vom Client gesetzt (fälschbar - nie für Limits/Rechte nutzen).
    input_mode: Literal["voice", "text"] | None = None


class CreativeRequestIn(BaseModel):
    """Anfrage an den Kreativ-Modus (/api/creative) - anders als QuestionIn
    kein Konversationsverlauf: der Zustand IST das Dokument selbst, jede
    Anweisung ersetzt es komplett (siehe app/main.py: creative())."""

    document: str = ""
    instruction: str
    turnstile_token: str = ""
    # Nutzerwunsch (2026-08-30): abschnittsweises Überarbeiten auf
    # Überschriftenebene (siehe app/llm.py:CREATIVE_SECTION_SYSTEM_PROMPTS) -
    # der Client extrahiert den exakten Rohtext des gewählten Abschnitts
    # (static/creative.js:parseCreativeSections) und schickt ihn zusätzlich
    # zum vollständigen Dokument mit. Ist section gesetzt, überarbeitet das
    # Modell NUR diesen Ausschnitt statt das gesamte Dokument neu zu
    # schreiben - document bleibt dabei als Kontext erhalten.
    section: str | None = None
    # 2026-09-24: Websuche abschaltbar (Kostenvergleich, MCP-Werkzeuge).
    web_search: bool = True


def _no_bool(value):
    # true == 1 würde sonst als Rang/Slot 1 durchgehen.
    if isinstance(value, bool):
        raise ValueError("bool not allowed")
    return value


_Small = Annotated[Literal[1, 2, 3], BeforeValidator(_no_bool)]


class AnswerReviewIn(BaseModel):
    # Idee 6c29251b: ranks Slot -> Rang, bad = Mülleimer-Slots (Mengenlogik
    # und Rangprüfung in question_log.save_review).
    model_config = ConfigDict(extra="forbid")
    ranks: dict[Literal["1", "2", "3"], _Small] = {}
    bad: list[_Small] = Field(default=[], max_length=2)


class AnswerReviewFeedbackIn(BaseModel):
    # Idee f92ffd8c: freiwilliges Feedback zu einer Variante (Slot), leer = löschen.
    model_config = ConfigDict(extra="forbid")
    slot: _Small
    text: str = Field(max_length=2000)


class QuestionLogEntryOut(BaseModel):
    # Nutzerwunsch (2026-09-01): das Fragen-Log kennt jetzt drei
    # Ereignistypen ("first_question"/"no_answer"/"feedback", siehe
    # app/question_log.py) statt nur der ersten Frage jeder Konversation -
    # answer/feedback sind deshalb optional (nur bei den beiden neuen Typen
    # gefüllt). Alte, bereits gespeicherte Einträge ohne event_type werden
    # beim Lesen (question_log.list_entries) auf "first_question"
    # normalisiert.
    # Fix (2026-09-14, gemeldeter Bug): eine Frage, auf die MEHRERE Kriterien
    # gleichzeitig zutreffen (z.B. "erste Frage" UND "keine Antwort
    # gefunden"), bekam bisher zwei separate Log-Einträge mit identischem
    # Text - erscheint jetzt als EIN Eintrag mit mehreren event_types (Liste
    # statt Einzelwert), siehe question_log.add_event_type.
    id: str
    event_types: list[str]
    text: str
    answer: str | None = None
    feedback: str | None = None
    # "creative" bei Feedback aus dem Kreativ-Modus (text = Anweisung,
    # answer = erzeugter Text); fehlt bei allen Konversations-Einträgen.
    mode: str | None = None
    # True bei einer Abschnitts-Überarbeitung im Kreativ-Modus (2026-09-24).
    section: bool | None = None
    # Idee 7a0fe1f7: Version der Instanz beim Anlegen; fehlt bei Altbestand.
    version: str | None = None
    # Die Antwort wird auf der Fragen-Log-Seite erst beim Aufklappen einzeln
    # nachgeladen (GET /api/question-log?include_answers=false liefert sie
    # nicht mit) - has_answer zeigt trotzdem an, ob es eine gibt.
    has_answer: bool = False
    # Idee 56580b6e: Chat-Kennung; fehlt bei Altbestand, Kreativ, MCP.
    conversation_id: str | None = None
    # Idee 918e687b: Bewertung 1-5 und Antwortvariante; fehlen bei Altbestand.
    rating: int | None = None
    conversation_rating: int | None = None  # Idee 31a81645: am ersten Eintrag der Konversation
    variant: str | None = None
    # Idee f0284ebb: "voice"/"text"; fehlt bei Altbestand, Kreativ, MCP.
    input_mode: str | None = None
    # Idee bcf23cb8: Antwortvarianten a/b/c und je Variante Status, Modell,
    # Kosten (variant_meta); fehlen bei Altbestand und ausgeschaltetem Schalter.
    variants: dict[str, str] | None = None
    variant_meta: dict[str, dict] | None = None
    # Idee 9f755652: Version der Anweisung je Variante (None = Repo-Text); fehlt bei Altbestand.
    prompts: dict[str, int | None] | None = None
    # Idee be8e40ba: vollständige Expertenbewertungen der Konversation (0 bis 2), nur am ersten Eintrag und nur bei
    # eingeschalteter Antwortbewertung; None = keine Marke. Nie Namen, E-Mails oder Feedback in der Liste.
    expert_done: int | None = None
    timestamp: str


class QuestionLogDetailOut(QuestionLogEntryOut):
    # Idee bb299e7a: nur am Detail; Quellen je Variante, aufbereitet (routes_varianten.log_detail_view).
    variant_sources: dict[str, list[dict]] | None = None
    # Idee be8e40ba: [{name, email, variants: {a|b|c: {rank (None = Mülleimer), feedback}}}]; None bei ausgeschaltetem Schalter.
    expert_ratings: list[dict] | None = None


class AnswerRatingIn(BaseModel):
    log_id: str = Field(pattern="^[0-9a-f]{32}$")
    rating: StrictInt = Field(ge=1, le=5)  # StrictInt: true/"3" -> 422
    scope: Literal["answer", "conversation"] = "answer"  # Idee 31a81645


class FeedbackIn(BaseModel):
    message: str
    email: str = ""
    turnstile_token: str = ""


class AnswerFeedbackIn(BaseModel):
    # Nutzerwunsch (2026-09-01): Daumen-hoch/-runter je Antwort im
    # Konversationsmodus (siehe static/question.js: attachFeedbackButtons) -
    # bewusst ohne turnstile_token (analog zu SpeechIn/app/main.py:
    # synthesize_speech: nur nach einer bereits erfolgreich beantworteten,
    # selbst schon captcha-/ratenbegrenzten /api/ask-Anfrage erreichbar).
    question: str
    answer: str
    feedback: str
    # Nutzerwunsch: dieselben Daumen gibt es auch im Kreativ-Modus - dort ist
    # "question" die Anweisung und "answer" der erzeugte Text.
    mode: str = "conversation"
    conversation_id: str | None = Field(None, max_length=64)


class ImageRef(BaseModel):
    """Ein Bild zu einem Chunk (Idee ff895248): https-URL der Web-Quelle oder
    /api/sources/<id>/images/<32hex>.webp (verkleinerte PDF-Grafik)."""

    src: str
    alt: str = Field("", max_length=300)
    page: Optional[int] = None
    # Bild stammt nicht aus diesem Chunk, sondern aus der Quelle (nur fürs Modell,
    # daher nie in der Antwort an den Client).
    from_source: bool = Field(False, exclude=True)


class SourceImageOut(BaseModel):
    """Bild einer Quelle in der Pflege-Ansicht (Nutzerwunsch 2026-11-19).
    relevant: None = noch nicht geprüft (wird gezeigt)."""

    key: str
    src: str
    alt: str = ""
    page: Optional[int] = None
    relevant: Optional[bool] = None
    manual: bool = False


class SourceImageVisibilityIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=2048)
    relevant: bool


class ChunkRef(BaseModel):
    chunk_id: str
    source_id: str
    title: str
    authors: list[str] = []
    date: Optional[str] = None
    url: Optional[str] = None
    listen_url: Optional[str] = None
    position: int
    text: str
    summary: Optional[str] = None
    summary_ai_generated: bool = True
    highlighted_texts: list[str] = []
    # Backlog: LLM/Internet-Fallback bei dünner Quellenlage - kennzeichnet
    # Chunks aus der separaten Web-Fallback-Collection (statt aus den
    # kuratierten Quellen) für die dezente Kennzeichnung im Frontend
    # (question.js: buildSourceInfo).
    is_web_fallback: bool = False
    # Nutzerwunsch: Quellen-Pfleger:innen/System-Admins sollen eine
    # erkennbar unpassende Web-Fallback-Quelle direkt aus der
    # Konversationsansicht heraus ausschließen können (siehe question.js:
    # appendExcludeWebPageButton) - dafür wird hier die zugehörige
    # web_allowlist-Eintrags-ID mitgegeben (nur bei Web-Fallback-Chunks
    # gesetzt, sonst None).
    allowlist_entry_id: Optional[str] = None
    # Nutzerwunsch (2026-09-23): eine Quelle mit erkanntem defektem Link
    # (siehe url_reachable in SourceOut/Quellenverwaltung) soll auch im
    # Konversationsmodus nicht mehr verlinkt werden - dafür muss das
    # Frontend hier wissen, ob der Link der zugrundeliegenden Quelle
    # (aktuell) als erreichbar gilt. None (nie geprüft) und True (erreichbar)
    # verhalten sich fürs Frontend gleich - nur False blendet den Link aus.
    url_reachable: Optional[bool] = None
    # Idee ff895248: Bildleiste - kommt aus den Chunk-Metadaten, nie vom Client.
    images: list[ImageRef] = []
    # Idee 134c868a: aus dem Quellen-Eintrag, nie vom Client (siehe
    # create_conversation_handoff). Web-Fallback-Chunks: Standardwerte.
    restricted: bool = False
    text_lang: Optional[str] = None
    title_en: Optional[str] = None
    text_lang_ai_generated: bool = True
    title_en_ai_generated: bool = True


class ConversationTurnIn(BaseModel):
    """Ein vollständiger Turn für das Konversations-Handoff (/api/conversation-
    handoff, siehe app/conversation_handoff.py) - anders als HistoryTurnIn
    (nur question/answer, wird an /api/ask geschickt) inkl. sources, damit
    die Zielseite dieselbe Zitat-Darstellung wiederherstellen kann wie beim
    Original-Turn (siehe question.js: restoreConversationHistory)."""

    question: str
    answer: str
    sources: list[ChunkRef] = []
    # Idee 918e687b: Bewertung 1-5 (nur bei ANSWER_VARIANTS_ENABLED); sonst None.
    log_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")
    rating: Literal[1, 2, 3, 4, 5] | None = None
    conversation_rating: Literal[1, 2, 3, 4, 5] | None = None  # Idee 31a81645


class ConversationHandoffIn(BaseModel):
    history: list[ConversationTurnIn]
    conversation_id: str | None = Field(None, max_length=64)


class RequestLinkIn(BaseModel):
    email: str


class EarlyAccessIn(BaseModel):
    password: str


class InviteIn(BaseModel):
    email: str
    # 2026-09-26: mehrere Rollen beim Einladen - "role" bleibt für ältere
    # Aufrufer gültig, "roles" hat Vorrang.
    role: Optional[str] = None
    roles: list[str] = []
    name: Optional[str] = None


class UpdateUserNameIn(BaseModel):
    name: str


class UpdateUserRolesIn(BaseModel):
    roles: list[str]


class McpKeyCreateIn(BaseModel):
    label: str = ""


class McpKeyOut(BaseModel):
    id: str
    email: str
    label: str
    key_hint: str
    created_at: str
    revoked_at: Optional[str] = None
    last_used_at: Optional[str] = None
    daily_call_limit: int
    monthly_eur_limit: float
    calls_today: int = 0
    month_eur: float = 0.0
    month_usd: float = 0.0


class McpKeyCreatedOut(BaseModel):
    key: McpKeyOut
    # Klartext-Schlüssel - wird NUR in dieser Antwort einmalig geliefert.
    secret: str


class McpKeyLimitsIn(BaseModel):
    daily_call_limit: int
    monthly_eur_limit: float


class WhoAmIOut(BaseModel):
    email: Optional[str] = None
    roles: list[str] = []
    name: Optional[str] = None


class AdminUserOut(BaseModel):
    email: str
    name: Optional[str] = None
    roles: list[str]
    status: str
    invited_at: Optional[str] = None
    last_login_at: Optional[str] = None


class AuditLogEntryOut(BaseModel):
    id: str
    timestamp: str
    actor_email: str
    actor_name: Optional[str] = None
    action: str
    target_label: str
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    changes: Optional[dict] = None
    revertible: bool = False
    reverted_at: Optional[str] = None


class MessageOut(BaseModel):
    detail: str


class ChunkTranslationIn(BaseModel):
    # Idee daea2459: Chunk-ID plus der angezeigte Ausschnitt. Der Text wird nur verglichen, nie übersetzt:
    # weicht er vom gespeicherten Chunk ab, gibt es 409 (kein offener Übersetzungs-Proxy, kein Auslesen des Volltexts).
    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=20000)
    # Gezeigte Stelle und Zitat darin, beide wörtlich aus text (sonst 409). Ohne excerpt: ganzer Chunk (ältere offene Tabs).
    excerpt: Optional[str] = Field(None, max_length=20000)
    quote: Optional[str] = Field(None, max_length=20000)


class SpeechIn(BaseModel):
    text: str = Field(max_length=1000)
    rate: float = 1.0


class SocialLink(BaseModel):
    platform: str
    url: str


class AuthorOut(BaseModel):
    name: str
    source_count: int
    source_ids: list[str]
    bio: str = ""
    bio_ai_generated: bool = False
    photo_url: str = ""
    photo_small: str = ""
    photo_large: str = ""
    website: str = ""
    social_links: list[SocialLink] = []


class AuthorProfileIn(BaseModel):
    bio: Optional[str] = None
    photo_url: Optional[str] = None
    website: Optional[str] = None
    social_links: Optional[list[SocialLink]] = None


class BioOut(BaseModel):
    bio: str


class AuthorBioPreviewIn(BaseModel):
    name: str
    text: str


class RenameAuthorIn(BaseModel):
    new_name: str


class TermOut(BaseModel):
    term: str
    source_count: int
    source_ids: list[str]
    langs: list[str] = []


class TermMergeSuggestionsIn(BaseModel):
    lang: str


class TermMergeIn(BaseModel):
    lang: str
    canonical: str
    variants: list[str]


class TermMergeOut(BaseModel):
    affected_sources: int


class TermsDeleteIn(BaseModel):
    lang: str
    terms: list[str]


class UrlIn(BaseModel):
    url: str


class ExtractedSource(BaseModel):
    title: str
    authors: list[str] = []
    date: str
    text: str
    extracted: bool
    is_audio: bool = False
    is_pdf: bool = False
    image_token: Optional[str] = None


class ExtractedUpload(ExtractedSource):
    upload_id: Optional[str] = None


class UrlCheckOut(BaseModel):
    has_url: bool
    reachable: Optional[bool] = None
    status_code: Optional[int] = None
    reason_code: Optional[str] = None


class LanguageDetectionOut(BaseModel):
    text_lang: Optional[str] = None
    title_en: Optional[str] = None


class SummaryOut(BaseModel):
    summary: str
    key_terms: list[str]


class KeyTermsPreviewIn(BaseModel):
    text: str


class KeyTermsOut(BaseModel):
    key_terms: list[str]


class VersionOut(BaseModel):
    version: str
    embed_enabled: bool = False


class TurnstileConfigOut(BaseModel):
    site_key: str


class WebAllowlistEntryIn(BaseModel):
    url_prefix: str
    label: str
    reason: str
    max_pages: int = 50


class WebAllowlistEntryOut(BaseModel):
    id: str
    url_prefix: str
    label: str
    reason: str
    added_by: str
    added_at: str
    reviewed_at: Optional[str] = None
    max_pages: int
    page_count: int = 0
    needs_review: bool = False
    indexing_status: Optional[str] = None
    selection_mode: str = "negativ"


class WebIndexPageOut(BaseModel):
    id: str
    allowlist_entry_id: str
    url: str
    title: str
    date: Optional[str] = None
    indexed_at: str
    chunk_count: int
    excluded: bool = False


class WebCandidateOut(BaseModel):
    id: str
    allowlist_entry_id: str
    url: str
    title: str
    snippet: str
    relevance_score: float
    status: str


class SourceSuggestionOut(BaseModel):
    id: str
    url: str
    title: str
    reason: str
    discovered_via: str
    author_hint: Optional[str] = None
    status: str
    discovered_at: str


class GraphNode(BaseModel):
    id: str
    type: str
    label: str
    photo_url: Optional[str] = None
    weight: int
    cluster: int


class GraphEdge(BaseModel):
    source: str
    target: str
    weight: int


class KnowledgeGraphOut(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class VariantenIn(BaseModel):
    """Idee dce2e57f: Testfrage für die Variantenseite (nur System-Admin).
    offen: nur für Variante C (ohne Themen-Check)."""

    question: str = Field(max_length=8000)
    offen: bool = False

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("leere Frage")
        return v


class TrackIn(BaseModel):
    # Idee ec21da55: nur die Klickart, nie eine Quelle; "conversation" zählt der Server selbst.
    model_config = ConfigDict(extra="forbid")
    event: Literal[*source_tracking.EVENTS]
    # Kennung der letzten Antwort (nur bei aktiver Bewertung): der Server liest daraus die Variante.
    log_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")
