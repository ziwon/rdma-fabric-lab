"""Verdicts for deliberate breaks and their repairs, after the normal manifest checks."""

from pathlib import Path

from . import manifest


def problems(directory: Path, spec: Path, name: str | None = None, must_fail: tuple[str, ...] = (), *,
             may_fail: tuple[str, ...] = (), skip_after: dict[str, tuple[str, ...]] | None = None,
             classes: dict[str, tuple[str, ...]] | None = None) -> list[str]:
    """By default every other check must pass. A repair has no break and no exceptions."""
    found = manifest.problems(directory)
    if found:
        return found
    data = manifest.read(directory)
    if not manifest.matches_spec(data, manifest.load_spec(spec)):
        return [f"run does not match {spec}"]
    status = "failed" if name else "passed"
    if not data["finished_at"] or data["status"] != status or (manifest.deliberate_break_of(data) or {}).get("name") != name:
        return [f"expected a finalized {status} run with break {name or 'none'}"]
    checks = {check["id"]: check for check in data["checks"]}
    skipped = set()
    for trigger, ids in (skip_after or {}).items():
        if checks.get(trigger, {}).get("status") == "failed":
            skipped.update(ids)
    for key in must_fail:
        if key not in checks or checks[key]["status"] != "failed":
            found.append(f"{key}: expected failed")
    for key, check in checks.items():
        if check["status"] == "passed":
            continue
        if key in skipped and check["status"] == "not_run" and check["failure_class"] == "not-attempted":
            continue
        if (key not in must_fail and key not in may_fail) or check["status"] != "failed":
            found.append(f"{key}: unexpected {check['status']}")
            continue
        allowed = (classes or {}).get(key, ("assertion-failed",))
        if check["failure_class"] not in allowed or not check["evidence"]:
            found.append(f"{key}: expected {' or '.join(allowed)} with evidence, got {check['failure_class']}")
    return found
