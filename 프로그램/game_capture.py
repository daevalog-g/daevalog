# -*- coding: utf-8 -*-
"""게임 패킷 읽기 (아이온랩·숙제관리 공통)

- 모든 네트워크 장치(루프백 포함)의 TCP 를 읽음
- 서버 포트 13328 흐름이 보이면 그것만 씀 (부스터 없음 / GearUP 라우팅 모드)
- 13328 이 안 보이면 패킷 '내용' 으로 게임 통신을 찾음 (GearUP 프로세스 모드: 127.0.0.1 의 다른 포트)
  · 끝까지 정확히 게임 프레임으로 나뉘는 패킷 3개 이상 + 서버만 보내는 패킷(PROBE_OPS) 5개 이상
  · 판단하는 동안 받은 패킷도 모아 뒀다가 다시 읽음 (접속 직후 숙제·인벤토리·데바패스)
  · 새로 찾은 게임 연결로 바로 바꾸고, 같은 통신이 두 군데서 보여도 한 흐름만 씀
- VPN·터널 장치의 '이더넷 머리 없는' 패킷도 직접 IP 로 해석 (raw_ip)

쓰는 쪽: class X(GameCapture) 로 상속하고 self.streams = {} 와 on_frame(frame) 을 만들면 됨.
cap_log(*a) 를 덮어쓰면 진단 기록을 받을 수 있음.
"""
import threading
import time

from scapy.all import IP, TCP, Raw, conf, sniff

import cp_watch as cw

try:
    from paths import log_error
except Exception:
    def log_error(where):
        pass

GAME_PORT = cw.GAME_PORT


def game_running():
    try:
        import subprocess
        out = subprocess.run(["tasklist", "/fi", "imagename eq Aion2.exe", "/nh"], capture_output=True,
                             encoding="mbcs", errors="replace", timeout=10,
                             creationflags=0x08000000).stdout   # mbcs = 한국어 윈도우 글자 (게임이 꺼져 있으면 한국어 안내가 나와 utf-8 로는 못 읽음)
        return "aion2.exe" in out.lower()          # 실제 이름은 AION2.exe 로 나올 때도 있음 (12-28)
    except Exception:
        return False


class GameCapture:
    def cap_log(self, *a):
        pass

    def feed(self, key, chunk):
        self.last_feed = time.time()                 # 게임 통신이 들어온 마지막 시각 (멈춤 감시)
        buf = self.streams.setdefault(key, bytearray())
        buf.extend(chunk)
        if len(buf) > 2 * 1024 * 1024:
            buf.clear()
            return
        while buf:
            length, n = cw.read_varint(buf)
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
            try:
                self.on_frame(frame)
            except Exception:                        # 패킷 하나가 잘못돼도 조각 순서(feed_tcp)는 그대로 이어지게
                log_error("on_frame")

    # 서버만 보내는 게임 패킷 (포트가 13328 이 아닐 때 '게임 통신' 으로 인정하는 기준)
    #   GearUP 같은 부스터가 게임 통신을 PC 안쪽(루프백)의 다른 포트로 돌리면 13328 이 안 보임 → 내용으로 찾음
    #   0x3600 = 서버가 계속 보내는 신호 (가만히 있어도 10초에 200개). 보내는 쪽(나→서버)은 암호화돼 번호가 제각각이라 안 겹침
    #   (2026-12-02 GearUP 프로세스 모드에서 양방향 확인). 0x371C·0x371D = 주변 움직임
    PROBE_OPS = {0x3600, 0x371C, 0x371D, 0x3656, 0x3633, 0x5611, 0x561B, 0x5683, 0x5684, 0x610B, 0x610C, 0xE324,
                 0x3804, 0x3805, 0x382A, 0x382B, 0x382C}

    def frame_ops(self, pkt, depth=0):
        """프레임 하나 → 패킷 번호 목록 (압축 묶음이면 안쪽까지). 형식이 이상하면 []"""
        try:
            _, n = cw.read_varint(pkt)
            if not n or len(pkt) <= n + 2:          # 읽기 실패면 (None, 0) 이 옴 → n 이 0
                return []
            extra = 1 if 240 <= pkt[n] < 255 else 0
            lo, hi = pkt[n + extra], pkt[n + extra + 1]
            if lo == 255 and hi == 255:
                if depth >= 3:
                    return []
                off = n + extra + 2
                restored = cw.lz4_block_decompress(pkt[off + 4:], int.from_bytes(pkt[off:off + 4], "little"))
                out = []
                for inner in cw.split_frames(restored):
                    out += self.frame_ops(inner, depth + 1)
                return out
            return [lo | (hi << 8)]
        except Exception:
            return []

    def probe_ops(self, data):
        """TCP 내용(처음부터 프레임이 시작한다고 보고) → 온전한 프레임들의 패킷 번호. 프레임 경계가 안 맞으면 []"""
        ops, i = [], 0
        while i < len(data):
            length, n = cw.read_varint(data[i:i + 5])
            if not length or n is None:
                break
            real = length + n - 4
            if real <= n or real > 512 * 1024 or i + real > len(data):
                break
            ops += self.frame_ops(bytes(data[i:i + real]))
            i += real
        self.probe_exact = (i == len(data) and len(ops) > 0)   # 패킷이 끝까지 정확히 프레임으로 나뉨 (암호화 데이터는 거의 불가능)
        return ops

    # ---- 처리 속도 재기 (보스 알림이 늦게 뜨는지 확인용) ----
    def perf_add(self, key, v):
        """재는 값 하나 더하기 → perf[key] = [합, 최대, 개수]"""
        st = self.__dict__.setdefault("perf", {}).setdefault(key, [0.0, 0.0, 0])
        st[0] += v
        st[1] = max(st[1], v)
        st[2] += 1

    def on_packet(self, p):
        t0 = time.perf_counter()
        now = time.time()
        try:
            self.cap_t = float(p.time)            # 장치가 패킷을 받은 시각
        except Exception:
            self.cap_t = now
        self.perf_add("lag", max(0.0, now - self.cap_t))
        try:
            self._on_packet(p)
        except Exception:                            # 여기서 오류가 새면 scapy 가 그 장치 읽기를 조용히 닫아 버림 (12-28 캐릭터 전환 멈춤)
            log_error("on_packet")
        finally:
            self.perf_add("busy", time.perf_counter() - t0)

    def _on_packet(self, p):
        ip = p[IP] if p.haslayer(IP) else self.raw_ip(p)
        if ip is None or not ip.haslayer(TCP):
            return
        t = ip[TCP]
        key = f"{ip.src}:{t.sport}>{ip.dst}:{t.dport}"
        if not ip.haslayer(Raw):
            return
        now = time.time()
        data = bytes(ip[Raw].load)
        if t.sport == GAME_PORT:                     # GearUP 라우팅 모드·부스터 없음: 13328 이 그대로 보임
            self.port_ts = now
        else:                                        # GearUP 프로세스 모드 등: 다른 포트·루프백 → 내용으로 찾음
            if not self.probe_stream(key, t, data):
                return
            # 같은 게임 통신이 두 군데(13328 + 부스터 가상 장치)에서 보이면 두 번 세게 됨 → 13328 이 살아 있으면 안 씀,
            # 내용으로 찾은 흐름도 한 번에 하나만
            if now - getattr(self, "port_ts", 0) < 10:
                return
            act = getattr(self, "content_key", None)
            # 새로 게임으로 판정된 흐름은 바로 바꿈 (다시 접속 = 게임이 새 연결을 만듦 → 접속 패킷이 바로 옴).
            # 그 외에는 쓰던 흐름이 10초 조용할 때만 바꿈
            if act != key and key != getattr(self, "newest_game", None) and now - getattr(self, "content_ts", 0) < 10:
                return
            if act != key:
                self.newest_game = None
                self.cap_log("use content stream", key)
                self.streams.pop(key, None)
                self.tcp_order().pop(key, None)       # 모아 둔 것(순서 번호 없음)을 읽은 뒤 지금 패킷부터 새로 셈
                for d in (getattr(self, "replay", None) or {}).pop(key, []):   # 판단하는 동안 모아 둔 접속 패킷부터
                    self.feed(key, d)
            self.content_key, self.content_ts = key, now
        if not getattr(self, "got_packet", False):      # 진단: 게임 패킷이 처음 들어온 순간
            self.got_packet = True
            self.cap_log("game packet first", key, "decoded" if not p.haslayer(IP) else "")
        self.feed_tcp(key, int(t.seq), data)

    def tcp_order(self):
        od = getattr(self, "_tcp", None)
        if od is None:
            od = self._tcp = {}
        return od

    def feed_tcp(self, key, seq, data):
        """TCP 순서 번호로 조각 순서를 맞춘 뒤 feed (2026-12-15).
        전에는 받은 순서대로 이어 붙여서, 같은 조각이 두 번(재전송·두 장치) 오거나 순서가 바뀌면
        프레임 경계가 어긋나 근처 패킷(접속 캐릭터 0x3633 등)이 깨져 버려졌음 → 캐릭터 전환을 가끔 놓침"""
        od = self.tcp_order()
        st = od.get(key)
        if st is None:                               # 처음 보는 흐름: 지금 조각부터
            od[key] = {"next": (seq + len(data)) & 0xFFFFFFFF, "hold": {}, "gap_t": 0}
            self.feed(key, data)
            return
        d = (seq - st["next"]) & 0xFFFFFFFF
        if 4 * 1024 * 1024 <= d <= 0x100000000 - 4 * 1024 * 1024:   # 번호가 아주 멀리 뜀 = 같은 포트로 새로 연결됨 → 처음부터
            self.cap_log("tcp restart", key)
            buf = self.streams.get(key)
            if buf is not None:
                buf.clear()
            od[key] = {"next": (seq + len(data)) & 0xFFFFFFFF, "hold": {}, "gap_t": 0}
            self.feed(key, data)
            return
        if d >= 0x80000000:                          # 이미 받은 부분 (재전송·중복)
            back = 0x100000000 - d
            if back >= len(data):
                return
            data, d = data[back:], 0                 # 겹치는 앞부분만 버리고 새 부분은 씀
        if d > 0:                                    # 앞 조각이 아직 안 옴 → 잠깐 보관
            st["hold"][seq] = data
            if not st["gap_t"]:
                st["gap_t"] = time.time()
            if len(st["hold"]) > 200 or time.time() - st["gap_t"] > 1.0:
                self._tcp_skip(key, st)              # 빠진 조각이 끝내 안 옴 → 건너뜀
            return
        self.feed(key, data)
        st["next"] = (st["next"] + len(data)) & 0xFFFFFFFF
        self._tcp_drain(key, st)

    def _tcp_drain(self, key, st):
        while st["hold"]:
            nxt = st["next"]
            s = min(st["hold"], key=lambda x: ((x - nxt) & 0xFFFFFFFF) ^ 0x80000000)   # 이미 받은 부분 → 바로 다음 순
            rel = (s - nxt) & 0xFFFFFFFF
            if 0 < rel < 0x80000000:                 # 다음 조각은 아직 안 옴
                break
            dd = st["hold"].pop(s)
            if rel:                                  # 앞부분이 이미 받은 것 → 잘라 냄
                back = 0x100000000 - rel
                if back >= len(dd):
                    continue
                dd = dd[back:]
            self.feed(key, dd)
            st["next"] = (nxt + len(dd)) & 0xFFFFFFFF
        if not st["hold"]:
            st["gap_t"] = 0

    def _tcp_skip(self, key, st):
        nxt = st["next"]
        first = min(st["hold"], key=lambda s: (s - nxt) & 0xFFFFFFFF)
        self.cap_log("tcp gap", key, "missing", (first - nxt) & 0xFFFFFFFF, "held", len(st["hold"]))
        buf = self.streams.get(key)
        if buf is not None:                          # 빠진 자리 앞에서 이어 붙던 것은 버림 (경계가 어긋남)
            buf.clear()
        st["next"], st["gap_t"] = first, time.time()
        self._tcp_drain(key, st)

    def probe_stream(self, key, t, data):
        """포트 13328 이 아닌 TCP 흐름이 게임 통신인지 내용으로 판단. 게임이면 True (그때부터 feed)"""
        st = getattr(self, "probe", None)
        if st is None:
            st = self.probe = {}
        s = st.get(key)
        if s == "game":
            return True
        if s == "no" or t.sport in (80, 443) or t.dport in (80, 443):
            return False
        # 이미 게임으로 판정한 흐름의 반대 방향 = 나→서버(암호화). 우연히 형식이 맞아도 갈아타면 안 됨
        if st.get(">".join(reversed(key.split(">")))) == "game":
            return False
        now = time.time()
        if now - getattr(self, "probe_swept", 0) > 10:   # 판정 못 끝내고 1분 넘게 조용한 흐름은 버림 (모아 둔 것 최대 4MB씩이 계속 남던 것)
            self.probe_swept = now
            for k in [k for k, v in st.items() if isinstance(v, dict) and now - v.get("last", now) > 60]:
                del st[k]
        s = st.setdefault(key, {"hits": 0, "seen": 0, "exact": 0, "held": [], "size": 0})
        s["last"] = now
        s["seen"] += 1
        ops = self.probe_ops(data)
        if self.probe_exact:                         # 끝까지 정확히 나뉜 패킷만 셈 (GearUP 암호화 통신이 우연히 맞는 것 막기)
            s["exact"] += 1
            s["hits"] += sum(1 for o in ops if o in self.PROBE_OPS)
        if s["size"] < 4 * 1024 * 1024:              # 판단하는 동안 받은 것도 모아 둠 (접속 직후 숙제·인벤토리·데바패스가 여기 있음)
            s["held"].append((data, bool(ops)))
            s["size"] += len(data)
        if s["hits"] >= 5 and s["exact"] >= 3:
            st[key] = "game"
            self.newest_game = key
            self.cap_log("game stream by content", key, "held", len(s["held"]))
            # 모아 둔 것 중 프레임 시작과 맞는 첫 패킷부터 다시 읽음 (마지막 = 지금 패킷은 on_packet 이 이어서 feed)
            start = next((i for i, (_, ok) in enumerate(s["held"]) if ok), None)
            self.replay = getattr(self, "replay", None) or {}
            self.replay[key] = [d for d, _ in s["held"][start:-1]] if start is not None else []
            return True
        if s["seen"] > 300:
            if s["hits"] == 0:                       # 게임이 아닌 흐름은 그만 봄
                st[key] = "no"
            else:                                    # 300개 안에 기준을 못 채우면 처음부터 (암호화 통신의 우연이 쌓이지 않게)
                del st[key]
        return False

    def raw_ip(self, p):
        """scapy 가 IP 로 못 알아본 패킷(VPN·터널 장치는 이더넷 머리 없이 IP 가 바로 오거나 4바이트 머리가 붙음)
        → 직접 IP 로 다시 해석. 다른 미터기는 이런 장치도 읽어서, 같은 VPN 인데 숙제관리만 못 읽는 일이 있었음"""
        try:
            b = bytes(p)
        except Exception:
            return None
        for off in (0, 4, 14, 16):                   # 0 = 머리 없음(RAW), 4 = NULL/루프백, 14 = 이더넷, 16 = Linux SLL
            if len(b) > off + 40 and b[off] >> 4 == 4:
                try:
                    cand = IP(b[off:])
                    if cand.haslayer(TCP):
                        return cand
                except Exception:
                    pass
        self.undecoded = getattr(self, "undecoded", 0) + 1
        return None

    def watchdog(self, names):
        """진단: 90초 동안 게임 패킷이 하나도 없으면 원인 찾기용 기록 (errors.log)
        - 게임이 쓰는 포트가 바뀌었는지 보려고 15초 동안 모든 TCP 의 상대 포트를 세어 둠"""
        time.sleep(90)
        if getattr(self, "got_packet", False):
            return
        tops = "?"
        try:
            from collections import Counter
            cnt = Counter()
            pk = sniff(iface=names or None, filter="tcp", timeout=15, store=True)
            for x in pk:
                x = x[IP] if x.haslayer(IP) else self.raw_ip(x)
                if x is not None and x.haslayer(TCP):
                    port = min(x[TCP].sport, x[TCP].dport)
                    if port not in (80, 443):
                        cnt[port] += 1
            tops = ", ".join(f"{k}:{v}" for k, v in cnt.most_common(6)) or "없음"
        except Exception as e:
            tops = f"측정 실패 {e!r}"
        msg = (f"90초 동안 게임 패킷 없음 (포트 {GAME_PORT}). 해석 못 한 패킷 {getattr(self, 'undecoded', 0)}개. "
               f"내용으로 본 흐름 {len(getattr(self, 'probe', {}))}개. 네트워크 장치 {len(names)}개: {names}. "
               f"15초 동안 많이 보인 TCP 포트(80·443 제외): {tops}. "
               "확인: Npcap 설치(WinPcap 호환 모드) · VPN/게임 부스터(ExitLag, GearUP 등) · 관리자 권한")
        self.cap_log("watchdog", msg)
        try:
            raise RuntimeError(msg)
        except RuntimeError:
            log_error("게임 패킷 없음")

    def _run(self, nm):
        """장치 하나를 계속 읽음. 읽기가 중간에 닫히면 다시 엶
        (12-28: 루프백 읽기만 조용히 닫혀서 캐릭터를 바꿔도 화면이 그대로였음 — 스레드가 끝나면 stall_watch 로도 못 살림)"""
        flt, worked = {"filter": "tcp"}, False        # 포트 상관없이 TCP 전부 (13328 이 아닌 경로로 오는 게임 통신도 내용으로 찾음)
        while not getattr(self, "stopped", False):
            t0 = time.time()
            try:
                sniff(iface=nm, prn=self.on_packet, store=False, **flt)
                worked = True
                raise RuntimeError("패킷 읽기가 중간에 닫힘 → 다시 엶")
            except Exception:
                log_error(f"sniff {nm}")             # Npcap 이 없거나 이 네트워크 장치를 못 읽을 때, 중간에 닫혔을 때
            if not worked:
                if not flt:                          # 필터 없이도 못 여는 장치 → 그만
                    return
                self.cap_log("sniff no filter", nm)  # 필터가 안 먹는 장치(일부 VPN) → 필터 없이 읽고 포트는 직접 거름
                flt = {}
                continue
            time.sleep(1 if time.time() - t0 > 30 else 10)   # 열자마자 또 닫히면 천천히

    def start_sniffing(self):
        """모든 장치(루프백 포함)에서 TCP 를 읽기 시작. 장치 목록을 돌려줌"""
        # 루프백도 포함: 부스터(GearUP 등)가 게임 통신을 PC 안쪽 프록시로 돌리면 루프백에서만 보임
        names = [i.name for i in conf.ifaces.values() if getattr(i, "name", None)]
        self.cap_log("ifaces", names)
        if not names:                                # Npcap 이 없으면 장치 목록이 비어서 아무 오류 없이 아무것도 못 읽음
            try:
                raise RuntimeError("네트워크 장치 0개 — Npcap 이 설치돼 있지 않은 것 같아요 (https://npcap.com, WinPcap 호환 모드 체크)")
            except RuntimeError:
                log_error("Npcap 없음")
        for nm in names:
            threading.Thread(target=lambda nm=nm: self._run(nm), daemon=True).start()
        threading.Thread(target=self.watchdog, args=(names,), daemon=True).start()
        threading.Thread(target=self.stall_watch, daemon=True, name="stall_watch").start()
        return names

    def reset_capture(self):
        """게임 흐름을 처음부터 다시 찾음 (붙잡고 있던 흐름·판정·순서 번호를 다 버림)"""
        for k in ("probe", "content_key", "newest_game", "replay", "_tcp"):
            self.__dict__.pop(k, None)
        self.content_ts = self.port_ts = 0
        try:
            self.streams.clear()
        except Exception:
            pass

    def stall_watch(self):
        """패킷이 잘 오다가 60초 넘게 끊기면 게임 흐름을 다시 찾음 (2026-12-17 02:58: 게임이 GearUP 쪽으로
        새 연결을 만든 뒤 데바로그·아이온랩 둘 다 계속 못 받음 — 다시 켜면 바로 받음 → 붙잡고 있던 상태 문제).
        게임을 끈 동안에도 돌지만 상태만 비우는 거라 해 없음. 한 번 비운 뒤에는 다시 받을 때까지 안 함"""
        done = 0
        while True:
            time.sleep(15)
            if getattr(self, "stopped", False):      # 읽기를 일부러 멈춘 경우
                return
            last = getattr(self, "last_feed", 0)
            if not last or time.time() - last < 60 or done == last:
                continue
            done = last
            self.reset_capture()
            self.cap_log("stall reset", time.strftime("%H:%M:%S", time.localtime(last)))
            if not game_running():                   # 게임을 끈 거면 오류 기록은 안 남김
                continue
            try:
                raise RuntimeError(f"게임 패킷이 60초 넘게 안 와서 게임 흐름을 다시 찾음 (마지막 {time.strftime('%H:%M:%S', time.localtime(last))})")
            except RuntimeError:
                log_error("패킷 끊김 → 다시 찾기")
