# -*- coding: utf-8 -*-
"""바탕화면에 숙제관리 · 아이온랩 바로가기 만들기 (이미 있으면 그대로 둠, --force 면 새로 만듦)"""
import base64
import subprocess
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent
try:
    import paths as P
    ROOT = P.ROOT
except Exception:
    ROOT = CODE


def _pick(*cands):
    for c in cands:
        if c.exists():
            return c
    return cands[0]


TASKS_CODE = _pick(CODE / "숙제관리", CODE / "aion_tasks")
SHORTCUTS = [
    ("숙제관리", _pick(ROOT / "숙제관리 실행.bat", TASKS_CODE / "숙제관리_실행.bat"), ROOT, TASKS_CODE / "aion_tasks.ico"),
    ("아이온랩", _pick(ROOT / "아이온랩 실행.bat", CODE / "aion_lab_run.bat"), ROOT, CODE / "aion_lab.ico"),
]


def make(force=False):
    lines = ["$d=[Environment]::GetFolderPath('Desktop')", "$s=New-Object -ComObject WScript.Shell"]
    for name, target, work, icon in SHORTCUTS:
        if not target.exists():
            continue
        q = lambda p: str(p).replace("'", "''")
        body = (f"$l=$s.CreateShortcut((Join-Path $d '{name}.lnk'));"
                f"$l.TargetPath='{q(target)}';$l.WorkingDirectory='{q(work)}';"
                + (f"$l.IconLocation='{q(icon)}';" if icon.exists() else "") +
                "$l.WindowStyle=7;$l.Save()")
        lines.append(body if force else f"if (!(Test-Path (Join-Path $d '{name}.lnk'))) {{{body}}}")
    script = ";".join(lines)
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                   creationflags=0x08000000, timeout=30)


if __name__ == "__main__":
    make(force="--force" in sys.argv)
    print("바탕화면 바로가기를 만들었어요:", ", ".join(x[0] for x in SHORTCUTS))
