# -*- coding: utf-8 -*-
"""
키나 / 각인 키나 사용처 추적 (아이온랩에서 돌고, 숙제관리 결산 창이 같은 파일을 읽음)

- 재화도 아이템: 키나 930100031, 각인 키나 930100001
  아이템 기록 = [uid 7바이트][00][u32 아이템 번호][u64 수량][u8 칸: 1=캐릭터 2=창고]
- 접속 때 0x5611(전체 인벤토리)로 묶음을 만들고, 0x561B(아이템 변화)마다 합계(창고+캐릭터)가 바뀌면 기록
  → 창고 넣고 빼기는 합계가 안 바뀌어서 기록 안 됨
- 바뀐 순간 앞 2초 ~ 뒤 1.5초에 온 패킷 번호 + 아이온랩 사건(각인·마석·노드 등)을 같이 남김
  → 그 묶음(서명)으로 쓴 곳을 판단. 모르는 서명이면 스샷 요청 (서명마다 한 번만)
- 결과: kina_ledger.jsonl (한 줄 = 한 번의 변화), 이름 붙인 서명: kina_rules.json
"""
import base64
import hashlib
import hmac
import json
import os
import re
import threading
from itertools import combinations
import time
import zlib
from collections import deque
from pathlib import Path

try:
    import paths as _P                      # 폴더 구조 (정리 후: aion_lab\데이터)
    HERE = _P.DATA
    save_json, log_error = _P.save_json, _P.log_error
except Exception:
    HERE = Path(__file__).resolve().parent

    def save_json(path, obj, indent=None):
        Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")

    def log_error(where):
        pass
# ---- 기록 파일 숨김 (.dat): 데바로그 exe 는 기록 파일을 .dat 로 써서 메모장으로 열어도 안 보이게 ----
# 줄마다 "~" + base64(xor(zlib(내용))). 읽을 때는 예전 그대로의 json 줄도 읽음 (옮기는 중·개발 PC .json 파일)
# 숨김일 뿐 암호가 아님: 프로그램을 뜯어보면 풀 수 있음. 손으로 고친 것은 서명이 따로 잡음
# 키(서명·숨김)는 코드 밖 daevalog_keys.py 에만 있음 (공개 소스엔 없음, 공식 exe 빌드 때만 묶음).
# 없으면 개발용 키로 돌아감 → 공식 기록과 서명·.dat 이 안 맞고, 화면엔 '개발용 빌드' 로 표시 (✓ 검증됨 안 나옴)
try:
    import daevalog_keys as _keys
    SIGN_KEY = bytes.fromhex(_keys.SIGN_KEY_HEX)
    _XK = hashlib.sha256(_keys.FILE_KEY_SEED).digest()
    OFFICIAL_KEYS = True
except Exception:
    SIGN_KEY = hashlib.sha256(b"daevalog-dev-build|sign").digest()[:24]
    _XK = hashlib.sha256(b"daevalog-dev-build|file").digest()
    OFFICIAL_KEYS = False


def _xor(b):
    if not b:
        return b
    ks = (_XK * (len(b) // 32 + 1))[:len(b)]
    return (int.from_bytes(b, "big") ^ int.from_bytes(ks, "big")).to_bytes(len(b), "big")


def enc_text(s):
    return "~" + base64.b64encode(_xor(zlib.compress(s.encode("utf-8")))).decode("ascii")


def dec_text(s):
    """숨긴 줄이면 풀고, 그냥 json 이면 그대로"""
    s = s.strip()
    if s.startswith("~"):
        try:
            return zlib.decompress(_xor(base64.b64decode(s[1:]))).decode("utf-8")
        except Exception:
            return s
    return s


def is_enc(path):
    return Path(path).suffix.lower() == ".dat"


def out_line(path, text):
    """파일에 쓸 한 줄 (.dat 이면 숨김)"""
    return enc_text(text) if is_enc(path) else text


def read_json(path):
    return json.loads(dec_text(Path(path).read_text(encoding="utf-8")))


def write_json(path, obj, indent=None):
    """.dat 이면 숨겨서 (임시 파일 → 바꿔치기), 아니면 원래 save_json"""
    if not is_enc(path):
        return save_json(path, obj, indent=indent)
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(enc_text(json.dumps(obj, ensure_ascii=False)), encoding="utf-8")
    for i in range(10):
        try:
            os.replace(tmp, path)
            return
        except (PermissionError, FileNotFoundError):
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, path)


def convert_file(old, new, lines=False):
    """예전 json/jsonl → .dat (처음 켤 때). 줄 내용은 그대로라 서명도 그대로 맞음"""
    raw = Path(old).read_bytes().decode("utf-8", errors="replace")
    if lines:
        text = "".join(out_line(new, ln.strip()) + "\n" for ln in raw.split("\n") if ln.strip())
        tmp = Path(new).with_name(Path(new).name + f".{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, new)
    else:
        write_json(new, json.loads(dec_text(raw)))


KST_OFF = 9 * 3600      # 모든 시각 표시·날짜 계산은 한국 시간 (PC 시간대와 상관없이 — 베트남 등 해외 PC에서도 같게)


def kst(t=None):
    """한국 시간 struct_time (time.localtime 대신)"""
    return time.gmtime((time.time() if t is None else t) + KST_OFF)


def kst_parse(s, fmt="%Y-%m-%d %H:%M"):
    """한국 시간 글자 → 시각(초) (time.mktime(strptime) 대신)"""
    import calendar
    return calendar.timegm(time.strptime(s, fmt)) - KST_OFF


WATCH_FILE = HERE / "확인필요_아이템.json"   # 정체를 확인해야 하는 아이템 → 바뀌면 스샷 요청 (확인되면 여기서 빼기)
WATCH_DEFAULT = {
    "_설명": "이 번호의 아이템·재화가 바뀌면 아이온랩이 '설명창 스샷' 을 요청해요. 확인이 끝난 번호는 지우면 돼요.",
}   # 확인 끝난 것: 930100017 = 몽환의 파편, 562000221 = 작은 오드 에너지(각인) 10
LEDGER = HERE / "kina_ledger.jsonl"
RULES = HERE / "kina_rules.json"
ASKED = HERE / "kina_asked.json"
CRAFT = HERE / "craft_items.json"   # 제작 기록 {"log": [한 판씩], "names": {아이템 번호: 사용자가 붙인 이름}}
CRAFT_OP = "0x8D6F"                 # 제작 시작 패킷 [?][u16][u32 도안 번호][u8 ...] (재료는 같은 순간 0x561B 로 빠짐, 2026-12-15 확인)
CRAFT_RESULT = {0: "성공", 1: "콤보", 2: "실패"}   # 1 = 제작 창의 COMBO (샐러드 2배·장검은 빛나는 장검), 처음엔 대성공으로 잘못 부름
# ↑ 0x8D71 [u8 결과][..] — 게이지가 끝난 뒤 옴 (실제 결과로 기록)
CRAFT_WAIT = 120                    # 시작 뒤 이 시간 안에 결과가 안 오면 '결과 모름' 으로 기록 (보통 2~25초)


def load_craft():
    try:
        d = read_json(CRAFT)
        return {"log": list(d.get("log") or []), "names": dict(d.get("names") or {})}
    except Exception:
        return {"log": [], "names": {}}


def name_craft(tpl, name):
    """결산 창: 제작한 아이템 번호에 이름 붙이기 → 다음부터 같은 번호는 바로 이 이름"""
    d = load_craft()
    d["names"][str(tpl)] = str(name).strip()[:30]
    write_json(CRAFT, d)

KINA, BOUND = 930100031, 930100001
TRACK = {KINA: "kina", BOUND: "bound"}
CUR_NAME = {"kina": "키나", "bound": "각인 키나"}
ALL_CURRENCY = {930100031, 930100001, 930100023, 930100003, 930100017}
# 가만히 있어도 계속 오는 패킷 (이동·주변 캐릭터·전투력·스탯 등) → 서명에서 뺌
NOISE = {0x3600, 0x382A, 0x371D, 0x3634, 0x371C, 0x3813, 0x380F, 0x3641, 0x8D00, 0x3720, 0x3603, 0x371B,
         0x382C, 0x3638, 0x363A, 0x363B, 0x8D6D, 0x3645, 0x371A, 0x3656, 0x364A, 0x3647, 0x561B, 0x5611,
         0x8D4D, 0x3822, 0x371E, 0x372D, 0xFFAB, 0xE215, 0x3649, 0xFFFF}
EVENT_KEEP = {"각인", "마석", "노드", "장비 착용", "장비 해제", "장비 교체", "아이템 이동", "펫 이해도", "이해도 프리셋"}

# 기본 규칙: 서명 안에 이 패킷/사건이 있으면 그 사용처 (위에서부터 먼저 맞는 것)
BUILTIN = [
    ({"사건:각인", "0x5632"}, "영혼 각인"),
    ({"사건:마석"}, "마석 각인"),
    ({"사건:노드", "0xE228", "0xE501", "0xE503"}, "데바니온"),
    ({"사건:펫 이해도", "0x9018"}, "펫 이해도"),
    ({"0x568C"}, "상점 구매"),
    ({"0x568E"}, "상점 판매"),
    ({"0x8C05"}, "상점 판매"),            # NPC 상점에 팔기 (0x8C05+0xE342, 장비·재료 구분 없음)
    ({"0x5650"}, "아르카나 강화"),
    ({"0x5655"}, "아르카나 제작"),
    ({"0xE32E"}, "데바패스 구매"),
    ({"0xE265"}, "거래소 등록 수수료"),     # 키나·각인 키나 어느 쪽으로 내도
]

# 패킷 두 개가 다 있어야 맞는 기본 규칙 (돈 방향까지)
DUNGEON_OPS = {"0x5712", "0x5715"}
BUILTIN_ALL = [
    (DUNGEON_OPS, "+", "던전 클리어 보상"),   # 짝 패킷이 0xFFAF 말고 0xFFB0 으로 올 때도 (2026-12-11~14 기록 23번)
    ({"0x561D", "0x562A"}, "-", "마석 각인"),   # 아이온랩이 꺼져 있어 '마석' 사건이 없을 때도 (지금까지 이 둘 = 전부 마석 각인)
]


def load_rules():
    try:
        return read_json(RULES)
    except Exception:
        return {"sig": {}, "has": []}


def norm_sig(sig):
    """서명에서 매번 들쭉날쭉한 잡음 패킷(0x36xx·0x37xx·0x38xx)을 빼서, 같은 행동이면 같은 서명이 되게"""
    try:
        cur, ops, evs = sig.split("|", 2)
    except ValueError:
        return sig
    keep = [o for o in ops.split(",") if o and not o.startswith(("0x36", "0x37", "0x38"))]
    return f"{cur}|{','.join(keep)}|{evs}"


BROAD = {"0x5684", "0xE273"}   # 여러 행동에 흔히 섞여 오는 패킷 → 이걸로 거는 규칙은 맨 나중에 봄

def ask_key(sig):
    """스샷 요청 중복 판단용: (돈 종류·방향, 핵심 패킷 묶음)"""
    try:
        cur, ops, _ = sig.split("|", 2)
    except ValueError:
        return sig, frozenset()
    return cur, frozenset(o for o in core_ops(ops.split(",")) if o not in BROAD)


def asked_before(sig, asked):
    """같은 돈·방향이고 핵심 패킷이 60% 이상 겹치면 이미 물어본 행동 (같이 오는 잡음 패킷이 매번 달라도 한 번만 물음)"""
    cur, ops = ask_key(sig)
    for a in asked:
        c2, o2 = ask_key(a)
        if c2 == cur and (ops == o2 or (ops and o2 and len(ops & o2) / len(ops | o2) >= 0.6)):
            return True
    return False


def _rank(r):
    """규칙 확인 순서: 패킷 두 개 조합(all) → 핵심 패킷 하나(any) → 흔한 패킷(BROAD)"""
    if r.get("all"):
        return 0
    return 2 if set(r.get("any", [])) & BROAD else 1


def _match(r, entry, parts):
    if r.get("cur") and r["cur"] != entry.get("cur"):
        return False
    if r.get("dir") and r["dir"] != ("+" if entry.get("delta", 0) > 0 else "-"):
        return False
    if r.get("all"):
        return set(r["all"]) <= parts
    return bool(parts & set(r.get("any", [])))


# 예전에 따로 붙인 이름 → 합친 이름 (같은 상점 판매 패킷인데 이름이 갈려 있던 것)
CAT_ALIAS = {"상점 장비 판매": "상점 판매", "실렌티움 판매": "상점 판매", "장비 영혼 각인": "영혼 각인",
             "장비 영혼 결속": "영혼결속", "업적": "업적 보상",
             "데바니온 노드환불": "데바니온 환불", "데바니온 전체 환불": "데바니온 환불",
             "장비 강화": "강화", "돌파": "강화"}   # 강화(강화석, 0x5623)·돌파(돌파석, 0x5625) = 둘 다 "강화"


def classify(entry, rules=None):
    """기록 한 줄 → 사용처 이름"""
    c = _classify(entry, rules)
    return CAT_ALIAS.get(c, c)


def _classify(entry, rules=None):
    rules = rules or load_rules()
    sig = entry.get("sig", "")
    sigs = rules.get("sig", {})
    if sig in sigs:
        return sigs[sig]
    n = norm_sig(sig)
    for k, v in sigs.items():
        if norm_sig(k) == n:
            return v
    if SUMMARY_EVENT in (entry.get("events") or []):
        return SUMMARY_CAT
    if GAP_EVENT in (entry.get("events") or []):    # 접속 때 실제 잔액과 기록이 다름 (프로그램이 꺼져 있던 동안 등)
        return GAP_CAT
    if NEW_STACK in (entry.get("events") or []):   # 처음 보는 묶음 = 진짜 수입/지출인지 애매 → 사용자가 직접 이름 붙일 때까지 기타
        # 단, 업적 보상 패킷(0x568A)이 같이 오면 진짜 보상 (업적 각인 키나가 가끔 새 묶음으로 들어옴, 2026-12-15 기록)
        # 던전 보상(0x5712+0x5715)도 키나가 새 묶음으로 들어올 때가 있음 (12-09·12-15 기록)
        ops0 = set(entry.get("ops") or [])
        if entry.get("delta", 0) > 0 and "0x568A" in ops0:
            return "업적 보상"
        if entry.get("delta", 0) > 0 and DUNGEON_OPS <= ops0:
            return "던전 클리어 보상"
        return "기타"
    parts = set(entry.get("ops", [])) | {f"사건:{e}" for e in entry.get("events", [])}
    # 사용자 규칙: {"any": [...] 또는 "all": [...], "cur": "kina"/"bound"/"", "dir": "+"/"-"/"", "cat": ...}
    # 흔한 패킷(BROAD: 0x5684·0xE273)만 보는 규칙은 쓰지 않음 — 여러 행동에 섞여 와서 짐작이 자주 틀림(애매하면 기타)
    has = sorted((r for r in rules.get("has", []) if _rank(r) < 2), key=_rank)
    for r in has:
        if _match(r, entry, parts):
            return r["cat"]
    sign = "+" if entry.get("delta", 0) > 0 else "-"
    for keys, d, cat in BUILTIN_ALL:
        if d == sign and keys <= parts:
            return cat
    if is_hunt_drop(entry):
        abyss = entry.get("map") in ABYSS_MAPS or AP_EVENT in (entry.get("events") or [])
        return "사냥 드랍 (어비스)" if abyss else "사냥 드랍"
    for keys, cat in BUILTIN:
        if cat == "상점 판매" and entry.get("delta", 0) < 0:    # 판매는 돈이 들어올 때만
            continue
        if parts & keys:
            return cat
    if entry.get("cur") == "kina" and 0 < entry.get("delta", 0) <= HUNT_MAX and len(entry.get("ops") or []) >= 30:
        return "사냥 드랍"        # 패킷이 깨져 읽힌 작은 키나 수입 (서명에 엉뚱한 패킷 수십 개) = 사냥 드랍
    return "기타"


NEW_STACK = "새 묶음"
GAP_EVENT = "잔액 맞춤"
GAP_CAT = "기록 안 된 차이"
SUMMARY_EVENT = "합계만"            # 결산 창 '세부 항목만 지우기'로 하루 합계만 남긴 줄
SUMMARY_CAT = "지난 기록 (합계만)"
AP_EVENT = "어비스 포인트"   # 같은 순간 어비스 포인트가 늘어남 → 어비스에서 잡은 몬스터
ABYSS_POINT = 930100003
ABYSS_MAPS = {20, 22, 23}   # 0x4001 맵 번호 중 어비스: 20 하층, 22 중층, 23 표층 (2026-12-07 이동 녹화로 확인)
HUNT_MAX = 3000          # 몬스터 한 마리에서 떨어지는 키나 상한 (기록: 일반 218~2,150 / 각인 328~1,178)


def is_hunt_drop(entry):
    """사냥 드랍: 돈이 들어오고, 몬스터 죽음 패킷(0x8D04)이 같이 오고, 한 번에 3,000 이하 (키나·각인 키나 둘 다)"""
    d = entry.get("delta", 0)
    if d <= 0 or "0x8D04" not in (entry.get("ops") or []):
        return False
    return d / max(1, entry.get("n", 1)) <= HUNT_MAX


# ======================= 메모 한 번으로 배우기 =======================
def core_ops(ops):
    """서명에서 잡음(0x36xx·0x37xx·0x38xx, NOISE)을 뺀 패킷들 = 행동을 가리는 후보"""
    out = []
    for o in ops:
        if o.startswith(("0x36", "0x37", "0x38")):
            continue
        try:
            if int(o, 16) in NOISE:
                continue
        except ValueError:
            continue
        out.append(o)
    return out


def _name_key(s):
    s = re.sub(r"(에|을|를|으로|로)(?=\s)", "", str(s))
    return re.sub(r"\s+", "", s)


def known_names(rules=None):
    rules = rules or load_rules()
    names = set(rules.get("sig", {}).values()) | {h.get("cat") for h in rules.get("has", [])} | {c for _, c in BUILTIN}
    return sorted(n for n in names if n and n != "기타")


def canon_name(text, rules=None):
    """메모가 기존 이름과 띄어쓰기·조사만 다르면 기존 이름으로 (예: '상점에 장비 판매' → '상점 장비 판매')"""
    text = str(text).strip()
    for n in known_names(rules):
        if _name_key(n) == _name_key(text):
            return n
    return text


def merge_entries(a, b):
    """같은 묶음 두 줄 → 한 줄. t·ops·sig(분류) 는 첫 줄, 합계·총액은 뒤 줄"""
    items = {}
    for it in a.get("items", []) + b.get("items", []):
        items[it["tpl"]] = items.get(it["tpl"], 0) + it["cnt"]
    return {**a, "delta": a["delta"] + b["delta"], "total": b["total"], "n": a.get("n", 1) + b.get("n", 1),
            "items": [{"tpl": k, "cnt": v} for k, v in items.items() if v][:20]}


HUNT_CATS = ("사냥 드랍",)   # 사냥 드랍 = 연달아 들어오면 '사냥 묶음' 한 줄 (시작 t, 끝 t_end, 합계 delta, 드랍 수 n)
HUNT_GAP = 180               # 드랍 사이가 3분 이상 비거나 다른 분류가 끼면 그 묶음은 끝 (다음 드랍부터 새 묶음)


def is_hunt_cat(cat):
    return str(cat).startswith(HUNT_CATS)


def game_day(t):
    return int((t - DAY_ANCHOR) // 86400)


def merge_session(a, b):
    """사냥 묶음 a 에 드랍 b 를 더함 (시작 시각·ops 는 a, 끝 시각·잔액은 b)"""
    m = merge_entries(a, b)
    m["t_end"] = round(b.get("t_end", b["t"]), 3)
    return m


def hunt_minutes(e):
    """사냥 묶음 줄이면 사냥한 분 (최소 1), 아니면 None"""
    if "t_end" not in e:
        return None
    return max(1, round((e["t_end"] - e["t"]) / 60))


# ---- 기록 다이어트: 파일에는 짧게 (sig 없음, ops = "3722,3742"), 읽을 때 원래 모양으로 ----
MINUTE_CATS = ("사냥 드랍", "데바니온", "아르카나 재분배", "펫 이해도")   # 같은 캐릭터·1분 = 한 줄 (앞 글자 일치)
DAY_CATS = ("장비 자동 분해",)                                        # 같은 캐릭터·하루 = 한 줄 (지난 날만)
DAY_ANCHOR = 1796155200      # 게임 하루 경계 (주간 초기화 시각과 같은 시각) — 결산 주간 경계를 넘어 묶지 않게


def make_sig(e):
    ops = e.get("ops") or []
    if isinstance(ops, str):
        ops = ["0x" + o for o in ops.split(",") if o]
    return f"{e.get('cur')}{'+' if e.get('delta', 0) > 0 else '-'}|{','.join(ops)}|{','.join(e.get('events') or [])}"


def expand(e):
    """파일의 짧은 줄 → 원래 모양 (ops 목록 + sig)"""
    if isinstance(e.get("ops"), str):
        e["ops"] = ["0x" + o for o in e["ops"].split(",") if o]
    if "sig" not in e:
        e["sig"] = make_sig(e)
    return e


def compact(e):
    """원래 모양 → 파일에 쓸 짧은 줄. sig 가 ops·events 로 다시 만들어지면 뺌"""
    d = dict(e)
    if d.get("sig") == make_sig(e):
        d.pop("sig", None)
    if isinstance(d.get("ops"), list):
        d["ops"] = ",".join(o[2:] if o.startswith("0x") else o for o in d["ops"])
    return d


# ---- 기록 서명: 줄마다 sg = HMAC(앞 줄 sg + 이 줄 내용) 앞 16글자 → 줄을 고치거나 끼워 넣거나 중간을 지우면 그 자리부터 어긋남 ----
# 키(SIGN_KEY)는 위쪽에서 daevalog_keys.py 로 읽음. exe 를 뜯어보는 사람은 흉내 낼 수 있음 = 손으로 파일을 고친 것만 잡는 장치
PRE_FLAG = "pre"          # 서명을 붙이기 전에 이미 있던 줄 (처음 서명할 때 표시) → '서명 전 기록'
BAD_FLAG = "tamper"       # 서명이 안 맞던 줄 (정리·삭제로 다시 써도 표시가 남음) → '수정된 기록'
_RANK = {"ok": 0, "pre": 1, "bad": 2}


def sign_of(prev, d):
    body = json.dumps({k: v for k, v in d.items() if k != "sg"}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(SIGN_KEY, (prev + "|" + body).encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def worst(a, b):
    return a if _RANK.get(a, 2) >= _RANK.get(b, 2) else b


def split_lines(raw):
    """장부 바이트 → 줄 목록 (\n 으로만 나눔: 캐릭터 이름 등에 든 특수 줄바꿈 글자로 줄이 쪼개지지 않게)"""
    return [dec_text(ln) for ln in raw.decode("utf-8", errors="replace").split("\n") if ln.strip()]


def check_lines(lines):
    """장부 줄(글자) 목록 → 줄마다 "ok"(서명 맞음) / "pre"(서명 전 기록) / "bad"(고쳐졌거나 끼워 넣은 줄)"""
    return _scan(lines)[0]


def _scan(lines):
    """→ (줄마다 상태, 서명 모음, 새로 쓴 줄(서명 전 기록이 아닌 줄)이 있나)"""
    out, prev, signed, sgs = [], "", False, set()
    for line in lines:
        line = dec_text(line if isinstance(line, str) else line.decode("utf-8", "replace"))
        if not line:
            out.append(None)
            continue
        try:
            d = json.loads(line)
        except Exception:
            out.append("bad")
            continue
        sg = d.get("sg")
        if sg:
            sgs.add(sg)
        if not sg:
            st = "bad" if signed else "pre"         # 서명 붙인 뒤에 서명 없는 줄 = 손으로 넣은 줄
        else:
            signed = True
            st = "ok" if hmac.compare_digest(sg, sign_of(prev, d)) else "bad"
            prev = sg
        if st == "ok" and d.get(BAD_FLAG):
            st = "bad"
        elif st == "ok" and d.get(PRE_FLAG):
            st = "pre"
        out.append(st)
    return out, sgs, any(st in ("ok", "bad") for st in out)


def verify_summary(statuses):
    c = {"ok": 0, "pre": 0, "bad": 0}
    for st in statuses:
        if st:
            c[st] += 1
    return c


# ---- 끝 확인 파일: 장부 마지막 서명을 따로 서명해서 저장 → 장부 끝 줄을 지우면 그 서명이 장부에서 사라져서 들킴 ----
def seal_path():
    return LEDGER.with_name(LEDGER.stem + ("_seal.dat" if is_enc(LEDGER) else "_seal.json"))


def write_seal(sg=None):
    """장부의 마지막 서명을 끝 확인 파일에 (장부에 쓴 직후 부름)"""
    try:
        if sg is None:
            sg = last_sign(LEDGER, LEDGER.stat().st_size) if LEDGER.exists() else ""
        if not sg:
            return
        mac = hmac.new(SIGN_KEY, ("seal|" + sg).encode(), hashlib.sha256).hexdigest()[:16]
        write_json(seal_path(), {"sg": sg, "mac": mac, "time": time.strftime("%Y-%m-%d %H:%M:%S", kst())})
    except Exception:
        log_error("kina seal write")


def tail_status(sgs, new_lines=True):
    """끝 확인: "ok" / "cut"(장부 끝을 지웠거나 바꿈) / "noseal"(새로 쓴 줄이 있는데 끝 확인 파일이 없음·고쳐짐).
    new_lines=False = 서명 전 기록(예전 줄)뿐 → 끝 확인 파일이 아직 없어도 정상 (처음 켤 때)"""
    if not sgs:
        return "ok"
    try:
        if not new_lines and not seal_path().exists():
            return "ok"
        d = read_json(seal_path())
        sg = d.get("sg") or ""
        mac = hmac.new(SIGN_KEY, ("seal|" + sg).encode(), hashlib.sha256).hexdigest()[:16]
        if not hmac.compare_digest(str(d.get("mac") or ""), mac):
            return "noseal"
    except FileNotFoundError:
        return "noseal"
    except Exception:
        return "noseal"
    return "ok" if sg in sgs else "cut"          # 끝 확인 서명이 장부 어디에도 없음 = 그 뒤(끝부분)가 지워짐


def seal_lost(end):
    """장부에 새 줄을 쓰기 전: 끝 확인 서명이 장부에서 사라졌나 (끝부분을 지웠나). 보통은 마지막 서명과 같아서 바로 끝남"""
    try:
        d = read_json(seal_path())
        sg = d.get("sg") or ""
    except FileNotFoundError:
        sg = None
    except Exception:
        sg = ""
    last = last_sign(LEDGER, end)
    if not last:
        return False                                 # 아직 서명 안 된 장부 (예전 기록만)
    if sg == last:
        return False
    try:
        _, sgs, new = _scan(split_lines(LEDGER.read_bytes()[:end]))
        return tail_status(sgs, new) != "ok"
    except Exception:
        return False


def verify_ledger(raw=None):
    """장부 전체 검사 → {"ok", "pre", "bad", "tail"}. 쓰는 중인 순간을 읽었을 수 있어서 이상하면 0.4초 뒤 한 번 더"""
    for i in range(2):
        try:
            data = raw if raw is not None and i == 0 else (LEDGER.read_bytes() if LEDGER.exists() else b"")
        except OSError:
            data = b""
        lines = split_lines(data)
        sts, sgs, new = _scan(lines)
        v = verify_summary(sts)
        v["tail"] = tail_status(sgs, new)
        if not v["bad"] and v["tail"] == "ok":
            break
        time.sleep(0.4)
    if not OFFICIAL_KEYS:
        v["dev"] = True                     # 키 없는 개발용 빌드: 검증 결과를 믿을 수 없음
    v["statuses"] = sts
    v["lines"] = lines
    return v


def seal(d, st, prev):
    """줄(dict)에 상태 표시를 붙이고 서명 → (새 dict, 서명)"""
    d = {k: v for k, v in d.items() if k not in ("sg", PRE_FLAG, BAD_FLAG, "_st")}
    if st == "pre":
        d[PRE_FLAG] = 1
    elif st == "bad":
        d[BAD_FLAG] = 1
    d["sg"] = sign_of(prev, d)
    return d, d["sg"]


def status_by_flags(d):
    return "bad" if d.get(BAD_FLAG) else "pre" if d.get(PRE_FLAG) else "ok"


def resign_lines(orig_lines, keep_lines):
    """정리·삭제(rewrite)로 다시 쓰는 줄들을 다시 서명. 원래 줄의 상태(검증됨/서명 전/수정됨)는 그대로 넘김.
    새로 만든 줄(합계 줄 등)은 그 줄의 표시대로 → 새 줄 글자 목록"""
    st_map = {}
    sts, sgs, new = _scan(orig_lines)
    for line, st in zip(orig_lines, sts):
        if st:
            st_map[line.strip()] = st
    cut = tail_status(sgs, new) != "ok"                 # 끝부분이 지워졌던 장부 → 다시 써도 마지막 줄에 '수정됨' 표시를 남김
    keep_lines = [ln for ln in keep_lines if ln.strip()]
    out, prev = [], ""
    for i, line in enumerate(keep_lines):
        t = line.strip()
        if not t:
            continue
        try:
            d = json.loads(t)
        except Exception:
            out.append(out_line(LEDGER, t) + "\n")    # 깨진 줄은 그대로 (검사에서 수정됨으로 보임)
            continue
        st = st_map.get(t) or status_by_flags(d)
        if cut and i == len(keep_lines) - 1:
            st = "bad"
        d, prev = seal(d, st, prev)
        out.append(out_line(LEDGER, json.dumps(d, ensure_ascii=False)) + "\n")
    return out


def last_sign(path, end):
    """파일 end 위치 앞에서 가장 마지막 서명 (끝 64KB 만 봄)"""
    if end <= 0:
        return ""
    try:
        with Path(path).open("rb") as f:
            pos, carry = end, b""
            while pos > 0:                           # 끝에서부터 64KB 씩 거슬러 올라가며 서명 있는 줄을 찾음
                lo = max(0, pos - 65536)
                f.seek(lo)
                chunk = f.read(pos - lo) + carry
                parts = chunk.split(b"\n")
                carry = parts[0] if lo > 0 else b""   # 잘린 첫 줄은 다음 덩어리와 붙여서
                for ln in reversed(parts[1:] if lo > 0 else parts):
                    if not ln.strip():
                        continue
                    t = dec_text(ln.decode("utf-8", errors="replace"))
                    if '"sg"' not in t:
                        continue
                    try:
                        return json.loads(t).get("sg") or ""
                    except Exception:
                        continue
                pos = lo
    except OSError:
        pass
    return ""


def iter_ledger():
    try:
        with LEDGER.open(encoding="utf-8") as f:
            for line in f:
                try:
                    yield expand(json.loads(dec_text(line)))
                except Exception:
                    continue
    except FileNotFoundError:
        return


def merge_group(cat):
    """이 분류는 몇 초 단위로 묶나 (None = 안 묶음)"""
    if cat.startswith(DAY_CATS):
        return "day"
    if cat.startswith(MINUTE_CATS):
        return "min"
    return None


def compact_file(rules=None):
    """지난 기록 정리: 짧은 모양으로 + 1분/하루 묶음. 바뀐 게 있을 때만 다시 씀 (기록하는 프로그램이 켜질 때)"""
    if not LEDGER.exists():
        return 0
    rules = rules or load_rules()
    raw = LEDGER.read_bytes()
    out, at, before = [], {}, 0
    today = int((time.time() - DAY_ANCHOR) // 86400)
    lines = split_lines(raw)
    sts, sgs, new = _scan(lines)
    cut = tail_status(sgs, new) != "ok"
    for line, st in zip(lines, sts):
        try:
            e = json.loads(line)
        except Exception:
            out.append({"_raw": line})               # 깨진 줄은 지우지 않고 그대로 (검사에서 '수정됨'으로 보임)
            continue
        before += 1
        e = {k: v for k, v in e.items() if k not in ("sg", PRE_FLAG, BAD_FLAG)}
        e["_st"] = st or "bad"
        old_sig = e.get("sig")
        e = expand(e)
        if old_sig and old_sig != make_sig(e):         # 예전에 묶인 줄: ops 를 첫 줄 것(sig 안)으로 되돌림
            try:
                e["ops"] = [o for o in old_sig.split("|", 2)[1].split(",") if o]
            except Exception:
                pass
        cat = classify(e, rules)
        g = merge_group(cat)
        key = None
        if g == "min":
            key = (e.get("char"), e.get("cur"), e.get("delta", 0) > 0, cat, int(e["t"] // 60))
        elif g == "day" and int((e["t"] - DAY_ANCHOR) // 86400) < today:
            key = (e.get("char"), e.get("cur"), e.get("delta", 0) > 0, cat, int((e["t"] - DAY_ANCHOR) // 86400))
        if "t_end" in e:                                # 사냥 묶음 줄은 이미 묶인 것 → 그대로
            key = None
        if key is not None and key in at:
            m = merge_entries(out[at[key]], e)
            m["_st"] = worst(out[at[key]]["_st"], e["_st"])
            out[at[key]] = m
            continue
        if key is not None:
            at[key] = len(out)
        out.append(e)
    if cut:                                               # 끝부분이 지워진 장부 → 마지막 줄에 '수정됨' 표시를 남김 (끝 확인 파일을 새로 써도 안 사라지게)
        for e in reversed(out):
            if "_raw" not in e:
                e["_st"] = "bad"
                break
    parts, prev = [], ""                                  # 다시 서명 (처음이면 예전 줄 = 서명 전 기록, 상태는 그대로 넘김)
    for e in out:
        if "_raw" in e:
            parts.append(out_line(LEDGER, e["_raw"]) + "\n")
            continue
        d, prev = seal(compact(e), e["_st"], prev)
        parts.append(out_line(LEDGER, json.dumps(d, ensure_ascii=False)) + "\n")
    new = "".join(parts).encode("utf-8")
    if new == raw:
        if not seal_path().exists():
            write_seal(prev)                         # 처음: 끝 확인 파일 만들기
        return 0
    tmp = LEDGER.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(new)
    for _ in range(10):                              # 결산 창이 읽는 중이면 잠깐 기다림
        try:
            if LEDGER.stat().st_size != len(raw):    # 그 사이 다른 프로그램이 줄을 썼으면 이번엔 정리 안 함 (새 줄이 날아가지 않게)
                break
            tmp.replace(LEDGER)
            write_seal(prev)
            return before - len(out)
        except PermissionError:
            time.sleep(0.3)
    tmp.unlink(missing_ok=True)
    return 0


def read_ledger(days=60):
    since = time.time() - days * 86400
    try:
        return [e for e in iter_ledger() if e.get("t", 0) >= since]
    except Exception:
        return []


def suggest_rule(entry, cat, rules, entries):
    """이 기록에만 있고 다른 이름이 붙은 기록에는 없는 핵심 패킷(하나, 안 되면 둘 조합)을 찾아 규칙으로.
    지난 기록에 미리 돌려 봐서 다른 분류를 빼앗지 않는 것만 고름. 못 찾으면 None"""
    sign = entry.get("delta", 0) > 0
    # 흔한 패킷(BROAD) 규칙으로만 붙은 이름은 '약한 분류' → 새 규칙이 먼저 확인되니까 빼앗아도 됨
    strong = dict(rules, has=[h for h in rules.get("has", []) if _rank(h) < 2])
    pool = [(e, classify(e, strong)) for e in entries
            if e.get("cur") == entry.get("cur") and (e.get("delta", 0) > 0) == sign]
    cand = [o for o in core_ops(entry.get("ops", [])) if o not in BROAD]

    def check(ops):
        need = set(ops)
        hit = [(e, c) for e, c in pool if need <= set(e.get("ops", []))]
        conflict = sum(1 for e, c in hit if c not in ("기타", cat))
        return conflict, sum(1 for e, c in hit if c == "기타"), len(hit)

    best = None
    for o in cand:
        conflict, gain, n = check([o])
        if conflict == 0 and (best is None or gain > best[1]):
            best = ([o], gain, n)
    if best is None:
        for pair in combinations(cand, 2):
            conflict, gain, n = check(pair)
            if conflict == 0 and (best is None or gain > best[1]):
                best = (list(pair), gain, n)
    if best is None:
        return None
    ops, gain, n = best
    rule = {"cur": entry.get("cur", ""), "dir": "+" if sign else "-", "cat": cat, "auto": True,
            "learned": time.strftime("%Y-%m-%d %H:%M", kst())}
    rule["any" if len(ops) == 1 else "all"] = ops
    return {"rule": rule, "fixed": gain, "hits": n}


def learn(sigs, text, entries=None):
    """메모(또는 결산 창에서 붙인 이름)로 배우기.
    1) 이름 맞추기  2) 서명 그대로 규칙(예전 방식, 보조)  3) 핵심 패킷 규칙(지난 기록에 미리 돌려 봐서 안전할 때만)
    → {"cat": 이름, "rule": 추가한 핵심 규칙 또는 None, "fixed": 지난 기록 중 이 이름으로 바뀌는 기타 수}"""
    rules = load_rules()
    cat = canon_name(text, rules)
    sigs = [s for s in dict.fromkeys(sigs or []) if s]
    entries = entries if entries is not None else read_ledger()
    by_sig = {}
    for e in entries:
        by_sig[e.get("sig")] = e
    result = {"cat": cat, "rule": None, "fixed": 0}
    for sig in sigs:
        entry = by_sig.get(sig)
        if entry is None:
            try:
                cur_sign, ops, evs = sig.split("|", 2)
                entry = {"cur": cur_sign[:-1], "delta": 1 if cur_sign.endswith("+") else -1,
                         "ops": [o for o in ops.split(",") if o], "events": [x for x in evs.split(",") if x], "sig": sig}
            except ValueError:
                continue
        if result["rule"] is None:
            sug = suggest_rule(entry, cat, rules, entries)
            if sug:
                key = (tuple(sug["rule"].get("any") or ()), tuple(sug["rule"].get("all") or ()), sug["rule"]["cur"], sug["rule"]["dir"])
                exists = any((tuple(h.get("any") or ()), tuple(h.get("all") or ()), h.get("cur", ""), h.get("dir", "")) == key
                             for h in rules.get("has", []))
                if not exists:
                    rules.setdefault("has", []).append(sug["rule"])
                result.update(rule=sug["rule"], fixed=sug["fixed"])
        rules.setdefault("sig", {})[sig] = cat
    write_json(RULES, rules, indent=1)
    return result


def unknown_groups(entries, rules=None, limit=30):
    """'기타' 기록을 핵심 패킷 묶음별로 → 결산 창에서 한 번에 이름 붙이기"""
    rules = rules or load_rules()
    groups = {}
    for e in entries:
        if classify(e, rules) != "기타":
            continue
        key = (e.get("cur"), e.get("delta", 0) > 0, ",".join(core_ops(e.get("ops", []))))
        g = groups.setdefault(key, {"cur": e.get("cur"), "sign": 1 if key[1] else -1, "ops": key[2] or "패킷 없음",
                                    "n": 0, "sum": 0, "last": "", "sigs": [], "items": [], "chars": {}})
        g["n"] += 1
        g["sum"] += e.get("delta", 0)
        g["last"] = max(g["last"], e.get("time", ""))
        if e.get("sig") not in g["sigs"] and len(g["sigs"]) < 40:
            g["sigs"].append(e.get("sig"))
        if not g["items"] and e.get("items"):
            g["items"] = e["items"][:3]
        ch = (e.get("char") or "").split("[")[0]
        g["chars"][ch] = g["chars"].get(ch, 0) + 1
    return sorted(groups.values(), key=lambda g: -abs(g["sum"]))[:limit]


def item_records(body):
    """본문 안 아이템 기록들 → [(uid, 아이템 번호, 수량, 칸)]"""
    out = []
    i = 8
    n = len(body)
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


class KinaTracker:
    def __init__(self, lab):
        self.lab = lab
        self.ops = deque(maxlen=2000)        # (시각, 패킷 번호)
        self.events = deque(maxlen=200)      # (시각, 사건)
        self.stacks = None                   # 재화 묶음 {uid: (번호, 수량, 칸)}
        self.was = {}                        # 방금 바뀐 재화 묶음의 바뀌기 전 수량 {uid: (수량, 시각)}
        self.items = {}                      # 일반 아이템 {uid: (번호, 수량)}
        self.pending = []                    # 아직 마무리 안 된 변화
        self.ap_times = deque(maxlen=200)    # 어비스 포인트가 늘어난 시각들
        self.lock = threading.Lock()
        self.crafts = []                     # 진행 중·결과 대기 제작 [{"t", "char", "recipe", "res", "rt", "kina"}]
        self.item_log = deque(maxlen=300)    # 최근 아이템 수량 변화 (시각, 번호, 변화) — 제작 재료·결과 찾기
        try:
            self.asked = set(read_json(ASKED))
        except Exception:
            self.asked = set()
        self.watch = self.load_watch()       # {아이템 번호: 설명} — 확인 필요 아이템
        self.watch_fired = set()             # 이번 실행에서 이미 요청한 번호 (한 번만)
        try:
            compact_file()                   # 지난 기록 다이어트 (켤 때 한 번)
        except Exception:
            log_error("kina ledger compact")

    @staticmethod
    def load_watch():
        try:
            if not WATCH_FILE.exists():
                write_json(WATCH_FILE, WATCH_DEFAULT, indent=1)
            d = read_json(WATCH_FILE)
            return {int(k): str(v) for k, v in d.items() if str(k).isdigit()}
        except Exception:
            log_error("kina watch load")
            return {}

    def watch_hit(self, tpl, how):
        """확인 필요 아이템이 바뀜 → 아이온랩 스샷 요청 배너 (실행마다 번호당 한 번)"""
        if tpl not in self.watch or tpl in self.watch_fired:
            return
        self.watch_fired.add(tpl)
        q = getattr(self.lab, "q", None)
        if q is None:
            return
        label = self.watch[tpl]
        q.put(("need_shot", {
            "why": "확인 필요 아이템", "unknown": [label], "items": [],
            "hint": f"{how} — 가방(재화면 재화 창)에서 이 아이템에 마우스를 올려 이름·설명이 보이게 하고 F9"}))

    # ---- 아이온랩에서 부르는 곳 ----
    def note_event(self, kind):
        if kind in EVENT_KEEP:
            self.events.append((time.time(), kind))

    def on_op(self, op, body):
        now = time.time()
        if op not in NOISE:
            self.ops.append((now, op))
        try:
            if op == 0x4001 and len(body) >= 4:      # 지역(맵) 들어감: [u32 맵 번호] — 어비스 23 표층·20 하층·22 중층, 1010 = 일반 필드 (2026-12-07 확인)
                self.map_id = int.from_bytes(body[:4], "little")
            elif op == 0x5611 and len(body) > 200:
                self.rebuild(body)
            elif op == 0x3633 and getattr(self, "recon", None):   # 접속 캐릭터 확정 → 잔액 맞춰 보기 (tick 에서)
                self.recon.setdefault("login", now)
            elif op == 0x8D6F and len(body) >= 7:   # 제작 시작
                self.crafts = [c for c in self.crafts if now - c["t"] < CRAFT_WAIT][-5:]
                for c in self.crafts:               # 앞 제작이 결과 없이 끝남 (맞아서 취소 등) → 결과 모름
                    c.setdefault("res", -1)
                    c.setdefault("rt", now)
                self.crafts.append({"t": now, "char": self.lab.char, "recipe": int.from_bytes(body[3:7], "little"),
                                    "flag": body[7] if len(body) > 7 else None, "kina": {}})
            elif op == 0x8D71 and body:             # 제작 결과 (게이지 끝)
                c = next((c for c in self.crafts if "res" not in c), None)
                if c:
                    c["res"], c["rt"] = body[0], now
            elif op == 0x561B and self.stacks is not None:
                self.change(body, now)
            elif op == 0x561B:                   # 접속 가방 정보 없이 켬(게임 중에 재시작) → 처음 본 재화 수량을 기준으로 잡고 다음 변화부터 기록
                cur = [r for r in item_records(body) if r[1] in ALL_CURRENCY]
                if cur:
                    self.stacks = {u: (t, c, k) for u, t, c, k in cur}
                    self.partial = True
        except Exception:
            log_error(f"kina on_op 0x{op:04X}")

    def craft_done(self, now):
        """결과가 나오고 1.5초 지난 제작 (결과 아이템이 같이 들어올 시간) / 너무 오래 결과가 없는 제작 → craft_items 에 한 판 기록"""
        ready = [c for c in self.crafts if ("rt" in c and now - c["rt"] >= 1.5) or now - c["t"] > CRAFT_WAIT]
        if not ready:
            return
        self.crafts = [c for c in self.crafts if c not in ready]
        log = list(self.item_log)
        try:
            d = load_craft()
            for c in ready:
                res = c.get("res", -1)
                used = [{"tpl": tpl, "cnt": n} for ts, tpl, n, nw in log if n < 0 and abs(ts - c["t"]) <= 1.0]
                ut = {u["tpl"] for u in used}
                made = ([{"tpl": tpl, "cnt": n if n > 0 else nw} for ts, tpl, n, nw in log    # 늘어난 수 (새 번호 장비는 그 개수)
                         if (n > 0 or nw > 0) and tpl not in ut and c["rt"] - 0.5 <= ts <= c["rt"] + 1.5] if "rt" in c else [])
                d["log"].append({"t": round(c["t"], 3), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst(c["t"])),
                                 "char": c["char"], "recipe": c["recipe"], "flag": c.get("flag"),
                                 "res": CRAFT_RESULT.get(res, "결과 모름" if res == -1 else f"결과 {res}"),
                                 "made": made, "used": used, "kina": c["kina"]})
            d["log"] = d["log"][-3000:]
            write_json(CRAFT, d)
        except Exception:
            log_error("kina craft save")

    def tick(self):
        """1.5초 지난 변화를 마무리해서 기록"""
        now = time.time()
        if self.crafts:
            self.craft_done(now)
        with self.lock:
            ready = [p for p in self.pending if now - p["t"] >= 1.5]
            self.pending = [p for p in self.pending if now - p["t"] < 1.5]
        for p in ready:
            try:                                 # 한 건이 실패해도 나머지는 기록
                self.finish(p)
            except Exception:
                log_error("kina finish")
        rc = getattr(self, "recon", None)        # 접속(가방 정보) 때 잔액 맞춰 보기 — 캐릭터 이름(0x3633)이 몇 초~수십 초 뒤에 와서 기다렸다가
        # 예전엔 15초 지나면 그냥 맞춰 봤는데, 로딩이 길면 새 캐릭터 가방을 전 캐릭터 것으로 적음 → 가짜 ± (2026-12-16 기록 5건)
        # → 0x3633(접속 캐릭터)을 본 뒤에만. 60초 넘게 안 오면 누구 가방인지 몰라서 맞추지 않음
        if rc and rc.get("login") and (self.lab.char != rc["char0"] or now - rc["login"] > 3):
            self.recon = None
            try:
                self.reconcile(rc)
            except Exception:
                log_error("kina reconcile")
        elif rc and now - rc["t"] > 60:
            self.recon = None

    def reconcile(self, rc):
        """실제 잔액(접속 때 가방 정보) vs 기록의 마지막 잔액 → 다르면 '기록 안 된 차이' 한 줄.
        꺼져 있는 동안 무엇을 기록하는 게 아니라, 켰을 때 보이는 잔액 숫자만 비교함"""
        char = self.lab.char
        if not char:
            return
        last = {}
        srv = char.rsplit("[", 1)[-1] if "[" in char else None
        for e in iter_ledger():                  # 가장 최근 줄 (사냥 묶음은 끝 시각 기준 — 일반·어비스 묶음이 번갈아 열려 있을 수 있음)
            # 키나는 같은 서버 캐릭터끼리 같은 잔액(공유) → 같은 서버 아무 캐릭터의 마지막 줄과 비교. 각인 키나는 캐릭터마다 따로.
            ec = e.get("char") or ""
            mine = ec == char or (e.get("cur") == "kina" and srv and "[" in ec and ec.rsplit("[", 1)[-1] == srv)
            if mine and e.get("t", 0) < rc["t"] and e.get("cur") in rc["tot"]:
                o = last.get(e["cur"])
                if o is None or e.get("t_end", e["t"]) >= o.get("t_end", o["t"]):
                    last[e["cur"]] = e
        for cur, now_total in rc["tot"].items():
            e = last.get(cur)
            if e is None or e.get("total") is None:
                continue
            d = now_total - int(e["total"])
            if d:
                entry = {"t": round(rc["t"], 3), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst(rc["t"])),
                         "char": char, "cur": cur, "delta": d, "total": now_total, "ops": [], "events": [GAP_EVENT],
                         "items": [], "since": e.get("time", "")}
                entry["sig"] = make_sig(entry)
                self._write(entry, classify(entry))

    # ---- 안쪽 ----
    def rebuild(self, body):
        recs = item_records(body)
        self.stacks = {u: (t, c, k) for u, t, c, k in recs if t in ALL_CURRENCY}
        self.partial = False
        self.recon = {"t": time.time(), "tot": self.totals(), "char0": self.lab.char}
        self.items = {u: (t, c) for u, t, c, k in recs if t not in ALL_CURRENCY}
        for u, t, c, k in recs:                  # 접속할 때 이미 가지고 있는 확인 필요 아이템
            if c > 0:
                self.watch_hit(t, f"지금 {self.watch.get(t, t)} 를 {c:,}개 가지고 있어요")

    def totals(self):
        out = {"kina": 0, "bound": 0}
        for tpl, cnt, cont in self.stacks.values():
            if tpl in TRACK:
                out[TRACK[tpl]] += cnt
        return out

    def change(self, body, now):
        recs = item_records(body)
        rec_uids = {r[0] for r in recs}
        cur = [r for r in recs if r[1] in ALL_CURRENCY]
        gained = []
        for uid, tpl, cnt, cont in recs:
            if tpl in ALL_CURRENCY:
                continue
            new_uid = uid not in self.items      # 처음 보는 번호 (장비는 한 개마다 번호가 새로 생김 → 아래 '옮김' 판단과 상관없이 제작 결과로 볼 수 있게)
            if uid not in self.items:            # 같은 아이템 묶음이 새 번호로 다시 옴 (이번 패킷에 없는 옛 번호 묶음) → 늘어난 만큼만
                ou = next((u for u, (t, c) in self.items.items() if t == tpl and u not in rec_uids and 0 < c <= cnt), None)
                if ou:
                    self.items[uid] = self.items.pop(ou)
            old = self.items.get(uid, (tpl, 0))[1]
            if cnt != old or new_uid:
                self.item_log.append((now, tpl, cnt - old, cnt if new_uid else 0))
            if cnt != old:
                gained.append({"tpl": tpl, "cnt": cnt - old})
                self.watch_hit(tpl, f"방금 {self.watch.get(tpl, tpl)} {cnt - old:+,}개")
            self.items[uid] = (tpl, cnt)
        for uid, tpl, cnt, cont in recs:         # 확인 필요 재화 (930100017 등) 수량 변화
            if tpl in ALL_CURRENCY and tpl in self.watch:
                old = sum(c for t, c, k in self.stacks.values() if t == tpl)
                new = sum(c for u2, (t, c, k) in self.stacks.items() if t == tpl and u2 != uid) + cnt
                if new != old:
                    self.watch_hit(tpl, f"방금 {self.watch[tpl]} {new - old:+,}")
        if not cur:
            if gained:
                with self.lock:                  # 재화 변화 직전/직후 아이템 변화도 붙이려고 남김
                    for p in self.pending:
                        if now - p["t"] < 1.5:
                            p["items"] += gained
            return
        if getattr(self, "partial", False):      # 기준만 잡은 상태: 처음 보는 재화는 이번 수량을 기준으로 (통째로 늘었다고 안 적게)
            for uid, tpl, cnt, cont in cur:
                if not any(t == tpl for t, c, k in self.stacks.values()):
                    self.stacks[uid] = (tpl, cnt, cont)
        for uid, tpl, cnt, cont in cur:          # 어비스 포인트가 늘었나 (어비스 사냥 구분용)
            if tpl == ABYSS_POINT and cnt > self.stacks.get(uid, (tpl, cnt, cont))[1]:
                self.ap_times.append(now)
        before = self.totals()
        newstack = set()                         # 이미 가진 재화인데 처음 보는 묶음 → 진짜로 들어온 건지 애매 (게임 중에 켰을 때 등)
        cur_uids = {r[0] for r in cur}           # 이번에 같이 온 묶음은 지우면 안 됨 (1000 → 500+500 반 나눠 옮길 때 원래 묶음을 지워 -500 이 되던 것)
        # 메아리 묶음: 같은 패킷(또는 10초 안)에서 키나 묶음 A 가 x → y 로 바뀌었는데 다른 묶음이 '바뀌기 전 수량 x' 로 옴
        # = 옛 정보가 한 번 더 온 것 → 무시 (2026-12-06 던전 보상: 240만 들어온 순간 직전 잔액 405,195 가 한 번 더 더해진 일)
        self.was = {u: w for u, w in self.was.items() if now - w[1] < 10}
        olds = {(self.stacks[u][0], self.stacks[u][1]) for u, t, c, k in cur
                if u in self.stacks and self.stacks[u][1] != c and t in TRACK}
        olds |= {(self.stacks[u][0], w[0]) for u, w in self.was.items() if u in self.stacks}
        echo = {u for u, t, c, k in cur if t in TRACK and c > 0 and (t, c) in olds
                and (u not in self.stacks or self.stacks[u][1] != c)
                and not any(u2 != u and t2 == t and c2 == c for u2, t2, c2, k2 in cur)}
        cur = [r for r in cur if r[0] not in echo]
        for uid, tpl, cnt, cont in cur:
            if uid not in self.stacks:           # 묶음 통째 이동 = 새 번호 → 같은 수량 반대 칸 묶음 지움
                moved = False
                for ou, (ot, oc, ok) in list(self.stacks.items()):
                    if ou not in cur_uids and ot == tpl and oc == cnt and ok != cont:
                        del self.stacks[ou]
                        moved = True
                        break
                if not moved and tpl in TRACK and any(t == tpl for t, c, k in self.stacks.values()):
                    newstack.add(TRACK[tpl])
            old = self.stacks.get(uid)
            if old and old[1] != cnt:
                self.was[uid] = (old[1], now)        # 바뀌기 전 수량 (옛 정보가 다시 오는지 보려고 몇 초 기억)
            self.stacks[uid] = (tpl, cnt, cont)
        after = self.totals()
        for k in ("kina", "bound"):
            d = after[k] - before[k]
            if d:
                with self.lock:
                    self.pending.append({"t": now, "cur": k, "delta": d, "total": after[k], "items": list(gained),
                                         "flag": NEW_STACK if k in newstack else ""})

    def _write(self, entry, cat):
        """장부에 한 줄 쓰기. 파일 끝의 '아직 열린 줄들'(tail)은 그 자리에서 고쳐 씀:
        - 사냥 드랍: 같은 캐릭터·분류·키나 종류의 열린 사냥 묶음이 있고 마지막 드랍에서 3분 안(같은 게임 날)이면 그 줄에 더함
          (키나·각인 키나가 번갈아 들어와도 각자 묶음에 더해짐). 다른 분류가 들어오면 사냥 묶음은 닫힘
        - 데바니온·펫 이해도 등(MINUTE_CATS): 예전처럼 바로 앞 줄과 같은 분류·같은 1분이면 합침
        쓸 바이트를 먼저 다 만든 뒤 덮어쓰고 남는 끝을 자름 (예외가 나도 앞 줄이 사라지지 않게)"""
        hunt = is_hunt_cat(cat)
        if hunt:
            entry = dict(entry, t_end=entry["t"])
        items, start, prev = self._tail_items()
        expect = start + sum(len(x.get("b", b"")) for x in items)   # 지금 파일 크기 (열린 줄들 끝)
        first_st = "bad" if not items and seal_lost(start) else "ok"   # 끝부분이 지워진 장부에 이어 쓰면 그 자리에 '수정됨' 표시
        same = lambda e: (e["char"] == entry["char"] and e["cur"] == entry["cur"]
                          and (e["delta"] > 0) == (entry["delta"] > 0))
        target = None
        for i, x in enumerate(items):
            if not x["open"]:
                continue
            e = x["e"]
            if is_hunt_cat(x["cat"]):
                if (not hunt or entry["t"] - e.get("t_end", e["t"]) >= HUNT_GAP
                        or game_day(e["t"]) != game_day(entry["t"])):
                    x["open"] = False                    # 다른 분류가 끼었거나 3분 넘게 드랍 없음 → 사냥 묶음 끝
                elif x["cat"] == cat and same(e) and target is None:
                    target = i
            else:                                        # 1분 묶음은 바로 앞 줄일 때만
                if (i == len(items) - 1 and x["cat"] == cat and same(e)
                        and int(e["t"] // 60) == int(entry["t"] // 60)):
                    target = i
                else:
                    x["open"] = False
        if target is not None:
            x = items[target]
            x["e"] = merge_session(x["e"], entry) if hunt else merge_entries(x["e"], entry)
        else:
            items.append({"e": entry, "cat": cat, "open": hunt or merge_group(cat) is not None})
        sg = prev                                        # 서명 사슬: 열린 줄들 바로 앞 줄의 서명부터 이어서
        if first_st == "bad":
            items[0]["st"] = "bad"
        for x in items:
            d, sg = seal(compact(x["e"]), x.get("st", "ok"), sg)
            x["sg"] = sg
            x["b"] = (out_line(LEDGER, json.dumps(d, ensure_ascii=False)) + "\n").encode("utf-8")
        data = b"".join(x["b"] for x in items)
        with LEDGER.open("r+b" if LEDGER.exists() else "w+b") as f:
            f.seek(0, 2)
            if f.tell() != expect:                   # 확인한 뒤 그 사이 다른 프로그램이 줄을 씀 → 고쳐 쓰지 않고 새 줄로 끝에 붙임
                start, sg0 = f.tell(), last_sign(LEDGER, f.tell())
                d, sg = seal(compact(entry), "ok", sg0)
                items = [{"e": entry, "cat": cat, "open": False, "sg": sg,
                          "b": (out_line(LEDGER, json.dumps(d, ensure_ascii=False)) + "\n").encode("utf-8")}]
                data = items[0]["b"]
            f.seek(start)
            f.write(data)
            f.truncate()
        write_seal(items[-1]["sg"] if items else None)
        while items and not items[0]["open"]:            # 닫힌 줄은 앞에서부터 빼고 시작 위치를 뒤로
            x = items.pop(0)
            start, prev = start + len(x["b"]), x["sg"]
        if len(items) > 12:                              # 열린 줄이 너무 많아지면(캐릭터 여러 개 등) 새로 시작
            items, start, prev = [], start + sum(len(x["b"]) for x in items), items[-1]["sg"]
        self._tail = {"items": items, "start": start, "prev": prev, "bytes": b"".join(x["b"] for x in items)}

    def _tail_items(self):
        """지난번에 쓴 열린 줄들이 아직 파일 끝에 그대로 있나 확인 → (열린 줄 목록, 그 시작 위치, 그 앞 줄 서명).
        다른 프로그램이 줄을 썼거나 파일을 다시 썼으면 빈 목록 + 파일 끝 + 파일 마지막 서명"""
        size = LEDGER.stat().st_size if LEDGER.exists() else 0
        tail = getattr(self, "_tail", None)
        if tail and tail["items"] and size == tail["start"] + len(tail["bytes"]):
            try:
                with LEDGER.open("rb") as f:
                    f.seek(tail["start"])
                    if f.read() == tail["bytes"]:
                        return tail["items"], tail["start"], tail["prev"]
            except OSError:
                pass
        return [], size, last_sign(LEDGER, size)

    @staticmethod
    def _snap(dq):
        """deque 복사 (복사 도중 다른 스레드가 바꾸면 다시 시도)"""
        for _ in range(5):
            try:
                return list(dq)
            except RuntimeError:
                time.sleep(0.001)
        return []

    def finish(self, p):
        t = p["t"]
        # 패킷 스레드가 계속 append 하는 deque 라서 그대로 돌면 "deque mutated during iteration" → 복사본으로 돎
        ops = sorted({f"0x{op:04X}" for ts, op in self._snap(self.ops) if t - 2.0 <= ts <= t + 1.5})
        evs = {k for ts, k in self._snap(self.events) if t - 3.0 <= ts <= t + 2.0} | ({p["flag"]} if p.get("flag") else set())
        if any(t - 2.0 <= ts <= t + 1.5 for ts in self._snap(self.ap_times)):
            evs.add(AP_EVENT)
        evs = sorted(evs)
        sign = "+" if p["delta"] > 0 else "-"
        sig = f"{p['cur']}{sign}|{','.join(ops)}|{','.join(evs)}"
        entry = {"t": round(t, 3), "time": time.strftime("%Y-%m-%d %H:%M:%S", kst(t)),
                 "char": self.lab.char, "cur": p["cur"], "delta": p["delta"], "total": p["total"],
                 "ops": ops, "events": evs, "items": p["items"][:20], "sig": sig}
        if getattr(self, "map_id", None) is not None:
            entry["map"] = self.map_id
        cat = classify(entry)
        if CRAFT_OP in ops and p["delta"] < 0:      # 제작비 → 그 순간 시작한 제작에 붙임
            c = next((c for c in self.crafts if abs(c["t"] - t) <= 2.0), None)
            if c:
                c["kina"][p["cur"]] = c["kina"].get(p["cur"], 0) + p["delta"]
        try:
            self._write(entry, cat)
        except Exception:
            log_error("kina ledger save")
        if cat == "기타" and len(ops) <= 60 and not asked_before(sig, self.asked):   # 패킷 종류가 너무 많으면(접속·깨진 읽기) 안 물음
            self.asked.add(sig)
            try:
                write_json(ASKED, sorted(self.asked))
            except Exception:
                log_error("kina asked save")
            names = self.lab.item_names if hasattr(self.lab, "item_names") else {}
            it = ", ".join(f"{names.get(str(g['tpl']), g['tpl'])} {g['cnt']:+}" for g in p["items"][:3])
            label = (f"{CUR_NAME[p['cur']]} {p['delta']:+,} [{' '.join(ops[:6]) or '패킷 없음'}"
                     + (f" 외 {len(ops) - 6}" if len(ops) > 6 else "") + "]")
            self.lab.q.put(("need_shot", {
                "why": f"{CUR_NAME[p['cur']]} {'얻은 곳' if sign == '+' else '쓴 곳'}",
                "unknown": [label], "items": [], "kina_sig": sig,
                "hint": f"방금 {CUR_NAME[p['cur']]} {p['delta']:+,}" + (f" (아이템 {it})" if it else "") +
                        " — 무엇을 했는지 보이는 화면(상점·강화·거래소 창 등)을 띄우고 F9. 화면이 없으면 메모 칸에 적어 주세요"}))
