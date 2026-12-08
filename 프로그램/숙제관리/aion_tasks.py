# -*- coding: utf-8 -*-
"""
데바로그(DAEVA LOG) — 아이온2 숙제 · 재산 관리 (A2DIL TASKS 대체)
- 게임 패킷을 읽기만 함. 게임에 입력은 절대 보내지 않음.
- 캐릭터로 접속하면 그 캐릭터의 숙제/재화가 자동으로 갱신됨.

알아낸 패킷 (2026-11-29)
  0x3633  접속한 내 캐릭터: [varint][5바이트][이름 길이 varint][이름][서버 2바이트][직업 u32]...
  0x3656  실시간 전투력: 앞 8바이트 i64
  0x5611  접속 시 전체 인벤토리 / 0x561B 아이템 변화
          아이템 기록 = [uid 7바이트][00][u32 아이템 번호][u64 수량][u8 칸: 1=캐릭터 2=계정 창고]
          재화도 아이템: 키나 930100031, 각인 키나 930100001, 강화석 930100023, 어비스 포인트 930100003
  0x610B  접속 시 숙제 목록: 항목 = [u8 마스크][u32 숙제 번호] + 마스크 비트(4, 8)마다 varint 하나
          마스크 0 = 남은 것 없음(완료). 60000001 = 오드(4: 현재, 8: 최대)
          90000002 루드라, 90000004 침식의 정화소, 90000006 무스펠, 90000008 비탄의 설원,
          80000001 각성전(계정 공용, 0(+1)/9 의 0과 +1), 4 악몽(남은 횟수 /14)
          60000012 초월 에라쿠스 유적(남은 횟수 /5, 매주 수 05시 5로)
          비트 1·2 = 8바이트 값, 4·8 = varint. 패킷 머리 8바이트 뒤부터 끝까지 같은 형식
  0x610C  숙제 변화 (형식 확인 중 — 같은 항목 형식으로 읽어 보고, 원본은 unknown 로그에 남김)
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)  # exe 로 만들어 실행 중인지
if FROZEN:
    HERE = Path(sys.executable).resolve().parent   # 기록 파일은 exe 옆에
    RES = Path(getattr(sys, "_MEIPASS", HERE))     # 화면 파일(web)은 exe 안에
    LAB = HERE
    TD = LD = HERE                         # 숙제관리 기록 / 아이온랩 기록 = exe 옆
else:
    HERE = Path(__file__).resolve().parent   # 숙제관리 코드 폴더 (정리 후: aion_lab\프로그램\숙제관리)
    RES = HERE
    LAB = HERE.parent                      # 아이온랩 코드 폴더 (cp_watch.py, kina_track.py, paths.py)
    sys.path.insert(0, str(LAB))
    try:
        import paths as _P                 # 폴더 구조 (정리 후: 데이터\숙제관리 · 데이터)
        TD, LD = _P.TASKS, _P.DATA
    except Exception:
        TD, LD = HERE, LAB
try:
    from paths import save_json, log_error, start_daily_backup   # 안전한 저장 · 오류 기록 · 하루 한 번 백업
except Exception:
    def start_daily_backup():
        pass

    def save_json(path, obj, indent=None):
        Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")

    def log_error(where):
        pass
import kina_track as _kt               # noqa: E402  (기록 파일 숨김(.dat) 읽기·쓰기도 여기)


def save_json(path, obj, indent=None):   # noqa: F811  .dat 이면 숨겨서, 아니면 원래대로
    return _kt.write_json(path, obj, indent)


import cp_watch as cw                  # noqa: E402  (패킷 조각 맞추기 / LZ4 풀기 재사용)
from game_capture import GameCapture  # noqa: E402  (패킷 읽기 공통: 포트·내용으로 게임 통신 찾기)
from scapy.all import IP, TCP, Raw, conf, sniff   # noqa: E402

KST_OFF = 9 * 3600      # 모든 시각 표시·날짜 계산은 한국 시간 (PC 시간대와 상관없이 — 베트남 등 해외 PC에서도 같게)


def kst(t=None):
    """한국 시간 struct_time (time.localtime 대신)"""
    return time.gmtime((time.time() if t is None else t) + KST_OFF)


def kst_parse(s, fmt="%Y-%m-%d %H:%M"):
    """한국 시간 글자 → 시각(초) (time.mktime(strptime) 대신)"""
    import calendar
    return calendar.timegm(time.strptime(s, fmt)) - KST_OFF


GAME_PORT = cw.GAME_PORT
HIDE = FROZEN and getattr(_kt, "OFFICIAL_KEYS", True)   # 키 없이 직접 빌드한 exe 는 .dat 를 안 씀 (공식 .dat 를 못 읽어 덮어쓰지 않게)
EXT, EXTL = (".dat", ".dat") if HIDE else (".json", ".jsonl")   # exe = 메모장으로 안 보이는 .dat
DATA = TD / f"tasks_data{EXT}"
WEB_OURS = RES / "web"                                   # 화면 파일 (index.html, daeva.js, daeva.css, icons, 결산·주간·설정)
PORT = 47812
WINDOW_TITLE = "데바로그"
VERSION = "1.0.6"                      # 배포 버전 (설정 창 맨 아래 표시, 설치파일 이름에도 씀 — 배포할 때마다 올리기)
UNKNOWN_LOG = TD / f"tasks_unknown{EXTL}"

# ---------- 새 버전 알림 · 버튼 눌러 업데이트 ----------
# 켤 때 + 6시간마다 깃허브 Releases 의 최신 번호를 봄. 더 높으면 화면에 "새 버전".
# 설치 버전(exe)은 버튼을 누르면 설치파일을 받아 두고, "지금 재시작" 을 누르면 데바로그를 끄고 조용히 설치한 뒤 다시 켬.
# 소스로 실행 중이면 다운로드 페이지만 엶. 묻지 않고 혼자 받거나 설치하지는 않음.
RELEASES_API = "https://api.github.com/repos/daevalog-g/daevalog/releases/latest"
RELEASES_PAGE = "https://github.com/daevalog-g/daevalog/releases/latest"
RELEASE_DL = "https://github.com/daevalog-g/daevalog/releases/download/"   # 설치파일은 이 주소에서만 받음
UPDATE = {"latest": "", "url": "", "dl": "", "size": 0, "sha256": "",     # 더 높은 버전이 있을 때만 채워짐
          "state": "", "pct": 0, "file": "", "err": ""}                     # state: "" / downloading / ready / error / installing
_UPD_LOCK = threading.Lock()


def _ver_tuple(v):
    nums = re.findall(r"\d+", str(v or ""))[:3]
    return tuple(int(n) for n in nums) + (0,) * (3 - len(nums)) if nums else None


def _set_latest(ver, url="", dl="", size=0, sha256=""):
    with _UPD_LOCK:
        if UPDATE["latest"] != ver:                 # 번호가 바뀌면 받던 것·받은 것은 처음부터
            UPDATE.update(state="", pct=0, file="", err="")
        UPDATE.update(latest=ver, url=url, dl=dl, size=int(size or 0), sha256=sha256)


def check_update():
    """인터넷이 안 되거나 깃허브가 대답 안 하면 조용히 넘어감 (오류 기록도 안 남김)."""
    import urllib.request
    try:
        req = urllib.request.Request(RELEASES_API, headers={"User-Agent": "DAEVA-LOG", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            info = json.loads(r.read(500_000).decode("utf-8", "replace"))
        if info.get("draft") or info.get("prerelease"):
            return
        new, cur = _ver_tuple(info.get("tag_name")), _ver_tuple(VERSION)
        if not (new and cur and new > cur):
            return _set_latest("")
        url = str(info.get("html_url") or "")
        if not url.startswith("https://github.com/daevalog-g/daevalog/"):   # 이상한 주소면 우리 다운로드 페이지로
            url = RELEASES_PAGE
        dl, size, sha = "", 0, ""
        for a in info.get("assets") or []:          # 설치파일 (DAEVA-LOG-Setup-x.y.z.exe)
            u = str(a.get("browser_download_url") or "")
            if str(a.get("name") or "").lower().endswith(".exe") and u.startswith(RELEASE_DL):
                dl, size = u, a.get("size") or 0
                dg = str(a.get("digest") or "")
                sha = dg[7:].lower() if dg.startswith("sha256:") else ""
                break
        _set_latest(".".join(map(str, new)), url, dl, size, sha)
    except Exception:
        pass


def update_watch():
    time.sleep(15)                          # 켜자마자 말고 조금 뒤에 (시작을 느리게 하지 않게)
    while True:
        if UPDATE["state"] not in ("downloading", "installing"):
            check_update()
        time.sleep(6 * 3600)


def open_update_page():
    import webbrowser
    webbrowser.open(UPDATE.get("url") or RELEASES_PAGE)   # 브라우저로 다운로드 페이지만 엶


def update_can_install():
    return bool(FROZEN and not PORTABLE and UPDATE["latest"] and UPDATE["dl"])   # 설치 안 한 실행파일은 설치 안 함 (드라이브에서 새로 받으면 됨)


def update_download():
    """설치파일을 %TEMP%/daevalog_update 에 받음. 진행률은 UPDATE["pct"] → 화면 막대."""
    import hashlib
    import tempfile
    import urllib.request
    ver, src = UPDATE["latest"], UPDATE["dl"]
    folder = Path(tempfile.gettempdir()) / "daevalog_update"
    out = folder / f"DAEVA-LOG-Setup-{ver}.exe"
    part = out.with_suffix(".part")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*"):              # 예전에 받다 만 것·옛 버전 정리
            try:
                old.unlink()
            except Exception:
                pass
        h, got = hashlib.sha256(), 0
        if src.startswith(RELEASE_DL):
            req = urllib.request.Request(src, headers={"User-Agent": "DAEVA-LOG"})
            resp = urllib.request.urlopen(req, timeout=30)
            total = UPDATE["size"] or int(resp.headers.get("Content-Length") or 0)
        else:
            raise ValueError("bad installer url")
        with resp, open(part, "wb") as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if total:
                    UPDATE["pct"] = min(99, int(got * 100 / total))
        if got < 100_000 or (UPDATE["size"] and got != UPDATE["size"]):
            raise ValueError(f"size {got}")
        if UPDATE["sha256"] and h.hexdigest() != UPDATE["sha256"]:
            raise ValueError("sha256 mismatch")
        part.replace(out)
        UPDATE.update(state="ready", pct=100, file=str(out), err="")
    except Exception as e:
        log_error("update download")
        try:
            part.unlink()
        except Exception:
            pass
        UPDATE.update(state="error", pct=0, file="", err=str(e)[:120])


def update_start():
    with _UPD_LOCK:
        if not update_can_install() or UPDATE["state"] in ("downloading", "ready", "installing"):
            return
        UPDATE.update(state="downloading", pct=0, err="")
    threading.Thread(target=update_download, daemon=True, name="update_download").start()


def update_install():
    """데바로그가 완전히 꺼질 때까지 기다렸다가 설치파일을 조용히 실행하는 작은 PowerShell 을 띄우고 끝냄.
    설치파일은 /UPDATE 가 붙으면 설치 뒤 데바로그를 다시 켬 (installer.iss [Run]). 기록·설정은 exe 옆이라 그대로."""
    import base64
    f = UPDATE.get("file") or ""
    if UPDATE["state"] != "ready" or not f or not Path(f).is_file():
        return False
    pids = ",".join(str(p) for p in {os.getpid(), os.getppid()} if p and p > 4)   # exe 는 껍데기(부모)도 같이 끝나야 파일이 풀림
    q = f.replace("'", "''")
    script = (f"Wait-Process -Id {pids} -Timeout 60 -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 800; "
              f"Start-Process -FilePath '{q}' -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/UPDATE'")
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    # exe 가 물려준 설정을 지워야 새로 켜진 데바로그가 옛 임시 폴더를 찾지 않음
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
                         creationflags=0x08000000 | 0x00000200, close_fds=True, env=env)   # 창 없음 · 따로 돌기
    except Exception:
        log_error("update install")
        UPDATE.update(state="error", err="설치를 시작하지 못했어요")
        return False
    UPDATE["state"] = "installing"
    threading.Timer(0.6, hard_exit).start()       # 화면이 "설치 중" 을 받을 시간을 조금 주고 끔
    return True


LOG_CAP = 2_000_000                    # 로그 파일 2MB 넘으면 뒤쪽(최근)만 남김


def append_capped(path, text, cap=LOG_CAP):
    """로그 한 줄 추가. 파일이 cap 을 넘으면 뒤쪽 1/4 만 남기고 (줄 단위로) 이어 씀"""
    try:
        if path.exists() and path.stat().st_size > cap:
            raw = path.read_bytes()[-cap // 4:]
            nl = raw.find(b"\n")
            path.write_bytes(raw[nl + 1:] if nl >= 0 else b"")
        if _kt.is_enc(path):                         # .dat = 줄마다 숨김
            text = "".join(_kt.out_line(path, ln) + "\n" for ln in text.split("\n") if ln.strip())
        with path.open("a", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass
ODE_LOG = TD / f"ode_log{EXTL}"      # 오드 기록: 오드 에너지 획득(물질 변환·상점 구매 등), 오드 충전·큐브 사용
ODE_ENERGY_RANGE = range(562000200, 562000300)         # 아직 모르는 오드 에너지 번호도 기록해 두려고 넓게 봄

# ======================= 게임 데이터 (시즌마다 바뀌는 값) =======================
# game_data.json (exe·스크립트 옆) 에서 읽음. 없으면 아래 기본값으로 만들어 둠. 파일을 고치면 몇 초 안에 다시 읽음.
# 새 시즌: 이 파일만 고치거나 사용자에게 이 파일만 보내면 됨 (exe 다시 만들 필요 없음)
GAME_DATA_FILE = TD / f"game_data{EXT}"
GAME_DATA_DEFAULT = {
    "_설명": "숙제관리가 쓰는 게임 값. 고치면 몇 초 안에 반영돼요. 새로 발견한 패스·오드 에너지는 프로그램이 자동으로 추가해요 (auto: true).",
    "devapass": [   # 데바패스: 번호, 이름, 주간 경험치 획득 제한(cap, 모르면 null), 끝나는 시각(한국, 모르면 \"\")
        {"id": 10051, "name": "빛의 유산", "cap": 50000, "end": "2027-03-03 05:00"},
        {"id": 10053, "name": "운명의 수신을 찾아", "cap": 15000, "end": "2026-12-02 05:00"},
        {"id": 10054, "name": "검은 달의 축복", "cap": 10000, "end": "2026-12-09 05:00"},
        {"id": 10055, "name": "검은 달의 은총", "cap": 10000, "end": "2026-12-09 05:00"},
    ],
    "season_points": {"currency": 210000500, "max": 11000, "name": "시즌미션 점수"},
    "ode_energy": [   # 오드 에너지 아이템: 번호, 이름, 충전량. amount 0 = 확인 필요
        {"id": 562000220, "name": "오드 에너지 (각인)", "amount": 40, "note": "가방, 구매·물질 변환"},
        {"id": 562000221, "name": "작은 오드 에너지 (각인)", "amount": 10, "note": "가방, 우편 — 툴팁 확인 (기간제)"},
        {"id": 562000223, "name": "보은의 작은 오드 에너지 (각인)", "amount": 10, "note": "창고 가능, 툴팁 확인"},
        {"id": 562000224, "name": "오드 에너지 (각인)", "amount": 40, "note": "창고 가능, 툴팁 확인"},
        # 2026-12-23 새 시즌부터 번호가 바뀜 (충전량은 받은 개수와 '오드 충전' 기록이 딱 맞는 것으로 확인)
        {"id": 562000206, "name": "오드 에너지 (각인)", "amount": 40, "note": "새 시즌 구매·물질 변환 (옛 220), 8개 = 320 충전으로 확인"},
        {"id": 562000207, "name": "작은 오드 에너지 (각인)", "amount": 10, "note": "새 시즌 우편·보상 (옛 221), 2개 = 20 충전으로 확인"},
        {"id": 562000218, "name": "오드 에너지 (각인)", "amount": 40, "note": "우편·보상, 38개 = 1520 충전으로 확인"},
        {"id": 562000217, "name": "보은의 작은 오드 에너지 (각인)", "amount": 10, "note": "새싹 뱃지 데바와 함께하고 받음, 창고 28개 = 280 과 툴팁으로 확인"},
        # not_ode = 번호대만 같고 오드 에너지가 아닌 아이템 (일반 상점 아이템으로 셈)
        {"id": 562000208, "name": "미지의 틈새 도전권 (오드 아님)", "amount": 0, "not_ode": True},
        {"id": 562000205, "name": "오드 아님 (각성전 충전권?)", "amount": 0, "not_ode": True},
    ],
    "shop_items": [{"id": 532760001, "name": "부활의 정령석"},
                   {"id": 562000208, "name": "미지의 틈새 도전권"},
                   {"id": 632700019, "name": "즉시 완료권: 미지의 틈새"},
                   {"id": 632700020, "name": "즉시 완료권: 악몽"},
                   {"id": 632700021, "name": "즉시 완료권: 각성전"}],
    "weekly": [   # 주간 체크 기본 항목 (auto = 패킷으로 자동으로 세는 것)
        {"id": "ode_conv", "name": "오드 에너지 물질 변환", "max": 4, "scope": "char", "auto": "conv"},
        {"id": "ode_buy", "name": "오드 에너지 구매 (캐릭터)", "max": 4, "scope": "char", "auto": "buy"},
        {"id": "ode_buy_server", "name": "오드 에너지 구매 (서버)", "max": 16, "scope": "server", "auto": "buy_server"},
        {"id": "ode_conv_server", "name": "오드 에너지 물질 변환 (서버)", "max": 16, "scope": "server", "auto": "conv_server"},
        {"id": "revive_buy", "name": "부활의 정령석 구매", "max": 7, "scope": "char", "auto": "item:532760001"},
        # 서버 칸 + item: = 모든 캐릭터의 이번 주 구매 수를 더함
        {"id": "rift_ticket", "name": "일던 티켓", "max": 21, "scope": "server", "auto": "item:562000208"},
        {"id": "rift_instant", "name": "일던 즉완", "max": 21, "scope": "server", "auto": "item:632700019"},
        {"id": "nightmare_instant", "name": "악몽 즉완", "max": 14, "scope": "server", "auto": "item:632700020"},
        {"id": "awakening_instant", "name": "각성 즉완", "max": 8, "scope": "server", "auto": "item:632700021"},
    ],
    # 리셋 전 빨간 표시: 수요일 05:00 에 초기화되는 숙제 칸 (남아 있으면 리셋 전에 빨갛게)
    #   rudra 루드라 · erosionPurification 침식 · muspelChalice 무스펠 · lament 비탄 · erakus 에라쿠스 · awakeningBattle 각성전 · nightmare 악몽
    "weekly_homework": ["rudra", "erosionPurification", "muspelChalice", "lament", "erakus", "awakeningBattle"],
    # 새 버전에서 위 목록에 추가한 숙제 (예전 파일에도 한 번만 붙여 줌)
    "weekly_homework_added": ["erakus"],
}
GAME_DATA = {}            # 지금 쓰는 값 (파일에서 읽은 것)
_gd_lock = threading.RLock()
_gd_mtime = None
# 아래 값들은 game_data() 가 파일을 읽을 때마다 다시 채움 (다른 코드는 이 이름 그대로 씀)
ODE_ENERGY = {}           # 아이템 번호 → (이름, 충전량)
SHOP_ITEMS = {}           # 아이템 번호 → 이름
DEVAPASS = {}             # 패스 번호 → (이름, 주간 제한 또는 None, 끝나는 시각)
SEASON_POINT_ID, SEASON_POINT_MAX, SEASON_POINT_NAME = 210000500, 11000, "시즌미션 점수"
WEEKLY_BUILTIN = []
NOT_ODE = set()           # 오드 에너지 번호대지만 오드 에너지가 아닌 아이템 (ode_energy 의 not_ode)


def is_ode(tpl):
    return tpl in ODE_ENERGY_RANGE and tpl not in NOT_ODE


def _gd_apply(g):
    global GAME_DATA, ODE_ENERGY, SHOP_ITEMS, DEVAPASS, SEASON_POINT_ID, SEASON_POINT_MAX, SEASON_POINT_NAME, WEEKLY_BUILTIN, NOT_ODE
    missing = [k for k in GAME_DATA_DEFAULT if k not in g]
    for k in missing:                               # 새 버전에서 생긴 칸은 기본값으로 채움
        g[k] = json.loads(json.dumps(GAME_DATA_DEFAULT[k]))
    for k in ("ode_energy", "shop_items", "weekly"):   # 새 버전에서 생긴 기본 항목도 (번호·id 가 없을 때만) 채움
        have = {e.get("id") for e in g[k]}
        add = [json.loads(json.dumps(e)) for e in GAME_DATA_DEFAULT[k] if e["id"] not in have]
        if add:
            g[k] += add
            missing.append(k)
    if "weekly_homework_added" in missing:           # 예전 파일: 새로 생긴 주간 숙제(에라쿠스)를 리셋 전 표시 목록에 한 번 붙임
        for k in GAME_DATA_DEFAULT["weekly_homework_added"]:
            if isinstance(g.get("weekly_homework"), list) and k not in g["weekly_homework"]:
                g["weekly_homework"].append(k)
    for e in g["ode_energy"]:                       # 오드 아님으로 확인된 번호는 기존 파일에도 표시
        de = next((x for x in GAME_DATA_DEFAULT["ode_energy"] if x["id"] == e.get("id") and x.get("not_ode")), None)
        if de and not e.get("not_ode"):
            e.update(name=de["name"], not_ode=True)
            missing.append("ode_energy")
    for e in g["ode_energy"]:                       # '확인 필요'(충전량 0)로 자동 추가됐던 번호: 이제 아는 값이면 채움 (직접 적은 값은 안 건드림)
        de = next((x for x in GAME_DATA_DEFAULT["ode_energy"] if x["id"] == e.get("id") and x.get("amount")), None)
        if de and e.get("auto") and not e.get("amount") and not e.get("not_ode"):
            e.update(name=de["name"], amount=de["amount"], note=de["note"])
            missing.append("ode_energy")
    GAME_DATA = g
    ODE_ENERGY = {int(e["id"]): (e.get("name") or str(e["id"]), int(e.get("amount") or 0)) for e in g["ode_energy"]}
    NOT_ODE = {int(e["id"]) for e in g["ode_energy"] if e.get("not_ode")}
    SHOP_ITEMS = {int(e["id"]): e.get("name") or str(e["id"]) for e in g["shop_items"]}
    DEVAPASS = {int(e["id"]): (e.get("name") or str(e["id"]), e.get("cap"), e.get("end") or "") for e in g["devapass"]}
    sp = g["season_points"]
    SEASON_POINT_ID, SEASON_POINT_MAX = int(sp.get("currency", 210000500)), int(sp.get("max", 11000))
    SEASON_POINT_NAME = sp.get("name") or "시즌미션 점수"
    WEEKLY_BUILTIN = [dict(i) for i in g["weekly"]]
    return bool(missing)


def game_data(force=False):
    """game_data.json 을 (바뀌었으면) 다시 읽음. 없으면 exe 안의 기본 파일이나 기본값으로 만들어 둠"""
    global _gd_mtime
    with _gd_lock:
        try:
            if not GAME_DATA_FILE.exists():
                src = RES / "game_data.json"
                g = json.loads(src.read_text(encoding="utf-8")) if FROZEN and src.exists() else json.loads(json.dumps(GAME_DATA_DEFAULT))
                _gd_apply(g)
                game_data_save()
                return GAME_DATA
            m = GAME_DATA_FILE.stat().st_mtime
            if force or m != _gd_mtime or not GAME_DATA:
                _gd_mtime = m
                if _gd_apply(_kt.read_json(GAME_DATA_FILE)):
                    game_data_save()                # 새로 생긴 칸을 파일에도 적어 둠 (사용자가 고칠 수 있게)
        except Exception as e:                       # 파일이 깨졌으면 이전 값(처음이면 기본값)을 계속 씀
            dlog("game_data error", repr(e))
            if not GAME_DATA:
                _gd_apply(json.loads(json.dumps(GAME_DATA_DEFAULT)))
        return GAME_DATA


def game_data_save():
    global _gd_mtime
    with _gd_lock:
        try:
            save_json(GAME_DATA_FILE, GAME_DATA, indent=1)
            _gd_mtime = GAME_DATA_FILE.stat().st_mtime
            _gd_apply(GAME_DATA)
        except Exception as e:
            dlog("game_data save error", repr(e))


def game_data_learn(kind, key, entry):
    """처음 보는 패스·오드 에너지를 파일에 추가 (auto: true). 이미 있으면 그대로"""
    with _gd_lock:
        game_data()
        lst = GAME_DATA.setdefault(kind, [])
        if any(int(e.get("id", 0)) == key for e in lst):
            return False
        lst.append(dict(entry, id=key, auto=True, found=time.strftime("%Y-%m-%d %H:%M", kst())))
        game_data_save()
        dlog("game_data learned", kind, key)
        return True


def kina_module():
    """키나 기록 모듈. exe 에서는 기록·규칙 파일을 exe 옆에 두고, 처음엔 들어 있는 규칙을 복사"""
    import kina_track as kt
    if FROZEN and not getattr(kt, "_exe_ready", False):
        kt.LEDGER, kt.RULES, kt.ASKED = HERE / f"kina_ledger{EXTL}", HERE / f"kina_rules{EXT}", HERE / f"kina_asked{EXT}"
        kt.WATCH_FILE = HERE / f"확인필요_아이템{EXT}"
        kt.CRAFT = HERE / f"craft_items{EXT}"
        merge_bundled_rules(kt)
        kt._exe_ready = True
    return kt


def merge_bundled_rules(kt):
    """exe 안에 든 키나 분류 규칙(새 exe 일수록 많음) + exe 옆 규칙(사용자가 직접 붙인 이름) → 합쳐서 exe 옆에 저장.
    서명 이름은 사용자 것이 이기고, 패킷 규칙은 같은 조건이면 사용자 것 하나만 남김"""
    try:
        bundled = json.loads((RES / "kina_rules.json").read_text(encoding="utf-8"))
    except Exception:
        return
    try:
        mine = kt.read_json(kt.RULES) if kt.RULES.exists() else {}
    except Exception:
        log_error("kina rules read")
        return                                   # 읽을 수 없으면 건드리지 않음 (사용자 규칙을 덮어쓰지 않게)
    out = {k: v for k, v in bundled.items() if k not in ("sig", "has")}
    out.update({k: v for k, v in mine.items() if k not in ("sig", "has")})
    out["sig"] = {**(bundled.get("sig") or {}), **(mine.get("sig") or {})}
    rkey = lambda h: (tuple(h.get("any") or ()), tuple(h.get("all") or ()), h.get("cur", ""), h.get("dir", ""))
    mine_has = list(mine.get("has") or [])
    taken = {rkey(h) for h in mine_has}
    out["has"] = [h for h in (bundled.get("has") or []) if rkey(h) not in taken] + mine_has
    if out != mine:
        try:
            save_json(kt.RULES, out, indent=1)
        except Exception:
            log_error("kina rules merge")


def dungeon_module():
    """던전 클리어 시간 기록 모듈 (아이온랩 dungeon_track.py). exe 에서는 기록을 exe 옆에, 던전 이름은 exe 안 파일에서"""
    import dungeon_track as dt
    if FROZEN and not getattr(dt, "_exe_ready", False):
        dt.RUNS, dt.RAW = HERE / f"dungeon_runs{EXTL}", HERE / f"dungeon_raw{EXTL}"
        for f in (HERE / "dungeon_names.json", RES / "dungeon_names.json"):
            try:
                dt.NAMES = json.loads(f.read_text(encoding="utf-8"))
                break
            except Exception:
                continue
        dt._exe_ready = True
    return dt


_lab_chk = [0.0, False]


def lab_running():
    """아이온랩이 켜져 있나 (아이온랩이 만드는 이름 있는 뮤텍스로 확인, 5초 캐시)"""
    now = time.time()
    if now - _lab_chk[0] > 5:
        ok = False
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenMutexW(0x00100000, False, "Local\\aion_lab_running")   # SYNCHRONIZE
            if h:
                ok = True
                k32.CloseHandle(h)
        except Exception:
            pass
        if ok:                                   # 켜져 있어도 패킷을 2분 넘게 못 받고 멈춰 있으면 → 데바로그가 대신 기록 (12-16)
            try:
                hb = float((LD / "lab_heartbeat.txt").read_text(encoding="utf-8"))
                ok = now - hb < 120
            except (OSError, ValueError):
                pass                             # 표시 파일이 없는 예전 아이온랩 → 켜져 있는 걸로
        _lab_chk[:] = [now, ok]
    return _lab_chk[1]


class _KinaHost:
    """kina_track 이 아이온랩에게 묻는 것들의 대역 (exe 혼자 돌 때)"""
    def __init__(self, sniffer):
        self.sn = sniffer
        self.item_names = {}

        class _Q:
            def put(self, _):              # 스샷 요청 창은 exe 에 없음 → 무시
                pass
        self.q = _Q()

    @property
    def char(self):
        return self.sn.cur or ""

    def event(self, *a, **k):              # 아이온랩 사건 기록 대신 (던전 클리어 알림 등) → exe 에선 무시
        pass
SERVER_NAMES = {1001: "시엘", 1002: "네자칸", 1003: "바이젤", 1004: "카이시넬", 1005: "유스티엘", 1006: "아리엘", 1007: "프레기온", 1008: "메스람타에다", 1009: "히타니에", 1010: "나니아", 1011: "타하바타", 1012: "루터스", 1013: "페르노스", 1014: "다미누", 1015: "카사카", 1016: "바카르마", 1017: "챈가룽", 1018: "코치룽", 1019: "이슈타르", 1020: "티아마트", 1021: "포에타", 1022: "베르테론", 1023: "나트하라", 1024: "탈리스라", 1025: "주미온", 1026: "나히드", 1027: "아사르", 1028: "칼리드", 1029: "라세이스", 1030: "페리온", 1031: "드라마타", 1032: "레다", 1033: "아울도르", 1034: "바크론", 1035: "나룬", 1036: "가르투아", 1037: "클로리스", 1038: "이오네", 1039: "테이나", 1040: "디모네스", 1041: "바고트", 1042: "아테론", 1043: "루틸리스", 1044: "실리아토르", 1045: "이드리스", 1046: "사티아", 1047: "에스티안", 1048: "라후", 1049: "라누만", 1050: "히브란", 1051: "우라훔", 1052: "라크슈미", 1053: "타몬", 1054: "티에", 1055: "두두리", 1056: "데르코스", 1057: "둔둔몽", 1058: "홀리아울", 2001: "이스라펠", 2002: "지켈", 2003: "트리니엘", 2004: "루미엘", 2005: "마르쿠탄", 2006: "아스펠", 2007: "에레슈키갈", 2008: "브리트라", 2009: "네몬", 2010: "하달", 2011: "루드라", 2012: "울고른", 2013: "무닌", 2014: "오다르", 2015: "젠카카", 2016: "크로메데", 2017: "콰이링", 2018: "바바룽", 2019: "파프니르", 2020: "인드나흐", 2021: "이스할겐", 2022: "알트가르드", 2023: "아그니타", 2024: "아티엘", 2025: "발데마르", 2026: "라그타", 2027: "게로드", 2028: "우르드", 2029: "에코", 2030: "지젤", 2031: "카샤파", 2032: "스토프", 2033: "베르크", 2034: "누아쿰", 2035: "그리실라", 2036: "산트라스", 2037: "루벤", 2038: "휴고", 2039: "크라키", 2040: "히스탄", 2041: "라트만", 2042: "시게베르트", 2043: "나즈문", 2044: "겔코스", 2045: "파톤", 2046: "펠레이르", 2047: "엘비다", 2048: "케투", 2049: "파이디온", 2050: "노툰", 2051: "무르트", 2052: "로탄", 2053: "쿠하푸", 2054: "두안카", 2055: "브로크", 2056: "왈터", 2057: "푸라킨", 2058: "이그누스"}

KINA, BOUND, STONE, ABYSS = 930100031, 930100001, 930100023, 930100003
CURRENCY = {KINA: "kina", BOUND: "bound", STONE: "stone", ABYSS: "abyss"}
ODE = 60000001
TASKS = [  # (숙제 번호, 화면 이름)  ← 이름이 틀리면 여기만 고치면 됨
    (90000004, "침식"),
    (90000006, "무스펠"),
    (90000002, "루드라"),
    (90000008, "비탄"),    # 비탄의 설원 (궁성 캐릭터 미클리어 = 1 로 확인)
]
AWAKEN = 80000001      # 각성전: 계정 공용 횟수 (4: 남은 횟수, 8: 추가 횟수) → 캐릭터 줄이 아니라 맨 위에 하나만
AWAKEN_MAX = 9
# 0x3633 직업 번호: 직업마다 4칸씩, 그 안에서 +1 = 남자, +2 = 여자 (남자 검성=5, 여자 검성=6 으로 확인)
#   검성 5·6, 수호성 10, 궁성 14, 살성 18, 마도성 26, 정령성 22, 치유성 30, 호법성 33, 권성 46 확인 → (번호-1)//4 = 직업 순번
JOB_ORDER = {1: "검성", 2: "수호성", 3: "궁성", 4: "살성", 5: "정령성", 6: "마도성", 7: "치유성",
             8: "호법성", 11: "권성"}         # 9·10 은 아직 모름


class _Jobs(dict):
    def get(self, code, default=None):
        try:
            return JOB_ORDER.get((int(code) - 1) // 4, default)
        except Exception:
            return default


JOBS = _Jobs()


def varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return v, i


def parse_task_entries(b, start, strict=True):
    """[u8 마스크][u32 번호] + 마스크 비트 1·2 = 8바이트 값, 4·8 = varint → {번호: {비트: 값}}
    (패킷 앞부분 0x610B 는 8바이트 머리 뒤부터 끝까지 이 형식)"""
    out, i = {}, start
    while i + 5 <= len(b):
        m = b[i]
        tid = int.from_bytes(b[i + 1:i + 5], "little")
        if m & 0xF0 or (strict and not tid):
            break
        i += 5
        f = {}
        try:
            for bit in (1, 2):
                if m & bit:
                    f[bit] = int.from_bytes(b[i:i + 8], "little")
                    i += 8
            for bit in (4, 8):
                if m & bit:
                    v, i = varint(b, i)
                    f[bit] = v
        except IndexError:
            break
        out[tid] = f
    return out, i


def parse_tasks_full(b, info=None):
    """0x610B 숙제 목록 전체. 보통은 8바이트 머리 뒤부터 끝까지 한 번에 읽힘.
    다른 PC 처럼 한 번에 안 읽히면(머리 길이가 다르거나 처음 보는 항목) → 시작 위치를 여러 개 시도,
    그래도 안 되면 '실패하기 전까지 읽은 앞쪽(악몽 4 등)' + '오드부터 읽은 뒤쪽' 을 합침.
    info(dict) 를 주면 어떻게 읽었는지 적어 줌 (exact / start / merged)"""
    info = info if info is not None else {}
    ent, end = parse_task_entries(b, 8)
    if end == len(b) and ODE in ent:
        info.update(exact=True, start=8)
        return ent
    for st in range(0, min(len(b), 24)):        # 머리 길이가 다른 경우
        e2, end2 = parse_task_entries(b, st)
        if end2 == len(b) and ODE in e2 and len(e2) >= 3:
            info.update(exact=True, start=st)
            return e2
    info.update(exact=False, start=8, stop=end)
    st = find_task_start(b)                      # 예전 방식(오드부터)
    tail = parse_task_entries(b, st)[0] if st >= 0 else {}
    head = {k: v for k, v in ent.items() if k not in tail and 0 < k < 0x7FFFFFFF}
    info["merged"] = len(head)
    return {**head, **tail}


def find_task_start(b):
    """숙제 항목이 시작하는 위치 (첫 항목 = 오드 60000001)"""
    k = b.find(ODE.to_bytes(4, "little"))
    return k - 1 if k > 0 else -1


# ======================= 데이터 =======================
SAVE_DELAY = 1.0          # 저장 모아 쓰기: save() 는 '바뀜' 표시만, 1초 뒤 한 번에 파일로 (패킷마다 통째로 쓰던 것)
STORES = []              # 끌 때·초기화 때 바로 저장하려고 기억


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.dirty = False
        self.timer = None
        STORES.append(self)
        self.d = {"chars": {}, "warehouse": None,
                  "flow": {"kina": [0, 0], "bound": [0, 0]},   # [수익, 지출]
                  "flow_since": time.strftime("%Y-%m-%d %H:%M", kst())}
        self.load_error = ""                             # 화면 맨 위에 보여 줄 안내 (기록 파일을 못 읽었을 때)
        self.load_failed = False                         # True = 원본 보관도 실패 → 원본을 덮지 않게 저장 안 함
        if DATA.exists():
            try:
                self.d.update(_kt.read_json(DATA))
            except Exception:
                # 깨진 파일을 빈 데이터로 덮어쓰면 기록이 다 사라짐 → 원본을 따로 보관하고 화면에 알림
                log_error("tasks_data load")
                keep = DATA.with_name(f"tasks_data.broken_{time.strftime('%Y%m%d_%H%M%S', kst())}{DATA.suffix}")
                try:
                    shutil.copy2(DATA, keep)
                    self.load_error = (f"숙제 기록 파일을 읽지 못해서 새로 시작했어요. 원본은 {keep.name} 로 보관했어요 "
                                       "(백업 폴더의 날짜별 zip 에서도 되살릴 수 있어요)")
                except Exception:
                    log_error("tasks_data keep broken")
                    self.load_failed = True
                    self.load_error = ("숙제 기록 파일을 읽지 못했어요. 원본을 지키려고 이번에는 저장하지 않아요. "
                                       f"프로그램을 끄고 {DATA.name} 을 확인해 주세요")

        # 회랑 기록 처음 만들기: 이미 회랑 이용 시간을 받아 둔 캐릭터는 "이번 전쟁에 지급받음"으로
        got = [c for c in self.d["chars"].values()
               if not c.get("corr_grant_ts") and any((c.get("tasks", {}).get(str(i)) or {}).get("1")
                                                      for i in range(10000001, 10000013))]
        for c in got:
            c["corr_grant_ts"] = c.get("tasks_ts") or time.time()
        if got and not self.d.get("corr_period"):
            self.d["corr_period"] = min(c["corr_grant_ts"] for c in got)

        # 같은 캐릭터가 두 번 저장된 것 정리 (예: 서버 이름을 몰라 "캐릭터이름[ed03]" 으로 저장된 옛 기록)
        best = {}
        for k, c in list(self.d["chars"].items()):
            ident = (c.get("name"), c.get("server_id"))
            if not ident[0] or not ident[1]:
                continue
            if ident in best:
                other = best[ident]
                newer = k if (c.get("seen") or "") > (self.d["chars"][other].get("seen") or "") else other
                older = other if newer == k else k
                self.d["chars"].pop(older, None)
                best[ident] = newer
            else:
                best[ident] = k

        self.migrate_accounts()

    def save(self):
        """바뀜 표시만 하고 1초 뒤 한 번에 저장 (그 사이 바뀐 것은 같이 써짐)"""
        if RESETTING or getattr(self, "load_failed", False):
            return
        with self.lock:
            self.dirty = True
            if self.timer is None:
                self.timer = threading.Timer(SAVE_DELAY, self.flush)
                self.timer.daemon = True
                self.timer.start()

    def flush(self):
        """지금 바로 저장 (바뀐 게 있을 때만). 끌 때·초기화 전에 부름"""
        with self.lock:
            self.timer = None
            if not self.dirty:
                return
            self.dirty = False
        if RESETTING:                                    # 초기화 중에는 저장 안 함
            return
        if getattr(self, "load_failed", False):          # 기록 파일을 못 읽은 상태 → 원본을 덮지 않음 (화면에 안내)
            return
        with self.lock:
            # 다른 스레드(패킷·화면 요청)가 저장 도중 값을 바꾸면 "dictionary changed size" 로 저장이 실패했음
            # → 먼저 한 번에 복사(C 로 도는 json.dumps 는 중간에 다른 스레드가 끼어들지 않음)한 뒤 그 복사본을 씀
            for i in range(3):
                try:
                    snap = json.loads(json.dumps(self.d, ensure_ascii=False))
                    break
                except RuntimeError:
                    time.sleep(0.02 * (i + 1))
            else:
                log_error("tasks save snapshot")
                snap = None
            ok = False
            if snap is not None:
                try:                                     # 쓰는 동안 잠가 둠 → 끌 때 flush_all 이 쓰기가 끝날 때까지 기다림
                    save_json(DATA, snap, indent=1)
                    ok = True
                except Exception:
                    log_error("tasks save")
        if not ok:
            self.save()                                  # 이번엔 못 씀 → 1초 뒤 다시

    def char(self, key):
        return self.d["chars"].setdefault(key, {"tasks": {}})

    # ---- 계정 (창고 공유 단위) ----
    # d["accounts"] = {id: {"name", "wh": [창고 아이템 uid], "warehouse": 창고 키나, "ode_wh": 창고 오드, "server", "server_id"}}
    # 계정 = 게임 계정 × 서버 (창고가 서버마다 따로라서 — 사용자 확인 2026-12-08). 서버가 다르면 다른 칸.
    # 캐릭터 c["account"] = id, c["account_manual"] = 설정에서 직접 정했으면 True (자동 분류가 안 바꿈)
    def migrate_accounts(self):
        d = self.d
        if "accounts" not in d:                 # 예전(계정 하나) 기록 → 계정 a1 로 옮김
            d["accounts"] = {"a1": {"name": d.get("server_memo") or "본계정", "wh": [],
                                    "warehouse": d.get("warehouse"), "ode_wh": d.get("ode_wh")}}
        for c in d["chars"].values():
            if c.get("account") not in d["accounts"]:
                c["account"] = next(iter(d["accounts"]))
        from collections import Counter
        for aid, a in d["accounts"].items():         # 예전 계정에 서버가 없으면 그 계정 캐릭터가 제일 많은 서버로
            if not a.get("server_id"):
                sids = Counter(c.get("server_id") for c in d["chars"].values()
                               if c.get("account") == aid and c.get("server_id"))
                if sids:
                    a["server_id"] = sids.most_common(1)[0][0]
                    a["server"] = next(c.get("server") for c in d["chars"].values()
                                       if c.get("server_id") == a["server_id"])
        for k in list(d["chars"]):                   # 다른 서버 캐릭터가 섞여 있으면 그 서버 계정으로 옮김
            self.fit_server(k)
        self.drop_empty_accounts()

    def fit_server(self, key):
        """캐릭터 서버와 계정 서버가 다르면 → 같은 이름의 그 서버 계정(없으면 새로 만듦)으로 옮김"""
        c = self.d["chars"].get(key)
        sid = c and c.get("server_id")
        if not sid:
            return
        accs = self.d["accounts"]
        a = accs.get(c.get("account"))
        if a is not None and a.get("server_id") in (None, 0, sid):
            if not a.get("server_id"):
                a["server_id"], a["server"] = sid, c.get("server")
            return
        name = (a or {}).get("name")
        same = [aid for aid, x in accs.items() if x.get("server_id") == sid]
        pick = next((aid for aid in same if accs[aid].get("name") == name), None) or (same[0] if len(same) == 1 else None)
        if pick is None:
            pick = self.new_account(name, c.get("server"), sid)
        c["account"] = pick
        c.pop("account_manual", None)
        dlog("account server", key, pick)

    def new_account(self, name=None, server=None, server_id=None):
        accs = self.d["accounts"]
        n = 1
        while f"a{n}" in accs:
            n += 1
        accs[f"a{n}"] = {"name": name or f"계정 {n}", "wh": [], "warehouse": None, "ode_wh": None,
                         "server": server, "server_id": server_id}
        return f"a{n}"

    def acc(self, key):
        """캐릭터가 속한 계정 dict"""
        c = self.char(key)
        if c.get("account") not in self.d["accounts"]:
            c["account"] = next(iter(self.d["accounts"]), None) or self.new_account()
        return self.d["accounts"][c["account"]]

    def drop_empty_accounts(self):
        used = {c.get("account") for c in self.d["chars"].values()}
        for aid in [a for a in self.d["accounts"] if a not in used]:
            if len(self.d["accounts"]) > 1:
                del self.d["accounts"][aid]

    def assign_account(self, key, items):
        """접속 때 창고 내용물로 계정 판단: 기존 계정 창고와 60% 넘게 겹치면 그 계정, 아니면 새 계정.
        items = ["아이템번호:수량", ...] (같은 게 여러 칸이면 여러 번). 창고 아이템 uid 는 접속마다 바뀌어서 못 씀
        (녹화 9개 확인: 같은 계정끼리 uid 겹침 0%, 내용물 겹침 87~100%)."""
        from collections import Counter
        items = Counter(items)
        if sum(items.values()) < 5:              # 창고가 거의 비면 판단 못 함 → 그대로
            return
        c = self.char(key)
        sid = c.get("server_id")
        accs = {aid: a for aid, a in self.d["accounts"].items()       # 같은 서버 계정끼리만 비교
                if a.get("server_id") in (None, 0, sid)}
        cur = c.get("account")

        def overlap(a):
            w = Counter(a.get("wh") or [])
            return sum((items & w).values()) / max(1, min(sum(items.values()), sum(w.values()))) if w else 0.0
        if c.get("account_manual") and cur in accs:
            target = cur
        else:
            best, best_id = max(((overlap(a), aid) for aid, a in accs.items()), default=(0.0, None))
            if best >= 0.6:
                target = best_id
            elif cur in accs and not accs[cur].get("wh"):
                target = cur                      # 처음 창고를 채우는 계정 (예전 기록에서 옮긴 계정)
            else:
                target = self.new_account(None, c.get("server"), sid)
                accs = self.d["accounts"]
                dlog("new account", key, target)
        if cur != target:
            dlog("account", key, cur, "->", target)
            c["account"] = target
        a = self.d["accounts"][target]
        a["wh"] = sorted(items.elements())[:3000]
        a["server"] = c.get("server") or a.get("server")
        a["server_id"] = sid or a.get("server_id")
        self.drop_empty_accounts()


def item_records(body):
    """본문 안 아이템 기록들 → [(uid, 아이템 번호, 수량, 칸)] (재화 외 아이템도)"""
    out, i, n = [], 8, len(body)
    while i + 13 <= n:
        if body[i - 1] == 0:
            tpl = int.from_bytes(body[i:i + 4], "little")
            if 100_000_000 <= tpl < 0x40000000:
                cnt = int.from_bytes(body[i + 4:i + 12], "little")
                cont = body[i + 12]
                if cont in (1, 2) and 0 <= cnt < 10 ** 13:
                    out.append((body[i - 8:i - 1].hex(), tpl, cnt, cont))
                    i += 13
                    continue
        i += 1
    return out


# ======================= 패킷 =======================
class Sniffer(GameCapture):
    def __init__(self, store, notify):
        self.s = store
        self.notify = notify          # 화면 갱신 요청
        self.cur = None               # 지금 접속한 캐릭터 키 "이름[서버]"
        self.streams = {}
        self.stacks = None            # 재화 묶음 {uid: (아이템 번호, 수량, 칸)} — 접속 때 인벤토리로 채움
        self.kina = None              # 키나 사용처 기록 (아이온랩이 켜져 있으면 아이온랩이 기록)
        self.recent_ops = []          # 최근 패킷 [(시각, 번호)] — 오드 에너지가 어디서 왔는지(변환·구매) 판단
        self.ode_items = {}           # 오드 에너지 묶음 {uid: 수량}
        self.pending = {}             # 접속할 때 0x3633(누구인지)보다 먼저 오는 숙제·인벤토리 패킷 보관
        # 게임 중에 숙제관리를 다시 켜면 다음 접속 전까지 누구인지 몰라서 숙제 변화(악몽 등)를 버렸음
        # → 마지막 접속 캐릭터(12시간 안)로 이어서 기록. 다음 접속 패킷이 오면 그걸로 바뀜
        last, ts = store.d.get("last_cur"), store.d.get("last_cur_ts") or 0
        if last in store.d["chars"] and time.time() - ts < 12 * 3600:
            self.cur = last

    def server_name(self, sid):
        try:
            st = json.loads((LD / "settings.json").read_text(encoding="utf-8"))
            got = st.get("server_map", {}).get(sid)
            if got:
                return got
        except Exception:
            pass
        try:                                 # 서버 2바이트(리틀 엔디언) = 서버 번호 → 이름
            return SERVER_NAMES.get(int.from_bytes(bytes.fromhex(sid), "little")) or sid
        except Exception:
            return sid

    # ---- 패킷별 처리 ----
    def on_login(self, body):
        _, k = cw.read_varint(body, 0)
        p = k + 5
        ln, k = cw.read_varint(body, p)
        p += k
        if not (0 < ln <= 72):
            return
        name = body[p:p + ln].decode("utf-8")
        sid = body[p + ln:p + ln + 2].hex()
        job = int.from_bytes(body[p + ln + 2:p + ln + 6], "little")
        key = f"{name}[{self.server_name(sid)}]"
        if key != self.cur:
            dlog("login", key, job, "from", self.cur)   # 캐릭터가 바뀐 접속만 기록 (엉뚱한 캐릭터로 잡히는 원인 확인용)
        self.cur = key
        c = self.s.char(key)
        c["name"], c["server"], c["job_code"] = name, self.server_name(sid), job
        c["server_id"] = int.from_bytes(bytes.fromhex(sid), "little") if len(sid) == 4 else 0
        c["seen_ts"] = time.time()
        self.s.fit_server(key)                       # 다른 서버 캐릭터 → 그 서버 칸(계정)으로
        self.s.drop_empty_accounts()
        c["job"] = JOBS.get(job, c.get("job"))
        try:                                        # G HUB 프로필을 직업별로 자동 전환 (프로필 이름에 직업명) — ghub_switch.py
            if ui_settings(self.s.d)["ghubSwitch"]:  # 설정-공통 스위치로 끌 수 있음
                import ghub_switch
                ghub_switch.switch_async(c.get("job"), dlog)
        except Exception:
            pass
        c["seen"] = time.strftime("%Y-%m-%d %H:%M", kst())
        self.s.d["last_cur"], self.s.d["last_cur_ts"] = key, time.time()   # 다시 켰을 때 이어서 기록할 캐릭터
        self.s.save()
        pend, self.pending = self.pending, {}
        if 0x5611 in pend:
            self.on_inventory(pend[0x5611])
        if 0x610B in pend:
            self.on_tasks_full(pend[0x610B])
        if 0xE324 in pend:
            self.on_devapass(pend[0xE324])
        if 0x5683 in pend:
            self.on_season_points(pend[0x5683])
        for body in pend.get("changes", []):        # 접속 중에 온 숙제 변화(회랑 이용 시간 등)
            self.on_tasks_change(0x610C, body)
        self.notify()

    def on_devapass(self, body):
        """0xE324 (접속 때 전부, 게임 중엔 바뀐 패스만): 데바패스별 [u32 패스번호][u32 누적?][u32 이번 주 획득 경험치][u64 시각 ms]...
        가끔 획득값 앞에 0 한 바이트가 끼어 있어서, 뒤에 시각(ms)이 오는 위치를 찾아 읽음"""
        if not self.cur:
            return
        got = {}
        for i in range(1, len(body) - 20):           # 패스 번호(1만대) 뒤 8·9바이트 다음에 시각(ms)이 오는 곳 = 패스 기록
            pid = int.from_bytes(body[i:i + 4], "little")
            if not (10000 <= pid < 11000) or str(pid) in got:   # 패스 번호는 100xx (15000 같은 보상 수치가 패스로 잡히던 문제)
                continue
            v1 = int.from_bytes(body[i + 4:i + 8], "little")
            for k in (8, 9):
                ts = int.from_bytes(body[i + k + 4:i + k + 12], "little")
                v2 = int.from_bytes(body[i + k:i + k + 4], "little")
                if 1.7e12 < ts < 1.9e12 and 0 <= v2 <= v1 < 10_000_000:   # 이번 주 획득 ≤ 누적
                    got[str(pid)] = v2
                    break
        for pid in got:                               # 처음 보는 패스 → game_data.json 에 추가 (이름·제한은 나중에)
            if int(pid) not in DEVAPASS:
                game_data_learn("devapass", int(pid), {"name": str(pid), "cap": None, "end": ""})
        if got:
            c = self.s.char(self.cur)
            old = c.get("devapass") or {}
            exp = dict(old.get("exp") or {}) if old.get("week") == week_start() else {}
            exp.update(got)                             # 게임 중엔 바뀐 패스만 오니까 합침
            c["devapass"] = {"week": week_start(), "ts": time.time(), "exp": exp}
            dlog("devapass", self.cur, got)
            self.s.save()
            self.notify()

    def on_season_points(self, body):
        """시즌미션 주간 점수 (재화 210000500): 접속 때 0x5683(재화 목록), 받을 때마다 0x5684
        둘 다 [u32 재화번호][u32 값][u64 시각 ms] 모양이라 번호를 찾아 바로 뒤 값을 읽음"""
        if not self.cur:
            return
        i = body.find(SEASON_POINT_ID.to_bytes(4, "little"))
        if i < 0 or i + 8 > len(body):
            return
        v = int.from_bytes(body[i + 4:i + 8], "little")
        if 0 <= v <= 1_000_000:
            c = self.s.char(self.cur)
            c["season_pts"] = {"week": week_start(), "ts": time.time(), "v": v}
            dlog("season pts", self.cur, v)
            self.s.save()
            self.notify()

    def on_cp(self, body):
        """전투력은 접속할 때 0x3633(누구인지)보다 먼저 오고, 잠깐 다른 값이 섞이기도 함
        → 마지막 값을 기억했다가 1.5초 동안 안 바뀌면 그때 지금 캐릭터에 저장"""
        cp = int.from_bytes(body[0:8], "little", signed=True)
        if 0 < cp < 100_000_000:
            self.cp_last = (cp, time.time())
            dlog("cp", cp, "cur", self.cur)

    def settle_cp(self):
        n = 0
        while True:
            time.sleep(0.5)
            n += 1
            try:                                       # 한 번 오류로 이 스레드가 죽으면 전투력·오드 판정이 끌 때까지 멈췄음
                if n % 6 == 0:                         # 3초마다 game_data.json 바뀌었는지 확인
                    game_data()
                try:
                    self.resolve_gains()               # 모아 둔 아이템 증가(구매·변환·우편) 마저 판단
                except Exception as e:
                    dlog("resolve error", repr(e))
                pt = getattr(self, "pending_ts", 0)
                if pt and self.pending and self.cur is None and time.time() - pt > 30:
                    dlog("login missing", "30초 넘게 접속 캐릭터 패킷(0x3633) 없음", [k if isinstance(k, str) else f"0x{k:04X}" for k in self.pending])
                    self.pending_ts = 0               # 한 번만 기록
                last = getattr(self, "cp_last", None)
                if not last or not self.cur or time.time() - last[1] < 1.5:
                    continue
                c = self.s.char(self.cur)
                if c.get("cp") != last[0]:
                    c["cp"] = last[0]
                    self.s.save()
                    self.notify()
            except Exception:
                log_error("tasks settle_cp")

    def currency_records(self, body):
        """본문 안의 재화 아이템 기록들 → [(uid, 아이템 번호, 수량, 칸)]"""
        out = []
        for m in re.finditer(rb"(?=\x00[\x3f\x21\x37\x23]\x33\x70\x37)", body):
            i = m.start() + 1
            if i < 8 or i + 13 > len(body):
                continue
            tpl = int.from_bytes(body[i:i + 4], "little")
            if tpl not in CURRENCY:
                continue
            cnt = int.from_bytes(body[i + 4:i + 12], "little")
            cont = body[i + 12]
            if cont in (1, 2) and cnt < 10 ** 13:
                out.append((body[i - 8:i - 1].hex(), tpl, cnt, cont))
        return out

    def apply_stacks(self):
        """재화 묶음(uid별) → 캐릭터 재화 / 창고 키나 / 합계"""
        c = self.s.char(self.cur)
        tot = {k: 0 for k in CURRENCY.values()}
        wh = 0
        for tpl, cnt, cont in self.stacks.values():
            if cont == 1:
                tot[CURRENCY[tpl]] += cnt
            elif tpl == KINA:
                wh += cnt
        c.update(tot)
        self.s.acc(self.cur)["warehouse"] = wh

    def totals(self):
        t = {"kina": 0, "bound": 0}
        for tpl, cnt, cont in self.stacks.values():
            k = CURRENCY[tpl]
            if k in t:
                t[k] += cnt
        return t

    def on_inventory(self, body):
        """접속 시 전체 인벤토리(+창고): 재화 묶음을 새로 만듦"""
        if not self.cur:
            return
        self.stacks = {uid: (tpl, cnt, cont) for uid, tpl, cnt, cont in self.currency_records(body)}
        recs = item_records(body)
        # 창고(칸 2) 내용물로 어느 계정인지 판단 (같은 계정 캐릭터끼리는 창고가 같음)
        self.s.assign_account(self.cur, [f"{tpl}:{cnt}" for uid, tpl, cnt, cont in recs if cont == 2])
        self.ode_items = {uid: (tpl, cnt, cont) for uid, tpl, cnt, cont in recs if is_ode(tpl)}
        self.learn_ode()
        self.ode_inventory()
        self.all_items = {uid: (tpl, cnt) for uid, tpl, cnt, cont in recs}
        self.apply_stacks()
        self.s.save()
        self.notify()

    def on_item_change(self, body):
        """재화 변화: 창고+캐릭터 합계가 변한 만큼만 수익/지출로 셈
        (창고 넣고 빼기 = 같은 묶음의 칸만 바뀌거나 양쪽이 같이 바뀌어서 합계 0)"""
        if not self.cur or self.stacks is None:
            return
        recs = self.currency_records(body)
        if not recs:
            self.ode_items_safe(body)
            return
        before = self.totals()
        rec_uids = {r[0] for r in recs}             # 이번에 같이 온 묶음은 지우지 않음 (반 나눠 옮길 때 지출로 잡히던 것)
        for uid, tpl, cnt, cont in recs:
            if uid not in self.stacks:
                # 묶음 통째로 창고↔가방 옮기면 새 번호로 오고 옛 번호는 안 옴 → 같은 수량의 반대 칸 묶음을 지움
                for ou, (ot, oc, ocont) in list(self.stacks.items()):
                    if ou not in rec_uids and ot == tpl and oc == cnt and ocont != cont:
                        del self.stacks[ou]
                        break
            self.stacks[uid] = (tpl, cnt, cont)
        after = self.totals()
        self.apply_stacks()
        fl = self.s.d["flow"]
        for k in before:
            v = after[k] - before[k]
            if v > 0:
                fl[k][0] += v
            elif v < 0:
                fl[k][1] += -v
                now_ = time.time()                     # 키나를 쓴 순간 (상점 구매 판단: 공짜 보상은 키나가 안 빠짐)
                self.spends = [x for x in getattr(self, "spends", []) if now_ - x < 10] + [now_]
        self.ode_items_safe(body)
        self.s.save()
        self.notify()

    def ode_items_safe(self, body):
        try:
            self.on_ode_items(body)
        except Exception as e:
            dlog("ode item error", repr(e))

    def on_tasks_full(self, body):
        if not self.cur:
            return
        info = {}
        ent = parse_tasks_full(body, info)
        if not info.get("exact"):                    # 한 번에 안 읽힘 → 원본을 남겨서 형식 찾기 (다른 PC 악몽·회랑 문제)
            dlog("tasks full not exact", self.cur, info)
            append_capped(UNKNOWN_LOG, json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S", kst()), "char": self.cur, "op": "0x610B",
                                                   "info": info, "hex": body.hex()}) + "\n")
        if ent:
            c = self.s.char(self.cur)
            if any(k in CORRIDOR_IDS and f.get(1, 0) > 0 for k, f in ent.items()) and not c.get("corr_grant_ts"):
                c["corr_grant_ts"] = time.time()           # 이미 지급받은 상태로 접속
                self.s.d.setdefault("corr_period", c["corr_grant_ts"])
            self.corr_login_check(c, ent)
            c["tasks"] = {str(k): {str(b): v for b, v in f.items()} for k, f in ent.items()}
            self.set_awaken(ent)
            c.setdefault("tasks_first_ts", c.get("tasks_ts") or time.time())   # 이 캐릭터 숙제를 처음 본 시각 (회랑 '?' 판단)
            mark_keys(c, ent, login=True)
            c["tasks_at"] = time.strftime("%Y-%m-%d %H:%M", kst())
            c["tasks_ts"] = time.time()
            self.s.save()
            self.notify()

    # ---- 회랑 점령 수 (게임에서 직접) ----
    def corr_batch_add(self, c, ent, tag):
        """점령전 뒤 처음 어비스에 들어가면 0x610C 로 회랑 1~6 이 끝바이트 02 로 한꺼번에 옴.
        이용 시간이 있으면 우리 진영이 먹은 회랑, 비어 있으면 못 먹은 회랑 (2026-12-07 5개, 12-09 0개 확인)"""
        ids = [k for k in ent if k in CORR_SIX]
        if tag != 2 or not ids:
            return
        now = time.time()
        b = getattr(self, "corr_batch", None)
        if not b or now - b["t"] > 5 or b["char"] != self.cur:
            b = self.corr_batch = {"t": now, "char": self.cur, "got": {}}
        for k in ids:
            b["got"][k] = ent[k].get(1, 0) > 0
        if len(b["got"]) < 6:
            return
        self.corr_batch = None
        sid = str(c.get("server_id") or 0)
        owned = sorted(k - 10000000 for k, v in b["got"].items() if v)
        war = war_start(now)
        wars = self.s.d.setdefault("corr_war", {})
        old = wars.get(sid) or {}
        if old.get("war") == war and len(old.get("owned", [])) >= len(owned):
            return       # 같은 전쟁: 더 많이 받은 기록을 지킴 (리셋 등으로 빈 칸이 다시 와도 안 덮음)
        wars[sid] = {"war": war, "owned": owned, "at": now, "by": self.cur}
        if owned:
            c["corr_grant_ts"] = now
        dlog("corridor war", sid, owned, self.cur)

    def corr_login_check(self, c, ent):
        """접속 목록에 남은 회랑이 있고, 그게 이번 전쟁에 우리가 먹은 회랑 안에 있으면 → 이번 전쟁에 이미 받은 캐릭터
        (PC방처럼 데바로그 없이 어비스에 들어가 받은 경우)"""
        left = {k - 10000000 for k, f in ent.items() if k in CORR_SIX and f.get(1, 0) > 0}
        w = (self.s.d.get("corr_war") or {}).get(str(c.get("server_id") or 0)) or {}
        if left and w.get("war") == war_start(time.time()) and left <= set(w.get("owned", [])) \
                and (c.get("corr_grant_ts") or 0) < w["war"]:
            c["corr_grant_ts"] = time.time()

    def on_corr_pair(self, body):
        """0x400A: [01][01][n][u16 서버][u8 진영]×n  예) 1005(유스티엘) 1 서부, 2004(루미엘) 2 동부 (2026-12-09)"""
        if len(body) < 3 or body[2] * 3 + 3 != len(body):
            return
        sides = self.s.d.setdefault("corr_side", {})
        for i in range(body[2]):
            o = 3 + i * 3
            if body[o + 2] in (1, 2):
                sides[str(int.from_bytes(body[o:o + 2], "little"))] = body[o + 2]

    def on_corr_state(self, body):
        """0xE307 (어비스 입장 때만): 층별 [끝난 시각 ms][다음 점령전 ms] + 아티팩트별 [u32 번호][u32][u8 점령 진영][u32][u32].
        진영 2 = 동부 (12-09 루미엘 6개 확인). 1 = 서부는 아직 실제로 못 봄 → 기록만 해 두고 확인 뒤 화면에 씀"""
        c = self.s.char(self.cur) if self.cur else None
        st = parse_corr_state(body)
        if not c or not st:
            return
        st["at"] = time.time()
        self.s.d.setdefault("corr_state", {})[str(c.get("server_id") or 0)] = st
        dlog("corridor state", c.get("server_id"), st)
        self.s.save()

    def corridor_grant(self, c, ent):
        """회랑 이용 시간이 새로 생기면(= 어비스에 들어가서 이번 전쟁 회랑 지급) 기록.
        이미 이번 전쟁에 지급받은 캐릭터가 또 지급받으면 → 새 전쟁이 시작된 것"""
        now = time.time()
        old = c.get("tasks", {})
        new_grant = any(k in CORRIDOR_IDS and f.get(1, 0) > 0 and not (old.get(str(k)) or {}).get("1")
                        for k, f in ent.items())
        if not new_grant:
            return
        d = self.s.d
        last = c.get("corr_grant_ts") or 0
        period = d.get("corr_period") or 0
        if last >= period and period and now - last > 120:   # 같은 전쟁에 두 번 지급될 수 없음
            d["corr_period"] = now
        elif not period:
            d["corr_period"] = now
        if now - last > 120:
            c["corr_grant_ts"] = now

    def set_awaken(self, ent):
        if AWAKEN in ent:
            f = ent[AWAKEN]
            self.s.d["awaken"] = {"left": f.get(4, 0), "bonus": f.get(8, 0),
                                  "at": time.strftime("%Y-%m-%d %H:%M", kst()), "by": self.cur}

    # ---- 오드 기록 ----
    def ode_log(self, kind, **kw):
        if RESETTING:                                    # 초기화 중 (다시 켜기 전 0.8초) → 옮긴 기록 파일이 다시 생기지 않게
            return
        rec = {"t": round(time.time(), 1), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst()), "char": self.cur, "kind": kind}
        rec.update(kw)
        try:
            with ODE_LOG.open("a", encoding="utf-8") as f:
                f.write(_kt.out_line(ODE_LOG, json.dumps(rec, ensure_ascii=False)) + "\n")
        except Exception:
            pass

    def ode_week(self, c):
        ws = week_start()
        w = c.get("ode_week") or {}
        if w.get("week") != ws:
            w = {"week": ws, "conv": 0, "buy": 0, "other": 0, "used": 0, "cube": 0}
            c["ode_week"] = w
        return w

    def on_ode_items(self, body):
        """아이템이 늘면 바로 판단하지 않고 잠깐 모아 둠: 아이템·키나·상점 패킷이 순서 없이 따로 오기 때문 (resolve_gains 에서 판단)"""
        now = time.time()
        allv = getattr(self, "all_items", None)
        with self.gains_lock:
            if getattr(self, "gains", None) is None:
                self.gains = []
        for uid, tpl, cnt, cont in item_records(body):
            if is_ode(tpl):
                if uid not in self.ode_items:
                    # 묶음 통째로 창고↔가방 옮기면 새 번호로 옴 → 같은 수량의 반대 칸 묶음을 지우고, 얻은 걸로 치지 않음
                    for ou, ov in list(self.ode_items.items()):
                        if ov[0] == tpl and ov[1] == cnt and len(ov) > 2 and ov[2] != cont:
                            del self.ode_items[ou]
                            self.ode_items[uid] = (tpl, cnt, cont)
                            break
                old = self.ode_items.get(uid, (tpl, 0))[1]
                self.ode_items[uid] = (tpl, cnt, cont)
            elif allv is not None:
                old = allv.get(uid, (tpl, 0))[1]
                allv[uid] = (tpl, cnt)
            else:
                continue
            if cnt > old:
                with self.gains_lock:
                    self.gains.append({"t": now, "tpl": tpl, "d": cnt - old, "char": self.cur})
        self.learn_ode()
        self.ode_inventory()
        self.resolve_gains()

    def learn_ode(self):
        """처음 보는 오드 에너지 번호 → game_data.json 에 '확인 필요'(충전량 0)로 추가"""
        for v in list(self.ode_items.values()):
            if v[0] not in ODE_ENERGY:
                game_data_learn("ode_energy", v[0], {"name": f"오드 에너지 {v[0]} (확인 필요)", "amount": 0,
                                                     "note": "툴팁에서 충전량 확인해서 amount 에 입력"})

    def ode_inventory(self):
        """가지고 있는 오드 에너지를 충전량으로 합침: 칸 1 = 캐릭터 가방 → 캐릭터별, 칸 2 = 창고(계정 공용)"""
        if not self.cur:
            return
        bag = wh = 0
        unk, unk_wh = set(), set()                 # 가지고 있는데 충전량을 모르는 번호 (총 오드 옆 !)
        for v in self.ode_items.values():
            if v[1] > 0 and not ODE_ENERGY.get(v[0], ("", 0))[1]:
                (unk_wh if len(v) > 2 and v[2] == 2 else unk).add(v[0])
            amount = ODE_ENERGY.get(v[0], ("", 0))[1] * v[1]
            if len(v) > 2 and v[2] == 2:
                wh += amount
            else:
                bag += amount
        c = self.s.char(self.cur)
        a = self.s.acc(self.cur)                   # 창고 오드 = 그 캐릭터 계정의 창고
        unk, unk_wh = sorted(unk), sorted(unk_wh)
        if (c.get("ode_inv") != bag or a.get("ode_wh") != wh
                or (c.get("ode_unk") or []) != unk or (a.get("ode_unk_wh") or []) != unk_wh):
            c["ode_inv"] = bag
            a["ode_wh"] = wh
            c["ode_unk"], a["ode_unk_wh"] = unk, unk_wh
            self.s.save()
            self.notify()

    gains_lock = threading.RLock()     # gains 를 패킷 스레드·settle_cp 스레드가 같이 만짐 → 두 번 세거나 새 항목을 덮어쓰지 않게

    def resolve_gains(self):
        """모아 둔 아이템 증가 판단 (앞뒤 2.5초 안의 패킷·키나 지출을 봄)
        오드 에너지: 물질 변환(0x8D8B + 지출) / 상점 구매(0x568C + 지출) / 그 외 = 우편·보상
        다른 아이템: 상점 구매(0x568C + 지출, 업적 0x568A 없음)일 때만 이번 주 구매 개수로 셈"""
        with self.gains_lock:
            self._resolve_gains()

    def _resolve_gains(self):
        gains = getattr(self, "gains", None)
        if not gains:
            return
        now = time.time()
        spends = getattr(self, "spends", [])
        keep = []
        for g in gains:
            t = g["t"]
            ops = {op for ts, op in self.recent_ops if abs(ts - t) <= 2.5}
            spent = any(abs(st - t) <= 2.5 for st in spends)
            closed = now - t > 2.6                       # 판단 창 끝남
            ode = is_ode(g["tpl"])
            if ode:
                src = ("물질 변환" if 0x8D8B in ops and spent else "상점 구매" if 0x568C in ops and spent
                       else "우편·보상 등" if closed else None)
            else:
                buy = 0x568C in ops and 0x568A not in ops and spent
                src = "상점 구매" if buy else ("무시" if closed else None)
            if src is None:
                keep.append(g)
                continue
            key = g["char"]
            if not key:
                continue
            c = self.s.char(key)
            if ode:
                name, amount = ODE_ENERGY.get(g["tpl"], (f"오드 에너지?({g['tpl']})", 0))
                self.ode_log("오드 에너지 " + src, char=key, item=g["tpl"], name=name, count=g["d"], ode=amount * g["d"])
                w = self.ode_week(c)
                w["conv" if src == "물질 변환" else "buy" if src == "상점 구매" else "other"] += g["d"]
                self.s.save()
            elif src == "상점 구매":
                sw = c.get("shop_week") or {}
                if sw.get("week") != week_start():
                    sw = {"week": week_start(), "items": {}}
                sw["items"][str(g["tpl"])] = sw["items"].get(str(g["tpl"]), 0) + g["d"]
                c["shop_week"] = sw
                self.ode_log("상점 구매", char=key, item=g["tpl"], name=SHOP_ITEMS.get(g["tpl"], str(g["tpl"])), count=g["d"])
                self.s.save()
        self.gains = keep

    def on_ode_change(self, old, new):
        """오드(60000001) 값 변화: 4 = 기본 오드, 8 = 충전 오드. 충전이 늘면 오드 에너지 사용, 줄면 큐브 열기"""
        if old is None:
            return
        cur0, chg0 = old.get("4", 0), old.get("8", 0)
        cur1, chg1 = new.get(4, 0), new.get(8, 0)
        if (cur0, chg0) == (cur1, chg1):
            return
        c = self.s.char(self.cur)
        w = self.ode_week(c)
        if chg1 > chg0 and cur1 >= cur0:
            self.ode_log("오드 충전", ode=chg1 - chg0, current=cur1, charged=chg1)
            w["used"] += chg1 - chg0
        elif (cur1 + chg1) < (cur0 + chg0):
            spent = (cur0 + chg0) - (cur1 + chg1)
            self.ode_log("오드 사용 (큐브)", ode=spent, current=cur1, charged=chg1)
            w["cube"] += spent

    def on_tasks_change(self, op, body):
        # 항목 형식이 보이면 반영. 못 읽은 것만 원본을 남김 (읽히는 것까지 매번 남기면 로그가 계속 커짐)
        if not self.cur or not self.tasks_change(body):
            append_capped(UNKNOWN_LOG, json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S", kst()), "char": self.cur,
                                                   "op": f"0x{op:04X}", "hex": body.hex()}) + "\n")

    def tasks_change(self, body):
        """0x610C 본문 반영. 읽었으면 True"""
        # 형식: [00][항목 하나(위와 같은 형식)][끝 1바이트: 02/03 = 바뀐 이유로 보임]
        #   가방 오드 에너지로 충전할 때: [01][항목][01][u32 쓴 양(40 등)] — 끝이 5바이트 (2026-12-02 확인)
        tail = 5 if body[:1] == b"\x01" else 1     # 01 을 눈에 보이는 글자로 (전에는 보이지 않는 글자로 들어가 있었음, 동작은 같음)
        ent, end = parse_task_entries(body[:len(body) - tail + 1], 1, strict=False)
        if ent and end == len(body) - tail:
            c = self.s.char(self.cur)
            if ODE in ent:
                try:
                    self.on_ode_change((c.get("tasks") or {}).get(str(ODE)), ent[ODE])
                except Exception as e:
                    dlog("ode change error", repr(e))
            self.corr_batch_add(c, ent, body[-1])
            self.corridor_grant(c, ent)
            for k, f in ent.items():
                c.setdefault("tasks", {})[str(k)] = {str(b): v for b, v in f.items()}
            mark_keys(c, ent)
            c["tasks_ts"] = time.time()
            self.s.d["last_cur_ts"] = time.time()             # 아직 그 캐릭터로 게임 중
            self.set_awaken(ent)
            self.s.save()
            self.notify()
            return True
        known = set(self.s.char(self.cur).get("tasks", {}))
        for st in range(0, min(len(body), 12)):
            ent, end = parse_task_entries(body, st)
            if ent and end == len(body) and all(str(k) in known for k in ent):
                c = self.s.char(self.cur)
                for k, f in ent.items():
                    c["tasks"][str(k)] = {str(b): v for b, v in f.items()}
                mark_keys(c, ent, login=True)
                self.set_awaken(ent)
                c["tasks_at"] = time.strftime("%Y-%m-%d %H:%M", kst())
                c["tasks_ts"] = time.time()
                self.s.save()
                self.notify()
                return True
        return False

    # ---- 패킷 조립 ----
    def on_frame(self, pkt, depth=0):
        self.last_pkt = time.time()                    # 게임 통신이 살아 있는지 (G HUB 프로필 지키기에 씀)
        _, n = cw.read_varint(pkt)
        if len(pkt) <= n + 2:
            return
        extra = 1 if 240 <= pkt[n] < 255 else 0
        lo, hi = pkt[n + extra], pkt[n + extra + 1]
        if lo == 255 and hi == 255 and depth < 3:
            off = n + extra + 2
            try:
                restored = cw.lz4_block_decompress(pkt[off + 4:], int.from_bytes(pkt[off:off + 4], "little"))
            except Exception:
                return
            for inner in cw.split_frames(restored):
                self.on_frame(inner, depth + 1)
            return
        op, body = lo | (hi << 8), pkt[n + extra + 2:]
        if op in (0x8D8B, 0x568C, 0x568E, 0x568A, 0x5684, 0xE273):
            now = time.time()
            self.recent_ops = [x for x in self.recent_ops if now - x[0] < 8] + [(now, op)]
        if self.kina is not None:                           # 재화 수량은 항상 따라감 (기록은 tick 에서 아이온랩이 꺼져 있을 때만)
            self.kina.on_op(op, body)
        if not lab_running() and not RESETTING:              # 아이온랩이 켜져 있으면 던전 기록은 아이온랩에 맡김 (두 번 안 적게), 초기화 중엔 안 씀
            if getattr(self, "dungeon", None) is not None:
                self.dungeon.on_op(op, body)
        try:
            if op == 0x3656 and len(body) >= 8:
                self.on_cp(body)
            elif op == 0x3633:
                self.on_login(body)
            elif op == 0xE324 and self.cur:
                self.on_devapass(body)                  # 게임 중 데바패스 경험치 변화 (패스 하나씩 옴)
            elif op in (0x5611, 0x610B, 0xE324, 0x5683):
                # 접속(캐릭터 전환) 중: 누구 것인지는 뒤에 오는 0x3633 에서 알 수 있어서 잠시 보관
                if not self.pending:
                    self.pending_ts = time.time()     # 접속 패킷(0x3633)이 끝내 안 오는지 보려고 (settle_cp 에서 확인)
                self.pending[op] = body
                self.cur = None
            elif op == 0x561B:
                self.on_item_change(body)
            elif op == 0xE307: self.on_corr_state(body)  # 어비스 입장 때 회랑 현황
            elif op == 0x4001 and self.cur and len(body) >= 4 and int.from_bytes(body[:4], "little") in (20, 22):
                # 하층(20)·중층(22) 도착: 열쇠 지급(0x610C)은 이보다 먼저 옴 → 지금 칸이 진짜 값 (빈 칸 = 다 씀, 12-16 바저씨)
                self.s.char(self.cur)["keys_ts"] = time.time()
                self.s.save()
                self.notify()
            elif op == 0x400A: self.on_corr_pair(body)  # 접속 때 대진 (서버별 진영)
            elif op == 0x5684:
                self.on_season_points(body)
            elif op == 0x610C:
                if self.cur is None and self.pending:
                    self.pending.setdefault("changes", []).append(body)
                else:
                    self.on_tasks_change(op, body)
        except Exception:
            log_error(f"tasks on_frame 0x{op:04X}")    # 다른 PC 에서 회랑·악몽이 안 잡힐 때 원인 찾기용

    def ghub_watch(self):
        """게임 중 G HUB 프로필이 지금 캐릭터 직업과 다르면 다시 맞춤 (15초마다).
        접속 때 한 번만 바꾸면, 전환이 조용히 실패하거나 G HUB 가 나중에 되돌렸을 때 다음 지도 이동까지 틀린 채로 남았음"""
        while True:
            time.sleep(15)
            try:
                if not ui_settings(self.s.d)["ghubSwitch"] or not self.cur:
                    continue
                if time.time() - getattr(self, "last_pkt", 0) > 30:     # 게임 꺼짐·통신 끊김 → 안 건드림
                    continue
                job = (self.s.d["chars"].get(self.cur) or {}).get("job")
                if not job:
                    continue
                import ghub_switch
                res = ghub_switch.switch_to_job(job)
                if not res.startswith(("already", "no profile")):
                    dlog("ghub watch", self.cur, job, res)
            except Exception:
                log_error("tasks ghub_watch")

    def cap_log(self, *a):                            # game_capture 진단 기록 → window_debug.log
        dlog(*a)

    def start(self):
        self.start_sniffing()                         # 패킷 읽기 (game_capture.py: 포트·내용으로 게임 통신 찾기)
        threading.Thread(target=self.settle_cp, daemon=True).start()
        threading.Thread(target=self.ghub_watch, daemon=True, name="ghub_watch").start()
        if True:                                    # 키나 사용처·던전 기록도 직접 (아이온랩이 켜져 있을 땐 on_frame 에서 건너뜀)
            try:
                kt = kina_module()
                if lab_running():                   # 아이온랩이 기록 중이면 파일 정리(통째로 다시 쓰기)는 하지 않음 — 그 사이 적힌 줄이 날아갈 수 있음
                    kt.compact_file = lambda *a, **k: 0
                self.kina = kt.KinaTracker(_KinaHost(self))

                def tick():
                    while True:
                        time.sleep(0.5)
                        try:
                            if RESETTING or lab_running():  # 초기화 중이거나 아이온랩이 기록 중 → 데바로그 쪽 변화는 버림 (두 번 안 적게)
                                with self.kina.lock:
                                    self.kina.pending.clear()
                                self.kina.recon = None      # 잔액 맞춰 보기도 아이온랩이 함
                            else:
                                self.kina.tick()
                            sz = _stat_key(kt.LEDGER)             # 크기·수정 시각 (사냥 묶음은 끝줄을 고쳐 써서 크기가 같을 수 있음)
                            if sz != getattr(self, "_ledger_sz", sz):   # 키나 기록이 늘면 (아이온랩이 적어도) 수익·지출 카드 다시 그림
                                self.notify()
                            self._ledger_sz = sz
                        except Exception:
                            log_error("tasks kina tick")
                threading.Thread(target=tick, daemon=True).start()
            except Exception as e:
                dlog("kina tracker error", repr(e))
            try:                                    # exe: 던전 수익(결산)용 클리어 시간 기록도 직접 (아이온랩 없이)
                self.dungeon = dungeon_module().DungeonTracker(_KinaHost(self))
            except Exception as e:
                dlog("dungeon tracker error", repr(e))

# ======================= 회랑 (게임 신호만: 0x610C 지급, 0xE307 어비스 현황, 0x400A 대진) =======================
def corridor_tooltip(info):
    """회랑 아이콘 툴팁: 점령 수(하층/중층, 게임에서 받았을 때만) + 다음 점령전까지 남은 시간"""
    if not info or not info.get("next"):
        return "회랑"
    left = max(0, int(info["next"] - time.time()))
    d, h, m = left // 86400, left % 86400 // 3600, left % 3600 // 60
    remain = ((f"{d}일 " if d else "") + f"{h}시간 {m}분") if left else "점령전 진행 중"
    if info.get("pkt"):
        return f"하층 {info['low']}개 / 중층 {info['mid']}개\n{remain}"
    return remain


def corr_next(d, sid):
    """다음 점령전 시각 = 어비스 입장 때 받은 0xE307 값. 지났으면 3시간까지는 진행 중으로 보고, 그 뒤는 모름(0)"""
    nxt = ((d.get("corr_state") or {}).get(str(sid)) or {}).get("next") or 0
    return nxt if nxt > time.time() - 3 * 3600 else 0

CORR_SIX = range(10000001, 10000007)          # 회랑은 6개 (숙제 칸 7~12 는 안 씀)
CORR_ART = {1001: "root", 1002: "sulfur", 1003: "siel", 2001: "central", 2002: "swamp", 2003: "forest"}


def war_start(ts):
    """ts 가 속한 점령전 기간의 시작 = 가장 최근 수·토 21:30 (한국). 점령전은 22:00~23:00 에 시작"""
    ts = int(ts)
    k = time.gmtime(ts + 9 * 3600)
    t = ts - (k.tm_hour * 3600 + k.tm_min * 60 + k.tm_sec) + 21 * 3600 + 1800
    for _ in range(8):
        if t <= ts and time.gmtime(t + 9 * 3600).tm_wday in (2, 5):
            return t
        t -= 86400
    return 0


def parse_corr_state(b):
    """0xE307 에서 아티팩트별 점령 진영과 다음 점령전 시각 찾기"""
    sides, ms = {}, []
    for aid in CORR_ART:
        p = b.find(aid.to_bytes(4, "little"))
        while p >= 0:
            if p + 13 <= len(b) and b[p + 8] in (0, 1, 2) and b[p + 4:p + 8] == b[p + 9:p + 13]:
                sides[aid] = b[p + 8]
                break
            p = b.find(aid.to_bytes(4, "little"), p + 1)
    for i in range(len(b) - 7):
        v = int.from_bytes(b[i:i + 8], "little")
        if 1.7e12 < v < 2.2e12:
            ms.append(v)
    if len(sides) < 6:
        return None
    nxt = max(ms) if ms else 0
    ends = [v for v in ms if v < nxt]          # 층별 점령전 끝난 시각 (12-16 확인: 토 22:14·22:17)
    return {"sides": {str(k): v for k, v in sides.items()}, "next": nxt / 1000, "end": max(ends) / 1000 if ends else 0}


def corr_info(d, sid, info):
    """회랑 점령 수: 게임에서 받은 값(이번 전쟁)만. 0xE307(어비스 입장) 먼저, 없으면 0x610C 지급 묶음"""
    now = time.time()
    war = war_start(now)
    out = dict(info or {})
    st = (d.get("corr_state") or {}).get(str(sid)) or {}
    if st.get("at", 0) < war or st.get("next", 0) < war + 86400:
        st = {}                         # 이번 점령전 끝난 뒤 받은 현황만 (점령전 전엔 다음 점령전 = 오늘)
    my = (d.get("corr_side") or {}).get(str(sid))   # 접속 때 0x400A 대진표에서 받은 우리 진영
    w = (d.get("corr_war") or {}).get(str(sid)) or {}
    if st and my:                       # 0xE307: 어비스에 들어갈 때마다 옴 → 아티팩트별 진영에서 우리 것 세기
        mine = [int(a) for a, v in st["sides"].items() if v == my]
        low, mid = sum(1 for a in mine if a < 2000), sum(1 for a in mine if a >= 2000)
    elif w.get("war") == war:           # 0x610C 지급 묶음 (처음 어비스 입장 때만): 1~3 = 하층, 4~6 = 중층 (추정)
        owned = w.get("owned", [])
        low, mid = sum(1 for i in owned if i <= 3), sum(1 for i in owned if i >= 4)
    else:
        return info
    if st and (not out.get("next") or out["next"] < now):
        out["next"] = st["next"]
    out.update(owned=low + mid, low=low, mid=mid, prev=war, pkt=True)
    return out


# 2026-12-16 패치: 회랑 = 층마다 1개, 안의 '심연의 상자'를 '심연의 열쇠'로 엶.
# 열쇠 = 숙제 칸 208(하층)·209(중층, 추정), 비트 4 = 남은 개수 (빈 칸 = 0). 점령전 뒤 처음 어비스에 들어갈 때 0x610C 로 지급,
# 상자 열 때마다 1씩 줄어듦 (녹화 rec_20261216_102424). 다음 점령전 시작 때 지워짐.
KEY_IDS = (208, 209)


def mark_keys(c, ent, login=False):
    """열쇠 칸을 본 시각 (이번 점령전 뒤에 본 값만 믿음).
    접속 목록(0x610B)의 빈 칸은 '아직 지급 전'일 수 있음 (지급 0x610C 는 점령전 뒤 처음 어비스에 들어갈 때 옴, 12-16 궁저씨) → 값이 있을 때만"""
    if any(k in ent and (not login or ent[k].get(4, 0) > 0) for k in KEY_IDS):
        c["keys_ts"] = time.time()


def keys_valid_since(d, sid):
    """이 시각 뒤에 본 열쇠 칸만 이번 것. 이번 점령전 결과(0xE307)를 받았으면 그 끝난 시각,
    아니면 점령전 시작(22:00) — 시작 때 열쇠가 지워져서 그 뒤 값은 진짜 (12-16: 전엔 23:30 으로 잡아 끝난 뒤 쓴 열쇠가 안 바뀜)"""
    war = war_start(time.time())
    st = (d.get("corr_state") or {}).get(str(sid)) or {}
    if st.get("end", 0) >= war and st.get("next", 0) >= war + 86400:
        return st["end"]
    return war + 1800


def corr_keys_expected(d, sid):
    """어비스 안 들어간 캐릭터용 열쇠 수 계산 (사용자 12-16 OK): 같은 서버 누가 받은 0xE307 점령 결과로
    우리 진영 점령 1개당 2, 상대 1개당 1, 아무도 못 먹으면 0. (하층, 중층) / 모르면 None"""
    war = war_start(time.time())
    st = (d.get("corr_state") or {}).get(str(sid)) or {}
    my = (d.get("corr_side") or {}).get(str(sid))
    if not st or not my or st.get("at", 0) < war or st.get("next", 0) < war + 86400:
        return None
    n = lambda v: 2 if v == my else 1 if v else 0
    sides = {int(a): v for a, v in st["sides"].items()}
    return sum(n(v) for a, v in sides.items() if a < 2000), sum(n(v) for a, v in sides.items() if a >= 2000)


# ======================= A2DIL 화면에 넘길 데이터 =======================
HOMEWORK_KIND = {90000002: ("rudra", "루드라"), 90000004: ("erosionPurification", "침식의 정화소"),
                 90000006: ("muspelChalice", "무스펠의 성배"), 90000008: ("lament", "비탄의 설원"),
                 60000012: ("erakus", "초월 보스"),
                 4: ("nightmare", "악몽")}       # 악몽: 남은 도전 횟수 (최대 14, 어떤 캐릭터 6/14 로 확인)
# 60000012 = 초월 최종 보스 남은 횟수 (주 5회, 12-23부터 에라쿠스 유적·서리바람 협곡이 같이 씀). 2026-12-04 바저씨 610110 클리어 5번에 맞춰 5→0 확인
HOMEWORK_MAX = {4: 14, 60000012: 5}
# 회랑: 10000001~10000012 = 회랑별 남은 이용 시간(밀리초, 비트 1). 값이 있으면 아직 안 돈 회랑
#   10000003 = 시엘의 날개 군도 (돌고 나니 값이 사라짐 → "이용 시간 만료"), 이용 시간 130000 = 02:10
CORRIDOR_IDS = range(10000001, 10000013)


def daily_resets_since(ts):
    """ts 이후 지나간 일일 초기화(한국 05:00 = UTC 20:00) 횟수"""
    if not ts:
        return 0
    day = 86400
    first = (ts - 20 * 3600) // day + 1          # ts 다음 UTC 20:00
    now = (time.time() - 20 * 3600) // day
    return int(max(0, now - first + 1))


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


def field(key, order, icon, text, visible=True, mode="icon"):
    return {"key": key, "order": order, "visible": visible, "mode": mode, "icon": icon, "customText": text,
            "minimumCombatPower": 0, "minimumItemLevel": 0}


def metric(key, icon, text, text_color, bg_color, theme=True, mode="pure"):
    return {"key": key, "layout": "A", "targetValue": 100000000, "weeklyRate": 80, "icon": icon,
            "customText": text, "textColor": text_color, "backgroundColor": bg_color,
            "useThemeText": theme, "useThemeBackground": theme, "propertyValueMode": mode}


UI_DEFAULT = {"scale": 140, "font": 9, "height": 48,     # 화면 배율(%), 글씨(px), 칸 높이(px)
              # 공통
              "opacity": 100, "accent": "blue", "nameSize": 15, "cpSize": 12, "topSize": 12, "accSize": 14, "startMode": "homework",
              "hkHomework": "Ctrl+Q", "hkAssets": "Ctrl+W", "hideWhenGameClosed": False,
              "ghubSwitch": True,                         # 접속하면 직업명이 들어간 G HUB 프로필로 전환
              # 숙제
              "hwOrder": ["rudra", "erosionPurification", "muspelChalice", "lament", "erakus", "nightmare", "corridor", "awakeningBattle"],
              "hwHidden": [], "hideDone": False, "dimDoneChars": False, "odeTotal": "including-charged",
              "odeWarnHours": 3,
              "corridorPillMin": 30,
              # 재산
              "moneyOrder": ["kinah", "boundKinah", "enhancementStone", "abyssPoints"], "moneyHidden": [],
              "numFormat": "man", "propIncludeBound": False, "sumTarget": 100000000, "showCp": True, "showSums": True,
              "kinaTotalHidden": False}            # 맨 위 '총 키나' 숫자 접기 (키나 아이콘 눌러서)
UI_ENUMS = {"accent": ("blue", "teal", "purple", "orange"), "startMode": ("homework", "assets", "compact"),
            "odeTotal": ("including-charged", "current", "hidden"), "numFormat": ("man", "full")}
UI_RANGES = {"scale": (75, 200), "font": (8, 14), "height": (32, 64), "opacity": (40, 100), "nameSize": (11, 22), "cpSize": (9, 18), "topSize": (10, 18), "accSize": (11, 20),
             "odeWarnHours": (1, 24), "sumTarget": (1_000_000, 100_000_000_000),
             "corridorPillMin": (5, 180),
             }
HOTKEY_RE = re.compile(r"^((Ctrl|Alt|Shift)\+)+([A-Z0-9]|F([1-9]|1[0-2]))$")


def ui_settings(d):
    """화면 설정 (설정 창 공통·숙제·재산 탭). 잘못된 값은 기본값으로"""
    ui = {k: (list(v) if isinstance(v, list) else v) for k, v in UI_DEFAULT.items()}
    ui.update({k: v for k, v in (d.get("ui") or {}).items() if k in UI_DEFAULT})
    for k, (lo, hi) in UI_RANGES.items():
        try:
            ui[k] = max(lo, min(hi, int(ui[k])))
        except (TypeError, ValueError):
            ui[k] = UI_DEFAULT[k]
    for k, allowed in UI_ENUMS.items():
        if ui[k] not in allowed:
            ui[k] = UI_DEFAULT[k]
    for k, v in UI_DEFAULT.items():
        if isinstance(v, bool):
            ui[k] = bool(ui[k])
        elif isinstance(v, list):
            got = [x for x in (ui[k] if isinstance(ui[k], list) else []) if isinstance(x, str)]
            if k.endswith("Order"):            # 순서 목록: 모르는 것은 버리고, 빠진 것(새로 생긴 칸)은 기본 순서의 바로 앞 칸 뒤에 끼움
                got = [x for x in got if x in v]
                for n, x in enumerate(v):
                    if x not in got:
                        prev = next((y for y in reversed(v[:n]) if y in got), None)
                        got.insert(got.index(prev) + 1 if prev else 0, x)
            ui[k] = list(dict.fromkeys(got))
    for k in ("hkHomework", "hkAssets"):
        if not HOTKEY_RE.match(str(ui[k])):
            ui[k] = UI_DEFAULT[k]
    return ui


def delete_char_ledger(key):
    """키나 기록 파일에서 이 캐릭터 줄을 전부 지움 (되돌릴 수 없음, 매일 백업엔 남음). 지운 줄 수, 실패하면 None"""
    def tf(lines):
        keep, gone = [], 0
        for line in lines:
            try:
                if json.loads(line).get("char") == key:
                    gone += 1
                    continue
            except Exception:
                pass
            keep.append(line)
        return keep, gone
    return rewrite_ledger(tf, "delete_char_ledger")


def prune_old_ledger(before, mode):
    """결산 창 '오래된 기록 지우기': before(시각) 전 기록을
    mode "detail" = 캐릭터·하루·키나 종류·수입/지출별 합계 한 줄씩만 남김 / "all" = 전부 지움. 줄어든 줄 수, 실패하면 None"""
    kt = kina_module()

    def tf(lines):
        keep, groups, old = [], {}, 0
        sts = kt.check_lines(lines) if hasattr(kt, "check_lines") else [None] * len(lines)
        for line, st in zip(lines, sts):
            try:
                e = json.loads(line)
            except Exception:
                keep.append(line)
                continue
            if e.get("t", 0) >= before:
                keep.append(line)
                continue
            old += 1
            if mode != "detail":
                continue
            dv = int(e.get("delta", 0))
            k = (e.get("char") or "", e.get("cur"), dv > 0, int((e["t"] - kt.DAY_ANCHOR) // 86400))
            g = groups.get(k)
            if g is None:
                groups[k] = {"t": e["t"], "time": e.get("time", ""), "char": k[0], "cur": k[1], "delta": dv,
                             "total": e.get("total"), "n": e.get("n", 1), "ops": "", "events": [kt.SUMMARY_EVENT], "items": []}
            else:
                g["delta"] += dv
                g["n"] += e.get("n", 1)
                if e["t"] >= g["t"]:          # 시각·잔액 = 그 묶음의 마지막 기록 (접속 때 잔액 맞춤이 이 값을 봄)
                    g["t"], g["time"] = e["t"], e.get("time", g["time"])
                    if e.get("total") is not None:
                        g["total"] = e["total"]
            g = groups[k]
            if st == "bad":                   # 합계 줄에도 '수정된 기록'·'서명 전 기록' 표시를 넘김
                g["tamper"] = 1
            elif st == "pre" and not g.get("tamper"):
                g["pre"] = 1
        if not old:
            return keep, 0
        summ = [json.dumps(g, ensure_ascii=False) + "\n" for g in sorted(groups.values(), key=lambda g: g["t"])]
        return summ + keep, old - len(summ)
    return rewrite_ledger(tf, "prune_old_ledger")


def export_kina_labels():
    """키나 분류 규칙(서명 → 이름, 핵심 패킷 규칙)만 파일로. 캐릭터 이름·금액은 안 들어감.
    받은 파일은 개발 PC에서 프로그램/도구/merge_kina_labels.py 로 합침"""
    kt = kina_module()
    rules = kt.load_rules()
    out = {"kind": "daevalog-kina-labels", "made": time.strftime("%Y-%m-%d %H:%M", kst()),
           "sig": rules.get("sig", {}), "has": rules.get("has", [])}
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    desk = next((p for p in (home / "Desktop", home / "OneDrive" / "Desktop", home / "OneDrive" / "바탕 화면") if p.is_dir()), TD)
    path = desk / f"데바로그_분류기록_{time.strftime('%Y%m%d_%H%M', kst())}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        subprocess.Popen(["explorer", "/select,", str(path)])   # 파일 탐색기에서 바로 보이게
    except Exception:
        pass
    return {"path": str(path), "name": path.name, "count": len(out["sig"]) + len(out["has"])}


def rewrite_ledger(tf, where):
    """키나 기록 파일을 tf(줄 목록) → (새 줄 목록, 바뀐 수)로 다시 씀. 그 사이 새 줄이 써지면 다시. 실패하면 None"""
    kt = kina_module()
    if not kt.LEDGER.exists():
        return 0
    tmp = kt.LEDGER.with_suffix(f".{os.getpid()}.tmp")     # 프로그램마다 다른 임시 파일 (아이온랩 정리와 안 겹치게)
    for _ in range(5):
        raw = kt.LEDGER.read_bytes()
        lines = [ln + "\n" for ln in kt.split_lines(raw)] if hasattr(kt, "split_lines") else raw.decode("utf-8").splitlines(keepends=True)
        keep, gone = tf(lines)
        if not gone:
            return 0
        if hasattr(kt, "resign_lines"):               # 지우고 남은 줄을 다시 서명 (검증됨/서명 전/수정됨 표시는 그대로 넘김)
            keep = kt.resign_lines(lines, keep)
        tmp.write_bytes("".join(keep).encode("utf-8"))
        if kt.LEDGER.stat().st_size != len(raw):     # 그 사이 새 줄이 써졌으면 다시
            continue
        for _ in range(10):                            # 결산 창이 읽는 중이면 잠깐 기다림
            try:
                tmp.replace(kt.LEDGER)
                if hasattr(kt, "write_seal"):
                    kt.write_seal()                    # 끝 확인 파일도 새 마지막 서명으로
                return gone
            except PermissionError:
                time.sleep(0.3)
        break
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    log_error(where)
    return None


def ordered_chars(d):
    """설정에서 정한 순서 → 그 뒤에 새 캐릭터(전투력 높은 순)"""
    order = [k for k in d.get("order", []) if k in d["chars"]]
    rest = sorted((k for k in d["chars"] if k not in order), key=lambda k: -(d["chars"][k].get("cp") or 0))
    return [(k, d["chars"][k]) for k in order + rest]


RESET_ALERT_DEFAULT = {"on": True, "hours": 11, "ode": True, "preview": False}
RESET_ALERT_DEFAULT["corridor"] = True


def reset_alert_settings(d):
    """리셋 전 표시 설정. hours = 수요일 05:00 몇 시간 전부터 빨갛게 (11 = 화요일 18:00)"""
    s = dict(RESET_ALERT_DEFAULT)
    s.update(d.get("reset_alert") or {})
    try:
        s["hours"] = max(1, min(48, int(s["hours"])))
    except Exception:
        s["hours"] = RESET_ALERT_DEFAULT["hours"]
    return s


def reset_alert_info(d):
    """화면에 보낼 리셋 전 표시 정보 (active 가 바뀌면 화면이 다시 그려짐)"""
    s = reset_alert_settings(d)
    reset_at = week_start() + WEEK
    active = bool(s["on"] and (s["preview"] or time.time() >= reset_at - s["hours"] * 3600))
    out = {"active": active, "resetAt": int(reset_at * 1000), "kinds": list(GAME_DATA.get("weekly_homework") or []),
           "ode": bool(s["ode"]), "preview": bool(s["preview"])}
    out["corridor"] = bool(s.get("corridor"))
    return out


def ghub_name():
    try:
        import ghub_switch
        return ghub_switch.active_name_cached()
    except Exception:
        return ""


_flow_cache = {}


def flow_from(d):
    """수익·지출 카드를 세기 시작한 시각 {income, expense} (초기화 버튼마다 따로). 예전 flow_since 를 처음 값으로"""
    ff = d.get("flow_from")
    if not isinstance(ff, dict):
        try:
            t0 = kst_parse(d.get("flow_since") or "", "%Y-%m-%d %H:%M")
        except Exception:
            t0 = time.time()
        ff = d["flow_from"] = {"income": t0, "expense": t0}
    return ff


_check_cache = {}


def ledger_check():
    """키나 기록 서명 검사 → {"ok", "pre", "bad"} 줄 수. 파일이 바뀌어도 10초에 한 번만 다시 셈 (사냥 중 1초마다 바뀜)"""
    try:
        kt = kina_module()
        key = _stat_key(kt.LEDGER)
    except Exception:
        return None
    if key is None:
        return {"ok": 0, "pre": 0, "bad": 0}
    if _check_cache.get("key") == key or (time.time() - _check_cache.get("at", 0) < 10 and _check_cache.get("v")):
        return _check_cache["v"]
    try:
        v = kt.verify_ledger()
        v = {k: v[k] for k in ("ok", "pre", "bad", "tail", "dev") if k in v}
    except Exception:
        log_error("ledger check")
        return _check_cache.get("v")
    _check_cache.update(key=key, at=time.time(), v=v)
    return v


FLOW_MARGIN = 65536     # 장부 끝 64KB 는 매번 다시 셈 (사냥 묶음처럼 끝줄이 그 자리에서 고쳐 써지니까)
_flow_state = {}


_other_flow = {}


def other_flow(ff):
    """다른 PC(PC방 등)에서 받아 온 키나 기록의 수익/지출 합 (파일이 바뀔 때만 다시 셈)"""
    sums = {"kina": [0, 0], "bound": [0, 0]}
    for p in other_records("kina_ledger"):
        k = (str(p), _stat_key(p), ff["income"], ff["expense"])
        if _other_flow.get(str(p), (None,))[0] != k:
            one = {"kina": [0, 0], "bound": [0, 0]}
            try:
                lines = p.read_bytes().decode("utf-8", errors="replace").split("\n")
            except OSError:
                lines = []
            for ln in lines:
                try:
                    e = json.loads(_kt.dec_text(ln))
                except Exception:
                    continue
                cur, dv, t = e.get("cur"), int(e.get("delta", 0)), e.get("t", 0)
                if cur in one and not is_gap(e):
                    if dv > 0 and t >= ff["income"]:
                        one[cur][0] += dv
                    elif dv < 0 and t >= ff["expense"]:
                        one[cur][1] += -dv
            _other_flow[str(p)] = (k, one)
        for c, v in _other_flow[str(p)][1].items():
            sums[c][0] += v[0]
            sums[c][1] += v[1]
    return sums


def is_gap(e):
    """'잔액 맞춤' 줄: 접속 때 가방 잔액과 기록 차이를 맞춘 것. 잔액은 맞추되 수익·지출·결산엔 안 셈 (사용자 2026-12-16)"""
    return "잔액 맞춤" in (e.get("events") or [])


def ledger_flow(d):
    """키나 기록(결산과 같은 파일)에서 초기화 뒤 수익/지출 합 → {"kina": [수익, 지출], "bound": [...]}.
    파일 앞부분은 한 번만 세고(읽은 위치 기억), 끝 64KB 만 매번 다시 셈. 파일이 줄었거나 앞부분이 바뀌면(정리·삭제) 처음부터"""
    ff = flow_from(d)
    zero = lambda: {"kina": [0, 0], "bound": [0, 0]}
    try:
        kt = kina_module()
        st = kt.LEDGER.stat()
    except Exception:
        return zero()
    key = (st.st_size, st.st_mtime_ns, ff["income"], ff["expense"])
    if _flow_cache.get("key") == key:
        return _flow_cache["v"]
    fs = _flow_state
    try:
        with kt.LEDGER.open("rb") as f:
            base, fp = fs.get("base", 0), fs.get("fp", b"")
            ok = fs.get("ff") == (ff["income"], ff["expense"]) and st.st_size >= base
            if ok and fp:
                f.seek(base - len(fp))
                ok = f.read(len(fp)) == fp
            if not ok:
                fs.clear()
                fs.update(ff=(ff["income"], ff["expense"]), base=0, fp=b"", sums=zero())
                base = 0
            f.seek(base)
            data = f.read()
    except Exception:
        return _flow_cache.get("v") or zero()
    commit_to = len(data) - FLOW_MARGIN          # 이 위치 전에 끝나는 줄은 다시 안 바뀜 → 기억
    sums = {k: list(v) for k, v in fs["sums"].items()}
    pos = 0
    while True:
        nl = data.find(b"\n", pos)
        if nl < 0:
            break                                # 아직 다 안 써진 줄은 다음에
        try:
            e = json.loads(_kt.dec_text(data[pos:nl].decode("utf-8", errors="replace")))
            cur, dv, t = e.get("cur"), int(e.get("delta", 0)), e.get("t", 0)
            if is_gap(e):                        # 접속 때 잔액 보정 = 실제 거래 아님 (캐릭터 바꿀 때 잔액이 잘못 읽혀 ± 같이 생김)
                cur = None
            if cur in sums:
                since = ff["income"] if dv > 0 else ff["expense"]
                te = e.get("t_end", t)
                if t < since <= te and te > t:   # 사냥 묶음이 초기화 시각에 걸침 → 그 뒤 몫만 (시간 비율)
                    dv = int(dv * (te - since) / (te - t))
                    t = since
                if dv > 0 and t >= ff["income"]:
                    sums[cur][0] += dv
                elif dv < 0 and t >= ff["expense"]:
                    sums[cur][1] += -dv
        except Exception:
            pass
        pos = nl + 1
        if pos <= commit_to:
            fs["sums"] = {k: list(v) for k, v in sums.items()}
            fs["base"] = base + pos
            fs["fp"] = data[max(0, pos - 64):pos]
    _flow_cache.update(key=key, v=sums)
    return sums


def ledger_flow_all(d):
    """이 PC + 다른 PC 수익/지출 합 (메인 화면 수익·지출 카드)"""
    mine = ledger_flow(d)
    if not CLOUD_OTHERS.exists():
        return mine
    oth = other_flow(flow_from(d))
    return {c: [mine[c][0] + oth[c][0], mine[c][1] + oth[c][1]] for c in mine}


def ode_unknown_held(d):
    """가방·창고에 지금 있는 오드 에너지 중 충전량을 모르는 번호 수 (예전에 한 번 봤을 뿐인 번호는 안 셈)"""
    ids = {t for c in d["chars"].values() for t in c.get("ode_unk") or []}
    ids |= {t for a in d["accounts"].values() for t in a.get("ode_unk_wh") or []}
    return sum(1 for t in ids if is_ode(t) and not ODE_ENERGY.get(t, ("", 0))[1])


def build_state(store, sniffer):
    d = store.d
    ui = ui_settings(d)
    chars = ordered_chars(d)
    aw = d.get("awaken")
    ws = week_start()          # 이번 주 시작(수요일 05:00 한국) — 그 전에 읽은 주간 숙제는 초기화된 것으로 봄
    if aw:
        try:
            aw_ts = kst_parse(aw.get("at", ""), "%Y-%m-%d %H:%M")
        except ValueError:
            aw_ts = 0
        if aw_ts < ws:
            aw = dict(aw, left=AWAKEN_MAX)
    out_chars, servers = [], {}
    for key, c in chars:
        sid = c.get("server_id") or 0
        servers[sid] = c.get("server") or str(sid)
        t = c.get("tasks", {})
        hw = []
        for tid, (kind, nm) in HOMEWORK_KIND.items():
            f = t.get(str(tid))
            if f is not None:
                cur = f.get("4", 0)
                if tid != 4 and (c.get("tasks_ts") or 0) < ws:
                    cur = max(cur, HOMEWORK_MAX.get(tid, 1))   # 주간 숙제: 초기화 지나면 다시 꽉 참 (성역 1, 에라쿠스 5)
                item = {"kind": kind, "displayName": nm, "current": cur,
                        "maximum": HOMEWORK_MAX.get(tid, max(cur, 1))}
                if tid == 4:                       # 악몽: 4 = 기본 수량, 8 = 충전 수량(최대 30)
                    base = min(14, cur + 2 * daily_resets_since(c.get("tasks_ts")))   # 매일 05시(한국) +2
                    charge = f.get("8", 0)
                    item.update(current=base + charge, bonus=charge)
                hw.append(item)
        info, tip = None, "회랑"
        info = corr_info(d, sid, None)   # 어비스 입장 때 받은 점령 수 (같은 서버 캐릭 전부)
        if not (info and info.get("pkt")):    # 점령 수는 게임에서 받은 값만 씀. 모르면 ? (사용자 12-09)
            info = {"next": corr_next(d, sid), "prev": war_start(time.time()), "unknown": True}
        tip = corridor_tooltip(info)   # 회랑 아이콘에 마우스를 올리면 보이는 글
        # 회랑 = 하층/중층 심연의 열쇠 남은 수 "3/3" (사용자 12-16). 게임에서 받은 값만, 모르면 ?
        if (c.get("keys_ts") or 0) >= keys_valid_since(d, sid):
            low, mid = ((t.get(str(i)) or {}).get("4", 0) for i in KEY_IDS)
            hw.append({"kind": "corridor", "displayName": tip + f"\n하층 열쇠 {low} / 중층 열쇠 {mid}",
                       "current": low + mid, "text": f"{low}/{mid}", "maximum": 6})
        elif (exp := corr_keys_expected(d, sid)) is not None:   # 계산 값 → 흐리게
            hw.append({"kind": "corridor", "displayName": tip + f"\n하층 열쇠 {exp[0]} / 중층 열쇠 {exp[1]}\n점령 결과로 계산한 수 (어비스에 들어가면 진짜 값)",
                       "current": exp[0] + exp[1], "text": f"{exp[0]}/{exp[1]}", "estimate": True, "maximum": 6})
        else:
            hw.append({"kind": "corridor", "displayName": tip + "\n남은 열쇠: 이 캐릭터로 어비스에 들어가면 확인돼요",
                       "current": None, "unknown": True, "maximum": 6})
        if aw:
            hw.append({"kind": "awakeningBattle", "displayName": "각성전",
                       "current": aw["left"] + aw["bonus"], "bonus": aw["bonus"], "maximum": AWAKEN_MAX})
        ode = t.get(str(ODE))
        job = JOBS.get(c.get("job_code")) or c.get("job")       # 예전에 저장된 캐릭터도 새 직업표로
        snap = {
            "observedAtUtc": iso(c.get("seen_ts")),
            "combatPower": c.get("cp"),
            "jobName": job,
            "serverName": c.get("server"),
            "resources": {"kinah": c.get("kina"), "boundKinah": c.get("bound"),
                          "abyssPoints": c.get("abyss"), "enhancementStone": c.get("stone")},
            "homework": hw,
        }
        if ode is not None:
            snap["odeCurrent"] = ode.get("4", 0)
            snap["odeCharged"] = ode.get("8", 0)
            snap["odeCurrentObservedAtUtc"] = iso(c.get("tasks_ts"))
        if c.get("ode_inv") is not None:
            snap["odeInventory"] = c["ode_inv"]          # 가방에 든 오드 에너지 (충전량 합)
        out_chars.append({"key": key, "hidden": bool(c.get("hidden")), "nick": c.get("nick") or "",
                          "characterName": c.get("name") or key, "serverId": sid,
                          "serverName": c.get("server"), "jobName": job, "snapshot": snap,
                          "_account": store.acc(key) and c.get("account")})
    fl = ledger_flow_all(d)            # 수익·지출 = 결산과 같은 키나 기록에서 (다른 PC 기록 포함) (초기화 버튼 누른 뒤로 계속 누적)
    # 계정별로 묶기 (계정 순서 = 그 계정의 첫 캐릭터 순서) — 계정마다 머리줄(서버·이름·창고 오드) + 캐릭터들
    accounts, by_id = [], {}
    for ch in out_chars:
        aid = ch.pop("_account")
        if aid not in by_id:
            a = d["accounts"].get(aid, {})
            by_id[aid] = {"id": aid, "displayName": a.get("name") or aid, "characters": [],
                          "snapshot": {"warehouse": a.get("warehouse"), "odeWarehouse": a.get("ode_wh"),
                                       "serverMemo": a.get("name") or "",
                                       "collapsed": aid in (d.get("collapsed_accounts") or [])}}   # 계정 카드 접힘
            accounts.append(by_id[aid])
        by_id[aid]["characters"].append(ch)
    if accounts:                       # 수익·지출은 전체 합계라 첫 계정에만 (여러 계정에 넣으면 두 번 더해짐)
        accounts[0]["snapshot"].update({
            "income": fl["kina"][0] + fl["bound"][0], "expense": fl["kina"][1] + fl["bound"][1],
            "incomeSplit": {"kinah": fl["kina"][0], "boundKinah": fl["bound"][0]},
            "expenseSplit": {"kinah": fl["kina"][1], "boundKinah": fl["bound"][1]},
            "ledgerCheck": ledger_check()})        # 키나 기록 서명 검사 (화면에 '기록 검증됨 / 수정된 기록' 표시)
    for acc in accounts:               # 계정 캐릭터들의 서버 기준 (게임 신호만: 0x400A 진영, 0xE307 현황·다음 점령전)
        sids = [ch["serverId"] for ch in acc["characters"] if ch["serverId"]]
        if not sids:
            continue
        sid = max(set(sids), key=sids.count)
        snap = {}
        side = {1: "west", 2: "east"}.get((d.get("corr_side") or {}).get(str(sid)))
        if side:
            snap["corridorFaction"] = side
        st = (d.get("corr_state") or {}).get(str(sid)) or {}
        if st.get("sides") and st.get("at", 0) >= war_start(time.time()):
            snap["corridorOccupations"] = {CORR_ART[int(a)]: {1: "west", 2: "east"}[v]
                                           for a, v in st["sides"].items() if int(a) in CORR_ART and v in (1, 2)}
        nxt = corr_next(d, sid)
        if nxt:
            snap["corridorNextBattleAt"] = int(nxt * 1000)
        acc["snapshot"].update(snap)
    card = lambda key, kind, span=2: {"key": key, "kind": kind, "columnSpan": span, "rowSpan": 1}
    groups = [[card(f"server:{acc['id']}", "server")] +
              [card(f"character:{ch['serverId']}:{ch['characterName']}", "character") for ch in acc["characters"]]
              for acc in accounts]
    char_cards = [x for g in groups for x in g]           # 계정 머리줄 + 그 계정 캐릭터들
    flow_cards = [card(f"overall:{k}", "overall", 1) for k in ("income", "expense")]
    main_card = card("main", "main")
    layout = {
        "version": 5, "scalePercent": ui["scale"],
        "columns": 2, "rows": 0, "homeworkColumns": 2, "homeworkRows": 0,
        "layoutCards": [main_card, *char_cards, *flow_cards,
                        # 계정별 창고/재산 칸은 안 씀 (재산은 계정 머리줄에 표시) → 숨김
                        *[{"key": f"account:{acc['id']}:{k}", "kind": "account", "isVisible": False}
                          for acc in accounts for k in ("warehouse", "property")]],
        "homeworkLayoutCards": [main_card, *char_cards, *flow_cards,
                                # A2DIL 의 계정별 원정·초월·주간 칸은 안 씀 → 모든 계정에서 숨김
                                *[{"key": f"account:{acc['id']}:{k}", "kind": "account", "isVisible": False}
                                  for acc in accounts for k in ("expedition", "transcend", "weekly")]],
        "defaultCharacterCardLayout": {
            "layout": "A", "aHeight": ui["height"], "aFontSize": ui["font"], "hideCompletedHomework": False,
            "fields": [field("combatPower", 0, "info-combat-power", "전투력", visible=False),   # 전투력은 이름 아래로 옮김
                       field("itemLevel", 1, "info-item-level", "Lv", visible=False),
                       field("kina", 2, "info-kina", "키나"),
                       field("boundKina", 3, "info-bound-kina", "각인 키나"),
                       field("enhancementStone", 4, "info-enhancement-stone", "강화석"),
                       field("abyssPoint", 5, "info-abyss-point", "어비스 포인트")]},
        "characterCardLayouts": {},
        "defaultHomeworkCharacterCardLayout": {
            "layout": "A", "aHeight": ui["height"], "aFontSize": ui["font"], "hideCompletedHomework": False,
            "fields": [field("rudra", 0, "info-rudra", "루드라"),
                       field("erosionPurification", 1, "info-corruption", "침식의 정화소"),
                       field("muspelChalice", 2, "info-muspel", "무스펠의 성배"),
                       field("lament", 3, "info-lament", "비탄의 설원"),
                       field("nightmare", 4, "info-nightmare", "악몽"),
                       field("corridor", 5, "corridor-west", "회랑"),
                       field("awakeningBattle", 6, "info-awakening", "각성전")]},
        "homeworkCharacterCardLayouts": {},
        "overallCardSettings": {"fields": [
            metric("income", "info-total-income", "수익", "#ffffff", "#d0b425", theme=False),
            metric("expense", "info-kina", "지출", "#ffffff", "#e5fffe", theme=False),
            metric("property", "info-warehouse", "재산", "#619929", "#35d6d0")], "refreshPolicy": "manual"},
        "defaultAccountCardSettings": {"fields": [
            metric("warehouse", "info-warehouse", "창고", "#35d6d0", "#35d6d0"),
            metric("property", "info-kina", "재산", "#35d6d0", "#35d6d0")],
            "refreshPolicy": "character-change", "weeklyCardVisible": False},
        "accountCardSettings": {},
        "mainCardSettings": {"defaultDisplayMode": "detail", "defaultContentMode": "homework",
                             "propertyValueMode": "pure", "odeDisplayMode": "including-charged", "layout": "A"},
    }
    cur = d["chars"].get(sniffer.cur) if sniffer.cur else None
    current = {"hasActiveCharacter": bool(cur)}
    if cur:
        current.update({"serverId": cur.get("server_id") or 0, "characterName": cur.get("name"),
                        "jobName": JOBS.get(cur.get("job_code")) or cur.get("job"), "jobCode": None})
    return {
        "settings": {"accounts": accounts, "customTasks": [], "visibleResourceKinds": []},
        "layout": layout,
        "servers": [{"serverId": k, "serverName": v, "raceId": 1} for k, v in servers.items()],
        "currentCharacter": current,
        "connection": {"connected": True, "message": ""},
        "resetAlert": reset_alert_info(d),
        "odeUnknown": ode_unknown_held(d),              # 총 오드 옆 ! (지금 가지고 있는 것 중 충전량 모르는 오드 아이템 수)
        "ghub": ghub_name(),                            # 지금 G HUB 프로필 이름 (꺼져 있으면 "")
        "update": UPDATE.get("latest") or "",         # 새 버전 번호 (없으면 "") → 맨 위 줄에 "새 버전" 표시
        "updAuto": update_can_install(),                # 버튼으로 바로 업데이트 가능 (설치 버전만)
        "updState": UPDATE["state"], "updPct": UPDATE["pct"],   # 받는 중 / 다 받음 / 실패 / 설치 중
        "cloud": ({"keep": CLOUD.remember, "configured": bool(CLOUD.client()), "loggedIn": bool(CLOUD.tok.get("refresh_token")),
                   "state": CLOUD.state} if CLOUD is not None else None),   # PC방 모드면 맨 위 줄에 로그인 안내
        "ui": ui,                                       # 설정 창 값 (화면이 그대로 씀)
        "loadError": getattr(store, "load_error", ""),  # 기록 파일을 못 읽었을 때 화면 맨 위 안내
    }


# ======================= 주간 체크 (주마다 사거나 만들어야 하는 것) =======================
# 기본 항목(WEEKLY_BUILTIN)·데바패스(DEVAPASS)·시즌미션 점수는 game_data.json 에서 옴 (위 '게임 데이터')


def devapass_items(store_d=None):
    """주간 창 자동 항목: 시즌미션 점수 + 데바패스.
    패스는 끝나는 시각이 지났거나, 캐릭터들의 최근 접속 기록에 더 이상 안 나오면 숨김"""
    game_data()
    now = time.time()
    seen = set()
    if store_d:
        for c in store_d.get("chars", {}).values():
            seen |= set(((c.get("devapass") or {}).get("exp") or {}).keys())
    out = [{"id": "season_pts", "name": SEASON_POINT_NAME, "max": SEASON_POINT_MAX, "scope": "char",
            "auto": "season", "kind": "exp", "fmt": "num"}]
    for pid, (name, cap, end) in DEVAPASS.items():
        try:
            end_ts = calendar_kst(end) if end else 0
        except Exception:
            end_ts = 0
        if end_ts and now >= end_ts:
            continue
        if seen and str(pid) not in seen:
            continue
        n = sum(1 for o in out if o.get("pass")) + 1   # 화면엔 짧게 패스1·패스2… (전체 이름은 마우스 올리면)
        out.append({"id": f"pass_{pid}", "name": f"패스{n}", "full": "패스 " + name, "max": cap or 0, "scope": "char",
                    "auto": f"pass:{pid}", "kind": "exp", "pass": pid, "capUnknown": not cap})
    return out


def game_data_notes():
    """주간 창 아래 알림: 확인이 필요한 새 값"""
    notes = []
    # 처음 보는 오드 에너지 아이템 알림은 메인 화면 '총 오드' 옆 ! 로 옮김 (build_state 의 odeUnknown)
    for e in GAME_DATA.get("devapass", []):
        if not e.get("cap"):
            notes.append(f"새 패스 {e['id']} ({e.get('name')}) — 주간 제한을 몰라요. 항목 이름을 더블클릭해서 입력")
    return notes


def calendar_kst(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M")) - 9 * 3600


def weekly_store(d):
    w = d.setdefault("weekly", {})
    w.setdefault("items", [])
    w.setdefault("hidden", [])
    w.setdefault("names", {})                 # 항목 이름 바꾼 것 (기본 항목 포함) {id: 새 이름}
    w.setdefault("marks", {})
    for it in [i for i in w["items"] if "부활" in i.get("name", "")]:   # 직접 만든 부활석 항목 → 자동 항목으로 합침
        w["items"].remove(it)
        for wk in w["marks"].values():
            for m in wk.values():
                if it["id"] in m:
                    m["revive_buy"] = m.get("revive_buy", 0) + m.pop(it["id"])
    ws_now = str(int(week_start()))
    for it in [i for i in w["items"] if i.get("scope") == "server" and i.get("name", "").replace(" ", "") == "오드제작"]:
        w["items"].remove(it)                  # 직접 만든 서버 오드 제작 → 자동 항목(ode_conv_server)으로 합침
        w["names"].setdefault("ode_conv_server", it["name"])
        for wk, marks in w["marks"].items():   # 지난 주 손 기록은 옮기고, 이번 주는 자동으로 셈
            m = marks.get("server", {})
            if it["id"] in m:
                n = m.pop(it["id"])
                if wk != ws_now:
                    m["ode_conv_server"] = m.get("ode_conv_server", 0) + n
    # 직접 만든 일던 티켓·즉시 완료권 항목 → 자동 항목으로 합침 (바꾼 이름은 옮기고, 이번 주 손 기록은 자동으로 셈)
    same = {"rift_ticket": ("미지의틈새도전권구매", "일던티켓"), "rift_instant": ("즉시완료권:미지의틈새", "일던즉완"),
            "nightmare_instant": ("즉시완료권:악몽", "악몽즉완"), "awakening_instant": ("즉시완료권:각성전", "각성즉완")}
    for it in list(w["items"]):
        names = {it.get("name", "").replace(" ", ""), w["names"].get(it["id"], "").replace(" ", "")}
        bid = next((b for b, ns in same.items() if names & set(ns)), None)
        if not bid or it.get("scope") != "server":
            continue
        w["items"].remove(it)
        if it["id"] in w["names"]:
            w["names"].setdefault(bid, w["names"].pop(it["id"]))
        for wk, marks in w["marks"].items():
            m = marks.get("server", {})
            if it["id"] in m:
                n = m.pop(it["id"])
                if wk != ws_now:
                    m[bid] = m.get(bid, 0) + n
    ws = str(int(week_start()))
    for k in list(w["marks"]):                 # 지난 주 표시는 4주만 보관
        if int(k) < int(ws) - 4 * WEEK:
            del w["marks"][k]
    return w, w["marks"].setdefault(ws, {})


def expand_entry(e):
    """키나 기록 짧은 모양(ops = "3722,568C") → 목록"""
    if isinstance(e.get("ops"), str):
        e["ops"] = ["0x" + o for o in e["ops"].split(",") if o]
    return e


# ======================= 윈도우 시작 시 자동 실행 (작업 스케줄러: 로그인 때 관리자 권한, 확인 창 없음) =======================
TRAY = None             # 트레이 아이콘 (start_tray 가 넣음)


def flush_all():
    """기다리는 저장을 지금 바로 (끄기·초기화 전)"""
    for st in STORES:
        try:
            st.flush()
        except Exception:
            log_error("flush_all")


# ======================= 구글 드라이브 기록 연동 (cloud_sync.py) =======================
# 각자 구글 계정의 데바로그 전용 숨은 폴더에 이 PC 기록을 올림. PC 마다 따로 파일 → 집 PC 가 받아서 합침 (2단계)
CLOUD = None
# 설치하지 않고 받은 실행파일(옆에 설치 프로그램의 제거 파일 unins*.exe 가 없음) = PC방일 가능성 → '로그인 유지' 기본값 끔.
# 모드는 따로 없음: '이 PC에서 로그인 유지'를 끄면 로그인 정보를 저장 안 함 (기록은 그대로 두고 드라이브에도 올림).
PORTABLE = bool(FROZEN and not any(HERE.glob("unins*.exe")))
CLOUD_OTHERS = TD / "cloud_others"      # 다른 PC 에서 받아 온 기록 (PC아이디 폴더마다)


def other_records(stem):
    """다른 PC 기록 파일들 (예: kina_ledger → 각 PC 폴더의 kina_ledger.jsonl 또는 .dat — PC마다 확장자가 다를 수 있음)"""
    if not CLOUD_OTHERS.exists():
        return []
    return sorted(p for p in CLOUD_OTHERS.glob(f"*/{stem}.*") if p.suffix in (".jsonl", ".dat"))


def cloud_files():
    kt, dt = kina_module(), dungeon_module()
    return [kt.LEDGER, kt.seal_path(), dt.RUNS, ODE_LOG, DATA]


def other_records_in(dev, stem):
    return sorted(p for p in (CLOUD_OTHERS / dev).glob(f"{stem}.*") if p.suffix in (".json", ".dat"))


# 숙제 데이터 중 그 PC 에서만 맞는 것 → 다른 PC 상태를 받아도 이 PC 값 유지 (창 위치·크기, 단축키, G HUB, 배율·투명도)
LOCAL_KEYS = ("window", "settings_window", "report_window", "weekly_window")
LOCAL_UI = ("hkHomework", "hkAssets", "ghubSwitch", "scale", "opacity")


def game_seen(d):
    """이 숙제 데이터가 마지막으로 게임 접속을 본 시각 (캐릭터들의 마지막 접속 중 가장 늦은 것)"""
    return max((c.get("seen_ts") or 0 for c in (d.get("chars") or {}).values() if isinstance(c, dict)), default=0)


def cloud_take_latest(store):
    """게임은 동시에 두 곳에서 접속할 수 없음 → 게임 접속을 가장 나중에 본 PC 의 상태가 정답.
    다른 PC 가 이 PC 보다 나중에 게임을 봤으면 그 PC 의 숙제 데이터를 통째로 받아 이어 씀 (이 PC 전용 설정만 빼고).
    이 PC 에서 게임에 접속해 있으면 이 PC 가 더 최신이라 아무것도 안 바뀜"""
    if CLOUD is None:
        return
    best, best_ts = None, game_seen(store.d)
    for o in CLOUD.others():
        for f in other_records_in(o["id"], "tasks_data"):
            try:
                od = _kt.read_json(f)
            except Exception:
                log_error("cloud take read")
                continue
            ts = game_seen(od)
            if ts > best_ts:
                best, best_ts = od, ts
    if best is None:
        return
    with store.lock:
        if game_seen(store.d) >= best_ts:                # 그 사이 이 PC 에서 접속함
            return
        d = store.d
        keep = {k: d[k] for k in LOCAL_KEYS if k in d}
        ui_keep = {k: v for k, v in (d.get("ui") or {}).items() if k in LOCAL_UI}
        old_chars = d.get("chars") or {}
        for k, v in best.items():
            if k != "chars":
                d[k] = v
        chars = {}
        for k, c in (best.get("chars") or {}).items():   # 같은 캐릭터 dict 는 그대로 고침 (패킷 읽기 쪽이 잡고 있을 수 있어서)
            mine = old_chars.get(k)
            if isinstance(mine, dict):
                mine.clear()
                mine.update(c)
                chars[k] = mine
            else:
                chars[k] = c
        d["chars"] = chars
        d.update(keep)
        d["ui"] = {**(d.get("ui") or {}), **ui_keep}
    store.save()
    dlog("cloud: 다른 PC 상태 받음", time.strftime("%m-%d %H:%M", kst(best_ts)))


def cloud_init(store=None):
    global CLOUD
    try:
        import cloud_sync
        CLOUD = cloud_sync.Cloud(
            client_files=[HERE / "google_client.json", TD / "google_client.json", RES / "google_client.json"],
            token_file=TD / f"cloud_token{EXT}", device_file=TD / f"cloud_device{EXT}", files=cloud_files,
            read_json=_kt.read_json, write_json=_kt.write_json, log_error=log_error, version=VERSION,
            pull_dir=CLOUD_OTHERS, on_pull=lambda: (_report_cache.clear(), store and cloud_take_latest(store)),
            remember=not PORTABLE, exe_path=Path(sys.executable) if FROZEN else None)
        if PORTABLE:
            CLOUD.remember = False                       # 설치 안 한 실행파일(PC방): 로그인 유지 항상 끔 (스위치도 안 보임)
        CLOUD.start()
    except Exception:
        log_error("cloud init")


def cloud_leave():
    """'로그인 유지' 끈 PC(PC방)에서 끌 때: 로그인 정보만 버림 (원래 파일에 저장 안 함).
    revoke 는 안 함 — 같은 계정 다른 PC 로그인까지 풀림. 기록 파일은 그대로 둠 (PC방은 재부팅하면 초기화, 기록은 드라이브에 있음)"""
    if CLOUD is not None and not CLOUD.remember:
        CLOUD.logout(revoke=False)


def hard_exit(code=0):
    """프로그램 끝내기. 저장 안 된 기록을 먼저 쓰고, 트레이 아이콘을 지움 — 그냥 끝내면 알림 영역에 마우스를 올릴 때까지 빈 아이콘이 남음"""
    flush_all()
    if CLOUD is not None:
        try:
            CLOUD.flush(30)                              # 마지막 기록까지 구글 드라이브에 (30초 넘으면 포기)
            cloud_leave()                                # '로그인 유지' 끈 PC: 로그인 정보 버림
        except Exception:
            pass
    try:
        if TRAY is not None:
            TRAY.visible = False                         # 바로 지움 (stop 은 아이콘 스레드가 처리해서 늦을 수 있음)
            TRAY.stop()
    except Exception:
        pass
    os._exit(code)


# ======================= 초기화 (설정 > 프로그램) =======================
# 설치 버전(exe)에서만 됨: 개발 PC 는 키나·던전 기록을 아이온랩과 같이 써서 지우면 아이온랩 기록까지 사라짐
RESET_FILES = {
    "report": ["kina_ledger.jsonl", "kina_ledger_seal.json", "dungeon_runs.jsonl", "dungeon_raw.jsonl",
               "kina_ledger.dat", "kina_ledger_seal.dat", "dungeon_runs.dat", "dungeon_raw.dat"],            # 결산 (키나·던전 기록)
    "all": ["kina_ledger.jsonl", "kina_ledger_seal.json", "dungeon_runs.jsonl", "dungeon_raw.jsonl", "tasks_data.json",  # 전체 (+캐릭터·숙제·재산·설정)
            "ode_log.jsonl", "tasks_unknown.jsonl", "kina_asked.json",
            "kina_ledger.dat", "kina_ledger_seal.dat", "dungeon_runs.dat", "dungeon_raw.dat", "tasks_data.dat",
            "ode_log.dat", "tasks_unknown.dat", "kina_asked.dat",
            ],
}
RESETTING = False        # 초기화 중: 기록 저장을 막아서 옮긴 파일이 다시 생기지 않게


def reset_data(kind):
    """기록 파일을 exe 옆 '초기화_백업_날짜시간' 폴더로 옮기고(지우지 않음 → 되살릴 수 있음) 프로그램을 다시 켬"""
    global RESETTING
    if not FROZEN:
        return {"ok": False, "error": "설치한 데바로그에서만 할 수 있어요"}
    names = RESET_FILES.get(kind)
    if not names:
        return {"ok": False, "error": "알 수 없는 초기화예요"}
    flush_all()                                          # 저장 안 된 기록을 먼저 씀 (옮기는 백업에도 최신이 들어가게)
    RESETTING = True
    dst = HERE / time.strftime("초기화_백업_%Y%m%d_%H%M%S", kst())
    moved = []
    try:
        dst.mkdir(exist_ok=True)
        for n in names:
            if (HERE / n).exists():
                shutil.move(str(HERE / n), str(dst / n))
                moved.append(n)
    except Exception as e:
        log_error("reset_data")
        for n in moved:                                  # 중간에 실패하면 옮긴 것을 되돌림
            try:
                shutil.move(str(dst / n), str(HERE / n))
            except Exception:
                pass
        RESETTING = False
        return {"ok": False, "error": f"초기화하지 못했어요: {e}"}
    dlog("reset_data", kind, moved, str(dst))
    # 다시 켜기: 지금 프로그램이 끝나면 새로 실행 (관리자 권한은 그대로 물려받아 확인 창 없음)
    exe = str(sys.executable).replace("'", "''")
    ps = f"Wait-Process -Id {os.getpid()} -Timeout 20 -ErrorAction SilentlyContinue; Start-Process -FilePath '{exe}'"
    try:
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")   # 새 exe 가 이 exe 의 임시 폴더(_MEI)를 물려받지 않게
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=0x08000000, env=env)   # CREATE_NO_WINDOW
    except Exception:
        log_error("reset_data restart")
    threading.Timer(0.8, hard_exit).start()              # 응답을 보낸 뒤 끝냄
    return {"ok": True, "moved": moved, "backup": str(dst)}


AUTOSTART_TASK = "DAEVA LOG autostart"


def _ps(script):
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                          capture_output=True, encoding="mbcs", errors="replace", creationflags=0x08000000, timeout=20)


def autostart_on():
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", AUTOSTART_TASK], capture_output=True,
                           creationflags=0x08000000, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def set_autostart(on):
    q = lambda v: "'" + str(v).replace("'", "''") + "'"
    if not on:
        _ps(f"Unregister-ScheduledTask -TaskName {q(AUTOSTART_TASK)} -Confirm:$false")
        return autostart_on()
    if FROZEN:                                   # exe: exe 자기 자신
        exe, args, wd = sys.executable, "", Path(sys.executable).parent
    else:                                        # 개발: 창 없는 pythonw 로 aion_tasks.py
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe, args, wd = (pyw if pyw.exists() else Path(sys.executable)), f'"{Path(__file__).resolve()}"', Path(__file__).resolve().parent
    r = _ps(f"""$a = New-ScheduledTaskAction -Execute {q(exe)} {f"-Argument {q(args)}" if args else ""} -WorkingDirectory {q(wd)}
$t = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\\$env:USERNAME"
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -RunLevel Highest -LogonType Interactive
Register-ScheduledTask -TaskName {q(AUTOSTART_TASK)} -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null""")
    if r.returncode != 0:
        dlog("autostart error", r.stderr[:300])
    return autostart_on()


def backfill_shop(store):
    """켤 때마다 이번 주 상점 구매 수·오드 에너지 구매/변환 수를 기록에서 처음부터 다시 셈 (같은 구매를 두 번 세지 않게)
    - 숙제관리 기록(ode_log.jsonl): 숙제관리가 켜져 있을 때 본 구매
    - 아이온랩 키나 기록(kina_ledger.jsonl, 개발 PC 만): 숙제관리를 켜기 전에 산 것.
      숙제관리 기록에 같은 캐릭터·같은 아이템이 10초 안에 있으면 같은 구매라서 뺌"""
    d = store.d
    try:
        ws = week_start()
        shop, conv, buy, live = {}, {}, {}, []
        for olog in [p for p in [ODE_LOG] + other_records("ode_log") if p.exists()]:   # 이 PC + 다른 PC
            with olog.open(encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(_kt.dec_text(line))
                    except ValueError:
                        continue
                    if e.get("t", 0) < ws or not e.get("char") or "item" not in e:
                        continue
                    kind, key, tpl, n = e.get("kind", ""), e["char"], int(e["item"]), int(e.get("count") or 0)
                    if kind == "상점 구매" or (kind == "오드 에너지 상점 구매" and not is_ode(tpl)):
                        s = shop.setdefault(key, {})       # 예전에 오드로 잘못 센 '오드 아님' 아이템도 여기로
                        s[str(tpl)] = s.get(str(tpl), 0) + n
                        live.append((key, tpl, e["t"]))
                    elif kind == "오드 에너지 상점 구매":
                        buy[key] = buy.get(key, 0) + n
                        live.append((key, tpl, e["t"]))
                    elif kind == "오드 에너지 물질 변환" and is_ode(tpl):
                        conv[key] = conv.get(key, 0) + n
        ledger = LD / "kina_ledger.jsonl"
        if not FROZEN and ledger.exists():
            with ledger.open(encoding="utf-8") as f:
                for line in f:
                    if '568C' not in line:
                        continue
                    e = expand_entry(json.loads(line))
                    t = e.get("t", 0)
                    if t < ws or e.get("delta", 0) >= 0 or "0x568A" in e.get("ops", []):
                        continue
                    key = e.get("char")
                    if not key or key not in d["chars"]:
                        continue
                    for it in e.get("items", []):
                        if it.get("cnt", 0) <= 0:
                            continue
                        tpl = int(it["tpl"])
                        if any(k == key and lt == tpl and abs(lt_t - t) <= 10 for k, lt, lt_t in live):
                            continue                       # 숙제관리가 이미 센 구매
                        s = shop.setdefault(key, {})
                        s[str(tpl)] = s.get(str(tpl), 0) + it["cnt"]
        for key, c in d["chars"].items():
            c["shop_week"] = {"week": ws, "items": shop.get(key, {})}
            ow = c.get("ode_week")
            if ow and ow.get("week") == ws:
                ow["conv"], ow["buy"] = conv.get(key, 0), buy.get(key, 0)
        d.pop("shop_backfill", None)                   # 예전 방식(이미 채운 기록 목록)은 이제 필요 없음
        store.save()
    except Exception as e:
        dlog("backfill error", repr(e))


def build_weekly(store):
    d = store.d
    w, marks = weekly_store(d)
    ws = week_start()
    items = [dict(i, builtin=True) for i in WEEKLY_BUILTIN + devapass_items(d) if i["id"] not in w["hidden"]] + \
            [dict(i, builtin=False) for i in w["items"]]
    for it in items:
        if w["names"].get(it["id"]):
            it["name"] = w["names"][it["id"]]
    chars, values, server = [], {}, {}
    buy_over = conv_over = 0
    item_sum = {}                               # 서버 칸 item: 항목 = 모든 캐릭터 구매 수 합
    for key, c in ordered_chars(d):
        ow = c.get("ode_week") or {}
        auto = ({"conv": ow.get("conv", 0), "buy": ow.get("buy", 0)} if ow.get("week") == ws else {"conv": 0, "buy": 0})
        sw = c.get("shop_week") or {}
        if sw.get("week") == ws:
            for tpl, n in (sw.get("items") or {}).items():
                auto["item:" + tpl] = n
                item_sum["item:" + tpl] = item_sum.get("item:" + tpl, 0) + n
        dp = c.get("devapass") or {}
        if dp.get("week") == ws:                # 지난 주 값이면 초기화된 걸로 봄 (0)
            for pid, n in (dp.get("exp") or {}).items():
                auto["pass:" + pid] = n
        sp = c.get("season_pts") or {}
        if sp:
            auto["season"] = sp.get("v", 0) if sp.get("week") == ws else 0
        buy_over += max(0, auto["buy"] - 4)    # 캐릭터 몫 4개를 넘게 산 건 서버 몫으로 봄
        conv_over += max(0, auto["conv"] - 4)  # 물질 변환도 같음
        m = marks.get(key, {})
        v = {}
        for it in items:
            if it["scope"] != "char":
                continue
            if it.get("kind") == "exp":          # 데바패스: 접속 기록이 없으면 None(—), 손 보정 없음
                v[it["id"]] = ((auto[it["auto"]] if it.get("capUnknown") else min(auto[it["auto"]], it["max"])) if it["auto"] in auto
                               else None if it["auto"] == "season" else 0 if dp.get("exp") else None)
                continue
            base = min(auto.get(it.get("auto"), 0), it["max"]) if it.get("auto") else 0
            v[it["id"]] = max(0, min(it["max"], base + m.get(it["id"], 0)))
        values[key] = v
        chars.append({"key": key, "name": c.get("name") or key, "job": JOBS.get(c.get("job_code")) or c.get("job")})
    m = marks.get("server", {})
    for it in items:
        if it["scope"] == "server":
            over = {"buy_server": buy_over, "conv_server": conv_over, **item_sum}.get(it.get("auto"), 0)
            base = min(over, it["max"])
            server[it["id"]] = max(0, min(it["max"], base + m.get(it["id"], 0)))
    end = ws + WEEK
    kst = lambda t: time.strftime("%m/%d", time.gmtime(t + 9 * 3600))     # 게임(한국) 날짜
    return {"week": f"{kst(ws)}(수) 05:00 ~ {kst(end)}(수) 05:00",
            "items": items, "chars": chars, "values": values, "server": server, "notes": game_data_notes(),
            "resetAlert": reset_alert_info(d),
            "server_name": max((c.get("server") or "" for _, c in ordered_chars(d)),
                               key=lambda n: sum(1 for _, x in ordered_chars(d) if x.get("server") == n), default="서버")}


# ======================= 주간 결산 (아이온랩 kina_ledger.jsonl) =======================
WEEK = 7 * 86400
WEEK_ANCHOR = 1796155200           # 2026-12-01(화) 20:00 UTC = 수요일 05:00 한국 (주간 초기화) 기준점


def week_start(offset=0):
    """이번 주(수요일 05:00 한국시간 시작) + offset 주"""
    now = time.time()
    k = (now - WEEK_ANCHOR) // WEEK
    return WEEK_ANCHOR + (k + offset) * WEEK


_report_cache = {}


def _stat_key(p):
    try:
        st = Path(p).stat()
        return st.st_size, st.st_mtime_ns
    except Exception:
        return None


def build_report(offset, char="", order=()):
    """결산. 장부·규칙·던전 기록·이름 파일이 그대로면 저장해 둔 결과를 돌려줌 (이번 주는 '지난 주 같은 시점' 비교 때문에 5분마다 새로)"""
    try:
        kt = kina_module()
    except Exception:
        return {"error": "결산을 불러오지 못했어요. 프로그램을 다시 켜 주세요"}
    key = (offset, char, tuple(order), _stat_key(kt.LEDGER), _stat_key(kt.RULES), _stat_key(dungeon_module().RUNS),
           _stat_key(LD / "item_names.json"), _stat_key(getattr(kt, "CRAFT", LD / "craft_items.json")), int(week_start()),
           tuple(_stat_key(p) for p in other_records("kina_ledger") + other_records("dungeon_runs")), int(time.time() // 300) if offset == 0 else 0)
    hit = _report_cache.get(key)
    if hit is not None:
        return hit
    out = _build_report(kt, offset, char, order)
    if "error" not in out:
        if len(_report_cache) > 8:
            _report_cache.clear()
        _report_cache[key] = out
    return out


def shown_name(n):
    """화면에 쓸 수 있는 이름인가 (자동으로 붙은 '상점 물품(533460001)' 처럼 번호가 든 이름은 모르는 것으로)"""
    return bool(n) and not re.search(r"\d{6,}", str(n))


def row_items(items, *name_maps):
    """내역 줄의 아이템 글: 이름 아는 것만 이름으로 (최대 4개), 모르는 건 번호 없이 '이름 모르는 아이템 N종' (사용자 2026-12-15: 번호는 화면에 안 보임)"""
    def nm(tpl):
        for m in name_maps:
            if shown_name(m.get(str(tpl))):
                return m[str(tpl)]
    known = [f"{nm(i['tpl'])} {i['cnt']:+}" for i in items if nm(i["tpl"])]
    unk = sum(1 for i in items if not nm(i["tpl"]))
    return known[:4] + ([f"이름 모르는 아이템 {unk}종"] if unk else [])


def craft_used_text(used, nm):
    """재료 글: 아는 이름은 이름으로, 모르는 건 번호 없이 '이름 모르는 재료 3종 (5·6·3개)'"""
    known = [f"{nm(u['tpl'])} {abs(u['cnt'])}개" for u in used if nm(u["tpl"])]
    unk = [abs(u["cnt"]) for u in used if not nm(u["tpl"])]
    if unk:
        known.append(f"이름 모르는 재료 {len(unk)}종 ({'·'.join(str(n) for n in unk)}개)" if len(unk) > 1 else f"이름 모르는 재료 {unk[0]}개")
    return ", ".join(known)


def build_crafts(craft, names, start, end, char=""):
    """제작 기록(craft_items) → 이번 주 도안별 줄 {이름, 판 수, 성공/대성공/실패, 만든 개수, 키나} + 이름 물어볼 아이템.
    실패한 판은 아이템이 없어서 같은 도안에서 나온 아이템(성공 것 먼저) 이름으로 묶음"""
    nm = lambda tpl: next((n for n in (craft["names"].get(str(tpl)), names.get(str(tpl))) if shown_name(n)), None)
    out_of = {}                                 # 도안 → 성공 때 나온 아이템 (없으면 아무 결과 아이템)
    for c in craft["log"]:
        for m in c.get("made") or []:
            if c.get("res") == "성공" or c.get("recipe") not in out_of:
                out_of[c.get("recipe")] = m["tpl"]
    groups, lst, ask = {}, [], {}
    for c in craft["log"]:
        if not (start <= c.get("t", 0) < end) or (char and c.get("char") != char):
            continue
        made = c.get("made") or []
        main = out_of.get(c.get("recipe"))
        name = nm(main) if main else None
        lst.append({"t": c["t"], "char": c.get("char"), "name": ", ".join(n for n in (nm(m["tpl"]) for m in made) if n) or name})
        res_now = {"대성공": "콤보"}.get(c.get("res"), c.get("res"))
        for m in made:                          # 이름 모르는 결과물 → 물어볼 때 힌트(성공/콤보 결과, 재료, 같은 도안의 다른 결과)
            tpl = m["tpl"]
            if nm(tpl) or tpl in ask:
                continue
            others = {nm(o["tpl"]) for x in craft["log"] if x.get("recipe") == c.get("recipe")
                      for o in x.get("made") or [] if o["tpl"] != tpl and nm(o["tpl"])}
            ask[tpl] = {"tpl": tpl, "char": (c.get("char") or "").split("[")[0], "time": time.strftime("%m-%d %H:%M", kst(c["t"])),
                        "kind": f"{res_now} 결과물" if res_now in ("성공", "콤보") else "결과물", "cnt": m["cnt"],
                        "used": craft_used_text(c.get("used") or [], nm),
                        "others": sorted(others)}
        g = groups.setdefault(c.get("recipe"), {"name": name or "이름 모르는 제작",   # 화면엔 아이템 번호를 안 보임 (사용자 2026-12-15)
                                                "n": 0, "res": {}, "made": {}, "kina": 0, "bound": 0, "last": ""})
        g["n"] += 1
        r = {"대성공": "콤보"}.get(c.get("res"), c.get("res") or "결과 모름")   # 예전 이름 (2026-12-15 오후 잠깐 '대성공'으로 적음)
        g["res"][r] = g["res"].get(r, 0) + 1
        for m in made:
            k = nm(m["tpl"]) or "이름 모르는 아이템"
            g["made"][k] = g["made"].get(k, 0) + m["cnt"]
        for cur in ("kina", "bound"):
            g[cur] += -int((c.get("kina") or {}).get(cur, 0))
        g["last"] = max(g["last"], c.get("time", ""))
    return {"groups": sorted(groups.values(), key=lambda g: g["last"], reverse=True), "_list": lst}, list(ask.values())


def _build_report(kt, offset, char="", order=()):
    start = week_start(offset)
    end = start + WEEK
    rules = kt.load_rules()
    try:
        f = LD / "item_names.json"
        if not f.exists():
            f = RES / "item_names.json"
        names = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        names = {}
    wk = "월화수목금토일"
    days = [{"day": time.strftime("%m/%d", kst(start + i * 86400 + 3600)) +
             f"({wk[kst(start + i * 86400 + 3600).tm_wday]})",
             "kina": [0, 0], "bound": [0, 0]} for i in range(7)]
    cats, rows, agg, week_entries = {}, [], {}, []
    craft = kt.load_craft() if hasattr(kt, "load_craft") else {"log": [], "names": {}}
    craft_rows, craft_ask = build_crafts(craft, names, start, end, char)
    t0 = start - 6 * WEEK                       # 7주 (주간별 그래프) 시작
    trend = [{"start": time.strftime("%m/%d", kst(t0 + i * WEEK + 3600)),
              "kina": [0, 0], "bound": [0, 0]} for i in range(7)]
    prev_end = time.time() - WEEK if offset == 0 else start     # 이번 주면 지난 주 '같은 시점까지'
    prev = {"kina": [0, 0], "bound": [0, 0]}
    char_seen = {}
    verify = {"ok": 0, "pre": 0, "bad": 0, "tail": "ok"}
    others = other_records(kt.LEDGER.stem)           # 다른 PC 기록 (PC방은 이 PC 장부가 아직 없을 수 있음)
    if kt.LEDGER.exists() or others:
        lines, sts = [], []
        if kt.LEDGER.exists():
            vr = kt.verify_ledger()                   # 서명 검사 (쓰는 중인 순간이면 한 번 더 읽음)
            lines, sts = vr.pop("lines"), vr.pop("statuses")
            verify = vr       # 다른 PC(PC방 등) 기록도 같이 — 서명은 PC마다 따로 검사
        for p in others:
            try:
                ol = kt.split_lines(p.read_bytes())
            except OSError:
                continue
            lines, sts = lines + ol, sts + kt.check_lines(ol)
        if others:                                   # 시각 순서로 (한 PC 기록 뒤에 다른 PC 기록이 붙지 않게)
            tm = re.compile(r'"t":\s*([\d.]+)')
            order = sorted(range(len(lines)), key=lambda i: float((tm.search(lines[i]) or [0, 0])[1]))
            lines, sts = [lines[i] for i in order], [sts[i] for i in order]
        if True:
            for line, st in zip(lines, sts):
                try:
                    e = kt.expand(json.loads(line)) if hasattr(kt, "expand") else json.loads(line)
                except Exception:
                    continue
                t = e.get("t", 0)
                if not (t0 <= t < end):
                    continue
                ck = e.get("char") or ""
                char_seen[ck] = max(char_seen.get(ck, 0), t)
                if char and ck != char:
                    continue
                cur, dv = e.get("cur"), int(e.get("delta", 0))
                if cur not in ("kina", "bound") or is_gap(e):   # 잔액 맞춤 = 실제 거래 아님 → 결산에서 뺌
                    continue
                idx = 0 if dv > 0 else 1
                trend[int((t - t0) // WEEK)][cur][idx] += abs(dv)
                if start - WEEK <= t < prev_end:
                    prev[cur][idx] += abs(dv)
                if t < start:
                    continue
                cat = kt.classify(e, rules)
                label = ""
                if cat == "제작":               # 같은 순간 시작한 제작의 아이템 이름
                    cr = next((c for c in craft_rows["_list"] if abs(c["t"] - t) <= 3 and c["char"] == ck), None)
                    if cr and cr.get("name"):
                        label = "제작: " + cr["name"]
                week_entries.append(e)
                days[int((t - start) // 86400)][cur][idx] += abs(dv)
                cc = cats.setdefault(cat, {"kina": [0, 0], "bound": [0, 0], "n": 0})
                cc[cur][idx] += abs(dv)
                cc["n"] += e.get("n", 1)
                cn = ck.split("[")[0]
                ak = (int((t - start) // 86400), cat, cur, 1 if dv > 0 else -1, cn)   # TOP3·사용처용 합계 (내역 줄 수와 상관없이 전부)
                a = agg.setdefault(ak, [0, 0])
                a[0] += abs(dv)
                a[1] += e.get("n", 1)
                row = {"t": t, "time": time.strftime("%Y-%m-%d %H:%M:%S", kst(t)), "char": (e.get("char") or "").split("[")[0],
                # time = 한국 시간으로 다시 만듦 (예전 줄은 PC 시간대로 적혀 있음)
                       "cur": cur, "delta": dv, "cat": cat, "n": e.get("n", 1),
                       "items": row_items(e.get("items", []), craft["names"], names)}
                if label:
                    row["label"] = label
                if st == "bad":                  # 서명이 안 맞음 = 파일을 손으로 고친 줄
                    row["bad"] = True
                if "t_end" in e:                 # 사냥 묶음: 끝 시각·사냥한 분
                    row["end"] = time.strftime("%H:%M", kst(e["t_end"]))
                    row["mins"] = max(1, round((e["t_end"] - t) / 60))
                rows.append(row)
    rows.sort(key=lambda r: -r["t"])
    tot = {k: [sum(d[k][0] for d in days), sum(d[k][1] for d in days)] for k in ("kina", "bound")}
    return {"start": time.strftime("%Y-%m-%d %H:%M", kst(start)),
            "end": time.strftime("%Y-%m-%d %H:%M", kst(end)),
            "offset": offset, "start_ts": start, "days": days, "verify": verify, "cats": cats, "rows": rows[:2000], "total": tot,
            "unknown": kt.unknown_groups(week_entries, rules) if hasattr(kt, "unknown_groups") else [],
            "names": kt.known_names(rules) if hasattr(kt, "known_names") else [],
            "craftAsk": craft_ask, "crafts": craft_rows["groups"],
            "agg": [{"day": k[0], "cat": k[1], "cur": k[2], "sign": k[3], "char": k[4], "sum": v[0], "n": v[1]}
                    for k, v in agg.items()],
            "dungeons": build_dungeons(start, end, week_entries, char),
            "trend": trend, "prev": prev, "prevPartial": offset == 0, "char": char,
            # 캐릭터 순서 = 메인 화면 순서, 목록에 없는 캐릭터는 그 뒤에 최근 순
            "chars": [{"key": k, "name": k.split("[")[0]} for k in
                      [k for k in order if k in char_seen] + sorted((k for k in char_seen if k not in order), key=lambda k: -char_seen[k]) if k]}


DUNGEON_REWARD_WAIT = 30     # 클리어 보상(0x5712)은 던전이 끝나고 5~14초 뒤에 옴 → 끝난 뒤 30초 안 것만 그 판 보상


DUNGEON_REPORT_CATS = ("원정", "초월", "성역")   # 결산 던전 수익에 보일 종류


def build_dungeons(start, end, entries, char=""):
    """던전 수익: 아이온랩 dungeon_runs.jsonl(판마다 깬 시간) + 키나 기록의 클리어 보상 → 던전별 판당·시간당 키나.
    시간 = 던전 안에서 깬 시간만 (입장 대기·이동 빠짐)"""
    files = [f for f in [dungeon_module().RUNS] + other_records("dungeon_runs") if f.exists()]   # 이 PC + 다른 PC
    if not files:
        return []
    unk_dun = {}
    names = {}
    for nf in (LD / "dungeon_names.json", RES / "dungeon_names.json"):     # exe 는 안에 든 이름 파일
        try:
            names = json.loads(nf.read_text(encoding="utf-8"))
            break
        except Exception:
            continue
    rewards = {}
    for e in entries:                       # 캐릭터별 클리어 보상 기록
        if "0x5712" in (e.get("ops") or []) and int(e.get("delta", 0)) > 0:
            rewards.setdefault(e.get("char"), []).append(e)
    out = {}
    for line in (ln for f in files for ln in f.open(encoding="utf-8")):
            try:
                r = json.loads(_kt.dec_text(line))
                # 새 기록은 시각(t)이 같이 있음. 예전 기록(t 없음)은 PC 시간대로 적힌 글자라 PC 시간대로 읽음
                t = r["t"] if "t" in r else time.mktime(time.strptime(r["time"], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue
            if not (start <= t < end) or r.get("how") != "clear" or (char and r.get("char") != char):
                continue
            if not r.get("limit"):                   # 제한 시간 없는 곳 = 퀘스트용 인스턴스·악몽 → 던전 수익에서 뺌 (사용자 2026-12-15)
                continue
            n = names.get(str(r.get("dungeon")))
            if (n or {}).get("cat") not in DUNGEON_REPORT_CATS:   # 원정·초월·성역만 (사용자 2026-12-15) — 이름 모르는 곳도 뺌
                continue
            name = f"{n['name']} {n.get('diff') or ''}".strip() if n else r.get("name")
            if not shown_name(name) or re.match(r"던전 \d+", name):   # 이름 모르는 던전 (자동 이름 "던전 7" 포함): 번호 대신 '이름 모르는 던전 A·B…' (던전마다 따로 묶임)
                k = unk_dun.setdefault(r.get("dungeon"), len(unk_dun))
                name = "이름 모르는 던전 " + (chr(65 + k) if k < 26 else str(k + 1))
            g = out.setdefault(name, {"name": name, "cat": (n or {}).get("cat") or r.get("cat"), "n": 0, "sec": 0.0,
                                      "kina": 0, "bound": 0, "chars": {}})
            g["n"] += 1
            g["sec"] += float(r.get("elapsed") or 0)
            ch = (r.get("char") or "").split("[")[0]
            g["chars"][ch] = g["chars"].get(ch, 0) + 1
            for e in rewards.get(r.get("char"), []):
                if 0 <= e.get("t", 0) - t <= DUNGEON_REWARD_WAIT and not e.get("_used"):
                    e["_used"] = True                # 한 보상은 한 판에만
                    g["kina" if e.get("cur") == "kina" else "bound"] += int(e["delta"])
    for g in out.values():
        g["perHour"] = round((g["kina"] + g["bound"]) / g["sec"] * 3600) if g["sec"] > 0 else 0
    return sorted(out.values(), key=lambda g: -g["perHour"])


# ======================= 창 (Edge 앱 창) =======================
user32 = ctypes.windll.user32 if os.name == "nt" else None


def parse_hotkey(text):
    """'Ctrl+Alt+Q' → (RegisterHotKey 조합키, 가상 키) — 길게 눌러도 한 번만(0x4000)"""
    mod, vk = 0x4000, 0
    for part in str(text).split("+"):
        p = part.strip().upper()
        if p == "CTRL":
            mod |= 0x0002
        elif p == "ALT":
            mod |= 0x0001
        elif p == "SHIFT":
            mod |= 0x0004
        elif len(p) == 1:
            vk = ord(p)
        elif p.startswith("F") and p[1:].isdigit():
            vk = 0x70 + int(p[1:]) - 1
    return mod, vk


def set_window_opacity(hwnd, percent):
    """창 전체 투명도 (100 = 불투명)"""
    GWL_EXSTYLE, WS_EX_LAYERED, LWA_ALPHA = -20, 0x80000, 0x2
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if percent >= 100:
        if style & WS_EX_LAYERED:
            user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
        return
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
    user32.SetLayeredWindowAttributes(hwnd, 0, int(255 * percent / 100), LWA_ALPHA)


def game_window_exists():
    """아이온2 게임 창이 떠 있는지 (창 제목에 AION2 + 프로그램 이름 Aion2.exe). 입력·메모리는 건드리지 않음"""
    found = []
    kernel32 = ctypes.windll.kernel32

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if "AION2" in buf.value.upper() and not buf.value.startswith(WINDOW_TITLE):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                h = kernel32.OpenProcess(0x1000, False, pid.value)      # PROCESS_QUERY_LIMITED_INFORMATION
                if h:
                    path = ctypes.create_unicode_buffer(520)
                    size = wintypes.DWORD(520)
                    if kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)) and path.value.lower().endswith("aion2.exe"):
                        found.append(hwnd)
                    kernel32.CloseHandle(h)
        return not found
    user32.EnumWindows(cb, 0)
    return bool(found)


def find_window():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.strip() == WINDOW_TITLE and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def set_topmost(on):
    hwnd = find_window()
    if hwnd:
        user32.SetWindowPos(hwnd, -1 if on else -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)


DEBUG_LOG = TD / "window_debug.log"


DEBUG_ON = False      # 창·패킷 진단 기록 (확인 끝나서 꺼 둠). 꺼져 있어도 오류·실패 줄은 남김


def dlog(*a):
    text = " ".join(str(x) for x in a)
    if not DEBUG_ON and "error" not in text and "fail" not in text and not text.startswith(("ghub", "login")):   # G HUB 전환 결과는 늘 남김 (가끔 안 바뀌는 원인 확인용)
        return
    append_capped(DEBUG_LOG, time.strftime("%Y-%m-%d %H:%M:%S ", kst()) + text + "\n")


def dwm_clean(hwnd):
    """윈도우가 창 둘레에 그리는 회색 테두리·그림자·작은 둥근 모서리를 끔 (카드 모양 자르기 밖으로 네모 테두리가 보임)"""
    try:
        dwm = ctypes.windll.dwmapi
        res = []
        off = ctypes.c_int(1)                            # DWMNCRP_DISABLED: 테두리·그림자 같은 창 틀 그리기 끔
        res.append(dwm.DwmSetWindowAttribute(hwnd, 2, ctypes.byref(off), 4))          # DWMWA_NCRENDERING_POLICY
        none = ctypes.c_uint(0xFFFFFFFE)                 # DWMWA_COLOR_NONE
        res.append(dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(none), 4))        # DWMWA_BORDER_COLOR (윈도우 11)
        nr = ctypes.c_int(1)                             # DWMWCP_DONOTROUND
        res.append(dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(nr), 4))          # DWMWA_WINDOW_CORNER_PREFERENCE
        if not getattr(dwm_clean, "logged", False):
            dlog("dwm", [hex(r & 0xFFFFFFFF) for r in res])
            dwm_clean.logged = True
    except Exception as e:
        dlog("dwm error", repr(e))


LAST_REGION = {}
SNAP_PX = 16          # 화면 가장자리에서 이 거리 안으로 끌어오면 착 붙음 (자석)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def snap_width(hwnd, w):
    """오른쪽 끝을 잡고 너비를 늘릴 때 화면 오른쪽 가장자리 가까우면 딱 붙임"""
    try:
        wr = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        try:
            scale = user32.GetDpiForWindow(hwnd) / 96 or 1
        except Exception:
            scale = 1
        mon = user32.MonitorFromWindow(hwnd, 2)                  # MONITOR_DEFAULTTONEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return w
        left, R = wr.left / scale, mi.rcWork.right / scale
        if abs(left + w - R) <= SNAP_PX:
            w = R - left
        return int(round(w))
    except Exception as e:
        dlog("snap error", repr(e))
        return w


def snap_to_edges(hwnd, x, y):
    """끌어서 옮길 때 화면(작업 표시줄 뺀 영역) 가장자리 가까우면 딱 붙임. 좌표는 창 이동 단위 그대로"""
    try:
        wr = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        try:
            scale = user32.GetDpiForWindow(hwnd) / 96 or 1
        except Exception:
            scale = 1
        w, h = (wr.right - wr.left) / scale, (wr.bottom - wr.top) / scale
        pt = wintypes.POINT(int((x + w / 2) * scale), int((y + h / 2) * scale))
        mon = user32.MonitorFromPoint(pt, 2)                     # MONITOR_DEFAULTTONEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return x, y
        L, T = mi.rcWork.left / scale, mi.rcWork.top / scale
        R, B = mi.rcWork.right / scale, mi.rcWork.bottom / scale
        if abs(x - L) <= SNAP_PX:
            x = L
        elif abs(x + w - R) <= SNAP_PX:
            x = R - w
        if abs(y - T) <= SNAP_PX:
            y = T
        elif abs(y + h - B) <= SNAP_PX:
            y = B - h
        return int(round(x)), int(round(y))
    except Exception as e:
        dlog("snap error", repr(e))
        return x, y


def on_screen_xy(x, y):
    """저장된 창 위치가 지금 모니터 위에 있으면 그대로, 화면 밖이면 (None, None) → 창이 화면 가운데에 뜸.
    (듀얼 모니터 배치를 바꾸면 예전 좌표가 아무 모니터에도 안 걸려 창이 안 보이던 것 막기)"""
    if x is None or y is None:
        return None, None
    try:
        try:
            scale = user32.GetDpiForSystem() / 96 or 1
        except Exception:
            scale = 1
        pt = wintypes.POINT(int((x + 60) * scale), int((y + 15) * scale))   # 창 위쪽 끌기 영역 근처
        if user32.MonitorFromPoint(pt, 0):                                   # MONITOR_DEFAULTTONULL
            return x, y
        return None, None
    except Exception as e:
        dlog("on_screen error", repr(e))
        return x, y


def reapply_region(hwnd, delay=0.15):
    """창 크기를 바꾸면 pywebview 가 잘라 둔 모양을 지워 버려서(네모 창 + 테두리), 바꾼 뒤 다시 자름"""
    if not LAST_REGION:
        return
    t = threading.Timer(delay, lambda: apply_region(LAST_REGION["rects"], LAST_REGION["dpr"], hwnd))
    t.daemon = True
    t.start()


def apply_region(rects, dpr, hwnd=None):
    """A2DIL 처럼 카드 모양대로 창을 잘라서 카드 사이 빈 곳을 없앰 (우리 창만)"""
    LAST_REGION.update(rects=rects, dpr=dpr)
    hwnd = hwnd or find_window()
    wr, cr = wintypes.RECT(), wintypes.RECT()
    if hwnd:
        user32.GetWindowRect(hwnd, ctypes.byref(wr))
        user32.GetClientRect(hwnd, ctypes.byref(cr))
    dlog("region hwnd", hwnd, "dpr", dpr, "win", (wr.left, wr.top, wr.right - wr.left, wr.bottom - wr.top),
         "client", (cr.right, cr.bottom), "rects", [(r["left"], r["top"], r["width"], r["height"], r.get("radius")) for r in rects][:12])
    if not hwnd:
        return
    dwm_clean(hwnd)
    if not rects:
        user32.SetWindowRgn(hwnd, None, True)
        return
    gdi32 = ctypes.windll.gdi32
    rgn = gdi32.CreateRectRgn(0, 0, 0, 0)
    for r in rects:
        x, y = round(r["left"] * dpr), round(r["top"] * dpr)
        x2, y2 = round((r["left"] + r["width"]) * dpr), round((r["top"] + r["height"]) * dpr)
        rad = max(0, round(r.get("radius", 0) * dpr * 2)) if r.get("radius") else 0     # 카드 CSS 둥글기 그대로 (테두리가 안 잘리게)
        sub = gdi32.CreateRoundRectRgn(x, y, x2 + 1, y2 + 1, rad, rad)   # 오른쪽·아래 끝 픽셀(테두리)까지 포함
        gdi32.CombineRgn(rgn, rgn, sub, 2)       # RGN_OR
        gdi32.DeleteObject(sub)
    ok = user32.SetWindowRgn(hwnd, rgn, True)    # 영역은 윈도우가 가져감 (따로 지우지 않음)
    dlog("SetWindowRgn", ok)


def round_window(win, radius=10, delay=0.2):
    """작은 창(결산·주간·설정): 윈도우 회색 테두리를 끄고, 화면 카드 모서리(radius px)대로 둥글게 잘라
    모서리 바깥에 보이던 네모 배경·테두리를 없앰. 크기를 바꿀 때마다 다시 불러야 함"""
    def do():
        try:
            hwnd = int(win.native.Handle.ToInt64())
        except Exception as e:
            dlog("round_window handle error", repr(e))
            return
        try:
            dwm_clean(hwnd)
            cr = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(cr))
            try:
                dpr = user32.GetDpiForWindow(hwnd) / 96 or 1
            except Exception:
                dpr = 1
            rad = max(2, round(radius * dpr * 2))
            rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, cr.right + 1, cr.bottom + 1, rad, rad)
            user32.SetWindowRgn(hwnd, rgn, True)
        except Exception as e:
            dlog("round_window error", repr(e))
    t = threading.Timer(delay, do)
    t.daemon = True
    t.start()


def hook_round(win, radius):
    """창이 처음 보일 때 둥글게 자르기"""
    try:
        win.events.shown += lambda: round_window(win, radius, 0.3)
    except Exception as e:
        dlog("hook_round error", repr(e))


def find_edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return shutil.which("msedge")


# ======================= 웹 서버 =======================
class App:
    def __init__(self):
        game_data(force=True)                      # 시즌마다 바뀌는 값 (game_data.json)
        self.store = Store()
        self.sniffer = Sniffer(self.store, lambda: None)
        backfill_shop(self.store)                  # 숙제관리 켜기 전에 상점에서 산 것 (아이온랩 기록)
        self.topmost = self.store.d.get("topmost", True)

    def handler(self):
        app = self
        types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".jpg": "image/jpeg", ".woff2": "font/woff2", ".json": "application/json"}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body, ctype):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self.trusted():
                    return self.send(403, b"forbidden", "text/plain")
                path = self.path.split("?")[0]
                if path == "/api/show":                 # 두 번째로 켠 데바로그가 보냄 → 숨어 있던 창을 앞으로
                    try:
                        app.hidden = False
                        app.manual_shown = True     # 게임이 꺼져 있어도 다시 자동으로 숨기지 않음 (게임이 켜지면 평소대로)
                        app.win.show()
                        app.win.restore()
                    except Exception:
                        log_error("api show")
                    return self.send(200, b"{}", "application/json")
                if path == "/api/state":
                    body = json.dumps(build_state(app.store, app.sniffer), ensure_ascii=False).encode()
                    return self.send(200, body, "application/json")
                if path == "/api/weekly":
                    body = json.dumps(build_weekly(app.store), ensure_ascii=False).encode()
                    return self.send(200, body, "application/json")
                if path == "/api/report":
                    from urllib.parse import urlsplit, parse_qs
                    q = parse_qs(urlsplit(self.path).query)
                    try:
                        off = int(q.get("week", ["0"])[0])
                    except Exception:
                        off = 0
                    body = json.dumps(build_report(off, q.get("char", [""])[0], [k for k, _ in ordered_chars(app.store.d)]), ensure_ascii=False).encode()
                    return self.send(200, body, "application/json")
                if path == "/api/settings":
                    chars = [{"key": k, "name": c.get("name") or k, "server": c.get("server") or "",
                              "account": app.store.acc(k) and c.get("account"), "manual": bool(c.get("account_manual")),
                              "hidden": bool(c.get("hidden")), "nick": c.get("nick") or "",
                              "job": JOBS.get(c.get("job_code")) or c.get("job") or ""}
                             for k, c in ordered_chars(app.store.d)]
                    body = json.dumps({"chars": chars, "topmost": app.topmost, "data": str(DATA), "autostart": autostart_on(),
                                       "version": VERSION, "frozen": bool(FROZEN),
                                       "cloud": {**CLOUD.status(), "portable": PORTABLE} if CLOUD is not None else None,
                                       "update": UPDATE.get("latest") or "",
                                       "ui": ui_settings(app.store.d), "resetAlert": reset_alert_settings(app.store.d),
                                       "accounts": [{"id": aid, "name": a.get("name") or aid, "server": a.get("server") or ""}
                                                    for aid, a in app.store.d["accounts"].items()]},
                                      ensure_ascii=False).encode()
                    return self.send(200, body, "application/json")
                rel = urllib_unquote(path.lstrip("/")) or "index.html"
                for root in (WEB_OURS,):
                    f = (root / rel).resolve()
                    if root.exists() and str(f).startswith(str(root.resolve())) and f.is_file():
                        return self.send(200, f.read_bytes(), types.get(f.suffix.lower(), "application/octet-stream"))
                self.send(404, b"not found", "text/plain")

            def trusted(self):
                """우리 창에서 온 요청만: 주소(Host)가 이 PC 의 47812 이고, 다른 사이트(Origin)에서 보낸 게 아닐 때.
                (브라우저로 연 아무 웹페이지가 몰래 캐릭터 삭제·수익 초기화 명령을 보내는 것 막기)"""
                ok = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
                if (self.headers.get("Host") or "") not in ok:
                    return False
                origin = self.headers.get("Origin")
                return origin is None or origin in {"http://" + h for h in ok}

            def do_POST(self):
                if not self.trusted():
                    return self.send(403, b"forbidden", "text/plain")
                try:
                    n = max(0, min(int(self.headers.get("Content-Length") or 0), 4 * 1024 * 1024))
                    cmd = json.loads(self.rfile.read(n) or b"{}")
                except Exception:
                    cmd = {}
                if not isinstance(cmd, dict):
                    cmd = {}
                try:                                    # 명령 처리 중 오류 → 연결이 그냥 끊기지 않고 실패로 답함
                    res = app.command(cmd)
                except Exception:
                    log_error(f"command {str(cmd.get('type'))[:40]}")
                    res = {"ok": False, "error": "처리하지 못했어요"}
                self.send(200, json.dumps(res if isinstance(res, dict) else {}, ensure_ascii=False).encode(),
                          "application/json")
        return H

    def command(self, cmd):
        t = cmd.get("type")
        d = self.store.d
        if t == "openUpdate":                         # "새 버전" 누름 → 다운로드 페이지 열기
            open_update_page()
            return {"ok": True}
        if t == "updateStart":                        # "업데이트" 누름 → 설치파일 받기 (소스 실행이면 페이지만)
            if not update_can_install():
                open_update_page()
                return {"ok": True, "page": True}
            update_start()
            return {"ok": True}
        if t == "updateInstall":                      # "지금 재시작" → 끄고 설치하고 다시 켬
            return {"ok": update_install()}
        if t == "kinaExport":                         # 결산 창: 내가 붙인 기타 이름(패킷 서명·규칙)을 바탕화면 파일로 → 개발자에게 보내기용
            try:
                return {"ok": True, **export_kina_labels()}
            except Exception:
                log_error("kina export")
                return {"ok": False}
        if t == "pruneLedger" and cmd.get("mode") in ("detail", "all"):   # 결산 창: 7주보다 오래된 기록 정리
            n = prune_old_ledger(week_start() - 6 * WEEK, cmd["mode"])
            return {"ok": n is not None, "removed": n or 0}
        if t == "deleteCharLedger" and cmd.get("key"):   # 결산 창 x: 이 캐릭터의 키나 기록 전부 + 캐릭터 목록에서도 지움
            n = delete_char_ledger(str(cmd["key"]))
            if n is not None:                         # 기록 지우기에 실패하면 목록도 그대로 둠
                d["chars"].pop(cmd["key"], None)
                self.store.save()
            return {"ok": n is not None, "removed": n or 0}
        if t == "kinaLabel" and cmd.get("sigs") and str(cmd.get("name") or "").strip():
            try:                                      # 결산 창 '기타' 묶음에 이름 붙이기 → 아이온랩 키나 규칙에 배움
                res = kina_module().learn(cmd["sigs"], str(cmd["name"]).strip()[:30])
                return {"ok": True, **res}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if t == "craftName" and cmd.get("tpl") and str(cmd.get("name") or "").strip():
            try:                                      # 결산 창: 제작한 아이템 이름 붙이기
                kina_module().name_craft(int(cmd["tpl"]), str(cmd["name"]))
                return {"ok": True}
            except Exception as e:
                return {"ok": False, "error": str(e)}
        if t == "resetIncomeExpense":
            idx = {"income": [0], "expense": [1], "all": [0, 1]}.get(cmd.get("key"), [])
            for i in idx:
                for k in d["flow"]:
                    d["flow"][k][i] = 0
            d["flow_since"] = time.strftime("%Y-%m-%d %H:%M", kst())
            ff = flow_from(d)                       # 카드는 키나 기록에서 이 시각 뒤만 셈
            for i in idx:
                ff["income" if i == 0 else "expense"] = time.time()
            self.store.save()
        elif t == "ui":
            ui = ui_settings(d)
            for k in UI_DEFAULT:
                if k in cmd:
                    ui[k] = cmd[k]
            d["ui"] = ui
            d["ui"] = ui_settings(d)            # 한 번 더 = 잘못된 값 바로잡기 (단축키 형식 등)
            self.store.save()
            if "opacity" in cmd:
                self.apply_opacity()
        elif t == "charHide" and cmd.get("key") in d["chars"]:   # 설정 캐릭터 탭: 지우지 않고 화면에서만 숨기기
            d["chars"][cmd["key"]]["hidden"] = bool(cmd.get("on"))
            self.store.save()
        elif t == "charNick" and cmd.get("key") in d["chars"]:   # 화면에 이름 대신 보여 줄 별명 (빈칸 = 원래 이름)
            d["chars"][cmd["key"]]["nick"] = str(cmd.get("text") or "").strip()[:12]
            self.store.save()
        elif t == "resetAlert":                         # 설정 창: 리셋 전 빨간 표시 켜기/끄기·시작 시각
            s = reset_alert_settings(d)
            for k in ("on", "ode", "preview", "corridor"):
                if k in cmd:
                    s[k] = bool(cmd[k])
            if "hours" in cmd:
                s["hours"] = cmd["hours"]
            d["reset_alert"] = s
            d["reset_alert"] = reset_alert_settings(d)
            self.store.save()
            return {"ok": True, "resetAlert": d["reset_alert"]}
        elif t == "moveCharacter" and cmd.get("key") in d["chars"]:
            keys = [k for k, _ in ordered_chars(d)]
            i = keys.index(cmd["key"])
            j = i + int(cmd.get("dir") or 0)
            if 0 <= j < len(keys):
                keys[i], keys[j] = keys[j], keys[i]
            d["order"] = keys
            self.store.save()
        elif t == "deleteCharacter" and cmd.get("key"):
            d["chars"].pop(cmd["key"], None)
            self.store.save()
        elif t == "autostart":
            return {"ok": True, "on": set_autostart(bool(cmd.get("on")))}
        elif t in ("cloudLogin", "cloudLogout", "cloudUpload", "cloudStatus", "cloudKeep"):   # 설정 > 기록 연동 (구글 드라이브)
            if CLOUD is None:
                return {"ok": False, "error": "연동 기능을 켜지 못했어요"}
            if t == "cloudLogin":
                CLOUD.login()
            elif t == "cloudLogout":
                CLOUD.logout()
            elif t == "cloudUpload":
                CLOUD.upload_now()
            elif t == "cloudKeep":
                CLOUD.set_keep(bool(cmd.get("on")))
            return {"ok": True, "cloud": CLOUD.status()}
        elif t == "resetData":
            return reset_data(cmd.get("kind"))
        elif t == "topmost":
            self.topmost = bool(cmd.get("on"))
            d["topmost"] = self.topmost
            self.store.save()
            if getattr(self, "win", None) is not None:
                self.win.on_top = self.topmost
            else:
                set_topmost(self.topmost)
        elif t == "weeklyAdd" and str(cmd.get("name") or "").strip():
            w, _ = weekly_store(d)
            w["items"].append({"id": f"c{int(time.time() * 1000)}", "name": str(cmd["name"]).strip()[:30],
                               "max": max(1, min(999, int(cmd.get("max") or 1))),
                               "scope": "server" if cmd.get("scope") == "server" else "char"})
            self.store.save()
        elif t == "weeklyDel" and cmd.get("id"):
            w, _ = weekly_store(d)
            if any(i["id"] == cmd["id"] for i in WEEKLY_BUILTIN + devapass_items()):
                if cmd["id"] not in w["hidden"]:
                    w["hidden"].append(cmd["id"])
            w["items"] = [i for i in w["items"] if i["id"] != cmd["id"]]
            self.store.save()
        elif t == "weeklyRename" and cmd.get("id"):
            w, _ = weekly_store(d)
            name = str(cmd.get("name") or "").strip()[:30]
            if name:
                w["names"][cmd["id"]] = name
            else:
                w["names"].pop(cmd["id"], None)       # 빈 이름 = 원래 이름으로
            self.store.save()
        elif t == "weeklyPass" and cmd.get("pass"):       # 데바패스 이름·주간 제한 → game_data.json
            with _gd_lock:
                game_data()
                for e in GAME_DATA.get("devapass", []):
                    if int(e.get("id", 0)) == int(cmd["pass"]):
                        if str(cmd.get("name") or "").strip():
                            e["name"] = str(cmd["name"]).strip()[:30]
                        if cmd.get("cap") is not None:
                            try:
                                e["cap"] = max(0, int(cmd["cap"])) or None
                            except (TypeError, ValueError):
                                pass
                        e.pop("auto", None) if e.get("name") and e.get("cap") else None
                game_data_save()
        elif t == "toggleAccount" and cmd.get("account"):   # 계정 이름 탭 클릭 → 그 계정 캐릭터 카드 접기/펴기 (숙제·재산 탭 공통)
            col = d.setdefault("collapsed_accounts", [])
            aid = cmd["account"]
            if aid in col:
                col.remove(aid)
            else:
                col.append(aid)
            self.store.save()
            return {"ok": True, "collapsed": aid in col}
        elif t in ("serverMemo", "accountRename"):      # 계정 머리줄 이름 (예: 본케, 부캐)
            accs = d["accounts"]
            aid = cmd.get("account") if cmd.get("account") in accs else next(iter(accs))
            accs[aid]["name"] = str(cmd.get("text") or "").strip()[:40] or accs[aid].get("name")
            self.store.save()
        elif t == "setAccount" and cmd.get("key") in d["chars"]:   # 설정: 캐릭터 계정 바꾸기 (자동 분류가 틀렸을 때)
            c = d["chars"][cmd["key"]]
            aid = cmd.get("account")
            if aid == "new":
                aid = self.store.new_account()
            if aid == "auto":                            # 다시 자동으로 (다음 접속 때 창고로 판단)
                c.pop("account_manual", None)
            elif aid in d["accounts"]:
                c["account"] = aid
                c["account_manual"] = True
            self.store.fit_server(cmd["key"])            # 다른 서버 계정으로는 못 옮김 (창고가 서버마다 따로)
            self.store.drop_empty_accounts()
            self.store.save()
            return {"ok": True}
        elif t == "weeklyRestore":
            w, _ = weekly_store(d)
            w["hidden"] = []
            self.store.save()
        elif t == "weeklyMark" and cmd.get("id") and cmd.get("key"):
            _, marks = weekly_store(d)
            m = marks.setdefault(str(cmd["key"]), {})
            m[cmd["id"]] = m.get(cmd["id"], 0) + int(cmd.get("delta") or 0)
            self.store.save()

    def run(self):
        if not FROZEN:                              # exe 는 화면 파일이 안에 들어 있고, 바로가기도 안 만듦
            try:                                    # 바탕화면 바로가기 (없을 때만 만듦)
                import make_shortcuts
                threading.Thread(target=make_shortcuts.make, daemon=True).start()
            except Exception:
                pass
        start_daily_backup()                        # 하루 한 번 데이터 백업 (백업\데이터_날짜.zip, 최근 7개)
        threading.Thread(target=update_watch, daemon=True, name="update_watch").start()   # 새 버전 확인 (보기만)
        cloud_init(self.store)                      # 구글 드라이브 기록 연동 (로그인했을 때만 올림·받음)
        self.sniffer.start()
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), self.handler())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{PORT}/"
        try:
            import webview                    # pywebview: A2DIL 처럼 틀 없는 떠 있는 창 (WebView2)
        except Exception:
            webview = None
        if webview:
            try:
                self.run_floater(webview, url)
            except Exception as e:            # WebView2 창이 안 뜨면 Edge 앱 창으로
                dlog("floater error", repr(e))
                self.run_edge(url)
        else:
            self.run_edge(url)

    def run_floater(self, webview, url):
        d = self.store.d
        geo = d.get("window") or {}
        app = self

        class Api:
            def pos(self):
                w = app.win
                return {"x": w.x, "y": w.y, "w": w.width, "h": w.height}

            def move(self, x, y):
                x, y = snap_to_edges(app.hwnd(), int(x), int(y))   # 화면 가장자리 자석
                app.win.move(int(x), int(y))

            def resize(self, w, h):
                w = snap_width(app.hwnd(), int(w))                 # 너비 조절도 화면 오른쪽 가장자리 자석
                app.win.resize(max(260, int(w)), max(40, int(h)))
                reapply_region(app.hwnd())

            def fit(self, h):
                app.win.resize(app.win.width, max(40, int(h)))
                reapply_region(app.hwnd())

            def save_geometry(self):
                w = app.win
                d["window"] = {"x": w.x, "y": w.y, "w": w.width}
                app.store.save()

            def set_topmost(self, on):
                app.topmost = bool(on)
                d["topmost"] = app.topmost
                app.store.save()
                app.win.on_top = app.topmost

            def quit(self):
                app.win.destroy()

            def region(self, rects, dpr):
                try:
                    apply_region(rects, float(dpr or 1), app.hwnd())
                except Exception as e:
                    dlog("region error", repr(e))

            def scale_main_width(self, ratio):
                app.win.resize(max(260, int(app.win.width * float(ratio))), app.win.height)
                reapply_region(app.hwnd())

            # ---- 설정 창 (따로 떠 있는 작은 창) ----
            def open_settings(self):
                sw = getattr(app, "settings_win", None)
                if sw is not None:
                    try:
                        sw.show()
                        return
                    except Exception:
                        pass
                g = d.get("settings_window") or {}
                app.settings_win = webview.create_window(
                    WINDOW_TITLE + " 설정", url + "settings.html", js_api=SettingsApi(),
                    width=max(540, g.get("w", 580)), height=max(480, g.get("h", 660)),   # 탭 4개 + 캐릭터 줄이 들어가는 너비
                    x=on_screen_xy(g.get("x"), g.get("y"))[0] if on_screen_xy(g.get("x"), g.get("y"))[0] is not None else (app.win.x or 0) + 40,
                    y=on_screen_xy(g.get("x"), g.get("y"))[1] if on_screen_xy(g.get("x"), g.get("y"))[1] is not None else (app.win.y or 0) + 40,
                    frameless=True, easy_drag=False, on_top=True, background_color="#0f1a22")
                hook_round(app.settings_win, 10)

            def open_weekly(self):
                app.open_weekly_win()

            def open_report(self):
                rw = getattr(app, "report_win", None)
                if rw is not None:
                    try:
                        rw.show()
                        return
                    except Exception:
                        pass
                g = d.get("report_window") or {}
                app.report_win = webview.create_window(
                    WINDOW_TITLE + " 결산", url + "report.html", js_api=ReportApi(), width=g.get("w", 760),
                    height=g.get("h", 720), x=on_screen_xy(g.get("x"), g.get("y"))[0],
                    y=on_screen_xy(g.get("x"), g.get("y"))[1], frameless=True, easy_drag=False,
                    on_top=True, background_color="#0b1419")
                hook_round(app.report_win, 12)

        def open_weekly_win():
            ww = getattr(app, "weekly_win", None)
            if ww is not None:
                try:
                    ww.show()
                    return
                except Exception:
                    pass
            g = d.get("weekly_window") or {}
            app.weekly_win = webview.create_window(
                WINDOW_TITLE + " 주간", url + "weekly.html", js_api=WeeklyApi(), width=g.get("w", 820),
                height=g.get("h", 560), x=on_screen_xy(g.get("x"), g.get("y"))[0],
                y=on_screen_xy(g.get("x"), g.get("y"))[1], frameless=True, easy_drag=False,
                on_top=True, background_color="#0b1419")
            hook_round(app.weekly_win, 10)

        app.open_weekly_win = open_weekly_win

        def hwnd():
            try:
                return int(app.win.native.Handle.ToInt64())     # pywebview 창의 진짜 핸들
            except Exception as e:
                dlog("native handle error", repr(e))
                return find_window()
        app.hwnd = hwnd

        class WeeklyApi:
            def move(self, x, y):
                app.weekly_win.move(int(x), int(y))
                d.setdefault("weekly_window", {}).update(x=int(x), y=int(y))

            def resize(self, w, h):
                w, h = max(420, int(w)), max(240, int(h))
                app.weekly_win.resize(w, h)
                d.setdefault("weekly_window", {}).update(w=w, h=h)
                round_window(app.weekly_win, 10, 0.05)

            def close(self):
                app.store.save()
                ww, app.weekly_win = app.weekly_win, None
                ww.destroy()

        class ReportApi:
            def move(self, x, y):
                app.report_win.move(int(x), int(y))
                g = d.setdefault("report_window", {})
                g.update(x=int(x), y=int(y))

            def resize(self, w, h):
                w, h = max(480, int(w)), max(300, int(h))
                app.report_win.resize(w, h)
                d.setdefault("report_window", {}).update(w=w, h=h)
                round_window(app.report_win, 12, 0.05)

            def close(self):
                app.store.save()
                rw, app.report_win = app.report_win, None
                rw.destroy()

        class SettingsApi:
            def move_settings(self, x, y):
                app.settings_win.move(int(x), int(y))
                d.setdefault("settings_window", {}).update(x=int(x), y=int(y))

            def resize_settings(self, w, h):                  # 설정 창 크기 조절 (오른쪽·아래 끝 잡고 끌기)
                w, h = max(540, int(w)), max(400, int(h))
                app.settings_win.resize(w, h)
                d.setdefault("settings_window", {}).update(w=w, h=h)
                round_window(app.settings_win, 10, 0.05)

            def close_settings(self):
                app.store.save()
                sw, app.settings_win = app.settings_win, None
                sw.destroy()

            def reset_main_position(self):              # 창이 화면 밖으로 나갔을 때: 주 모니터 왼쪽 위로
                app.win.move(100, 100)
                d["window"] = {**(d.get("window") or {}), "x": 100, "y": 100}
                app.store.save()
                app.win.show()

            def reset_sub_positions(self):              # 결산·주간 창이 화면 밖일 때: 저장 위치 지우고, 열려 있으면 메인 창 옆으로
                for key, name, dx in (("report_window", "report_win", 40), ("weekly_window", "weekly_win", 80)):
                    g = d.get(key) or {}
                    g.pop("x", None)
                    g.pop("y", None)
                    d[key] = g
                    w = getattr(app, name, None)
                    if w is not None:
                        try:
                            nx, ny = (app.win.x or 0) + dx, (app.win.y or 0) + dx
                            w.move(nx, ny)
                            g.update(x=nx, y=ny)
                            w.show()
                        except Exception as e:
                            dlog("reset sub pos error", repr(e))
                app.store.save()

            def scale_main_width(self, ratio):
                app.win.resize(max(260, int(app.win.width * float(ratio))), app.win.height)
                reapply_region(app.hwnd())

            def quit(self):
                app.win.destroy()

        opts = dict(js_api=Api(), width=geo.get("w", 892), height=320,
                    x=geo.get("x"), y=geo.get("y"), frameless=True, easy_drag=False, on_top=self.topmost)
        try:
            import importlib.metadata as _im
            ver = _im.version("pywebview")
        except Exception:
            ver = "0"
        self.win = webview.create_window(WINDOW_TITLE, url, background_color="#0b1015", **opts)
        dlog("pywebview", ver)
        self.start_tray()
        threading.Thread(target=self.hotkeys, daemon=True).start()
        threading.Thread(target=self.game_watch, daemon=True).start()
        try:                                      # 창이 뜨면 설정의 투명도 적용
            self.win.events.shown += lambda: threading.Timer(0.5, self.apply_opacity).start()
        except Exception as e:
            dlog("shown event error", repr(e))

        def close_children():                     # 메인 창을 닫으면 설정·결산·주간 창도 같이 닫음
            for name in ("settings_win", "report_win", "weekly_win"):
                w = getattr(self, name, None)
                if w is not None:
                    try:
                        w.destroy()
                    except Exception:
                        pass
            threading.Timer(1.5, hard_exit).start()               # 혹시 안 닫히는 창이 있어도 끝냄
        try:
            self.win.events.closed += close_children
        except Exception as e:
            dlog("closed event error", repr(e))
        webview.start(gui="edgechromium", storage_path=str(TD / "webview_data"), private_mode=False)
        hard_exit(0)                              # 창을 닫으면(설정 → 종료) 패킷 읽기도 끝

    def hotkeys(self):
        """설정의 단축키(기본 Ctrl+Q = 숙제칸, Ctrl+W = 재산칸) — 열기 / 다른 칸으로 이동 / 닫기
        게임이나 이 창이 앞에 있을 때만 등록 → 브라우저 Ctrl+W 등 다른 프로그램은 그대로.
        설정에서 키를 바꾸면 다음 등록 때 새 키로."""
        registered, keys = False, {}
        msg = wintypes.MSG()

        def fg_ok():
            h = user32.GetForegroundWindow()
            n = user32.GetWindowTextLengthW(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            t = buf.value
            return ("AION2" in t.upper() and "A2DIL" not in t.upper()) or t.startswith(WINDOW_TITLE)

        def unregister():
            for i in keys:
                user32.UnregisterHotKey(None, i)

        ui, want_keys, checked = None, {}, 0.0
        while True:
            try:                                          # 한 번 오류로 이 스레드가 죽으면 단축키가 끌 때까지 안 됐음
                if time.time() - checked >= 0.5:          # 설정(단축키) 확인은 0.5초에 한 번 (메시지 확인은 계속 50ms)
                    checked = time.time()
                    ui = ui_settings(self.store.d)
                    want_keys = {1: (*parse_hotkey(ui["hkHomework"]), "homework"), 2: (*parse_hotkey(ui["hkAssets"]), "assets")}
                if registered and want_keys != keys:      # 설정에서 단축키가 바뀜 → 다시 등록
                    unregister()
                    registered = False
                keys = want_keys
                want = fg_ok()
                if want and not registered:
                    registered = all(user32.RegisterHotKey(None, i, mod, vk) for i, (mod, vk, _) in keys.items())
                    if not registered:
                        unregister()
                        dlog("hotkey register failed (다른 프로그램이 같은 단축키 사용 중)", ui["hkHomework"], ui["hkAssets"])
                        time.sleep(5)
                elif not want and registered:
                    unregister()
                    registered = False
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0312 and msg.wParam in keys:
                        self.toggle_panel(keys[msg.wParam][2])
            except Exception:
                log_error("tasks hotkeys")
                time.sleep(1)
            time.sleep(0.05)

    def apply_opacity(self):
        """설정의 창 투명도 (40~100%) — 우리 메인 창에만"""
        try:
            hwnd = self.hwnd() if hasattr(self, "hwnd") else find_window()
            if hwnd:
                set_window_opacity(hwnd, ui_settings(self.store.d)["opacity"])
        except Exception as e:
            dlog("opacity error", repr(e))

    def game_watch(self):
        """설정 '게임이 꺼지면 창 숨기기': 아이온2 창이 없으면 숨기고, 다시 뜨면 보여 줌.
        (게임 창 제목·프로그램 이름만 봄. 직접 숨긴 창(트레이)은 건드리지 않음)"""
        auto_hidden = False
        while True:
            time.sleep(3)
            try:
                if not ui_settings(self.store.d)["hideWhenGameClosed"]:
                    if auto_hidden:
                        self.hidden = auto_hidden = False
                        self.win.show()
                    continue
                running = game_window_exists()
                if running:
                    self.manual_shown = False
                if not running and not getattr(self, "hidden", False) and not getattr(self, "manual_shown", False):
                    self.win.hide()                 # 숨기기에 성공한 뒤에 '숨김' 표시 (실패하면 다음에 다시 시도)
                    self.hidden = auto_hidden = True
                elif running and auto_hidden:
                    self.hidden = auto_hidden = False
                    self.win.show()
                    self.apply_opacity()
            except Exception as e:
                dlog("game watch error", repr(e))

    def toggle_panel(self, mode):
        try:
            if getattr(self, "hidden", False):
                self.hidden = False
                self.win.show()
            self.win.evaluate_js(f'document.querySelector("[data-main-content={mode}]")?.click()')
        except Exception as e:
            dlog("hotkey error", repr(e))

    def start_tray(self):
        """작업 표시줄 트레이 아이콘 (A2DIL 처럼 우클릭 → 종료)"""
        try:
            import pystray
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return
        try:                                           # 데바로그 아이콘 (web/icons/app.png, exe 안에도 들어감)
            img = Image.open(WEB_OURS / "icons" / "app.png").convert("RGBA").resize((64, 64), Image.LANCZOS)
        except Exception:
            img = None
        if img is None:                                # 그림 파일이 없을 때만 예전 방식으로 직접 그림
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            g = ImageDraw.Draw(img)
            g.rounded_rectangle((2, 2, 62, 62), 14, fill=(18, 42, 52, 255), outline=(53, 214, 208, 255), width=4)
            try:
                font = ImageFont.truetype("malgunbd.ttf", 34)
            except Exception:
                font = ImageFont.load_default()
            g.text((32, 33), "숙", fill=(230, 245, 248, 255), font=font, anchor="mm")
        app = self
        app.hidden = False

        def toggle(icon, item):
            app.hidden = not app.hidden
            (app.win.hide if app.hidden else app.win.show)()

        def topmost(icon, item):
            app.topmost = not app.topmost
            app.store.d["topmost"] = app.topmost
            app.store.save()
            app.win.on_top = app.topmost

        def quit_(icon, item):
            try:                                        # 끄기 전에 바로 저장 (창 위치 등 저장 안 된 변경이 남지 않게)
                app.store.flush()
            except Exception:
                log_error("tray quit save")
            try:
                app.win.destroy()
            except Exception:
                pass
            finally:
                hard_exit(0)                            # 트레이 아이콘을 먼저 지우고 끝냄 (빈 아이콘 안 남게)

        menu = pystray.Menu(
            pystray.MenuItem("숙제·재산 창 보이기/숨기기", toggle, default=True),
            pystray.MenuItem("항상 위에 표시", topmost, checked=lambda item: app.topmost),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("종료", quit_))
        self.tray = pystray.Icon("aion_tasks", img, WINDOW_TITLE, menu)
        global TRAY
        TRAY = self.tray
        self.tray.run_detached()

    def run_edge(self, url):
        edge = find_edge()
        if not edge:
            import webbrowser
            webbrowser.open(url)
            while True:
                time.sleep(3600)
        profile = TD / "edge_profile"
        p = subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--window-size=900,760",
                              "--no-first-run", "--no-default-browser-check", "--disable-sync",
                              "--disable-features=Translate,msImplicitSignin,msEdgeSigninPromo"])
        for _ in range(40):                       # 창이 뜨면 항상 위 적용
            time.sleep(0.5)
            if find_window():
                set_topmost(self.topmost)
                break
        p.wait()                                  # 창을 닫으면 프로그램도 끝


def urllib_unquote(s):
    from urllib.parse import unquote
    return unquote(s)


def already_running():
    """두 번 실행 막기: 이름 있는 뮤텍스가 이미 있으면 켜져 있는 데바로그에 '창 보여 줘'를 보내고 True"""
    global _single_mutex
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        _single_mutex = k32.CreateMutexW(None, False, "Local\\daevalog_running")   # 끌 때까지 쥐고 있음
        if ctypes.get_last_error() != 183:       # ERROR_ALREADY_EXISTS 가 아니면 내가 처음
            return False
    except Exception:
        return False
    try:
        import urllib.request
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/show", timeout=3).read()
    except Exception:
        pass
    return True


MIGRATE = [   # exe: 예전 기록 파일 → .dat (줄 단위 파일은 True)
    ("tasks_data.json", "tasks_data.dat", False), ("game_data.json", "game_data.dat", False),
    ("kina_rules.json", "kina_rules.dat", False), ("kina_asked.json", "kina_asked.dat", False),
    ("확인필요_아이템.json", "확인필요_아이템.dat", False),
    ("kina_ledger_seal.json", "kina_ledger_seal.dat", False),
    ("kina_ledger.jsonl", "kina_ledger.dat", True), ("ode_log.jsonl", "ode_log.dat", True),
    ("dungeon_runs.jsonl", "dungeon_runs.dat", True), ("dungeon_raw.jsonl", "dungeon_raw.dat", True),
    ("tasks_unknown.jsonl", "tasks_unknown.dat", True),
]


def migrate_to_dat():
    """exe 업데이트 뒤 처음 켤 때: exe 옆 json·jsonl 기록을 .dat 로 옮김. 원본은 백업\\json_원본_날짜 에 그대로 보관.
    한 파일이 실패해도 원본은 그대로 남아서 다음에 다시 시도 (읽는 쪽은 .dat 가 없으면 아무것도 안 읽으니 원본을 지우지 않음)"""
    if not HIDE:
        return
    keep = HERE / "백업" / f"json_원본_{time.strftime('%Y%m%d_%H%M%S', kst())}"
    for old, new, lines in MIGRATE:
        o, n = HERE / old, HERE / new
        if not o.exists() or n.exists():
            continue
        try:
            _kt.convert_file(o, n, lines)
            keep.mkdir(parents=True, exist_ok=True)
            shutil.move(str(o), str(keep / old))
        except Exception:
            log_error(f"migrate {old}")
            try:
                n.unlink(missing_ok=True)         # 반쯤 만든 .dat 는 지우고 다음에 다시
            except Exception:
                pass


if __name__ == "__main__":
    if already_running():
        sys.exit(0)
    try:
        migrate_to_dat()
    except Exception:
        log_error("migrate_to_dat")
    import atexit
    atexit.register(flush_all)                 # 그냥 끝날 때도 기다리는 저장을 씀
    try:
        App().run()
    except Exception:                          # exe(창 모드)는 오류가 화면에 안 보여서 파일로 남김 (이어 쓰기, 2MB 넘으면 뒤쪽만)
        import traceback
        append_capped(TD / "tasks_error.log", f"==== {time.strftime('%Y-%m-%d %H:%M:%S', kst())}\n{traceback.format_exc()}\n")
        raise
