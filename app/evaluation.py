"""Idee 9d6a8257: Auswertung Nützlichkeit gegen Experten-Rang je Variante (je Konversation).

Reine Funktion ohne I/O, liefert nur Aggregate (keine IDs, E-Mails, Texte).
Rang 1 = beste, 4 = Mülleimer (Slot in "bad")."""

import math
from statistics import StatisticsError, correlation, fmean, pstdev

from app import question_log

TRASH_RANK = 4
MIN_R_PAIRS = 3  # r erst ab drei Blasen-Paaren


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "sd": None}
    return {"n": len(values), "mean": fmean(values), "sd": pstdev(values)}


def _bars(values: list[float]) -> list[dict]:
    """Anzahl Konversationen je Wert (Note oder Ø Rang) in halben Schritten (3,67 -> 3,5; 3,25 -> 3,5) für die Balken."""
    counts: dict[float, int] = {}
    for v in values:
        step = math.floor(v * 2 + 0.5) / 2
        counts[step] = counts.get(step, 0) + 1
    return [{"u": u, "count": c} for u, c in sorted(counts.items())]


def _mean_ranks(entry: dict) -> dict[str, float]:
    """Ø Rang je Variante aus den vollständigen Reviews (leer ohne solche)."""
    per_variant: dict[str, list[int]] = {}
    for review in (entry.get("reviews") or {}).values():
        if not question_log._complete(review):
            continue
        bad = review.get("bad", [])
        for slot, letter in enumerate(review["order"], start=1):
            rank = TRASH_RANK if slot in bad else review["ranks"][str(slot)]
            per_variant.setdefault(letter, []).append(rank)
    return {k: fmean(v) for k, v in per_variant.items()}


def aggregate(entries: list[dict], all_entries: list[dict] | None = None) -> dict:
    """Ein Punkt je Konversation: Expertenrang am ersten Eintrag, Nutzernote = Konversationsnote
    (Idee 31a81645, zählt auch bei Fallback-Runden), sonst Ø aller Runden.
    all_entries = ungefilterter Bestand: Die Konversationsnote steht am ersten Eintrag, der durch
    den Versionsfilter herausfallen kann."""
    conv_notes = {
        e.get("conversation_id") or e["id"]: e["conversation_rating"]
        for e in (entries if all_entries is None else all_entries)
        if isinstance(e.get("conversation_rating"), int)
    }
    # Zugeteilte Variante je Konversation aus dem vollen Bestand: fallback_from einer Fallback-Runde
    # (A sprang für B/C ein), sonst variant der ersten Runde. Unabhängig vom Versionsfilter.
    assigned = {}
    for group in question_log._turns(entries if all_entries is None else all_entries).values():
        fallback = next(
            (m["fallback_from"] for t in group for m in (t.get("variant_meta") or {}).values()
             if isinstance(m, dict) and m.get("fallback_from")),
            None,
        )
        assigned[group[0].get("conversation_id") or group[0]["id"]] = fallback or str(group[0].get("variant") or "").lower()
    points: dict[str, list[tuple[float, float]]] = {k: [] for k in "abc"}
    notes: dict[str, list[float]] = {k: [] for k in "abc"}
    ranks: dict[str, list[float]] = {k: [] for k in "abc"}
    for turns in question_log._turns(entries).values():
        mean_ranks = _mean_ranks(turns[0])
        for letter, rank in mean_ranks.items():
            if letter in ranks:
                ranks[letter].append(rank)
        variant = str(turns[0].get("variant") or "").lower()
        conv_key = turns[0].get("conversation_id") or turns[0]["id"]
        if conv_key in conv_notes:
            variant = assigned.get(conv_key, variant)
        ratings = [
            t["rating"] for t in turns
            # Idee 6293338a: A nach einem B/C-Fallback ist keine freie Ausspielung (sonst verzerrt die Auswertung).
            if isinstance(t.get("rating"), int)
            and not any(isinstance(m, dict) and m.get("fallback_from") for m in (t.get("variant_meta") or {}).values())
        ]
        conv_note = conv_notes.get(conv_key)
        if variant in notes and (conv_note is not None or ratings):
            note = conv_note if conv_note is not None else fmean(ratings)
            notes[variant].append(note)
            if variant in mean_ranks:
                points[variant].append((note, mean_ranks[variant]))
    out = {}
    for k in "abc":
        pairs = points[k]
        counts: dict[tuple[float, float], int] = {}
        for p in pairs:
            counts[p] = counts.get(p, 0) + 1
        r = None
        if len(pairs) >= MIN_R_PAIRS:
            try:
                r = 0.0 - correlation([p[0] for p in pairs], [p[1] for p in pairs])
            except StatisticsError:  # Varianz 0
                pass
        out[k] = {
            "bubbles": [{"u": u, "rank": rk, "count": c} for (u, rk), c in sorted(counts.items())],
            "n": len(pairs),
            "mu": fmean(p[0] for p in pairs) if pairs else None,
            "mr": fmean(p[1] for p in pairs) if pairs else None,
            "r": r,
            "usefulness": _stats(notes[k]),
            "usefulness_bars": _bars(notes[k]),
            "rank": _stats(ranks[k]),
            "rank_bars": _bars(ranks[k]),
        }
    return out
