"""Exercise the acceptance scripts in a temporary tree with no guests, network or real make targets."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path("tests/integration/qemu-lab")


def executable(path, body):
    path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
    path.chmod(0o755)


def isolated_acceptance(tmp_path, script, **overrides):
    harness = tmp_path / HARNESS
    harness.mkdir(parents=True)
    for src in (ROOT / HARNESS).glob("*.sh"):
        shutil.copy(src, harness)
    tools = tmp_path / ".venv/bin"
    tools.mkdir(parents=True)
    executable(harness / "lab.sh", '[[ $1 == inventories ]] && echo "base override" || exit 9')
    executable(tools / "make", """
echo "$LAB_PROFILE $* ${RFL_QEMU_ONLY:-unset}" >> "$TRACE"
[[ $1 != "$FAIL" ]] || exit 2
""")
    executable(tools / "pgrep", '[[ $BUSY != 1 ]] || echo "100 qemu-system-x86_64 -name other"; exit "$PGREP_RC"')
    if script == "acceptance-all.sh":
        executable(harness / "acceptance-track-a.sh", 'echo child >> "$TRACE"; exit 2')
    trace = tmp_path / "calls"
    trace.touch()
    env = dict(PATH=f"{tools}:/usr/bin:/bin", HOME=str(tmp_path), LAB_ROOT=str(tmp_path / "state"),
               TRACE=str(trace), FAIL="lab-up", BUSY="0", PGREP_RC="1") | overrides
    result = subprocess.run(["bash", str(harness / script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    steps = next((tmp_path / ".lab" / Path(script).stem).glob("*/steps.tsv")).read_text()
    return result, trace.read_text(), steps


@pytest.mark.parametrize("script", ["acceptance-track-a.sh", "acceptance-k8s.sh", "acceptance-ha.sh", "acceptance-cel1.sh"])
def test_failed_boot_is_logged_and_only_shutdown_can_follow(tmp_path, script):
    result, calls, steps = isolated_acceptance(tmp_path, script)
    assert result.returncode != 0 and "lab-up\t0\t2\t" in steps
    assert "lab-up 1" in calls
    after = calls.split("lab-up 1\n")[1].splitlines()
    assert after and all(" lab-down " in line for line in after)
    assert "bootstrap" not in steps and "fleet-k8s" not in steps


def test_a_successful_boot_still_needs_verified_forwards(tmp_path):
    result, calls, steps = isolated_acceptance(tmp_path, "acceptance-track-a.sh", FAIL="")
    assert result.returncode != 0 and "check-forwards\t0\t9\t" in steps
    assert "bootstrap" not in calls and "k8s" not in calls


@pytest.mark.parametrize(("busy", "rc"), [("1", "0"), ("0", "2")])
def test_all_stops_before_any_profile_when_guests_exist_or_the_scan_fails(tmp_path, busy, rc):
    result, calls, steps = isolated_acceptance(tmp_path, "acceptance-all.sh", BUSY=busy, PGREP_RC=rc)
    assert result.returncode != 0 and "no-guests-before-lab" in steps
    assert calls == "" and "acceptance-track-a" not in steps


def test_failed_profile_prevents_collect_and_next_profile(tmp_path):
    result, calls, steps = isolated_acceptance(tmp_path, "acceptance-all.sh")
    assert result.returncode != 0 and "child" in calls
    assert "collect" not in steps and "acceptance-ha" not in steps
    assert "lab lab-down" in calls
