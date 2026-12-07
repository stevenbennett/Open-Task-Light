"""Desktop tests for the OTL CircuitPython firmware (QT Py/code.py).

The CircuitPython hardware modules are replaced with small fakes and the real
code.py is executed without its final run() call, so each test can drive the
lamp's functions directly and inspect what was written to the DAC.

Run from the repository root with either:
    python -m pytest "Open Task Light/QT Py Setup/tests"
    python -m unittest discover -s "Open Task Light/QT Py Setup/tests"
"""
import pathlib
import sys
import types
import unittest

CODE = pathlib.Path(__file__).resolve().parent.parent / 'QT Py' / 'code.py'

FAIL = {}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def advance(self, seconds):
        self.t += seconds


class DigitalInOut:
    def __init__(self, pin):
        self.direction = None
        self.value = False


class AnalogOut:
    def __init__(self, pin):
        self.writes = []

    @property
    def value(self):
        return self.writes[-1] if self.writes else None

    @value.setter
    def value(self, v):
        self.writes.append(v)


class TouchIn:
    def __init__(self, pin):
        self.value = False
        self.threshold = None


class Debouncer:
    def __init__(self, fn):
        self.fn = fn
        self._prev = False
        self.rose = False

    def update(self):
        now = bool(self.fn())
        self.rose = now and not self._prev
        self._prev = now


class VEML7700:
    ALS_25MS = 0xC
    ALS_100MS = 0x0

    def __init__(self, i2c):
        if FAIL.get('veml_enable'):
            raise RuntimeError('Unable to enable VEML7700 device')
        if FAIL.get('veml_init'):
            raise ValueError('No I2C device at address: 0x10')
        # A non-default starting value, so the test can see whether code.py sets it
        self.light_integration_time = self.ALS_25MS
        self.lux_value = FAIL.get('lux', 100.0)
        self.reads = 0

    @property
    def lux(self):
        self.reads += 1
        if FAIL.get('veml_read'):
            raise OSError(5, 'Input/output error')
        return self.lux_value


class TMP75:
    def __init__(self, i2c):
        if FAIL.get('tmp_init'):
            raise ValueError('No I2C device at address: 0x48')
        self.value = 25.0
        self.fail_reads = 0

    @property
    def temperature_in_C(self):
        if self.fail_reads:
            self.fail_reads -= 1
            raise OSError(19, 'No such device')
        return self.value


def ns(**kw):
    return types.SimpleNamespace(**kw)


def load(mode="manual", settings=None, **fail):
    """Execute code.py against fake hardware and return its globals.

    settings stands in for the lamp's settings.toml; None means there is no file.
    """
    settings = settings or {}
    FAIL.clear()
    FAIL.update(fail)
    clock = Clock()
    fake_time = types.ModuleType('time')
    fake_time.monotonic = clock.monotonic
    fake_time.sleep = clock.sleep
    fakes = {
        'time': fake_time,
        'board': ns(NEOPIXEL=0, RX=1, A1=2, SCL=3, SDA=4, A2=5, TX=6, A3=7),
        'busio': ns(I2C=lambda scl, sda: object()),
        'digitalio': ns(DigitalInOut=DigitalInOut, Direction=ns(OUTPUT='output')),
        'analogio': ns(AnalogIn=object, AnalogOut=AnalogOut),
        'touchio': ns(TouchIn=TouchIn),
        'adafruit_debouncer': ns(Debouncer=Debouncer),
        'adafruit_veml7700': ns(VEML7700=VEML7700),
        'barbudor_tmp75': ns(TMP75=TMP75),
        'neopixel': ns(NeoPixel=lambda pin, n, brightness: [None] * n),
        'microcontroller': ns(),
        'os': ns(getenv=lambda name, default=None: settings.get(name, default)),
    }
    source = CODE.read_text()
    if mode != "manual":
        assert source.count('brightness_mode = "manual"') == 1
        source = source.replace('brightness_mode = "manual"', f'brightness_mode = {mode!r}')
    body, sep, _ = source.rpartition('\nrun()')
    assert sep, 'code.py no longer ends with run()'
    saved = {name: sys.modules.get(name) for name in fakes}
    sys.modules.update(fakes)
    try:
        g = {'__name__': 'otl_code'}
        exec(compile(body, str(CODE), 'exec'), g)  # noqa: S102 -- runs the real firmware against the fakes
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    g['_clock'] = clock
    return g


def raises(exception, **load_args):
    try:
        load(**load_args)
    except exception as e:
        return str(e)
    raise AssertionError(f'{exception.__name__} not raised')


def touch(g, button):
    """Press and release a touch button, running its handler on each edge."""
    handler = {'power_button_raw': 'handle_power_button',
               'increase_button_raw': 'handle_increase_button',
               'decrease_button_raw': 'handle_decrease_button'}[button]
    g[button].value = True
    g[handler]()
    g[button].value = False
    g[handler]()


def turn_on(g):
    touch(g, 'power_button_raw')
    assert g['_power'] is True


# --- existing behaviour that must keep working ---

def test_power_button_turns_lamp_on_and_off():
    g = load()
    turn_on(g)
    assert g['dac_out'].value == g['user_brightness'].as_driver_output()
    touch(g, 'power_button_raw')
    assert g['_power'] is False
    assert g['dac_out'].value == g['DAC_OFF_VALUE']


def test_high_temperature_scales_power_down():
    g = load()
    turn_on(g)
    g['temp_sensor'].value = (g['HIGH_TEMP'] + g['MAX_TEMP']) / 2
    g['_clock'].advance(10)
    g['check_temperature']()
    assert 0 < g['POWER_OUTPUT_LIMIT'] < g['DEFAULT_POWER_OUTPUT']
    assert g['_power'] is True


# --- bug 1: the lamp can be switched back on while over MAX_TEMP ---

def test_lamp_stays_off_when_turned_on_above_max_temp():
    g = load()
    g['temp_sensor'].value = g['MAX_TEMP'] + 1
    before = len(g['dac_out'].writes)
    touch(g, 'power_button_raw')
    assert g['_power'] is False
    assert set(g['dac_out'].writes[before:]) <= {g['DAC_OFF_VALUE']}, 'LED was driven on while over MAX_TEMP'


# --- bug 2: a sensor read error crashes the firmware ---

def test_unreadable_temperature_sensor_turns_lamp_off_instead_of_crashing():
    g = load()
    turn_on(g)
    g['temp_sensor'].fail_reads = 10**6
    g['_clock'].advance(10)
    g['check_temperature']()
    assert g['_power'] is False
    assert g['dac_out'].value == g['DAC_OFF_VALUE']


def test_single_temperature_read_glitch_is_retried():
    g = load()
    turn_on(g)
    g['temp_sensor'].fail_reads = 1
    g['_clock'].advance(10)
    g['check_temperature']()
    assert g['_power'] is True


def test_lamp_refuses_to_turn_on_when_temperature_is_unreadable():
    g = load()
    g['temp_sensor'].fail_reads = 10**6
    touch(g, 'power_button_raw')
    assert g['_power'] is False


def test_missing_light_sensor_is_allowed_without_auto_brightness():
    g = load(veml_init=True)
    assert g['light_sensor'] is None
    assert g['dac_out'].value == g['DAC_OFF_VALUE']
    turn_on(g)
    g['handle_auto_brightness']()  # harmless even if called


def test_light_sensor_enable_failure_is_allowed_without_auto_brightness():
    g = load(veml_enable=True)
    assert g['light_sensor'] is None
    turn_on(g)


def test_missing_light_sensor_stops_startup_with_auto_brightness():
    with unittest.TestCase().assertRaises(RuntimeError):
        load(mode="auto", veml_init=True)


def test_light_sensor_enable_failure_stops_startup_with_auto_brightness():
    with unittest.TestCase().assertRaises(RuntimeError):
        load(mode="auto", veml_enable=True)


def test_auto_brightness_with_light_sensor_starts():
    g = load(mode="auto")
    assert g['brightness_mode'] == "auto" and g['light_sensor'] is not None


def test_unknown_brightness_mode_stops_startup():
    with unittest.TestCase().assertRaises(ValueError):
        load(mode="sparkle")


def test_missing_temperature_sensor_stops_startup():
    with unittest.TestCase().assertRaises(ValueError):
        load(tmp_init=True)


def test_light_sensor_read_error_is_skipped():
    g = load(veml_read=True)
    turn_on(g)
    g['_clock'].advance(10)
    g['handle_auto_brightness']()


# --- bug 3: brightness jumps instead of fading when the power limit changes ---

def test_power_limit_change_fades_from_the_current_level():
    g = load()
    turn_on(g)
    g['user_brightness'] = g['Brightness'](100)
    g['set_output_brightness'](g['user_brightness'])
    previous = g['dac_out'].value
    n = len(g['dac_out'].writes)

    g['temp_sensor'].value = (g['HIGH_TEMP'] + g['MAX_TEMP']) / 2
    g['_clock'].advance(10)
    g['check_temperature']()

    ramp = g['dac_out'].writes[n:]
    assert ramp[0] == previous, f'fade started at {ramp[0]}, LED was at {previous}'
    assert ramp[-1] == g['user_brightness'].as_driver_output()


# --- bug 4: auto brightness ignores its own 2 s rate limit ---

def test_auto_brightness_waits_between_adjustments():
    g = load()
    turn_on(g)
    g['light_sensor'].lux_value = g['LIGHT_SENSOR_MAX']
    start = g['user_brightness'].flat_percentage

    for _ in range(100):  # one second of 10 ms main-loop iterations
        g['handle_auto_brightness']()
        g['_clock'].advance(0.01)
    assert g['user_brightness'].flat_percentage == start, 'brightness changed within the 2 s settle time'

    g['_clock'].advance(2)
    g['handle_auto_brightness']()
    assert g['user_brightness'].flat_percentage == start + g['STEP']


# --- bug 5: the light sensor's integration time is never set ---

def test_light_sensor_integration_time_is_set_to_100ms():
    g = load()
    assert g['light_sensor'].light_integration_time == VEML7700.ALS_100MS


def test_exact_max_temperature_prevents_turn_on():
    g = load()
    g['temp_sensor'].value = g['MAX_TEMP']
    touch(g, 'power_button_raw')
    assert not g['_power']
    assert g['dac_out'].value == g['DAC_OFF_VALUE']


def test_cutoff_still_works_with_scaling_disabled():
    g = load()
    turn_on(g)
    g['temperature_scaling'] = False
    g['temp_sensor'].value = g['MAX_TEMP']
    g['_clock'].advance(10)
    g['check_temperature']()
    assert not g['_power']
    assert g['dac_out'].value == g['DAC_OFF_VALUE']


def test_temperature_read_recovers_after_failed_turn_on():
    g = load()
    g['temp_sensor'].fail_reads = g['TEMP_READ_ATTEMPTS']
    touch(g, 'power_button_raw')
    assert not g['_power']
    turn_on(g)



# --- bug 6: turn-on uses the power limit left over from before the lamp was off ---

def test_warm_turn_on_never_exceeds_the_current_limit():
    g = load()
    g['user_brightness'] = g['Brightness'](100)
    g['temp_sensor'].value = 54.0
    n = len(g['dac_out'].writes)
    turn_on(g)
    assert g['POWER_OUTPUT_LIMIT'] == 33
    limited = g['user_brightness'].as_driver_output()
    # higher DAC values are dimmer: no write during turn-on may be brighter than the limited level
    assert min(g['dac_out'].writes[n:]) == limited, 'lamp passed through a brighter level than its limit'


def test_cool_turn_on_restores_full_power_immediately():
    g = load()
    g['user_brightness'] = g['Brightness'](100)
    g['POWER_OUTPUT_LIMIT'] = 4  # left over from an earlier thermal shutdown
    g['temp_sensor'].value = 40.0
    turn_on(g)
    assert g['POWER_OUTPUT_LIMIT'] == g['DEFAULT_POWER_OUTPUT']
    assert g['dac_out'].value == 0


def test_turn_on_in_hysteresis_band_keeps_the_existing_limit():
    g = load()
    g['POWER_OUTPUT_LIMIT'] = 16
    g['temp_sensor'].value = g['HIGH_TEMP'] - 1
    turn_on(g)
    assert g['POWER_OUTPUT_LIMIT'] == 16


def test_turn_on_with_scaling_disabled_ignores_the_limit_logic():
    g = load()
    g['temperature_scaling'] = False
    g['temp_sensor'].value = 54.0
    turn_on(g)
    assert g['POWER_OUTPUT_LIMIT'] == g['DEFAULT_POWER_OUTPUT']


# --- night shift ---

def test_night_shift_at_night_halves_every_level():
    g = load(mode="night_shift", lux=5.0)
    g['user_brightness'] = g['Brightness'](100)
    turn_on(g)
    assert g['night_shift_active'] is True
    g['night_shift_active'] = False
    day_half = g['Brightness'](50).as_driver_output()
    g['night_shift_active'] = True
    assert g['dac_out'].value == day_half


def test_night_shift_during_the_day_leaves_brightness_alone():
    g = load(mode="night_shift", lux=340.0)
    g['user_brightness'] = g['Brightness'](100)
    turn_on(g)
    assert g['night_shift_active'] is False
    assert g['dac_out'].value == 0


def test_night_shift_does_not_read_the_light_sensor_at_boot():
    g = load(mode="night_shift", lux=5.0)
    assert g['light_sensor'].reads == 0
    assert g['night_shift_active'] is False


def test_night_shift_checks_at_each_power_on_but_not_while_on():
    g = load(mode="night_shift", lux=5.0)
    g['user_brightness'] = g['Brightness'](100)
    turn_on(g)
    assert g['night_shift_active'] is True
    g['light_sensor'].lux_value = 5000.0
    for _ in range(10):
        g['_clock'].advance(3)
        g['check_temperature']()
    assert g['night_shift_active'] is True  # the LED's own light never counts
    touch(g, 'power_button_raw')  # off
    g['_clock'].advance(60)
    turn_on(g)
    assert g['night_shift_active'] is False
    assert g['dac_out'].value == 0  # day brightness, full output


class TimedLightSensor:
    """Records the clock time of every light reading."""
    def __init__(self, clock, lux):
        self.clock = clock
        self.lux_value = lux
        self.read_times = []

    @property
    def lux(self):
        self.read_times.append(self.clock.t)
        return self.lux_value


def test_night_shift_waits_for_the_led_to_clear_before_reading():
    g = load(mode="night_shift", lux=5.0)
    turn_on(g)
    touch(g, 'power_button_raw')  # off, then straight back on
    sensor = TimedLightSensor(g['_clock'], 5.0)
    g['light_sensor'] = sensor
    turn_on(g)
    assert len(sensor.read_times) == 1
    assert sensor.read_times[0] - g['led_off_since'] >= g['NIGHT_SHIFT_SETTLE']
    assert g['night_shift_active'] is True


def test_night_shift_waits_after_a_thermal_cutoff_too():
    g = load(mode="night_shift", lux=5.0)
    turn_on(g)
    g['temp_sensor'].value = g['MAX_TEMP']
    g['_clock'].advance(10)
    g['check_temperature']()
    assert g['_power'] is False
    g['temp_sensor'].value = 30.0
    sensor = TimedLightSensor(g['_clock'], 5.0)
    g['light_sensor'] = sensor
    turn_on(g)
    assert sensor.read_times[0] - g['led_off_since'] >= g['NIGHT_SHIFT_SETTLE']


def test_manual_mode_never_reads_the_light_sensor_at_power_on():
    g = load(lux=5.0)
    turn_on(g)
    assert g['light_sensor'].reads == 0
    assert g['night_shift_active'] is False


def test_night_shift_is_not_checked_when_too_hot_to_turn_on():
    g = load(mode="night_shift", lux=5.0)
    g['temp_sensor'].value = g['MAX_TEMP']
    touch(g, 'power_button_raw')
    assert g['_power'] is False
    assert g['light_sensor'].reads == 0


def test_temperature_scaling_still_applies_with_night_shift():
    g = load(mode="night_shift", lux=5.0)
    g['user_brightness'] = g['Brightness'](100)
    turn_on(g)
    g['temp_sensor'].value = 53.0  # 50% thermal limit
    g['_clock'].advance(10)
    g['check_temperature']()
    assert g['POWER_OUTPUT_LIMIT'] == 50
    g['night_shift_active'] = False
    g['POWER_OUTPUT_LIMIT'] = 100
    day_quarter = g['Brightness'](25).as_driver_output()
    assert g['dac_out'].value == day_quarter  # 100% x 0.5 thermal x 0.5 night


def test_night_shift_cutoff_still_turns_lamp_off():
    g = load(mode="night_shift", lux=5.0)
    turn_on(g)
    g['temp_sensor'].value = g['MAX_TEMP']
    g['_clock'].advance(10)
    g['check_temperature']()
    assert g['_power'] is False
    assert g['dac_out'].value == g['DAC_OFF_VALUE']


def test_night_shift_needs_the_light_sensor():
    with unittest.TestCase().assertRaises(RuntimeError):
        load(mode="night_shift", veml_init=True)


def test_night_shift_read_error_at_power_on_uses_day_brightness():
    g = load(mode="night_shift", veml_read=True, lux=5.0)
    turn_on(g)
    assert g['night_shift_active'] is False

# --- optional settings.toml overrides ---

def test_without_settings_toml_the_code_py_values_are_used():
    g = load()
    assert g['brightness_mode'] == "manual"
    assert g['NIGHT_SHIFT_DARK_LUX'] == 15
    assert g['NIGHT_SHIFT_SCALE'] == 0.5
    assert g['print_temperature'] is False
    assert (g['HIGH_TEMP'], g['MAX_TEMP']) == (50, 56)


def test_settings_toml_overrides_brightness_mode_and_night_shift():
    g = load(settings={'OTL_BRIGHTNESS_MODE': 'night_shift', 'OTL_NIGHT_SHIFT_DARK_LUX': 40,
                       'OTL_NIGHT_SHIFT_PERCENT': 30}, lux=35.0)
    assert g['brightness_mode'] == "night_shift"
    g['user_brightness'] = g['Brightness'](100)
    turn_on(g)
    assert g['night_shift_active'] is True  # 35 lux is dark with a 40 lux threshold
    g['night_shift_active'] = False
    assert g['dac_out'].value == g['Brightness'](30).as_driver_output()


def test_settings_toml_can_turn_temperature_printing_on():
    assert load(settings={'OTL_PRINT_TEMPERATURE': 1})['print_temperature'] is True
    assert load(settings={'OTL_PRINT_TEMPERATURE': 0})['print_temperature'] is False


def test_settings_toml_can_lower_thermal_limits():
    g = load(settings={'OTL_HIGH_TEMP': 45, 'OTL_MAX_TEMP': 52})
    assert (g['HIGH_TEMP'], g['MAX_TEMP']) == (45, 52)
    g['temp_sensor'].value = 52.0
    touch(g, 'power_button_raw')
    assert g['_power'] is False


def test_settings_toml_cannot_raise_thermal_limits():
    import contextlib, io
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        g = load(settings={'OTL_HIGH_TEMP': 70, 'OTL_MAX_TEMP': 90})
    assert (g['HIGH_TEMP'], g['MAX_TEMP']) == (50, 56)
    # only the "ignoring" line, so the value never reads as accepted
    lines = [line for line in out.getvalue().splitlines() if 'OTL_MAX_TEMP' in line]
    assert lines == ["settings.toml: ignoring OTL_MAX_TEMP = 90, using 56. Thermal limits can only be lowered, not raised above code.py"]


def test_settings_toml_mistakes_stop_startup():
    assert 'OTL_BRIGHTNESS_MODE' in raises(ValueError, settings={'OTL_BRIGHTNESS_MODE': 3})
    assert 'brightness_mode' in raises(ValueError, settings={'OTL_BRIGHTNESS_MODE': 'nightshift'})
    assert 'OTL_NIGHT_SHIFT_PERCENT' in raises(ValueError, settings={'OTL_NIGHT_SHIFT_PERCENT': 0})
    assert 'OTL_NIGHT_SHIFT_DARK_LUX' in raises(ValueError, settings={'OTL_NIGHT_SHIFT_DARK_LUX': '15'})
    assert 'HIGH_TEMP' in raises(ValueError, settings={'OTL_MAX_TEMP': 50})


def test_temperature_is_printed_only_when_turned_on():
    import contextlib, io
    for value, expected in ((None, False), (1, True)):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            g = load(settings={} if value is None else {'OTL_PRINT_TEMPERATURE': value})
            g['get_temperature']()
        assert ('Temperature: 25.0' in out.getvalue()) is expected


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(fn) for name, fn in
                              sorted(globals().items()) if name.startswith('test_'))
