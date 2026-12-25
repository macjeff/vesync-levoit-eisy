import asyncio
import json
import os
import re
import threading
import time

import udi_interface

LOGGER = udi_interface.LOGGER

# Workaround for pyvesync 3.5.0: a debug-log line calls device.to_json(indent=True), which mashumaro's orjson
# mixin rejects and which crashes device loading. Drop the unsupported option.
try:
    from mashumaro.mixins.orjson import DataClassORJSONMixin

    _orig_to_json = DataClassORJSONMixin.to_json

    def _to_json(self, **kwargs):
        kwargs.pop('indent', None)
        return _orig_to_json(self, **kwargs)

    DataClassORJSONMixin.to_json = _to_json
except Exception:  # pragma: no cover
    pass

# Devices pyvesync does not support: shown read-only (power + online) from VeSync's raw device list.
STATUS_ONLY_MODELS = ('CS130-AO', 'SGH-01')

# Device models the owner does not want as nodes (plugin setting ignore_models, comma separated).
# A node left over from an earlier version is deleted at start-up / Discover.
_opts = {'ignore': ()}

# Node schema marker. Version 0.2.0 made Power the main status (ST) and added ONL (Online); the eisy keeps each node's
# old driver types for as long as the plugin runs, so the first start deletes the nodes and the next start re-adds them.
SCHEMA = '2'
HOLD_S = 150.0            # after a command, keep the commanded power state this long (the VeSync cloud lags)
RECHECK_AFTER = (15, 60)  # seconds after a command: read the real state again
RESET_TEXT = ('VeSync nodes were reset for a new layout. Restart this plugin once more to add them again. '
              'Nodes MAY have moved out of their folders: please check and refile if needed.')

# Humidifier Settings node (0.3.0)
SETTINGS_ADDR = 'vshumset'
HOLD_HOURS = 24.0         # Hold Off = Yes lets go by itself after this long
APPLY_GAP_S = 600.0       # Apply runs at most once per 10 minutes ...
APPLY_MAX_PER_HOUR = 3    # ... and at most 3 times in any hour
SETPT_MIN = 30
SETPT_MAX = 60


def set_options(params):
    raw = str((params or {}).get('ignore_models') or '')
    _opts['ignore'] = tuple(sorted({m.strip().upper() for m in raw.split(',') if m.strip()}))
    if _opts['ignore']:
        LOGGER.info('VeSync: ignoring device models %s', ', '.join(_opts['ignore']))


def _ignored(dtype):
    return bool(dtype) and str(dtype).strip().upper() in _opts['ignore']

PURIFIER_MODES = {'auto': 0, 'manual': 1, 'sleep': 2}
PURIFIER_MODE_NAMES = {0: 'auto', 1: 'manual', 2: 'sleep'}
HUMID_MODES = {'auto': 0, 'sleep': 1, 'humidity': 2, 'manual': 3}
HUMID_MODE_NAMES = {0: 'auto', 1: 'sleep', 2: 'humidity', 3: 'manual'}
AUTO_PREFS = {'default': 0, 'efficient': 1, 'quiet': 2}

# One background event loop and one logged-in VeSync manager.
_vs = {'loop': None, 'manager': None, 'session': None}

# The humidifier node, the settings node and the folder for the settings file (filled in while polling).
_ref = {'humid': None, 'settings': None, 'persist': None}
_apply_lock = threading.Lock()


def _flag(value):
    '''True/False/None -> 1/0/None.'''
    if value is None:
        return None
    return 1 if value else 0


def _onoff(value):
    '''on/off/bool -> 1/0, anything else (e.g. unknown) -> None.'''
    if value is None:
        return None
    s = str(value).strip().lower()
    if s in ('on', 'true', '1'):
        return 1
    if s in ('off', 'false', '0'):
        return 0
    return None


def _pwr(value):
    '''1/0/None -> the eisy's On/Off type: 100 = On, 0 = Off (None stays None).'''
    if value is None:
        return None
    return 100 if value else 0


def _num(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _mapped(table, value):
    if value is None:
        return None
    return table.get(str(getattr(value, 'value', value)).strip().lower())


def _hours_since(ts):
    ts = _num(ts)
    if not ts:
        return None
    return round(max(0.0, time.time() - ts) / 3600.0, 1)


def kind_of(dev):
    if hasattr(dev, 'mist_levels'):
        return 'humidifier'
    if hasattr(dev, 'fan_levels'):
        return 'purifier'
    return None


def summarize_purifier(dev):
    st = dev.state
    return {
        'online': 1 if str(getattr(st, 'connection_status', '')).lower() == 'online' else 0,
        'power': _onoff(getattr(st, 'device_status', None)),
        'mode': _mapped(PURIFIER_MODES, getattr(st, 'mode', None)),
        'fan': getattr(st, 'fan_level', None),
        'filter': getattr(st, 'filter_life', None),
        'pm25': getattr(st, 'pm25', None),
        'aq': getattr(st, 'air_quality_level', None),
        'lock': _flag(getattr(st, 'child_lock', None)),
        'disp': _onoff(getattr(st, 'display_status', None)),
        'cover': _flag(getattr(st, 'filter_open_state', None)),
        'light': _flag(getattr(st, 'light_detection', None)),
        'pref': _mapped(AUTO_PREFS, getattr(st, 'auto_preference_type', None)),
        'room': getattr(st, 'auto_room_size', None),
        'upd': _hours_since(getattr(st, 'last_update_ts', None)),
    }


def summarize_humidifier(dev, raw=None):
    st = dev.state
    drying_secs = _num(getattr(st, 'drying_mode_seconds_remaining', None))
    filt = getattr(st, 'hepa_filter_life', None)
    if filt is None:
        filt = getattr(st, 'filter_life', None)
    if filt is None and raw:
        # offline: VeSync's device list still carries the last reported filter life
        filt = (raw.get('deviceProp') or {}).get('filterLifePercent')
    return {
        'online': 1 if str(getattr(st, 'connection_status', '')).lower() == 'online' else 0,
        'power': _onoff(getattr(st, 'device_status', None)),
        'mode': _mapped(HUMID_MODES, getattr(st, 'mode', None)),
        'mist': getattr(st, 'mist_level', None),
        'target': getattr(st, 'target_humidity', None),
        'humidity': getattr(st, 'humidity', None),
        'waterlow': _flag(getattr(st, 'water_lacks', None)),
        'tank': _flag(getattr(st, 'water_tank_lifted', None)),
        'humhigh': _flag(getattr(st, 'humidity_high', None)),
        'autostop': _flag(getattr(st, 'automatic_stop', None)),
        'stopreach': _flag(getattr(st, 'auto_stop_target_reached', None)),
        'drying': _flag(getattr(st, 'drying_mode_running', None)),
        'drymin': None if drying_secs is None else round(drying_secs / 60.0),
        'lock': _flag(getattr(st, 'child_lock', None)),
        'disp': _onoff(getattr(st, 'display_status', None)),
        'filter': filt,
        'upd': _hours_since(getattr(st, 'last_update_ts', None)),
    }


def summarize_basic(raw):
    conn = str(raw.get('connectionStatus')).lower()
    online = 1 if conn == 'online' else (0 if conn == 'offline' else None)
    return {'online': online, 'power': _onoff(raw.get('deviceStatus'))}


def _set(node, driver, value):
    if value is not None:
        node.setDriver(driver, value)


def _held_power(node, power):
    '''Power to show: for a short while after a command the commanded state wins over the lagging VeSync cloud.'''
    want = getattr(node, 'cmd_power', None)
    if want is None:
        return power
    if power == want:
        node.cmd_power = None
        return power
    if time.time() - getattr(node, 'cmd_at', 0.0) < HOLD_S:
        return want
    node.cmd_power = None
    return power


def _after_command(node, method, ok):
    '''Remember a commanded power state and schedule the quick re-checks.'''
    if ok and method in ('turn_on', 'turn_off'):
        node.cmd_power = 1 if method == 'turn_on' else 0
        node.cmd_at = time.time()
    for delay in RECHECK_AFTER:
        t = threading.Timer(delay, _recheck, args=(node,))
        t.daemon = True
        t.start()


def _recheck(node):
    try:
        summary = refresh_device(node.cid)
        if summary:
            node.update(summary)
    except Exception as e:
        LOGGER.error('VeSync %s: quick re-check failed: %s', getattr(node, 'address', '?'), e)


class PurifierNode(udi_interface.Node):
    id = 'vspurifier'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 78},
        {'driver': 'ONL', 'value': 0, 'uom': 2},
        {'driver': 'MODE', 'value': 0, 'uom': 25},
        {'driver': 'FANLVL', 'value': 1, 'uom': 25},
        {'driver': 'FILTER', 'value': 0, 'uom': 51},
        {'driver': 'PM25', 'value': 0, 'uom': 122},
        {'driver': 'AQLVL', 'value': 1, 'uom': 25},
        {'driver': 'CHLOCK', 'value': 0, 'uom': 25},
        {'driver': 'DISP', 'value': 0, 'uom': 25},
        {'driver': 'FILTCOV', 'value': 0, 'uom': 25},
        {'driver': 'LIGHTDET', 'value': 0, 'uom': 25},
        {'driver': 'AUTOPREF', 'value': 0, 'uom': 25},
        {'driver': 'ROOMSZ', 'value': 0, 'uom': 56},
        {'driver': 'UPDATED', 'value': -1, 'uom': 20},
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.cid = None
        self.cmd_power = None
        self.cmd_at = 0.0

    def update(self, d):
        _set(self, 'ST', _pwr(_held_power(self, d['power'])))
        _set(self, 'ONL', d['online'])
        _set(self, 'MODE', d['mode'])
        _set(self, 'FANLVL', d['fan'])
        _set(self, 'FILTER', d['filter'])
        _set(self, 'PM25', d['pm25'])
        _set(self, 'AQLVL', d['aq'] if d['aq'] in (1, 2, 3, 4) else None)
        _set(self, 'CHLOCK', d['lock'])
        _set(self, 'DISP', d['disp'])
        _set(self, 'FILTCOV', d['cover'])
        _set(self, 'LIGHTDET', d['light'])
        _set(self, 'AUTOPREF', d['pref'])
        _set(self, 'ROOMSZ', d['room'])
        _set(self, 'UPDATED', d['upd'])

    def _run(self, method, *args):
        ok, msg, summary = run_command(self.cid, method, *args)
        if ok:
            LOGGER.info('VeSync %s (%s): %s%s done', self.address, self.name, method, args)
        else:
            LOGGER.error('VeSync %s (%s): %s%s FAILED: %s', self.address, self.name, method, args, msg)
        _after_command(self, method, ok)
        if summary:
            self.update(summary)

    def cmd_on(self, command=None):
        self._run('turn_on')

    def cmd_off(self, command=None):
        self._run('turn_off')

    def cmd_mode(self, command):
        mode = PURIFIER_MODE_NAMES.get(int(float(command.get('value'))))
        if mode is None:
            LOGGER.error('VeSync %s: unknown mode %s', self.address, command)
            return
        self._run('set_mode', mode)

    def cmd_fan(self, command):
        self._run('set_fan_speed', int(float(command.get('value'))))

    def cmd_display(self, command):
        self._run('turn_on_display' if int(float(command.get('value'))) else 'turn_off_display')

    def cmd_lock(self, command):
        self._run('turn_on_child_lock' if int(float(command.get('value'))) else 'turn_off_child_lock')

    def cmd_light(self, command):
        self._run('turn_on_light_detection' if int(float(command.get('value'))) else 'turn_off_light_detection')

    commands = {
        'DON': cmd_on, 'DOF': cmd_off, 'MODE': cmd_mode, 'FAN': cmd_fan,
        'DISPCMD': cmd_display, 'LOCKCMD': cmd_lock, 'LIGHTCMD': cmd_light,
    }


class HumidNode(udi_interface.Node):
    id = 'vshumid'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 78},
        {'driver': 'ONL', 'value': 0, 'uom': 2},
        {'driver': 'MODE', 'value': 0, 'uom': 25},
        {'driver': 'MISTLVL', 'value': 1, 'uom': 25},
        {'driver': 'TARGET', 'value': 30, 'uom': 22},
        {'driver': 'CLIHUM', 'value': 0, 'uom': 22},
        {'driver': 'WATERLOW', 'value': 0, 'uom': 2},
        {'driver': 'TANKLIFT', 'value': 0, 'uom': 25},
        {'driver': 'HUMHIGH', 'value': 0, 'uom': 2},
        {'driver': 'AUTOSTOP', 'value': 0, 'uom': 25},
        {'driver': 'STOPREACH', 'value': 0, 'uom': 2},
        {'driver': 'DRYING', 'value': 0, 'uom': 2},
        {'driver': 'DRYMIN', 'value': 0, 'uom': 45},
        {'driver': 'CHLOCK', 'value': 0, 'uom': 25},
        {'driver': 'DISP', 'value': 0, 'uom': 25},
        {'driver': 'FILTER', 'value': 0, 'uom': 51},
        {'driver': 'UPDATED', 'value': -1, 'uom': 20},
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.cid = None
        self.cmd_power = None
        self.cmd_at = 0.0
        self.last = None

    def update(self, d):
        self.last = d
        _ref['humid'] = self
        _set(self, 'ST', _pwr(_held_power(self, d['power'])))
        _set(self, 'ONL', d['online'])
        _set(self, 'MODE', d['mode'])
        _set(self, 'MISTLVL', d['mist'])
        _set(self, 'TARGET', d['target'])
        _set(self, 'CLIHUM', d['humidity'])
        _set(self, 'WATERLOW', d['waterlow'])
        _set(self, 'TANKLIFT', d['tank'])
        _set(self, 'HUMHIGH', d['humhigh'])
        _set(self, 'AUTOSTOP', d['autostop'])
        _set(self, 'STOPREACH', d['stopreach'])
        _set(self, 'DRYING', d['drying'])
        _set(self, 'DRYMIN', d['drymin'])
        _set(self, 'CHLOCK', d['lock'])
        _set(self, 'DISP', d['disp'])
        _set(self, 'FILTER', d['filter'])
        _set(self, 'UPDATED', d['upd'])

    def _run(self, method, *args):
        ok, msg, summary = run_command(self.cid, method, *args)
        if ok:
            LOGGER.info('VeSync %s (%s): %s%s done', self.address, self.name, method, args)
        else:
            LOGGER.error('VeSync %s (%s): %s%s FAILED: %s', self.address, self.name, method, args, msg)
        _after_command(self, method, ok)
        if summary:
            self.update(summary)

    def cmd_on(self, command=None):
        self._run('turn_on')

    def cmd_off(self, command=None):
        self._run('turn_off')

    def cmd_mode(self, command):
        mode = HUMID_MODE_NAMES.get(int(float(command.get('value'))))
        if mode is None:
            LOGGER.error('VeSync %s: unknown mode %s', self.address, command)
            return
        self._run('set_mode', mode)

    def cmd_mist(self, command):
        self._run('set_mist_level', int(float(command.get('value'))))

    def cmd_target(self, command):
        self._run('set_humidity', int(float(command.get('value'))))

    def cmd_display(self, command):
        self._run('turn_on_display' if int(float(command.get('value'))) else 'turn_off_display')

    def cmd_lock(self, command):
        self._run('turn_on_child_lock' if int(float(command.get('value'))) else 'turn_off_child_lock')

    def cmd_stop(self, command):
        self._run('turn_on_automatic_stop' if int(float(command.get('value'))) else 'turn_off_automatic_stop')

    commands = {
        'DON': cmd_on, 'DOF': cmd_off, 'MODE': cmd_mode, 'MIST': cmd_mist, 'TARGETCMD': cmd_target,
        'DISPCMD': cmd_display, 'LOCKCMD': cmd_lock, 'STOPCMD': cmd_stop,
    }


class BasicNode(udi_interface.Node):
    id = 'vsbasic'
    drivers = [
        {'driver': 'ST', 'value': 0, 'uom': 78},
        {'driver': 'ONL', 'value': 0, 'uom': 2},
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)

    def update(self, d):
        _set(self, 'ST', _pwr(d['power']))
        _set(self, 'ONL', d['online'])


def _clamp_setpoint(value):
    '''Round to the nearest 5 and keep inside the unit's own range (30 to 60).'''
    try:
        v = int(round(float(value) / 5.0) * 5)
    except (TypeError, ValueError):
        v = 45
    return max(SETPT_MIN, min(SETPT_MAX, v))


def _settings_defaults():
    return {'setpoint': 45, 'mode': 2, 'keep': 1, 'hold_until': 0.0, 'applies': []}


def _settings_path():
    base = _ref.get('persist')
    return os.path.join(base, 'humidset.json') if base else None


def _settings_load():
    st = _settings_defaults()
    path = _settings_path()
    if not path:
        return st
    try:
        with open(path) as fh:
            raw = json.load(fh)
        st['setpoint'] = _clamp_setpoint(raw.get('setpoint', 45))
        mode = int(raw.get('mode', 2))
        st['mode'] = mode if mode in HUMID_MODE_NAMES else 2
        st['keep'] = 1 if raw.get('keep', 1) else 0
        st['hold_until'] = float(raw.get('hold_until') or 0.0)
        st['applies'] = [float(t) for t in raw.get('applies', [])]
    except FileNotFoundError:
        pass
    except Exception as e:
        LOGGER.error('VeSync: could not read the humidifier settings file, using defaults: %s', e)
        st = _settings_defaults()
    return st


def _settings_save(st):
    path = _settings_path()
    if not path:
        return
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump(st, fh)
        os.replace(tmp, path)
    except OSError as e:
        LOGGER.error('VeSync: could not save the humidifier settings: %s', e)


class HumidSettingsNode(udi_interface.Node):
    '''What you want the humidifier to do: setpoint, mode, keep running, hold off. Saved across restarts.'''
    id = 'vshumset'
    drivers = [
        {'driver': 'ST', 'value': 1, 'uom': 25},
        {'driver': 'SETPT', 'value': 45, 'uom': 22},
        {'driver': 'HMODE', 'value': 2, 'uom': 25},
        {'driver': 'HOLD', 'value': 0, 'uom': 25},
        {'driver': 'HOLDMIN', 'value': 0, 'uom': 45},
        {'driver': 'APPLIES', 'value': 0, 'uom': 56},
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.state = _settings_defaults()

    def restore(self):
        self.state = _settings_load()
        self.tick(force=True)

    def tick(self, force=False):
        st = self.state
        now = time.time()
        changed = force
        if st['hold_until'] and now >= st['hold_until']:
            st['hold_until'] = 0.0
            changed = True
            LOGGER.info('VeSync: Hold Off ended by itself, keep-running is active again')
        recent = [t for t in st['applies'] if now - t < 3600.0]
        if len(recent) != len(st['applies']):
            st['applies'] = recent
            changed = True
        left = int((st['hold_until'] - now) / 60.0) + 1 if st['hold_until'] else 0
        self.setDriver('ST', st['keep'])
        self.setDriver('SETPT', st['setpoint'])
        self.setDriver('HMODE', st['mode'])
        self.setDriver('HOLD', 1 if st['hold_until'] else 0)
        self.setDriver('HOLDMIN', left)
        self.setDriver('APPLIES', len(st['applies']))
        if changed:
            _settings_save(st)

    def _push(self, method, *args):
        '''Send a setting straight to the humidifier when it is online; otherwise it waits for the next Apply.'''
        hum = _ref.get('humid')
        if hum is None or hum.cid is None or not hum.last or hum.last.get('online') != 1:
            LOGGER.info('VeSync: humidifier is not online, setting saved and used at the next Apply')
            return
        threading.Thread(target=hum._run, args=(method,) + args, daemon=True).start()

    def cmd_setpt(self, command):
        self.state['setpoint'] = _clamp_setpoint(command.get('value'))
        self.tick(force=True)
        self._push('set_humidity', self.state['setpoint'])

    def cmd_mode(self, command):
        try:
            mode = int(float(command.get('value')))
        except (TypeError, ValueError):
            return
        if mode not in HUMID_MODE_NAMES:
            LOGGER.error('VeSync: unknown humidifier mode %s', command)
            return
        self.state['mode'] = mode
        self.tick(force=True)
        self._push('set_mode', HUMID_MODE_NAMES[mode])

    def cmd_keep(self, command):
        self.state['keep'] = 1 if int(float(command.get('value'))) else 0
        self.tick(force=True)

    def cmd_hold(self, command):
        on = int(float(command.get('value')))
        self.state['hold_until'] = time.time() + HOLD_HOURS * 3600.0 if on else 0.0
        self.tick(force=True)
        LOGGER.info('VeSync: Hold Off set to %s', 'Yes' if on else 'No')

    def cmd_apply(self, command=None):
        threading.Thread(target=self._apply, daemon=True).start()

    def _apply(self):
        with _apply_lock:
            self.tick()
            st = self.state
            now = time.time()
            hum = _ref.get('humid')
            if st['hold_until'] and st['hold_until'] > now:
                LOGGER.info('VeSync: Apply skipped, Hold Off is Yes')
                return
            if not st['keep']:
                LOGGER.info('VeSync: Apply skipped, Keep Running is No')
                return
            if hum is None or hum.cid is None or not hum.last or hum.last.get('online') != 1:
                LOGGER.info('VeSync: Apply skipped, the humidifier is not online')
                return
            if st['applies'] and now - max(st['applies']) < APPLY_GAP_S:
                LOGGER.info('VeSync: Apply skipped, the last one was less than 10 minutes ago')
                return
            if len(st['applies']) >= APPLY_MAX_PER_HOUR:
                LOGGER.info('VeSync: Apply skipped, already %d times in the last hour', len(st['applies']))
                return
            st['applies'].append(now)
            self.tick(force=True)
            LOGGER.info('VeSync: Apply: turning the humidifier on, mode %s, setpoint %s',
                        HUMID_MODE_NAMES[st['mode']], st['setpoint'])
            hum._run('turn_on')
            hum._run('set_mode', HUMID_MODE_NAMES[st['mode']])
            hum._run('set_humidity', st['setpoint'])
            if hum.last and hum.last.get('autostop') == 1 and not _ref.get('autostop_refused'):
                # 0.3.4: the Superior 6000S LEH-S602S-WUS refuses this command (VeSync error -1). Try once per
                # plugin run; if refused, remember it and stop trying so the log is not filled with errors.
                ok, msg, summary = run_command(hum.cid, 'turn_off_automatic_stop')
                if ok:
                    LOGGER.info('VeSync %s (%s): turn_off_automatic_stop done', hum.address, hum.name)
                    _after_command(hum, 'turn_off_automatic_stop', ok)
                    if summary:
                        hum.update(summary)
                else:
                    _ref['autostop_refused'] = True
                    LOGGER.info('VeSync: Auto Stop cannot be turned off on this model (%s), not trying again', msg)

    def query(self, command=None):
        self.reportDrivers()

    commands = {
        'SETPTCMD': cmd_setpt, 'MODECMD': cmd_mode, 'KEEPCMD': cmd_keep, 'HOLDCMD': cmd_hold, 'APPLY': cmd_apply,
    }


def _settings_node(ctl, add_nodes):
    '''Make sure the Humidifier Settings node exists (added at start-up) and let it check its Hold Off timer.'''
    _ref['persist'] = ctl.persist_dir
    node = ctl.poly.getNode(SETTINGS_ADDR)
    if node is None:
        if not add_nodes:
            return
        node = ctl.poly.addNode(HumidSettingsNode(ctl.poly, ctl.address, SETTINGS_ADDR, 'Humidifier Settings'))
        node.restore()
    _ref['settings'] = node
    node.tick()


def start_loop():
    if _vs['loop'] is None:
        _vs['loop'] = asyncio.new_event_loop()
        threading.Thread(target=_vs['loop'].run_forever, daemon=True).start()


async def _ensure_login(p):
    import ssl
    import aiohttp
    import certifi
    from pyvesync import VeSync
    if _vs['manager'] is not None:
        return _vs['manager']
    ctx = ssl.create_default_context(cafile=certifi.where())
    session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx))
    manager = VeSync(p['username'], p['password'], country_code=p.get('country') or 'US', session=session,
                     time_zone=p.get('timezone') or 'America/New_York')
    try:
        ok = await manager.login()
    except Exception:
        await session.close()
        raise
    if not ok:
        await session.close()
        raise RuntimeError('VeSync login failed (check email, password, country)')
    _vs['session'] = session
    _vs['manager'] = manager
    return manager


async def _reset():
    _vs['manager'] = None
    if _vs['session'] is not None:
        try:
            await _vs['session'].close()
        except Exception:
            pass
        _vs['session'] = None


async def _raw_list(manager):
    from pyvesync.models.vesync_models import RequestDeviceListModel
    from pyvesync.utils.helpers import Helpers
    req = RequestDeviceListModel(token=manager.auth.token, accountID=manager.auth.account_id, timeZone=manager.time_zone)
    resp, _ = await manager.async_call_api('/cloud/v1/deviceManaged/devices', 'post',
                                           headers=Helpers.req_header_bypass(), json_object=req.to_dict())
    return ((resp or {}).get('result') or {}).get('list') or []


def _raw_id(r):
    '''Stable identifier for a raw-list entry. Bluetooth-only devices can lack a cid.'''
    for key in ('cid', 'uuid', 'macID', 'deviceName'):
        value = r.get(key)
        if value:
            return str(value)
    return None


async def _poll_async(p):
    manager = await _ensure_login(p)
    try:
        await manager.update()
        raw = await _raw_list(manager)
    except Exception:
        await _reset()
        raise
    raw_by_cid = {r.get('cid'): r for r in raw if r.get('cid')}
    items = []
    for dev in manager.devices:
        kind = kind_of(dev)
        if _ignored(getattr(dev, 'device_type', None)):
            items.append(('remove', dev.cid, dev.device_name, None))
        elif kind == 'purifier':
            items.append(('purifier', dev.cid, dev.device_name, summarize_purifier(dev)))
        elif kind == 'humidifier':
            items.append(('humidifier', dev.cid, dev.device_name, summarize_humidifier(dev, raw_by_cid.get(dev.cid))))
    for r in raw:
        dtype = r.get('deviceType')
        ident = _raw_id(r)
        if _ignored(dtype):
            if ident is not None:
                items.append(('remove', ident, r.get('deviceName'), None))
        elif dtype in STATUS_ONLY_MODELS:
            if ident is None:
                LOGGER.error('VeSync: no usable id for %s (%s), skipped', r.get('deviceName'), dtype)
                continue
            items.append(('basic', ident, r.get('deviceName'), summarize_basic(r)))
    return items


async def _command_async(cid, method, args):
    manager = _vs['manager']
    if manager is None:
        return False, 'not logged in to VeSync yet', None
    dev = next((d for d in manager.devices if d.cid == cid), None)
    if dev is None:
        return False, 'device not found', None
    result = await getattr(dev, method)(*args)
    await asyncio.sleep(1)
    await dev.update()
    kind = kind_of(dev)
    summary = summarize_purifier(dev) if kind == 'purifier' else summarize_humidifier(dev)
    return bool(result), ('ok' if result else 'VeSync refused the command'), summary


def run_command(cid, method, *args):
    '''Run one device command. Returns (ok, message, refreshed summary or None).'''
    loop = _vs['loop']
    if cid is None or loop is None:
        return False, 'not ready', None
    try:
        return asyncio.run_coroutine_threadsafe(_command_async(cid, method, args), loop).result(timeout=60)
    except Exception as e:
        return False, '%s: %s' % (type(e).__name__, e), None


async def _refresh_async(cid):
    manager = _vs['manager']
    if manager is None:
        return None
    dev = next((d for d in manager.devices if d.cid == cid), None)
    if dev is None:
        return None
    await dev.update()
    kind = kind_of(dev)
    if kind == 'purifier':
        return summarize_purifier(dev)
    if kind == 'humidifier':
        return summarize_humidifier(dev)
    return None


def refresh_device(cid):
    '''Read one device's state again from VeSync. Returns the summary or None.'''
    loop = _vs['loop']
    if cid is None or loop is None:
        return None
    try:
        return asyncio.run_coroutine_threadsafe(_refresh_async(cid), loop).result(timeout=60)
    except Exception as e:
        LOGGER.error('VeSync: refresh failed: %s: %s', type(e).__name__, e)
        return None


def close_vesync():
    if _vs['loop'] is not None:
        try:
            asyncio.run_coroutine_threadsafe(_reset(), _vs['loop']).result(timeout=10)
        except Exception:
            pass


def _address(ctl, ident):
    clean = re.sub(r'[^a-z0-9_]', '', str(ident).lower())
    return ctl.poly.getValidAddress('vs' + clean[-10:])


def _schema_path(ctl):
    return os.path.join(ctl.persist_dir, 'schema.txt')


def _schema_read(ctl):
    try:
        with open(_schema_path(ctl)) as fh:
            return fh.read().strip()
    except OSError:
        return ''


def _schema_write(ctl, text):
    with open(_schema_path(ctl), 'w') as fh:
        fh.write(text)


def _reset_notice(ctl, on):
    '''The message on the plugin page while the one-time node reset waits for its second start.'''
    try:
        if on:
            ctl.poly.Notices['vesync_restart'] = RESET_TEXT
        else:
            ctl.poly.Notices.delete('vesync_restart')
    except Exception:
        pass


def _schema_gate(ctl):
    '''One-time reset after the 0.2.0 upgrade. Returns True when nodes may be added now.'''
    state = _schema_read(ctl)
    if not state:
        _schema_write(ctl, SCHEMA)
        return True
    if state == SCHEMA:
        return True
    if state == SCHEMA + ':deleted':
        _schema_write(ctl, SCHEMA)
        _reset_notice(ctl, False)
        LOGGER.info('VeSync: schema %s reset finished, adding nodes', SCHEMA)
        return True
    removed = 0
    for addr in list((ctl.poly.getNodes() or {}).keys()):
        if addr != ctl.address and str(addr).startswith('vs'):
            try:
                ctl.poly.delNode(addr)
                removed += 1
            except Exception as e:
                LOGGER.error('VeSync: could not remove node %s: %s', addr, e)
    _schema_write(ctl, SCHEMA + ':deleted')
    _reset_notice(ctl, True)
    LOGGER.warning('VeSync: schema reset step 1 done, %d node(s) removed. Restart the plugin once more to add them again.', removed)
    return False


def _poll_ok(ctl):
    # records the time of the last successful check, for monitoring tools
    try:
        import os as _os, time as _t
        with open(_os.path.join(ctl.persist_dir, 'last_poll_ok'), 'w') as f:
            f.write(str(int(_t.time())))
    except Exception:
        pass


def poll(ctl, add_nodes=False):
    p = getattr(ctl, '_params', {}) or {}
    if not p.get('username') or not p.get('password'):
        return False
    if add_nodes and not _schema_read(ctl):
        _schema_write(ctl, SCHEMA)
    if add_nodes and _schema_read(ctl) not in (SCHEMA, SCHEMA + ':deleted'):
        # one-time reset: the node list is empty this early at start, so delete by the addresses of the polled devices
        start_loop()
        removed = 0
        try:
            first = asyncio.run_coroutine_threadsafe(_poll_async(p), _vs['loop']).result(timeout=120)
        except Exception as e:
            LOGGER.error('VeSync: schema reset could not list devices (%s); will try again at the next start', type(e).__name__)
            return False
        for kind, cid, name, summary in first:
            if not cid:
                continue
            addr = _address(ctl, cid)
            try:
                ctl.poly.delNode(addr)
                removed += 1
            except Exception as e:
                LOGGER.error('VeSync: could not remove node %s: %s', addr, e)
        for addr in list((ctl.poly.getNodes() or {}).keys()):
            if addr != ctl.address and str(addr).startswith('vs'):
                try:
                    ctl.poly.delNode(addr)
                except Exception:
                    pass
        _schema_write(ctl, SCHEMA + ':deleted')
        _reset_notice(ctl, True)
        LOGGER.warning('VeSync: schema reset step 1 done, %d node(s) removed. Restart the plugin once more to add them again.', removed)
        return True
    if add_nodes and not _schema_gate(ctl):
        return True
    try:
        _settings_node(ctl, add_nodes)
    except Exception as e:
        LOGGER.error('VeSync: humidifier settings node problem: %s: %s', type(e).__name__, e)
    start_loop()
    try:
        items = asyncio.run_coroutine_threadsafe(_poll_async(p), _vs['loop']).result(timeout=120)
    except Exception as e:
        LOGGER.error('VeSync poll failed: %s: %s', type(e).__name__, e)
        ctl._fails = getattr(ctl, '_fails', 0) + 1
        if ctl._fails >= 3:
            ctl.poly.Notices['vesync_error'] = 'VeSync: connection lost, restart plugin'
        return False
    ctl._fails = 0
    ctl.poly.Notices.delete('vesync_error')
    if items:
        _poll_ok(ctl)
    classes = {'purifier': PurifierNode, 'humidifier': HumidNode, 'basic': BasicNode}
    for kind, cid, name, summary in items:
        if not cid:
            continue
        addr = _address(ctl, cid)
        if kind == 'remove':
            if add_nodes:
                try:
                    ctl.poly.delNode(addr)
                    LOGGER.info('VeSync: removed node %s (%s), listed in ignore_models', addr, name)
                except Exception as e:
                    LOGGER.error('VeSync: could not remove node %s: %s', addr, e)
            continue
        node = ctl.poly.getNode(addr)
        if node is None:
            if not add_nodes:
                continue
            node = ctl.poly.addNode(classes[kind](ctl.poly, ctl.address, addr, ctl.poly.getValidName(name or 'VeSync Device')))
        if kind != 'basic':
            node.cid = cid
        node.update(summary)
    return True
