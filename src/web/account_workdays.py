"""Installation-local Accounts calendar shared by chart and live quota pace."""
from datetime import date
import json
import logging
from types import MappingProxyType

from src.analysis.quota_pace import is_workday
from .process_identity import InstanceConflict
from .settings import MAX_CONFIG_BYTES, SettingsError, UserSettingsFile, unique_pairs


LOG = logging.getLogger(__name__)


def calendar_date(value):
    if not isinstance(value, str):
        raise ValueError("invalid_date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("invalid_date")
    return day


def read_overrides(raw):
    if raw is None:
        return {}
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(value, dict) or any(type(working) is not bool for working in value.values()):
        raise SettingsError("settings_invalid_config")
    days = {calendar_date(key): working for key, working in value.items()}
    return {day: working for day, working in days.items() if working != is_workday(day, "SE")}


class AccountWorkdays(UserSettingsFile):
    def __init__(self, root):
        super().__init__(root, "account-workdays.json")
        self.current = (0, MappingProxyType({}))
        try:
            self.current = (0, MappingProxyType(read_overrides(self._snapshot()[0])))
        except (OSError, ValueError, RecursionError):
            LOG.warning("Accounts workday preferences could not be loaded")

    def write(self, payload, *, allowed):
        date_edit = set(payload) == {"date", "working"} and type(payload["working"]) is bool
        range_reset = set(payload) == {"from", "through"}
        try:
            if date_edit:
                day = calendar_date(payload["date"])
            elif range_reset:
                first, last = calendar_date(payload["from"]), calendar_date(payload["through"])
                if not 0 <= (last - first).days <= 30:
                    raise ValueError()
            else:
                raise ValueError()
        except ValueError:
            raise SettingsError("invalid_request") from None

        try:
            with self.lock:
                raw, identity = self._snapshot()
                overrides = read_overrides(raw)
                updated = overrides.copy()
                if date_edit:
                    working = payload["working"]
                    if working == is_workday(day, "SE"):
                        updated.pop(day, None)
                    else:
                        updated[day] = working
                else:
                    updated = {key: working for key, working in overrides.items() if not first <= key <= last}
                if not allowed():
                    raise SettingsError("instance_stopping")
                if updated != overrides:
                    contents = {key.isoformat(): working for key, working in updated.items()}
                    data = (json.dumps(contents, sort_keys=True, indent=2) + "\n").encode("utf-8")
                    if len(data) > MAX_CONFIG_BYTES:
                        raise SettingsError("settings_config_too_large")
                    self._commit(raw, identity, data, allowed)
                revision, previous = self.current
                changed = updated != previous
                if changed:
                    revision += 1
                    self.current = revision, MappingProxyType(updated)
                return revision, changed
        except SettingsError:
            raise
        except (ValueError, RecursionError):
            raise SettingsError("settings_invalid_config") from None
        except (OSError, InstanceConflict):
            raise SettingsError("settings_not_writable") from None
