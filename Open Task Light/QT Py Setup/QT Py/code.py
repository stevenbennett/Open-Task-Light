import microcontroller
import os
import time, board, busio, math
import digitalio
import adafruit_veml7700
from analogio import AnalogIn, AnalogOut
from touchio import TouchIn
from adafruit_debouncer import Debouncer
from barbudor_tmp75 import TMP75
import neopixel

# Onboard NeoPixel is on pin board.NEOPIXEL
pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.3)  # adjust brightness 0.0–1.0

# this is just for basic boot testing you can comment it out or delete it or leave it.
pixel[0] = (0, 255, 0)  # Solid green (R, G, B)

##################
# INITIALIZATION #
##################
DEFAULT_MAX_16_BIT_VALUE = 65535 # this is currently equal to 0% brightness. I need to make sure this variable name makes sense and is used consistently.
max_16_bit_value = DEFAULT_MAX_16_BIT_VALUE
DEFAULT_POWER_OUTPUT = 100 # out of 100. used for global max power ceiling
POWER_OUTPUT_LIMIT = DEFAULT_POWER_OUTPUT  # used to adjust max output based on temperature
DAC_BRIGHTNESS_FLOOR = 55000# use this to ensure low brightness settings are visible/optimal. Also allows you to manual adjust the brightness of the lowest brightness level.
DAC_OFF_VALUE = DEFAULT_MAX_16_BIT_VALUE
BRIGHTNESS_RANGE = DAC_OFF_VALUE - DAC_BRIGHTNESS_FLOOR

# INITIALIZE THE RX PIN WHICH TURNS OFF THE IC SWITCH AFTER BOOT
switch_control = digitalio.DigitalInOut(board.RX)
switch_control.direction = digitalio.Direction.OUTPUT
switch_control.value = False

# INITIALIZE THE DAC OUT TO CONTROL THE LED DRIVER
dac_out = AnalogOut(board.A1)
# SET THE LED DRIVER OUTPUT OFF
dac_out.value = DAC_OFF_VALUE
current_dac_value = DAC_OFF_VALUE # last value written to the DAC. fades start from here


# TURN THE IC SWITCH OFF, TURNING CONTROL OVER TO THE QTPY
switch_control.value = True


i2c = busio.I2C(board.SCL, board.SDA)

# INITIALIZE SENSORS
# LIGHT SENSOR (VEML7700). Only required when brightness_mode uses it (checked after SETTINGS)
try:
    light_sensor = adafruit_veml7700.VEML7700(i2c)
    light_sensor.light_integration_time = adafruit_veml7700.VEML7700.ALS_100MS
except (OSError, ValueError, RuntimeError) as e:
    light_sensor = None
    light_sensor_error = e
    print(f"Light sensor not found: {e}")

# TMP75 Temperature sensor. Always required; an initialization error stops startup with the LED off
temp_sensor = TMP75(i2c)


# BUTTONS
power_button_raw = TouchIn(board.A2)
increase_button_raw = TouchIn(board.TX)
decrease_button_raw = TouchIn(board.A3)
power_button = Debouncer(lambda: power_button_raw.value)
increase_button = Debouncer(lambda: increase_button_raw.value)
decrease_button = Debouncer(lambda: decrease_button_raw.value)


############
# SETTINGS #
############
# LAMP SETUP
_power = False  # False means lamp is off by default (don't change this)
# BRIGHTNESS MODE
# "manual": brightness only changes with the buttons
# "auto": brightness follows the ambient light sensor, one step at a time
# "night_shift": checks the ambient light each time the power button turns the lamp on. if it's dark, every brightness level is scaled down by NIGHT_SHIFT_SCALE
brightness_mode = "manual"
temperature_scaling = True # Setting this false disables brightness scaling when temp sensor hits HIGH_TEMP. for safety the lamp will always turn off and stay off when it reaches MAX_TEMP
temperature_sample_rate = 3 #time in seconds to poll temperature sensor, not much benefit to reducing this (outside of testing)
print_temperature = False # True prints every temperature reading over USB serial

# LED BRIGHTNESS CONFIG
# should probably update this so you can just declare one variable like `brightnesslevels = 4` and STEP, MIN_BRIGHTNESS, and MAX_BRIGHTNESS are calculated from that. This would allow you to easily go from 3 to 4 to 5 or even like 10 brightness levels without having to change a bunch of other variables. It might also break something even if you did all of that.
BRIGHTNESS_LEVELS = 4
STEP = 100 // BRIGHTNESS_LEVELS
MIN_BRIGHTNESS = STEP
MAX_BRIGHTNESS = STEP * (100 // STEP)
FADE_DURATION = 0.25
FADE_STEPS = 50
last_temp_check = 0

# AMBIENT LIGHT SENSOR CONFIG
LIGHT_SENSOR_MAX = 12000
LIGHT_SENSOR_MIN = 1

# NIGHT SHIFT CONFIG
NIGHT_SHIFT_DARK_LUX = 15 # below this at power on counts as night. measured in the office: ~340lux daytime, ~34lux on a very cloudy morning near a window, ~7lux at twilight with a room light on, ~2lux at night with the overhead light on, 0lux at night with a monitor on
NIGHT_SHIFT_SCALE = 0.5 # brightness multiplier at night. 0.5 = every level at half output. temperature scaling still applies on top
NIGHT_SHIFT_SETTLE = 0.25 # seconds the LED must be off before reading, so the sensor's 100ms reading only sees the room

# TEMPERATURE SENSOR CONFIG
# these are conservative estimates based on PLA glass transition temperature of ~60c. can be bumped up a bit for PETG(75-80c) and bumped up quite a lot for polycarbonate 130c+ (check other component limits though...)
# internal temps can reach 56c if DEFAULT_POWER_OUTPUT is 100. haven't test at 90 or below.
HIGH_TEMP = 50
MAX_TEMP = 56
TEMP_READ_ATTEMPTS = 3 # a reading that still fails after this many tries is treated as too hot

# SETTINGS.TOML OVERRIDES (optional)
# a setting in the lamp's settings.toml (on the CIRCUITPY drive) replaces the value above, so your lamp can differ
# from these defaults and keep its settings when code.py is updated. leave a setting out, or have no settings.toml,
# to use the value above. settings.toml only holds whole numbers and quoted text, for example:
#   OTL_BRIGHTNESS_MODE = "night_shift"  # "manual", "auto" or "night_shift"
#   OTL_NIGHT_SHIFT_DARK_LUX = 15        # whole lux
#   OTL_NIGHT_SHIFT_PERCENT = 50         # night brightness as a percent of normal, 1-100
#   OTL_PRINT_TEMPERATURE = 1            # 1 prints temperature readings, 0 doesn't
#   OTL_HIGH_TEMP = 48                   # lowers HIGH_TEMP. can't raise it above the value in this file
#   OTL_MAX_TEMP = 54                    # lowers MAX_TEMP. can't raise it above the value in this file
# a setting with the wrong type or range stops startup with the LED off, like any other configuration error
def read_setting(name, kind): # None if settings.toml doesn't set it
    value = os.getenv(name)
    if value is not None and type(value) is not kind:
        raise ValueError(f"{name} in settings.toml must be a {'whole number' if kind is int else 'quoted text'}, not {value!r}")
    return value

def setting(name, default, kind):
    value = read_setting(name, kind)
    if value is None:
        return default
    print(f"settings.toml: {name} = {value!r}")
    return value

def lower_only_setting(name, default): # thermal limits can only get more conservative from settings.toml
    value = read_setting(name, int)
    if value is None:
        return default
    if value > default:
        print(f"settings.toml: ignoring {name} = {value}, using {default}. Thermal limits can only be lowered, not raised above code.py")
        return default
    print(f"settings.toml: {name} = {value!r}")
    return value

brightness_mode = setting("OTL_BRIGHTNESS_MODE", brightness_mode, str)
NIGHT_SHIFT_DARK_LUX = setting("OTL_NIGHT_SHIFT_DARK_LUX", NIGHT_SHIFT_DARK_LUX, int)
if NIGHT_SHIFT_DARK_LUX < 0:
    raise ValueError(f"OTL_NIGHT_SHIFT_DARK_LUX can't be negative, not {NIGHT_SHIFT_DARK_LUX}")
night_shift_percent = setting("OTL_NIGHT_SHIFT_PERCENT", None, int)
if night_shift_percent is not None:
    if not 1 <= night_shift_percent <= 100:
        raise ValueError(f"OTL_NIGHT_SHIFT_PERCENT must be from 1 to 100, not {night_shift_percent}")
    NIGHT_SHIFT_SCALE = night_shift_percent / 100
print_temperature = setting("OTL_PRINT_TEMPERATURE", int(print_temperature), int) != 0
HIGH_TEMP = lower_only_setting("OTL_HIGH_TEMP", HIGH_TEMP)
MAX_TEMP = lower_only_setting("OTL_MAX_TEMP", MAX_TEMP)
if HIGH_TEMP >= MAX_TEMP:
    raise ValueError(f"HIGH_TEMP ({HIGH_TEMP}) must be below MAX_TEMP ({MAX_TEMP})")

# CAPACITIVE TOUCH THRESHOLD, INCREASE IF TOO SENSITIVE
power_button_raw.threshold = 20000
increase_button_raw.threshold = 20000
decrease_button_raw.threshold = 20000

# STARTUP CHECKS: stop with the LED off if the mode is unknown or needs a missing light sensor
BRIGHTNESS_MODES = ("manual", "auto", "night_shift")
LIGHT_SENSOR_MODES = ("auto", "night_shift")
if brightness_mode not in BRIGHTNESS_MODES:
    raise ValueError(f"brightness_mode must be one of {BRIGHTNESS_MODES}, not {brightness_mode!r}")
if brightness_mode in LIGHT_SENSOR_MODES and light_sensor is None:
    raise RuntimeError(f"brightness_mode {brightness_mode!r} needs the light sensor, which is missing: {light_sensor_error}")

# NIGHT SHIFT: decided each time the lamp turns on (see check_night_shift)
night_shift_active = False
led_off_since = time.monotonic() # when the LED last went dark. the light sensor started at the same time


#############
# FUNCTIONS #
#############
# CLASSES
class Brightness:
    def __init__(self, percentage):
        self.flat_percentage = min(max(percentage, 0), 100)

    def as_driver_output(self):  # Converts from percentage to equivalent DAC output for the driver
        if self.flat_percentage == 0:
            return DAC_OFF_VALUE
        # Scale the brightness by the power output limit
        effective_percentage = (self.flat_percentage * POWER_OUTPUT_LIMIT) / 100
        # Scale it down further at night if night shift is active
        if night_shift_active:
            effective_percentage *= NIGHT_SHIFT_SCALE
        normalized_brightness = effective_percentage / 100
        scaled_brightness = 1 - (normalized_brightness ** 2)
        dac_value = int(scaled_brightness * DAC_BRIGHTNESS_FLOOR)
        return dac_value

class AmbientBrightness:
    def __init__(self, sensor, min_value, max_value):
        self.sensor = sensor
        self.min_value = min_value
        self.max_value = max_value
        self.last_task_time = time.monotonic()

    def update(self): #limit frequency of value updates (hopefully allows lamp to wait for stable lighting conditions)
        if time.monotonic() - self.last_task_time >= 2:
            self.last_task_time = time.monotonic()
            return self.sensor.lux
        return None

    def get_brightness_lux(self):
        return self.sensor.lux


    def get_brightness_percentage(self, lux=None): #converts the lux value to a scaled value then to a percentage to compare to user_brightness
        if lux is None:
            lux = self.sensor.lux
        shifted_lux = lux - self.min_value + 1  
        normalized_lux = shifted_lux / (self.max_value - self.min_value + 1)
        scaled_brightness = (math.log(normalized_lux * 9 + 1) / math.log(10)) * 100

        return min(max(scaled_brightness, 0), 100)


# SET INITIAL BRIGHTNESS
user_brightness = Brightness(STEP)
output_brightness = Brightness(0)
ambient_brightness = AmbientBrightness(light_sensor, LIGHT_SENSOR_MIN, LIGHT_SENSOR_MAX)


def get_temperature(): # returns None if the sensor can't be read
    for _ in range(TEMP_READ_ATTEMPTS):
        try:
            temperature = temp_sensor.temperature_in_C
        except OSError as e:
            print(f"Temperature read failed: {e}")
            continue
        if print_temperature:
            print(f"Temperature: {temperature}°C")
        return temperature
    return None

def set_output_brightness(target_brightness, duration=FADE_DURATION):
    global output_brightness, current_dac_value
    step_duration = duration / FADE_STEPS

    # fade from the value the DAC is actually at, so a change in POWER_OUTPUT_LIMIT fades instead of jumping
    start_value = current_dac_value
    end_value = target_brightness.as_driver_output()

    for step in range(FADE_STEPS + 1):
        fraction = step / FADE_STEPS
        current_value = int(start_value + (end_value - start_value) * fraction)
        dac_out.value = current_value
        time.sleep(step_duration)

    current_dac_value = end_value
    output_brightness = target_brightness

    # debugging
    print(f"Current brightness: {output_brightness.flat_percentage}% | DAC Output: {output_brightness.as_driver_output()}")

def handle_auto_brightness():
    global user_brightness
    if light_sensor is None:
        return
    try:
        lux = ambient_brightness.update() # None until 2 seconds have passed since the last reading
    except OSError as e:
        print(f"Light sensor read failed: {e}")
        return
    if lux is None:
        return
    ambient_percentage = ambient_brightness.get_brightness_percentage(lux)
    new_brightness = user_brightness.flat_percentage  # start with current brightness

    # debugging
    print(f"Comparing user brightness ({user_brightness.flat_percentage}) to ambient brightness ({ambient_percentage}) at {lux}lux")

    if ambient_percentage >= new_brightness + STEP:
        new_brightness = min(new_brightness + STEP, MAX_BRIGHTNESS)
    elif ambient_percentage <= new_brightness - STEP:
        new_brightness = max(new_brightness - STEP, MIN_BRIGHTNESS)

    if new_brightness != user_brightness.flat_percentage:
        user_brightness = Brightness(new_brightness)
        set_output_brightness(user_brightness)

def check_night_shift(): # in night shift mode, decide day or night brightness from the room light. called just before the LED turns on
    global night_shift_active
    if brightness_mode != "night_shift":
        return
    # the sensor integrates over 100ms, so make sure the LED has been dark long enough that it only sees the room
    wait = NIGHT_SHIFT_SETTLE - (time.monotonic() - led_off_since)
    if wait > 0:
        time.sleep(wait)
    try:
        lux = light_sensor.lux
    except OSError as e:
        night_shift_active = False
        print(f"Night shift: light sensor read failed, using day brightness: {e}")
        return
    night_shift_active = lux < NIGHT_SHIFT_DARK_LUX
    print(f"Night shift: {lux}lux at power on, using {'night' if night_shift_active else 'day'} brightness")

def handle_power_button():
    global _power, last_temp_check, led_off_since
    power_button.update()
    
    if power_button.rose:
        if _power:
            print("Turning off")
            set_output_brightness(Brightness(0))
            led_off_since = time.monotonic()
            _power = False
        else:
            temperature = get_temperature()
            if temperature is None or temperature >= MAX_TEMP:
                print("Temperature too high or unreadable, not turning on the lamp")
                return
            check_night_shift()
            print("Turning on")
            update_power_limit(temperature) # apply the current limit before fading on, so a warm lamp never starts too bright
            set_output_brightness(user_brightness)
            last_temp_check = 0
            _power = True

def handle_increase_button():
    global user_brightness
    increase_button.update()

    if increase_button.rose:
        user_brightness = Brightness(min(user_brightness.flat_percentage + STEP, MAX_BRIGHTNESS))
        set_output_brightness(user_brightness)

def handle_decrease_button():
    
    global user_brightness
    decrease_button.update()

    if decrease_button.rose:
        user_brightness = Brightness(max(user_brightness.flat_percentage - STEP, MIN_BRIGHTNESS))
        set_output_brightness(user_brightness)


def update_power_limit(temperature): # sets POWER_OUTPUT_LIMIT from the temperature. returns True if it changed
    global POWER_OUTPUT_LIMIT
    if not temperature_scaling:
        return False

    # if temperature is high but below MAX_TEMP, start down-scaling the power output
    if temperature >= HIGH_TEMP:
        new_limit = int(DEFAULT_POWER_OUTPUT * (MAX_TEMP - temperature) / (MAX_TEMP - HIGH_TEMP))
        new_limit = max(0, min(new_limit, DEFAULT_POWER_OUTPUT))
        if new_limit != POWER_OUTPUT_LIMIT:
            print(f"Temperature {temperature: }C > HIGH_TEMP. Scaling power output limit to {new_limit}%")
            POWER_OUTPUT_LIMIT = new_limit
            return True

    # if temperature is below HIGH_TEMP - 2c, restore the default power limit
    elif temperature < (HIGH_TEMP - 2):
        if POWER_OUTPUT_LIMIT != DEFAULT_POWER_OUTPUT:
            print(f"Temperature {temperature: }C is below HIGH_TEMP({HIGH_TEMP}C). Restoring global power output limit to {DEFAULT_POWER_OUTPUT}%")
            POWER_OUTPUT_LIMIT = DEFAULT_POWER_OUTPUT
            return True

    # between HIGH_TEMP - 2c and HIGH_TEMP the limit is left as it is
    return False

def check_temperature():
    global _power, last_temp_check, led_off_since
    
    # Only check temperature every X seconds
    if time.monotonic() - last_temp_check < temperature_sample_rate:
        return
    last_temp_check = time.monotonic()

    temperature = get_temperature()
    # if temperature reaches or exceeds MAX_TEMP, or the sensor can't be read, turn the lamp off
    if temperature is None or temperature >= MAX_TEMP:
        if _power:
            # debugging
            # print(f"Temperature {temperature: }C >= MAX_TEMP. Turning off lamp.")

            set_output_brightness(Brightness(0))
            led_off_since = time.monotonic()
            _power = False
        return

    if update_power_limit(temperature):
        set_output_brightness(user_brightness)

#############
# MAIN LOOP #
#############
def run():

    while True:
        handle_power_button()
        if _power:
            handle_increase_button()
            handle_decrease_button()
            if brightness_mode == "auto":
                handle_auto_brightness()
            check_temperature()
        time.sleep(0.01) #this is a good frequency for button presses, but really fast for sensor updates. add a higher limit when polling sensors (though i2c seems to ok polling really fast)

run()