"""Play a WAV file with what every system brings along, so that no sound library has to be installed."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

_player: subprocess.Popen | None = None


def play(path: str | Path) -> str:
    """Begin to play and return at once. The answer says what is missing, or is empty."""
    stop()
    if sys.platform == "win32":
        import winsound
        try:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError as exc:
            return f"Windows cannot play the sound: {exc}"
        return ""
    global _player
    for name in ("afplay", "pw-play", "paplay", "aplay"):
        if command := shutil.which(name):
            _player = subprocess.Popen([command, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return ""
    return "No program to play sound was found (pw-play, paplay or aplay). Export the trace as WAV instead."


def stop() -> None:
    global _player
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(None, 0)
    elif _player is not None and _player.poll() is None:
        _player.terminate()
    _player = None
