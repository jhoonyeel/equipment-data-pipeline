#!/usr/bin/env python3
"""한 장비에 짧은 시간 동안 여러 파일 변경을 발생시킨다."""

import argparse
import time
from pathlib import Path

from demo_common import DEFAULT_ROOT, create_run_directory, interval_value, positive_int


def main() -> None:
    parser = argparse.ArgumentParser(description='빠른 파일 변경 부하 시나리오')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='Agent 감시 장비 디렉터리')
    parser.add_argument('--files', type=positive_int, default=100, help='동시에 변경할 파일 수 (기본 100)')
    parser.add_argument('--rounds', type=positive_int, default=10, help='전체 파일 변경 횟수 (기본 10)')
    parser.add_argument('--interval', type=interval_value, default=0.01, help='파일 변경 간격 초 (기본 0.01)')
    parser.add_argument('--size', type=positive_int, default=1024, help='파일 크기 바이트 (기본 1024)')
    args = parser.parse_args()
    directory = create_run_directory(args.root, 'stress', parser)
    print(f'계획: 파일 {args.files}개 × {args.rounds}회, 약 {args.files * args.rounds}회 쓰기', flush=True)
    print('Agent가 해당 디렉터리를 감시 중이어야 합니다. Ctrl+C로 중지합니다.', flush=True)
    written = 0
    start = time.monotonic()
    try:
        time.sleep(2)  # 새 디렉터리에 대한 감시 등록을 기다린다.
        for round_number in range(1, args.rounds + 1):
            for index in range(args.files):
                path = directory / f'{index:05d}.{("csv", "txt", "tmp", "bin")[index % 4]}'
                prefix = f'round={round_number},file={index}\n'.encode()
                data = (prefix + b'x' * args.size)[:args.size]
                path.write_bytes(data)
                written += 1
                time.sleep(args.interval)
            print(f'{round_number}/{args.rounds}회 완료: 쓰기 {written}회', flush=True)
    except KeyboardInterrupt:
        print('\n부하 생성을 중지했습니다.', flush=True)
    print(f'생성 완료: 쓰기 {written}회, 경과 {time.monotonic() - start:.1f}초', flush=True)
    print('쓰기 횟수는 감지·서버 저장 완료 횟수와 다를 수 있습니다. 대시보드와 서버 이력을 확인하세요.', flush=True)


if __name__ == '__main__':
    main()
