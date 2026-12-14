"""Replay frozen pre-authorization checks separately from completed live runs."""
import shutil

import pytest


# These tests are themselves hashed in historical manifests. Keep the tests,
# manifests, approval records and one-shot locks intact. Only redirect the
# working directory of the five offline preparation checks, never live tests.
_PREPARATION = {
    "test_a11_v2_launch.py::test_real_frozen_launcher_inputs_and_read_only_prepare": "LAUNCH",
    "test_a11_v3_launch.py::test_frozen_core_shared_contract_and_budget": "REAL_ROOT",
    "test_a11_v4_two_stage.py::test_price_budget_and_preparation_freeze": None,
    "test_a11_v4_two_stage.py::test_preflight_exercises_real_fixture_tools_only": None,
    "test_a11_native_rule_report.py::test_offline_report_uses_same_bounded_manager_and_remains_unreviewed": None,
}


@pytest.fixture(autouse=True)
def historical_preparation(request, monkeypatch):
    case = request.node.path.name + "::" + request.node.name
    if case == "test_real_smoke.py::test_prepare_cli_does_not_call_configured_unavailable_endpoint":
        # Windows child stderr must match the parent subprocess text decoder.
        import locale
        monkeypatch.setenv("PYTHONIOENCODING", locale.getpreferredencoding(False))
    if case not in _PREPARATION:
        return
    module = request.module
    launcher = module.m
    source = launcher.ROOT
    target = request.getfixturevalue("tmp_path") / source.name
    target.mkdir()
    for path in source.iterdir():
        if path.is_file() and path.suffix in {".json", ".txt"} and path.name != "approval.json":
            shutil.copyfile(path, target / path.name)
    monkeypatch.setattr(launcher, "ROOT", target)
    if alias := _PREPARATION[case]:
        monkeypatch.setattr(module, alias, target)
    # No substitution of REPO, checksum functions, tools, or scoring.
