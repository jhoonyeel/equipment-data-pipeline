# Equipment Data Pipeline

측정 장비에서 생성·변경·삭제되는 파일을 중앙 서버에 수집하고, 버전 이력과 롤백을 관리하기 위한 사전 과제 프로젝트입니다.

과제의 환경과 사용자 역할은 [요구사항 해석](docs/assignment-interpretation.md)을 바탕으로 구성했습니다.

## 실행

```bash
git clone https://github.com/jhoonyeel/equipment-data-pipeline.git

cd equipment-data-pipeline

cp -a fixtures/T_drive ./T_drive  # 실행용 데이터 준비

docker compose up -d --build
```

대시보드 실행:

```bash
cd dashboard
npm ci
npm run dev
```

브라우저에서 `http://localhost:5173`에 접속합니다. 로컬 시연 계정은 `operator` / `local-dashboard-password`입니다.

파일 변경 시연 (각각 별도 터미널에서 실행):

```bash
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --watch
```

```bash
python3 scripts/demo_file_changes.py  # 다양한 파일과 폴더 변경 시연
python3 scripts/demo_stress.py        # 빠른 파일 변경 부하
python3 scripts/verify_file_formats.py  # 대표 확장자 수집·롤백 검증
```

## 시스템 구성

Agent가 인증된 HTTP 요청을 시작하고 Data Server가 이를 수신합니다.

### 전체 관계

```text
                                     [LIMS (범위 외)]
                                             │ 파일 조회
                                             ▼
[장비 PC A] ── Agent ──┐
[장비 PC B] ── Agent ──┼── HTTP ──> [Django Data Server]
[장비 PC C] ── Agent ──┘                    ▲
                                            │ 조회·롤백 등
[운영자 / 업무용 PC] ──> [웹 대시보드] ─────┘
```

### Data Server 내부: 작업 전달과 저장

```text
[Django] ── 작업 ID ──> [Redis] ── 작업 전달 ──> [Celery Worker]
    │                                                  │
    ├──────────────> [PostgreSQL] <────────────────────┤
    │                작업 상태·버전·이력                │
    │                                                  │
    └──────────────> [공유 볼륨] <─────────────────────┘
                     ├── /data/incoming/ : 수신 임시 파일
                     └── /data/versions/ : 시도·보존 버전 파일
```

화살표는 각 구성 요소가 DB와 볼륨에 **직접 접근한다는 관계**를 나타낸다. Django는 PostgreSQL에 작업 상태를 기록하고 `incoming/`에 수신 파일을 저장한 뒤 Redis에 작업 ID를 전달한다. Worker는 `incoming/`을 읽어 `versions/`에 파일을 저장하고 PostgreSQL에 버전·이력과 완료 상태를 기록한다. Redis에는 파일 내용이 아닌 작업 식별 정보를 전달한다.

`incoming/`과 `versions/`는 Django와 Worker가 함께 사용하는 `server_data` 볼륨의 디렉터리입니다.

## 기술 스택

과제에서 사용할 기술과 역할입니다.

| 구성 요소 | 기술 | 책임 |
| --- | --- | --- |
| Agent | Python | 장비 파일 감지·수집 및 서버 전송 |
| Data Server | Python·Django | Agent 인증·요청 접수 및 대시보드 기능 제공 |
| Broker | Redis | 비동기 작업 전달 |
| Worker | Celery | 서버 파일 저장과 이력 기록 |
| 데이터베이스·파일 | PostgreSQL·Docker 공유 볼륨 | 작업 상태·이력 및 파일 내용 보존 |
| 대시보드 | React·TypeScript·Vite | 파일 탐색·이력 조회·롤백·수집 상태 확인 |
| 실행 환경 | Docker Compose | 서버 구성 요소 실행 |

수집 단계별 역할은 [파일 수집의 역할과 자원 사용](docs/guides/collection-processing.md)을 참고하세요.

## 디렉토리

```text
.
├── agent/                 장비 파일 수집 Agent
│   └── tests/
├── server/                Data Server와 Worker
│   ├── config/
│   └── ingestion/
├── infra/                 PostgreSQL·Redis 설정
│   ├── postgres/
│   └── redis/
├── dashboard/             웹 대시보드
├── docs/                  프로젝트 문서
│   ├── guides/            처리 흐름과 용어 설명
│   ├── references/        원본 과제 명세
│   └── sdd/               요구사항·설계·검증
└── T_drive/               실행·시연용 데이터
```

## 작업 관리

GitHub Flow를 사용해 이슈와 작업 브랜치, Pull Request로 변경 사항을 관리합니다.

## 문서

- [문서 안내와 관리 기준](docs/guides/document-guide.md): 문서별 역할과 내용을 기록할 위치
- [개발·실행 안내](docs/_development.md)
- [원본 과제 명세](docs/references/ASSIGNMENT.md)
- [과제 요구사항 해석](docs/assignment-interpretation.md)
- [과제 목표와 시연](docs/project-goals.md): 달성 목표, 설계 체크포인트와 최종 시연 순서
- [운영 환경 및 부하 설계 가정](docs/operating-environment.md): 검증되지 않은 시나리오와 검토 기준
- [수집·관리 시나리오 초안](docs/sdd/scenarios.md)
- [요구사항 초안](docs/sdd/requirements.md)
- [검증 시나리오 초안](docs/sdd/verification-scenarios.md)
- [설계 결정과 논의 기록](docs/sdd/design-decisions.md): 현장 파일 변경과 저장 용량을 포함한 수집·저장 방식의 선택과 근거
- [시스템 설계](docs/sdd/design.md)
- [수집 예외·복구 정책](docs/sdd/failure-recovery-policy.md)
- [수집 예외·복구 검증 시나리오](docs/sdd/failure-recovery-scenarios.md)
- [파일 수집의 역할과 자원 사용](docs/guides/collection-processing.md)
- [파일 수집의 예외와 복구 흐름](docs/guides/failure-recovery.md)
- [프로젝트 용어 메모](docs/guides/terminology.md)
- [작업 지침](AGENTS.md)
