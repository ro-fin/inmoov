# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path


project_dir = Path.cwd()
datas = [
    (str(project_dir / "hand_landmarker.task"), "."),
    (str(project_dir / "assets" / "finstein-logo.png"), "assets"),
    (
        str(project_dir / "arduino" / "gesture_control_via_camera" / "gesture_control_via_camera.ino"),
        "arduino/gesture_control_via_camera",
    ),
]

hiddenimports = [
    "mediapipe",
    "mediapipe.tasks.python",
    "mediapipe.tasks.python.core.base_options",
    "mediapipe.tasks.python.vision",
    "mediapipe.tasks.python.vision.core.vision_task_running_mode",
    "serial",
    "serial.tools.list_ports",
]


a = Analysis(
    ["app.py"],
    pathex=[str(project_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RoboAttis Gesture Control",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="RoboAttis Gesture Control",
)
