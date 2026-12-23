"""GitHub Actions 워크플로 단계를 가짜 gh 로 실행하는 도구 (릴리스 워크플로 테스트용).

Actions 는 run 스크립트 안의 ${{ }} 식을 셸이 읽기 전에 바꿔 넣으므로, 워크플로는 바깥 값을 env 로만 넘긴다.
여기서는 그 env 를 직접 정해 run 스크립트를 bash -eo pipefail 로 돌린다. gh 는 본문을 정해 준 bash 스크립트로 바꾼다.
"""
import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
PYTEST_WORKFLOW = ROOT / ".github" / "workflows" / "pytest.yml"
MANIFEST_PATH = "custom_components/kma_weather/manifest.json"


def release_workflow():
    return yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))


def release_steps():
    return release_workflow()["jobs"]["release"]["steps"]


def release_step(name):
    """이름이 name 인 릴리스 단계."""
    matches = [step for step in release_steps() if step.get("name") == name]
    assert len(matches) == 1, f"release.yml 에 '{name}' 단계가 {len(matches)}개 있다"
    return matches[0]


def run_release_step(work_dir, name, gh_body, env):
    """릴리스 단계 name 의 run 스크립트를 work_dir 에서 가짜 gh(본문 gh_body)로 실행한다."""
    bin_dir = Path(work_dir) / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "gh"
    stub.write_text(f"#!/usr/bin/env bash\n{gh_body}\n", encoding="utf-8")
    stub.chmod(0o755)
    full_env = {
        # 워크플로 맨 위 env(REQUIRED_CHECKS, TEST_CHECKS, HACS_JSON 등)를 Actions 처럼 먼저 넣는다
        **{key: str(value) for key, value in release_workflow().get("env", {}).items()},
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        # 단계가 저장소 안의 스크립트를 부를 때 쓰는 경로(Actions 의 checkout 위치)
        "GITHUB_WORKSPACE": str(ROOT),
        "GITHUB_REPOSITORY": "Murianwind/kma_weather",
        "RUNNER_TEMP": str(work_dir),
        "GITHUB_OUTPUT": str(Path(work_dir) / "github_output"),
        "MANIFEST": MANIFEST_PATH,
        **env,
    }
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", release_step(name)["run"]],
        cwd=work_dir, env=full_env, capture_output=True, text=True, check=False,
    )


def read_outputs(work_dir):
    """단계가 GITHUB_OUTPUT 에 쓴 key=value 줄을 딕셔너리로 읽는다."""
    path = Path(work_dir) / "github_output"
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if line)


def write_manifest(work_dir, text):
    """work_dir 아래 manifest.json 을 text 로 만든다."""
    path = Path(work_dir) / MANIFEST_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
