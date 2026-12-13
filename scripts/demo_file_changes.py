#!/usr/bin/env python3
"""대시보드에서 관찰할 수 있도록 장비 파일 변경을 순서대로 생성한다."""

import argparse
import time
from pathlib import Path

from demo_common import DEFAULT_ROOT, create_run_directory


def positive_interval(value: str) -> float:
    try:
        interval = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("간격은 숫자여야 합니다.") from exc
    if not 1 <= interval <= 3600:
        raise argparse.ArgumentTypeError("간격은 1초 이상 3600초 이하여야 합니다.")
    return interval


def write_csv(path: Path, cycle: int, stage: int) -> None:
    # 같은 경로에 내용을 덮어써 변경 감지와 버전 이력을 보여준다.
    path.write_text(
        f"cycle,measurement,value\n{cycle},{stage},{cycle * 10 + stage}\n",
        encoding="utf-8",
    )


def run_cycle(directory: Path, cycle: int, interval: float) -> None:
    measurement = directory / "measurement.csv"
    activity_log = directory / "activity_log.txt"

    def pause(message: str) -> None:
        print(f"[{cycle}회차] {message} (다음 단계까지 {interval:g}초)", flush=True)
        time.sleep(interval)

    write_csv(measurement, cycle, 1)
    pause("measurement.csv 생성")

    write_csv(measurement, cycle, 2)
    pause("measurement.csv 덮어쓰기")

    with activity_log.open("a", encoding="utf-8") as log:
        log.write(f"cycle {cycle}: measurement started\n")
    pause("activity_log.txt 생성 또는 기록 추가")

    with activity_log.open("a", encoding="utf-8") as log:
        log.write(f"cycle {cycle}: measurement completed\n")
    pause("activity_log.txt 끝에 로그 추가")

    temporary = directory / f"buffer-{cycle:03d}.tmp"
    temporary.write_text(f"{cycle} 12.4 18.2\n", encoding="utf-8")
    print(f"[{cycle}회차] {temporary.name} 생성", flush=True)
    time.sleep(min(interval, 2))
    temporary.unlink()
    pause(f"{temporary.name} 삭제")

    (directory / "sensor.bin").write_bytes(bytes([0, 255, cycle % 256, 42]))
    (directory / "metadata.json").write_text(f'{{"cycle": {cycle}}}\n', encoding="utf-8")
    (directory / f"측정-{cycle:03d}.dat").write_bytes(f"raw-data-{cycle}".encode())
    pause("sensor.bin, metadata.json, 한글 이름의 .dat 생성·변경")

    nested = directory / f"batch-{cycle:03d}"
    nested.mkdir()
    (nested / "result.csv").write_text(f"cycle,result\n{cycle},ok\n", encoding="utf-8")
    pause(f"{nested.name}/result.csv 생성")

    archived = directory / f"archive-{cycle:03d}"
    nested.rename(archived)
    pause(f"폴더 이름 변경: {nested.name}/ → {archived.name}/")

    measurement.unlink()
    pause("measurement.csv 삭제")

    write_csv(measurement, cycle, 3)
    pause("measurement.csv 재생성")

    measurement.unlink()
    print(f"[{cycle}회차] measurement.csv 삭제 — 대시보드에서 이전 버전을 복원할 수 있습니다.", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="대시보드용 파일 변경 자동 시연")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Agent가 감시하는 장비 디렉터리")
    parser.add_argument("--interval", type=positive_interval, default=15, help="변경 단계 간 대기 시간(초, 기본 15초)")
    parser.add_argument("--repeat", action="store_true", help="시연 단계를 중지할 때까지 반복")
    args = parser.parse_args()

    directory = create_run_directory(args.root, "demo", parser)

    print("Agent가 해당 장비 디렉터리를 감시 중이어야 합니다. Ctrl+C로 중지합니다.", flush=True)
    try:
        # 새 디렉터리에 대한 감시 설정이 반영될 시간을 준다.
        time.sleep(min(2, args.interval))
        cycle = 1
        while True:
            run_cycle(directory, cycle, args.interval)
            if not args.repeat:
                break
            cycle += 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n시연을 중지했습니다.", flush=True)


if __name__ == "__main__":
    main()
