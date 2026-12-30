"""Write packaging/pyvsm.ico from the drawing in pyvsm/ui/icons.py. Run it after a change of the drawing."""

from pathlib import Path
import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def ico(pictures: dict[int, bytes]) -> bytes:
    """An icon file with PNG pictures, which Windows reads since Vista."""
    head, body = struct.pack("<HHH", 0, 1, len(pictures)), b""
    for size, data in pictures.items():
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), 6 + 16 * len(pictures) + len(body))
        body += data
    return head + body


def main() -> None:
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtWidgets import QApplication
    from pyvsm.ui.icons import app_picture
    _app = QApplication.instance() or QApplication([])
    pictures = {}
    for size in SIZES:
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        app_picture(size).save(buffer, "PNG")
        pictures[size] = bytes(data)
    out = ROOT / "packaging" / "pyvsm.ico"
    out.write_bytes(ico(pictures))
    print(f"{out}: {out.stat().st_size} bytes, {len(pictures)} sizes")


if __name__ == "__main__":
    main()
