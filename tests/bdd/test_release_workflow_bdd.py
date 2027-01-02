"""BDD: 릴리스 워크플로 — features/release_workflow.feature (실제 release.yml 단계를 가짜 gh 로 실행)"""
import json
import shlex
import shutil
import zipfile
from pathlib import Path

import yaml

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from testkit.workflow_steps import (
    MANIFEST_PATH,
    PYTEST_WORKFLOW,
    RELEASE_WORKFLOW,
    ROOT,
    read_outputs,
    release_step,
    release_steps,
    release_workflow,
    run_release_step,
    write_manifest,
)

scenarios("features/release_workflow.feature")

RUN_SHA = "a" * 40
OTHER_SHA = "b" * 40
VERSION_COMMIT = "c" * 40
PREV_TAG = "v2.3.1"
NO_FILES = "(없음)"
PREV_MANIFEST = {"domain": "kma_weather", "version": "2.3.1", "requirements": ["aiohttp>=3.9.0"]}
PREV_HACS = {"name": "KMA Smart Weather", "render_readme": True, "homeassistant": "2026.11.0"}
COMPONENT = ROOT / "custom_components" / "kma_weather"
ASSET = "kma_weather.zip"
INDENTED_MANIFEST = '{{\n  "domain": "kma_weather",\n  "version": "{version}",\n  "requirements": []\n}}\n'


@pytest.fixture
def world(tmp_path):
    return {"dir": tmp_path, "env": {"SHA": RUN_SHA}, "gh": "exit 1"}


def gh_dispatch(cases):
    """gh 인자에 맞는 응답을 돌려주는 가짜 gh 본문. --jq FILTER 가 있으면 응답에 진짜 jq 로 적용한다."""
    lines = [
        'args="$*"; filter=""',
        'while [ $# -gt 0 ]; do [ "$1" = "--jq" ] && filter="$2"; shift; done',
        'respond() { if [ -n "$filter" ]; then jq -r "$filter"; else cat; fi; }',
        'printf "%s\\n" "$args" >> "$RUNNER_TEMP/gh-calls.log"',
        'case "$args" in',
    ]
    for pattern, action in cases:
        lines.append(f"  *{shlex.quote(pattern)}*) {action} ;;")
    lines += ['  *) echo "unexpected: $args" >&2; exit 1 ;;', "esac"]
    return "\n".join(lines)


def respond_json(value):
    return f"printf %s {shlex.quote(json.dumps(value))} | respond"


# ── 조건 (Given) ─────────────────────────────────────────────────────────────
@given(parsers.parse("시크릿 RELEASE_TOKEN 이 {state}"))
def release_token(world, state):
    # Actions 는 ${{ secrets.RELEASE_TOKEN != '' }} 를 "true"/"false" 로 바꿔 넣는다
    world["env"]["RELEASE_TOKEN_SET"] = "false" if state == "없다" else "true"
    # 만료된 토큰은 모든 API 가 거부하고, 읽기만 되는 토큰은 쓰기(git blob 만들기)만 거부된다
    read = "exit 1" if state == "만료됐다" else respond_json({"full_name": "Murianwind/kma_weather"})
    write = respond_json({"sha": "blob-sha"}) if state == "쓸 수 있다" else "exit 1"
    world["gh"] = gh_dispatch([
        ("-X POST repos/Murianwind/kma_weather/git/blobs", write),
        ("repos/Murianwind/kma_weather", read),
    ])


@given("지난 릴리스가 없다")
def no_previous_release(world):
    world["env"]["PREV_TAG"] = ""


@given(parsers.parse('지난 릴리스 이후 바뀐 파일이 "{files}" 이다'))
def changed_files(world, files):
    names = [] if files == NO_FILES else [
        MANIFEST_PATH if name == "manifest.json" else name for name in files.split()
    ]
    world["env"]["PREV_TAG"] = PREV_TAG
    world["compare"] = {"files": [{"filename": name} for name in names]}


@given(parsers.parse("지금 manifest.json 은 지난 릴리스와 version 말고 {comparison} 다"))
def current_manifest(world, comparison):
    current = {**PREV_MANIFEST, "version": "2.3.2"}
    if comparison == "requirements 다름":
        current["requirements"] = ["aiohttp>=3.10.0"]
    else:
        assert comparison == "같음", comparison
    write_manifest(world["dir"], json.dumps(current, indent=2))
    # 지금 hacs.json 은 기본으로 지난 릴리스와 같다
    world["hacs_at_tag"] = dict(PREV_HACS)
    write_hacs(world, dict(PREV_HACS))
    set_change_routes(world)


def set_change_routes(world):
    world["gh"] = gh_dispatch([
        (f"/compare/{PREV_TAG}...{RUN_SHA}", respond_json(world["compare"])),
        (f"/contents/{MANIFEST_PATH}?ref={PREV_TAG}", respond_json(PREV_MANIFEST)),
        (f"/contents/hacs.json?ref={PREV_TAG}", respond_json(world["hacs_at_tag"])),
    ])


def write_hacs(world, data):
    (world["dir"] / "hacs.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@given(parsers.parse('hacs.json 의 homeassistant 는 지난 릴리스에 "{at_tag}" 이고 지금 "{now}" 이며 다른 값은 {others} 다'))
def hacs_min_at_tag_and_now(world, at_tag, now, others):
    def with_min(base, value):
        data = {k: v for k, v in base.items() if k != "homeassistant"}
        return data if value == NO_FILES else {**data, "homeassistant": value}

    world["hacs_at_tag"] = with_min(PREV_HACS, at_tag)
    current = with_min(PREV_HACS, now)
    if others == "name 다름":
        current["name"] = "KMA Weather"
    else:
        assert others == "같음", others
    write_hacs(world, current)
    set_change_routes(world)


@given(parsers.parse('"{api}" API 가 실패한다'))
def api_fails(world, api):
    world["env"]["PREV_TAG"] = PREV_TAG
    write_manifest(world["dir"], json.dumps({**PREV_MANIFEST, "version": "2.3.2"}))
    compare = "exit 1" if api == "compare" else respond_json(world["compare"])
    contents = "exit 1" if api == "contents" else respond_json(PREV_MANIFEST)
    write_hacs(world, PREV_HACS)
    world["gh"] = gh_dispatch([
        (f"/compare/{PREV_TAG}...{RUN_SHA}", compare),
        (f"/contents/{MANIFEST_PATH}?ref={PREV_TAG}", contents),
        (f"/contents/hacs.json?ref={PREV_TAG}", respond_json(PREV_HACS)),
    ])


@given(parsers.parse('들여쓰기가 있는 manifest.json 의 version 이 "{version}" 이다'))
def indented_manifest(world, version):
    world["manifest_text"] = INDENTED_MANIFEST.format(version=version)
    world["manifest"] = write_manifest(world["dir"], world["manifest_text"])
    world["env"]["OLD_VERSION"] = version


@given(parsers.parse('hacs.json 의 homeassistant 가 "{version}" 이다'))
def hacs_json_min_version(world, version):
    world["hacs_text"] = json.dumps({"name": "KMA Smart Weather", "homeassistant": version}, indent=2) + "\n"
    (world["dir"] / "hacs.json").write_text(world["hacs_text"], encoding="utf-8")


@given(parsers.parse("지금 main 이 {which} 커밋을 가리킨다"))
def main_points_to(world, which):
    sha = RUN_SHA if which == "실행한" else OTHER_SHA
    world["gh"] = gh_dispatch([("git/ref/heads/main", respond_json({"object": {"sha": sha}}))])


@given("main 참조를 바꾸는 API 가 실패한다")
def main_ref_update_fails(world):
    world["gh"] = gh_dispatch([("git/refs/heads/main", "exit 1")])


# ── 만일 (When) ──────────────────────────────────────────────────────────────
def run_step(world, name):
    world["result"] = run_release_step(world["dir"], name, world["gh"], world["env"])


@when(parsers.parse('"{name}" 단계를 실행한다'))
def run_named_step(world, name):
    if name == "main을 버전 커밋으로 옮기기":
        world["env"].update({"TARGET": VERSION_COMMIT, "TAG": "v2.3.2", "MIN_HA": "2026.12.0"})
        if world["gh"] == "exit 1":  # 실패 조건이 없으면 호출을 기록만 하고 성공한다
            world["gh"] = gh_dispatch([("git/refs/heads/main", "true")])
    run_step(world, name)


@when(parsers.parse('"{name}" 단계를 새 버전 "{version}" 로 실행한다'))
def run_step_with_version(world, name, version):
    world["env"]["VERSION"] = version
    if name == "버전 커밋 만들기":
        world["gh"] = gh_dispatch([
            (f"git/commits/{RUN_SHA}", respond_json({"tree": {"sha": "base-tree"}})),
            ("-X POST repos/Murianwind/kma_weather/git/trees",
             'cp "$RUNNER_TEMP/tree.json" "$RUNNER_TEMP/sent-tree.json"; ' + respond_json({"sha": "new-tree"})),
            ("-X POST repos/Murianwind/kma_weather/git/commits",
             'cp "$RUNNER_TEMP/commit.json" "$RUNNER_TEMP/sent-commit.json"; ' + respond_json({"sha": VERSION_COMMIT})),
        ])
    run_step(world, name)


# ── 그러면 (Then) ────────────────────────────────────────────────────────────
@then(parsers.parse('실행 입력 "{name}" 는 patch, minor, major 중 고르고 기본값은 patch 다'))
def bump_input(name):
    inputs = release_workflow()[True]["workflow_dispatch"]["inputs"]  # YAML 1.1 에서 키 on 은 True 로 읽힌다
    assert inputs[name]["type"] == "choice"
    assert inputs[name]["options"] == ["patch", "minor", "major"]
    assert inputs[name]["default"] == "patch"
    assert inputs[name]["required"] is True


@then("릴리스 단계는 다음 순서로 실행된다")
def step_order(datatable):
    expected = [row[0].strip() for row in datatable[1:]]
    names = [step.get("name") for step in release_steps() if step.get("name") in expected]
    assert names == expected


@then("릴리스는 버전 커밋을 대상으로 만든다")
def release_targets_version_commit():
    step = release_step("릴리스 만들기")
    assert step["env"]["TARGET"] == "${{ steps.commit.outputs.sha }}"
    assert '--target "$TARGET"' in step["run"]


@then(parsers.re("단계는 (?P<outcome>계속한다|멈춘다)$"))
def step_outcome(world, outcome):
    result = world["result"]
    if outcome == "계속한다":
        assert result.returncode == 0, result.stderr
        assert "::error::" not in result.stdout
    else:
        assert outcome == "멈춘다", outcome
        assert result.returncode == 1, result.stderr
        assert "::error::" in result.stdout


@then(parsers.parse("안내에 RELEASE_TOKEN 이 {shown}"))
def token_hint(world, shown):
    assert ("RELEASE_TOKEN" in world["result"].stdout) == (shown == "나온다"), world["result"].stdout


@then(parsers.parse('시크릿 RELEASE_TOKEN 은 "{first}" 과 "{second}" 단계에서만 쓴다'))
def token_used_only_in(first, second):
    using = [step.get("name") for step in release_steps() if "secrets.RELEASE_TOKEN" in json.dumps(step, ensure_ascii=False)]
    assert using == [first, second]
    assert "secrets.RELEASE_TOKEN" not in json.dumps(release_workflow().get("env", {}))


@then(parsers.parse('"{name}" 단계의 GH_TOKEN 은 RELEASE_TOKEN 이다'))
def step_uses_release_token(name):
    assert release_step(name)["env"]["GH_TOKEN"] == "${{ secrets.RELEASE_TOKEN }}"


@then(parsers.parse('단계는 "{api}" API 를 부른 뒤 실패한다'))
def fails_after_api(world, api):
    assert world["result"].returncode != 0, world["result"].stdout
    calls = (world["dir"] / "gh-calls.log").read_text(encoding="utf-8").splitlines()
    assert f"/{api}/" in calls[-1], calls  # 실패한 API 가 마지막 호출이어야 한다(앞 단계에서 잘못 멈추지 않음)


@then("release.yml 말고 모든 워크플로는 맨 위 권한이 contents: read 이고 작업별로 쓰기 권한을 받지 않는다")
def other_workflows_read_only():
    others = [p for p in sorted(Path(RELEASE_WORKFLOW).parent.glob("*.y*ml")) if p != RELEASE_WORKFLOW]
    assert others, "다른 워크플로가 없다"
    for path in others:
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert workflow.get("permissions") == {"contents": "read"}, path.name
        for name, job in workflow["jobs"].items():
            granted = job.get("permissions") or {}
            assert "write" not in (granted.values() if isinstance(granted, dict) else [granted]), f"{path.name}:{name}"


@then(parsers.parse('manifest.json 은 version 값만 "{version}" 로 바뀐다'))
def only_version_changed(world, version):
    assert world["result"].returncode == 0, world["result"].stderr
    expected = world["manifest_text"].replace(f'"{world["env"]["OLD_VERSION"]}"', f'"{version}"')
    assert world["manifest"].read_text(encoding="utf-8") == expected


@then("실행한 커밋의 트리 위에 manifest.json 과 hacs.json 만 바꾼 트리를 보낸다")
def sent_tree(world):
    assert world["result"].returncode == 0, world["result"].stderr
    tree = json.loads((world["dir"] / "sent-tree.json").read_text(encoding="utf-8"))
    assert tree == {
        "base_tree": "base-tree",
        "tree": [
            {"path": MANIFEST_PATH, "mode": "100644", "type": "blob", "content": world["manifest_text"]},
            {"path": "hacs.json", "mode": "100644", "type": "blob", "content": world["hacs_text"]},
        ],
    }


@then(parsers.parse('실행한 커밋을 부모로 한 "{message}" 커밋을 보내고 그 SHA 를 출력한다'))
def sent_commit(world, message):
    commit = json.loads((world["dir"] / "sent-commit.json").read_text(encoding="utf-8"))
    assert commit == {"message": message, "tree": "new-tree", "parents": [RUN_SHA]}
    assert read_outputs(world["dir"]) == {"sha": VERSION_COMMIT}


@then("main 참조를 버전 커밋으로 force=false 로 바꾼다")
def main_fast_forward(world):
    assert world["result"].returncode == 0, world["result"].stderr
    calls = (world["dir"] / "gh-calls.log").read_text(encoding="utf-8")
    assert "-X PATCH repos/Murianwind/kma_weather/git/refs/heads/main" in calls
    assert f"sha={VERSION_COMMIT}" in calls
    assert "force=false" in calls


@then(parsers.parse('그 PR 에서 hacs.json 의 homeassistant 도 "{version}" 으로 바꾸라는 안내가 남는다'))
def hacs_in_merge_hint(world, version):
    assert f"hacs.json 의 homeassistant 도 {version} 으로 바꾸세요" in world["result"].stdout


@then(parsers.parse('"{version}" 로 올리는 PR 을 머지하라는 안내가 남는다'))
def merge_pr_hint(world, version):
    assert f"manifest.json 버전을 {version} 로 올리는 PR 을 머지하세요" in world["result"].stdout


def pytest_test_steps():
    workflow = yaml.safe_load(PYTEST_WORKFLOW.read_text(encoding="utf-8"))
    return [step.get("name") or step.get("uses") for step in workflow["jobs"]["test"]["steps"]], workflow


@then(parsers.parse('Pytest 의 test 작업은 의존성을 설치한 뒤 "{name}" 단계를 실행한다'))
def notice_step_after_install(name):
    names, _ = pytest_test_steps()
    assert name in names, names
    assert names.index(name) > names.index("Install Python dependencies"), names


@then(parsers.parse('"{name}" 단계는 설치된 homeassistant 버전을 ha-tested-version 제목의 notice 로 남긴다'))
def notice_step_prints_version(name):
    import importlib.metadata
    import subprocess

    _, workflow = pytest_test_steps()
    step = next(s for s in workflow["jobs"]["test"]["steps"] if s.get("name") == name)
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    installed = importlib.metadata.version("homeassistant")
    assert result.stdout.strip() == f"::notice title=ha-tested-version::{installed}"


# ── 설치용 zip ───────────────────────────────────────────────────────────────
def work_component(world):
    return world["dir"] / "custom_components" / "kma_weather"


@given("통합 폴더에 캐시 파일이 섞여 있다")
def component_with_caches(world):
    target = work_component(world)
    shutil.copytree(COMPONENT, target, ignore=shutil.ignore_patterns("__pycache__"))
    (target / "__pycache__").mkdir()
    (target / "__pycache__" / "sensor.cpython-314.pyc").write_bytes(b"cache")
    (target / "stray.pyc").write_bytes(b"cache")


@given("통합 폴더가 비어 있다")
def empty_component(world):
    work_component(world).mkdir(parents=True)


@given(parsers.parse('통합 폴더의 manifest.json 의 version 이 "{version}" 이다'))
def component_version(world, version):
    path = work_component(world) / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8")) | {"version": version}
    write_manifest(world["dir"], json.dumps(manifest))


@given("설치용 zip 을 만들었다")
def zip_built(world):
    component_with_caches(world)
    run_step(world, "설치용 zip 만들기")
    assert world["result"].returncode == 0, world["result"].stderr
    world["env"].update({
        "TAG": "v2.4.0", "TARGET": VERSION_COMMIT, "TITLE_SUFFIX": "", "NOTES": "- fixed",
        "GITHUB_STEP_SUMMARY": str(world["dir"] / "summary"),
    })
    world["gh"] = gh_dispatch([("release create", "true"), ("release view", "echo https://example.invalid")])


@then("zip 최상위에 통합 파일이 있고 custom_components 경로와 캐시 파일은 없다")
def zip_layout(world):
    assert world["result"].returncode == 0, world["result"].stderr
    with zipfile.ZipFile(world["dir"] / ASSET) as archive:
        names = {name for name in archive.namelist() if not name.endswith("/")}
    expected = {
        path.relative_to(COMPONENT).as_posix()
        for path in COMPONENT.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    assert {"manifest.json", "__init__.py"} <= names
    assert names == expected


@then(parsers.parse('zip 안의 manifest.json 의 version 은 "{version}" 다'))
def zip_manifest_version(world, version):
    assert world["result"].returncode == 0, world["result"].stderr
    with zipfile.ZipFile(world["dir"] / ASSET) as archive:
        assert json.loads(archive.read("manifest.json"))["version"] == version


@then("릴리스를 만드는 명령에 설치용 zip 이 첨부된다")
def zip_attached(world):
    assert world["result"].returncode == 0, world["result"].stderr
    calls = (world["dir"] / "gh-calls.log").read_text(encoding="utf-8")
    assert f"release create v2.4.0 {world['dir'] / ASSET} " in calls


@then("zip 단계는 실패한다")
def zip_step_fails(world):
    assert world["result"].returncode != 0, world["result"].stdout


@then("릴리스 단계는 앞 단계가 실패하면 실행되지 않는다")
def release_skipped_after_failure():
    names = [step.get("name") for step in release_steps()]
    assert names.index("설치용 zip 만들기") < names.index("릴리스 만들기")
    assert "if" not in release_step("릴리스 만들기")
    assert "continue-on-error" not in release_step("설치용 zip 만들기")


@then(parsers.parse('hacs.json 의 filename "{name}" 은 워크플로의 ASSET 과 같고 zip_release 다'))
def hacs_installs_zip(name):
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["zip_release"] is True
    assert hacs["filename"] == name == release_workflow()["env"]["ASSET"]


@then("hacs.json 은 기본 브랜치를 숨긴다")
def hacs_hides_default_branch():
    assert json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))["hide_default_branch"] is True
