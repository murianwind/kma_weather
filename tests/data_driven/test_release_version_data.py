"""데이터 드리븐: 릴리스 워크플로의 새 버전 정하기 — 표 release_version.csv 만 고치면 케이스가 늘어난다.

실제 release.yml 의 '새 버전 정하기' 단계를 가짜 gh(릴리스 목록 API)로 실행한다."""
import json
import shlex

import pytest

from testkit.tables import read_csv, table_params
from testkit.workflow_steps import read_outputs, run_release_step, write_manifest

STEP = "새 버전 정하기"


def releases_api_body(releases):
    """gh api --paginate .../releases --jq FILTER: 릴리스 목록에 진짜 jq 로 FILTER 를 적용한다."""
    releases = json.dumps(releases)
    return (
        'filter=""; while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && filter="$2"; shift; done\n'
        f'printf %s {shlex.quote(releases)} | jq -r "$filter"'
    )


@pytest.mark.parametrize("row", table_params(read_csv("release_version.csv"), lambda r: f"{r['manifest']}-{r['단위']}"))
def test_release_version_follows_rule(tmp_path, row):
    write_manifest(tmp_path, json.dumps({"domain": "kma_weather", "version": row["manifest"]}, indent=2))
    releases = [{"tag_name": t, "draft": False, "prerelease": False} for t in row["릴리스태그"].split()]

    result = run_release_step(tmp_path, STEP, releases_api_body(releases), {"BUMP": row["단위"]})

    if row["새버전"] == "오류":
        assert result.returncode == 1
        assert "::error::" in result.stdout
        assert read_outputs(tmp_path) == {}
    else:
        assert result.returncode == 0, result.stderr
        outputs = read_outputs(tmp_path)
        assert outputs["version"] == row["새버전"]
        assert outputs["tag"] == f"v{row['새버전']}"
        assert outputs["old_version"] == row["manifest"]


def test_release_version_ignores_drafts_and_prereleases(tmp_path):
    """초안·시험판 릴리스는 지난 릴리스로 보지 않는다."""
    write_manifest(tmp_path, json.dumps({"version": "2.3.1"}))
    releases = [
        {"tag_name": "v3.0.0", "draft": True, "prerelease": False},
        {"tag_name": "v2.9.0", "draft": False, "prerelease": True},
        {"tag_name": "v2.3.1", "draft": False, "prerelease": False},
    ]

    result = run_release_step(tmp_path, STEP, releases_api_body(releases), {"BUMP": "patch"})

    assert result.returncode == 0, result.stderr
    assert read_outputs(tmp_path)["version"] == "2.3.2"
    assert read_outputs(tmp_path)["previous_tag"] == "v2.3.1"
