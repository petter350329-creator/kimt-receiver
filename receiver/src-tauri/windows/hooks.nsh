; ================================================================
;  hooks.nsh — KIMT 수신기 설치 파일에 끼워 넣는 단계 (2026-12-02 민우 요청)
;
;  [설치 전] 1) 실행 중인 수신기(본체·사이드카) 종료
;            2) 구버전 수신기(MSI, PC 전체 설치)가 있으면 제거
;               - 제거판 목록(Uninstall)에서 이름이 kimt-receiver 로 시작하고
;                 WindowsInstaller=1 인 항목만 → msiexec /x {코드} /qb
;               - PC 전체 설치였던 MSI 는 관리자 승인 창(UAC)이 한 번 뜬다
;               - 못 지우면 안내만 하고 설치는 계속 (조용한 설치 /S 면 안내 생략)
;            MSI 가 없으면(= 이미 새 방식) 아무것도 하지 않는다 → 자가 업데이트에 영향 없음
;  [설치 후] 시작프로그램 등록(HKCU Run 'kimt-receiver')이 있었으면 새 설치 경로로 고쳐 쓴다
;  ※ 이 파일은 UTF-8(BOM) 로 저장해야 한글 안내가 깨지지 않는다 (NSIS 규칙)
; ================================================================

!macro NSIS_HOOK_PREINSTALL
  ; Tauri 설치 스크립트가 쓰는 레지스터를 건드리지 않게 보관
  Push $0
  Push $R0
  Push $R1
  Push $R2
  Push $R3
  Push $R4
  Push $R5
  Push $R6
  DetailPrint "KIMT: 실행 중인 수신기 종료"
  nsExec::Exec 'taskkill /F /IM kimt-receiver.exe'
  Pop $0
  nsExec::Exec 'taskkill /F /IM kimt-receiver-backend.exe'
  Pop $0
  Sleep 800

  ; ── 사용자별(HKCU) 목록 ──
  StrCpy $R1 0
  kimt_hkcu_loop:
    EnumRegKey $R2 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall" $R1
    StrCmp $R2 "" kimt_hkcu_done
    IntOp $R1 $R1 + 1
    ReadRegStr $R3 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\$R2" "DisplayName"
    StrCpy $R6 $R3 13
    StrCmp $R6 "kimt-receiver" 0 kimt_hkcu_loop
    ReadRegDWORD $R4 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\$R2" "WindowsInstaller"
    StrCmp $R4 "1" 0 kimt_hkcu_loop
    DetailPrint "KIMT: 구버전 수신기(MSI) 제거 $R2"
    ExecWait 'msiexec.exe /x $R2 /qb /norestart' $R5
    StrCmp $R5 "0" kimt_hkcu_loop
    StrCmp $R5 "1605" kimt_hkcu_loop
    IfSilent kimt_hkcu_loop
    MessageBox MB_OK|MB_ICONEXCLAMATION "구버전 수신기를 자동으로 지우지 못했어요 (코드 $R5).$\r$\n설치는 계속합니다. 끝난 뒤 [설정 → 앱]에서 'kimt-receiver' 구버전을 직접 지워 주세요."
    Goto kimt_hkcu_loop
  kimt_hkcu_done:

  ; ── PC 전체(HKLM, 64비트 보기) 목록 ──
  SetRegView 64
  StrCpy $R1 0
  kimt_hklm_loop:
    EnumRegKey $R2 HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall" $R1
    StrCmp $R2 "" kimt_hklm_done
    IntOp $R1 $R1 + 1
    ReadRegStr $R3 HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\$R2" "DisplayName"
    StrCpy $R6 $R3 13
    StrCmp $R6 "kimt-receiver" 0 kimt_hklm_loop
    ReadRegDWORD $R4 HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\$R2" "WindowsInstaller"
    StrCmp $R4 "1" 0 kimt_hklm_loop
    DetailPrint "KIMT: 구버전 수신기(MSI) 제거 $R2 (관리자 승인 필요)"
    ExecWait 'msiexec.exe /x $R2 /qb /norestart' $R5
    StrCmp $R5 "0" kimt_hklm_loop
    StrCmp $R5 "1605" kimt_hklm_loop
    IfSilent kimt_hklm_loop
    MessageBox MB_OK|MB_ICONEXCLAMATION "구버전 수신기를 자동으로 지우지 못했어요 (코드 $R5 — 관리자 승인을 거절하면 1602).$\r$\n설치는 계속합니다. 끝난 뒤 [설정 → 앱]에서 'kimt-receiver' 구버전을 직접 지워 주세요."
    Goto kimt_hklm_loop
  kimt_hklm_done:
  SetRegView lastused
  Pop $R6
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Pop $R1
  Pop $R0
  Pop $0
!macroend

!macro NSIS_HOOK_POSTINSTALL
  Push $R0
  ; 구버전이 시작프로그램에 등록돼 있었으면 → 새 설치 경로로
  ReadRegStr $R0 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "kimt-receiver"
  StrCmp $R0 "" kimt_run_done
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "kimt-receiver" '"$INSTDIR\${MAINBINARYNAME}.exe"'
  DetailPrint "KIMT: 시작프로그램 경로를 새 설치 위치로 고침"
  kimt_run_done:
  Pop $R0
!macroend
