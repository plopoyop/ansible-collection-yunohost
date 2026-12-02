#!/usr/bin/python
# -*- coding: utf-8 -*-

# Copyright: (c) 2026, plopoyop
# GNU General Public License v2.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-2.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
---
module: yunohost_app_config
short_description: Manage YunoHost application configuration panels
version_added: "1.1.0"
description:
  - Get or set options of an installed YunoHost application's config panel.
  - Settings go through YunoHost's config panel, so the app's C(scripts/config)
    validation and side effects run as they do from the web admin.
  - Only changed settings are applied (idempotent). Values are validated by YunoHost's own
    config panel form, so they are compared as YunoHost stores them (booleans, numbers,
    tags as lists or comma-separated strings, colors, etc.).
  - Changes are applied panel by panel, in a single call per panel as the web admin does,
    so C(visible) conditions see the other values of the panel. A change YunoHost does not
    apply (e.g. option hidden by a C(visible) condition) makes the task fail, except for
    password options, which are not checked after being applied.
  - Multi-line values are compared as the app's config helper reads them back, which
    drops leading and trailing spaces of each line and treats whitespace-only lines as
    empty: such changes are not detected.
  - Read-only options, file options and write-only options (C(bind = "null") without a
    C(get__<option>) getter, whose current value cannot be read back) cannot be managed
    and make the task fail.
  - Values of options declared C(redact) or of type C(password) in the panel,
    and values passed through O(secret_settings), are never returned and are
    masked in diff output. Options declared C(redact) or C(password) must be passed
    through O(secret_settings).
  - YunoHost's operation logs only partly redact C(redact)/C(password) values: other values,
    even when passed through O(secret_settings), and multi-line redacted values (traced by
    the app's config script) can appear there in clear text.
  - When a panel is applied, all the options of that panel set by this task are sent, so
    that YunoHost does not rewrite them from their read-back value.
options:
  name:
    description:
      - The application ID (e.g. C(restic), C(nextcloud)).
    required: true
    type: str
  settings:
    description:
      - Dictionary of settings to apply, keyed by option ID.
      - Only settings that differ from the current state will be changed.
      - An empty value cannot be set on an option that has a default, YunoHost would
        replace it with the default.
    type: dict
    default: {}
  secret_settings:
    description:
      - Same as O(settings), for values that must not appear in logs or output.
      - Merged with O(settings); a key set in both takes the value from O(secret_settings).
    type: dict
    default: {}
  ignore_unavailable:
    description:
      - Skip settings that are not available in the app's config panel instead of failing.
    type: bool
    default: false
author:
  - plopoyop
"""

EXAMPLES = r"""
- name: Set restic retention policy
  plopoyop.yunohost.yunohost_app_config:
    name: restic
    settings:
      forget_policy: "--keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune"
      stop_apps: false

- name: Set restic S3 credentials
  plopoyop.yunohost.yunohost_app_config:
    name: restic
    secret_settings:
      environment: |
        AWS_ACCESS_KEY_ID={{ restic_s3_access_key_id }}
        AWS_SECRET_ACCESS_KEY={{ restic_s3_secret_access_key }}
"""

RETURN = r"""
app:
  description: The application ID that was configured.
  type: str
  returned: always
  sample: restic
changed_settings:
  description: Dictionary of settings that were actually changed (old -> new). Secret values are masked.
  type: dict
  returned: always
  sample: {"stop_apps": {"before": 1, "after": 0}}
current_settings:
  description: All current settings after the operation. Secret values are masked.
  type: dict
  returned: always
  sample: {"forget_policy": "--keep-daily 7", "environment": "********"}
applied_panels:
  description: Panels fully written before a failure (the failing panel may be partly written).
  type: list
  elements: str
  returned: on failure while applying
  sample: ["main"]
skipped_settings:
  description: Settings that were skipped because they are not available in the config panel.
  type: list
  elements: str
  returned: when ignore_unavailable is true and settings were skipped
  sample: ["unknown_option"]
"""

import os
import re

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.plopoyop.yunohost.plugins.module_utils.yunohost import (
    build_diff,
    check_yunohost,
    init_yunohost,
)

MASK = "********"
APPS_DIR = "/etc/yunohost/apps"
READONLY_TYPES = {"display_text", "markdown", "alert", "button"}


def _type(option):
    option_type = option.get("type")
    return getattr(option_type, "value", option_type)


def _read_panel(app_config_get, app):
    """Return {option_id: option} with the typed current value of each option."""
    full = app_config_get(app, full=True)
    options = {}
    for panel in full.get("panels", []):
        for section in panel.get("sections", []):
            for option in section.get("options", []):
                if option.get("id"):
                    options[option["id"]] = dict(option, panel=panel.get("id", ""))
    return options


def _is_secret(option):
    return bool(option.get("redact")) or _type(option) == "password"


def _has_getter(app, option):
    """Whether the option is read through a get__ bash function of the app scripts."""
    if "(" in str(option.get("bind") or ""):
        return True
    option_id = re.escape(option["id"])
    pattern = re.compile(
        r"(^|[\s;])(function\s+get__%s\b|get__%s\s*\(\s*\))" % (option_id, option_id),
        re.MULTILINE,
    )
    scripts_dir = os.path.join(APPS_DIR, app, "scripts")
    try:
        scripts = sorted(os.listdir(scripts_dir))
    except OSError:
        return False
    for script in scripts:
        try:
            with open(os.path.join(scripts_dir, script)) as f:
                if pattern.search(f.read()):
                    return True
        except (OSError, UnicodeDecodeError):
            continue
    return False


def _as_read_back(value):
    """Multi-line value as the config helper reads it back.

    The helper prints values as single-quoted YAML with doubled newlines, so YAML
    folding strips the indentation of continuation lines and adds a newline to
    runs of blank lines.
    """
    if not isinstance(value, str) or "\n" not in value:
        return value
    import yaml

    quoted = value.replace("'", "''").replace("\n", "\n\n")
    try:
        return yaml.safe_load("v: '%s'" % quoted)["v"]
    except yaml.YAMLError:
        # e.g. a line starting with "---": YunoHost could not read it back either
        raise ValueError("unreadable multi-line value")


def _unmanageable(app, option):
    if (
        _type(option) in READONLY_TYPES
        or "value" not in option
        or option.get("readonly")
    ):
        return "is read-only"
    if _type(option) == "file":
        return "is a file option"
    if option.get("bind") == "null" and not _has_getter(app, option):
        return 'is write-only (bind = "null" without getter, its value cannot be read back)'
    return None


def _to_arg(value):
    """Serialize a value the way the web admin sends it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(v) for v in value)
    return str(value)


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _empty(value):
    return value is None or value == ""


def _same(a, b):
    return (_empty(a) and _empty(b)) or str(_plain(a)) == str(_plain(b))


def _error_text(e, secrets):
    # The raw config script output, with every current value, is part of this error
    if getattr(e, "key", None) == "hook_json_return_error":
        return "the app's config script returned output that YunoHost could not parse"
    return _scrub(str(e), secrets)


def _scrub(text, secrets):
    for secret in secrets:
        if secret:
            text = text.replace(secret, MASK)
    return text


def _mask(settings, secret_keys):
    return {k: (MASK if k in secret_keys else v) for k, v in settings.items()}


def main():
    module = AnsibleModule(
        argument_spec=dict(
            name=dict(type="str", required=True),
            settings=dict(type="dict", default={}),
            secret_settings=dict(type="dict", default={}, no_log=True),
            ignore_unavailable=dict(type="bool", default=False),
        ),
        supports_check_mode=True,
    )

    check_yunohost(module)

    name = module.params["name"]
    desired = dict(module.params["settings"])
    desired.update(module.params["secret_settings"])
    ignore_unavailable = module.params["ignore_unavailable"]
    secrets = set()

    try:
        lock = init_yunohost()

        from urllib.parse import urlencode

        from yunohost.app import _get_AppConfigPanel, app_config_get, app_config_set

        try:
            options = _read_panel(app_config_get, name)
            if not options and desired and not ignore_unavailable:
                module.fail_json(msg="App '%s' has no config panel" % name, app=name)

            secret_keys = {k for k, o in options.items() if _is_secret(o)}
            exposed = sorted(
                k
                for k in module.params["settings"]
                if k in secret_keys and k not in module.params["secret_settings"]
            )
            if exposed:
                module.fail_json(
                    msg="Options %s hold secrets: pass them through secret_settings"
                    % ", ".join(exposed),
                    app=name,
                )
            secret_keys.update(module.params["secret_settings"])
            secrets = {
                str(v).strip() for k, v in desired.items() if k in secret_keys
            } | {str(v) for k, v in desired.items() if k in secret_keys}

            skipped_settings = []
            valid_desired = {}
            args = {}
            expected = {}
            form = None
            for key, desired_value in desired.items():
                option = options.get(key)
                if option is None:
                    if ignore_unavailable:
                        skipped_settings.append(key)
                        continue
                    module.fail_json(
                        msg="Unknown setting '%s'. Available: %s"
                        % (key, ", ".join(sorted(options))),
                        app=name,
                    )
                reason = _unmanageable(name, option)
                if reason:
                    module.fail_json(
                        msg="Option '%s' %s and cannot be managed" % (key, reason),
                        app=name,
                    )
                if desired_value is None:
                    module.fail_json(
                        msg="Option '%s' has no value (null)" % key, app=name
                    )
                if form is None:
                    # YunoHost's own form validation gives the value as it will be
                    # stored (e.g. colors as hex, tags without spaces).
                    app_config_panel = _get_AppConfigPanel()[0](name)
                    panel_model, form = app_config_panel._get_config_panel()
                args[key] = _to_arg(desired_value)
                try:
                    instance = panel_model.get_option(key)
                    form[key] = instance.normalize(args[key], instance)
                    value = form[key]
                except Exception as e:
                    module.fail_json(
                        msg="Invalid value for option '%s'%s"
                        % (key, "" if key in secret_keys else ": %s" % e),
                        app=name,
                    )
                if _empty(value) and not _empty(option.get("default")):
                    module.fail_json(
                        msg="Option '%s' cannot be emptied: YunoHost replaces an empty "
                        "value with its default" % key,
                        app=name,
                    )
                valid_desired[key] = _plain(value)
                try:
                    expected[key] = (
                        valid_desired[key]
                        if _has_getter(name, option)
                        else _as_read_back(valid_desired[key])
                    )
                except ValueError:
                    module.fail_json(
                        msg="Option '%s' has a multi-line value that YunoHost cannot "
                        "read back (line starting with '---' or '...')" % key,
                        app=name,
                    )

            current = {k: o.get("value") for k, o in options.items() if "value" in o}
            secrets |= {
                str(current[k]) for k in secret_keys if not _empty(current.get(k))
            }
            changed_settings = {}
            for key, desired_value in valid_desired.items():
                if not _same(current.get(key), expected[key]):
                    changed_settings[key] = {
                        "before": current.get(key),
                        "after": desired_value,
                    }

            masked_changes = {
                k: ({"before": MASK, "after": MASK} if k in secret_keys else v)
                for k, v in changed_settings.items()
            }

            result_extra = {}
            if skipped_settings:
                result_extra["skipped_settings"] = skipped_settings

            if not changed_settings:
                module.exit_json(
                    changed=False,
                    app=name,
                    changed_settings={},
                    current_settings=_mask(current, secret_keys),
                    **result_extra,
                )

            diff = build_diff(
                {k: v["before"] for k, v in masked_changes.items()},
                {k: v["after"] for k, v in masked_changes.items()},
                header="app config: %s" % name,
            )

            if module.check_mode:
                module.exit_json(
                    changed=True,
                    app=name,
                    changed_settings=masked_changes,
                    current_settings=_mask(current, secret_keys),
                    diff=diff,
                    **result_extra,
                )

            changed_panels = {options[key]["panel"] for key in changed_settings}
            by_panel = {}
            for key in valid_desired:
                if options[key]["panel"] in changed_panels:
                    by_panel.setdefault(options[key]["panel"], {})[key] = args[key]
            applied_panels = []
            try:
                for panel_id, values in sorted(by_panel.items()):
                    app_config_set(app=name, key=panel_id, args=urlencode(values))
                    applied_panels.append(panel_id)
            except Exception as e:
                # Errors may be raised before or after the config script wrote
                # (e.g. when reloading services): compare with a fresh read.
                try:
                    after = _read_panel(app_config_get, name)
                    changed = bool(applied_panels) or any(
                        not _same(after.get(k, {}).get("value"), current.get(k))
                        for k in changed_settings
                    )
                except Exception:
                    changed = True
                module.fail_json(
                    msg="Applying panel settings failed: %s" % _error_text(e, secrets),
                    changed=changed,
                    applied_panels=applied_panels,
                    app=name,
                )

            try:
                final_options = _read_panel(app_config_get, name)
            except Exception as e:
                module.fail_json(
                    msg="Settings applied, but reading them back failed: %s"
                    % _error_text(e, secrets),
                    changed=True,
                    applied_panels=applied_panels,
                    app=name,
                )
            final = {
                k: o.get("value") for k, o in final_options.items() if "value" in o
            }
            not_applied = sorted(
                k
                for k in changed_settings
                if _type(options[k]) != "password"
                and not _same(final.get(k), expected[k])
            )
            if not_applied:
                module.fail_json(
                    msg="YunoHost did not apply %s (hidden by a 'visible' condition, "
                    "or changed back by the app's config script?)"
                    % ", ".join(not_applied),
                    changed=True,
                    app=name,
                    changed_settings=masked_changes,
                    current_settings=_mask(final, secret_keys),
                )

            module.exit_json(
                changed=True,
                app=name,
                changed_settings=masked_changes,
                current_settings=_mask(final, secret_keys),
                diff=diff,
                **result_extra,
            )

        finally:
            lock.release()

    except Exception as e:
        import traceback

        if getattr(e, "key", None) == "hook_json_return_error":
            module.fail_json(msg=_error_text(e, secrets), app=name)
        module.fail_json(
            msg=_scrub("%s\n%s" % (e, traceback.format_exc()), secrets), app=name
        )


if __name__ == "__main__":
    main()
