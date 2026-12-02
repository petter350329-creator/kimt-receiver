# KIMT 파일 수신기 (판독실 PC)

KIMT Suite 의 판독실 전송을 받는 수신기 앱. `main` 에 올리면 GitHub Actions 가
Windows 설치 파일을 빌드·서명해 **Releases** 에 올린다.

- 설치: [최신 Releases](../../releases/latest) → `kimt-receiver-setup_*.exe`
- 업데이트: Suite → 판독실 전송 → [업데이트] (Suite 가 Releases 최신본을 받아 원격 설치)
- 서명키: 저장소 Secret `KIMT_RECEIVER_SIGNING_KEY` (원본 소스: KIMT project_v2)
