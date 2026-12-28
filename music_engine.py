"""Low-cost original background score generator for Anime Revolution AI.

The previous aevalsrc expression evaluated many nested trigonometric and
conditional expressions for every audio sample. On small shared hosts this
could consume minutes of CPU before the bot reached the final MP4 export.
This version uses FFmpeg's native sine sources and a small amix graph instead.
"""
import re
from pathlib import Path


PROFILES = {
    "epique": {"label": "épique", "root": 110.00},
    "action": {"label": "action", "root": 98.00},
    "mystere": {"label": "mystère", "root": 82.41},
    "emotion": {"label": "émotion", "root": 110.00},
    "calme": {"label": "calme", "root": 98.00},
}

KEYWORDS = {
    "action": (
        "combat", "attaque", "frappe", "explose", "explosion", "ennemi",
        "affronte", "affrontement", "duel", "bataille", "guerre", "puissant",
        "sauver", "danger", "charge", "épée", "epee", "détruit", "detruit",
        "fonce", "rapidement", "assaut",
    ),
    "epique": (
        "destin", "légende", "legende", "héros", "heros", "pouvoir",
        "transformation", "révélation", "revelation", "ultime", "royaume",
        "démon", "demon", "roi", "renaît", "renait", "éveil", "eveil",
    ),
    "mystere": (
        "mystère", "mystere", "secret", "inconnu", "ombre", "disparaît",
        "disparait", "étrange", "etrange", "énigme", "enigme", "suspect",
        "vérité cachée", "verite cachee", "mystérieux", "mysterieux",
    ),
    "emotion": (
        "triste", "pleure", "souvenir", "perdu", "perte", "adieu",
        "amour", "famille", "sacrifice", "regret", "solitude", "promesse",
        "douleur", "espoir", "retrouve", "pardonne",
    ),
    "calme": (
        "paisible", "repos", "tranquille", "voyage", "nature", "matin",
        "sourit", "amitié", "amitie", "rencontre", "découvre", "decouvre",
    ),
}


def detect_mood(script):
    """Choose the strongest story mood from the French narration."""
    text = re.sub(r"[^a-zà-ÿ0-9 ]", " ", (script or "").lower())
    scores = {
        name: sum(text.count(word) for word in words)
        for name, words in KEYWORDS.items()
    }
    if not any(scores.values()):
        return "epique"
    priority = ("action", "epique", "mystere", "emotion", "calme")
    return max(priority, key=lambda name: (scores[name], -priority.index(name)))


def build_music_command(script, seconds, output, scene_boundaries=None):
    """Build a gentle, original cinematic pad with a low-cost FFmpeg filter graph.

    scene_boundaries is accepted for API compatibility. The simple sustained
    harmony deliberately avoids expensive per-sample expression evaluation.
    """
    duration = max(0.25, float(seconds))
    mood = detect_mood(script)
    root = PROFILES[mood]["root"]
    frequencies = (root / 2, root, root * 1.189207, root * 1.498307, root * 2)
    volumes = (0.22, 0.12, 0.075, 0.055, 0.025)

    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-threads", "1",
    ]
    for frequency in frequencies:
        command += [
            "-f", "lavfi", "-i",
            f"sine=frequency={frequency:.4f}:sample_rate=22050:duration={duration:.3f}",
        ]

    fade_start = max(0.0, duration - min(3.0, duration / 4))
    chains = [
        f"[{index}:a]volume={volume:.3f}[s{index}]"
        for index, volume in enumerate(volumes)
    ]
    inputs = "".join(f"[s{index}]" for index in range(len(volumes)))
    chains.append(
        f"{inputs}amix=inputs={len(volumes)}:duration=longest:normalize=0,"
        f"lowpass=f=4200,afade=t=in:st=0:d=0.6,"
        f"afade=t=out:st={fade_start:.3f}:d={max(0.1, duration-fade_start):.3f}[music]"
    )
    command += [
        "-filter_complex", ";".join(chains),
        "-map", "[music]", "-t", f"{duration:.3f}",
        "-ac", "2", "-ar", "22050", "-c:a", "pcm_s16le",
        str(Path(output)),
    ]
    return mood, command
