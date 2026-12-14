# Equipment Data Pipeline

장비 PC에서 생성·수정·삭제되는 파일을 중앙 Data Server에 보관하고, 웹 대시보드에서 변경 이력·버전·장비 상태를 확인하는 과제 프로젝트입니다. 과제의 `T_drive/eqA`~`eqD`를 각각 별도 장비 PC의 저장 영역으로 사용합니다. LIMS 연동은 범위에 포함하지 않습니다.

## 주요 기능

- **Agent:** 장비별 폴더를 감시하고 기존 파일을 초기 수집합니다. 생성·수정된 파일은 확장자에 관계없이 전체 내용을 확보하고, 삭제는 사건으로 전송합니다.
- **Data Server:** 장비별 키로 Agent를 인증하고 파일과 변경 이력을 비동기로 저장합니다. 이전 버전을 보존하며 같은 파일의 온전한 동일 내용은 기존 버전을 재사용합니다.
- **대시보드:** 장비별 파일 경로와 변경 이력·버전을 탐색하고, 서버의 활성 버전을 과거 버전으로 롤백합니다. 롤백 이력도 남기며 장비 PC 원본은 변경하지 않습니다.
- **상태와 복구:** Agent의 연결·동작 상태와 서버의 파일 처리 현황을 구분해 표시합니다. 작업 ID와 파일별 순서로 중복·순서를 관리하고, 중단된 작업은 보존된 사본과 작업 상태를 기준으로 복구합니다.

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

최초 실행 시 원본 샘플을 실행용 디렉터리로 복사합니다. `T_drive/`가 이미 있다면 기존 내용을 유지합니다.

```bash
if [ ! -e T_drive ]; then cp -a fixtures/T_drive T_drive; fi
```

`fixtures/T_drive/`는 원본 샘플이므로 직접 수정하거나 감시하지 않습니다.

### 서버 실행

```bash
docker compose up -d --build
```

PostgreSQL, Redis, Django, Celery Worker와 스케줄러가 실행됩니다. Data Server는 `http://127.0.0.1:8000`에서 접근할 수 있습니다. 처음 시작할 때 DB 마이그레이션이 자동으로 적용됩니다.

### 대시보드 실행

별도 터미널에서 실행합니다.

```bash
cd dashboard
npm ci
npm run dev
```

브라우저에서 `http://localhost:5173`을 엽니다. 대시보드 사용자 인증은 이번 과제 범위 밖이므로 신뢰할 수 있는 로컬 시연 환경에서 사용합니다.

### 장비별 Agent 실행

프로젝트 루트의 별도 터미널에서 실행합니다.

```bash
uv run --project agent python agent/run_agents.py --root T_drive
```

실행기는 시작 시 `T_drive/` 바로 아래의 장비 폴더마다 Agent를 실행합니다. 실행 중 새로 추가한 장비 폴더는 재시작 시 반영되며, 기존 장비 내부의 새 폴더와 파일은 계속 감시합니다. 장비별 로컬 상태는 `.agent-state/devices/<장비명>/`에 보관됩니다.

기본 시연 환경에는 `eqA`~`eqD`의 서로 다른 인증 키가 등록돼 있습니다. 인증 키가 없는 장비는 건너뛰며 다른 장비는 계속 실행합니다. 장비를 추가하거나 키를 바꾸려면 서버와 Agent 실행 환경의 `AGENT_CREDENTIALS`에 **기존 장비를 포함한 전체 장비 ID·키 목록**을 같은 JSON 객체로 설정하고 서버와 Agent를 다시 시작합니다. 기본 키는 로컬 시연용입니다.

### 시연

서버·대시보드·Agent를 실행하고, 초기 수집이 끝난 뒤 프로젝트 루트의 별도 터미널에서 실행합니다.

```bash
python3 scripts/demo_scenario.py
```

출력된 대시보드 경로를 열고 Enter를 눌러 파일 생성 → 두 차례 수정 → 삭제를 진행합니다. 각 단계는 서버 반영을 확인한 뒤 다음 입력을 기다립니다. 마지막에 대시보드에서 이전 버전을 선택해 롤백하고 활성 버전과 롤백 이력을 확인합니다.

다른 시연·검증 스크립트:

```bash
python3 scripts/demo_file_changes.py     # 여러 파일과 폴더 변경
python3 scripts/demo_stress.py           # 빠른 파일 변경 부하
python3 scripts/verify_file_formats.py   # 대표 확장자의 이력·롤백·바이트 확인
```

### 시연 데이터 초기화

같은 샘플과 빈 서버 이력으로 다시 시작할 때만 사용합니다. **기존 `T_drive/`, Agent 로컬 상태와 미전송 사본, 현재 Compose 프로젝트의 DB·서버 보존 파일이 삭제됩니다.** 보존할 데이터가 있다면 먼저 백업하세요.

1. 실행 중인 모든 Agent를 `Ctrl+C`로 종료합니다.
2. 프로젝트 루트에서 다음 명령을 순서대로 실행합니다. 명령이 실패하면 다음 단계로 넘어가지 말고 원인을 확인합니다.

```bash
docker compose down -v
rm -rf -- T_drive .agent-state
cp -a fixtures/T_drive T_drive
docker compose up -d --build
```

## 시스템 구성

```text
장비 PC / T_drive/eqA~eqD
  Agent: 감시·사본 확보 ── HTTP 요청 ──▶ Django ◀── HTTP 조회·롤백 ── 웹 대시보드
  Agent: 완료 상태 조회 ◀─ HTTP 응답 ─── Django

Data Server
  Django ── 작업 메시지 ──▶ Redis ──▶ Celery Worker
    │                                    │
    ├──────────▶ PostgreSQL ◀────────────┤
    │           작업 상태·버전 정보·이력   │
    └──────────▶ 공유 볼륨 /data ◀────────┘
                incoming/ · versions/
```

Django는 수신 파일을 `/data/incoming/`에 저장하고 Redis에 파일 처리 작업 ID가 담긴 Celery 메시지를 등록합니다. Worker는 공유 볼륨에서 파일을 읽어 보관하고 PostgreSQL에 버전·이력과 작업 완료 상태를 기록합니다. `incoming/`과 `versions/`는 같은 Docker `server_data` 볼륨의 디렉터리입니다.

**서버 저장 완료**는 파일을 최종 보관하거나 온전한 기존 버전을 재사용하고 버전·변경 이력을 DB에 기록한 상태입니다. HTTP 응답이나 큐 등록만으로는 완료가 아닙니다. Agent는 작업 상태를 조회해 완료를 확인한 뒤 사본을 정리합니다.

## 기술 스택

| 구성 요소 | 기술 | 역할 |
| --- | --- | --- |
| Agent | Python, watchdog | 장비 파일 감시·확보·전송 |
| Data Server | Python, Django | Agent 인증·파일 수신·조회 API |
| 비동기 처리 | Celery, Redis | 작업 전달·파일 저장·이력 기록 |
| 저장 | PostgreSQL, Docker 공유 볼륨 | 작업 상태·이력 및 파일 내용 보관 |
| 대시보드 | React, TypeScript, Vite | 파일·이력 조회, 롤백, 상태 표시 |
| 실행 환경 | Docker Compose | 서버 구성 요소 실행 |

## 검증과 한계

2026-12-14 WSL2 격리 환경에서 Agent 자동 테스트 51개, PostgreSQL 서버 자동 테스트 61개, 대시보드 단위 테스트 14개와 실제 Agent·Chromium 브라우저 테스트 6개가 통과했습니다. 네 장비의 경로와 대표 확장자 27종·확장자 없는 파일의 이력·바이트·롤백도 확인했습니다. 시험 조건과 결과는 [QA 체크리스트](docs/sdd/qa-checklist.md)를 참고하세요.

- CSV·TXT·TMP를 포함해 확장자별 별도 처리 대신 파일 전체를 확보합니다. 읽기 전에 덮어써지거나 삭제되어 확보하지 못한 중간 내용은 복원할 수 없습니다.
- Agent는 15초마다 상태를 보고하고 대시보드는 10초마다 조회합니다. 서버는 45초 동안 보고가 없으면 연결을 확인할 수 없는 상태로 판단합니다.
- 격리 환경의 1GiB 전송은 성공했고 보존 바이트도 일치했지만, Agent 메모리 표본 최고치는 약 2,085MiB였습니다. 현재 multipart 전송은 대용량 스트리밍 방식이 아닙니다.
- 파일별 확보 실패의 상세 화면과 대시보드 페이지네이션은 구현하지 않았습니다. macOS, 실제 장비 100대 환경과 모든 장애 조합은 검증하지 않았습니다.

추가 개선 후보는 [시간 제약으로 미룬 사항](docs/sdd/deferred-improvements.md)에 정리했습니다.

## 디렉터리와 문서

- `agent/`: 장비 Agent와 테스트
- `server/`: Django Data Server, Celery 작업과 테스트
- `dashboard/`: 웹 대시보드와 브라우저 테스트
- `infra/`: PostgreSQL·Redis 설정
- `scripts/`: 시연·검증 스크립트
- `fixtures/T_drive/`: 보존하는 원본 샘플
- `T_drive/`: 실행·시연용 복사본

과제 및 설계 문서:

- [원본 과제 명세](docs/references/ASSIGNMENT.md) · [과제 요구사항 해석](docs/assignment-interpretation.md)
- [과제 목표와 시연](docs/project-goals.md) · [요구사항](docs/sdd/requirements.md)
- [시스템 설계](docs/sdd/design.md) · [시스템 동작 흐름](docs/sdd/system-flows.md) · [프로젝트 용어](docs/terminology.md)
- [QA 체크리스트](docs/sdd/qa-checklist.md) · [운영 환경 및 부하 가정](docs/operating-environment.md) · [미룬 개선 사항](docs/sdd/deferred-improvements.md)
