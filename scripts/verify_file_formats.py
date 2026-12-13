#!/usr/bin/env python3
"""대표 확장자의 수집·이력·서버 롤백과 파일 바이트를 검증한다."""

import argparse
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from demo_common import DEFAULT_ROOT, create_run_directory, positive_int

# 확장자뿐 아니라 대문자·확장자 없음과 이진 바이트를 포함한다.
EXTENSIONS = (
    'csv', 'txt', 'tmp', 'bin', 'json', 'xml', 'yaml', 'yml', 'log', 'tsv',
    'dat', 'raw', 'ini', 'conf', 'pdf', 'png', 'jpg', 'tif', 'h5', 'zip',
    'gz', 'npy', 'xlsx', 'parquet', 'sqlite', 'unknown', 'CSV', '',
)


def request(server: str, key: str, path: str, body: dict | None = None, *, raw: bool = False) -> dict | bytes:
    data = json.dumps(body).encode() if body is not None else None
    headers = {'X-Operator-Key': key}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    with urlopen(Request(server + path, data=data, headers=headers), timeout=10) as response:
        payload = response.read()
        if not raw and response.headers.get_content_type() == 'application/json':
            return json.loads(payload)
        return payload


def wait_for_phase(server: str, key: str, equipment: str, expected: dict, phase: str, timeout: int) -> dict:
    deadline = time.monotonic() + timeout
    pending = set(expected)
    results = {}
    while pending and time.monotonic() < deadline:
        listing = request(server, key, f'/api/files/?equipment={quote(equipment, safe="")}')
        by_path = {item['path']: item for item in listing['files']}
        for relative in list(pending):
            file = by_path.get(relative)
            if not file:
                continue
            detail = request(server, key, f"/api/files/{file['id']}/")
            hashes = {version['sha256'] for version in detail['versions'] if version['available']}
            kinds = {event['kind'] for event in detail['events']}
            initial, modified = expected[relative]
            if phase == 'created':
                ready = initial in hashes and 'created' in kinds
            elif phase == 'modified':
                ready = {initial, modified} <= hashes and 'modified' in kinds
            else:
                ready = file['active_version_id'] is None and {initial, modified} <= hashes and {'created', 'modified', 'deleted'} <= kinds
            if ready:
                pending.remove(relative)
                results[relative] = detail
        if pending:
            time.sleep(1)
    if pending:
        sample = ', '.join(sorted(pending)[:8])
        raise RuntimeError(f'{phase} 단계 시간 초과: {len(pending)}개 미확인 ({sample})')
    print(f'{phase}: {len(results)}개 확인', flush=True)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description='대표 확장자의 수집과 롤백 자동 검증')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='Agent 감시 장비 디렉터리')
    parser.add_argument('--equipment', default='eqA', help='서버에 등록된 장비 ID')
    parser.add_argument('--server', default='http://127.0.0.1:8000', help='Data Server 주소')
    parser.add_argument('--timeout', type=positive_int, default=120, help='각 수집 단계 제한 시간(초)')
    args = parser.parse_args()
    key = os.environ.get('OPERATOR_API_KEY', 'local-operator-key')
    server = args.server.rstrip('/')
    # 인증 오류를 파일 생성 전에 확인한다.
    try:
        request(server, key, f'/api/files/?equipment={quote(args.equipment, safe="")}')
        directory = create_run_directory(args.root, 'formats', parser)
        root = args.root.resolve()
        expected = {}
        paths = {}
        for index, extension in enumerate(EXTENSIONS):
            name = f'형식-{index:02d}' + (f'.{extension}' if extension else '')
            path = directory / name
            # 확장자별 포맷 파싱이 아닌 서로 다른 텍스트·이진 바이트 보존을 검증한다.
            initial = f'initial {index}\n'.encode() + bytes([0, 255, index])
            modified = f'modified {index}\n'.encode() + bytes([255, 0, index])
            relative = path.relative_to(root).as_posix()
            paths[relative] = (path, initial, modified)
            expected[relative] = (hashlib.sha256(initial).hexdigest(), hashlib.sha256(modified).hexdigest())
        print(f'검증 대상: {len(paths)}개. Agent가 해당 장비 디렉터리를 감시 중이어야 합니다.', flush=True)
        time.sleep(2)
        for path, initial, _ in paths.values():
            path.write_bytes(initial)
        wait_for_phase(server, key, args.equipment, expected, 'created', args.timeout)
        for path, _, modified in paths.values():
            path.write_bytes(modified)
        wait_for_phase(server, key, args.equipment, expected, 'modified', args.timeout)
        for path, _, _ in paths.values():
            path.unlink()
        details = wait_for_phase(server, key, args.equipment, expected, 'deleted', args.timeout)
        for relative, detail in details.items():
            version = next(v for v in detail['versions'] if v['sha256'] == expected[relative][0] and v['available'])
            file_id = detail['file']['id']
            result = request(server, key, f'/api/files/{file_id}/rollbacks/', {'request_id': str(uuid.uuid4()), 'version_id': version['id']})
            after = request(server, key, f'/api/files/{file_id}/')
            content = request(server, key, f"/api/files/{file_id}/versions/{version['id']}/content/", raw=True)
            if result['active_version_id'] != version['id'] or after['file']['active_version_id'] != version['id'] or not any(event['kind'] == 'rollback' and event['version_id'] == version['id'] for event in after['events']) or content != paths[relative][1] or paths[relative][0].exists():
                raise RuntimeError(f'롤백 또는 파일 내용 불일치: {relative}')
            print(f'롤백·내용 확인: {relative}', flush=True)
        print(f'성공: {len(paths)}개 확장자·이름의 생성·수정·삭제·롤백과 원본 바이트 확인', flush=True)
    except (HTTPError, URLError, OSError, ValueError, RuntimeError, TimeoutError) as exc:
        parser.exit(1, f'검증 실패: {exc}\n')


if __name__ == '__main__':
    main()
