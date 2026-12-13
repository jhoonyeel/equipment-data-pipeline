# 파일 이력·롤백 API

운영자는 서버에 수집된 파일과 버전·이력을 확인하고 서버의 활성 버전을 되돌릴 수 있다. Agent가 사용하는 키와 별개의 `X-Operator-Key`로 인증한다. Compose의 기본값 `local-operator-key`는 로컬 개발용이며 `OPERATOR_API_KEY`로 바꿀 수 있다. 사용자 로그인과 계정 관리는 대시보드 작업에서 다룬다.

## 조회

```bash
# 장비별 파일과 활성 버전
curl -H 'X-Operator-Key: local-operator-key' 'http://127.0.0.1:8000/api/files/?equipment=eqA'

# 파일 ID에 대한 버전과 생성·수정·삭제·롤백 이력
curl -H 'X-Operator-Key: local-operator-key' 'http://127.0.0.1:8000/api/files/1/'

# 해당 파일의 보존 버전 내용
curl -H 'X-Operator-Key: local-operator-key' 'http://127.0.0.1:8000/api/files/1/versions/1/content/' --output restored-file
```

숫자는 조회 결과의 파일 ID와 버전 ID로 바꾼다. 삭제된 파일도 조회되며 활성 버전 ID가 `null`이다. 버전별 `available`은 보존 경로에 파일이 있는지 나타낸다.

생성 이벤트는 감지했지만 파일이 읽기 전에 사라진 경우 생성·삭제 이력과 수집 실패를 기록한다. 내용을 확보하지 못했으므로 해당 생성 이력에 연결된 버전은 없다.

## 롤백

```bash
curl -X POST 'http://127.0.0.1:8000/api/files/1/rollbacks/' \
  -H 'X-Operator-Key: local-operator-key' \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"00000000-0000-4000-8000-000000000001","version_id":1}'
```

새 롤백에는 새 UUID `request_id`를 사용한다. 응답을 받지 못해 같은 요청 ID·파일·버전으로 재요청하면 기존 결과만 반환하고 다시 롤백하지 않는다. 같은 ID를 다른 내용으로 사용하면 `409`다. 다른 파일의 버전은 선택할 수 없으며, 파일을 읽을 수 없거나 SHA-256이 일치하지 않으면 롤백하지 않는다. 롤백은 서버 활성 버전과 롤백 이력만 변경한다. 장비 원본은 변경하지 않으며 새 버전을 만들지 않는다.

신규 수집·삭제와 롤백은 서버의 파일별 상태 잠금으로 순서를 정한다. 나중에 처리된 동작이 활성 상태에 반영되며, 롤백 후 새로 수집된 내용은 다시 활성 버전이 된다.
