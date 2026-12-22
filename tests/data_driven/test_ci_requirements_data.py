"""데이터 드리븐: CI가 늘 최신 Home Assistant로 테스트하는지 — 표 ci_test_requirements.csv 만 고치면 패키지 규칙이 늘어난다."""
import re
from pathlib import Path

import pytest
import yaml

from testkit.tables import read_csv, table_params

ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS = ROOT / "requirements.txt"
PYTEST_WORKFLOW = ROOT / ".github" / "workflows" / "pytest.yml"
MIN_TEST_PYTHON = (3, 14)  # 공식 pytest-homeassistant가 요구하는 가장 낮은 Python
PYTHON_VERSION = re.compile(r"^(\d+)\.(\d+)(\.\d+)?$")


def find_requirement(name, lines):
    """요구 줄 목록에서 이름이 name인 줄(주석 제외, [추가 묶음] 표기 허용, 대소문자 무시)을 찾는다."""
    pattern = re.compile(rf"^{re.escape(name)}(\[[^\]]*\])?\s*([<>=!~].*)?$", re.IGNORECASE)
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if pattern.match(line):
            return line
    return None


def python_major_minor(version):
    """python-version 값("3.14", "3.14.2")을 (주, 부) 버전으로 읽는다."""
    match = PYTHON_VERSION.match(version)
    assert match, f"python-version을 숫자 버전으로 읽을 수 없다: {version}"
    return int(match.group(1)), int(match.group(2))


@pytest.mark.parametrize("row", table_params(read_csv("ci_test_requirements.csv"), lambda r: r["패키지"]))
def test_ci_requirement_follows_rule(row):
    line = find_requirement(row["패키지"], REQUIREMENTS.read_text(encoding="utf-8").splitlines())
    rule = row["규칙"]
    if rule == "없음":
        assert line is None, line
    elif rule == "버전없음":
        assert line is not None and line.lower() == row["패키지"].lower(), line
    else:
        assert rule == "하한만", rule
        assert line is not None and ">=" in line, line
        assert not re.search(r"<|==|~=", line), f"상한이나 고정이 있다: {line}"


def test_pytest_workflow_python_is_new_enough():
    workflow = yaml.safe_load(PYTEST_WORKFLOW.read_text(encoding="utf-8"))
    versions = [
        str(step["with"]["python-version"])
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "python-version" in step.get("with", {})
    ]
    assert versions, "python-version을 정한 단계가 없다"
    assert all(python_major_minor(v) >= MIN_TEST_PYTHON for v in versions), versions


def install_commands(workflow):
    """워크플로 run 단계들에서 주석을 뺀 pip install 명령 줄."""
    commands = []
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            for raw in str(step.get("run", "")).splitlines():
                line = raw.split("#", 1)[0].strip()
                if line.startswith("pip install"):
                    commands.append(line)
    return commands


def test_pytest_workflow_installs_from_requirements_file():
    """설치 목록을 워크플로에 따로 적으면 requirements.txt와 어긋나므로, 워크플로는 이 파일로 설치한다."""
    commands = install_commands(yaml.safe_load(PYTEST_WORKFLOW.read_text(encoding="utf-8")))
    assert any("-r requirements.txt" in command for command in commands), commands
    assert not any("pytest-homeassistant-custom-component" in command for command in commands), commands


def test_install_commands_ignore_comments_and_other_steps():
    workflow = {"jobs": {"test": {"steps": [
        {"run": "# pip install -r requirements.txt\necho hi"},
        {"uses": "actions/checkout@v4"},
        {"run": "python -m pip install --upgrade pip\npip install -r requirements.txt $REQ_LIST  # 함께 설치"},
    ]}}}
    assert install_commands(workflow) == ["pip install -r requirements.txt $REQ_LIST"]


@pytest.mark.parametrize(("lines", "expected"), [
    (["pytest-homeassistant-custom-component", "pytest-homeassistant[bluetooth]>=2026.12.0  # 주석"],
     "pytest-homeassistant[bluetooth]>=2026.12.0"),
    (["PyYAML"], "PyYAML"),
    (["pytest"], None),
])
def test_find_requirement_reads_extras_and_ignores_similar_names(lines, expected):
    name = "pyyaml" if expected == "PyYAML" else "pytest-homeassistant"
    assert find_requirement(name, lines) == expected


@pytest.mark.parametrize("version", ["${{ matrix.python }}", "3.x"])
def test_unreadable_python_version_fails_with_clear_message(version):
    with pytest.raises(AssertionError, match="python-version"):
        python_major_minor(version)


# ── 검증 액션 고정 ───────────────────────────────────────────────────────────
HACS_WORKFLOW = ROOT / ".github" / "workflows" / "hacs.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")


def action_refs(workflow, action):
    """워크플로에서 action(예: hacs/action)을 쓰는 단계의 @ 뒤 참조 목록."""
    return [
        str(step["uses"]).split("@", 1)[1]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith(f"{action}@")
    ]


def test_hacs_validation_action_is_pinned_to_commit_sha():
    """릴리스가 필수 검사로 쓰는 HACS 검증은 변하는 main 브랜치가 아니라 검증한 커밋 SHA 로 고정한다."""
    refs = action_refs(yaml.safe_load(HACS_WORKFLOW.read_text(encoding="utf-8")), "hacs/action")
    assert refs and all(COMMIT_SHA.match(ref) for ref in refs), refs


def test_dependabot_keeps_pinned_actions_updated():
    """SHA 로 고정한 액션은 Dependabot(github-actions)이 갱신 PR 을 올린다."""
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    ecosystems = {(u["package-ecosystem"], u["directory"]) for u in config["updates"]}
    assert ("github-actions", "/") in ecosystems, ecosystems
