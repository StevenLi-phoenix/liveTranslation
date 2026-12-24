# 用法：uv run pyinstaller packaging/livetranslation.spec --noconfirm
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(ROOT / "src"))
from PySide6.QtWidgets import QApplication

from livetranslation.app import icon

_app = QApplication([])
ico = ROOT / "build" / ("icon.ico" if sys.platform == "win32" else "icon.png")
ico.parent.mkdir(exist_ok=True)
icon("app", 256).pixmap(256, 256).save(str(ico))

datas = collect_data_files("rapidocr") + [(str(p), "models") for p in (ROOT / "models").glob("*") if p.is_file()]
datas += [(str(ROOT.parent / n), ".") for n in ("LICENSE", "THIRD_PARTY.md")] + [(str(ico), ".")]
hidden = collect_submodules("keyring.backends") + ["livetranslation.platforms.windows" if sys.platform == "win32" else "livetranslation.platforms.x11"]
a = Analysis([str(ROOT / "packaging/launcher.py")], pathex=[str(ROOT / "src")], datas=datas, hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf", "pytest"])
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="LiveTranslation", console=False, icon=str(ico) if sys.platform == "win32" else None)
COLLECT(exe, a.binaries, a.datas, name="LiveTranslation")
