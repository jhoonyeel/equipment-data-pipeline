# Equipment Data Pipeline

측정 장비에서 생성·변경·삭제되는 파일을 중앙 서버에 수집하고, 버전 이력과 롤백을 관리하기 위한 사전 과제 프로젝트입니다. 장비의 제한된 저장 공간과 서버에서 장비 PC로 직접 접속할 수 없는 환경을 고려합니다.

> 현재 시나리오와 설계를 정리하는 단계입니다. Agent, Data Server, 대시보드는 아직 구현되지 않았으며 실행 및 검증 방법은 구현 후 추가합니다.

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
dashboard/              웹 대시보드
docs/                   명세, 도메인 맥락 및 설계 문서
fixtures/T_drive/       원본 샘플 데이터
```

Agent, 서버와 대시보드 디렉토리는 현재 구현 전 단계입니다.
Git은 빈 디렉토리를 추적하지 않으므로 구현 파일이 추가되기 전에는 클론한 저장소에 이 디렉토리들이 나타나지 않을 수 있습니다. 빈 샘플 디렉토리도 마찬가지입니다.

## 문서

- [원본 과제 명세](docs/references/ASSIGNMENT.md)
- [도메인 맥락](docs/domain-context.md)
- [수집·관리 시나리오 초안](docs/scenarios.md)
- [요구사항 초안](docs/requirements.md)
- [검증 시나리오 초안](docs/verification-scenarios.md)
- [설계 결정과 논의 기록](docs/design-decisions.md)
- [작업 지침](AGENTS.md)

## 작업 관리

작업 단위는 GitHub Issue로 정리하고, 변경 사항과 검증 결과는 Pull Request에 기록합니다. 저장소의 이슈·PR 템플릿을 사용하되 작은 문서 수정은 필요한 항목만 작성합니다.
