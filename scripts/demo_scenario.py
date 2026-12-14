#!/usr/bin/env python3
"""대시보드와 함께 생성·수정·삭제·롤백을 단계별로 시연한다."""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen

from demo_common import DEFAULT_ROOT, create_run_directory


def get_json(server: str, path: str) -> dict:
    with urlopen(f'{server}{path}', timeout=5) as response:
        return json.load(response)


def wait_for(message: str, check, timeout: float):
    print(f'  서버 반영 확인 중: {message}', flush=True)
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (OSError, URLError, ValueError) as exc:
            last_error = exc
        time.sleep(1)
    detail = f' (마지막 오류: {last_error})' if last_error else ''
    raise TimeoutError(f'{timeout:g}초 안에 {message}을 확인하지 못했습니다.{detail}')


def file_detail(server: str, equipment: str, relative: str):
    data = get_json(server, f'/api/files/?equipment={quote(equipment, safe="")}')
    item = next((item for item in data['files'] if item['path'] == relative), None)
    return get_json(server, f'/api/files/{item["id"]}/') if item else None


def wait_content(server: str, equipment: str, relative: str, content: str, timeout: float):
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()

    def check():
        detail = file_detail(server, equipment, relative)
        if not detail:
            return None
        active = detail['file']['active_version_id']
        return detail if any(
            version['id'] == active and version['sha256'] == digest
            for version in detail['versions']
        ) else None

    return wait_for('파일 내용과 활성 버전', check, timeout)


def main() -> int:
    parser = argparse.ArgumentParser(description='대시보드에서 확인하는 단계별 파일 변경 시연')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='Agent가 감시하는 장비 디렉터리')
    parser.add_argument('--equipment', default='eqA', help='장비 ID (기본: eqA)')
    parser.add_argument('--server', default='http://127.0.0.1:8000', help='Data Server 주소')
    parser.add_argument('--timeout', type=float, default=60, help='각 단계 서버 반영 대기 시간(초)')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('대기 시간은 0보다 커야 합니다.')
    server = args.server.rstrip('/')
    try:
        statuses = get_json(server, '/api/dashboard/equipment/')['equipment']
    except (OSError, URLError, ValueError, KeyError) as exc:
        print(f'서버에 연결할 수 없습니다: {exc}', file=sys.stderr)
        return 1
    agent = next((item for item in statuses if item['equipment'] == args.equipment), None)
    if not agent or not agent['online']:
        print(f'{args.equipment} Agent의 최근 상태 보고가 없습니다. 서버와 Agent를 먼저 실행하세요.', file=sys.stderr)
        return 1

    directory = create_run_directory(args.root, 'scenario', parser)
    file = directory / 'measurement.csv'
    relative = file.relative_to(args.root.resolve()).as_posix()
    print(f'대시보드: {args.equipment}/{relative}', flush=True)
    print('각 단계에서 대시보드를 확인한 뒤 Enter를 누르세요. Ctrl+C로 중단합니다.', flush=True)

    try:
        for index, value in enumerate(('10', '20', '30'), start=1):
            description = '파일 생성' if index == 1 else f'{index - 1}번째 수정'
            input(f'\nEnter를 누르면 {description} (측정값 {value})을 실행합니다: ')
            content = f'measurement,value\nresult,{value}\n'
            file.write_text(content, encoding='utf-8')
            print(f'[{description}] {relative}: 측정값 {value}', flush=True)
            detail = wait_content(server, args.equipment, relative, content, args.timeout)
            print(f'  서버 저장 확인: 활성 버전 ID {detail["file"]["active_version_id"]}, 버전 {len(detail["versions"])}개', flush=True)
            print('  대시보드에서 파일과 생성·수정 이력, 버전 목록을 확인하세요.', flush=True)

        input('\nEnter를 누르면 장비 원본 파일을 삭제합니다: ')
        file.unlink()
        print(f'[삭제] {relative}', flush=True)

        def deleted():
            detail = file_detail(server, args.equipment, relative)
            if detail and detail['file']['source_state'] == 'deleted' and any(
                event['kind'] == 'deleted' for event in detail['events']
            ):
                return detail
            return None

        detail = wait_for('삭제 이력', deleted, args.timeout)
        print(f'  삭제 확인: 보존된 버전 {len(detail["versions"])}개', flush=True)
        print('\n[대시보드에서 롤백] 이전 버전을 선택하고 롤백하세요.', flush=True)
        print('  활성 버전과 롤백 이력을 확인하세요. 장비 원본 파일은 복원되지 않습니다.', flush=True)
        print(f'  장비 원본 경로: {file}', flush=True)
        return 0
    except (KeyboardInterrupt, EOFError):
        print('\n시연을 중단했습니다. 이미 생성한 파일과 서버 이력은 유지됩니다.', flush=True)
        return 130
    except TimeoutError as exc:
        print(f'\n{exc}\nAgent 감시·서버 상태를 확인한 뒤 새 시연을 시작하세요.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
