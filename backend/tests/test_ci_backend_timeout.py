"""The backend CI job's time limit, and the three required checks it must not disturb.

On 2026-12-19 a healthy ~11 minute backend job, run twice on a slower hosted runner, reached 96-99% of
the whole-app test run and was cancelled by its 15 minute limit (GitHub reports a timeout as
"cancelled"). No test had failed. The limit is a hang guard, not a speed gate, so it was raised to 25.

This pins that value inside a sensible band, and pins that the other jobs and the three required check
names are untouched. It reads the workflow text rather than parsing YAML so it needs no extra dependency.
"""
import pathlib
import re

WORKFLOW = pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _jobs() -> dict[str, str]:
    text = WORKFLOW.read_text()
    section = text[text.index("\njobs:\n") + len("\njobs:\n"):]
    parts = re.split(r"(?m)^  ([a-z0-9-]+):\n", section)
    jobs = {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}
    assert jobs, "read no jobs from ci.yml"
    return jobs


def _timeout(body: str) -> int:
    return int(re.search(r"(?m)^    timeout-minutes: (\d+)\s*$", body).group(1))


def test_the_three_required_checks_still_exist():
    assert {"backend-tests", "frontend-tests", "e2e-tests"} <= set(_jobs())


def test_the_backend_job_has_room_above_a_slow_runner_but_still_stops_a_hang():
    minutes = _timeout(_jobs()["backend-tests"])
    assert 20 <= minutes <= 30, minutes          # a healthy run is ~11; a slow one ~15; a hang must still stop


def test_the_other_jobs_keep_their_limits():
    jobs = _jobs()
    assert _timeout(jobs["frontend-tests"]) == 10
    assert _timeout(jobs["e2e-tests"]) == 15


def test_the_backend_job_still_runs_the_whole_app_suite_under_coverage():
    body = _jobs()["backend-tests"]
    # Keep full-suite coverage as well as the explicit settings that ensure
    # subprocesses measure branches using the same configuration as pytest.
    flags = '--cov-config="$PWD/pyproject.toml" --cov-branch --cov-report=term-missing'
    assert f"pytest --cov=app {flags} 2>&1 | tee app-tests.log" in body
    assert body.count(f"{flags} --cov-fail-under=95") == 6
    assert "set -o pipefail" in body
    assert "Coverage subprocess branch/config regression" in body
    assert "PASS child process in another cwd records both branch arcs" in body
