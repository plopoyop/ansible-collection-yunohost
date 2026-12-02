"""Helpers to run YunoHost regen-conf from Ansible modules."""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import fnmatch
import glob
import logging
import os
import shutil

REDACTED = "<redacted>"
PENDING_CONF_DIR = "/var/cache/yunohost/regenconf/pending"


class RegenConfError(Exception):
    """tools_regen_conf raised; carries the errors logged before it did."""

    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


class _ErrorCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.errors = []

    def emit(self, record):
        self.errors.append(record.getMessage())


def clean_hook_pending_dirs(names):
    """Remove the pending dirs of custom hooks (``<category>_<suffix>``).

    regen-conf only cleans the pending dirs of the categories it is given, then
    refuses to run a hook whose pending dir already exists ("Folder ... already
    exists"): a hook that failed (or wrote into its own dir) would otherwise
    break every later regeneration of its category.
    """
    for name in names:
        for path in glob.glob(os.path.join(PENDING_CONF_DIR, "%s_*" % name)):
            shutil.rmtree(path, ignore_errors=True)


def run_regen(tools_regen_conf, names, force=False, dry_run=False, with_diff=False):
    """Run tools_regen_conf and return (result, errors).

    regen-conf does not raise when a hook fails (unless all hooks of every
    category fail): it only logs the error on the ``yunohost.*`` loggers, so
    error records are collected while it runs. Raises RegenConfError if
    tools_regen_conf raises.
    """
    clean_hook_pending_dirs(names)
    collector = _ErrorCollector()
    yunohost_logger = logging.getLogger("yunohost")
    yunohost_logger.addHandler(collector)
    try:
        result = tools_regen_conf(
            names=list(names), with_diff=with_diff, force=force, dry_run=dry_run
        )
    except Exception as e:
        raise RegenConfError(collector.errors + [str(e)]) from e
    finally:
        yunohost_logger.removeHandler(collector)
        clean_hook_pending_dirs(names)
    return result or {}, collector.errors


def files_by_state(result, state):
    """Return {category: {path: status}} for the "applied" or "pending" files."""
    out = {}
    for category, infos in result.items():
        files = infos.get(state) or {}
        if files:
            out[category] = {path: f.get("status") for path, f in files.items()}
    return out


def build_regen_diff(result, exclude=()):
    """Build an Ansible diff list from a with_diff regen-conf result."""
    diffs = []
    for infos in result.values():
        for path, f in sorted((infos.get("applied") or {}).items()):
            if "diff" not in f:
                continue
            body = f["diff"]
            if any(fnmatch.fnmatch(path, pattern) for pattern in exclude):
                body = REDACTED + "\n"
            diffs.append(
                {
                    "before_header": path,
                    "after_header": path,
                    "prepared": "--- %s\n+++ %s\n%s" % (path, path, body),
                }
            )
    return diffs
