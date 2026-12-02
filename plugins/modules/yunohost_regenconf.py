#!/usr/bin/python
# -*- coding: utf-8 -*-

# Copyright: (c) 2026, plopoyop
# GNU General Public License v2.0+ (see LICENSE or https://www.gnu.org/licenses/gpl-2.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
---
module: yunohost_regenconf
short_description: Regenerate YunoHost system configuration (regen-conf)
version_added: "1.1.0"
description:
  - Run C(yunohost tools regen-conf) for some or all configuration categories.
  - A dry run is done first; the real regeneration only runs when files would change,
    so services are not reloaded needlessly.
  - In check mode, only the dry run is done. YunoHost dry runs are not entirely free of side
    effects - they execute the C(pre) phase of conf_regen hooks (which only write to the
    pending directory), record the C(/etc/ssh/sshd_config) hash the first time C(ssh) is
    processed, and run the C(0032_firewall_config) migration when O(names) is empty or
    contains C(nftables).
  - Hook failures are only logged by YunoHost; this module turns them into a task failure.
    When a hook fails during the dry run, nothing is applied.
options:
  names:
    description:
      - Categories to regenerate (e.g. C(nginx), C(postfix), C(ssh)).
      - Hooks named C(<category>_<suffix>) run along with their category.
      - An empty list regenerates all categories.
    type: list
    elements: str
    default: []
  force:
    description:
      - Overwrite files that were manually modified.
      - "C(/etc/ssh/sshd_config) is only overwritten when C(ssh) is explicitly listed in O(names)."
    type: bool
    default: false
  fail_on_pending:
    description:
      - Fail when some files are left untouched by regen-conf (manually modified or removed).
    type: bool
    default: false
  fail_on_hook_error:
    description:
      - Fail when a conf_regen hook logs an error.
    type: bool
    default: true
  diff_exclude:
    description:
      - Glob patterns of file paths whose content is redacted in diff output.
    type: list
    elements: str
    default: ["/etc/postfix/sasl_passwd*"]
author:
  - plopoyop
"""

EXAMPLES = r"""
- name: Regenerate nginx configuration
  plopoyop.yunohost.yunohost_regenconf:
    names:
      - nginx

- name: Check that no configuration file was manually modified
  plopoyop.yunohost.yunohost_regenconf:
    fail_on_pending: true
  check_mode: true
"""

RETURN = r"""
applied:
  description: Files that were (or would be in check mode) regenerated, by category.
  type: dict
  returned: always
  sample: {"nginx": {"/etc/nginx/conf.d/security.conf.inc": "updated"}}
pending:
  description: Files left untouched by regen-conf (manually modified or removed), by category.
  type: dict
  returned: always
  sample: {"ssh": {"/etc/ssh/sshd_config": "modified"}}
hook_errors:
  description: Errors logged by conf_regen hooks.
  type: list
  elements: str
  returned: when a hook logged an error
"""

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.plopoyop.yunohost.plugins.module_utils.regenconf import (
    RegenConfError,
    build_regen_diff,
    files_by_state,
    run_regen,
)
from ansible_collections.plopoyop.yunohost.plugins.module_utils.yunohost import (
    check_yunohost,
    init_yunohost,
)


def main():
    module = AnsibleModule(
        argument_spec=dict(
            names=dict(type="list", elements="str", default=[]),
            force=dict(type="bool", default=False),
            fail_on_pending=dict(type="bool", default=False),
            fail_on_hook_error=dict(type="bool", default=True),
            diff_exclude=dict(
                type="list", elements="str", default=["/etc/postfix/sasl_passwd*"]
            ),
        ),
        supports_check_mode=True,
    )

    check_yunohost(module)

    names = module.params["names"]
    force = module.params["force"]
    fail_on_hook_error = module.params["fail_on_hook_error"]

    try:
        lock = init_yunohost()

        from yunohost.hook import hook_list
        from yunohost.tools import tools_regen_conf

        try:
            known = hook_list("conf_regen", list_by="name")["hooks"]
            unknown = [n for n in names if n not in known]
            if unknown:
                module.fail_json(
                    msg="Unknown regen-conf categories: %s. Available: %s"
                    % (", ".join(unknown), ", ".join(sorted(known)))
                )

            try:
                preview, errors = run_regen(
                    tools_regen_conf,
                    names,
                    force=force,
                    dry_run=True,
                    with_diff=module._diff,
                )
            except RegenConfError as e:
                # YunoHost < 13 cannot diff binary files (e.g. postfix .db maps)
                if not (module._diff and isinstance(e.__cause__, UnicodeDecodeError)):
                    raise
                module.warn("Diff unavailable: a regenerated file is not text")
                preview, errors = run_regen(
                    tools_regen_conf, names, force=force, dry_run=True
                )
            applied = files_by_state(preview, "applied")
            pending = files_by_state(preview, "pending")
            result = dict(applied=applied, pending=pending)
            if module._diff:
                result["diff"] = build_regen_diff(
                    preview, module.params["diff_exclude"]
                )
            if errors:
                result["hook_errors"] = errors

            if errors and fail_on_hook_error:
                module.fail_json(
                    msg="conf_regen hooks failed during the dry run, nothing was applied",
                    **result,
                )
            for error in errors:
                module.warn("conf_regen hook error (dry run): %s" % error)

            if pending and module.params["fail_on_pending"]:
                module.fail_json(
                    msg="Some configuration files are left untouched by regen-conf",
                    **result,
                )

            if not applied or module.check_mode:
                module.exit_json(changed=bool(applied), **result)

            try:
                final, errors = run_regen(tools_regen_conf, names, force=force)
            except RegenConfError as e:
                result["hook_errors"] = result.get("hook_errors", []) + e.errors
                module.fail_json(
                    msg="regen-conf failed while applying the configuration",
                    changed=True,
                    **result,
                )
            result["applied"] = files_by_state(final, "applied")
            result["pending"] = files_by_state(final, "pending")
            if errors:
                result["hook_errors"] = errors
            else:
                result.pop("hook_errors", None)

            if errors and fail_on_hook_error:
                module.fail_json(
                    msg="conf_regen hooks failed while applying the configuration",
                    changed=True,
                    **result,
                )
            for error in errors:
                module.warn("conf_regen hook error: %s" % error)

            module.exit_json(changed=True, **result)

        finally:
            lock.release()

    except RegenConfError as e:
        module.fail_json(msg="regen-conf failed: %s" % e, hook_errors=e.errors)
    except Exception as e:
        import traceback

        module.fail_json(msg="%s\n%s" % (e, traceback.format_exc()))


if __name__ == "__main__":
    main()
