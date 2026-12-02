# KIMT 수신기 v2 — 빌드 가이드

수신기는 Suite 와 **별도로 빌드·배포되는 독립 Tauri 앱**입니다 (PACS PC 전용).

## 폴더 구조
```
kimt-suite-v2/
  backend/
    mod_receiver.py        # 수신 서버 코어 (v1 ReceiverServer 1:1 이식)
    receiver_main.py       # 수신 사이드카 (FastAPI, HTTP 포트 8766 / 소켓 9878)
  receiver/                # ← 수신기 Tauri 앱 (독립 빌드)
    src-tauri/
      src/lib.rs main.rs   # 사이드카 spawn + 트레이 + autostart + 창숨김
      Cargo.toml build.rs
      tauri.conf.json
      capabilities/default.json
      binaries/            # ← 사이드카 exe 를 여기 둠 (아래 1번)
      icons/               # ← 아이콘 (아래 2번)
    src/
      index.html  css/style.css  js/app.js
```

## 1) 사이드카 빌드 (Python → exe)
```bat
cd backend
pip install fastapi uvicorn psutil pydantic pyinstaller
pyinstaller --onefile --name kimt-receiver-backend receiver_main.py
```
Tauri `externalBin` 규칙상 **파일명에 타겟 트리플 접미사**가 필요합니다.
```bat
:: 트리플 확인
rustc -Vv | findstr host        :: 예) host: x86_64-pc-windows-msvc
:: 접미사 붙여 복사
copy dist\kimt-receiver-backend.exe ^
  ..\receiver\src-tauri\binaries\kimt-receiver-backend-x86_64-pc-windows-msvc.exe
```

## 2) 아이콘
```bat
xcopy ..\src-tauri\icons\*  receiver\src-tauri\icons\  /E /I
```

## 3) 빌드 (receiver 폴더에서)
```bat
cd receiver
cargo tauri build      :: 배포본
:: 개발 확인:  cargo tauri dev
```
Rust 의존성(autostart·tray-icon 등)은 `Cargo.toml` 에 명시돼 있어 `cargo` 가 자동으로 받습니다.
프론트는 `withGlobalTauri=true` 라 별도 npm 플러그인 설치가 필요 없습니다.

## 동작 요약
- **실행 즉시**: 창은 숨긴 채 트레이 상주 → Tailscale 자동 기동 → 수신모드 자동 ON
- **트레이 메뉴**: 수신기 열기 / 종료
- **창 X(닫기)**: 종료가 아니라 트레이로 숨김
- **시작프로그램 등록**: 창 안 체크박스로 토글 (autostart 플러그인)
- **수신폴더**: 창에서 변경 (송신자별 하위폴더로 자동 분리 저장)

## 검증 메모 (이 환경에서 확인한 것 / 못 한 것)
- ✅ 수신 코어: v1 과 100% 동일 + 로컬 소켓 1건 실증(전송/비우기/경로탈출 차단)
- ✅ 사이드카: 자동 수신 ON, SSE 방송, config, 정지→시작 즉시 연타 안전
- ✅ 포트·사이드카명·invoke 커맨드 교차 정합성
- ⚠ Rust/Tauri 빌드 자체는 이 환경에서 검증 불가 → `cargo tauri build` 로 최종 확인 필요
