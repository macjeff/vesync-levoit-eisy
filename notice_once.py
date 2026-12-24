"""Post a problem notice once per problem.

A cleared notice stays cleared while the same problem continues. It can appear
again after the plugin itself ends the problem (Notices.delete), or when the
message text changes. The memory survives restarts (persist/notice_once.json).
"""
import json
import os

from udi_interface import LOGGER
from udi_interface.custom import Custom

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'persist', 'notice_once.json')


def _read():
    try:
        with open(_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(data):
    try:
        os.makedirs(os.path.dirname(_FILE), exist_ok=True)
        with open(_FILE, 'w') as f:
            json.dump(data, f)
    except Exception as ex:
        LOGGER.warning('notice memory not saved: %s', ex)


def _set(self, key, notice):
    state = self.__dict__['_once_state']
    if key in self.__dict__['_once_keys']:
        if state.get(key) == notice:
            return
        state[key] = notice
        _write(state)
    Custom.__setitem__(self, key, notice)


def _delete(self, key):
    state = self.__dict__['_once_state']
    if key in state:
        state.pop(key)
        _write(state)
    Custom.delete(self, key)


# Built with type() because the plugin generator only accepts node classes
_ONCE = type('OnceNotices', (Custom,), {'__setitem__': _set, 'delete': _delete})


def install(controller, keys):
    """Gate only the listed notice keys. Safe to call more than once."""
    try:
        notices = controller.poly.Notices
        notices.__dict__['_once_keys'] = set(keys)
        if not isinstance(notices, _ONCE):
            notices.__dict__['_once_state'] = _read()
            # Custom.__setattr__ would store this as a notice, so bypass it
            object.__setattr__(notices, '__class__', _ONCE)
    except Exception as ex:
        LOGGER.warning('notice memory not active: %s', ex)
