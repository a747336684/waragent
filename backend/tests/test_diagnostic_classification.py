from __future__ import annotations

from app.api._diagnostic_classification import diagnostic_flags


def _call(**updates):
    value = {
        "status": "COMPLETED",
        "seat": "WAR_MINISTER",
        "parse_errors": [],
        "validation_code": "",
        "repair_used": False,
        "frozen_command": {"degraded": False},
    }
    value.update(updates)
    return value


def test_clean_minister_is_not_problem_when_shared_monarch_command_degraded() -> None:
    problem, owns_degraded = diagnostic_flags(
        _call(frozen_command={"degraded": True})
    )
    assert problem is False
    assert owns_degraded is False


def test_monarch_owns_and_reports_degraded_frozen_command() -> None:
    problem, owns_degraded = diagnostic_flags(
        _call(seat="MONARCH", status="DEGRADED", frozen_command={"degraded": True})
    )
    assert problem is True
    assert owns_degraded is True


def test_repaired_minister_still_reports_its_own_validation_problem() -> None:
    problem, owns_degraded = diagnostic_flags(
        _call(
            repair_used=True,
            validation_code="INSUFFICIENT_RESOURCES",
            parse_errors=["INSUFFICIENT_RESOURCES: FORTIFY cost=600"],
            frozen_command={"degraded": True},
        )
    )
    assert problem is True
    assert owns_degraded is False


def test_legacy_single_leader_call_owns_degraded_command() -> None:
    problem, owns_degraded = diagnostic_flags(
        _call(seat=None, frozen_command={"degraded": True})
    )
    assert problem is True
    assert owns_degraded is True
