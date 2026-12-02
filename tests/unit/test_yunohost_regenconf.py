"""Unit tests for the plopoyop.yunohost.yunohost_regenconf module."""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import json
import logging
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


CATEGORIES = {"yunohost", "nginx", "postfix", "ssh", "nginx_custom"}

PREVIEW = {
    "nginx": {
        "applied": {
            "/etc/nginx/conf.d/security.conf.inc": {
                "status": "updated",
                "diff": "@@ -1 +1 @@\n-old\n+new\n",
            }
        },
        "pending": {},
    },
    "postfix": {
        "applied": {
            "/etc/postfix/sasl_passwd": {
                "status": "updated",
                "diff": "@@ -1 +1 @@\n-[relay]:587 u:old\n+[relay]:587 u:s3cret\n",
            }
        },
        "pending": {},
    },
}

PENDING_ONLY = {
    "ssh": {
        "applied": {},
        "pending": {"/etc/ssh/sshd_config": {"status": "modified"}},
    }
}


def fake_regen(preview, final=None, preview_errors=(), final_errors=()):
    hook_logger = logging.getLogger("yunohost.hook")

    def side_effect(names, with_diff=False, force=False, dry_run=False):
        for error in preview_errors if dry_run else final_errors:
            hook_logger.error(error)
        if dry_run:
            return preview
        return final if final is not None else preview

    return side_effect


@pytest.fixture
def mock_yunohost(monkeypatch):
    mock_pkg = MagicMock()
    mock_tools = MagicMock()
    mock_hook = MagicMock()
    mock_pkg.tools = mock_tools
    mock_pkg.hook = mock_hook
    for mod_name, mod_mock in {
        "moulinette": MagicMock(),
        "yunohost": mock_pkg,
        "yunohost.tools": mock_tools,
        "yunohost.hook": mock_hook,
    }.items():
        monkeypatch.setitem(sys.modules, mod_name, mod_mock)
    mock_hook.hook_list.return_value = {"hooks": set(CATEGORIES)}
    return mock_tools


@pytest.fixture
def ansible_module(monkeypatch):
    monkeypatch.setattr(basic.AnsibleModule, "exit_json", exit_json)
    monkeypatch.setattr(basic.AnsibleModule, "fail_json", fail_json)


def _get_mod():
    fqcn = "ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_regenconf"
    if fqcn in sys.modules:
        return sys.modules[fqcn]
    import ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_regenconf as mod

    return mod


def _run(args):
    set_module_args(args)
    mod = _get_mod()
    mod.check_yunohost = MagicMock()
    mod.init_yunohost = MagicMock(return_value=MagicMock())
    mod.main()


def _regen_calls(mock_tools):
    return [c.kwargs["dry_run"] for c in mock_tools.tools_regen_conf.call_args_list]


class TestRegenconf:
    def test_nothing_to_do(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen({})

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx"]})

        data = result.value.args[0]
        assert data["changed"] is False
        assert data["applied"] == {}
        assert _regen_calls(mock_yunohost) == [True]

    def test_apply(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PREVIEW)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx", "postfix"], "force": True})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["applied"]["nginx"] == {
            "/etc/nginx/conf.d/security.conf.inc": "updated"
        }
        assert _regen_calls(mock_yunohost) == [True, False]
        real = mock_yunohost.tools_regen_conf.call_args_list[1].kwargs
        assert real["names"] == ["nginx", "postfix"]
        assert real["force"] is True

    def test_all_categories(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen({})

        with pytest.raises(AnsibleExitJson):
            _run({})

        assert mock_yunohost.tools_regen_conf.call_args.kwargs["names"] == []

    def test_check_mode(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PREVIEW)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx"], "_ansible_check_mode": True})

        assert result.value.args[0]["changed"] is True
        assert _regen_calls(mock_yunohost) == [True]

    def test_diff_with_redaction(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PREVIEW)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx", "postfix"], "_ansible_diff": True})

        diff = result.value.args[0]["diff"]
        by_path = {d["before_header"]: d["prepared"] for d in diff}
        assert "+new" in by_path["/etc/nginx/conf.d/security.conf.inc"]
        assert "s3cret" not in by_path["/etc/postfix/sasl_passwd"]
        assert "<redacted>" in by_path["/etc/postfix/sasl_passwd"]

    def test_no_diff_by_default(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PREVIEW)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx"]})

        assert "diff" not in result.value.args[0]

    def test_pending(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PENDING_ONLY)

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["ssh"]})

        data = result.value.args[0]
        assert data["changed"] is False
        assert data["pending"] == {"ssh": {"/etc/ssh/sshd_config": "modified"}}

    def test_fail_on_pending(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(PENDING_ONLY)

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["ssh"], "fail_on_pending": True})

        assert "untouched" in result.value.args[0]["msg"]

    def test_hook_error_in_dry_run(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            PREVIEW, preview_errors=["Could not execute hook 99-nginx_custom"]
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["nginx"]})

        data = result.value.args[0]
        assert "nothing was applied" in data["msg"]
        assert data["hook_errors"] == ["Could not execute hook 99-nginx_custom"]
        assert _regen_calls(mock_yunohost) == [True]

    def test_hook_error_while_applying(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            PREVIEW, final_errors=["nginx -t failed"]
        )

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["nginx"]})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["hook_errors"] == ["nginx -t failed"]

    def test_hook_error_ignored(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            PREVIEW, preview_errors=["boom"], final_errors=["boom"]
        )

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx"], "fail_on_hook_error": False})

        assert result.value.args[0]["changed"] is True

    def test_unknown_category(self, mock_yunohost, ansible_module):
        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["apache"]})

        assert "Unknown regen-conf categories: apache" in result.value.args[0]["msg"]
        mock_yunohost.tools_regen_conf.assert_not_called()

    def test_regen_exception(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = Exception("regenconf_failed")

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["nginx"]})

        assert "regenconf_failed" in result.value.args[0]["msg"]

    def test_diff_only_requested_with_diff_mode(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen({})

        with pytest.raises(AnsibleExitJson):
            _run({"names": ["nginx"]})

        assert mock_yunohost.tools_regen_conf.call_args.kwargs["with_diff"] is False

    def test_binary_diff_falls_back(self, mock_yunohost, ansible_module):
        calls = []

        def side_effect(names, with_diff=False, force=False, dry_run=False):
            calls.append(with_diff)
            if with_diff:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")
            return {}

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["postfix"], "_ansible_diff": True})

        assert result.value.args[0]["changed"] is False
        assert calls == [True, False]

    def test_real_run_exception(self, mock_yunohost, ansible_module):
        def side_effect(names, with_diff=False, force=False, dry_run=False):
            if not dry_run:
                logging.getLogger("yunohost.hook").error("hook failed")
                raise Exception("regenconf_failed")
            return PREVIEW

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["nginx"]})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["hook_errors"] == ["hook failed", "regenconf_failed"]

    def test_ignored_errors_returned(self, mock_yunohost, ansible_module):
        mock_yunohost.tools_regen_conf.side_effect = fake_regen(
            PREVIEW, final_errors=["boom"]
        )

        with pytest.raises(AnsibleExitJson) as result:
            _run({"names": ["nginx"], "fail_on_hook_error": False})

        assert result.value.args[0]["hook_errors"] == ["boom"]

    def test_real_run_exception_after_ignored_errors(
        self, mock_yunohost, ansible_module
    ):
        def side_effect(names, with_diff=False, force=False, dry_run=False):
            if dry_run:
                logging.getLogger("yunohost.hook").error("preview error")
                return PREVIEW
            raise Exception("regenconf_failed")

        mock_yunohost.tools_regen_conf.side_effect = side_effect

        with pytest.raises(AnsibleFailJson) as result:
            _run({"names": ["nginx"], "fail_on_hook_error": False})

        data = result.value.args[0]
        assert data["changed"] is True
        assert data["hook_errors"] == ["preview error", "regenconf_failed"]
        assert "applied" in data
