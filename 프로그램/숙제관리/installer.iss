; DAEVA LOG 설치파일 (Inno Setup)
; 만들기: exe 를 먼저 만든 뒤  ISCC.exe /DAppVer=1.0.0 [/DEdition="..."] /DExe="...\DAEVA LOG.exe" /O"출력폴더" installer.iss
; - 설치 위치: 사용자 폴더 (AppData\Local\Programs\DAEVA LOG) — 기록 파일이 exe 옆에 생기므로 Program Files 는 안 씀
; - 지울 때 기록 파일(숙제·키나 등)은 남김 → 새 버전을 설치해도 이어짐
; - Npcap 은 넣을 수 없음(무료판 재배포 금지) → 없으면 안내하고 다운로드 페이지 열기

#ifndef AppVer
  #define AppVer "1.0.0"
#endif
#ifndef Edition
  #define Edition ""
#endif
#ifndef Exe
  #error Exe 경로를 /DExe= 로 넘겨 주세요
#endif

[Setup]
AppId={{6B1E4C2A-5D3F-4E8B-9A71-DAEA10C00001}
AppName=DAEVA LOG
AppVersion={#AppVer}
AppVerName=DAEVA LOG {#AppVer}
AppPublisher=DAEVA LOG
DefaultDirName={localappdata}\Programs\DAEVA LOG
DefaultGroupName=DAEVA LOG
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputBaseFilename=DAEVA LOG {#Edition}설치 v{#AppVer}
SetupIconFile=aion_tasks.ico
UninstallDisplayIcon={app}\DAEVA LOG.exe
UninstallDisplayName=DAEVA LOG
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 바로가기 만들기"; GroupDescription: "바로가기:"

[Files]
Source: "{#Exe}"; DestDir: "{app}"; DestName: "DAEVA LOG.exe"; Flags: ignoreversion

[Icons]
Name: "{group}\DAEVA LOG"; Filename: "{app}\DAEVA LOG.exe"
Name: "{group}\DAEVA LOG 제거"; Filename: "{uninstallexe}"
Name: "{userdesktop}\DAEVA LOG"; Filename: "{app}\DAEVA LOG.exe"; Tasks: desktopicon

[Run]
; 관리자 권한이 필요한 프로그램이라 shellexec 로 실행 (관리자 확인 창이 뜸)
Filename: "{app}\DAEVA LOG.exe"; Description: "DAEVA LOG 실행"; Flags: postinstall nowait skipifsilent shellexec

[Code]
function NpcapInstalled: Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\Npcap\wpcap.dll')) or
            RegKeyExists(HKLM, 'SOFTWARE\Npcap') or RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\Npcap');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if (CurStep = ssPostInstall) and not NpcapInstalled then
    if SuppressibleMsgBox('DAEVA LOG 가 게임 기록을 읽으려면 Npcap 이 필요해요.' + #13#10 +
              '아직 설치돼 있지 않아요.' + #13#10#13#10 +
              'Npcap 다운로드 페이지를 열까요?' + #13#10 +
              '(설치할 때 "WinPcap API-compatible Mode" 를 체크해 주세요)',
              mbConfirmation, MB_YESNO, IDNO) = IDYES then
      ShellExec('open', 'https://npcap.com/#download', '', '', SW_SHOWNORMAL, ewNoWait, Code);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
begin
  { '윈도우 시작 시 자동 실행' 등록이 있으면 같이 지움 (관리자 권한으로 만든 등록이라 확인 창이 뜰 수 있음) }
  if CurUninstallStep = usUninstall then
    if Exec(ExpandConstant('{sys}\schtasks.exe'), '/Query /TN "DAEVA LOG autostart"', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
      ShellExec('runas', ExpandConstant('{sys}\schtasks.exe'), '/Delete /TN "DAEVA LOG autostart" /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;
