"""Welche Fassung ein Hörbuch bietet — ungekürzt, gekürzt oder Hörspiel (ADR 46)."""

from __future__ import annotations

import re

from ..models import Recording

_DRAMA = re.compile(r"\bhörspiel", re.IGNORECASE)
_UNABRIDGED = re.compile(r"\b(?:ungekürzt|unabridged)", re.IGNORECASE)
_ABRIDGED = re.compile(r"\b(?:gekürzt|abridged)", re.IGNORECASE)


def recording_of(*texts: str | None) -> Recording | None:
    """Die Fassung aus Titel, Untertitel und was die Quelle sonst dazu sagt.

    Ein Hörspiel geht vor: OverDrive nennt auch Hörspiele „Unabridged"
    (*Krabat*, 25.12.2026). Schweigen alle, bleibt es bei ``None``.
    """
    text = " ".join(t for t in texts if t)
    if _DRAMA.search(text):
        return Recording.DRAMA
    if _UNABRIDGED.search(text):
        return Recording.UNABRIDGED
    if _ABRIDGED.search(text):
        return Recording.ABRIDGED
    return None
