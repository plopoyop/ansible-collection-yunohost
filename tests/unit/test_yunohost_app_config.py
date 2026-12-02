"""Unit tests for the plopoyop.yunohost.yunohost_app_config module."""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import copy
import json
import sys
from urllib.parse import parse_qs
from unittest.mock import MagicMock

import pytest
import yaml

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


MASK = "********"
ENV_VALUE = "AWS_ACCESS_KEY_ID=old\nAWS_SECRET_ACCESS_KEY=oldsecret"


class FakeBaseOption:
    """Mirrors yunohost.utils.form.BaseInputOption.normalize."""

    @staticmethod
    def normalize(value, option={}):
        return value.strip() if isinstance(value, str) else value


class FakeBooleanOption:
    """Mirrors yunohost.utils.form.BooleanOption.normalize."""

    @staticmethod
    def normalize(value, option={}):
        value = str(value).strip().lower()
        yes, no = option.get("yes", 1), option.get("no", 0)
        if value in {"1", "yes", "y", "true", "t", "on", str(yes).lower()}:
            return yes
        if value in {"0", "no", "n", "false", "f", "off", str(no).lower()}:
            return no
        if value in ("none", ""):
            return None
        raise ValueError("app_argument_choice_invalid value=%s" % value)


class FakeNumberOption:
    @staticmethod
    def normalize(value, option={}):
        if isinstance(value, int):
            return value
        value = str(value).strip()
        if value.isdigit():
            return int(value)
        if value == "":
            return None
        raise ValueError("invalid_number")


class FakeTagsOption:
    @staticmethod
    def normalize(value, option={}):
        if isinstance(value, list):
            return ",".join(str(v) for v in value)
        return (value or "").strip().strip(",")


class FakeColorOption:
    @staticmethod
    def normalize(value, option={}):
        return value.strip() if isinstance(value, str) else value


FAKE_OPTIONS = {
    "color": FakeColorOption,
    "string": FakeBaseOption,
    "text": FakeBaseOption,
    "password": FakeBaseOption,
    "boolean": FakeBooleanOption,
    "number": FakeNumberOption,
    "tags": FakeTagsOption,
}

PANEL = {
    "panels": [
        {
            "id": "main",
            "sections": [
                {
                    "id": "general",
                    "options": [
                        {"id": "info", "type": "alert"},
                        {"id": "repository", "type": "string", "value": "s3:old"},
                        {"id": "on_calendar", "type": "string", "value": "Daily"},
                        {"id": "retries", "type": "number", "value": 3},
                        {"id": "theme", "type": "color", "value": "#f00"},
                        {"id": "label", "type": "string", "value": "100"},
                    ],
                },
                {
                    "id": "content",
                    "options": [
                        {"id": "conf", "type": "boolean", "value": 1},
                        {"id": "apps", "type": "tags", "value": "all"},
                    ],
                },
                {
                    "id": "advanced",
                    "options": [
                        {
                            "id": "environment",
                            "type": "text",
                            "redact": True,
                            "value": ENV_VALUE,
                        },
                        {
                            "id": "forget_policy",
                            "type": "string",
                            "value": "--keep-daily 7",
                            "default": "--keep-daily 7",
                        },
                        {
                            "id": "stop_apps",
                            "type": "boolean",
                            "yes": "yes",
                            "no": "no",
                            "value": "yes",
                        },
                    ],
                },
            ],
        },
        {
            "id": "extra",
            "sections": [
                {
                    "id": "misc",
                    "options": [
                        {"id": "token", "type": "password", "value": "oldtoken"},
                        {
                            "id": "locked",
                            "type": "string",
                            "readonly": True,
                            "value": "x",
                        },
                        {"id": "upload", "type": "file", "value": None},
                        {
                            "id": "init_pw",
                            "type": "string",
                            "bind": "null",
                            "value": None,
                        },
                        {
                            "id": "computed",
                            "type": "string",
                            "bind": "null",
                            "value": "v",
                        },
                    ],
                }
            ],
        },
    ]
}


COLOR_NAMES = {"red": "#f00"}


def helper_read_back(value):
    """Mirrors _ynh_app_config_show: single-quoted YAML with doubled newlines."""
    quoted = value.replace("'", "''").replace("\n", "\n\n")
    return yaml.safe_load("v: '%s'" % quoted)["v"]


def validate(option, value):
    """Mirrors the pydantic validation done when YunoHost assigns a form value."""
    if option["type"] == "color":
        return COLOR_NAMES.get(value, value)
    if option["type"] == "tags":
        return ",".join(v.strip() for v in value.split(",") if v.strip())
    return value


class FakeInstance:
    def __init__(self, option):
        self.option = option

    def normalize(self, value, instance):
        return FAKE_OPTIONS[self.option["type"]].normalize(value, self.option)


class FakeForm(dict):
    def __init__(self, options):
        super().__init__()
        self.options = options

    def __setitem__(self, key, value):
        super().__setitem__(key, validate(self.options[key], value))


class FakeApp:
    """Config panel state: full=True returns typed values, set applies args per panel."""

    def __init__(self, panel=None, ignored=()):
        self.panel = copy.deepcopy(panel or PANEL)
        self.ignored = set(ignored)
        self.set_calls = []

    def panel_class(self):
        options = {o["id"]: o for _, o in self._options()}

        class FakeModel:
            def get_option(self, key):
                return FakeInstance(options[key])

        class FakeAppConfigPanel:
            def __init__(self, app):
                pass

            def _get_config_panel(self):
                return FakeModel(), FakeForm(options)

        return FakeAppConfigPanel

    def _options(self):
        for panel in self.panel["panels"]:
            for section in panel["sections"]:
                for option in section["options"]:
                    yield panel["id"], option

    def config_get(self, app, full=False, **kwargs):
        assert full
        return copy.deepcopy(self.panel)

    def config_set(self, app, key=None, args=None, **kwargs):
        self.set_calls.append(
            (key, {k: v[0] for k, v in parse_qs(args, keep_blank_values=True).items()})
        )
        values = self.set_calls[-1][1]
        for panel_id, option in self._options():
            if (
                panel_id == key
                and option["id"] in values
                and option["id"] not in self.ignored
            ):
                normalize = FAKE_OPTIONS[option["type"]].normalize
                stored = validate(option, normalize(values[option["id"]], option))
                option["value"] = normalize(helper_read_back(str(stored)), option)


@pytest.fixture
def fake_app():
    return FakeApp()


@pytest.fixture
def mock_yunohost(monkeypatch, fake_app):
    """Inject yunohost mocks into sys.modules."""
    mock_pkg = MagicMock()
    mock_app = MagicMock()
    mock_pkg.app = mock_app

    modules = {
        "moulinette": MagicMock(),
        "yunohost": mock_pkg,
        "yunohost.app": mock_app,
    }
    for mod_name, mod_mock in modules.items():
        monkeypatch.setitem(sys.modules, mod_name, mod_mock)

    mock_app.app_config_get.side_effect = fake_app.config_get
    mock_app.app_config_set.side_effect = fake_app.config_set
    mock_app._get_AppConfigPanel.side_effect = lambda: (fake_app.panel_class(), None)
    return mock_app


@pytest.fixture
def ansible_module(monkeypatch):
    """Patch exit_json and fail_json on AnsibleModule."""
    monkeypatch.setattr(basic.AnsibleModule, "exit_json", exit_json)
    monkeypatch.setattr(basic.AnsibleModule, "fail_json", fail_json)


def _get_mod():
    fqcn = "ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_app_config"
    if fqcn in sys.modules:
        return sys.modules[fqcn]
    import ansible_collections.plopoyop.yunohost.plugins.modules.yunohost_app_config as mod

    return mod


def _run_module(args):
    set_module_args({"name": "restic", **args})
    mod = _get_mod()
    mod.check_yunohost = MagicMock()
    mod.init_yunohost = MagicMock(return_value=MagicMock())
    mod.main()


def _exit(args):
    with pytest.raises(AnsibleExitJson) as result:
        _run_module(args)
    return result.value.args[0]


def _fail(args):
    with pytest.raises(AnsibleFailJson) as result:
        _run_module(args)
    return result.value.args[0]


# ---------------------------------------------------------------------------
# Apply settings
# ---------------------------------------------------------------------------


class TestApplySettings:
    def test_change_single_setting(self, mock_yunohost, ansible_module, fake_app):
        data = _exit({"settings": {"stop_apps": False}})

        assert data["changed"] is True
        assert data["app"] == "restic"
        assert data["changed_settings"]["stop_apps"] == {"before": "yes", "after": "no"}
        assert data["current_settings"]["stop_apps"] == "no"
        assert fake_app.set_calls == [("main", {"stop_apps": "false"})]

    def test_partial_apply_reports_changed(
        self, mock_yunohost, ansible_module, fake_app
    ):
        calls = []

        def config_set(app, key=None, args=None, **kwargs):
            calls.append(key)
            if key == "main":
                raise Exception("validate__ failed")

        mock_yunohost.app_config_set.side_effect = config_set

        data = _fail(
            {"settings": {"stop_apps": False}, "secret_settings": {"token": "t2"}}
        )

        assert calls == ["extra", "main"]
        assert data["changed"] is True
        assert data["applied_panels"] == ["extra"]

    def test_bind_null_with_getter_managed(
        self, mock_yunohost, ansible_module, fake_app, tmp_path, monkeypatch
    ):
        scripts = tmp_path / "restic" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "config").write_text("get__computed() {\n    echo v\n}\n")
        monkeypatch.setattr(_get_mod(), "APPS_DIR", str(tmp_path))

        assert _exit({"settings": {"computed": "v"}})["changed"] is False

    @pytest.mark.parametrize(
        "script,content",
        [
            ("config", "get__computed() { echo v; }\n"),
            ("config", "function get__computed {\n  echo v\n}\n"),
            ("_common.sh", "get__computed() {\n  echo v\n}\n"),
        ],
    )
    def test_getter_forms_detected(self, tmp_path, monkeypatch, script, content):
        scripts = tmp_path / "restic" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / script).write_text(content)
        mod = _get_mod()
        monkeypatch.setattr(mod, "APPS_DIR", str(tmp_path))

        assert mod._has_getter("restic", {"id": "computed"}) is True
        assert mod._has_getter("restic", {"id": "comp"}) is False

    def test_bind_function_getter(self):
        mod = _get_mod()

        assert mod._has_getter("restic", {"id": "x", "bind": "env(FOO)"}) is True

    def test_multiline_text_idempotent(self, mock_yunohost, ansible_module, fake_app):
        env = "A=1\n\n# group\n  B=2\nC=3"
        assert _exit({"secret_settings": {"environment": env}})["changed"] is True

        assert _exit({"secret_settings": {"environment": env}})["changed"] is False
        assert len(fake_app.set_calls) == 1

    def test_failure_without_write_not_changed(self, mock_yunohost, ansible_module):
        mock_yunohost.app_config_set.side_effect = Exception("reload failed")

        data = _fail({"settings": {"stop_apps": False}})

        assert data["changed"] is False
        assert data["applied_panels"] == []

    def test_raw_script_output_not_echoed(self, mock_yunohost, ansible_module):
        class FakeYunohostError(Exception):
            key = "hook_json_return_error"

        mock_yunohost.app_config_get.side_effect = FakeYunohostError(
            "Contenu brut : environment: 'AWS_SECRET=xyz'"
        )

        data = _fail({"settings": {"stop_apps": False}})

        assert "xyz" not in data["msg"]
        assert "could not parse" in data["msg"]

    def test_unreadable_multiline_rejected(self, mock_yunohost, ansible_module):
        data = _fail({"secret_settings": {"environment": "KEY=AKIA\n---\nS=z"}})

        assert "cannot read back" in data["msg"]
        assert "AKIA" not in data["msg"]

    def test_whole_panel_resent(self, mock_yunohost, ansible_module, fake_app):
        env = "A=1\n\nB=2"
        _exit({"secret_settings": {"environment": env}})
        fake_app.set_calls.clear()

        _exit(
            {"settings": {"stop_apps": False}, "secret_settings": {"environment": env}}
        )

        assert fake_app.set_calls == [
            ("main", {"stop_apps": "false", "environment": env})
        ]

    def test_error_after_write_reports_changed(
        self, mock_yunohost, ansible_module, fake_app
    ):
        class YunohostValidationError(Exception):
            key = "service_unknown"

        def config_set(app, key=None, args=None, **kwargs):
            fake_app.config_set(app, key=key, args=args)
            raise YunohostValidationError("service_unknown")

        mock_yunohost.app_config_set.side_effect = config_set

        assert _fail({"settings": {"on_calendar": "03:30"}})["changed"] is True

    def test_read_back_failure_reports_changed(
        self, mock_yunohost, ansible_module, fake_app
    ):
        reads = []

        def config_get(app, full=False, **kwargs):
            reads.append(1)
            if len(reads) > 1:
                raise Exception("app_config_unable_to_read")
            return fake_app.config_get(app, full=full)

        mock_yunohost.app_config_get.side_effect = config_get

        data = _fail({"settings": {"on_calendar": "03:30"}})

        assert data["changed"] is True
        assert data["applied_panels"] == ["main"]

    def test_validation_error_not_changed(self, mock_yunohost, ansible_module):
        class YunohostValidationError(Exception):
            pass

        mock_yunohost.app_config_set.side_effect = YunohostValidationError("bad")

        data = _fail({"settings": {"on_calendar": "never"}})

        assert data["changed"] is False

    def test_one_call_per_panel(self, mock_yunohost, ansible_module, fake_app):
        data = _exit(
            {
                "settings": {"stop_apps": False, "forget_policy": "--prune"},
                "secret_settings": {"token": "newtoken"},
            }
        )

        assert set(data["changed_settings"]) == {"stop_apps", "forget_policy", "token"}
        assert sorted(fake_app.set_calls) == [
            ("extra", {"token": "newtoken"}),
            ("main", {"forget_policy": "--prune", "stop_apps": "false"}),
        ]

    def test_diff_returned(self, mock_yunohost, ansible_module):
        diff = _exit({"settings": {"forget_policy": "--prune"}})["diff"]

        assert "--keep-daily 7" in diff["before"]
        assert "--prune" in diff["after"]
        assert diff["before_header"] == "app config: restic"

    def test_not_applied_fails(self, mock_yunohost, ansible_module, fake_app):
        fake_app.ignored = {"on_calendar"}

        data = _fail({"settings": {"on_calendar": "03:30"}})

        assert data["changed"] is True
        assert "did not apply on_calendar" in data["msg"]


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


class TestIdempotency:
    @pytest.mark.parametrize(
        "settings",
        [
            {"conf": True},
            {"conf": "yes"},
            {"conf": 1},
            {"stop_apps": True},
            {"stop_apps": "true"},
            {"retries": 3},
            {"retries": "3"},
            {"apps": "all"},
            {"apps": ["all"]},
            {"forget_policy": "--keep-daily 7"},
            {"theme": "red"},
            {"theme": "#f00"},
            {"label": 100},
            {"apps": "all, "},
        ],
    )
    def test_no_change_when_settings_match(
        self, mock_yunohost, ansible_module, fake_app, settings
    ):
        data = _exit({"settings": settings})

        assert data["changed"] is False
        assert data["changed_settings"] == {}
        assert fake_app.set_calls == []

    def test_second_run_unchanged(self, mock_yunohost, ansible_module, fake_app):
        settings = {
            "stop_apps": False,
            "apps": ["conf ", " data"],
            "retries": 5,
            "theme": "red",
            "label": 7,
        }
        assert _exit({"settings": settings})["changed"] is True

        assert _exit({"settings": settings})["changed"] is False
        assert len(fake_app.set_calls) == 1

    def test_trailing_newline_ignored(self, mock_yunohost, ansible_module, fake_app):
        """YAML block scalars add a trailing newline that YunoHost strips."""
        data = _exit({"secret_settings": {"environment": ENV_VALUE + "\n"}})

        assert data["changed"] is False
        assert fake_app.set_calls == []

    def test_partial_change(self, mock_yunohost, ansible_module, fake_app):
        data = _exit({"settings": {"conf": 1, "on_calendar": "03:30"}})

        assert list(data["changed_settings"]) == ["on_calendar"]
        assert fake_app.set_calls == [("main", {"conf": "1", "on_calendar": "03:30"})]


# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


class TestSecrets:
    def test_redact_option_masked_in_output(
        self, mock_yunohost, ansible_module, fake_app
    ):
        new_env = "AWS_ACCESS_KEY_ID=new\nAWS_SECRET_ACCESS_KEY=newsecret"

        data = _exit({"secret_settings": {"environment": new_env}})

        assert data["changed"] is True
        assert data["changed_settings"]["environment"] == {
            "before": MASK,
            "after": MASK,
        }
        assert data["current_settings"]["environment"] == MASK
        assert "secret" not in json.dumps(data)
        assert fake_app.set_calls == [("main", {"environment": new_env})]

    def test_redact_option_through_settings_rejected(
        self, mock_yunohost, ansible_module, fake_app
    ):
        data = _fail({"settings": {"environment": "X=1", "token": "t"}})

        assert "environment, token hold secrets" in data["msg"]
        assert fake_app.set_calls == []

    def test_secret_settings_masked(self, mock_yunohost, ansible_module):
        """A non-redact option passed through secret_settings is masked too."""
        repo = "s3:https://user:pass@s3.example.com/bucket"

        data = _exit({"secret_settings": {"repository": repo}})

        assert data["changed_settings"]["repository"] == {
            "before": MASK,
            "after": MASK,
        }
        assert data["current_settings"]["repository"] == MASK
        assert "pass@" not in json.dumps(data)

    def test_secret_settings_override_settings(
        self, mock_yunohost, ansible_module, fake_app
    ):
        _exit(
            {
                "settings": {"forget_policy": "--keep-daily 1"},
                "secret_settings": {"forget_policy": "--keep-daily 2"},
            }
        )

        assert fake_app.set_calls == [("main", {"forget_policy": "--keep-daily 2"})]

    def test_secrets_masked_when_unchanged(self, mock_yunohost, ansible_module):
        data = _exit({"settings": {"conf": 1}})

        assert data["changed"] is False
        assert data["current_settings"]["environment"] == MASK
        assert data["current_settings"]["token"] == MASK

    def test_invalid_secret_value_not_echoed(self, mock_yunohost, ansible_module):
        data = _fail({"secret_settings": {"stop_apps": "s3cret"}})

        assert "Invalid value for option 'stop_apps'" in data["msg"]
        assert "s3cret" not in data["msg"]

    def test_secret_scrubbed_from_errors(self, mock_yunohost, ansible_module):
        mock_yunohost.app_config_set.side_effect = Exception("rejected newtoken")

        data = _fail({"secret_settings": {"token": "newtoken"}})

        assert "newtoken" not in data["msg"]
        assert MASK in data["msg"]


# ---------------------------------------------------------------------------
# check_mode
# ---------------------------------------------------------------------------


class TestCheckMode:
    def test_check_mode_with_changes(self, mock_yunohost, ansible_module, fake_app):
        data = _exit({"settings": {"stop_apps": False}, "_ansible_check_mode": True})

        assert data["changed"] is True
        assert "stop_apps" in data["changed_settings"]
        assert "diff" in data
        assert fake_app.set_calls == []

    def test_check_mode_no_changes(self, mock_yunohost, ansible_module, fake_app):
        data = _exit({"settings": {"stop_apps": True}, "_ansible_check_mode": True})

        assert data["changed"] is False
        assert fake_app.set_calls == []


# ---------------------------------------------------------------------------
# Unmanageable values
# ---------------------------------------------------------------------------


class TestUnmanageable:
    @pytest.mark.parametrize(
        "key,reason",
        [
            ("info", "read-only"),
            ("locked", "read-only"),
            ("upload", "file option"),
            ("init_pw", "write-only"),
        ],
    )
    def test_rejected(self, mock_yunohost, ansible_module, fake_app, key, reason):
        data = _fail({"settings": {key: "x"}})

        assert reason in data["msg"]
        assert fake_app.set_calls == []

    def test_null_value(self, mock_yunohost, ansible_module):
        assert "null" in _fail({"settings": {"on_calendar": None}})["msg"]

    def test_empty_value_with_default(self, mock_yunohost, ansible_module):
        data = _fail({"settings": {"forget_policy": ""}})

        assert "cannot be emptied" in data["msg"]

    def test_empty_value_without_default(self, mock_yunohost, ansible_module, fake_app):
        assert _exit({"settings": {"on_calendar": ""}})["changed"] is True
        assert fake_app.set_calls == [("main", {"on_calendar": ""})]


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestErrorHandling:
    def test_config_set_failure(self, mock_yunohost, ansible_module):
        mock_yunohost.app_config_set.side_effect = Exception(
            "Invalid value for stop_apps"
        )

        data = _fail({"settings": {"stop_apps": False}})

        assert data["failed"] is True
        assert "Invalid value" in data["msg"]

    def test_no_config_panel(self, mock_yunohost, ansible_module):
        # app_config_get returns {} when the app has no panel (API interface)
        mock_yunohost.app_config_get.side_effect = lambda app, full=False, **kw: {}

        data = _fail({"name": "myapp", "settings": {"foo": "bar"}})

        assert "has no config panel" in data["msg"]

    def test_no_config_panel_ignored(self, mock_yunohost, ansible_module):
        mock_yunohost.app_config_get.side_effect = lambda app, full=False, **kw: {}

        data = _exit(
            {"name": "myapp", "settings": {"foo": "bar"}, "ignore_unavailable": True}
        )

        assert data["changed"] is False
        assert data["skipped_settings"] == ["foo"]

    def test_unknown_setting_key(self, mock_yunohost, ansible_module):
        data = _fail({"settings": {"nonexistent": "value"}})

        assert "Unknown setting" in data["msg"]
        assert "nonexistent" in data["msg"]

    def test_missing_yunohost_package(self, ansible_module, monkeypatch):
        set_module_args({"name": "restic", "settings": {"stop_apps": False}})
        mod = _get_mod()

        import ansible_collections.plopoyop.yunohost.plugins.module_utils.yunohost as mu

        monkeypatch.setattr(mu, "HAS_YUNOHOST", False)
        mod.check_yunohost = mu.check_yunohost

        with pytest.raises(AnsibleFailJson) as result:
            mod.main()

        assert "YunoHost" in result.value.args[0]["msg"]


# ---------------------------------------------------------------------------
# ignore_unavailable
# ---------------------------------------------------------------------------


class TestIgnoreUnavailable:
    def test_skip_unavailable_settings(self, mock_yunohost, ansible_module):
        data = _exit(
            {
                "settings": {"stop_apps": False, "nonexistent": "x"},
                "ignore_unavailable": True,
            }
        )

        assert data["changed"] is True
        assert "stop_apps" in data["changed_settings"]
        assert data["skipped_settings"] == ["nonexistent"]
