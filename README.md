# Equipment Data Pipeline

측정 장비에서 생성·변경·삭제되는 파일을 중앙 서버에 수집하고, 버전 이력과 롤백을 관리하기 위한 사전 과제 프로젝트입니다.

과제의 환경과 사용자 역할은 [요구사항 해석](docs/assignment-interpretation.md)을 바탕으로 구성했습니다.

## 실행

### 준비

- Docker와 Docker Compose
- Python 3.12 이상과 `uv`
- Node.js와 npm

저장소를 내려받고 프로젝트 루트로 이동합니다.

```bash
git clone https://github.com/jhoonyeel/equipment-data-pipeline.git
cd equipment-data-pipeline
```

### 시연 시작 전 초기화

매번 같은 샘플과 빈 수집 이력에서 시연하려면 아래 순서로 준비합니다. 최초 실행에도 같은 순서를 사용할 수 있습니다.

**이 작업은 기존 실행용 `T_drive/`, Agent의 로컬 상태와 미전송 사본, 현재 Compose 프로젝트의 DB·서버 저장 파일을 모두 삭제합니다.** 보존할 데이터가 있다면 먼저 백업하세요. 원본 샘플 `fixtures/T_drive/`는 삭제하거나 수정하지 않습니다.

1. `장비별 Agent 실행` 명령을 실행한 터미널과 별도로 실행한 Agent를 모두 `Ctrl+C`로 종료합니다. Agent가 실행 중이면 초기화하지 마세요.
2. 프로젝트 루트에서 서버와 Compose 볼륨을 제거합니다. 명령이 실패하면 다음 단계로 진행하지 말고 원인을 해결하세요.

   ```bash
   docker compose down -v
   ```

3. 실행용 데이터와 Agent 상태를 삭제하고 샘플을 다시 복사합니다.

   ```bash
   rm -rf -- T_drive .agent-state && cp -a fixtures/T_drive ./T_drive
   ```

   `.agent-state/`에는 장비별 SQLite 상태와 미전송 사본이 저장됩니다.
4. 서버를 시작합니다. DB와 서버 파일 저장소가 새로 생성됩니다.

   ```bash
   docker compose up -d --build
   ```

   PostgreSQL, Redis, Django, Celery Worker와 스케줄러가 실행됩니다. Data Server는 `http://127.0.0.1:8000`에서 접근할 수 있습니다. 처음 시작할 때 DB 마이그레이션이 자동으로 적용됩니다.

### 대시보드와 Agent 실행

대시보드 실행:

별도 터미널에서 실행합니다.

```bash
cd dashboard

npm ci
npm run dev
```

브라우저에서 `http://localhost:5173`을 엽니다. 대시보드 사용자 인증은 이번 과제 범위 밖이므로 신뢰할 수 있는 로컬 시연 환경에서 사용합니다.

장비별 Agent 실행 (프로젝트 루트에서 실행):

프로젝트 루트의 별도 터미널에서 실행합니다.

```bash
uv run --project agent python agent/run_agents.py --root T_drive
```

시작할 때 `T_drive/` 바로 아래 장비 폴더마다 Agent를 실행합니다. 실행 중 추가된 장비 폴더는 재시작해야 반영되며, 기존 장비 내부의 새 폴더와 파일은 계속 감시합니다.

기본 시연 환경에는 `eqA`~`eqD`의 인증 키가 등록되어 있습니다. 장비 폴더의 수는 제한하지 않으며, 장비를 추가하려면 장비 ID와 서로 다른 인증 키를 서버와 Agent 실행 환경에 설정해야 합니다.

키가 없는 장비는 터미널에 오류를 표시하고 시작하지 않습니다. 키가 있는 다른 장비는 계속 실행하며, 시작할 수 있는 장비가 하나도 없으면 실행 명령이 종료됩니다. 서버에 등록된 적도 수집 이력도 없는 장비는 대시보드에 표시되지 않습니다.

예를 들어 `eqE`를 추가할 때는 기존 Agent를 종료하고, **기존 장비를 포함한 전체 인증 목록**을 설정한 뒤 프로젝트 루트에서 실행합니다.

```bash
# 예시 키는 실제 키로 교체합니다. 장비마다 서로 다른 키를 사용하세요.
export AGENT_CREDENTIALS='{"eqA":"example-key-a","eqB":"example-key-b","eqC":"example-key-c","eqD":"example-key-d","eqE":"example-key-e"}'

docker compose up -d --force-recreate server

uv run --project agent python agent/run_agents.py --root T_drive
```

`AGENT_CREDENTIALS`는 기본 인증 목록 전체를 대체합니다. 서버와 Agent에 동일하게 설정해야 합니다.

장비별 Agent는 각자의 상태를 `.agent-state/devices/<장비명>/`에 보관합니다. 기존 단일 Agent가 `.agent-state/`에 남긴 미전송 작업은 자동으로 옮기지 않으므로, 기존 명령으로 해당 작업을 먼저 복구하세요.

시연 영상에서 사용한 스크립트입니다 (별도 터미널에서 실행).

```bash
python3 scripts/demo_scenario.py
```

다른 파일 변경 시연과 검증 스크립트도 별도 터미널에서 실행할 수 있습니다.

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
| 대시보드 | React·TypeScript·Vite | 파일 탐색·이력 조회·롤백·파일 처리 상태 확인 |
| 실행 환경 | Docker Compose | 서버 구성 요소 실행 |

## 검증과 한계

2026-12-14 WSL2 격리 환경에서 Agent 자동 테스트 51개, PostgreSQL 서버 자동 테스트 61개, 대시보드 단위 테스트 14개와 실제 Agent·Chromium 브라우저 테스트 6개가 통과했습니다. 네 장비의 경로와 대표 확장자 27종·확장자 없는 파일의 이력·바이트·롤백도 확인했습니다. 시험 조건과 결과는 [QA 체크리스트](docs/sdd/qa-checklist.md)를 참고하세요.

- CSV·TXT·TMP를 포함해 확장자별 별도 처리 대신 파일 전체를 확보합니다. 읽기 전에 덮어써지거나 삭제되어 확보하지 못한 중간 내용은 복원할 수 없습니다.
- Agent는 15초마다 상태를 보고하고 대시보드는 10초마다 조회합니다. 서버는 45초 동안 보고가 없으면 연결을 확인할 수 없는 상태로 판단합니다.
- 격리 환경의 1GiB 전송은 성공했고 보존 바이트도 일치했지만, Agent 메모리 표본 최고치는 약 2,085MiB였습니다. 현재 multipart 전송은 대용량 스트리밍 방식이 아닙니다.
- 파일별 확보 실패의 상세 화면과 대시보드 페이지네이션은 구현하지 않았습니다. macOS, 실제 장비 100대 환경과 모든 장애 조합은 검증하지 않았습니다.

추가 개선 후보는 [시간 제약으로 미룬 사항](docs/sdd/deferred-improvements.md)에 정리했습니다.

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
│   ├── terminology.md     프로젝트 용어 설명
│   ├── references/        원본 과제 명세
│   └── sdd/               요구사항·설계·검증
└── T_drive/               실행·시연용 데이터
```

## 작업 관리

GitHub Flow를 사용해 이슈와 작업 브랜치, Pull Request로 변경 사항을 관리합니다.

## 과제 및 설계 문서

- [원본 과제 명세](docs/references/ASSIGNMENT.md) · [과제 요구사항 해석](docs/assignment-interpretation.md)
- [과제 목표와 시연](docs/project-goals.md) · [요구사항](docs/sdd/requirements.md)
- [시스템 설계](docs/sdd/design.md) · [시스템 동작 흐름](docs/sdd/system-flows.md) · [프로젝트 용어](docs/terminology.md)
- [QA 체크리스트](docs/sdd/qa-checklist.md) · [운영 환경 및 부하 가정](docs/operating-environment.md) · [미룬 개선 사항](docs/sdd/deferred-improvements.md)
