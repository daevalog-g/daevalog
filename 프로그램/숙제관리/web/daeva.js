/* DAEVA LOG 메인 화면 — /api/state 를 1초마다 읽어서 그림. 명령은 /api/cmd, 창 조작은 pywebview api.
   외부 프로그램 파일 없이 우리 코드만 씀. 아이콘은 icons/*.svg (파일만 바꾸면 모양 바뀜) */
(() => {
  "use strict";
  const $board = document.getElementById("board");
  const api = () => window.pywebview?.api;
  const post = cmd => fetch("/api/cmd", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(cmd)}).catch(() => {});

  // ---------- 고정 값 ----------
  const JOB = {   // 직업 → [색, 아이콘]
    "치유성": ["#e7cf7d", "cleric"], "수호성": ["#7da0f9", "templar"], "궁성": ["#62b18f", "ranger"],
    "마도성": ["#b78cf2", "sorcerer"], "검성": ["#86ddf3", "gladiator"], "살성": ["#a4e79b", "assassin"],
    "호법성": ["#e4a55b", "chanter"], "정령성": ["#cf6bd0", "spiritmaster"], "권성": ["#d86868", "gwonseong"]
  };
  const HW_ICON = {rudra: "rudra", erosionPurification: "erosion", muspelChalice: "muspel", lament: "lament", erakus: "erakus",
    nightmare: "nightmare", corridor: "corridor", awakeningBattle: "awakening"};
  const HW_NAME = {rudra: "루드라", erosionPurification: "침식", muspelChalice: "무스펠", lament: "비탄", erakus: "초월 보스",
    awakeningBattle: "각성전", nightmare: "악몽", corridor: "회랑"};
  const MONEY = [   // 재산 모드 칩: [자원 키, 아이콘, 이름]
    ["kinah", "kina", "키나"], ["boundKinah", "bound-kina", "각인 키나"],
    ["enhancementStone", "stone", "강화석"], ["abyssPoints", "abyss", "어비스 포인트"]];
  const ODE_MAX = 840, ODE_TICK = 3 * 3600e3, HOUR = 3600e3;

  // ---------- 화면 상태 ----------
  let S = null, mode = null, content = null;   // mode: compact|detail, content: homework|assets
  let lastHeight = 0, lastRegion = "";

  // ---------- 작은 도구 ----------
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const fmt = v => v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toLocaleString("ko-KR");
  const man = (v, always) => {          // 15억2619만 / 448만 / 1만 미만은 그대로 (always=강화석은 항상 만)
    if (v == null || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    if (Math.abs(n) < 10000 && !always) return n.toLocaleString("ko-KR");
    const sign = n < 0 ? "-" : "";                 // 부호는 먼저 떼어 둠 (-1 ~ -9,999 가 "0만" 으로 보이던 것)
    const t = Math.floor(Math.abs(n) / 10000), eok = Math.floor(t / 10000), m = t % 10000;
    if (!t) return n.toLocaleString("ko-KR");      // 1만이 안 되면 그대로 (-3,000)
    return eok > 0 ? `${sign}${eok.toLocaleString("ko-KR")}억${m ? `${m}만` : ""}` : `${sign}${m}만`;
  };
  const left = ms => {
    const mins = Math.max(0, Math.floor(ms / 60000)), h = Math.floor(mins / 60);
    return h ? `${h}시간 ${mins % 60}분` : `${mins}분`;
  };
  const ico = name => `<i class="ico" style="background-image:url(icons/${name}.svg)"></i>`;
  const jobMark = job => {
    const [color, key] = JOB[job] || ["#9aa3b2", "cleric"];
    return `<i class="job" style="--jc:${color};--jm:url(icons/job-${key}.svg)" title="${esc(job || "")}"></i>`;
  };
  const U = () => S?.ui ?? {};                     // 설정 창 값 (aion_tasks.py UI_DEFAULT)
  const ACCENT = {blue: "#3b82f6", teal: "#14b8a6", purple: "#8b5cf6", orange: "#f97316"};
  const shownChars = a => (a.characters ?? []).filter(c => !c.hidden);   // 설정에서 숨긴 캐릭터 빼기
  const accounts = () => S?.settings?.accounts ?? [];
  const allChars = () => accounts().flatMap(shownChars);
  const money = (v, k) => U().numFormat === "full" ? fmt(v) : man(v, k === "enhancementStone");
  const alertCfg = () => S?.resetAlert ?? {};

  const isCur = c => {
    const cur = S?.currentCharacter;
    return Boolean(cur?.hasActiveCharacter && cur.serverId === c.serverId &&
      cur.characterName?.localeCompare(c.characterName, "ko", {sensitivity: "accent"}) === 0);
  };

  // ---------- 오드 (안 접속한 캐릭은 3시간마다 +15 회복 계산) ----------
  const odeSince = c => Date.parse(c.snapshot?.odeRecoveryStartedAtUtc || c.snapshot?.odeCurrentObservedAtUtc || "");
  const odeNow = c => {
    const raw = Number(c.snapshot?.odeCurrent);
    if (c.snapshot?.odeCurrent == null || !Number.isFinite(raw)) return null;
    const cur = Math.max(0, Math.min(ODE_MAX, raw));
    if (isCur(c) || cur >= ODE_MAX) return cur;
    const since = odeSince(c);
    if (!Number.isFinite(since)) return cur;
    return Math.min(ODE_MAX, cur + Math.max(0, Math.floor((Date.now() - since) / ODE_TICK)) * 15);
  };
  const odeCharged = c => {
    const a = c.snapshot?.odeCharged, b = c.snapshot?.odeInventory;
    return a == null && b == null ? null : Number(a || 0) + Number(b || 0);
  };
  const odeFullIn = c => {      // 꽉 찰 때까지 남은 ms
    const cur = odeNow(c);
    if (cur == null) return null;
    const miss = ODE_MAX - cur;
    if (miss <= 0) return 0;
    let ms = Math.ceil(miss / 15) * ODE_TICK;
    if (!isCur(c)) {
      const since = odeSince(c);
      if (Number.isFinite(since)) ms -= Math.max(0, Date.now() - since) % ODE_TICK;
    }
    return Math.max(0, ms);
  };
  const odeWarn = c => {
    if (!alertCfg().ode) return false;
    const r = odeFullIn(c);
    return r != null && r <= (Number(U().odeWarnHours) || 3) * HOUR;
  };
  const odeTitle = c => {
    const r = odeFullIn(c);
    const base = r == null ? "오드 MAX 남은시간 : 계산 전"
      : `오드 MAX 남은시간 : ${Math.floor(r / HOUR / 24)}일 ${Math.floor(r / HOUR) % 24}시간`;
    if (!odeWarn(c)) return base;
    return r === 0 ? `${base}\n자연 회복 오드가 꽉 찼어요 — 지금 회복분이 버려지는 중`
      : `${base}\n곧 꽉 차요 (약 ${left(Math.max(60000, r))} 뒤) — 오드를 쓰면 낭비 안 돼요`;
  };

  // ---------- 리셋 전 알림 ----------
  const hwLeft = item => {        // 수요일 05:00 초기화 숙제가 남았는지 (각성전은 추가 횟수 빼고)
    const a = alertCfg();
    if (!a.active || !item || item.unknown || !(a.kinds ?? []).includes(item.kind)) return false;
    const bonus = item.kind === "awakeningBattle" ? Number(item.bonus) || 0 : 0;
    return Number(item.current) - bonus > 0;
  };
  const corridorIn = () => {
    const next = Number(accounts().find(a => a.snapshot?.corridorNextBattleAt)?.snapshot?.corridorNextBattleAt);
    return Number.isFinite(next) && next > 0 ? next - Date.now() : null;
  };
  const pill = () => {
    const a = alertCfg(), parts = [], lines = [];
    let urgent = false;
    if (a.active) {
      let n = 0;
      allChars().forEach(c => {
        const l = (c.snapshot?.homework ?? []).filter(hwLeft).map(i => `${HW_NAME[i.kind] || i.kind} ${fmt(i.current)}`);
        if (l.length) { n += 1; lines.push(`${c.characterName}: ${l.join(", ")}`); }
      });
      parts.push(`<b>초기화까지 ${esc(left(Number(a.resetAt) - Date.now()))}</b>`);
      parts.push(n ? `남은 숙제 ${n}캐릭` : "숙제 다 했어요");
      urgent = n > 0;
    }
    const odeChars = allChars().filter(odeWarn);
    if (odeChars.length && parts.length) parts.push(`오드 넘침 ${odeChars.length}캐릭`);
    if (odeChars.length) lines.push(`오드 곧 꽉 참: ${odeChars.map(c => c.characterName).join(", ")}`);
    const until = corridorIn();
    if (a.corridor && until != null && until > 0 && until <= (Number(U().corridorPillMin) || 30) * 60000) {
      parts.push(`<b>회랑 점령전 ${esc(left(until))} 전</b>`);
      urgent = urgent || until <= 10 * 60000;
    }
    if (!parts.length) return "";
    if (a.preview) lines.unshift("(설정에서 '미리 보기'가 켜져 있어요)");
    return `<div class="pill ${urgent ? "urgent" : ""}" title="${esc(lines.join("\n"))}">⚠ ${parts.join(" · ")}</div>`;
  };

  // ---------- 그리기 ----------
  const totals = () => {
    if (content === "assets") {
      const wh = accounts().reduce((t, a) => t + Number(a.snapshot?.warehouse ?? 0), 0);
      const hid = !!U().kinaTotalHidden;   // 키나 아이콘 누르면 숫자 접기/펴기 (설정에 저장)
      return `<button type="button" class="total kt${hid ? " hid" : ""}" data-kina-total title="${hid ? "눌러서 총 키나 보기" : "총 키나 · 눌러서 접기"}">${ico("kina")}${hid ? "" : `<b>${fmt(charKina(allChars()) + wh)}</b>`}</button>`;
    }
    if (U().odeTotal === "hidden") return "";
    const withCharged = (U().odeTotal || "including-charged") === "including-charged";
    const vals = allChars().flatMap(c => [odeNow(c), withCharged ? odeCharged(c) : null]).filter(v => v != null);
    const unk = Number(S?.odeUnknown) || 0;     // 충전량을 모르는 새 오드 에너지 아이템 → 합계에서 빠짐
    const warn = unk ? `<span class="warn" title="처음 보는 오드 에너지 아이템 ${unk}개는 충전량을 몰라서 합계에서 빠져 있어요&#10;(확인되면 다음 업데이트 때 들어가요)">!</span>` : "";
    return `<div class="total">총 오드 <b>${vals.length ? fmt(vals.reduce((t, v) => t + v, 0)) : "—"}</b>${warn}</div>`;
  };
  // 새 버전: 설치 버전은 버튼으로 받기 → 재시작해서 설치. 맨 위 줄 가운데에 묻는 칸·진행 막대
  let updOpen = false, updHide = false;   // updOpen = "업데이트할까요?" 보이기, updHide = 다 받은/실패 안내를 "나중에"로 접음
  const updBar = () => {
    if (!S?.update || !S.updAuto) return "";
    const st = S.updState || "", pct = Math.max(0, Math.min(100, Number(S.updPct) || 0));
    const b = (k, t, main) => `<button type="button" class="ub ${main ? "main" : ""}" data-upd="${k}">${t}</button>`;
    if (st === "downloading") return `<div class="updbar"><i style="width:${pct}%"></i><span>새 버전 받는 중 <b>${pct}%</b></span></div>`;
    if (st === "installing") return `<div class="updbar"><span>설치 중… 잠시 뒤 다시 켜져요</span></div>`;
    if (st === "ready" && !updHide) return `<div class="updbar"><span>다 받았어요. 껐다 켜며 설치할까요?</span>${b("install", "지금 재시작", true)}${b("later", "나중에")}</div>`;
    if (st === "error" && !updHide) return `<div class="updbar bad"><span>새 버전을 받지 못했어요</span>${b("start", "다시", true)}${b("page", "페이지 열기")}${b("later", "닫기")}</div>`;
    if (updOpen && !st) return `<div class="updbar"><span>v${esc(S.update)} 으로 업데이트할까요?</span>${b("start", "업데이트", true)}${b("later", "나중에")}</div>`;
    return "";
  };
  // PC방 모드 (설치 안 하고 받은 실행파일): 구글 로그인해야 기록이 드라이브에 남음
  const cloudBar = () => {
    const c = S?.cloud;
    if (!c || c.keep || !c.configured || c.loggedIn) return "";   // '로그인 유지' 끈 PC (PC방) 만
    if (c.state === "login") return `<div class="updbar"><span>브라우저에서 '허용'을 눌러 주세요</span></div>`;
    return `<div class="updbar"><span>기록을 구글 드라이브에 남기려면</span><button type="button" class="ub main" data-cloud-login>구글 로그인</button></div>`;
  };
  const topBar = () => {
    const cur = S?.currentCharacter;
    const center = updBar() || cloudBar() || (!allChars().length ? `<div class="total">설정에서 계정·캐릭터를 등록하세요</div>`
      : pill() || (cur?.hasActiveCharacter ? totals() : `<div class="total">캐릭터 접속 정보 대기중</div>`));
    const on = k => mode === "detail" && content === k ? "on" : "";
    return `<section class="top card" data-drag>
      ${jobMark(cur?.hasActiveCharacter ? cur.jobName : "치유성")}
      <span class="brand">DAEVA LOG</span>${S?.update ? `<button type="button" class="upd" data-update title="새 버전 v${esc(S.update)} 이 나왔어요&#10;누르면 다운로드 페이지가 열려요">새 버전</button>` : ""}${S?.ghub ? `<span class="ghub" title="지금 G HUB 프로필 (직업별 자동 전환)">🖱 ${esc(S.ghub)}</span>` : ""}
      <div class="center" data-center>${center}</div>
      <div class="modes">
        <button type="button" class="${on("homework")}" data-main-content="homework">숙제</button>
        <button type="button" class="${on("assets")}" data-main-content="assets">재산</button>
        <button type="button" data-open="report">결산</button>
        <button type="button" data-open="weekly">주간</button>
        <button type="button" data-open="settings">설정</button>
      </div>
      <i class="resize" data-resize title="끌어서 너비 조절"></i>
    </section>`;
  };
  // 캐릭터 가방 키나 합 (설정 '재산에 각인 키나 포함'이면 각인 키나도)
  const charKina = chars => chars.reduce((t, c) => t + Number(c.snapshot?.resources?.kinah ?? 0) +
    (U().propIncludeBound ? Number(c.snapshot?.resources?.boundKinah ?? 0) : 0), 0);
  const accHead = a => {
    const chars = shownChars(a);
    const servers = {};
    chars.forEach(c => { if (c.serverName) servers[c.serverName] = (servers[c.serverName] || 0) + 1; });
    const server = Object.entries(servers).sort((x, y) => y[1] - x[1]).map(x => x[0]).join(" · ") || "서버";   // 서버가 여럿이면 모두 (많은 순)
    const wh = a.snapshot?.warehouse;
    const prop = wh == null && !chars.length ? "—" : money(Number(wh ?? 0) + charKina(chars));
    const col = Boolean(a.snapshot?.collapsed);
    return `<section class="acc card ${col ? "collapsed" : ""}">
      <button type="button" class="tab" data-toggle="${esc(a.id)}" title="클릭: 캐릭터 줄 접기/펴기">
        ${col ? "▸" : "▾"}${accounts().length > 1 ? ` ${esc(a.displayName || a.id)}<i class="pen" data-rename="${esc(a.id)}" title="계정 이름 바꾸기"></i>` : ""}</button>
      <span class="srv">${esc(server)}</span><span class="cnt">· ${chars.length}캐릭</span><span class="sp"></span>
      <span class="box" title="재산: 창고 키나 + 캐릭터 가방 키나 (${U().propIncludeBound ? "각인 키나 포함" : "각인 키나 제외"})">${ico("kina")}재산 <b>${prop}</b></span>
      <span class="box" title="이 계정 창고의 오드 에너지">${ico("ode")}창고 <b>${fmt(a.snapshot?.odeWarehouse)}</b></span>
    </section>`;
  };
  const hwChips = c => {
    const items = c.snapshot?.homework ?? [];
    return hwKeys().map(k => {
      const it = items.find(i => String(i.kind).toLowerCase() === k.toLowerCase());
      const done = it && !it.unknown && Number(it.current) === 0;
      if (done && U().hideDone) return "";
      const val = !it ? "—" : it.unknown ? "?" : done ? '<small class="dn">완</small>' : it.text ? esc(it.text) : fmt(it.current);   // ? = 회랑: 어비스에 들어가야 확인
      const cls = ["chip", done ? "done" : "", hwLeft(it) ? "left" : "", it?.estimate ? "est" : ""].join(" ");
      return `<span class="${cls}" title="${esc(it?.displayName || HW_NAME[k] || k)}">${ico(HW_ICON[k] || "rudra")}<b>${val}</b></span>`;
    }).join("");
  };
  const hwKeys = () => (U().hwOrder ?? Object.keys(HW_ICON)).filter(k => HW_ICON[k] && !(U().hwHidden ?? []).includes(k));
  const allDone = c => {          // 보이는 숙제가 전부 끝났는지 (설정 '다 끝낸 캐릭터 흐리게')
    const items = c.snapshot?.homework ?? [];
    const got = hwKeys().map(k => items.find(i => String(i.kind).toLowerCase() === k.toLowerCase())).filter(Boolean);
    return got.length > 0 && got.every(i => !i.unknown && Number(i.current) === 0);
  };
  const moneyChips = c => (U().moneyOrder ?? MONEY.map(m => m[0])).filter(k => !(U().moneyHidden ?? []).includes(k)).map(k => {
    const [, icon, name] = MONEY.find(m => m[0] === k) || [];
    if (!icon) return "";
    const v = c.snapshot?.resources?.[k];
    return `<span class="chip" title="${name}">${ico(icon)}<b>${money(v, k)}</b></span>`;
  }).join("");
  const charRow = (c, otherAcc) => {
    const [color] = JOB[c.jobName] || ["#9aa3b2"];
    const name = [...(c.nick || c.characterName || "")];
    const shown = name.length > 10 ? name.slice(0, 9).join("") + "…" : name.join("");
    const cur = odeNow(c), ch = odeCharged(c);
    const cp = c.snapshot?.combatPower;
    const dim = U().dimDoneChars && content !== "assets" && !isCur(c) && allDone(c);
    return `<section class="row card ${isCur(c) ? "cur" : ""} ${otherAcc || dim ? "other" : ""}" style="--jc:${color}">
      ${jobMark(c.jobName)}
      <div class="who"><div class="nm" title="${esc(c.nick ? `${c.nick} (${c.characterName})` : c.characterName)}">${esc(shown)}</div>
        ${cp != null && U().showCp !== false ? `<div class="cp">${ico("cp")}${fmt(cp)}</div>` : ""}</div>
      <div class="chips ${content === "assets" ? "money" : ""}">${content === "assets" ? moneyChips(c) : hwChips(c)}</div>
      <div class="ode ${odeWarn(c) ? "warn" : ""}" title="${esc(odeTitle(c))}">
        <div class="v">${ico("ode")}${fmt(cur)} / ${fmt(ch)}</div>
        <div class="bar"><u style="width:${cur == null ? 0 : Math.min(100, cur / ODE_MAX * 100)}%"></u></div>
      </div>
    </section>`;
  };
  // 키나 기록 서명 검사: 이상 없으면 아무 표시 없음, 고친 흔적이 있으면 수익·지출 칸을 빨간 테두리 + 경고 표시
  const ledgerBad = v => !!v && !v.dev && !!(v.bad || (v.tail && v.tail !== "ok"));
  const badTag = v => `<b class="vbad-tag" title="키나 기록이 프로그램이 쓴 내용과 달라요 — 결산이 정확하지 않을 수 있어요">⚠ 기록이 바뀜${v.bad ? ` (${fmt(v.bad)}줄)` : " (끝부분)"}</b>`;
  const checkMark = v => !v ? "" : v.dev ? `<b style="color:#9aa0a6" title="서명 키 없이 직접 빌드한 프로그램이라 기록 검증을 할 수 없어요">개발용 빌드 (검증 안 됨)</b>` : "";
  const sumCard = key => {
    const a0 = accounts()[0]?.snapshot ?? {};
    const split = (key === "income" ? a0.incomeSplit : a0.expenseSplit) ?? {};
    const f = (S?.layout?.overallCardSettings?.fields ?? []).find(x => x.key === key) ?? {};
    const target = Number(U().sumTarget) || 1e8;
    const pct = Math.min(100, Math.max(0, Number(split.kinah || 0) / target * 100));
    const lc = a0.ledgerCheck;
    return `<section class="sum card${ledgerBad(lc) ? " vbad" : ""}">
      <i class="fill" style="width:${pct}%"></i>${key === "income" && ledgerBad(lc) ? badTag(lc) : ""}
      <span>${esc(f.customText || (key === "income" ? "수익" : "지출"))}</span>
      <div class="vals"><div>${ico("kina")}${fmt(split.kinah ?? 0)}</div><div>${ico("bound-kina")}${fmt(split.boundKinah ?? 0)}</div></div>
      <button class="sum-reset${sumArmed === key ? " armed" : ""}" type="button" data-sum-reset="${key}" title="이 칸 숫자만 0부터 다시 세요 (결산·주간·재산 기록은 그대로)">${sumArmed === key ? "한 번 더" : "↺"}</button>
    </section>`;
  };
  // 수익·지출 칸 ↺: 한 번 누르면 "한 번 더"(5초), 5초 안에 다시 누르면 그 칸만 0부터 (실수 방지)
  let sumArmed = null, sumArmTimer = 0;

  let renaming = null;                    // 계정 이름 고치는 중 (그동안은 다시 그리지 않음 — 입력칸이 사라지지 않게)
  const render = () => {
    if (!S || renaming) return;
    const ui = S.layout?.defaultHomeworkCharacterCardLayout ?? {};
    document.body.style.zoom = (Number(S.layout?.scalePercent) || 100) / 100;
    document.documentElement.style.setProperty("--f", `${Math.max(8, Math.min(14, Number(ui.aFontSize) || 9))}px`);
    document.documentElement.style.setProperty("--h", `${Math.max(32, Math.min(64, Number(ui.aHeight) || 48))}px`);
    document.documentElement.style.setProperty("--blue", ACCENT[U().accent] || ACCENT.blue);
    document.documentElement.style.setProperty("--name", `${Number(U().nameSize) || 15}px`);
    document.documentElement.style.setProperty("--cp", `${Number(U().cpSize) || 12}px`);       // 이름 아래 전투력
    document.documentElement.style.setProperty("--top", `${Number(U().topSize) || 12}px`);     // 맨 위 줄
    document.documentElement.style.setProperty("--acc", `${Number(U().accSize) || 14}px`);     // 계정 탭·재산·창고
    let html = topBar();
    if (S.loadError) html += `<div class="empty card" style="color:#ff8a80">${esc(S.loadError)}</div>`;   // 기록 파일을 못 읽었을 때
    if (mode === "detail") {
      const curAcc = accounts().find(a => (a.characters ?? []).some(isCur));
      accounts().forEach(a => {
        html += accHead(a);
        if (!a.snapshot?.collapsed) shownChars(a).forEach(c => { html += charRow(c, curAcc && curAcc !== a); });
      });
      if (!allChars().length) html += `<div class="empty card">아직 캐릭터가 없어요. 게임에 접속하면 자동으로 추가돼요.</div>`;
      const lc0 = accounts()[0]?.snapshot?.ledgerCheck;
      if (U().showSums !== false) html += `<div class="money2">${sumCard("income")}${sumCard("expense")}</div>`;
      const vm = checkMark(lc0) || (U().showSums === false && ledgerBad(lc0) ? badTag(lc0) : "");   // 수익·지출 칸을 숨겼으면 경고만 한 줄
      if (vm) html += `<section class="card vline">${vm}</section>`;     // 기록 검증 표시는 맨 아래 한 줄
    }
    $board.innerHTML = html;
    // 이름 칸 너비 = 가장 긴 이름/전투력 (칩 줄이 세로로 맞도록)
    document.documentElement.style.setProperty("--namew", "auto");
    const w = Math.max(0, ...[...$board.querySelectorAll(".who")].map(e => e.scrollWidth));
    if (w) document.documentElement.style.setProperty("--namew", `${Math.ceil(w) + 2}px`);
    report();
  };

  // ---------- 창 높이 맞춤 · 카드 모양대로 자르기 ----------
  const report = () => {
    const zoom = parseFloat(document.body.style.zoom) || 1;
    const h = Math.max(1, Math.ceil(($board.offsetTop + $board.scrollHeight) * zoom));
    if (h !== lastHeight) { lastHeight = h; api()?.fit(h); }
    const rects = [...$board.querySelectorAll(".card")].map(el => {
      const b = el.getBoundingClientRect(), l = Math.floor(b.left), t = Math.floor(b.top);
      const radius = el.classList.contains("acc") ? 0 : Math.round((parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0) * zoom);
      return {left: l, top: t, width: Math.ceil(b.right) - l, height: Math.ceil(b.bottom) - t, radius};
    }).filter(r => r.width > 0 && r.height > 0);
    if (rects.length) {             // 칸이 다 붙어 있으니 하나로 합쳐서 바깥 모서리 4개만 둥글게
      const l = Math.min(...rects.map(r => r.left)), t = Math.min(...rects.map(r => r.top));
      const r = Math.max(...rects.map(r => r.left + r.width)), b = Math.max(...rects.map(r => r.top + r.height));
      rects.splice(0, rects.length, {left: l, top: t, width: r - l, height: b - t, radius: Math.round(12 * zoom)});
    }
    const key = JSON.stringify(rects);
    if (key !== lastRegion) { lastRegion = key; api()?.region(rects, window.devicePixelRatio || 1); }
  };
  if ("ResizeObserver" in window) new ResizeObserver(report).observe($board);
  window.addEventListener("resize", report);
  window.addEventListener("pywebviewready", () => {
    document.documentElement.classList.add("floater");
    lastHeight = 0; lastRegion = "";
    report();
  });

  // ---------- 클릭 ----------
  document.addEventListener("click", e => {
    const t = e.target;
    const sr = t.closest("[data-sum-reset]");
    if (sr) {
      e.stopPropagation();
      const k = sr.dataset.sumReset;
      clearTimeout(sumArmTimer);
      if (sumArmed === k) {
        sumArmed = null;
        post({type: "resetIncomeExpense", key: k}).then(poll);
      } else {
        sumArmed = k;
        sumArmTimer = setTimeout(() => { sumArmed = null; render(); }, 5000);
      }
      render();
      return;
    }
    const rn = t.closest("[data-rename]");
    if (rn) {
      e.stopPropagation();
      // OS 입력창 대신 그 자리에서 고침 (Enter = 저장, Esc·바깥 클릭 = 그대로)
      const id = rn.dataset.rename;
      const a = accounts().find(x => x.id === id);
      const tab = rn.closest(".tab");
      if (!tab || renaming) return;
      renaming = id;
      const inp = document.createElement("input");
      inp.className = "acc-rename";
      inp.maxLength = 40;
      inp.value = a?.displayName || "";
      inp.title = "Enter = 저장, Esc = 취소";
      tab.replaceWith(inp);
      let done = false;
      const finish = save => {
        if (done) return;
        done = true;
        const name = inp.value.trim();
        renaming = null;
        if (save && name && name !== (a?.displayName || "")) post({type: "serverMemo", account: id, text: name.slice(0, 40)}).then(poll);
        render();
      };
      inp.addEventListener("keydown", ev => {
        ev.stopPropagation();
        if (ev.key === "Enter") finish(true);
        else if (ev.key === "Escape") finish(false);
      });
      inp.addEventListener("blur", () => finish(true));
      inp.focus();
      inp.select();
      return;
    }
    const tg = t.closest("[data-toggle]");
    if (tg) {
      const a = accounts().find(x => x.id === tg.dataset.toggle);
      if (a) { a.snapshot = {...a.snapshot, collapsed: !a.snapshot?.collapsed}; render(); }
      post({type: "toggleAccount", account: tg.dataset.toggle});
      return;
    }
    const mc = t.closest("[data-main-content]");
    if (mc) {
      const k = mc.dataset.mainContent;
      if (mode === "detail" && content === k) mode = "compact";
      else { mode = "detail"; content = k; }
      render();
      return;
    }
    if (t.closest("[data-update]")) {      // 새 버전: 설치 버전은 맨 위 줄에서 묻고, 소스 실행은 다운로드 페이지
      if (S?.updAuto) { updOpen = !updOpen || updHide; updHide = false; render(); }
      else post({type: "openUpdate"});
      return;
    }
    if (t.closest("[data-kina-total]")) {
      const v = !U().kinaTotalHidden;
      if (S?.ui) S.ui.kinaTotalHidden = v;
      render();
      post({type: "ui", kinaTotalHidden: v});
      return;
    }
    if (t.closest("[data-cloud-login]")) { post({type: "cloudLogin"}); return; }
    const ub = t.closest("[data-upd]");
    if (ub) {
      const k = ub.dataset.upd;
      if (k === "later") { updOpen = false; updHide = true; render(); return; }
      if (k === "page") { post({type: "openUpdate"}); return; }
      updHide = false;
      ub.disabled = true;
      post({type: k === "install" ? "updateInstall" : "updateStart"}).then(poll);
      return;
    }
    const op = t.closest("[data-open]");
    if (op) {
      const w = op.dataset.open, size = {report: "width=760,height=720", weekly: "width=820,height=560", settings: "width=480,height=640"}[w];
      if (api()) api()[`open_${w}`]();
      else window.open(`/${w}.html`, `aion-${w}`, size);
      return;
    }
  });
  document.addEventListener("wheel", e => e.preventDefault(), {passive: false});

  // ---------- 틀 없는 창 끌기 · 오른쪽 끝 잡고 너비 조절 ----------
  let drag = null, frame = 0, pressed = false;   // pressed = 버튼 누르는 중 (위치 대답 오기 전에 떼면 끌기 시작 안 함)
  document.addEventListener("mousedown", async e => {
    if (e.button !== 0 || !api()) return;
    const rz = e.target.closest("[data-resize]");
    const mv = e.target.closest("[data-drag]");
    if (!rz && (!mv || e.target.closest("button, input, select, a"))) return;
    e.preventDefault();
    pressed = true;
    const p = await api().pos();
    if (!pressed) return;
    drag = rz ? {mode: "resize", sx: e.screenX, w: p.w, h: p.h} : {mode: "move", ox: e.clientX, oy: e.clientY};
  }, true);
  document.addEventListener("mousemove", e => {
    if (!drag || frame) return;
    const sx = e.screenX, sy = e.screenY;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!drag) return;
      if (drag.mode === "move") api().move(sx - drag.ox, sy - drag.oy);
      else api().resize(drag.w + (sx - drag.sx), drag.h);
    });
  }, true);
  document.addEventListener("mouseup", () => {
    pressed = false;
    if (!drag) return;
    drag = null;
    api()?.save_geometry();
  }, true);

  // ---------- 데이터 읽기 ----------
  let lastText = "";
  async function poll() {
    try {
      const r = await fetch("/api/state", {cache: "no-store"});
      const text = await r.text();
      if (text === lastText) return;
      lastText = text;
      S = JSON.parse(text);
      if (mode == null) {
        const start = S.ui?.startMode || "homework";      // 설정: 켤 때 처음 모드
        mode = start === "compact" ? "compact" : "detail";
        content = start === "assets" ? "assets" : "homework";
      }
      render();                                        // 받은 글자가 바뀌었을 때만 여기까지 옴
    } catch (e) { /* 서버 재시작 중 — 다음에 다시 */ }
  }
  poll();
  setInterval(poll, 1000);
  setInterval(render, 60000);      // 남은 시간·오드 회복 같은 시간 값 갱신
})();
