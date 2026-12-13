"""시연 스크립트가 원본을 건드리지 않고 고유 작업 공간을 만든다."""

import argparse
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = PROJECT_ROOT / 'T_drive' / 'eqA'
FIXTURES_ROOT = (PROJECT_ROOT / 'fixtures').resolve()


def interval_value(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('간격은 숫자여야 합니다.') from exc
    if not 0.001 <= number <= 3600:
        raise argparse.ArgumentTypeError('간격은 0.001초 이상 3600초 이하여야 합니다.')
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('양의 정수여야 합니다.') from exc
    if number < 1:
        raise argparse.ArgumentTypeError('양의 정수여야 합니다.')
    return number


def create_run_directory(root: Path, category: str, parser: argparse.ArgumentParser) -> Path:
    root = root.resolve()
    if not root.is_dir():
        parser.error(f'장비 디렉터리가 없습니다: {root}')
    if root.is_relative_to(FIXTURES_ROOT):
        parser.error('원본 fixtures는 시연에 사용할 수 없습니다.')
    demo_parent = root / 'live-demo'
    if demo_parent.is_symlink():
        parser.error('live-demo가 심볼릭 링크라 시작할 수 없습니다.')
    demo_parent.mkdir(exist_ok=True)
    if demo_parent.resolve().is_relative_to(FIXTURES_ROOT):
        parser.error('원본 fixtures는 시연에 사용할 수 없습니다.')
    directory = Path(tempfile.mkdtemp(prefix=f'{category}-', dir=demo_parent))
    print(f'작업 경로: {directory}', flush=True)
    print(f'대시보드 경로: {root.name}/live-demo/{directory.name}', flush=True)
    return directory
