// ============================================================
//  KIMT 수신기 프론트 — 사이드카(8766) 와 통신
// ============================================================
const API = "http://127.0.0.1:8766";

// Tauri 전역 바인딩 (withGlobalTauri=true)
const TAURI = window.__TAURI__ || {};
const invoke = TAURI.core ? TAURI.core.invoke : null;
const dialog = TAURI.dialog || null;
const opener = TAURI.opener || null;

const $ = (id) => document.getElementById(id);

// ── UI 헬퍼 ────────────────────────────────────────────────
function setState(state) {
  const on = state === "listening";
  $("dot").className = "dot " + (on ? "on" : "off");
  const badge = $("badge");
  badge.className = "badge " + (on ? "on" : "off");
  badge.textContent = on ? "수신 중" : "정지됨";
}

function setVersion(v, last) {
  if (!v) return;
  $("ver").textContent = "v" + v;
  // 마지막 자가 업데이트가 실패했으면 버전 옆에 남겨 둔다
  if (last && last.ok === false) {
    $("ver").textContent += "  · 업데이트 실패(" + (last.version || "?") + ")";
    $("ver").title = last.message || "";
  }
}

function addLog(msg, tag = "txt") {
  const log = $("log");
  const line = document.createElement("div");
  if (tag && tag !== "txt") line.className = tag;
  line.textContent = msg;
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
  // 과도한 누적 방지
  while (log.childNodes.length > 500) log.removeChild(log.firstChild);
}

// ── 상태/설정 동기화 ───────────────────────────────────────
async function refreshStatus() {
  try {
    const d = await (await fetch(API + "/api/recv/status")).json();
    setState(d.state);
    $("savePath").textContent = d.save_dir || "—";
    $("recvCount").textContent = d.recv_count ?? 0;
    $("port").textContent = d.port ?? 9878;
    setVersion(d.version, d.last_update);
  } catch (e) {
    setState("stopped");
  }
}

async function refreshAutostart() {
  if (!invoke) return;
  try {
    $("autostart").checked = await invoke("get_autostart");
  } catch (e) {
    addLog("시작프로그램 상태 확인 실패: " + e, "warn");
  }
}

// ── 버튼 동작 ──────────────────────────────────────────────
$("btnChange").addEventListener("click", async () => {
  if (!dialog) { addLog("폴더 선택 사용 불가", "warn"); return; }
  const dir = await dialog.open({ directory: true });
  if (!dir) return;
  await fetch(API + "/api/recv/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ save_dir: dir }),
  });
  refreshStatus();
});

$("btnOpen").addEventListener("click", async () => {
  const path = $("savePath").textContent;
  if (!path || path === "—") return;
  try {
    if (opener && opener.openPath) await opener.openPath(path);
  } catch (e) {
    addLog("폴더 열기 실패: " + e, "warn");
  }
});

$("btnStart").addEventListener("click", () =>
  fetch(API + "/api/recv/start", { method: "POST" }).then(refreshStatus));

$("btnStop").addEventListener("click", () =>
  fetch(API + "/api/recv/stop", { method: "POST" }).then(refreshStatus));

$("autostart").addEventListener("change", async (e) => {
  if (!invoke) return;
  try {
    e.target.checked = await invoke("set_autostart", { on: e.target.checked });
    addLog(e.target.checked ? "시작프로그램 등록됨" : "시작프로그램 해제됨", "ok");
  } catch (err) {
    addLog("시작프로그램 설정 실패: " + err, "err");
    refreshAutostart();
  }
});

// ── 영속 SSE 구독 ──────────────────────────────────────────
function connectSSE() {
  const es = new EventSource(API + "/api/recv/events");
  es.onmessage = (ev) => {
    let d;
    try { d = JSON.parse(ev.data); } catch (e) { return; }
    if (d.type === "snapshot") {
      setState(d.state);
      $("savePath").textContent = d.save_dir || "—";
      $("recvCount").textContent = d.recv_count ?? 0;
      $("port").textContent = d.port ?? 9878;
      if (d.version) setVersion(d.version);
      (d.recent || []).forEach((e) => addLog(e.msg, e.tag));
    } else if (d.type === "log") {
      addLog(d.msg, d.tag);
    } else if (d.type === "status") {
      setState(d.state);
    } else if (d.type === "file") {
      $("recvCount").textContent = d.count;
      addLog("📥 " + d.name, "ok");
    }
  };
  es.onerror = () => { /* EventSource 가 자동 재연결 */ };
}

window.addEventListener("DOMContentLoaded", () => {
  refreshStatus();
  refreshAutostart();
  connectSSE();
});
