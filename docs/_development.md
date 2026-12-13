# 개발·실행 안내

> 임시 문서: 현재 개발 단계의 실행·설정 정보를 보관한다.

이 문서는 서버·Agent·대시보드 실행, 개발 환경, 테스트와 로컬 설정을 설명한다. 재시도·복구 정책은 [수집 예외·복구 정책](sdd/failure-recovery-policy.md)을 참고한다.

## 개발 환경

Docker Compose와 uv가 필요합니다. Agent와 서버는 각각 `pyproject.toml`과 `uv.lock`으로 의존성을 관리합니다.

VS Code에서 서버 코드의 Django import를 확인하려면 프로젝트 루트에서 `uv sync --project server`로 로컬 가상환경을 만든 뒤 Python 인터프리터로 `server/.venv/bin/python`을 선택합니다. Agent 코드를 작업할 때는 `uv sync --project agent`로 환경을 만들고 `agent/.venv/bin/python`을 선택할 수 있습니다. Docker 컨테이너와 VS Code의 로컬 가상환경은 별개입니다.

## 서버 실행과 설정

프로젝트 루트에서 실행합니다.

```bash
cp -a fixtures/T_drive ./T_drive  # 실행용 복사본이 아직 없을 때만
docker compose up -d --build
```

서버와 Worker는 일반 사용자로 실행하며, 공유 파일 볼륨의 권한은 `data-init` 서비스가 실행 전에 맞춥니다. PostgreSQL과 Redis는 비밀번호 인증을 사용합니다. Compose의 기본 계정과 비밀번호는 개발·시연용입니다. Redis는 주기적 스냅샷으로 설정되어 있으나 모든 메시지의 영속성을 보장하지 않으며, 서버 DB 기준의 작업 재등록도 일부 상황만 검증했습니다.

PostgreSQL은 UTF-8로 한글과 영어를 저장합니다. Alpine 초기화 시 시스템 로케일 경고가 나타날 수 있으며 한국어 정렬 규칙은 검증하지 않았습니다. 이 과제는 새 DB를 기준으로 하며 기존 데이터를 자동으로 초기화하거나 이전하지 않습니다.

## Agent 실행과 설정

Compose는 로컬 시연용으로 `eqA`에만 `local-agent-key`를 등록합니다. 장비별 키 설정은 [Agent 인증](guides/agent-authentication.md)을 참고합니다.

### 실시간 감시와 초기 수집

```bash
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --watch
```

Agent는 남은 작업을 복구하면서 감시와 초기 수집을 시작합니다. `Ctrl+C`로 중지하며, `--watch` 대신 `--resume-pending`을 사용하면 남은 작업만 재시도합니다.

### 단일 파일 수동 수집

```bash
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --file measurement_20261208.csv
```

Agent는 작업 ID와 서버 상태를 출력하고, 서버 저장 완료를 확인하면 로컬 사본을 정리합니다. 실패로 사본이 남은 경우 출력된 작업 ID를 `--file` 대신 `--resume <작업 ID>`에 지정해 재시도할 수 있습니다.

### 로컬 상태와 재시도

Agent 상태는 `.agent-state/`의 SQLite 파일에 보관됩니다. 읽기 실패와 사본 제거 내역도 여기에 기록합니다. 기본 사본 한도와 최소 여유 공간은 각각 파일 시스템 전체 용량의 10%이며 `AGENT_SPOOL_PERCENT`, `AGENT_MIN_FREE_PERCENT`로 조정합니다. 사본 잠금은 Linux·macOS의 `fcntl`을 사용합니다. 한도보다 큰 파일의 처리 정책은 이슈 #14에서 다룹니다.

감시 중 읽기에 실패한 파일은 기본 30초 후 다시 수집 대기열에 넣으며, `READ_RETRY_INTERVAL_SECONDS`로 간격을 조정할 수 있습니다. Agent 상태 DB가 없거나 손상됐다면 서버 연결 전에도 사본을 확보하고, 연결 후 서버 기준으로 순서를 배정해 전송합니다.

수집 순서·재시도·수신 중단 복구의 정책과 구현 범위는 [수집 예외·복구 정책](sdd/failure-recovery-policy.md), 동일 내용의 버전 재사용은 [설계 결정 기록](sdd/design-decisions.md#변경-이력과-파일-버전)을 참고합니다.

## Agent와 서버 테스트

```bash
cd agent
uv run python -m unittest discover -s tests
```

서버 테스트는 Compose의 DB를 실행한 뒤 프로젝트 루트에서 실행합니다.

```bash
docker compose run --rm server python manage.py test ingestion
```

## 대시보드

서버와 Worker를 `docker compose up -d --build`로 실행한 뒤 `cd dashboard && npm ci && npm run dev`로 브라우저에서 `http://localhost:5173`에 접속한다. 로컬 계정은 `operator` / `local-dashboard-password`이며 `DASHBOARD_PASSWORD`로 변경한다. 운영 환경에서는 `DJANGO_SECRET_KEY`를 변경하고 HTTPS를 적용한 뒤 `DASHBOARD_COOKIE_SECURE=true`로 설정한다. 테스트는 `npm test`, 정적 검사는 `npm run lint`, 포맷 확인은 `npm run format:check`, 빌드는 `npm run build`다. Agent의 상태 보고는 15초 간격이며 45초 동안 보고가 없으면 연결이 확인되지 않은 것으로 표시한다.

## 대시보드 E2E 검증

아래 명령은 기존 개발 데이터와 분리된 `dashboard-e2e` Compose 프로젝트를 사용한다. Agent 의존성과 Playwright Chromium이 필요하다.

```bash
uv sync --project agent
cd dashboard
npm ci
npx playwright install chromium
docker compose -p dashboard-e2e -f ../compose.yaml -f compose.e2e.yaml up -d --build
npm run test:e2e
docker compose -p dashboard-e2e -f ../compose.yaml -f compose.e2e.yaml down -v
```

테스트는 임시 장비 디렉터리에서 Agent를 실행하고 실제 서버·Worker와 브라우저를 연결한다. 마지막 명령은 이 테스트 프로젝트의 컨테이너와 볼륨만 삭제한다. Linux에서 Chromium 실행 라이브러리가 없으면 Playwright의 시스템 의존성 설치가 필요하다.

## 파일 변경 시나리오

서버·Worker와 대시보드를 실행하고 별도 터미널에서 장비 Agent를 먼저 시작한다.

```bash
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --watch
```

각 스크립트는 다른 터미널에서 실행하며, 실행마다 `T_drive/eqA/live-demo/`에 고유 디렉터리를 만든다. 대시보드에서 출력된 경로를 연다. 원본 `fixtures/`는 사용하지 않는다.

### 일반 시연

```bash
python3 scripts/demo_file_changes.py
# 원하는 경우 --interval 5 --repeat
```

CSV를 반복해서 덮어쓰고 TXT에 로그를 추가한다. 짧게 생성·삭제되는 TMP와 BIN·JSON·DAT, 한글 파일 이름, 폴더 생성과 이름 변경도 발생시킨다. 마지막에는 CSV를 삭제해 이력에서 이전 버전을 롤백할 수 있다. 기본 단계 간격은 15초이며 `--repeat`는 Ctrl+C까지 반복한다. 대시보드는 10초마다 갱신하므로 짧은 간격으로 발생한 모든 중간 상태가 화면에 표시되지는 않는다.

### 빠른 변경 부하

```bash
python3 scripts/demo_stress.py
# 예: python3 scripts/demo_stress.py --files 200 --rounds 20 --interval 0.001 --size 1024
```

기본값은 CSV·TXT·TMP·BIN 100개를 각각 10회, 파일당 1KB, 변경 간격 0.01초로 덮어쓴다. 파일 수·반복 횟수·간격·크기는 조정할 수 있다. 쓰기 횟수는 감지·저장 횟수가 아니며 빠른 변경의 중간 상태는 누락되거나 합쳐질 수 있다. 서버에 쌓인 작업과 저장량을 대시보드에서 확인한다.

### 대표 확장자 수집·롤백 검증

```bash
python3 scripts/verify_file_formats.py
# 필요할 때 OPERATOR_API_KEY 환경 변수를 서버의 운영자 키와 맞춘다.
```

CSV·TXT·TMP·BIN·JSON·이미지·압축 파일 등 대표 확장자 27종과 확장자 없는 파일을 생성·수정·삭제한다. 각 단계가 서버에 기록될 때까지 기다린 뒤 이전 버전을 실제로 롤백하고, 롤백 이력·활성 버전·저장된 원본 바이트와 장비 원본 미변경을 검증한다. 실패하거나 단계별 제한 시간(`--timeout`, 기본 120초)을 넘으면 오류를 출력하고 실패 코드로 종료한다. 파일 내용은 확장자별 실제 형식이 아닌 테스트용 텍스트·이진 바이트이며, 이 표본으로 모든 확장자나 실제 파일 형식 전체가 검증되는 것은 아니다. 다른 장비를 사용한다면 `--root`, `--equipment`, `--server`를 Agent 설정에 맞춘다.
