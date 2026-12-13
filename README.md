# Equipment Data Pipeline

측정 장비에서 생성·변경·삭제되는 파일을 중앙 서버에 수집하고, 버전 이력과 롤백을 관리하기 위한 사전 과제 프로젝트입니다. 장비의 제한된 저장 공간과 서버에서 장비 PC로 직접 접속할 수 없는 환경을 고려합니다.

> 현재 파일 하나를 수동으로 전송하는 최소 수집 흐름을 구현 중입니다. 자동 감시, 롤백, 대시보드와 장애 복구는 아직 구현되지 않았습니다.

## 구성과 목표

```text
T_drive/eqA~eqD → 장비별 Agent → Data Server → Message Broker → Celery Worker
                                      │                         │
                                      └──── DB · 파일 스토리지 ──┘
                                      │
                                      └──── 웹 대시보드
```

- **Agent:** 장비별 파일 변경을 감지하고 인증된 HTTP 요청으로 서버에 전송합니다.
- **Data Server:** 요청을 인증·접수하고 Celery를 통해 파일 저장과 이력 기록을 처리합니다.
- **대시보드:** 장비별 디렉토리와 버전 이력을 조회하고, 서버의 버전 롤백과 Agent 상태 확인을 지원합니다.

Python Agent, Django 서버와 Celery는 과제에서 지정한 기술입니다. 대시보드는 React·TypeScript·Vite, 데이터베이스는 PostgreSQL, 메시지 브로커는 Redis를 사용하고 Docker Compose로 구성 요소를 실행할 계획입니다. 아직 구현하거나 검증하지 않았습니다. LIMS 연동은 과제 범위 밖입니다.

## 과제 환경

제공된 `T_drive/`를 가상 T: 드라이브로 사용하며, `eqA`~`eqD`를 각각 하나의 Agent 인스턴스가 감시하는 방향으로 설계합니다. Agent는 중간 수집 계층 없이 서버에 직접 요청합니다.

- `fixtures/T_drive/`: 보존할 원본 샘플 데이터
- `T_drive/`: 원본을 복사해 실행·시연에 사용할 데이터. Git 추적에서 제외됩니다.

수집 시 서버의 요청 접수와 실제 저장 완료를 구분합니다. 장비에서 파일이 삭제되어도 서버의 과거 버전과 이력은 보존하며, 대시보드의 롤백은 장비 원본이 아닌 서버의 활성 버전을 변경하는 방향입니다. 세부 사항은 [설계 결정 기록](docs/design-decisions.md)을 참고하세요.

## 디렉토리

```text
agent/                  장비 데이터 수집 Agent
server/                 Data Server 및 비동기 처리
infra/                  PostgreSQL·Redis 실행 설정
dashboard/              웹 대시보드
docs/                   명세, 도메인 맥락 및 설계 문서
fixtures/T_drive/       원본 샘플 데이터
```

Agent와 서버에는 최소 수집 흐름이 있으며, 대시보드는 아직 구현 전입니다.
Git은 빈 디렉토리를 추적하지 않으므로 구현 파일이 추가되기 전에는 클론한 저장소에 이 디렉토리들이 나타나지 않을 수 있습니다. 빈 샘플 디렉토리도 마찬가지입니다.

## 문서

- [문서 안내와 관리 기준](docs/document-guide.md): 문서별 역할과 내용을 기록할 위치
- [시스템 구성과 흐름](docs/architecture.md)
- [원본 과제 명세](docs/references/ASSIGNMENT.md)
- [도메인 맥락](docs/domain-context.md)
- [운영 환경 및 부하 설계 가정](docs/operating-environment.md): 검증되지 않은 시나리오와 검토 기준
- [수집·관리 시나리오 초안](docs/scenarios.md)
- [요구사항 초안](docs/requirements.md)
- [검증 시나리오 초안](docs/verification-scenarios.md)
- [설계 결정과 논의 기록](docs/design-decisions.md)
- [시스템 설계](docs/design.md)
- [수집 예외·복구 정책](docs/failure-recovery-policy.md)
- [수집 예외·복구 검증 시나리오](docs/failure-recovery-scenarios.md)
- [파일 수집의 역할과 자원 사용](docs/collection-processing.md)
- [프로젝트 용어 메모](docs/terminology.md)
- [작업 지침](AGENTS.md)

## 최소 수집 흐름 실행

Docker Compose와 uv가 필요합니다. Agent와 서버는 각각 `pyproject.toml`과 `uv.lock`으로 의존성을 관리합니다.

VS Code에서 서버 코드의 Django import를 확인하려면 프로젝트 루트에서 `uv sync --project server`로 로컬 가상환경을 만든 뒤, Python 인터프리터로 `server/.venv/bin/python`을 선택합니다. Agent 코드를 작업할 때는 `uv sync --project agent`로 환경을 만들고 `agent/.venv/bin/python`을 선택할 수 있습니다. Docker 컨테이너와 VS Code의 로컬 가상환경은 별개입니다.

```bash
cp -a fixtures/T_drive ./T_drive  # 실행용 복사본이 아직 없을 때만
docker compose up -d --build
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --file measurement_20261208.csv
```

Agent는 작업 ID와 서버 상태를 출력하고, 서버가 저장 완료를 확인하면 로컬 사본을 정리합니다. 실행용 테스트 키는 기본값 `local-agent-key`이며, 변경하려면 Compose와 Agent 양쪽에 같은 `AGENT_API_KEY` 환경 변수를 설정합니다. 기본값은 로컬 시연에만 사용합니다. Agent 상태는 `.agent-state/`에 보관됩니다. 실패로 사본이 남은 경우 출력된 작업 ID를 `--file` 대신 `--resume <작업 ID>`에 지정할 수 있습니다. 수신 중단의 자동 복구는 아직 구현되지 않았으며 큐 장애 복구도 일부 상황만 검증했습니다.

Agent 테스트는 `cd agent`로 이동한 뒤 `uv run python -m unittest discover -s tests`로 실행합니다. 서버 테스트는 Compose의 DB를 실행한 뒤 프로젝트 루트에서 `docker compose run --rm server python manage.py test ingestion`으로 실행합니다.

서버와 Worker는 일반 사용자로 실행합니다. 공유 파일 볼륨의 권한은 `data-init` 서비스가 실행 전에 맞춥니다. PostgreSQL 연결에는 비밀번호 인증을 사용하고 Redis도 로컬 개발용 비밀번호를 사용합니다. Compose의 기본 계정과 비밀번호는 개발·시연용이며 운영 환경의 설정이 아닙니다. Redis는 주기적 스냅샷으로 설정되어 있으나 모든 메시지의 영속성을 보장하지 않으며 서버 DB 기준의 작업 재등록도 일부 상황만 검증했습니다.

Celery 스케줄러는 기본 1시간마다 서버 임시 수신 파일을 확인합니다. DB에서 `complete`인 작업 중 임시 파일의 마지막 수정 시각이 1시간 이상 지난 파일만 정리하며, 처리 중·실패한 작업의 파일과 최종 버전은 건드리지 않습니다. 확인 주기와 파일의 최소 경과 시간은 각각 `TEMP_CLEANUP_INTERVAL_SECONDS`, `TEMP_CLEANUP_MIN_AGE_SECONDS` 환경 변수로 초 단위 설정할 수 있습니다. 이 시간은 파일 수정 시각 기준이며 작업의 완료 후 경과 시간이 아닙니다. DB에 작업 기록이 없는 파일의 정리는 포함하지 않습니다.

현재 1시간 설정은 개발용 임시값입니다. 구현 마지막 단계에서 측정 가능한 수집량과 파일 크기, 처리 지연, 저장 공간 및 장애 상황을 고려해 조정할 계획입니다. Worker의 최종 파일 저장이 실패하고 서버 임시 파일이 남아 있으면 같은 작업을 기본 30초 간격으로 재시도합니다. `STORAGE_RETRY_DELAY_SECONDS`로 간격을 조정할 수 있으며 개발용 임시값입니다. 서버 임시 파일 부재 시 같은 작업을 재전송하는 경로가 있으나 DB·Broker 장애와 수신 파일 유실의 모든 경우가 검증된 것은 아닙니다.

중단·실패한 시도가 남긴 파일도 스케줄러가 정리합니다. 기본 1시간마다 확인하며, 최종 버전이 참조하거나 현재 작업이 사용 중인 파일은 보존하고 파일 수정 후 1시간이 지난 미참조 시도 파일만 삭제합니다. DB에 작업 기록이 없는 파일은 삭제하지 않습니다. `ATTEMPT_CLEANUP_INTERVAL_SECONDS`와 `ATTEMPT_CLEANUP_MIN_AGE_SECONDS`로 주기와 유예 시간을 변경할 수 있으며 기본값은 개발용입니다.

PostgreSQL은 UTF-8 인코딩으로 한글과 영어를 저장할 수 있습니다. 현재 Alpine 이미지의 초기화 과정에서 시스템 로케일 경고가 나타날 수 있으며, 한국어 정렬 규칙은 별도로 검증하지 않았습니다. 기존 DB 볼륨을 지우거나 로케일을 변경하지 않습니다.

이 실행은 단일 파일의 성공 흐름만 확인합니다. 반복 변경의 순서 보장과 일부 복구 경로는 구현했으나 전체 상황은 미검증입니다. 자동 감시, 삭제·롤백, 초기 수집, 대시보드, 수신 중단 복구와 사본 용량 제한은 후속 작업입니다. 현재 API는 초기 파일 수집 이력만 기록하며 파일 버전 조회 UI는 없습니다.

같은 장비의 같은 상대 경로에서 이미 저장된 내용과 SHA-256 해시가 같은 새 작업이 들어오면 기존 파일 버전을 재사용하고 각 작업의 이력은 남깁니다. 서로 다른 장비나 경로는 별도 파일로 취급합니다.

서버는 같은 파일의 순서 번호가 연속되는 작업만 반영하고 마지막으로 반영한 버전을 활성 버전으로 기록합니다. 앞선 번호가 없으면 이후 작업은 `ready`로 대기하며 Agent는 로컬 사본을 재전송하거나 사본이 없음을 서버에 알립니다. 서버에 처리 가능한 이전 내용이 없으면 건너뛴 순서를 기록한 뒤 다음 작업을 처리합니다.

스케줄러는 `JOB_RECOVERY_INTERVAL_SECONDS`(기본 30초)마다 준비·재시도 작업을 다시 등록하고, 진행 갱신이 `JOB_STALE_SECONDS`(기본 300초) 동안 없는 처리 시도의 권한을 회수해 재시도합니다. 진행 갱신 간격은 `JOB_PROGRESS_INTERVAL_SECONDS`(기본 5초), 후속 작업이 대기할 때 저장 실패 재시도 기준은 `JOB_RETRY_LIMIT_WITH_SUCCESSOR`(기본 2회)입니다. 개발용 값이며 실제 환경에서 측정해 조정해야 합니다. 자동 감시·삭제·롤백, 중단된 수신과 Agent 재시작 자동 복구는 아직 처리하지 않습니다. 과제 검증은 새 DB에서 시작하며 이전 실행 기록의 이전·호환 복구는 범위에서 제외합니다.

이 과제는 새 DB를 기준으로 합니다. 수집 앱의 마이그레이션을 현재 모델 기준의 초기 파일 하나로 정리했으므로 이전 마이그레이션으로 생성한 DB와는 호환되지 않습니다. 기존 데이터를 자동으로 초기화하거나 이전하지 않으며, 기존 DB에 새 마이그레이션을 임의로 적용 완료 처리해서는 안 됩니다.

## 작업 관리

작업 단위는 GitHub Issue로 정리하고, 변경 사항과 검증 결과는 Pull Request에 기록합니다. 저장소의 이슈·PR 템플릿을 사용하되 작은 문서 수정은 필요한 항목만 작성합니다.
