# -*- coding: utf-8 -*-
"""aion_lab 폴더 구조 (아이온랩·숙제관리가 같이 씀)

정리 후:
  aion_lab\\               실행 .bat, 바로가기만
  aion_lab\\프로그램\\       코드 (이 파일이 있는 곳)
  aion_lab\\프로그램\\숙제관리\\  숙제관리 코드·화면 파일
  aion_lab\\데이터\\         설정·규칙·누적 기록 (json, jsonl)
  aion_lab\\데이터\\숙제관리\\  숙제관리 기록·창 설정
  aion_lab\\기록\\           records(패킷 녹화) · shots(스샷) · combat_logs(전투 기록)
  aion_lab\\분석 결과\\      csv 같은 분석 결과

정리 전(옛 구조)이면 모두 코드 옆을 씀 → 정리 스크립트를 돌리기 전에도 그대로 동작.
exe 로 만들어 실행할 때는 모든 파일을 exe 옆에 둠.
"""
import json
import os
import sys
import time
import traceback
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)

if FROZEN:
    BASE = Path(sys.executable).resolve().parent
    ROOT = CODE = DATA = REC = ANALYSIS = TASKS = BASE
else:
    CODE = Path(__file__).resolve().parent
    if (CODE.parent / "데이터").is_dir():          # 정리 후
        ROOT = CODE.parent
        DATA = ROOT / "데이터"
        REC = ROOT / "기록"
        ANALYSIS = ROOT / "분석 결과"
        TASKS = DATA / "숙제관리"
    else:                                          # 정리 전 (aion_lab 에 코드와 데이터가 섞여 있음)
        ROOT = DATA = REC = ANALYSIS = CODE
        TASKS = CODE / "aion_tasks"

for _d in (DATA, REC, TASKS):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def save_json(path, obj, indent=None):
    """임시 파일에 다 쓴 뒤 바꿔치기 → 쓰는 도중 프로그램이 꺼져도 원래 파일은 안 깨짐.
    다른 프로그램이 그 파일을 읽는 순간이면 바꿔치기가 잠깐 막힐 수 있어서 몇 번 다시 시도."""
    path = Path(path)
    import threading
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")   # 스레드마다 다른 임시 파일
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
    try:
        for i in range(10):
            try:
                os.replace(tmp, path)
                return
            except (PermissionError, FileNotFoundError):
                time.sleep(0.05 * (i + 1))
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)        # 끝내 못 바꿨으면 임시 파일 정리 (성공했으면 이미 없음)
        except Exception:
            pass



def load_json(path, default=None):
    """파일이 없으면 default. 다른 스레드가 바꿔치기 중이라 잠깐 못 읽으면 다시 시도하고, 끝내 못 읽으면 오류를 냄
    → 부르는 쪽은 "기록 없음"으로 착각하고 빈 내용으로 덮어쓰지 말 것. 내용이 깨진 파일은 옆에 복사해 두고 default."""
    path = Path(path)
    for i in range(10):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except ValueError:                     # 깨진 json·글자 (다시 읽어도 같음)
            log_error(f"load_json 깨진 파일 {path.name}")
            path.with_name(path.name + ".깨짐").write_bytes(path.read_bytes())
            return default
        except OSError:
            if i == 9:
                raise
            time.sleep(0.02 * (i + 1))


KST_OFF = 9 * 3600      # 모든 시각 표시·날짜 계산은 한국 시간 (PC 시간대와 상관없이 — 베트남 등 해외 PC에서도 같게)


def kst(t=None):
    """한국 시간 struct_time (time.localtime 대신)"""
    return time.gmtime((time.time() if t is None else t) + KST_OFF)


def kst_parse(s, fmt="%Y-%m-%d %H:%M"):
    """한국 시간 글자 → 시각(초) (time.mktime(strptime) 대신)"""
    import calendar
    return calendar.timegm(time.strptime(s, fmt)) - KST_OFF

BACKUP = ROOT / "백업"
BACKUP_KEEP = 7


def daily_backup():
    """하루 한 번 데이터 폴더의 json·jsonl 을 zip 으로 → 백업\\데이터_날짜.zip (최근 7개만 남김).
    아이온랩·숙제관리가 켜질 때 따로 돌림 (둘이 같이 켜져도 한 번만 만들어짐)."""
    import zipfile
    try:
        BACKUP.mkdir(exist_ok=True)
        out = BACKUP / f"데이터_{time.strftime('%Y%m%d', kst())}.zip"
        if out.exists():
            return None
        tmp = BACKUP / f"{out.stem}_{os.getpid()}.part"
        skip_dirs = {"webview_data", "edge_profile", "백업", "기록", "records", "shots", "combat_logs"}
        skip_files = {"tasks_unknown.jsonl", "dungeon_raw.jsonl", "items_raw_debug.jsonl", "tasks_unknown.dat", "dungeon_raw.dat"}   # 진단용 로그는 백업 안 함
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f in DATA.rglob("*"):
                rel = f.relative_to(DATA)
                if not f.is_file() or set(rel.parts[:-1]) & skip_dirs or f.suffix.lower() not in (".json", ".jsonl", ".dat") or f.name in skip_files:
                    continue
                try:
                    z.write(f, rel.as_posix())
                except Exception:
                    pass                       # 쓰는 중이라 못 읽은 파일은 건너뜀
        if out.exists():                       # 다른 프로그램이 먼저 만들었으면 내 것은 버림
            tmp.unlink(missing_ok=True)
            return None
        os.replace(tmp, out)
        for old in sorted(BACKUP.glob("데이터_*.zip"))[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
        for part in BACKUP.glob("*.part"):     # 예전에 중간에 끊긴 조각
            if time.time() - part.stat().st_mtime > 3600:
                part.unlink(missing_ok=True)
        return out
    except Exception:
        log_error("daily_backup")
        return None


def start_daily_backup():
    import threading
    threading.Thread(target=daily_backup, daemon=True).start()


ERROR_LOG = DATA / "errors.log"
_err_seen = {}


def log_error(where):
    """except 안에서 부름: 오류를 데이터\\errors.log 에 남김 (같은 곳·같은 오류는 10분에 한 번, 파일은 1MB 넘으면 뒤쪽만 남김)"""
    try:
        et, ev, tb = sys.exc_info()
        key = (where, et.__name__ if et else "", str(ev)[:80])
        now = time.time()
        if now - _err_seen.get(key, 0) < 600:
            return
        _err_seen[key] = now
        text = "".join(traceback.format_exception(et, ev, tb)[-4:]) if et else ""
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S', kst())} [{where}] {text.strip()}\n"
        if ERROR_LOG.exists() and ERROR_LOG.stat().st_size > 1_000_000:
            ERROR_LOG.write_text(ERROR_LOG.read_text(encoding="utf-8", errors="replace")[-300_000:], encoding="utf-8")
        with ERROR_LOG.open("a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
