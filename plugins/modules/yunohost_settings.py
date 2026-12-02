#!/usr/bin/python
# -*- coding: utf-8 -*-

# Copyright: (c) 2026, plopoyop
# GNU General Public License v2.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-2.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
---
module: yunohost_settings
short_description: Manage YunoHost global settings
version_added: "1.0.0"
description:
  - Get or set global configuration settings for a YunoHost server.
  - Supports security, email, network, and miscellaneous settings.
  - Only changed settings are applied (idempotent).
options:
  settings:
    description:
      - Dictionary of settings to apply.
      - Only settings that differ from the current state will be changed.
      - Settings shown only when another one is enabled (e.g. C(smtp_relay_host) with
        C(smtp_relay_enabled), C(tmpfs_max_size) with C(tmpfs_enabled)) are ignored by
        YunoHost while that toggle is off. Set the toggle in the same call.
      - "Security: C(admin_strength), C(user_strength) (select: 1-4), C(passwordless_sudo) (bool),
        C(security_experimental_enabled) (bool)."
      - "SSH: C(ssh_port) (int), C(ssh_compatibility) (select: intermediate, modern, paranoid),
        C(ssh_password_authentication) (bool). C(paranoid) requires an OpenSSH 9+ client:
        older clients, including the Ansible controller, can no longer connect."
      - "NGINX: C(nginx_redirect_to_https) (bool), C(nginx_compatibility) (select: intermediate, modern)."
      - "Postfix: C(postfix_compatibility) (select: intermediate, modern)."
      - "Webadmin: C(webadmin_allowlist_enabled) (bool), C(webadmin_allowlist) (tags)."
      - "Portal: C(portal_allow_edit_email), C(portal_allow_edit_email_alias),
        C(portal_allow_edit_email_forward) (bool)."
      - "Email: C(pop3_enabled), C(smtp_allow_ipv6), C(smtp_relay_enabled), C(enable_blocklists) (bool),
        C(smtp_relay_host), C(smtp_relay_user) (str), C(smtp_relay_port) (int),
        C(smtp_relay_password) (password), C(smtp_backup_mx_domains),
        C(smtp_backup_mx_emails_whitelisted) (str)."
      - "Network: C(dns_exposure) (select: both, ipv4, ipv6), C(dns_custom_resolvers_enabled) (bool),
        C(dns_custom_resolvers_list) (tags, at least two resolvers)."
      - "TLS passthrough: C(tls_passthrough_enabled) (bool), C(tls_passthrough_list)
        (tags, C(DOMAIN;DESTINATION;DESTPORT) items)."
      - "Misc: C(backup_compress_tar_archives) (bool)."
      - "Storage: C(tmpfs_enabled) (bool), C(tmpfs_max_size) (str, e.g. C(25%), C(2G), C(512M)).
        Switching tmpfs on or off takes effect after a reboot. C(tmpfs_enabled=false) is
        never stored (it is the default) and is read back from the current C(/tmp) mount,
        so it reports a change on every run while C(/tmp) is still a tmpfs mount."
      - "Tags options take a list or a comma-separated string. Select options take their
        choice key as a string or number."
      - "C(root_password) and C(root_password_confirm) are not supported (never read back)."
      - Password values (e.g. C(smtp_relay_password)) are masked in the output; use C(no_log)
        on the task to also hide them from the module invocation.
    required: true
    type: dict
author:
  - plopoyop
"""

EXAMPLES = r"""
- name: Configure SSH settings
  plopoyop.yunohost.yunohost_settings:
    settings:
      ssh_port: 2222
      ssh_password_authentication: false

- name: Configure SMTP relay
  plopoyop.yunohost.yunohost_settings:
    settings:
      smtp_relay_enabled: true
      smtp_relay_host: smtp.relay.example.com
      smtp_relay_port: 587
      smtp_relay_user: relay_user
      smtp_relay_password: relay_password

- name: Harden password policy
  plopoyop.yunohost.yunohost_settings:
    settings:
      admin_strength: 3
      user_strength: 2

- name: Enable HTTPS redirect and modern TLS
  plopoyop.yunohost.yunohost_settings:
    settings:
      nginx_redirect_to_https: true
      nginx_compatibility: modern
"""

RETURN = r"""
changed_settings:
  description: Dictionary of settings that were actually changed (old -> new).
  type: dict
  returned: always
  sample: {"ssh_port": {"before": 22, "after": 2222}}
current_settings:
  description: Current values for the requested settings after the operation.
  type: dict
  returned: always
  sample: {"ssh_port": 2222}
"""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.plopoyop.yunohost.plugins.module_utils.yunohost import (
    build_diff,
    check_yunohost,
    init_yunohost,
)


CONFIG_TOML_PATH = "/usr/share/yunohost/config_global.toml"

# Always read back as "" by YunoHost
UNSUPPORTED_SETTINGS = ("root_password", "root_password_confirm")
READONLY_TYPES = ("alert", "display_text", "markdown", "button")
MASK = "********"
YES = ("1", "yes", "y", "true", "t", "on")
NO = ("0", "no", "n", "false", "f", "off")


def _build_key_path_map():
    """Build a mapping of option_id -> full key path (panel.section.option).

    Parses the TOML config definition file directly to avoid triggering
    ConfigPanel form evaluation, which raises KeyError on conditional options
    (e.g. smtp_relay_host depends on smtp_relay_enabled).
    """
    import toml

    config = toml.load(CONFIG_TOML_PATH)
    key_map = {}
    for panel_id, panel in config.items():
        if not isinstance(panel, dict):
            continue
        for section_key, section in panel.items():
            if not isinstance(section, dict):
                continue
            # section_key is "panel.section", extract section_id
            parts = section_key.split(".")
            section_id = parts[-1] if parts else section_key
            for option_key, option in section.items():
                if not isinstance(option, dict) or "type" not in option:
                    continue
                # option_key is "panel.section.option", extract option_id
                option_parts = option_key.split(".")
                option_id = option_parts[-1] if option_parts else option_key
                key_map[option_id] = "%s.%s.%s" % (panel_id, section_id, option_id)
    return key_map


def _build_type_map():
    """Build a mapping of option_id -> option type from the TOML definition."""
    import toml

    config = toml.load(CONFIG_TOML_PATH)
    types = {}
    for panel in config.values():
        if not isinstance(panel, dict):
            continue
        for section in panel.values():
            if not isinstance(section, dict):
                continue
            for option_key, option in section.items():
                if isinstance(option, dict) and "type" in option:
                    types[option_key.split(".")[-1]] = option["type"]
    return types


def _mask(settings, secret_keys):
    return {k: (MASK if k in secret_keys else v) for k, v in settings.items()}


def _get_current_value(settings_get, full_key):
    """Read the current value of a single setting by its full key path."""
    try:
        return settings_get(key=full_key)
    except Exception:
        return None


def _normalize_value(value, option_type=None):
    """Normalize a value the way YunoHost stores it (bool -> int, select -> str, tags)."""
    if isinstance(value, bool):
        return 1 if value else 0
    if option_type == "select" and isinstance(value, int):
        return str(value)
    if option_type == "number" and isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    if option_type == "boolean" and isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in YES:
            return 1
        if lowered in NO:
            return 0
    if option_type == "tags":
        if value is None:
            return ""
        items = value if isinstance(value, list) else str(value).split(",")
        return ",".join(str(i).strip() for i in items if str(i).strip())
    if isinstance(value, str):
        return value.strip()
    return value


def main():
    module = AnsibleModule(
        argument_spec=dict(
            settings=dict(type="dict", required=True),
        ),
        supports_check_mode=True,
    )

    check_yunohost(module)

    desired = module.params["settings"]

    try:
        lock = init_yunohost()

        from yunohost.settings import settings_get, settings_set

        try:
            # Build option_id -> full key path mapping from the TOML definition
            key_path_map = _build_key_path_map()
            type_map = _build_type_map()

            # Validate requested settings
            for key in desired:
                if key not in key_path_map:
                    module.fail_json(
                        msg="Unknown setting '%s'. Available: %s"
                        % (key, ", ".join(sorted(key_path_map.keys()))),
                    )
                if type_map.get(key) in READONLY_TYPES:
                    module.fail_json(msg="Setting '%s' is read-only" % key)
                if key in UNSUPPORTED_SETTINGS:
                    module.fail_json(
                        msg="Setting '%s' is write-only and cannot be managed "
                        "idempotently" % key,
                    )

            # Read current values — some may fail if they depend on a
            # conditional toggle that is currently off (e.g. smtp_relay_host
            # is unreadable when smtp_relay_enabled=false). We store None
            # for those, which will always diff against the desired value.
            current = {}
            for key in desired:
                current[key] = _get_current_value(settings_get, key_path_map[key])

            # Compute diff
            changed_settings = {}
            for key, desired_value in desired.items():
                normalized = _normalize_value(desired_value, type_map.get(key))
                current_value = current.get(key)
                if current_value != normalized:
                    changed_settings[key] = {
                        "before": current_value,
                        "after": normalized,
                    }

            secret_keys = {k for k in desired if type_map.get(k) == "password"}
            masked_changes = {
                k: ({"before": MASK, "after": MASK} if k in secret_keys else v)
                for k, v in changed_settings.items()
            }

            if not changed_settings:
                module.exit_json(
                    changed=False,
                    changed_settings={},
                    current_settings=_mask(current, secret_keys),
                )

            if module.check_mode:
                module.exit_json(
                    changed=True,
                    changed_settings=masked_changes,
                    current_settings=_mask(current, secret_keys),
                )

            # Apply all changed settings at once using the `args` parameter.
            # This is required because settings_set evaluates visibility
            # conditions (e.g. smtp_relay_host has visible="smtp_relay_enabled")
            # and needs all related values in the context at the same time.
            from urllib.parse import urlencode

            args_dict = {
                key: changed_settings[key]["after"] for key in changed_settings
            }
            settings_set(args=urlencode(args_dict))

            # Re-read changed settings
            final = {}
            for key in desired:
                final[key] = _get_current_value(settings_get, key_path_map[key])

            module.exit_json(
                changed=True,
                changed_settings=masked_changes,
                current_settings=_mask(final, secret_keys),
                diff=build_diff(
                    {k: v["before"] for k, v in masked_changes.items()},
                    {k: v["after"] for k, v in masked_changes.items()},
                    header="yunohost settings",
                ),
            )

        finally:
            lock.release()

    except Exception as e:
        import traceback

        module.fail_json(msg="%s\n%s" % (e, traceback.format_exc()))


if __name__ == "__main__":
    main()
