"""Low-memory FFmpeg audio graphs for narration mixed with background music."""

def build_audio_filter(duration, *, sidechain=True):
    """Keep the narration clear, duck music when possible, and support a simple fallback."""
    seconds = float(duration)
    if seconds <= 0:
        raise ValueError("La durée audio doit être positive.")
    trim = f"{seconds:.3f}"
    voice = (
        "[1:a]aresample=24000,"
        "aformat=sample_fmts=fltp:channel_layouts=mono,"
    )
    music = (
        "[2:a]aresample=24000,"
        "aformat=sample_fmts=fltp:channel_layouts=stereo,"
    )
    if sidechain:
        return (
            voice + "asplit=2[voice_sc][voice_mono];"
            "[voice_mono]pan=stereo|c0=c0|c1=c0[voice_mix];"
            + music
            + f"volume=0.18,apad,atrim=0:{trim},asetpts=PTS-STARTPTS[bg];"
            "[bg][voice_sc]sidechaincompress=threshold=0.035:ratio=8:"
            "attack=18:release=380[ducked];"
            "[voice_mix][ducked]amix=inputs=2:duration=first:"
            "dropout_transition=2:normalize=0,alimiter=limit=0.95[a]"
        )
    return (
        voice + "pan=stereo|c0=c0|c1=c0,volume=1.0[voice];"
        + music
        + f"volume=0.12,apad,atrim=0:{trim},asetpts=PTS-STARTPTS[bg];"
        "[voice][bg]amix=inputs=2:duration=first:dropout_transition=2:"
        "weights='1 0.25':normalize=0,alimiter=limit=0.95[a]"
    )
