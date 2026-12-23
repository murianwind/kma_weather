"""릴리스할 때 CI가 시험한 Home Assistant 버전을 hacs.json의 최소 버전(homeassistant)에 적습니다.

.github/workflows/release.yml이 실행합니다. 입력은 환경 변수로 받습니다.
- ANNOTATIONS_FILE: 이 커밋에서 통과한 테스트 검사의 annotation들(JSON 한 줄에 하나)
- HACS_JSON: hacs.json 경로 (없으면 저장소 루트의 hacs.json)
- TEST_RUNS_PASSED: 성공한 테스트 검사 수 (0이면 테스트가 진행 중이거나 실패했다고 안내한다)

테스트 워크플로가 남긴 "ha-tested-version" annotation에서 시험한 HA 버전을 모아 가장 낮은 것을
고르고, 그 달의 .0으로 내립니다(2026.12.3 → 2026.12.0). hacs.json에 더 높은 값이 이미 있으면 그대로 둡니다.
시험한 버전 기록이 없으면 ::error:: 줄을 출력하고 1로 끝나며 아무것도 바꾸지 않습니다.
성공하면 GITHUB_OUTPUT에 min_ha_version을 쓰고, 바뀌었을 때만 hacs.json의 homeassistant 값을 바꿉니다.
같은 파일을 private_hacs, kma_weather, custom_calendar가 함께 씁니다(한 곳을 고치면 모두 고칩니다).
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

ANNOTATION_TITLE = "ha-tested-version"
# \d는 전각 숫자 등 유니코드 숫자도 받으므로 ASCII 숫자만 쓴다.
_TESTED = re.compile(r"([0-9]{4})\.([0-9]{1,2})\.([0-9]+)")          # 설치된 정식판 버전
_MINIMUM = re.compile(r"([0-9]{4})\.([0-9]{1,2})(?:\.([0-9]+))?")     # hacs.json 값 (패치는 생략 가능)
HACS_JSON = Path(__file__).resolve().parents[2] / "hacs.json"


class MinVersionError(ValueError):
    """최소 버전을 정할 수 없음."""


def _parse(pattern: re.Pattern[str], text: object) -> tuple[int, int, int] | None:
    match = pattern.fullmatch(text.strip()) if isinstance(text, str) else None
    if match is None:
        return None
    year, month, patch = match.groups()
    return int(year), int(month), int(patch or 0)


def tested_versions(annotations: Iterable[dict]) -> list[tuple[int, int, int]]:
    """annotation 중 제목이 ha-tested-version이고 정식판 버전 형식인 값만 모읍니다."""
    found = []
    for annotation in annotations:
        if not isinstance(annotation, dict) or annotation.get("title") != ANNOTATION_TITLE:
            continue
        parsed = _parse(_TESTED, annotation.get("message"))
        if parsed is None:
            print(f"::warning::형식이 아닌 시험 버전 기록을 건너뜁니다: {annotation.get('message')!r}")
            continue
        found.append(parsed)
    return found


def new_min_version(
    tested: list[tuple[int, int, int]], existing: object, *, skipped: bool = False, passed: int | None = None
) -> str:
    """시험한 버전 중 가장 낮은 것의 그 달 .0과 기존 값 중 높은 쪽을 돌려줍니다(같으면 기존 값).

    skipped: 기록은 있었지만 정식판 버전 형식이 아니라 모두 건너뛰었는지(예: 시험판 2026.12.0b1).
    passed: 성공한 테스트 검사 수. 0이면 기록이 없는 이유가 테스트가 끝나지 않았거나 실패한 것이다.
    """
    if not tested and passed == 0:
        raise MinVersionError(
            "이 커밋의 테스트 검사가 아직 끝나지 않았거나 통과하지 못했습니다. "
            "테스트가 끝나기를 기다리거나 실패 원인을 고친 뒤 릴리스하세요."
        )
    if not tested and skipped:
        raise MinVersionError(
            "테스트 검사의 HA 버전 기록이 정식판이 아닙니다(시험판 등). "
            "정식판 Home Assistant로 테스트한 커밋에서 릴리스하세요."
        )
    if not tested:
        raise MinVersionError(
            "이 커밋의 테스트 검사에 시험한 HA 버전 기록(ha-tested-version)이 없습니다. "
            "테스트 워크플로를 다시 실행(Re-run)한 뒤 릴리스하세요."
        )
    year, month, _ = min(tested)
    floor = (year, month, 0)
    current = _parse(_MINIMUM, existing) if existing is not None else None
    if existing is not None and current is None:
        print(f"::warning::hacs.json의 homeassistant 값이 버전 형식이 아니라 바꿉니다: {existing!r}")
    if current is not None and current >= floor:   # 같거나 높으면 기존 글자 그대로
        return str(existing).strip()
    return f"{floor[0]}.{floor[1]}.{floor[2]}"


def read_hacs(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise MinVersionError(f"hacs.json을 읽을 수 없습니다: {err}") from err
    if not isinstance(data, dict):
        raise MinVersionError("hacs.json이 객체 형식이 아닙니다.")
    return data


def write_hacs(path: Path, data: dict, value: str) -> bool:
    """homeassistant 값만 바꿔 저장합니다(다른 키와 순서는 그대로). 바뀌었으면 True."""
    if data.get("homeassistant") == value:
        return False
    updated = {**data, "homeassistant": value}
    path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


def read_annotations(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as err:
        raise MinVersionError(f"검사 기록 파일을 읽을 수 없습니다: {err}") from err
    try:
        return [json.loads(line) for line in lines if line.strip()]
    except ValueError as err:
        raise MinVersionError(f"검사 기록 파일 형식이 올바르지 않습니다: {err}") from err


def passed_runs() -> int | None:
    """TEST_RUNS_PASSED(성공한 테스트 검사 수). 없거나 숫자가 아니면 None."""
    raw = os.environ.get("TEST_RUNS_PASSED", "")
    return int(raw) if raw.isdigit() else None


def main() -> int:
    output_path = os.environ.get("GITHUB_OUTPUT")
    hacs_path = Path(os.environ.get("HACS_JSON") or HACS_JSON)
    try:
        if not output_path:
            raise MinVersionError("GITHUB_OUTPUT이 없습니다. GitHub Actions에서 실행하세요.")
        annotations = read_annotations(Path(os.environ.get("ANNOTATIONS_FILE", "")))
        tested = tested_versions(annotations)
        recorded = any(isinstance(a, dict) and a.get("title") == ANNOTATION_TITLE for a in annotations)
        data = read_hacs(hacs_path)
        existing = data.get("homeassistant")
        value = new_min_version(tested, existing, skipped=recorded and not tested, passed=passed_runs())
    except MinVersionError as err:
        print(f"::error::{err}")
        return 1
    changed = write_hacs(hacs_path, data, value)
    lowest = ".".join(str(part) for part in min(tested))
    line = f"시험한 HA {lowest} → hacs.json homeassistant {value} (기존 {existing or '없음'}, {'바꿈' if changed else '그대로'})"
    print(line)
    with open(output_path, "a", encoding="utf-8") as out:
        out.write(f"min_ha_version={value}\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(f"{line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
