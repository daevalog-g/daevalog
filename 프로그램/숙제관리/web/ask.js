// 창 안 대화상자 (OS 확인창·입력창 대신). 결산·주간·설정 창이 같이 씀. 모양은 daeva.css 의 .dlg
//   await ask({title, msg, ok, danger})                       → true / null(취소)
//   await ask({title, fields: [{label, hint, value, num}]})   → [입력값…] / null(취소)
//   msg 는 HTML 그대로 넣음 (<br>, <small> 쓰려고) → 사용자 입력은 넣기 전에 esc 할 것
window.ask = function ask({title, msg = "", fields = [], ok = "저장", danger = false, cancel = "취소"}) {
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  return new Promise(done => {
    const box = document.createElement("div");
    box.className = "dlg-bg";
    box.innerHTML = `<div class="dlg"><h4>${esc(title)}</h4>${msg ? `<p>${msg}</p>` : ""}${fields.map((f, i) => `<label>
      <span>${esc(f.label)}${f.hint ? ` <small>${esc(f.hint)}</small>` : ""}</span>
      <input data-f="${i}" value="${esc(f.value ?? "")}" ${f.num ? 'inputmode="numeric"' : ""} maxlength="${f.max || 30}"></label>`).join("")}
      <div class="btns">${cancel ? `<button type="button" data-no>${esc(cancel)}</button>` : ""}<button type="button" class="ok ${danger ? "danger" : ""}" data-yes>${esc(ok)}</button></div></div>`;
    document.body.appendChild(box);
    const inputs = [...box.querySelectorAll("input")];
    const end = v => { box.remove(); done(v); };
    const yes = () => end(fields.length ? inputs.map(i => i.value.trim()) : true);
    box.addEventListener("click", e => {
      e.stopPropagation();
      if (e.target === box || e.target.closest("[data-no]")) end(null);
      else if (e.target.closest("[data-yes]")) yes();
    });
    box.addEventListener("keydown", e => {
      e.stopPropagation();                     // 뒤 화면의 단축키 입력 등으로 새지 않게
      if (e.key === "Enter") yes(); else if (e.key === "Escape") end(null);
    });
    (inputs[0] || box.querySelector("[data-yes]")).focus();
    inputs[0]?.select();
  });
};
