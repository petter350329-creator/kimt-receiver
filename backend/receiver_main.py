# ================================================================
#  receiver_main.py — KIMT 수신기 사이드카 (v2)
#
#  Tauri 수신기 앱이 이 백엔드를 사이드카로 띄운다.
#    실행:  receiver_main.py [HTTP포트]   (기본 8766)
#    소켓 수신 포트는 config("port", 9878) 사용 — 송신부 프로토콜 고정.
#
#  · 앱이 켜지면 수신모드 자동 ON (startup 에서 ReceiverServer.start)
#  · 로그/상태/파일수신을 영속 SSE 로 프론트에 방송 (Broadcaster)
#  · 수신부 전용 config: ~/kimt_receiver_config.json (Suite config 와 분리)
# ================================================================

import sys, os, json, queue, threading, subprocess
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from mod_receiver import ReceiverServer, PORT
from receiver_update import Updater

CFG_PATH = Path.home() / "kimt_receiver_config.json"
DEFAULT_SAVE = str(Path.home() / "kimt_received")


# ── Config (v1 _Cfg 1:1 이식, 키 save_dir/port 동일) ──────────
class _Cfg:
    _d = {}

    @classmethod
    def load(cls):
        try:
            cls._d = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cls._d = {}

    @classmethod
    def save(cls):
        try:
            CFG_PATH.write_text(
                json.dumps(cls._d, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    @classmethod
    def get(cls, key, default=""):
        return cls._d.get(key, default)

    @classmethod
    def set(cls, key, val):
        cls._d[key] = val
        cls.save()


_Cfg.load()


# ── 이벤트 브로드캐스터 (상주 서버용 영속 스트림) ─────────────
class Broadcaster:
    """여러 SSE 구독자에게 같은 이벤트를 방송. 최근 로그/상태 스냅샷 보관."""
    def __init__(self):
        self._subs = []                 # list[queue.Queue]
        self._lock = threading.Lock()
        self.state = "stopped"
        self.recv_count = 0
        self.recent = []                # 최근 로그 버퍼

    def subscribe(self):
        q = queue.Queue()
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, ev: dict):
        with self._lock:
            for q in list(self._subs):
                q.put(ev)


BC = Broadcaster()


# ── ReceiverServer 콜백 → 브로드캐스트 매핑 ───────────────────
def _log_cb(msg, tag="txt"):
    ev = {"type": "log", "msg": str(msg), "tag": tag}
    BC.recent.append(ev)
    if len(BC.recent) > 200:
        BC.recent = BC.recent[-200:]
    BC.publish(ev)


def _status_cb(state):
    BC.state = state
    BC.publish({"type": "status", "state": state})


def _file_cb(name, size, path):
    BC.recv_count += 1
    BC.publish({"type": "file", "name": name, "size": size,
                "path": path, "count": BC.recv_count})


def _make_server():
    save = _Cfg.get("save_dir", DEFAULT_SAVE)
    try:
        port = int(_Cfg.get("port", str(PORT)) or PORT)
    except ValueError:
        port = PORT
    Path(save).mkdir(parents=True, exist_ok=True)
    return ReceiverServer(port, save, _log_cb, _status_cb, _file_cb,
                          updater=Updater(port=port, log=_log_cb))


SERVER = _make_server()
UPDATER = SERVER._updater


# ── Tailscale 자동 기동 (v1 _launch_tailscale 이식) ───────────
def launch_tailscale(log):
    """Tailscale 미실행 시 자동 기동. Windows 설치 경로 기준."""
    try:
        import psutil
        running = any(
            "tailscale" in (p.name() or "").lower()
            for p in psutil.process_iter(["name"]))
        if running:
            return
    except Exception:
        pass

    candidates = [
        Path(os.environ.get("PROGRAMFILES", "C:/Program Files"))
        / "Tailscale" / "tailscale-ipn.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Tailscale" / "tailscale-ipn.exe",
    ]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    for path in candidates:
        if path.exists():
            try:
                subprocess.Popen([str(path)], creationflags=flags)
                log("Tailscale 자동 시작", "ok")
                return
            except Exception as e:
                log(f"Tailscale 실행 실패: {e}", "warn")
                return
    # 경로 못 찾으면 조용히 넘어감


# ── FastAPI ───────────────────────────────────────────────────
app = FastAPI(title="KIMT Receiver")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
def _startup():
    # 실행 즉시: Tailscale 자동 기동 → 수신모드 자동 ON
    launch_tailscale(_log_cb)
    SERVER.start()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/ping")
def ping():
    return {"ok": True, "service": "kimt-receiver"}


@app.get("/api/recv/status")
def recv_status():
    return {
        "ok": True,
        "state": BC.state,
        "save_dir": SERVER._save_dir,
        "port": SERVER._port,
        "recv_count": BC.recv_count,
        "recent": BC.recent[-50:],
        "version": UPDATER.version,
        "last_update": UPDATER.last_result(),
    }


@app.post("/api/recv/start")
def recv_start():
    SERVER.start()
    return {"ok": True, "state": BC.state}


@app.post("/api/recv/stop")
def recv_stop():
    SERVER.stop()
    # accept 루프(최대 1초 timeout 단위)가 완전히 끝날 때까지 대기 →
    # 정지 직후 시작해도 "포트 사용 중" 안 나게. (코어는 그대로, 셸에서 처리)
    t = SERVER._thread
    if t and t.is_alive():
        t.join(timeout=1.5)
    return {"ok": True, "state": BC.state}


class CfgIn(BaseModel):
    save_dir: Optional[str] = None
    port: Optional[int] = None


@app.get("/api/recv/config")
def get_config():
    try:
        port = int(_Cfg.get("port", str(PORT)) or PORT)
    except ValueError:
        port = PORT
    return {
        "ok": True,
        "save_dir": _Cfg.get("save_dir", DEFAULT_SAVE),
        "port": port,
    }


@app.post("/api/recv/config")
def set_config(c: CfgIn):
    changed_port = False
    if c.save_dir is not None:
        _Cfg.set("save_dir", c.save_dir)
        try:
            Path(c.save_dir).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        SERVER.set_save_dir(c.save_dir)
    if c.port is not None:
        _Cfg.set("port", str(c.port))
        SERVER._port = c.port      # 재시작(정지→시작) 후 적용
        changed_port = True
    msg = "설정 저장됨"
    if changed_port:
        msg += " — 포트 변경은 수신 정지→시작 후 적용돼요"
    return {"ok": True, "msg": msg,
            "save_dir": SERVER._save_dir, "port": SERVER._port}


@app.get("/api/recv/events")
def events():
    """영속 SSE — 구독 시 현재 스냅샷 1회 후 라이브 이벤트 스트림."""
    def gen():
        q = BC.subscribe()
        snap = {
            "type": "snapshot",
            "state": BC.state,
            "save_dir": SERVER._save_dir,
            "port": SERVER._port,
            "recv_count": BC.recv_count,
            "recent": BC.recent[-50:],
            "version": UPDATER.version,
        }
        yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
        try:
            while True:
                ev = q.get()
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        finally:
            BC.unsubscribe(q)
    return StreamingResponse(gen(), media_type="text/event-stream")


def main():
    import uvicorn
    try:
        port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    except ValueError:
        port = 8766
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
