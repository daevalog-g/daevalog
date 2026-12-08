"""던전 클리어 시간 기록 (패킷 읽기만 함, 게임에 입력 없음)
- 0x6100 진행 상태, 0x6101 클리어, 0x922F 포기/퇴장, 0x921C 입장 (A2DIL 참고, 위치는 실제 패킷으로 다시 맞춤)
- 결과: dungeon_runs.jsonl (한 줄 = 한 판), 확인용 원본: dungeon_raw.jsonl
"""
import json
import time
from pathlib import Path

try:
    import paths as _P                      # 폴더 구조 (정리 후: aion_lab\데이터)
    HERE = _P.DATA
    log_error = _P.log_error
except Exception:
    HERE = Path(__file__).resolve().parent

    def log_error(where):
        pass
KST_OFF = 9 * 3600      # 모든 시각 표시·날짜 계산은 한국 시간 (PC 시간대와 상관없이 — 베트남 등 해외 PC에서도 같게)


def kst(t=None):
    """한국 시간 struct_time (time.localtime 대신)"""
    return time.gmtime((time.time() if t is None else t) + KST_OFF)


def kst_parse(s, fmt="%Y-%m-%d %H:%M"):
    """한국 시간 글자 → 시각(초) (time.mktime(strptime) 대신)"""
    import calendar
    return calendar.timegm(time.strptime(s, fmt)) - KST_OFF


try:                                        # .dat 파일이면 줄을 숨겨서 씀 (exe 데바로그)
    from kina_track import out_line, dec_text
except Exception:
    def out_line(path, text):
        return text

    def dec_text(s):
        return s.strip()
RUNS = HERE / "dungeon_runs.jsonl"
RAW = HERE / "dungeon_raw.jsonl"
RAW_CAP = 2_000_000
try:
    NAMES = json.loads((HERE / "dungeon_names.json").read_text(encoding="utf-8"))
except Exception:
    NAMES = {}

OPS = {0x6100, 0x6101}          # 0x921C·0x922F는 파티 정보로 보여서 저장 안 함


def u32(b, i):
    return int.from_bytes(b[i:i + 4], "little") if len(b) >= i + 4 else None


def u64(b, i):
    return int.from_bytes(b[i:i + 8], "little") if len(b) >= i + 8 else None


def to_sec(v):
    """패킷 시각 → 유닉스 초 (단위를 모르니 크기로 판단)"""
    if not v:
        return None
    if 1e9 < v < 1e11:
        return float(v)
    if 1e12 < v < 1e14:
        return v / 1000
    if 1e15 < v < 1e17:
        return v / 1e6
    if 6e17 < v < 7e17:                       # .NET 틱
        return (v - 621355968000000000) / 1e7
    return None


def mmss(s):
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def dname(did):
    n = NAMES.get(str(did))
    if not n:
        return f"던전 {did}"
    extra = n.get("diff") or ""
    return f"{n['name']} {extra}".strip()


class DungeonTracker:
    """0x6100 (실제 패킷으로 확인 2026-11-30): [u32 던전 번호][u8 단계][u64 시작 ms][u64 끝 ms]
    단계 1 = 입장 후 30초 대기, 단계 2 = 진행 (끝 = 제한 시간 마감 시각) → 클리어 시간 = 클리어 순간 - 단계 2 시작"""

    def __init__(self, lab):
        self.lab = lab
        self.cur = None            # {"id", "start", "deadline"(서버 초), "skew"(내 시계 - 서버 시계)}
        self.done = set()
        self.restore()

    def restore(self):
        """아이온랩을 던전 도중에 껐다 켜도 진행 중인 판을 이어서 잡음"""
        try:
            with RAW.open("rb") as f:                # 끝 64KB 만 읽음 (파일 전체 X)
                f.seek(max(0, RAW.stat().st_size - 65536))
                lines = f.read().decode("utf-8", errors="replace").splitlines()[-30:]
        except Exception:
            return
        for line in reversed(lines):
            try:
                r = json.loads(dec_text(line))
            except Exception:
                continue
            if r.get("op") == "0x6100":
                self.handle(0x6100, bytes.fromhex(r["hex"]), r["t"])
                if self.cur and self.cur.get("deadline") and self.cur["deadline"] > time.time() and not self.cur.get("finished"):
                    return
                self.cur = None
                return

    def on_op(self, op, body):
        if op not in OPS:
            return
        now = time.time()
        try:
            if RAW.exists() and RAW.stat().st_size > RAW_CAP:     # 2MB 넘으면 뒤쪽(최근)만 남김 — 이어 잡기는 마지막 30줄만 봄
                raw = RAW.read_bytes()[-RAW_CAP // 4:]
                RAW.write_bytes(raw[raw.find(b"\n") + 1:])
            with RAW.open("a", encoding="utf-8") as f:
                f.write(out_line(RAW, json.dumps({"t": round(now, 3), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst()),
                                                  "char": self.lab.char, "op": f"0x{op:04X}", "hex": body.hex()})) + "\n")
        except Exception:
            log_error("dungeon raw save")
        try:
            self.handle(op, body, now)
        except Exception:
            log_error(f"dungeon handle 0x{op:04X}")

    def handle(self, op, b, now):
        """서버 시각만 씀 (내 PC 시계는 서버와 몇 초씩 어긋나고, 진행 중에 단계 2 패킷이 한 번 더 옴)
        단계: 1 = 입장 대기 30초, 2 = 진행(끝 = 제한 시간 마감), 3 = 클리어 후 10분, 4 = 퇴장 카운트다운"""
        if op != 0x6100 or len(b) < 21:
            return
        did, state = u32(b, 0), b[4]
        start, end = to_sec(u64(b, 5)), to_sec(u64(b, 13))
        if not self.cur or self.cur["id"] != did or state == 1:
            self.cur = {"id": did, "start": None, "deadline": None, "skew": 0}
        if state == 2 and start:
            if self.cur.get("start") != start:          # 같은 판의 단계 2가 다시 오면 그대로 둠
                self.cur.update(start=start, deadline=end, finished=False)
        elif state == 3 and start and self.cur.get("start"):
            self.finish(start - self.cur["start"], "clear", state)

    def finish(self, elapsed, how, state):
        cur = self.cur or {}
        did = cur.get("id")
        key = (did, round(cur.get("start") or 0))
        if cur.get("finished") or key in self.done or elapsed <= 0 or elapsed > 6 * 3600:
            return
        self.done.add(key)
        cur["finished"] = True
        info = NAMES.get(str(did), {})
        end_at = cur["start"] + elapsed
        remain = (cur["deadline"] - end_at) if cur.get("deadline") else None
        rec = {"t": round(time.time(), 3), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst()), "char": self.lab.char, "dungeon": did,
               "name": dname(did), "cat": info.get("cat"), "how": how, "state": state,
               "elapsed": round(elapsed, 1), "limit": round(cur["deadline"] - cur["start"]) if cur.get("deadline") else None,
               "remain": None if remain is None else round(remain, 1)}
        try:
            with RUNS.open("a", encoding="utf-8") as f:
                f.write(out_line(RUNS, json.dumps(rec, ensure_ascii=False)) + "\n")
        except Exception:
            log_error("dungeon runs save")
        txt = f"{rec['name']}  {mmss(elapsed)}"
        if remain is not None:
            txt += f"  (남은 시간 {mmss(max(0, remain))})"
        self.lab.event("던전 클리어" if how == "clear" else "던전 퇴장", detail=txt)
