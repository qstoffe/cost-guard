"""Installation-local Accounts calendar shared by chart and live quota pace."""
from dataclasses import dataclass
from datetime import date
import json
import logging
from types import MappingProxyType

from src.analysis.work_calendar import CALENDARS, day_off, local_calendar
from .process_identity import InstanceConflict
from .settings import MAX_CONFIG_BYTES, SettingsError, UserSettingsFile, jsonc_document, unique_pairs


LOG = logging.getLogger(__name__)


def calendar_date(value):
    if not isinstance(value, str):
        raise ValueError("invalid_date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("invalid_date")
    return day


def configured_calendar(root):
    # Only the user's JSONC is explicit. The shipped SE setting belongs to legacy reports.
    try:
        raw, _ = UserSettingsFile(root, "user-config.jsonc")._snapshot()
        code = jsonc_document(raw)[2].get("workdayCalendar", "AUTO") if raw else "AUTO"
    except (OSError, ValueError, RecursionError):
        return "AUTO"
    code = str(code).strip().upper()
    return code if code in CALENDARS or code == "AUTO" else "NONE"


def preferences(raw):
    value = {} if raw is None else json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(value, dict):
        raise SettingsError("settings_invalid_config")
    selection = value.pop("calendar", None)
    if (selection is not None and selection not in ("AUTO", *CALENDARS)
            or any(type(working) is not bool for working in value.values())):
        raise SettingsError("settings_invalid_config")
    return selection, {calendar_date(key): working for key, working in value.items()}


@dataclass(frozen=True)
class Schedule:
    calendar: str
    automatic: str
    overrides: MappingProxyType

    def reason(self, day):
        return day_off(day, self.automatic if self.calendar == "AUTO" else self.calendar)

    def is_workday(self, day):
        if day in self.overrides:
            return self.overrides[day]
        return self.reason(day) is None

    @property
    def calendars(self):
        name = CALENDARS[self.automatic]
        return {"AUTO": f"Automatic ({name})", **CALENDARS}


class AccountWorkdays(UserSettingsFile):
    def __init__(self, root):
        super().__init__(root, "account-workdays.json")
        self.default = configured_calendar(root)
        self.automatic = local_calendar()
        try:
            selection, overrides = preferences(self._snapshot()[0])
        except (OSError, ValueError, RecursionError):
            LOG.warning("Accounts workday preferences could not be loaded")
            selection, overrides = None, {}
        self.current = (0, self.schedule(selection, overrides))

    def schedule(self, selection, overrides):
        return Schedule(selection or self.default, self.automatic, MappingProxyType(overrides))

    def write(self, payload, *, allowed):
        date_edit = set(payload) == {"date", "working"} and type(payload["working"]) is bool
        range_reset = set(payload) == {"from", "through"}
        choose = set(payload) == {"calendar"} and payload["calendar"] in ("AUTO", *CALENDARS)
        try:
            if date_edit:
                day = calendar_date(payload["date"])
            elif range_reset:
                first, last = calendar_date(payload["from"]), calendar_date(payload["through"])
                if not 0 <= (last - first).days <= 30:
                    raise ValueError()
            elif not choose:
                raise ValueError()
        except ValueError:
            raise SettingsError("invalid_request") from None

        try:
            with self.lock:
                raw, identity = self._snapshot()
                selection, overrides = preferences(raw)
                selected = payload["calendar"] if choose else selection
                updated = overrides.copy()
                if date_edit:
                    working = payload["working"]
                    if working == (self.schedule(selection, overrides).reason(day) is None):
                        updated.pop(day, None)
                    else:
                        updated[day] = working
                elif range_reset:
                    updated = {key: working for key, working in overrides.items() if not first <= key <= last}
                if not allowed():
                    raise SettingsError("instance_stopping")
                if updated != overrides or selected != selection:
                    contents = {key.isoformat(): working for key, working in updated.items()}
                    if selected is not None:
                        contents["calendar"] = selected
                    data = (json.dumps(contents, sort_keys=True, indent=2) + "\n").encode("utf-8")
                    if len(data) > MAX_CONFIG_BYTES:
                        raise SettingsError("settings_config_too_large")
                    self._commit(raw, identity, data, allowed)
                revision, previous = self.current
                schedule = self.schedule(selected, updated)
                changed = schedule != previous
                if changed:
                    revision += 1
                    self.current = revision, schedule
                return revision, changed
        except SettingsError:
            raise
        except (ValueError, RecursionError):
            raise SettingsError("settings_invalid_config") from None
        except (OSError, InstanceConflict):
            raise SettingsError("settings_not_writable") from None
