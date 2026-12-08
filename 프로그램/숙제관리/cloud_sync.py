"""구글 드라이브 기록 연동 — 각자 자기 구글 계정의 '데바로그 전용 숨은 폴더'(appDataFolder)에 기록을 올림.

- 로그인: 브라우저에서 구글 '허용' → 이 PC 의 임시 주소(127.0.0.1)로 돌아옴 (PKCE). 비밀번호는 데바로그가 못 봄.
- 권한: drive.appdata (숨은 폴더만) + drive.file (데바로그가 만든 파일만). 사용자의 다른 파일은 못 봄.
- 올리기: 이 PC 기록 파일을 gzip 으로 줄여서 'PC아이디__파일이름.gz' 로. 바뀐 파일만, 몇 분마다 + 끌 때.
  PC 마다 이름이 달라서 두 PC 가 동시에 켜져 있어도 서로 덮어쓰지 않음 (합치기는 받는 쪽에서).
- 외부 라이브러리 없이 urllib 만 씀 (exe 크기·빌드 그대로).
"""
import base64
import gzip
import hashlib
import json
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
SCOPES = "https://www.googleapis.com/auth/drive.appdata https://www.googleapis.com/auth/drive.file"
LOGIN_WAIT = 300          # 브라우저에서 허용을 누를 때까지 기다리는 시간(초)
INTERVAL = 300            # 올리기 간격(초)


def _ver(v):
    import re
    return tuple(int(n) for n in re.findall(r"\d+", str(v or ""))[:3])


class Cloud:
    def __init__(self, client_files, token_file, device_file, files, read_json, write_json,
                 log_error=lambda w: None, version="", remember=True, pull_dir=None, on_pull=None, exe_path=None):
        """client_files: 구글 클라이언트 json 후보 경로들 (처음 있는 것)
        token_file: 로그인 정보 저장 파일 (remember=False 면 저장 안 함 = PC방 모드)
        device_file: 이 PC 아이디·이름 (올리지 않음 — 다른 PC 로 복사되면 안 되니까)
        files: 올릴 파일 경로 목록을 돌려주는 함수"""
        self.client_files, self.token_file, self.device_file = client_files, token_file, device_file
        self.files, self.read_json, self.write_json, self.log_error = files, read_json, write_json, log_error
        self.version, self.remember = version, remember
        self.pull_dir, self.on_pull = pull_dir, on_pull   # 다른 PC 기록 받는 폴더 / 받은 뒤 부를 함수
        self.exe_path, self._exe_done = exe_path, False
        self._pulled = False   # 설치한 PC: 실행파일을 드라이브에 올려 둠 (PC방용)
        self.lock = threading.Lock()
        self.tok = {}            # access_token, refresh_token, expires
        self.user = ""           # 로그인한 구글 이메일 (화면 표시용)
        self.state = ""          # "" / login / uploading
        self.err = ""
        self.last = 0.0          # 마지막으로 다 올린 시각
        self.sent = {}           # 파일 이름 → 올린 때의 (크기, 수정 시각)
        self.remote = {}         # 드라이브 파일 이름 → 아이디
        self._wake = threading.Event()
        self.device = self._device()
        if "keep" in self.device:                   # 사용자가 설정에서 고른 '이 PC에서 로그인 유지'
            self.remember = remember = bool(self.device["keep"])
        if remember:
            try:
                if token_file.exists():
                    self.tok = self.read_json(token_file) or {}
                    self.user = self.tok.get("user", "")
            except Exception:
                self.log_error("cloud token read")

    # ---------- 기본 정보 ----------
    def _device(self):
        try:
            d = self.read_json(self.device_file) if self.device_file.exists() else {}
        except Exception:
            d = {}
        if not d.get("id"):
            d = {"id": secrets.token_hex(4), "name": socket.gethostname()[:30]}
            try:
                self.write_json(self.device_file, d)
            except Exception:
                self.log_error("cloud device write")
        return d

    def set_keep(self, on):
        """'이 PC에서 로그인 유지' 켜기/끄기. 끄면 저장한 로그인 정보를 바로 지움 (지금 로그인은 끌 때까지 유지)"""
        self.remember = bool(on)
        self.device["keep"] = self.remember
        try:
            self.write_json(self.device_file, self.device)
        except Exception:
            self.log_error("cloud device write")
        if self.remember:
            if self.tok.get("refresh_token"):
                self._save_tok()
        else:
            try:
                if self.token_file.exists():
                    self.token_file.unlink()
            except OSError:
                self.log_error("cloud token delete")

    def synced(self):
        """이 PC 기록이 전부(마지막 내용까지) 올라갔나"""
        if self.err or not self.last:
            return False
        for p in self.files():
            try:
                if p.exists():
                    st = p.stat()
                    if self.sent.get(p.name) != [st.st_size, st.st_mtime_ns]:
                        return False
            except OSError:
                return False
        return True

    def client(self):
        if getattr(self, "_client", None):
            return self._client
        for f in self.client_files:
            try:
                if f.exists():
                    c = json.loads(f.read_text(encoding="utf-8-sig"))
                    c = c.get("installed") or c.get("web") or c
                    if c.get("client_id"):
                        self._client = c
                        return c
            except Exception:
                self.log_error("cloud client read")
        return None

    def status(self):
        return {"configured": bool(self.client()), "loggedIn": bool(self.tok.get("refresh_token")),
                "user": self.user, "state": self.state, "err": self.err, "last": self.last,
                "device": self.device.get("name", ""), "remember": self.remember, "others": self.others()}

    # ---------- 로그인 ----------
    def login(self):
        """브라우저를 열고 기다림 (따로 스레드에서). 화면은 status() 로 결과를 봄"""
        c = self.client()
        if not c:
            self.err = "구글 연결 정보 파일이 없어요"
            return False
        if self.state == "login":
            return True
        self.state, self.err = "login", ""
        threading.Thread(target=self._login, args=(c,), daemon=True).start()
        return True

    def _login(self, c):
        got = {}

        class H(BaseHTTPRequestHandler):
            def do_GET(h):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
                if "code" in q or "error" in q:
                    got.update({k: v[0] for k, v in q.items()})
                ok = "code" in q
                msg = "로그인 됐어요. 이 창은 닫아도 돼요." if ok else "로그인하지 않았어요. 데바로그에서 다시 눌러 주세요."
                if ok and not self.remember:
                    msg += "<br><br><b>PC방이라면 다 하고 나갈 때 이 브라우저에서 구글 로그아웃을 꼭 해 주세요.</b>"
                body = (f"<meta charset='utf-8'><body style='font:18px sans-serif;background:#15181d;color:#e8ebf0;"
                        f"display:grid;place-items:center;height:90vh'><div>DAEVA LOG · {msg}</div></body>").encode()
                h.send_response(200)
                h.send_header("Content-Type", "text/html; charset=utf-8")
                h.end_headers()
                h.wfile.write(body)

            def log_message(h, *a):
                pass

        try:
            srv = HTTPServer(("127.0.0.1", 0), H)
            srv.timeout = 1
            redirect = f"http://127.0.0.1:{srv.server_port}"
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            st = secrets.token_urlsafe(16)
            url = AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
                "code_challenge": challenge, "code_challenge_method": "S256", "state": st,
                "access_type": "offline", "prompt": "consent"})
            webbrowser.open(url)
            end = time.time() + LOGIN_WAIT
            while not got and time.time() < end:
                srv.handle_request()
            srv.server_close()
            if not got.get("code") or got.get("state") != st:
                self.err = "로그인을 취소했거나 시간이 지났어요" if not got.get("error") else "구글이 거절했어요: " + got["error"]
                return
            t = self._post(TOKEN_URL, {"code": got["code"], "client_id": c["client_id"],
                                       "client_secret": c.get("client_secret", ""), "redirect_uri": redirect,
                                       "grant_type": "authorization_code", "code_verifier": verifier})
            if not t.get("refresh_token"):
                self.err = "로그인 정보를 받지 못했어요"
                return
            with self.lock:
                self.tok = {"access_token": t["access_token"], "refresh_token": t["refresh_token"],
                            "expires": time.time() + int(t.get("expires_in", 3600)) - 60}
            try:
                about = self._get(API + "/about?fields=user(emailAddress)")
                self.user = (about.get("user") or {}).get("emailAddress", "")
            except Exception:
                self.user = ""
            self.tok["user"] = self.user
            self._save_tok()
            if self.user and self.device.get("user") != self.user:   # 다른 구글 계정 → 예전 계정에서 받아 둔 다른 PC 기록은 버림
                if self.device.get("user") and self.pull_dir:
                    import shutil
                    shutil.rmtree(self.pull_dir, ignore_errors=True)
                self.device["user"] = self.user
                try:
                    self.write_json(self.device_file, self.device)
                except Exception:
                    self.log_error("cloud device write")
            self.sent, self.remote, self._pulled = {}, {}, False
            self._wake.set()                     # 바로 한 번 올리기
        except Exception as e:
            self.err = f"로그인 오류: {e}"[:120]
            self.log_error("cloud login")
        finally:
            self.state = ""

    def logout(self, revoke=True):
        """저장한 로그인 정보를 지움. revoke=True 면 구글 쪽 허용도 끊음 —
        구글은 같은 계정·같은 앱의 허용을 통째로 끊어서 다른 PC(집)도 로그인이 풀림. 그래서 PC방이 끌 때는 revoke=False
        (PC방은 로그인 정보를 파일에 안 남기니 프로그램이 꺼지면 사라짐)"""
        t = self.tok.get("refresh_token") or self.tok.get("access_token")
        if t and revoke:
            try:
                self._post(REVOKE_URL, {"token": t})
            except Exception:
                pass
        with self.lock:
            self.tok, self.user, self.sent, self.remote = {}, "", {}, {}
        try:
            if self.token_file.exists():
                self.token_file.unlink()
        except Exception:
            self.log_error("cloud token delete")

    def _save_tok(self):
        if not self.remember:
            return
        try:
            self.write_json(self.token_file, self.tok)
        except Exception:
            self.log_error("cloud token write")

    # ---------- HTTP ----------
    def _req(self, method, url, data=None, headers=None, raw=False, auth=True, retry=True):
        h = dict(headers or {})
        if auth:
            h["Authorization"] = "Bearer " + self._access()
        r = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                b = resp.read()
        except urllib.error.HTTPError as e:
            if auth and retry and e.code == 401:      # 받아 둔 열쇠가 취소됨 → 새로 받아 한 번 더 (안 되면 _access 가 '다시 로그인')
                with self.lock:
                    self.tok.pop("access_token", None)
                return self._req(method, url, data, headers, raw, auth, retry=False)
            raise
        return b if raw else (json.loads(b) if b else {})

    def _post(self, url, form):
        return self._req("POST", url, urllib.parse.urlencode(form).encode(),
                         {"Content-Type": "application/x-www-form-urlencoded"}, auth=False)

    def _get(self, url):
        return self._req("GET", url)

    def _access(self):
        with self.lock:
            if self.tok.get("access_token") and time.time() < self.tok.get("expires", 0):
                return self.tok["access_token"]
            c = self.client()
            if not c or not self.tok.get("refresh_token"):
                raise RuntimeError("로그인 안 됨")
            try:
                t = self._post(TOKEN_URL, {"client_id": c["client_id"], "client_secret": c.get("client_secret", ""),
                                           "refresh_token": self.tok["refresh_token"], "grant_type": "refresh_token"})
            except urllib.error.HTTPError as e:
                if e.code in (400, 401):          # 허용이 끊김 (구글 계정에서 해제·테스트 7일 만료 등) → 다시 로그인
                    self.tok, self.user, self.sent, self.remote = {}, "", {}, {}
                    self.err = "구글 로그인이 풀렸어요. 다시 로그인해 주세요"
                    if self.remember:
                        try:
                            self.token_file.unlink()
                        except OSError:
                            pass
                raise
            self.tok["access_token"] = t["access_token"]
            self.tok["expires"] = time.time() + int(t.get("expires_in", 3600)) - 60
        self._save_tok()
        return self.tok["access_token"]

    # ---------- 드라이브 ----------
    def list_remote(self):
        """숨은 폴더의 파일 전부: 이름 → {id, size, modifiedTime}"""
        out, page = {}, ""
        while True:
            q = {"spaces": "appDataFolder", "pageSize": 1000,
                 "fields": "nextPageToken,files(id,name,size,modifiedTime)"}
            if page:
                q["pageToken"] = page
            r = self._get(API + "/files?" + urllib.parse.urlencode(q))
            for f in r.get("files", []):
                out[f["name"]] = f
            page = r.get("nextPageToken")
            if not page:
                return out

    def put(self, name, data, fid=None):
        """숨은 폴더에 파일 하나 올림 (있으면 내용만 바꿈). 돌려줌: 파일 아이디"""
        if fid:
            self._req("PATCH", f"{UPLOAD}/files/{fid}?uploadType=media", data,
                      {"Content-Type": "application/octet-stream"})
            return fid
        bd = "dl" + secrets.token_hex(8)
        meta = json.dumps({"name": name, "parents": ["appDataFolder"]}).encode()
        body = (f"--{bd}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta +
                f"\r\n--{bd}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + data +
                f"\r\n--{bd}--\r\n".encode())
        r = self._req("POST", f"{UPLOAD}/files?uploadType=multipart&fields=id", body,
                      {"Content-Type": f"multipart/related; boundary={bd}"})
        return r["id"]

    def get(self, fid):
        return self._req("GET", f"{API}/files/{fid}?alt=media", raw=True)

    # ---------- 올리기 ----------
    def upload_once(self):
        if not self.tok.get("refresh_token") or not self.client():
            return
        self.state = "uploading"
        try:
            if not self.remote:
                self.remote = {n: f["id"] for n, f in self.list_remote().items()}
            dev = self.device["id"]
            todo = []
            for p in self.files():
                try:
                    if not p.exists():
                        continue
                    stt = p.stat()
                    sig = [stt.st_size, stt.st_mtime_ns]
                    if self.sent.get(p.name) == sig:
                        continue
                    todo.append((p.name, sig, gzip.compress(p.read_bytes(), 6)))
                except OSError:
                    continue                      # 쓰는 중이면 다음 차례에

            def one(item):
                fname, sig, data = item
                name = f"{dev}__{fname}.gz"
                self.remote[name] = self.put(name, data, self.remote.get(name))
                self.sent[fname] = sig

            if todo:                              # 파일마다 2초쯤 걸려서 한꺼번에 (끌 때 빨리 끝나게)
                self._access()                    # 열쇠는 먼저 한 번만 받아 둠
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(len(todo)) as ex:
                    list(ex.map(one, todo))
            changed = bool(todo)
            if changed or not self.last:
                info = json.dumps({"id": dev, "name": self.device.get("name", ""), "version": self.version,
                                   "time": time.time(), "pcbang": not self.remember}, ensure_ascii=False).encode()
                name = f"{dev}__info.json"
                self.remote[name] = self.put(name, info, self.remote.get(name))
            self.last, self.err = time.time(), ""
        except urllib.error.HTTPError as e:
            if e.code == 404:                     # 드라이브에서 지워진 파일 → 다음엔 새로 만들기
                self.remote, self.sent = {}, {}
            self.err = self.err or f"올리지 못했어요 ({e.code})"
        except urllib.error.URLError:
            self.err = "인터넷 연결이 안 돼요"
        except Exception as e:
            self.err = f"올리지 못했어요: {e}"[:120]
            self.log_error("cloud upload")
        finally:
            self.state = ""

    # ---------- 실행파일 (PC방에서 받아 쓰기) ----------
    EXE_FOLDER, EXE_NAME = "DAEVA LOG", "DAEVA LOG.exe"

    def upload_exe(self, path):
        """데바로그 실행파일(설치한 PC·PC방 둘 다)을 내 드라이브 'DAEVA LOG' 폴더(보이는 곳)에 올림. 버전이 같으면 안 올림.
        drive.file 권한이라 데바로그가 만든 폴더·파일만 보임 → 이름으로 찾아도 남의 파일과 안 섞임"""
        if not self.tok.get("refresh_token"):
            return
        q = lambda s: self._get(API + "/files?" + urllib.parse.urlencode(
            {"q": s + " and trashed=false", "spaces": "drive", "fields": "files(id,appProperties)"})).get("files", [])
        folders = q(f"name='{self.EXE_FOLDER}' and mimeType='application/vnd.google-apps.folder'")
        if folders:
            folder = folders[0]["id"]
        else:
            folder = self._req("POST", API + "/files?fields=id", json.dumps(
                {"name": self.EXE_FOLDER, "mimeType": "application/vnd.google-apps.folder"}).encode(),
                {"Content-Type": "application/json"})["id"]
        have = q(f"name='{self.EXE_NAME}' and '{folder}' in parents")
        if have and _ver((have[0].get("appProperties") or {}).get("ver")) >= _ver(self.version):
            return                                # 같은 버전이거나 드라이브 쪽이 더 새 것 (옛 exe 로 켠 PC방이 덮지 않게)
        meta = {"appProperties": {"ver": self.version},
                "description": f"DAEVA LOG v{self.version} · PC방에서 받아서 바로 실행 (설치 필요 없음)"}
        if have:
            url, method = f"{UPLOAD}/files/{have[0]['id']}?uploadType=resumable", "PATCH"
        else:
            url, method = f"{UPLOAD}/files?uploadType=resumable", "POST"
            meta.update(name=self.EXE_NAME, parents=[folder])
        r = urllib.request.Request(url, data=json.dumps(meta).encode(), method=method, headers={
            "Authorization": "Bearer " + self._access(), "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(r, timeout=60) as resp:
            loc = resp.headers["Location"]
        data = path.read_bytes()
        r = urllib.request.Request(loc, data=data, method="PUT", headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(r, timeout=600) as resp:
            resp.read()

    # ---------- 받기 (다른 PC 기록) ----------
    def pull(self):
        """다른 PC 가 올린 기록을 pull_dir/PC아이디/ 에 받아 둠 (바뀐 것만). 받은 게 있으면 True.
        PC방 모드도 받음 (PC방에서만 하는 사람도 지난 기록을 합쳐 봄)"""
        if not self.pull_dir or not self.tok.get("refresh_token"):
            return False
        me, got = self.device["id"], False
        seen_path = self.pull_dir / "seen.json"
        try:
            seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
        except Exception:
            seen = {}
        files = self.list_remote()
        self.remote = {n: f["id"] for n, f in files.items()}
        devs = {}
        for name, f in files.items():
            dev, _, rest = name.partition("__")
            if not rest or dev == me:
                continue
            if rest == "info.json":
                devs.update({dev: f})            # 공개본 만들기 표식과 겹치지 않게
                continue
            if not rest.endswith(".gz") or seen.get(name) == f.get("modifiedTime"):
                continue
            out = self.pull_dir / dev / rest[:-3]
            try:
                data = gzip.decompress(self.get(f["id"]))
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_name(out.name + ".tmp")
                tmp.write_bytes(data)
                tmp.replace(out)
                seen[name] = f.get("modifiedTime")
                got = True
            except OSError:
                self.log_error("cloud pull write")
        for dev, f in devs.items():                   # PC 이름·마지막 시각 (화면 표시용)
            if seen.get(dev + "__info.json") != f.get("modifiedTime"):
                try:
                    info = json.loads(self.get(f["id"]))
                    (self.pull_dir / dev).mkdir(parents=True, exist_ok=True)
                    (self.pull_dir / dev / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
                    seen[str(dev) + "__info.json"] = f.get("modifiedTime")
                except Exception:
                    self.log_error("cloud pull info")
        try:
            self.pull_dir.mkdir(parents=True, exist_ok=True)
            seen_path.write_text(json.dumps(seen), encoding="utf-8")
        except OSError:
            pass
        return got

    def others(self):
        """받아 둔 다른 PC 목록: [{id, name, time}]"""
        out = []
        if self.pull_dir and self.pull_dir.exists():
            for d in self.pull_dir.iterdir():
                if d.is_dir():
                    try:
                        i = json.loads((d / "info.json").read_text(encoding="utf-8"))
                    except Exception:
                        i = {}
                    out.append({"id": d.name, "name": i.get("name") or d.name, "time": i.get("time") or 0,
                                "pcbang": bool(i.get("pcbang"))})
        return sorted(out, key=lambda x: -x["time"])

    def start(self):
        def loop():
            time.sleep(20)                        # 켜자마자는 패킷 읽기부터
            while True:
                try:
                    self.upload_once()
                    if self.exe_path and not self._exe_done and self.tok.get("refresh_token"):
                        self._exe_done = True         # 실패해도 다시 켤 때까지는 안 함 (큰 파일이라)
                        try:
                            self.upload_exe(self.exe_path)
                        except Exception:
                            self.log_error("cloud exe upload")
                    got = self.pull()
                    if self.on_pull and (got or not self._pulled):   # 새로 받았거나, 켜고 처음 (받아 둔 것도 한 번 반영)
                        self._pulled = bool(self.tok.get("refresh_token"))
                        self.on_pull()
                except urllib.error.URLError:
                    pass
                except Exception:
                    self.log_error("cloud loop")
                self._wake.wait(INTERVAL)
                self._wake.clear()
        threading.Thread(target=loop, daemon=True, name="cloud").start()

    def upload_now(self):
        self._wake.set()

    def flush(self, timeout=30):
        """끌 때: 마지막으로 한 번 올림 (오래 걸리면 포기)"""
        if not self.tok.get("refresh_token"):
            return
        t = threading.Thread(target=self.upload_once, daemon=True)
        t.start()
        t.join(timeout)
