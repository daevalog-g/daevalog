"""
전투력만 읽는 간단한 프로그램 (A2DIL2와 같은 방식)

게임 서버가 캐릭터 접속 때 보내는 캐릭터 정보 패킷(opcode 0x3633 / 0x3645)에서
캐릭터 이름과 전투력을 읽어 보여 줍니다.

준비:  py -m pip install scapy      (Npcap 필요)
실행:  관리자 권한 명령 프롬프트에서  py "%USERPROFILE%\\Desktop\\cp_watch.py"
사용:  켜 둔 채로 캐릭터 선택창에 나갔다가 다시 접속 → 전투력이 표시됨
기록:  바탕화면 cp_watch.log
"""
import time
from pathlib import Path

import os
import threading

from scapy.all import IP, TCP, Raw, conf, sniff

OPCODES = {(0x33, 0x36): "0x3633"}  # 내 캐릭터 정보 (0x3645는 주변 다른 유저라 제외)
CP_MIN, CP_MAX = 50_000, 10_000_000
import sys as _sys
try:
    import paths as _P                      # 폴더 구조 (정리 후: aion_lab\데이터)
    LOG = _P.DATA / "cp_watch.log"
except Exception:
    LOG = (Path(_sys.executable).with_name("cp_watch.log") if getattr(_sys, "frozen", False)
           else Path(__file__).with_name("cp_watch.log"))
DEBUG = False  # True로 바꾸면 패킷 원본(hex)도 기록

streams = {}
last_shown = {}


def read_varint(b, pos=0):
    val = shift = 0
    for k in range(5):
        if pos + k >= len(b):
            return None, 0
        c = b[pos + k]
        val |= (c & 0x7F) << shift
        if not c & 0x80:
            return val, k + 1
        shift += 7
    return None, 0


def i64_from_end(pkt, off):
    if len(pkt) < off:
        return None
    v = int.from_bytes(pkt[len(pkt) - off:len(pkt) - off + 8], "little", signed=True)
    return v if CP_MIN <= v <= CP_MAX else None


def combat_power(pkt):
    """A2DIL2 방식: 끝쪽 1KB에서 같은 int64 값이 두 번 연속인 곳, 없으면 끝에서 고정 위치"""
    start = max(0, len(pkt) - 1024)
    for i in range(start, len(pkt) - 16 + 1):
        a = int.from_bytes(pkt[i:i + 8], "little", signed=True)
        if CP_MIN <= a <= CP_MAX and a == int.from_bytes(pkt[i + 8:i + 16], "little", signed=True):
            return a, f"pair@{i}"
    for off in (98, 48, 57):
        v = i64_from_end(pkt, off)
        if v:
            return v, f"end-{off}"
    return None, None


def character_name(pkt, body_start):
    """opcode 뒤 32바이트 안의 0x37 표식 다음: [varint 길이][UTF-8 이름]"""
    for j in range(body_start, min(len(pkt) - 2, body_start + 32) + 1):
        if pkt[j] != 0x37:
            continue
        n, k = read_varint(pkt, j + 1)
        if not n or n > 54:
            continue
        raw = pkt[j + 1 + k:j + 1 + k + n]
        try:
            name = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if name and name.isprintable():
            return name
    return "?"


def log(text, show=True):
    if show:
        print(text, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(text + "\n")


def lz4_block_decompress(src, size):
    """순수 파이썬 LZ4 블록 해제 (lz4 패키지 없이 동작)"""
    dst = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        dst += src[i:i + lit]
        i += lit
        if i >= n or len(dst) >= size:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        mlen = token & 15
        if mlen == 15:
            while True:
                b = src[i]
                i += 1
                mlen += b
                if b != 255:
                    break
        mlen += 4
        start = len(dst) - off
        if off <= 0 or start < 0:
            raise ValueError("bad lz4 offset")
        for k in range(mlen):
            dst.append(dst[start + k])
    return bytes(dst[:size])


stats = {"frames": 0, "compressed": 0, "fail": 0, "last": time.time()}


def split_frames(data):
    pos = 0
    while pos < len(data):
        length, n = read_varint(data, pos)
        if length == 0:
            pos += 1
            continue
        if not length:
            return
        real = length + n - 4
        if real <= n or pos + real > len(data):
            return
        yield data[pos:pos + real]
        pos += real


def on_frame(pkt, depth=0):
    stats["frames"] += 1
    _, n = read_varint(pkt)
    if len(pkt) <= n + 2:
        return
    extra = 1 if 240 <= pkt[n] < 255 else 0
    # 압축 묶음: [길이][(플래그)][FF FF][원래 크기 u32][LZ4 블록]
    if len(pkt) > n + extra + 1 and pkt[n + extra] == 255 and pkt[n + extra + 1] == 255 and depth < 3:
        off = n + extra + 2
        if len(pkt) < off + 4:
            return
        size = int.from_bytes(pkt[off:off + 4], "little")
        try:
            restored = lz4_block_decompress(pkt[off + 4:], size)
        except Exception:
            stats["fail"] += 1
            return
        stats["compressed"] += 1
        for inner in split_frames(restored):
            on_frame(inner, depth + 1)
        return
    if (pkt[n + extra], pkt[n + extra + 1]) == (0x56, 0x36) and len(pkt) >= n + extra + 10:  # 실시간 전투력
        cp = int.from_bytes(pkt[n + extra + 2:n + extra + 10], "little", signed=True)
        prev = last_shown.get("__live")
        if 0 < cp < 100_000_000 and cp != prev:
            diff = "" if prev is None else f"  ({cp - prev:+,})"
            log(f"[{time.strftime('%H:%M:%S')}] 전투력 {cp:,}{diff}")
            last_shown["__live"] = cp
        return
    op = OPCODES.get((pkt[n + extra], pkt[n + extra + 1]))
    if not op:
        return
    name = character_name(pkt, n + extra + 2)
    cp, where = combat_power(pkt)
    stamp = time.strftime("%H:%M:%S")
    if cp is None:
        log(f"[{stamp}] 내 캐릭터={name}  전투력을 읽지 못했어요 (cp_watch.log 확인)")
        log("  hex: " + pkt.hex(" "), show=False)
        return
    prev = last_shown.get(name)
    diff = "" if prev is None or prev == cp else f"  (이전 {prev:,} → {cp - prev:+,})"
    same = "  (변화 없음)" if prev == cp else ""
    log(f"[{stamp}] 접속: {name}  (서버 저장 전투력 {cp:,})")
    last_shown[name] = cp
    if DEBUG:
        log("  hex: " + pkt.hex(" "))


GAME_PORT = 13328  # A2DIL2 기본 게임 서버 포트
seen_ifaces = {}


def heartbeat_loop():
    announced = False
    waited = 0
    while True:
        time.sleep(5)
        waited += 5
        if seen_ifaces and not announced:
            announced = True
            print("게임 연결 확인됨 — 전투력이 바뀌면 바로 표시돼요.", flush=True)
        elif not seen_ifaces and waited == 60:
            print("아직 게임 통신이 안 보여요. 게임이 켜져 있는지 확인해 주세요.", flush=True)
        if waited % 300 == 0:
            game = ", ".join(f"{k}({v})" for k, v in seen_ifaces.items()) or "없음"
            log(f"  [상태] 패킷 {stats['frames']} / 압축 {stats['compressed']} / 실패 {stats['fail']} / 어댑터 {game}", show=False)


def feed(key, chunk):
    buf = streams.setdefault(key, bytearray())
    buf.extend(chunk)
    if len(buf) > 2 * 1024 * 1024:
        buf.clear()
        return
    while buf:
        length, n = read_varint(buf)
        if length == 0:
            del buf[:1]
            continue
        if length is None:
            if len(buf) >= 5:
                buf.clear()
            return
        real = length + n - 4
        if real <= n or real > 512 * 1024:
            buf.clear()
            return
        if len(buf) < real:
            return
        frame = bytes(buf[:real])
        del buf[:real]
        on_frame(frame)


def on_packet(p):
    if not (p.haslayer(TCP) and p.haslayer(Raw) and p.haslayer(IP)):
        return
    sport, dport = p[TCP].sport, p[TCP].dport
    if GAME_PORT not in (sport, dport):
        return
    iface = getattr(p, "sniffed_on", "?")
    seen_ifaces[iface] = seen_ifaces.get(iface, 0) + 1
    feed(f"{p[IP].src}:{sport}>{p[IP].dst}:{dport}", bytes(p[Raw].load))


if __name__ == "__main__":
    os.system("title 아이온2 전투력")
    log(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 전투력 감시 시작 =====", show=False)
    print("아이온2 전투력 감시 중 (끄려면 이 창을 닫으세요)\n", flush=True)
    ifaces = [i for i in conf.ifaces.values()
              if getattr(i, "name", None) and "loopback" not in str(i.name).lower()]
    names = [i.name for i in ifaces]
    log("감시하는 네트워크 어댑터: " + ", ".join(names), show=False)
    threading.Thread(target=heartbeat_loop, daemon=True).start()

    def run(name):
        try:
            sniff(iface=name, prn=on_packet, store=False, filter=f"tcp port {GAME_PORT}")
        except Exception as e:
            log(f"  (어댑터 {name} 건너뜀: {e})", show=False)

    for name in names:
        threading.Thread(target=run, args=(name,), daemon=True).start()
    while True:
        time.sleep(1)
