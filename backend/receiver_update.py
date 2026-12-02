# -*- coding: utf-8 -*-
# ================================================================
#  receiver_update.py — 수신기 자가 업데이트 (판독실 PC 쪽)
#
#  흐름
#    1. 송신부가 KIMT_UPDATE 로 [메타(버전·sha256·크기·서명)] 를 먼저 보낸다
#    2. 서명·버전을 데이터 받기 전에 검사 → 틀리면 바로 거절 (파일 안 받음)
#    3. 설치 파일을 받으며 sha256 계산 → 메타와 다르면 버림
#    4. 진행 중인 전송이 끝나기를 기다린 뒤 설치 도우미(PowerShell)를 따로 띄운다
#       도우미: 수신기 종료 → setup.exe /S → 수신기 다시 실행 → KIMT_VER 로
#               새 버전이 떴는지 확인 → 실패면 이전 설치 파일로 되돌린다
#
#  저장 위치: %LOCALAPPDATA%\kimt-receiver-update\
#    setup_<버전>.exe   받은 설치 파일
#    current_setup.exe  지금 설치된 버전의 설치 파일 (되돌리기용)
#    update.log         도우미 기록
#    last_result.json   마지막 업데이트 결과
# ================================================================
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import kimt_ed25519 as ed

try:
    import receiver_build_info as _bi
    VERSION = getattr(_bi, "VERSION", "0.0.0")
    PUBKEY_HEX = getattr(_bi, "PUBKEY_HEX", "")
except Exception:          # pragma: no cover
    VERSION, PUBKEY_HEX = "0.0.0", ""

MAX_SIZE = 600 * 1024 * 1024   # 설치 파일 상한


def default_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "kimt-receiver-update")


def parse_version(v):
    try:
        return tuple(int(x) for x in str(v).strip().split("."))
    except Exception:
        return None


# ── 설치 도우미 (PowerShell, ASCII 전용) ─────────────────────
HELPER_PS1 = r"""
param(
  [string]$Setup, [string]$Prev, [string]$InstallDir, [string]$Version,
  [int]$Port, [string]$Dir
)
$ErrorActionPreference = 'Continue'
$LogFile = Join-Path $Dir 'update.log'
$ResultFile = Join-Path $Dir 'last_result.json'
function Log([string]$m) { Add-Content -Path $LogFile -Value ((Get-Date -Format s) + ' ' + $m) }
function Save-Result([bool]$ok, [string]$msg) {
  $o = @{ ok = $ok; version = $Version; message = $msg; at = (Get-Date -Format s) }
  ($o | ConvertTo-Json -Compress) | Set-Content -Path $ResultFile -Encoding ASCII
}
function Stop-Receiver {
  Get-Process -Name 'kimt-receiver','kimt-receiver-backend' -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2
}
function Find-Exe {
  $c = @((Join-Path $InstallDir 'kimt-receiver.exe'),
         (Join-Path $env:LOCALAPPDATA 'kimt-receiver\kimt-receiver.exe'))
  foreach ($p in $c) { if (Test-Path $p) { return $p } }
  return $null
}
function Get-RemoteVersion {
  try {
    $cl = New-Object System.Net.Sockets.TcpClient
    $cl.ReceiveTimeout = 5000; $cl.SendTimeout = 5000
    $cl.Connect('127.0.0.1', $Port)
    $st = $cl.GetStream()
    $hello = [System.Text.Encoding]::ASCII.GetBytes('KIMT_VER    ')
    $st.Write($hello, 0, 12)
    $buf = New-Object byte[] 8; $n = 0
    while ($n -lt 8) { $r = $st.Read($buf, $n, 8 - $n); if ($r -le 0) { break }; $n += $r }
    $lb = New-Object byte[] 4; $n = 0
    while ($n -lt 4) { $r = $st.Read($lb, $n, 4 - $n); if ($r -le 0) { break }; $n += $r }
    [Array]::Reverse($lb)
    $len = [BitConverter]::ToUInt32($lb, 0)
    $data = New-Object byte[] $len; $n = 0
    while ($n -lt $len) { $r = $st.Read($data, $n, $len - $n); if ($r -le 0) { break }; $n += $r }
    $cl.Close()
    $j = [System.Text.Encoding]::UTF8.GetString($data) | ConvertFrom-Json
    return [string]$j.version
  } catch { return '' }
}
function Install-And-Check([string]$file, [string]$want) {
  Log ('install ' + $file)
  $p = Start-Process -FilePath $file -ArgumentList '/S' -Wait -PassThru
  Log ('installer exit ' + $p.ExitCode)
  Start-Sleep -Seconds 2
  $exe = Find-Exe
  if (-not $exe) { Log 'receiver exe not found'; return $false }
  Start-Process -FilePath $exe
  $deadline = (Get-Date).AddSeconds(90)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    $v = Get-RemoteVersion
    if ($v -ne '' -and ($want -eq '' -or $v -eq $want)) { Log ('running ' + $v); return $true }
  }
  Log 'health check timeout'
  return $false
}

Log ('=== update to ' + $Version + ' start')
Start-Sleep -Seconds 3
Stop-Receiver
if (Install-And-Check $Setup $Version) {
  Copy-Item -Path $Setup -Destination (Join-Path $Dir 'current_setup.exe') -Force
  Save-Result $true 'updated'
  Log '=== done'
  exit 0
}
Log 'new version failed'
if ($Prev -ne '' -and (Test-Path $Prev)) {
  Stop-Receiver
  if (Install-And-Check $Prev '') { Save-Result $false 'new version failed, rolled back' }
  else { Save-Result $false 'new version failed, rollback failed' }
} else {
  $exe = Find-Exe
  if ($exe) { Start-Process -FilePath $exe }
  Save-Result $false 'new version failed, no rollback file'
}
Log '=== end (failed)'
exit 1
"""


class Updater:
    """ReceiverServer 가 KIMT_VER / KIMT_UPDATE 를 받을 때 쓰는 도우미.

    launcher: 테스트용으로 바꿔 끼울 수 있는 '설치 시작' 함수 (setup 경로를 받음)
    """

    def __init__(self, version=None, pubkey_hex=None, update_dir=None,
                 install_dir=None, port=9878, launcher=None, log=None):
        self.version = version or VERSION
        self.pubkey_hex = PUBKEY_HEX if pubkey_hex is None else pubkey_hex
        self.dir = update_dir or default_dir()
        # 설치 폴더 = 이 사이드카 exe 가 있는 곳 (PyInstaller 로 묶였을 때)
        self.install_dir = install_dir or (
            os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else "")
        self.port = port
        self._launcher = launcher
        self._log = log or (lambda m, t="txt": None)
        self.pending = None          # 설치 대기 중인 버전

    # ── 상태 ─────────────────────────────────────────────────
    def can_update(self):
        if not self.pubkey_hex:
            return False
        if self._launcher is not None:
            return True
        return sys.platform == "win32" and getattr(sys, "frozen", False)

    def last_result(self):
        try:
            with open(os.path.join(self.dir, "last_result.json"), encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            return None

    def info(self):
        return {"version": self.version, "can_update": self.can_update(),
                "pending": self.pending, "last_update": self.last_result()}

    # ── 1차 검사 (데이터 받기 전) ────────────────────────────
    def check_meta(self, meta):
        """반환 (코드, 사유). 코드는 8바이트 응답 그대로."""
        if not self.can_update():
            return b"UPD_NO  ", "이 수신기는 자가 업데이트를 받지 않는 빌드예요"
        ver = str(meta.get("version", ""))
        sha = str(meta.get("sha256", "")).lower()
        try:
            size = int(meta.get("size", 0))
            sig = bytes.fromhex(str(meta.get("sig", "")))
            pub = bytes.fromhex(self.pubkey_hex)
        except Exception:
            return b"UPD_SIG ", "메타 형식 오류"
        if len(sha) != 64 or size <= 0 or size > MAX_SIZE:
            return b"UPD_ERR ", "크기/해시 형식 오류"
        if not ed.verify(pub, ed.update_message(ver, sha), sig):
            return b"UPD_SIG ", "서명이 맞지 않아요"
        nv, cv = parse_version(ver), parse_version(self.version)
        if nv is None or (cv is not None and nv <= cv):
            return b"UPD_OLD ", f"현재 {self.version} 보다 새 버전이 아니에요 ({ver})"
        return b"UPD_GO  ", ""

    # ── 2차: 파일 받기 ───────────────────────────────────────
    def receive(self, conn, meta, recv_exact):
        """[8B 크기][데이터] 를 받아 저장하고 해시를 확인. 반환 (경로 or None, 사유)."""
        os.makedirs(self.dir, exist_ok=True)
        hb = recv_exact(conn, 8)
        if not hb:
            return None, "크기 수신 실패"
        size = int.from_bytes(hb, "big")
        if size != int(meta["size"]):
            return None, "선언 크기와 다름"
        part = os.path.join(self.dir, "incoming.part")
        h = hashlib.sha256()
        got = 0
        try:
            with open(part, "wb") as f:
                while got < size:
                    chunk = conn.recv(min(65536, size - got))
                    if not chunk:
                        raise ConnectionError("연결이 끊어졌어요")
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
        except Exception as e:
            try: os.unlink(part)
            except OSError: pass
            return None, f"수신 실패: {e}"
        if h.hexdigest() != str(meta["sha256"]).lower():
            try: os.unlink(part)
            except OSError: pass
            return None, "파일 해시가 서명과 달라요 (변조 또는 손상)"
        dest = os.path.join(self.dir, "setup_%s.exe" % meta["version"])
        os.replace(part, dest)
        return dest, ""

    # ── 3차: 설치 시작 ───────────────────────────────────────
    def start_install(self, setup_path, version, transfer_lock):
        """진행 중인 전송이 끝나기를 기다렸다가 도우미를 띄운다 (별도 스레드).
        도우미가 수신기를 끄므로, 띄운 뒤에는 잠금을 풀지 않는다."""
        self.pending = version

        def _run():
            transfer_lock.acquire()
            try:
                self._log(f"  ⬆ 수신기 업데이트 {self.version} → {version} 설치 시작", "hl")
                if self._launcher is not None:
                    self._launcher(setup_path)
                else:
                    self._launch_helper(setup_path, version)
            except Exception as e:
                self.pending = None
                self._log(f"  ❌ 업데이트 도우미 실행 실패: {e}", "err")
                transfer_lock.release()
                return
            if self._launcher is not None:      # 테스트: 실제로 꺼지지 않으므로 잠금 반환
                transfer_lock.release()

        threading.Thread(target=_run, daemon=True).start()

    def _launch_helper(self, setup_path, version):
        ps1 = os.path.join(self.dir, "kimt_update_helper.ps1")
        with open(ps1, "w", encoding="ascii", newline="\r\n") as f:
            f.write(HELPER_PS1)
        prev = os.path.join(self.dir, "current_setup.exe")
        args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", ps1,
                "-Setup", setup_path, "-Version", version,
                "-Port", str(self.port), "-Dir", self.dir]
        # 빈 문자열 인자는 PowerShell 5 가 삼켜 버려 순서가 꼬이므로 아예 넣지 않는다
        if os.path.exists(prev):
            args += ["-Prev", prev]
        if self.install_dir:
            args += ["-InstallDir", self.install_dir]
        DETACHED = 0x00000008
        NEW_GROUP = 0x00000200
        BREAKAWAY = 0x01000000
        NO_WINDOW = 0x08000000
        try:
            subprocess.Popen(args, creationflags=DETACHED | NEW_GROUP | BREAKAWAY,
                             close_fds=True)
            return
        except OSError:
            pass
        # 작업 개체(Job)가 분리를 허용하지 않으면, 도우미가 수신기와 함께 꺼지지
        # 않도록 WMI 로 띄운다 (WMI 가 만든 프로세스는 이 작업 개체 밖에 생긴다)
        cmdline = subprocess.list2cmdline(args).replace("'", "''")
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
             "-Arguments @{CommandLine='%s'}; exit [int]$r.ReturnValue" % cmdline],
            creationflags=NO_WINDOW, timeout=60)
        if r.returncode != 0:
            subprocess.Popen(args, creationflags=DETACHED | NEW_GROUP, close_fds=True)
