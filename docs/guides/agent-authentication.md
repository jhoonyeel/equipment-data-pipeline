# Agent 인증

서버는 장비 ID별 키를 보유하고 Agent의 모든 요청에서 `X-Equipment-Id`와 `X-Agent-Key`를 확인한다. 다른 장비의 작업 조회·수정이나 복구 정보 접근은 거부한다. 인증에 실패하면 Agent는 해당 자동 전송을 중단하고 미완료 사본을 보존한다. 키를 바로잡은 뒤 Agent를 재시작해 남은 작업을 전송한다.

## 등록과 실행

Compose 기본 설정과 일괄 실행기는 로컬 시연을 위한 `eqA`~`eqD`의 서로 다른 키를 사용한다. 일괄 실행 시 `AGENT_CREDENTIALS`에 모든 장비의 키를 지정하면 서버와 같은 설정을 사용한다. 다른 장비를 사용하거나 키를 교체하려면 서버 실행 환경의 `AGENT_CREDENTIALS`에 장비 ID와 키를 JSON 객체로 지정하고 서버 컨테이너를 재생성한다. 장비마다 서로 다른 키가 필요하다. 아래 값은 형식 예시이며 실제 키로 사용하지 않는다.

```bash
# 각 장비의 키는 python -c 'import secrets; print(secrets.token_urlsafe(32))'로 생성한다.
export AGENT_CREDENTIALS='{"eqA":"example-key-a", "eqB":"example-key-b"}'
docker compose up -d --force-recreate server
# 해당 장비에 등록한 키를 Agent 실행 환경에 설정한다.
export AGENT_API_KEY='example-key-a'
uv run --project agent python agent/agent.py --root T_drive/eqA --equipment eqA --watch
```

일괄 실행기는 키가 없는 장비를 터미널에 표시하고 건너뛰며, 키가 있는 다른 장비는 실행한다. 시작할 장비가 없으면 종료한다. 위 예시에서 다른 장비 폴더도 존재하면 그 장비의 키도 추가한 뒤 `uv run --project agent python agent/run_agents.py --root T_drive`로 실행한다.

키를 교체하려면 해당 장비의 값을 새 키로 바꾼 뒤 서버를 재생성하고 Agent에도 새 키를 설정한다. 폐기하려면 객체에서 해당 장비를 삭제한다. 빈 객체 `{}`는 모든 Agent를 거부한다. 설정을 생략한 일반 서버는 요청을 거부하며 Compose에서만 시연용 기본 키를 제공한다. 환경 변수와 키는 비밀로 관리한다. HTTPS가 없는 현재 HTTP 연결은 키와 데이터가 평문으로 전송되므로 신뢰할 수 없는 네트워크에서 사용하려면 전송 암호화가 필요하다.
