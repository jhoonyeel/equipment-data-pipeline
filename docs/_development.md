# 개발·실행 안내

> 임시 문서: 현재 개발 단계의 실행·설정 정보를 보관한다.

이 문서는 현재 수동 수집 실행, 개발 환경, 테스트와 로컬 설정을 설명한다. 재시도·복구 정책은 [수집 예외·복구 정책](sdd/failure-recovery-policy.md)을 참고한다.

## 최소 수집 흐름 실행

Docker Compose와 uv가 필요합니다. Agent와 서버는 각각 `pyproject.toml`과 `uv.lock`으로 의존성을 관리합니다.

VS Code에서 서버 코드의 Django import를 확인하려면 프로젝트 루트에서 `uv sync --project server`로 로컬 가상환경을 만든 뒤, Python 인터프리터로 `server/.venv/bin/python`을 선택합니다. Agent 코드를 작업할 때는 `uv sync --project agent`로 환경을 만들고 `agent/.venv/bin/python`을 선택할 수 있습니다. Docker 컨테이너와 VS Code의 로컬 가상환경은 별개입니다.

```bash
cp -a fixtures/T_drive ./T_drive  # 실행용 복사본이 아직 없을 때만
docker compose up -d --build
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --file measurement_20261208.csv
```

Agent는 작업 ID와 서버 상태를 출력하고, 서버가 저장 완료를 확인하면 로컬 사본을 정리합니다. Compose는 로컬 시연용으로 `eqA`에만 `local-agent-key`를 등록합니다. 실제 설정과 장비별 키 교체는 [Agent 인증](guides/agent-authentication.md)을 참고합니다. Agent 상태는 `.agent-state/`에 보관됩니다. 실패로 사본이 남은 경우 출력된 작업 ID를 `--file` 대신 `--resume <작업 ID>`에 지정할 수 있습니다. 수신 중단의 자동 복구는 아직 구현되지 않았으며 큐 장애 복구도 일부 상황만 검증했습니다.

Agent 테스트는 `cd agent`로 이동한 뒤 `uv run python -m unittest discover -s tests`로 실행합니다. 서버 테스트는 Compose의 DB를 실행한 뒤 프로젝트 루트에서 `docker compose run --rm server python manage.py test ingestion`으로 실행합니다.

장비 폴더 하나의 감시와 초기 수집은 다음 명령으로 시작합니다. 감시 중지에는 `Ctrl+C`를 사용합니다.

```bash
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --watch
```

Agent는 남은 작업을 복구하면서 감시를 시작합니다. `--watch` 대신 `--resume-pending`을 사용하면 남은 작업만 재시도합니다. 읽기 실패와 사본 제거 내역은 Agent의 SQLite 상태 파일에 기록됩니다. 기본 사본 한도와 최소 여유 공간은 각각 파일 시스템 전체 용량의 10%이며 `AGENT_SPOOL_PERCENT`, `AGENT_MIN_FREE_PERCENT`로 조정합니다. 현재 사본 잠금은 Linux·macOS의 `fcntl`을 사용합니다. 한도보다 큰 파일의 최종 처리 정책은 이슈 #14에서 다룹니다.

감시 중 읽기에 실패한 파일은 기본 30초 후 다시 수집 대기열에 넣습니다. `READ_RETRY_INTERVAL_SECONDS`로 간격을 조정할 수 있습니다. Agent 상태 DB가 없거나 손상됐다면 서버 연결 전에도 사본을 확보하고, 연결 후 서버 기준으로 순서를 배정해 전송합니다.

서버와 Worker는 일반 사용자로 실행합니다. 공유 파일 볼륨의 권한은 `data-init` 서비스가 실행 전에 맞춥니다. PostgreSQL 연결에는 비밀번호 인증을 사용하고 Redis도 로컬 개발용 비밀번호를 사용합니다. Compose의 기본 계정과 비밀번호는 개발·시연용이며 운영 환경의 설정이 아닙니다. Redis는 주기적 스냅샷으로 설정되어 있으나 모든 메시지의 영속성을 보장하지 않으며 서버 DB 기준의 작업 재등록도 일부 상황만 검증했습니다.

수집 순서·재시도·시도 파일 정리의 정책과 구현 범위는 [수집 예외·복구 정책](sdd/failure-recovery-policy.md), 동일 내용의 버전 재사용은 [설계 결정 기록](sdd/design-decisions.md#변경-이력과-파일-버전)을 참고한다.

PostgreSQL은 UTF-8로 한글과 영어를 저장한다. Alpine 초기화 시 시스템 로케일 경고가 나타날 수 있으며 한국어 정렬 규칙은 검증하지 않았다.

이 과제는 새 DB를 기준으로 합니다. 수집 앱의 마이그레이션을 현재 모델 기준의 초기 파일 하나로 정리했으므로 이전 마이그레이션으로 생성한 DB와는 호환되지 않습니다. 기존 데이터를 자동으로 초기화하거나 이전하지 않으며, 기존 DB에 새 마이그레이션을 임의로 적용 완료 처리해서는 안 됩니다.
