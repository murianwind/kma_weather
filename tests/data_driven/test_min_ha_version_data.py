"""데이터 드리븐: 릴리스가 시험한 HA 버전을 hacs.json 최소 버전에 적는 규칙 — 표 min_ha_version.csv 만 고치면 케이스가 늘어난다.

실제 release.yml 의 '시험한 HA 버전을 hacs.json에 기록' 단계를 가짜 gh(검사 목록·annotation API)로 실행한다.
(설계: AC-1 기록, AC-2 높은 기존 값 유지, AC-3 낮은 기존 값 올림, AC-4 기록 없으면 멈춤, AC-5 가장 낮은 버전)
"""
import json
import shlex

import pytest

from testkit.tables import read_csv, table_params
from testkit.workflow_steps import read_outputs, run_release_step

STEP = "시험한 HA 버전을 hacs.json에 기록"
RUN_SHA = "a" * 40
NO_VALUE = "(없음)"
KMA_HACS = {"name": "KMA Smart Weather", "content_in_root": False, "zip_release": False, "render_readme": True}


def parse_checks(text):
    """'이름=결과:버전;...' 을 GitHub 검사 목록(id, name, conclusion)과 id별 annotation 목록으로 바꾼다."""
    runs, annotations = [], {}
    for number, item in enumerate(text.split(";"), start=1):
        name, rest = item.split("=", 1)
        conclusion, version = rest.split(":", 1)
        # "pending" 은 아직 끝나지 않은 검사(GitHub 는 결론을 null 로 준다)
        runs.append({"id": number, "name": name, "conclusion": None if conclusion == "pending" else conclusion})
        # 다른 제목의 annotation(예: 커버리지 경고)은 늘 함께 있다 — 무시해야 한다
        notes = [{"title": "Coverage", "message": "2020.1.0", "annotation_level": "warning"}]
        if version:
            notes.append({"title": "ha-tested-version", "message": version, "annotation_level": "notice"})
        annotations[number] = notes
    return runs, annotations


def checks_api_body(runs, annotations):
    """gh api ... --jq FILTER: 검사 목록·annotation API 응답에 진짜 jq 로 FILTER 를 적용한다."""
    cases = [f'*"commits/{RUN_SHA}/check-runs"*) body={shlex.quote(json.dumps({"check_runs": runs}))} ;;']
    cases += [f'*"check-runs/{rid}/annotations"*) body={shlex.quote(json.dumps(notes))} ;;' for rid, notes in annotations.items()]
    return "\n".join([
        'args="$*"; filter=""',
        'while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && filter="$2"; shift; done',
        'case "$args" in',
        *cases,
        '  *) echo "unexpected: $args" >&2; exit 1 ;;',
        "esac",
        'printf %s "$body" | jq -r "$filter"',
    ])


def write_hacs(work_dir, existing):
    data = dict(KMA_HACS) if existing == NO_VALUE else {**KMA_HACS, "homeassistant": existing}
    path = work_dir / "hacs.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def run(work_dir, checks):
    runs, annotations = parse_checks(checks)
    return run_release_step(work_dir, STEP, checks_api_body(runs, annotations), {"SHA": RUN_SHA})


@pytest.mark.parametrize("row", table_params(read_csv("min_ha_version.csv"), lambda r: r["새값"]))
def test_min_ha_version_follows_rule(tmp_path, row):
    path = write_hacs(tmp_path, row["기존값"])
    before = path.read_text(encoding="utf-8")

    result = run(tmp_path, row["검사"])

    if row["새값"] == "오류":
        assert result.returncode == 1, result.stdout
        assert "::error::" in result.stdout
        assert path.read_text(encoding="utf-8") == before
        assert read_outputs(tmp_path) == {}
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(path.read_text(encoding="utf-8"))["homeassistant"] == row["새값"]
        assert read_outputs(tmp_path) == {"min_ha_version": row["새값"]}


def test_other_keys_and_order_are_kept(tmp_path):
    """homeassistant 값만 바뀌고 다른 키와 순서는 그대로다."""
    path = write_hacs(tmp_path, "2024.1.0")

    result = run(tmp_path, "test=success:2026.12.3")

    assert result.returncode == 0, result.stdout + result.stderr
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved) == [*KMA_HACS, "homeassistant"]
    assert saved == {**KMA_HACS, "homeassistant": "2026.12.0"}


def test_result_is_written_to_the_run_summary(tmp_path):
    """실행 요약에 시험한 버전, 새 값, 기존 값이 한 줄로 남는다."""
    write_hacs(tmp_path, "2024.1.0")
    summary = tmp_path / "summary.md"
    runs, annotations = parse_checks("test=success:2026.12.3")

    result = run_release_step(
        tmp_path, STEP, checks_api_body(runs, annotations),
        {"SHA": RUN_SHA, "GITHUB_STEP_SUMMARY": str(summary)},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert summary.read_text(encoding="utf-8") == "시험한 HA 2026.12.3 → hacs.json homeassistant 2026.12.0 (기존 2024.1.0, 바꿈)\n"


def test_broken_hacs_json_stops_without_changes(tmp_path):
    """hacs.json 을 읽을 수 없으면 멈추고 파일을 바꾸지 않는다."""
    path = tmp_path / "hacs.json"
    path.write_text("{broken", encoding="utf-8")

    result = run(tmp_path, "test=success:2026.12.3")

    assert result.returncode == 1 and "::error::" in result.stdout
    assert path.read_text(encoding="utf-8") == "{broken"


def test_pre_release_only_asks_for_a_stable_ha(tmp_path):
    """시험판 HA 기록만 있으면 다시 실행이 아니라 정식판 HA 로 테스트하라고 안내한다."""
    write_hacs(tmp_path, "2024.1.0")

    result = run(tmp_path, "test=success:2026.12.0b1")

    assert result.returncode == 1
    assert "정식판" in result.stdout
    assert "다시 실행" not in result.stdout


@pytest.mark.parametrize(
    "checks, hint",
    [
        ("test=failure:2026.12.3", "통과하지 못했습니다"),
        ("test=pending:", "아직 끝나지 않았거나"),      # 머지 직후: 테스트 진행 중(결론 없음)
        ("validate=success:2026.12.3", "통과하지 못했습니다"),
        ("test=success:", "다시 실행"),                  # 통과했지만 기록이 없다
    ],
    ids=["실패", "진행-중", "다른-검사만", "기록-없음"],
)
def test_stop_message_tells_why(tmp_path, checks, hint):
    """기록이 없을 때 안내는 이유에 맞다: 테스트가 진행 중·실패면 기다리거나 고치기, 기록만 없으면 다시 실행."""
    write_hacs(tmp_path, "2024.1.0")

    result = run(tmp_path, checks)

    assert result.returncode == 1
    assert hint in result.stdout, result.stdout
