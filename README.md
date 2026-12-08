# DAEVA LOG (데바로그) — 소스 공개

아이온2 숙제·재화·키나 사용처를 자동으로 정리해 주는 프로그램 **데바로그**의 소스입니다.
"해킹툴 아닌가?" 하는 걱정을 덜 수 있도록, 프로그램이 실제로 무엇을 하는지 누구나 직접 볼 수 있게 공개합니다.

> ⚠️ **오픈 소스가 아닙니다.** 열람과 개인 확인용 빌드만 허용하고, 수정·재배포·판매는 허용하지 않습니다. 자세한 내용은 [LICENSE](LICENSE)를 보세요.

## 다운로드

[**Releases**](https://github.com/daevalog-g/daevalog/releases/latest) 에서 `DAEVA-LOG-Setup-버전.exe` 를 받아 실행하세요.

- 게임 패킷을 읽으려면 [Npcap](https://npcap.com/#download) 이 필요해요 (설치할 때 "WinPcap API-compatible Mode" 체크). 없으면 설치 끝에 안내가 떠요.
- 새 버전을 설치해도 기록(숙제·키나 등)은 그대로 이어져요.
- 윈도우 보안(SmartScreen)이 막으면 "추가 정보" → "실행".

## 이 프로그램이 하지 않는 것

- **게임 메모리를 읽거나 고치지 않습니다.** (`ReadProcessMemory`·`WriteProcessMemory` 같은 기능을 쓰지 않음)
- **게임에 패킷을 보내지 않습니다.** 패킷 캡처 라이브러리(scapy + Npcap)로 오가는 패킷을 *복사해서 읽기만* 합니다. 딜미터기와 같은 방식입니다.
- **게임에 클릭·키보드·마우스 입력을 보내지 않습니다.** (`SendInput`·`keybd_event`·`PostMessage` 같은 기능을 쓰지 않음)
- 게임 파일을 고치거나 게임 안에 무언가를 주입하지 않습니다.

직접 확인하려면 저장소에서 위 이름들을 검색해 보세요. `OpenProcess` 는 맨 앞 창이 게임인지 프로세스 이름만 확인하는 데(조회 전용 권한 `0x1000`) 쓰고, `RegisterHotKey` 는 프로그램 자체 단축키(Ctrl+Q / Ctrl+W)에 씁니다.

## 무엇을 읽나

패킷 캡처로 게임 통신 중 아래 내용만 골라 읽습니다. (패킷 번호와 형식은 `프로그램/숙제관리/aion_tasks.py` 맨 위 설명에 있음)

- 접속한 캐릭터: 이름, 서버, 직업, 전투력
- 인벤토리·창고의 아이템 수량 변화 (키나, 각인 키나, 강화석, 어비스 포인트 등 재화 포함)
- 숙제 목록과 남은 횟수 (오드, 루드라, 무스펠, 침식의 정화소, 비탄의 설원, 각성전, 악몽 등)
- 던전 입장·클리어 시각

인터넷으로 내 기록을 어디로 보내는 기능은 없습니다.

## 무엇을 저장하나 (전부 내 PC에만)

| 파일 | 내용 |
|---|---|
| `tasks_data` | 캐릭터 목록, 숙제 진행, 재화, 화면 설정 |
| `kina_ledger` (+ `_seal`) | 키나·각인 키나가 바뀔 때마다 한 줄씩 (시각, 증감, 같이 온 패킷 번호) |
| `kina_rules`, `kina_asked` | 키나 사용처 분류 규칙 |
| `ode_log`, `dungeon_runs` | 오드 사용, 던전 클리어 시간 |
| `tasks_unknown`, `dungeon_raw` | 아직 해석 못 한 패킷 원본 (문제 해결용 진단 기록) |
| `errors.log` 등 | 오류 기록 |
| `백업\` | 하루 한 번 위 기록을 zip 으로 (최근 7개) |

설치한 DAEVA LOG 는 기록을 `.dat` 로 저장합니다. 메모장으로 열었을 때 바로 안 보이게 **숨긴 것일 뿐 암호화가 아닙니다.**

### 기록 검증

키나 기록은 줄마다 서명을 붙여서, 파일을 손으로 고치면 결산 화면의 수익·지출 칸에 빨간 테두리와 "⚠ 기록이 바뀜" 이 뜹니다. 이상이 없으면 아무 표시도 없습니다.
서명 키와 `.dat` 숨김 키는 **이 저장소에 없습니다** (`프로그램/daevalog_keys.py`, 공식 빌드에만 포함). 그래서 이 소스로 직접 빌드한 프로그램은 **"개발용 빌드 (검증 안 됨)"** 으로 표시되고, 기록도 `.dat` 가 아닌 일반 `.json` 으로 따로 저장합니다(공식 버전 기록과 섞이지 않음).

## 폴더 구조

```
프로그램/
  숙제관리/aion_tasks.py   본체 (패킷 읽기, 화면 서버 127.0.0.1:47812 — 내 PC 안에서만 열림)
  숙제관리/web/            화면 (HTML/JS/CSS)
  game_capture.py          패킷 캡처 공통 (읽기 전용 sniff)
  cp_watch.py              패킷 조각 맞추기 · LZ4 풀기
  kina_track.py            키나 사용처 기록 · 서명 검사
  dungeon_track.py         던전 클리어 시간
  ghub_switch.py           (선택) 로지텍 G HUB 프로필을 직업별로 바꿈 — G HUB 설정만 바꾸고 게임에는 아무것도 안 보냄
  make_shortcuts.py        바탕화면 바로가기 만들기
  paths.py                 폴더 경로 · 안전 저장 · 백업
데이터/                     아이템·던전 이름표, 키나 분류 규칙, 시즌 값
```

## 직접 빌드해 보기 (확인용)

준비: Windows, Python 3.11+, [Npcap](https://npcap.com/#download) (설치할 때 "WinPcap API-compatible Mode" 체크)

```
py -m pip install --upgrade pyinstaller scapy pywebview pystray pillow
```

실행만 해 보기 (관리자 권한 필요 — 패킷 캡처 때문):

```
cd 프로그램\숙제관리
py aion_tasks.py
```

exe 로 만들기 (`프로그램\숙제관리` 에서, `R` = 이 저장소 폴더):

```
py -m PyInstaller --noconfirm --clean --onefile --windowed --uac-admin --name aion_tasks --icon "R\프로그램\숙제관리\aion_tasks.ico" --paths "R\프로그램" --add-data "R\프로그램\숙제관리\web;web" --add-data "R\데이터\kina_rules.json;." --add-data "R\데이터\item_names.json;." --add-data "R\데이터\dungeon_names.json;." --add-data "R\데이터\숙제관리\game_data.json;." --hidden-import kina_track --hidden-import paths --hidden-import game_capture --hidden-import dungeon_track --hidden-import ghub_switch --hidden-import pystray._win32 --collect-all scapy --collect-all webview --collect-all clr_loader --collect-all pythonnet aion_tasks.py
```

- 공식 빌드는 여기에 비공개 키 파일(`daevalog_keys.py`)만 더해서 만듭니다. 키 파일 말고는 이 저장소와 같은 코드입니다.
- 직접 빌드한 exe 는 확인용으로만 쓰고 배포하지 마세요 ([LICENSE](LICENSE)).
- 직접 빌드한 exe 는 공식 exe 와 다른 폴더에서 실행하는 걸 권장합니다.
