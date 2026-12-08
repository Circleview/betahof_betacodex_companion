"""Gemeinsames Laden/Speichern der JSON-Datendateien in data/ - vorher hatte
jedes Modul (authors, users, audit, question_log, ...) eine eigene, fast
identische Kopie."""

import json
import logging
import os
import threading
from pathlib import Path


def load(path: Path, default, *, tolerant: bool = False):
    """Fehlende Datei -> default. Kaputte Datei: mit tolerant=True ebenfalls
    default, sonst der JSON-Fehler (für Bestandsdaten wie authors.json bewusst
    laut - ein stilles Leer-Ergebnis würde beim nächsten save() die Datei
    überschreiben und die Daten vernichten)."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except Exception:
        if tolerant:
            return default
        raise


def save(path: Path, data, *, indent: int | None = 2) -> None:
    """Atomar schreiben (Temp-Datei + Rename statt direktem write_text):
    write_text() truncatet die Datei zuerst - liest ein anderer Thread
    währenddessen (z.B. _finish_synchronous_import parallel zum
    Request-Thread), bekäme er eine leere/unvollständige Datei. os.replace()
    ist auf POSIX atomar: Leser sehen immer die alte oder die neue Version.

    Der Temp-Dateiname MUSS je Aufruf eindeutig sein (reales Datenverlust-
    Vorkommnis 2026-07-28): teilten sich zwei gleichzeitige Schreibvorgänge
    denselben Temp-Pfad, konnte B den Temp-Inhalt von A überschreiben, BEVOR A
    umbenennt - A's replace() hätte dann B's (evtl. älteren) Datensatz
    "gewonnen". Das atomare Rename schützt nur vor kaputten Lesevorgängen,
    nicht mehrere Schreiber voreinander.

    indent=None schreibt kompakt (große, selten von Hand gelesene Dateien)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".json.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent))
    tmp.replace(path)


class ProcessLock:
    """Thread-Lock plus blockierendes flock auf einer Sperrdatei: schützt
    Lesen-Ändern-Schreiben auch gegen andere Prozesse (Idee bcf23cb8, mehrere
    Worker). Pfad kommt zur Laufzeit aus path_fn (Tests tauschen die Datei aus).
    Lässt sich die Sperrdatei nicht öffnen, gilt nur der Thread-Lock - dann ist
    das Verzeichnis ohnehin nicht beschreibbar und das Speichern schlägt selbst fehl."""

    _warned = False  # Rückfall nur einmal melden

    def __init__(self, path_fn):
        self._path_fn = path_fn
        self._thread_lock = threading.Lock()
        self._file = None

    def __enter__(self):
        self._thread_lock.acquire()
        try:
            import fcntl

            path = self._path_fn().with_suffix(".lock")
            path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(path, "a")
            fcntl.flock(self._file, fcntl.LOCK_EX)
        except Exception:
            if not ProcessLock._warned:
                ProcessLock._warned = True
                logging.getLogger(__name__).warning(
                    "Sperrdatei nicht nutzbar - nur Thread-Sperre, keine Prozess-Sperre", exc_info=True
                )
            if self._file is not None:
                self._file.close()
                self._file = None
        return self

    def __exit__(self, *exc):
        try:
            if self._file is not None:
                self._file.close()  # close gibt die flock-Sperre frei
                self._file = None
        finally:
            self._thread_lock.release()
        return False
