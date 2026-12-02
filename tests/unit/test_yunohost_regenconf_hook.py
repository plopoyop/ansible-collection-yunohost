"""Unit tests for the plopoyop.yunohost.yunohost_regenconf_hook module."""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import json
import logging
import os
import sys
from unittest.mock import MagicMock

import pytest

from ansible.module_utils import basic
from ansible.module_utils.common.text.converters import to_bytes


def set_module_args(args):
    """Prepare arguments for AnsibleModule (compatible with Ansible >= 2.20)."""
    args_json = json.dumps({"ANSIBLE_MODULE_ARGS": args})
    basic._ANSIBLE_ARGS = to_bytes(args_json)
    basic._ANSIBLE_PROFILE = "legacy"


class AnsibleExitJson(SystemExit):
    """Exception to capture exit_json."""

    pass


class AnsibleFailJson(SystemExit):
    """Exception to capture fail_json."""

    pass


def exit_json(*args, **kwargs):
    if "changed" not in kwargs:
        kwargs["changed"] = False
    raise AnsibleExitJson(kwargs)


def fail_json(*args, **kwargs):
    kwargs["failed"] = True
    raise AnsibleFailJson(kwargs)


HOOK = '#!/bin/bash\n[[ "$1" == "pre" ]] || exit 0\necho ok\n'
NEW_HOOK = '#!/bin/bash\n[[ "$1" == "pre" ]] || exit 0\necho new\n'
APPLIED = {
    "nginx": {"applied": {"/etc/nginx/conf.d/security.conf.inc": {"status": "updated"}}}
}


def fake_regen(preview=None, final=None, preview_errors=(), final_errors=()):
    """Return a tools_regen_conf side effect logging errors like YunoHost hooks do."""
    hook_logger = logging.getLogger("yunohost.hook")

    def side_effect(names, with_diff=False, force=False, dry_run=False):
        for error in preview_errors if dry_run else final_errors:
            hook_logger.error(error)
        if dry_run:
            return preview or {}
        return final if final is not None else (preview or {})

    return side_effect


def sequence(*steps):
    """Side effect returning one step per call: (result, errors) or an exception."""
    hook_logger = logging.getLogger("yunohost.hook")
    steps = list(steps)

    def side_effect(names, with_diff=False, force=False, dry_run=False):
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        result, errors = step
        for error in errors:
            hook_logger.error(error)
        return result

    return side_effect


@pytest.fixture
def mock_yunohost(monkeypatch):
    mock_pkg = MagicMock()
    mock_tools = MagicMock()
    mock_pkg.tools = mock_tools
    for mod_name, mod_mock in {
        "moulinette": MagicMock(),
        "yunohost": mock_pkg,
        "yunohost.tools": mock_tools,
    }.items():
        monkeypatch.setitem(sys.modules, mod_name, mod_mock)
    mock_tools.tools_regen_conf.side_effect = fake_regen(APPLIED)
    return mock_tools


@pytest.fixture
def ansible_module(monkeypatch):
    monkeypatch.setattr(basic.AnsibleModule, "exit_json", exit_json)
    monkeypatch.setattr(basic.AnsibleModule, "fail_json", fail_json)


def _get_mod():
    fqcn = (
        "ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_regenconf_hook"
    )
    if fqcn in sys.modules:
        return sys.modules[fqcn]
    import ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_regenconf_hook as mod

    return mod


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """Fake hook, core hook and apps directories."""
    hook_dir = tmp_path / "hooks.d"
    core_dir = tmp_path / "core"
    apps_dir = tmp_path / "apps"
    for d in (hook_dir, core_dir, apps_dir):
        d.mkdir()
    for core in ("01-yunohost", "15-nginx", "19-postfix"):
        (core_dir / core).write_text("")
    mod = _get_mod()
    monkeypatch.setattr(mod, "HOOK_DIR", str(hook_dir))
    monkeypatch.setattr(mod, "CORE_HOOK_DIR", str(core_dir))
    monkeypatch.setattr(mod, "APPS_DIR", str(apps_dir))
    monkeypatch.setattr(mod, "REGENCONF_FILE", str(tmp_path / "regenconf.yml"))
    import ansible_collections.plopoyop.yunohost.plugins.module_utils.regenconf as utils

    monkeypatch.setattr(utils, "PENDING_CONF_DIR", str(tmp_path / "pending"))
    return hook_dir, apps_dir


def _run(args):
    set_module_args({"category": "nginx", "name": "test", **args})
    mod = _get_mod()
    mod.check_yunohost = MagicMock()
    mod.init_yunohost = MagicMock(return_value=MagicMock())
    mod.main()


def _regen_calls(mock_tools):
    return [c.kwargs["dry_run"] for c in mock_tools.tools_regen_conf.call_args_list]


# ---------------------------------------------------------------------------
# Hook file management
# ---------------------------------------------------------------------------


class TestHookFile:
    def test_create(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        data = result.value.args[0]
        path = hook_dir / "99-nginx_test"
        assert data["changed"] is True
        assert data["path"] == str(path)
        assert data["hook_name"] == "nginx_test"
        assert path.read_text() == HOOK
        assert os.stat(path).st_mode & 0o777 == 0o700
        assert data["applied"] == {
            "nginx": {"/etc/nginx/conf.d/security.conf.inc": "updated"}
        }
        assert _regen_calls(mock_yunohost) == [True, True, False]
        call = mock_yunohost.tools_regen_conf.call_args_list[2]
        assert call.kwargs["names"] == ["nginx"]

    def test_unchanged(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)
        path.chmod(0o700)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["changed"] is False
        mock_yunohost.tools_regen_conf.assert_not_called()

    def test_mode_change(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)
        path.chmod(0o755)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["changed"] is True
        assert os.stat(path).st_mode & 0o777 == 0o700

    def test_content_change_diff(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)
        path.chmod(0o700)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": NEW_HOOK})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["diff"]["before"] == HOOK
        assert data["diff"]["after"] == NEW_HOOK
        assert path.read_text() == NEW_HOOK

    def test_check_mode(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK, "_ansible_check_mode": True})

        assert result.value.args[0]["changed"] is True
        assert not (hook_dir / "99-nginx_test").exists()
        mock_yunohost.tools_regen_conf.assert_not_called()

    def test_priority_change(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        old = hook_dir / "50-nginx_test"
        old.write_text(HOOK)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK, "priority": 60})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["removed"] == [str(old)]
        assert not old.exists()
        assert (hook_dir / "60-nginx_test").read_text() == HOOK

    def test_mode_as_number(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs

        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK, "mode": 0o750})

        assert os.stat(hook_dir / "99-nginx_test").st_mode & 0o777 == 0o750

    def test_same_hook_with_extension_removed(
        self, mock_yunohost, ansible_module, dirs
    ):
        hook_dir, _ = dirs
        stray = hook_dir / "99-nginx_test.sh"
        stray.write_text(HOOK)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["removed"] == [str(stray)]
        assert not stray.exists()

    def test_other_hooks_untouched(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        other = hook_dir / "99-nginx_test_other"
        other.write_text(HOOK)

        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK})

        assert other.exists()

    def test_absent(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"state": "absent"})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["removed"] == [str(path)]
        assert not path.exists()
        assert _regen_calls(mock_yunohost) == [True, True, False]

    def test_absent_missing(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleExitJson) as result:
            _run({"state": "absent"})

        assert result.value.args[0]["changed"] is False
        mock_yunohost.tools_regen_conf.assert_not_called()


# ---------------------------------------------------------------------------
# Regeneration
# ---------------------------------------------------------------------------


class TestRegen:
    def test_no_regen(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK, "regen": False})

        assert result.value.args[0]["changed"] is True
        mock_yunohost.tools_regen_conf.assert_not_called()

    def test_nothing_to_apply_still_runs_post(
        self, mock_yunohost, ansible_module, dirs
    ):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen({})

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["changed"] is True
        assert _regen_calls(mock_yunohost) == [True, True, False]

    def test_post_only_error_rolls_back(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []), ({}, []), ({}, ["post failed"]), ({}, [])
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["hook_errors"] == ["post failed"]
        assert list(hook_dir.iterdir()) == []

    def test_pending_reported(self, mock_yunohost, ansible_module, dirs):
        pending = {
            "nginx": {"applied": {}, "pending": {"/etc/x": {"status": "modified"}}}
        }
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(pending)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK})

        assert result.value.args[0]["pending"] == {"nginx": {"/etc/x": "modified"}}

    def test_stale_file_removed(self, mock_yunohost, ansible_module, dirs, tmp_path):
        hook_dir, _ = dirs
        (hook_dir / "99-nginx_test").write_text(HOOK)
        created = tmp_path / "extra.conf"
        created.write_text("from the hook")
        stale = {
            "nginx": {"applied": {}, "pending": {str(created): {"status": "modified"}}}
        }
        forgotten = {
            "nginx": {"applied": {str(created): {"status": "forget-about-it"}}}
        }
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []), (stale, []), (forgotten, [])
        )

        with pytest.raises(AnsibleExitJson) as result:
            _run({"state": "absent"})

        assert not created.exists()
        assert result.value.args[0]["applied"] == {
            "nginx": {str(created): "forget-about-it"}
        }

    @pytest.mark.parametrize(
        "baseline_status,preview_status",
        [("managed", "modified"), (None, "unmanaged")],
    )
    def test_not_stale_files_kept(
        self,
        mock_yunohost,
        ansible_module,
        dirs,
        tmp_path,
        baseline_status,
        preview_status,
    ):
        kept = tmp_path / "kept.conf"
        kept.write_text("content")
        baseline = (
            {"nginx": {"applied": {str(kept): {"status": baseline_status}}}}
            if baseline_status
            else {}
        )
        preview = {
            "nginx": {"applied": {}, "pending": {str(kept): {"status": preview_status}}}
        }
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            (baseline, []), (preview, []), (preview, [])
        )

        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK})

        assert kept.read_text() == "content"

    def test_manually_modified_file_kept(
        self, mock_yunohost, ansible_module, dirs, tmp_path
    ):
        modified = tmp_path / "nginx.conf"
        modified.write_text("edited by hand")
        pending = {
            "nginx": {"applied": {}, "pending": {str(modified): {"status": "modified"}}}
        }
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(pending)

        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK})

        assert modified.read_text() == "edited by hand"

    def test_force_passed(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK, "force": True})

        for call in mock_yunohost.tools_regen_conf.call_args_list:
            assert call.kwargs["force"] is True


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------


class TestRollback:
    def test_pre_hook_error_restores_previous(
        self, mock_yunohost, ansible_module, dirs
    ):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)
        path.chmod(0o700)
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            APPLIED, preview_errors=["Could not execute hook 99-nginx_test"]
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": NEW_HOOK})

        data = result.value.args[0]
        assert "restored" in data["msg"]
        assert data["hook_errors"] == ["Could not execute hook 99-nginx_test"]
        assert data["changed"] is False
        assert path.read_text() == HOOK
        assert os.stat(path).st_mode & 0o777 == 0o700
        assert _regen_calls(mock_yunohost) == [True, True]

    def test_pre_hook_error_removes_new_hook(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            APPLIED, preview_errors=["boom"]
        )

        with pytest.raises(AnsibleFailJson):
            _run({"content": HOOK})

        assert list(hook_dir.iterdir()) == []

    def test_post_hook_error_regenerates_again(
        self, mock_yunohost, ansible_module, dirs
    ):
        hook_dir, _ = dirs
        old = hook_dir / "50-nginx_test"
        old.write_text(HOOK)
        old.chmod(0o700)
        calls = []

        def side_effect(names, with_diff=False, force=False, dry_run=False):
            calls.append(dry_run)
            if len(calls) == 3:
                logging.getLogger("yunohost.hook").error("nginx -t failed")
            return APPLIED

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": NEW_HOOK})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["hook_errors"] == ["nginx -t failed"]
        assert data["rollback_errors"] == []
        assert "regenerated" in data["msg"]
        assert calls == [True, True, False, False]
        assert [p.name for p in hook_dir.iterdir()] == ["50-nginx_test"]
        assert old.read_text() == HOOK

    def test_baseline_exception_changes_nothing(
        self, mock_yunohost, ansible_module, dirs
    ):
        hook_dir, _ = dirs
        mock_yunohost.tools_regen_conf.side_effect = Exception("regenconf_failed")

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        data = result.value.args[0]
        assert "nothing was changed" in data["msg"]
        assert "regenconf_failed" in data["hook_errors"]
        assert list(hook_dir.iterdir()) == []
        assert _regen_calls(mock_yunohost) == [True]

    def test_preview_exception_keeps_logged_errors(
        self, mock_yunohost, ansible_module, dirs
    ):
        hook_dir, _ = dirs

        def side_effect(names, with_diff=False, force=False, dry_run=False):
            if mock_yunohost.tools_regen_conf.call_count == 2:
                logging.getLogger("yunohost.hook").error("hook failed")
                raise Exception("regenconf_failed")
            return {}

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        data = result.value.args[0]
        assert data["hook_errors"] == ["hook failed", "regenconf_failed"]
        assert data["changed"] is False
        assert list(hook_dir.iterdir()) == []

    def test_real_run_exception_reverts_through_regen(
        self, mock_yunohost, ansible_module, dirs, tmp_path
    ):
        hook_dir, _ = dirs
        old = hook_dir / "99-nginx_test"
        old.write_text(HOOK)
        old.chmod(0o700)
        conf = tmp_path / "security.conf.inc"
        conf.write_text("original")
        created = tmp_path / "extra.conf"
        regenconf = tmp_path / "regenconf.yml"
        regenconf.write_text("hashes: original")
        applied = {
            "nginx": {
                "applied": {
                    str(conf): {"status": "updated"},
                    str(created): {"status": "created"},
                }
            }
        }
        rollback_state = {}

        def real_run(names, with_diff=False, force=False, dry_run=False):
            calls.append(dry_run)
            if len(calls) == 3:
                conf.write_text("broken")
                created.write_text("broken")
                regenconf.write_text("hashes: broken")
                raise Exception("regenconf_failed")
            if len(calls) == 4:
                rollback_state["hook"] = old.read_text()
                rollback_state["created_exists"] = created.exists()
                conf.write_text("original")
                regenconf.write_text("hashes: after rollback")
                return {"nginx": {"applied": {str(conf): {"status": "updated"}}}}
            return {} if len(calls) == 1 else applied

        calls = []
        mock_yunohost.tools_regen_conf.side_effect = real_run

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": NEW_HOOK})

        data = result.value.args[0]
        assert data["changed"] is True
        assert "regenconf_failed" in data["hook_errors"]
        assert data["rollback_errors"] == []
        assert calls == [True, True, False, False]
        assert rollback_state == {"hook": HOOK, "created_exists": False}
        assert conf.read_text() == "original"
        assert regenconf.read_text() == "hashes: after rollback"

    def test_unmanaged_file_restored(
        self, mock_yunohost, ansible_module, dirs, tmp_path
    ):
        unmanaged = tmp_path / "custom.conf"
        unmanaged.write_text("admin content")
        unmanaged.chmod(0o640)
        regenconf = tmp_path / "regenconf.yml"
        regenconf.write_text("hashes: original")
        applied = {"nginx": {"applied": {str(unmanaged): {"status": "new"}}}}
        during_rollback = []

        def side_effect(names, with_diff=False, force=False, dry_run=False):
            calls.append(dry_run)
            if len(calls) == 3:
                unmanaged.write_text("from the hook")
                unmanaged.chmod(0o644)
                regenconf.write_text("hashes: hook")
                logging.getLogger("yunohost.hook").error("post failed")
            if len(calls) == 4:
                during_rollback.append(unmanaged.read_text())
            return {} if len(calls) in (1, 4) else applied

        calls = []
        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        assert during_rollback == ["admin content"]
        assert unmanaged.read_text() == "admin content"
        assert os.stat(unmanaged).st_mode & 0o777 == 0o640
        assert regenconf.read_text() == "hashes: original"
        assert "not reloaded" in result.value.args[0]["rollback_errors"][0]

    def test_rollback_errors_reported(self, mock_yunohost, ansible_module, dirs):
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []),
            (APPLIED, []),
            (APPLIED, ["nginx -t failed"]),
            (
                {
                    "nginx": {
                        "applied": {},
                        "pending": {
                            "/etc/nginx/conf.d/security.conf.inc": {
                                "status": "modified"
                            }
                        },
                    }
                },
                ["still broken"],
            ),
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        data = result.value.args[0]
        assert "rollback reported errors" in data["msg"]
        assert data["rollback_errors"][0] == "still broken"
        assert "/etc/nginx/conf.d/security.conf.inc" in data["rollback_errors"][1]

    def test_rollback_exception_reported(self, mock_yunohost, ansible_module, dirs):
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []), ({}, []), ({}, ["boom"]), Exception("rollback_failed")
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        assert "rollback_failed" in result.value.args[0]["rollback_errors"]

    def test_hook_pending_dirs_cleaned(
        self, mock_yunohost, ansible_module, dirs, tmp_path
    ):
        pending = tmp_path / "pending"
        (pending / "nginx_test" / "sub").mkdir(parents=True)
        (pending / "nginx_other").mkdir()
        (pending / "nginx").mkdir()
        seen = []

        def side_effect(names, with_diff=False, force=False, dry_run=False):
            seen.append(sorted(p.name for p in pending.iterdir()))
            (pending / "nginx_test").mkdir()
            return {}

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleExitJson):
            _run({"content": HOOK})

        assert seen == [["nginx"]] * 3
        assert sorted(p.name for p in pending.iterdir()) == ["nginx"]

    def test_absent_rollback_recreates_hook(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        path = hook_dir / "99-nginx_test"
        path.write_text(HOOK)
        path.chmod(0o700)
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []), (APPLIED, []), (APPLIED, ["boom"]), ({}, [])
        )

        with pytest.raises(AnsibleFailJson):
            _run({"state": "absent"})

        assert path.read_text() == HOOK
        assert os.stat(path).st_mode & 0o777 == 0o700

    def test_errors_ignored(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            APPLIED, final_errors=["warning only"]
        )

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK, "fail_on_hook_error": False})

        assert (hook_dir / "99-nginx_test").exists()
        assert result.value.args[0]["hook_errors"] == ["warning only"]

    def test_preview_errors_ignored(self, mock_yunohost, ansible_module, dirs):
        mock_yunohost.tools_regen_conf.side_effect = sequence(
            ({}, []), (APPLIED, ["boom"]), (APPLIED, [])
        )

        with pytest.raises(AnsibleExitJson) as result:
            _run({"content": HOOK, "fail_on_hook_error": False})

        assert result.value.args[0]["changed"] is True
        assert _regen_calls(mock_yunohost) == [True, True, False]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


class TestValidation:
    @pytest.mark.parametrize("name", ["bad-name", "bad.name", "Bad", "_x"])
    def test_invalid_name(self, mock_yunohost, ansible_module, dirs, name):
        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK, "name": name})

        assert "Invalid name" in result.value.args[0]["msg"]

    @pytest.mark.parametrize("priority", [5, 100])
    def test_priority_range(self, mock_yunohost, ansible_module, dirs, priority):
        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK, "priority": priority})

        assert "between 10 and 99" in result.value.args[0]["msg"]

    def test_priority_not_after_core(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK, "priority": 15})

        assert "higher than 15" in result.value.args[0]["msg"]

    def test_unknown_category(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK, "category": "apache"})

        assert "Unknown category" in result.value.args[0]["msg"]

    def test_name_ends_with_app_id(self, mock_yunohost, ansible_module, dirs):
        _, apps_dir = dirs
        (apps_dir / "test").mkdir()

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": HOOK})

        assert "installed app ID 'test'" in result.value.args[0]["msg"]

    def test_syntax_error(self, mock_yunohost, ansible_module, dirs):
        hook_dir, _ = dirs

        with pytest.raises(AnsibleFailJson) as result:
            _run({"content": "#!/bin/bash\nif then\n"})

        assert "syntax error" in result.value.args[0]["msg"]
        assert list(hook_dir.iterdir()) == []
        mock_yunohost.tools_regen_conf.assert_not_called()

    def test_content_required(self, mock_yunohost, ansible_module, dirs):
        with pytest.raises(AnsibleFailJson) as result:
            _run({})

        assert "content" in result.value.args[0]["msg"]
