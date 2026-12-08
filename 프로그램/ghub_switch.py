"""로지텍 G HUB 프로필 자동 전환 (직업별 마우스 매크로)

캐릭터가 접속하면 직업 이름(예: "수호성")을 받아, G HUB 프로필 중 이름에 그 직업명이
들어간 프로필(예: "아이온 수호성")을 활성 프로필로 바꾼다.

- G HUB 에이전트(lghub_agent)가 열어 두는 로컬 웹소켓 ws://127.0.0.1:9010 (subprotocol "json") 사용.
    GET /profiles        → payload.profiles[] (name, id, applicationId ...)
    GET /profile/active  → payload.id
    SET /profile/active  payload {"id": 프로필 id}  → result.code == "SUCCESS"
  (2026-12-06 이 PC 에서 실제로 확인: 회랑 ↔ 아이온 전환 성공)
- 게임에는 어떤 키/클릭 입력도 보내지 않음. G HUB 설정(활성 프로필)만 바꿈.
- G HUB 가 꺼져 있거나 맞는 프로필이 없으면 아무것도 안 함. 예외는 밖으로 안 던짐.
- 표준 라이브러리만 사용 (exe 빌드에 추가 패키지 불필요).
"""
import base64
import json
import os
import socket
import struct
import threading
import time

HOST, PORT = "127.0.0.1", 9010
TIMEOUT = 2.0
_lock = threading.Lock()


class _WS:
    """G HUB 에이전트 전용 최소 웹소켓 클라이언트 (텍스트 프레임만)"""

    def __init__(self):
        self.s = socket.create_connection((HOST, PORT), timeout=TIMEOUT)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET / HTTP/1.1\r\nHost: localhost:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               "Sec-WebSocket-Protocol: json\r\nOrigin: file://\r\n\r\n")
        self.s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.s.recv(1)
            if not c:
                raise ConnectionError("handshake closed")
            head += c
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("handshake failed")
        self.n = 0

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass

    def _recv_exact(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise ConnectionError("closed")
            b += c
        return b

    def _recv(self):
        while True:
            b1, b2 = self._recv_exact(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            data = self._recv_exact(n)
            if b1 & 0x0F == 1:                      # 텍스트 프레임만 (ping 등은 무시)
                return json.loads(data.decode("utf-8", "replace"))

    def call(self, verb, path, payload=None):
        self.n += 1
        mid = f"aionlab{self.n}"
        msg = {"msgId": mid, "verb": verb, "path": path}
        if payload is not None:
            msg["payload"] = payload
        data = json.dumps(msg).encode()
        mask = os.urandom(4)
        ln = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | ln]) if ln < 126 else bytes([0x80 | 126]) + struct.pack(">H", ln))
        self.s.sendall(hdr + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))
        end = time.time() + TIMEOUT * 2              # 다른 알림이 끼어 와도 4초까지는 기다림 (전엔 20개 세고 포기)
        while time.time() < end:
            r = self._recv()
            if r.get("msgId") == mid or (r.get("path") == path and r.get("result")):
                return r
        raise TimeoutError(path)


def _try_switch(job):
    """한 번 시도. (끝났는지, 결과 문자열)"""
    ws = None                                       # 같은 직업이어도 G HUB 쪽 활성 프로필을 매번 확인 (G HUB 가 스스로 바꿨을 수 있음)
    try:
        ws = _WS()
        profiles = (ws.call("GET", "/profiles").get("payload") or {}).get("profiles", [])
        hit = [p for p in profiles if job in (p.get("name") or "")]
        if not hit:
            return True, f"no profile for {job}"
        target = hit[0]
        # G HUB 는 창 전환(포커스 바뀜) 때마다 "그 앱의 기본 프로필"(activeForApplication)로 되돌림.
        # /profile/active 만 바꾸면 기본은 옛 직업 그대로라 왔다 갔다 함 (2026-12-18 마도성↔검성).
        # G HUB 화면에서 프로필을 고를 때와 똑같이 기본 프로필도 같이 바꿔 둠.
        fixed = ""
        if not target.get("activeForApplication"):
            r = ws.call("SET", "/profile", {"id": target.get("id"), "activeForApplication": True})
            fixed = " +default" if (r.get("result") or {}).get("code") == "SUCCESS" else " default-fail"
        active = (ws.call("GET", "/profile/active").get("payload") or {}).get("id")
        if active == target.get("id"):
            return True, f"already {target.get('name')}{fixed}"
        was = next((p.get("name") for p in profiles if p.get("id") == active), active)   # 바꾸기 전 프로필 (기록용)
        r = ws.call("SET", "/profile/active", {"id": target.get("id")})
        code = (r.get("result") or {}).get("code")
        if code != "SUCCESS":
            return False, f"{target.get('name')}: {code}"
        time.sleep(1.0)                             # 바로 다시 읽어서 진짜 바뀌었는지 확인 (G HUB 가 되돌리는 경우 대비)
        active = (ws.call("GET", "/profile/active").get("payload") or {}).get("id")
        if active != target.get("id"):
            return False, f"{target.get('name')}: reverted (from {was})"
        return True, f"{target.get('name')}: SUCCESS (from {was}){fixed}"
    except Exception as e:                           # G HUB 꺼짐·응답 없음 등
        return False, f"ghub error {type(e).__name__}"
    finally:
        if ws:
            ws.close()


def switch_to_job(job):
    """직업명이 이름에 들어간 G HUB 프로필로 전환. 실패하면 2초·5초 뒤 다시 (최대 3번). 결과 문자열을 돌려줌 (로그용)."""
    if not job:
        return "no job"
    tries = []
    for wait in (0, 2, 5):
        if wait:
            time.sleep(wait)
        with _lock:
            done, res = _try_switch(job)
        tries.append(res)
        if done:
            break
    return res if len(tries) == 1 else " / ".join(tries)


_active = {"t": 0.0, "name": ""}


def active_name(max_age=10.0):
    """지금 G HUB 활성 프로필 이름 (화면 표시용, 10초 캐시). G HUB 가 꺼져 있으면 "" """
    import time
    if time.time() - _active["t"] < max_age:
        return _active["name"]
    _active["t"] = time.time()
    name, ws = "", None
    try:
        with _lock:
            ws = _WS()
            aid = (ws.call("GET", "/profile/active").get("payload") or {}).get("id")
            for p in (ws.call("GET", "/profiles").get("payload") or {}).get("profiles", []):
                if p.get("id") == aid:
                    name = p.get("name") or ""
                    break
    except Exception:
        name = ""
    finally:
        if ws:
            ws.close()
    _active["name"] = name
    return name


def active_name_cached():
    """화면 그릴 때용: 기다리지 않고 지난 값 돌려줌, 오래됐으면 뒤에서 새로 읽음"""
    import time
    if time.time() - _active["t"] >= 10.0 and not _active.get("busy"):
        _active["busy"] = True

        def run():
            try:
                active_name()
            finally:
                _active["busy"] = False
        threading.Thread(target=run, daemon=True, name="ghub_active").start()
    return _active["name"]


def switch_async(job, log=None):
    """패킷 처리 스레드를 막지 않도록 백그라운드에서 전환. log(msg) 가 있으면 결과를 넘김."""
    def run():
        res = switch_to_job(job)
        _active["t"] = 0.0                           # 바뀌었으면 화면 표시도 바로 새로
        if log:
            try:
                log("ghub", job, res)
            except Exception:
                pass
    threading.Thread(target=run, daemon=True, name="ghub_switch").start()


if __name__ == "__main__":                           # 수동 테스트: python ghub_switch.py 수호성
    import sys
    print(switch_to_job(sys.argv[1] if len(sys.argv) > 1 else ""))
