"""Automatic original background-score generator for Anime Revolution AI.

Uses FFmpeg's lavfi synthesizer only: no external music downloads, API keys,
extra Python packages, or copyrighted anime soundtracks are required.
"""
import re
from pathlib import Path


PROFILES = {
    "epique": {
        "label": "épique", "bpm": 104, "root": 110.00,
        "chords": [(1.0, 1.189, 1.498), (0.891, 1.189, 1.414),
                   (1.0, 1.260, 1.498), (0.794, 1.0, 1.260)],
        "lead": [1.0, 1.189, 1.498, 1.782, 1.498, 1.260, 1.189, 1.0],
        "energy": 1.0,
    },
    "action": {
        "label": "action", "bpm": 132, "root": 98.00,
        "chords": [(1.0, 1.189, 1.498), (1.0, 1.260, 1.498),
                   (0.891, 1.189, 1.414), (1.0, 1.189, 1.498)],
        "lead": [1.0, 1.189, 1.498, 1.782, 2.0, 1.782, 1.498, 1.189],
        "energy": 1.0,
    },
    "mystere": {
        "label": "mystère", "bpm": 86, "root": 82.41,
        "chords": [(1.0, 1.189, 1.414), (0.944, 1.189, 1.414),
                   (1.0, 1.260, 1.498), (0.891, 1.189, 1.414)],
        "lead": [1.0, 1.189, 1.414, 1.498, 1.414, 1.189, 1.0, 0.891],
        "energy": 0.62,
    },
    "emotion": {
        "label": "émotion", "bpm": 78, "root": 110.00,
        "chords": [(1.0, 1.189, 1.498), (0.891, 1.189, 1.414),
                   (0.794, 1.0, 1.260), (1.0, 1.189, 1.498)],
        "lead": [1.0, 1.189, 1.498, 1.260, 1.189, 1.0, 0.891, 1.0],
        "energy": 0.58,
    },
    "calme": {
        "label": "calme", "bpm": 92, "root": 98.00,
        "chords": [(1.0, 1.260, 1.498), (0.891, 1.189, 1.414),
                   (1.0, 1.189, 1.498), (0.794, 1.0, 1.260)],
        "lead": [1.0, 1.189, 1.498, 1.782, 1.498, 1.189, 1.0, 1.189],
        "energy": 0.48,
    },
}

KEYWORDS = {
    "action": (
        "combat", "attaque", "frappe", "explose", "explosion", "ennemi",
        "affronte", "affrontement", "duel", "bataille", "guerre", "puissant",
        "attaque", "sauver", "danger", "charge", "épée", "epee", "détruit",
        "detruit", "fonce", "rapidement", "assaut",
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
    scores = {name: sum(text.count(word) for word in words)
              for name, words in KEYWORDS.items()}
    # A story with no clear signal gets an epic cinematic bed, not silence.
    if not any(scores.values()):
        return "epique"
    # Action wins ties because battle scenes need a stronger rhythmic bed.
    priority = ("action", "epique", "mystere", "emotion", "calme")
    return max(priority, key=lambda name: (scores[name], -priority.index(name)))


def _if_chain(index_expr, values):
    result = f"{values[-1]:.5f}"
    for index in range(len(values) - 2, -1, -1):
        result = f"if(eq({index_expr}\\,{index})\\,{values[index]:.5f}\\,{result})"
    return result


def build_music_command(script, seconds, output, scene_boundaries=None):
    """Build an original score matched to narration length and visual cut points."""
    mood = detect_mood(script)
    profile = PROFILES[mood]
    bpm = profile["bpm"]
    beat = 60.0 / bpm
    bar = beat * 4
    root = profile["root"]
    energy = profile["energy"]

    chord_roots = [root * item[0] for item in profile["chords"]]
    chord_thirds = [root * item[1] for item in profile["chords"]]
    chord_fifths = [root * item[2] for item in profile["chords"]]
    bar_index = f"mod(floor(t/{bar:.6f})\\,4)"
    beat_index = f"mod(floor(t/{beat:.6f})\\,8)"
    root_expr = _if_chain(bar_index, chord_roots)
    third_expr = _if_chain(bar_index, chord_thirds)
    fifth_expr = _if_chain(bar_index, chord_fifths)
    lead_expr = _if_chain(beat_index, [root * x * 2 for x in profile["lead"]])

    # Layered pad, repeating arpeggio, bass pulse and soft cinematic percussion.
    # The chord changes every four beats; the arpeggio follows the selected scale.
    pad = (
        f"0.075*sin(2*PI*({root_expr})*t)+"
        f"0.050*sin(2*PI*({third_expr})*t)+"
        f"0.038*sin(2*PI*({fifth_expr})*t)"
    )
    arp = (
        f"0.030*sin(2*PI*({lead_expr})*t)*"
        f"(0.35+0.65*pow(max(0\\,sin(PI*mod(t\\,{beat:.6f})/{beat:.6f}))\\,2))"
    )
    bass = (
        f"0.075*sin(2*PI*({root_expr}/2)*t)*"
        f"exp(-mod(t\\,{beat:.6f})*5)"
    )
    kick = (
        f"{0.075 * energy:.5f}*exp(-mod(t\\,{beat:.6f})*25)*"
        "sin(2*PI*52*t)"
    )
    snare = (
        f"{0.025 * energy:.5f}*exp(-mod(t+"
        f"{beat:.6f}\\,{beat*2:.6f})*34)*sin(2*PI*175*t)"
    )
    # A quiet musical accent lands on each visual cut without creating a loud impact.
    accents = []
    for boundary in (scene_boundaries or []):
        point = max(0.0, float(boundary))
        if point >= float(seconds) - 0.05:
            continue
        elapsed = f"max(0\\,t-{point:.4f})"
        accents.append(
            f"0.014*exp(-({elapsed})*18)*"
            f"sin(2*PI*(145+220*({elapsed}))*({elapsed}))*"
            f"if(gte(t\\,{point:.4f})\\,1\\,0)*"
            f"if(lt(t\\,{point + 0.24:.4f})\\,1\\,0)"
        )
    accent_layer = ("+(" + ")+(".join(accents) + ")") if accents else ""
    music_expr = f"({pad})+({arp})+({bass})+({kick})+({snare}){accent_layer}"
    fade_start = max(0.0, float(seconds) - min(3.0, float(seconds) / 4))
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-threads", "1", "-f", "lavfi", "-i",
        f"aevalsrc={music_expr}:s=44100:d={max(0.25, float(seconds)):.3f}",
        "-af",
        f"highpass=f=38,lowpass=f=9000,volume=0.90,"
        f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_start:.3f}:d={max(0.1, float(seconds)-fade_start):.3f}",
        "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(Path(output)),
    ]
    return mood, command
