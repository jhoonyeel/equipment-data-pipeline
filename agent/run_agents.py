"""시작 시 장비 디렉터리를 찾아 장비별 Agent 프로세스를 실행한다."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

DEMO_KEYS = {"eqA": "local-agent-key", "eqB": "local-agent-key-b", "eqC": "local-agent-key-c", "eqD": "local-agent-key-d"}


def main():
    parser = argparse.ArgumentParser(description="장비별 Agent를 일괄 실행합니다.")
    parser.add_argument("--root", type=Path, default=Path("T_drive"))
    parser.add_argument("--server", default="http://127.0.0.1:8000")
    parser.add_argument("--state-dir", type=Path, default=Path(".agent-state/devices"))
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error(f"장비 루트 디렉터리가 없습니다: {args.root}")
    devices = sorted(p for p in args.root.iterdir() if p.is_dir() and not p.is_symlink())
    if not devices:
        parser.error("장비 폴더가 없습니다.")
    try:
        keys = json.loads(os.environ["AGENT_CREDENTIALS"]) if "AGENT_CREDENTIALS" in os.environ else DEMO_KEYS
        if not isinstance(keys, dict):
            raise ValueError("장비 ID와 키의 JSON 객체가 필요합니다")
    except (ValueError, TypeError) as exc:
        parser.error(f"AGENT_CREDENTIALS 설정 오류: {exc}")
    eligible = []
    for device in devices:
        if not isinstance(keys.get(device.name), str) or not keys[device.name]:
            print(f"Agent 시작 제외: {device.name} (인증 키 없음)", file=sys.stderr, flush=True)
        else:
            eligible.append(device)
    if not eligible:
        print("시작할 수 있는 장비가 없습니다.", file=sys.stderr, flush=True)
        return 1
    processes = []
    try:
        for device in eligible:
            env = os.environ.copy()
            env["AGENT_API_KEY"] = keys[device.name]
            command = [sys.executable, str(Path(__file__).with_name("agent.py")), "--root", str(device), "--equipment", device.name, "--watch", "--state-dir", str(args.state_dir / device.name), "--server", args.server]
            processes.append((device.name, subprocess.Popen(command, env=env)))
            print(f"Agent 실행: {device.name}", flush=True)
        while True:
            for name, process in processes:
                code = process.poll()
                if code is not None:
                    print(f"Agent 종료: {name} (종료 코드 {code})", file=sys.stderr, flush=True)
                    return 1
            time.sleep(0.2)
    except KeyboardInterrupt:
        return 0
    finally:
        for _, process in processes:
            if process.poll() is None:
                process.terminate()
        for _, process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    sys.exit(main())
