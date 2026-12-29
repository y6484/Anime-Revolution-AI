"""Deterministic, zero-cost motion direction for manga stills.

This is a lightweight camera-motion layer, not generative video. It keeps every
movement centered and smooth so small hosts can create varied motion without
random shake, paid APIs, or extra model calls.
"""
import re
import unicodedata


def _normalize(text):
    value = unicodedata.normalize("NFKD", str(text or "").lower())
    return " ".join("".join(ch for ch in value if not unicodedata.combining(ch)).split())


def choose_motion(narration):
    """Choose a restrained camera move from the narration for one scene."""
    text = _normalize(narration)
    if not text:
        return "push_in"

    hold_terms = (
        "silence", "silencieux", "observe", "regarde", "ecoute",
        "dialogue", "repond", "attend", "immobile", "hesite",
        "triste", "souvenir", "pleure", "comprend",
    )
    pull_terms = (
        "decouvre", "arrive", "apparait", "revele", "nouveau lieu",
        "panorama", "autour de lui", "autour d elle", "s eloigne",
    )
    action_terms = (
        "attaque", "combat", "frappe", "esquive", "bondit", "court",
        "explose", "affronte", "charge", "fonce", "se precipite",
    )

    if any(term in text for term in hold_terms):
        return "hold"
    if any(term in text for term in pull_terms):
        return "pull_out"
    if any(term in text for term in action_terms):
        return "push_in"
    return "push_in"


def zoom_expression(motion, amount, frames):
    """Return a centered zoom expression with bounded amplitude."""
    amount = max(0.0, min(float(amount), 0.04))
    denominator = max(1, int(frames) - 1)
    progress = f"on/{denominator}"
    if motion == "pull_out":
        return f"'{1.0 + amount:.4f}-{amount:.4f}*{progress}'"
    if motion == "hold":
        return "'1.0080'"
    return f"'1+{amount:.4f}*{progress}'"
