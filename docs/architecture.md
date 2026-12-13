# 시스템 구성과 흐름

이 문서는 구성 요소가 어떻게 연결되고 어떤 일을 맡는지 설명한다. 아래는 **목표 구조와 합의된 방향**이며 그림의 모든 기능이 구현·검증되었다는 뜻은 아니다. 도메인 역할과 시스템 경계는 [도메인 맥락](domain-context.md), 선택 이유는 [설계 결정](design-decisions.md), 실행 방법과 현재 범위는 [README](../README.md)를 참고한다.

```text
장비 파일 (T_drive/eqA~eqD)
        │ 감시 / 초기 탐색
        ▼
장비별 Agent ── 인증된 HTTP 요청 ──▶ Django Data Server
        │                                  │
        │ 임시 사본·로컬 기록              ├──▶ Redis ──▶ Celery Worker
        │                                  │                    │
        │                                  └──▶ PostgreSQL ◀────┤
        │                                  │                    │
        │                                  └── 공유 임시 볼륨 ◀─┤
        │                                                       ▼
        │                                               최종 파일 저장소
        └──── 서버 작업 상태 폴링 ─────────▶ Data Server

운영자 브라우저 ── 로그인 후 조회·롤백 ──▶ Data Server
```

| 구성 요소 | 목표 구조에서의 역할 |
| --- | --- |
| Agent | 장비별 파일 감시·초기 탐색, 파일 읽기와 사본·로컬 상태 기록, 인증된 전송과 서버 상태 확인 |
| Django | Agent 인증과 작업 접수, 수신 상태 기록과 임시 파일 보관, 사용자 인증과 대시보드 인터페이스 |
| Redis | 비동기 작업 메시지 전달 |
| Celery Worker | 서버 파일 저장과 이력 처리 |
| PostgreSQL·파일 저장소 | 작업 상태·변경 이력과 복원 가능한 파일 내용 보존 |
| 대시보드 | 로그인한 운영자의 파일 탐색·이력 조회·롤백·상태 확인 |

Agent가 HTTP 요청을 시작하며 서버가 장비 PC에 먼저 접속하지 않는다. Agent는 Python, 서버는 Django, 비동기 처리는 Celery를 사용한다. 대시보드는 React·TypeScript·Vite, DB는 PostgreSQL, Broker는 Redis를 사용하는 방향이다. Docker Compose에서 Django와 Worker를 별도 컨테이너로 실행하고 서버 임시 파일 영역을 공유 볼륨으로 연결한다. 실제 구현 현황과 목표를 구분하며, 특히 자동 감시·대시보드는 아직 구현 전이다.

과제 환경에서는 `eqA`~`eqD`마다 Agent 인스턴스 하나를 실행하는 방향이다. `fixtures/T_drive/`는 원본으로 보존하고 실행·시연에는 루트 `T_drive/` 복사본을 사용한다. LIMS 연동은 범위 밖이다. 수집 처리 단계와 각 구성 요소의 자원 사용은 [파일 수집의 역할과 자원 사용](collection-processing.md)을 참고한다.
