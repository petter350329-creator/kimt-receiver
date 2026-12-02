# -*- coding: utf-8 -*-
# ================================================================
#  ci_build.py — GitHub Actions(Windows)에서 수신기 설치 파일을 만든다.
#  (KIMT project_v2/build_receiver.py 를 CI 용으로 옮긴 것)
#
#  버전  : 0.2.<빌드번호>  (GITHUB_RUN_NUMBER) — 종전 PC 빌드(0.1.x)보다 항상 높다
#  서명키: 저장소 비밀값 KIMT_RECEIVER_SIGNING_KEY (hex) — 코드·저장소에는 없다
#  결과  : out/kimt-receiver-setup_<버전>.exe + out/kimt-receiver-update.json
#          (Suite 가 이 두 파일을 Releases 에서 받아 원격 업데이트에 쓴다)
# ================================================================
import datetime, hashlib, json, os, shutil, subprocess, sys
from pathlib import Path

ROOT     = Path(__file__).resolve().parent.parent
BACKEND  = ROOT / "backend"
RECEIVER = ROOT / "receiver"
TAURI    = RECEIVER / "src-tauri"
CONF     = TAURI / "tauri.conf.json"
OUT      = ROOT / "out"
SIDECAR  = "kimt-receiver-backend"


def run(cmd, cwd):
    print("\n>>", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, shell=(os.name == "nt" and cmd[0] == "npx"))


key_hex = os.environ.get("KIMT_RECEIVER_SIGNING_KEY", "").strip()
if not key_hex:
    sys.exit("KIMT_RECEIVER_SIGNING_KEY secret is missing")
sys.path.insert(0, str(BACKEND))
import kimt_ed25519 as ed
secret  = bytes.fromhex(key_hex)
pub_hex = ed.public_key(secret).hex()

VERSION = "0.2.%s" % os.environ.get("GITHUB_RUN_NUMBER", "0")
conf = json.loads(CONF.read_text(encoding="utf-8"))
conf["version"] = VERSION
b = conf.setdefault("bundle", {})
b["targets"] = ["nsis"]
nsis = b.setdefault("windows", {}).setdefault("nsis", {})
nsis["installMode"] = "currentUser"
nsis["installerHooks"] = "./windows/hooks.nsh"
CONF.write_text(json.dumps(conf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
(BACKEND / "receiver_build_info.py").write_text(
    "# -*- coding: utf-8 -*-\n"
    "# receiver_build_info.py — 빌드할 때마다 새로 써 넣는 파일. 손으로 고치지 않는다.\n"
    f'VERSION = "{VERSION}"\n'
    f'PUBKEY_HEX = "{pub_hex}"\n', encoding="utf-8")
print("version", VERSION, "pubkey", pub_hex[:16] + "...")

# 사이드카 exe
run([sys.executable, "-m", "PyInstaller", "--onefile", "--noconfirm",
     "--name", SIDECAR, "receiver_main.py"], BACKEND)
exe = BACKEND / "dist" / (SIDECAR + ".exe")
triple = next(l.split(":", 1)[1].strip()
              for l in subprocess.run(["rustc", "-Vv"], capture_output=True, text=True,
                                      check=True).stdout.splitlines()
              if l.startswith("host:"))
bins = TAURI / "binaries"
bins.mkdir(parents=True, exist_ok=True)
shutil.copy2(exe, bins / f"{SIDECAR}-{triple}.exe")

# Tauri 설치 파일
run(["npx", "--yes", "@tauri-apps/cli@2", "build"], RECEIVER)
setups = [p for p in (TAURI / "target" / "release" / "bundle").rglob("*-setup.exe")
          if f"_{VERSION}_" in p.name]
if not setups:
    sys.exit("setup.exe for %s not found" % VERSION)
setup = setups[0]

# 서명 + 업데이트 기록 (build_receiver.py 와 같은 형식)
data = setup.read_bytes()
sha  = hashlib.sha256(data).hexdigest()
sig  = ed.sign(secret, ed.update_message(VERSION, sha)).hex()
assert ed.verify(bytes.fromhex(pub_hex), ed.update_message(VERSION, sha), bytes.fromhex(sig))
OUT.mkdir(exist_ok=True)
fname = f"kimt-receiver-setup_{VERSION}.exe"
shutil.copy2(setup, OUT / fname)
kst = datetime.datetime.utcnow() + datetime.timedelta(hours=9)
meta = {"version": VERSION, "sha256": sha, "size": len(data), "sig": sig,
        "file": fname, "built": kst.strftime("%Y-%m-%d %H:%M")}
(OUT / "kimt-receiver-update.json").write_text(
    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
gh_out = os.environ.get("GITHUB_OUTPUT")
if gh_out:
    with open(gh_out, "a", encoding="utf-8") as f:
        f.write(f"version={VERSION}\n")
print("done", fname, len(data))
