# ================================================================
#  mod_receiver.py — 파일 수신 서버 코어 (KIMT Suite v2)
#
#  원본 kimt_transfer_receiver.py 의 ReceiverServer 를 1:1 이식.
#  UI / 트레이 / winreg 의존 없음 — 순수 소켓 수신 서버.
#  콜백(log_cb / status_cb / file_cb)은 상위(receiver_main.py)에서
#  SSE 큐로 매핑한다.
#
#  프로토콜 (v1 동일):
#    handshake  : recv "KIMT_HELLO  " (12B) → send "ACK     " (8B)
#    파일 헤더  : recv [4B 이름길이][이름][8B 파일크기]
#    파일 본문  : recv [파일크기 바이트]  → send "NEXT" (4B)
#    종료 신호  : recv 0x00000000 (4B)   → send "BYE" (3B)
#    비우기     : recv "KIMT_CLEAR  " (12B) → send "ACK     " →
#                 [4B 이름길이][이름] → "CLR_OK  "/"CLR_NONE"/"CLR_ERR "
#
#  2026-11-09 추가 (구버전 송신부와도 그대로 호환 — 새 명령만 늘었다)
#    목록(재귀) : "KIMT_MANIF  " → ACK → [4B][송신자]
#                 → "MAN_OK  "[4B 길이][JSON [[상대경로, 크기, 수정ms], ...]]
#                   / "MAN_NONE" / "MAN_ERR "
#    전송 v2    : "KIMT_SEND2  " → ACK → 파일 헤더에 [8B 수정시각 ms] 가 붙는다
#                 (받은 파일에 원본 수정시각을 입혀 다음 전송 때 건너뛸 수 있게)
#    버전       : "KIMT_VER    " → ACK → [4B 길이][JSON {version, can_update, ...}]
#    업데이트   : "KIMT_UPDATE " → ACK → [4B][메타 JSON] → "UPD_GO  "/거절코드
#                 → [8B 크기][설치파일] → "UPD_OK  "/"UPD_ERR "
#    ※ 새 명령 이름에는 KIMT_HELLO/KIMT_LIST/KIMT_CLEAR 글자가 들어가지 않게 했다
#      (구버전 수신기는 '포함 여부'로 판별하므로 오인하지 않고 그냥 끊는다)
# ================================================================

import os, socket, struct, threading, time, shutil, json
from pathlib import Path

PORT    = 9878
BUFSIZE = 65536


# ── 수신 서버 ─────────────────────────────────────────────────
class ReceiverServer:
    def __init__(self, port, save_dir, log_cb, status_cb, file_cb, updater=None):
        self._updater        = updater            # receiver_update.Updater (없으면 업데이트 거절)
        self._port           = port
        self._save_dir       = save_dir
        self._log            = log_cb
        self._status         = status_cb
        self._file_cb        = file_cb
        self._sock           = None
        self._running        = False
        self._thread         = None
        self._transfer_lock  = threading.Lock()   # 직렬 전송용
        self._waiting        = 0                  # 대기 중인 기기 수
        self._wait_count_lk  = threading.Lock()   # 카운터 보호

    def start(self):
        if self._running:
            return
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind(("", self._port))
            self._sock.listen(5)
            self._sock.settimeout(1.0)
        except Exception as e:
            self._log(f"❌ 포트 {self._port} 열기 실패: {e}", "err")
            return
        self._running = True
        self._thread  = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        self._status("listening")
        self._log(f"✅ 수신 대기 중  포트 {self._port}", "ok")

    def stop(self):
        self._running = False
        if self._sock:
            try: self._sock.close()
            except Exception: pass
            self._sock = None
        self._status("stopped")
        self._log("■ 수신 중지", "warn")

    def set_save_dir(self, path):
        self._save_dir = path

    # ── accept 루프 ──────────────────────────────────────────
    def _accept_loop(self):
        while self._running:
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except Exception:
                break
            ip = addr[0]
            self._log(f"\n━━ 연결  {ip} ━━", "hl")
            t = threading.Thread(
                target=self._handle_conn,
                args=(conn, ip),
                daemon=True)
            t.start()

    # ── 단일 연결 처리 ────────────────────────────────────────
    def _handle_conn(self, conn, ip):
        # 명령(12B)을 먼저 읽는다. 버전·목록 조회와 업데이트 수신은 파일을 쓰지
        # 않으므로 전송 잠금을 기다리지 않는다 (전송 중에도 바로 응답).
        try:
            conn.settimeout(30)
            hello = self._recv_exact(conn, 12)
        except Exception:
            hello = None
        if not hello:
            try: conn.close()
            except Exception: pass
            return

        if hello.startswith(b"KIMT_VER"):
            self._no_lock(conn, ip, self._handle_ver)
            return
        if hello.startswith(b"KIMT_MANIF"):
            self._no_lock(conn, ip, self._handle_manifest)
            return
        if hello.startswith(b"KIMT_UPDATE"):
            self._no_lock(conn, ip, self._handle_update)
            return

        # ── 직렬화 대기 ─────────────────────────────────────
        with self._wait_count_lk:
            self._waiting += 1
            pos = self._waiting
        if not self._transfer_lock.acquire(blocking=False):
            self._log(f"  ⏳ 대기 중  {ip}  ({pos}번째)", "warn")
            self._transfer_lock.acquire()   # 앞 전송 완료까지 블로킹
        with self._wait_count_lk:
            self._waiting -= 1

        try:
            # 비우기 명령 (송신부 신호로 해당 송신자 폴더 비움)
            if b"KIMT_CLEAR" in hello:
                conn.sendall(b"ACK     ")
                self._handle_clear(conn, ip)
                return
            # 조회 명령 (해당 송신자 폴더 내용 목록 반환)
            if b"KIMT_LIST" in hello:
                conn.sendall(b"ACK     ")
                self._handle_list(conn, ip)
                return
            with_mtime = hello.startswith(b"KIMT_SEND2")
            if not with_mtime and b"KIMT_HELLO" not in hello:
                self._log(f"  ⚠ 잘못된 핸드셰이크: {hello!r}", "warn")
                return
            self._log(f"\n━━ 전송 시작  {ip} ━━", "hl")
            conn.sendall(b"ACK     ")   # 8B
            self._log(f"  ✅ 핸드셰이크 완료", "ok")
            conn.settimeout(300)

            received = 0
            # ── 파일 루프 ────────────────────────────────────
            while True:
                # 이름 길이 수신
                hdr = self._recv_exact(conn, 4)
                if not hdr:
                    break
                name_len = struct.unpack(">I", hdr)[0]
                if name_len == 0:
                    # 종료 신호
                    conn.sendall(b"BYE")
                    self._log(
                        f"  ━━ 세션 완료  총 {received}개 ━━", "hl")
                    break

                # 파일명 수신
                name_b = self._recv_exact(conn, name_len)
                if not name_b:
                    break
                name = name_b.decode("utf-8", errors="replace")

                # 파일 크기 수신
                size_b = self._recv_exact(conn, 8)
                if not size_b:
                    break
                file_size = struct.unpack(">Q", size_b)[0]

                mtime_ms = None
                if with_mtime:
                    mt_b = self._recv_exact(conn, 8)
                    if not mt_b:
                        break
                    mtime_ms = struct.unpack(">q", mt_b)[0]

                # 파일 저장
                ok, saved_path = self._recv_file(conn, name, file_size)
                if ok:
                    if mtime_ms and mtime_ms > 0:
                        try:
                            ns = mtime_ms * 1_000_000
                            os.utime(saved_path, ns=(ns, ns))
                        except Exception:
                            pass
                    conn.sendall(b"NEXT")
                    received += 1
                    self._file_cb(name, file_size, saved_path)
                else:
                    break

        except Exception as e:
            self._log(f"  ❌ 오류: {e}", "err")
        finally:
            self._transfer_lock.release()
            try: conn.close()
            except Exception: pass

    def _no_lock(self, conn, ip, handler):
        try:
            conn.sendall(b"ACK     ")
            handler(conn, ip)
        except Exception as e:
            self._log(f"  ❌ 오류: {e}", "err")
        finally:
            try: conn.close()
            except Exception: pass

    # ── 송신자 폴더 안전 확인 (clear/list/manifest 공통) ─────
    def _sender_dir(self, sender):
        safe = os.path.basename(sender.replace("\\", "/").strip())
        safe = safe.replace("..", "").strip()
        if not safe:
            return None, None
        base   = Path(self._save_dir).resolve()
        target = (base / safe).resolve()
        if target == base or target.parent != base:
            return None, safe
        return target, safe

    def _handle_manifest(self, conn, ip):
        """송신자 폴더 전체(하위 포함) 파일 목록 — 송신부가 이미 있는 파일을 건너뛰는 데 쓴다."""
        hdr = self._recv_exact(conn, 4)
        if not hdr:
            return
        slen = struct.unpack(">I", hdr)[0]
        if slen == 0 or slen > 1024:
            conn.sendall(b"MAN_ERR "); return
        sname = self._recv_exact(conn, slen)
        if not sname:
            return
        target, safe = self._sender_dir(sname.decode("utf-8", errors="replace"))
        if target is None:
            conn.sendall(b"MAN_ERR "); return
        if not target.exists():
            conn.sendall(b"MAN_NONE"); return
        items = []
        for cur, _dirs, names in os.walk(str(target)):
            for n in names:
                fp = os.path.join(cur, n)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                rel = os.path.relpath(fp, str(target)).replace("\\", "/")
                items.append([rel, st.st_size, st.st_mtime_ns // 1_000_000])
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        conn.sendall(b"MAN_OK  ")
        conn.sendall(struct.pack(">I", len(payload)))
        conn.sendall(payload)
        self._log(f"  📋 '{safe}' 받은 파일 목록 {len(items):,}건 확인", "txt")

    def _handle_ver(self, conn, ip):
        info = self._updater.info() if self._updater else {"version": "", "can_update": False}
        payload = json.dumps(info, ensure_ascii=False).encode("utf-8")
        conn.sendall(struct.pack(">I", len(payload)))
        conn.sendall(payload)

    def _handle_update(self, conn, ip):
        hdr = self._recv_exact(conn, 4)
        if not hdr:
            return
        mlen = struct.unpack(">I", hdr)[0]
        if mlen == 0 or mlen > 65536:
            conn.sendall(b"UPD_ERR "); return
        mb = self._recv_exact(conn, mlen)
        if not mb:
            return
        try:
            meta = json.loads(mb.decode("utf-8"))
        except Exception:
            conn.sendall(b"UPD_ERR "); return
        if self._updater is None:
            conn.sendall(b"UPD_NO  "); return
        code, why = self._updater.check_meta(meta)
        conn.sendall(code)
        if code != b"UPD_GO  ":
            self._log(f"  ⚠ 업데이트 거절 ({ip}): {why}", "warn")
            return
        conn.settimeout(300)
        self._log(f"  ⬇ 수신기 업데이트 파일 받는 중  v{meta.get('version')}", "hl")
        path, why = self._updater.receive(conn, meta, self._recv_exact)
        if not path:
            conn.sendall(b"UPD_ERR ")
            self._log(f"  ❌ 업데이트 파일 거절: {why}", "err")
            return
        conn.sendall(b"UPD_OK  ")
        self._log("  ✅ 업데이트 파일 확인 완료 — 진행 중인 전송이 끝나면 설치합니다", "ok")
        self._updater.start_install(path, str(meta["version"]), self._transfer_lock)

    def _recv_file(self, conn, name, file_size):
        """파일 데이터 수신 → 저장. (성공여부, 저장경로)"""
        # 저장 경로 결정 (name에 하위경로 포함 가능)
        rel   = Path(name.replace("\\", "/"))
        dest  = Path(self._save_dir) / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._log(f"  ❌ 폴더 생성 실패: {dest.parent}  {e}", "err")
            return False, None

        self._log(f"  ▶ {name}  ({file_size/1024:.1f} KB)", "txt")
        t0 = time.time()
        try:
            received = 0
            with open(dest, "wb") as f:
                while received < file_size:
                    to_read = min(BUFSIZE, file_size - received)
                    chunk   = conn.recv(to_read)
                    if not chunk:
                        raise ConnectionError("연결이 끊어졌어요")
                    f.write(chunk)
                    received += len(chunk)

            elapsed = max(time.time() - t0, 0.001)
            speed   = received / elapsed / 1024 / 1024
            self._log(
                f"    ✅ 저장  {received/1024/1024:.1f} MB  "
                f"{speed:.1f} MB/s", "ok")
            return True, str(dest)

        except Exception as e:
            self._log(f"    ❌ 수신 실패: {e}", "err")
            try: dest.unlink(missing_ok=True)
            except Exception: pass
            return False, None

    def _handle_clear(self, conn, ip):
        """송신부 비우기 신호 처리 — 해당 송신자 폴더 안 내용만 안전하게 삭제."""
        try:
            hdr = self._recv_exact(conn, 4)
            if not hdr:
                return
            slen = struct.unpack(">I", hdr)[0]
            if slen == 0 or slen > 1024:
                conn.sendall(b"CLR_ERR "); return
            sname = self._recv_exact(conn, slen)
            if not sname:
                return
            sender = sname.decode("utf-8", errors="replace")

            # 경로 탈출 방지: 폴더명 한 토막만 허용
            safe = os.path.basename(sender.replace("\\", "/").strip())
            safe = safe.replace("..", "").strip()
            if not safe:
                conn.sendall(b"CLR_ERR ")
                self._log(f"  ⚠ 비우기 거부(이름): {sender!r}", "warn"); return

            base   = Path(self._save_dir).resolve()
            target = (base / safe).resolve()
            # target이 base의 직속 하위인지 확인 (그 외는 거부)
            if target == base or target.parent != base:
                conn.sendall(b"CLR_ERR ")
                self._log(f"  ⚠ 비우기 거부(경로): {safe}", "warn"); return

            if not target.exists():
                conn.sendall(b"CLR_NONE")
                self._log(f"  ⏹ 비울 폴더 없음: {safe}", "warn"); return

            cnt = 0
            for item in target.iterdir():
                try:
                    if item.is_dir(): shutil.rmtree(item)
                    else: item.unlink()
                    cnt += 1
                except Exception:
                    pass
            conn.sendall(b"CLR_OK  ")
            self._log(f"  🗑 '{safe}' 폴더 비움 — {cnt}개 항목 삭제", "ok")
        except Exception as e:
            try: conn.sendall(b"CLR_ERR ")
            except Exception: pass
            self._log(f"  ❌ 비우기 오류: {e}", "err")

    def _handle_list(self, conn, ip):
        """송신부 조회 신호 처리 — 해당 송신자 폴더 내용 목록을 JSON으로 반환."""
        try:
            hdr = self._recv_exact(conn, 4)
            if not hdr:
                return
            slen = struct.unpack(">I", hdr)[0]
            if slen == 0 or slen > 1024:
                conn.sendall(b"LST_ERR "); return
            sname = self._recv_exact(conn, slen)
            if not sname:
                return
            sender = sname.decode("utf-8", errors="replace")

            # 경로 탈출 방지: 폴더명 한 토막만 허용 (clear와 동일)
            safe = os.path.basename(sender.replace("\\", "/").strip())
            safe = safe.replace("..", "").strip()
            if not safe:
                conn.sendall(b"LST_ERR ")
                self._log(f"  ⚠ 조회 거부(이름): {sender!r}", "warn"); return

            base   = Path(self._save_dir).resolve()
            target = (base / safe).resolve()
            if target == base or target.parent != base:
                conn.sendall(b"LST_ERR ")
                self._log(f"  ⚠ 조회 거부(경로): {safe}", "warn"); return

            if not target.exists():
                conn.sendall(b"LST_NONE")
                self._log(f"  ⏹ 조회할 폴더 없음: {safe}", "warn"); return

            items = []
            for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                try:
                    is_dir = item.is_dir()
                    size = 0 if is_dir else item.stat().st_size
                    items.append({"name": item.name, "size": size, "is_dir": is_dir})
                except Exception:
                    pass
            payload = json.dumps(items, ensure_ascii=False).encode("utf-8")
            conn.sendall(b"LST_OK  ")
            conn.sendall(struct.pack(">I", len(payload)))
            conn.sendall(payload)
            self._log(f"  📂 '{safe}' 폴더 목록 {len(items)}건 전송", "ok")
        except Exception as e:
            try: conn.sendall(b"LST_ERR ")
            except Exception: pass
            self._log(f"  ❌ 조회 오류: {e}", "err")

    @staticmethod
    def _recv_exact(conn, n):
        """정확히 n바이트 수신. 연결 끊기면 None."""
        buf = b""
        while len(buf) < n:
            try:
                chunk = conn.recv(n - len(buf))
            except Exception:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf

