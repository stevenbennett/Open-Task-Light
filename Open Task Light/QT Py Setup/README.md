# QT Py firmware

`QT Py/code.py` is the lamp firmware. It runs on an Adafruit QT Py ESP32-S2
with CircuitPython. Copy it to the `CIRCUITPY` drive that appears when the QT Py
is connected over USB.

## Settings

The values at the top of `code.py` are the defaults. To change them for your
lamp without editing `code.py`, add them to `settings.toml` on the `CIRCUITPY`
drive. Your settings stay in place when you update `code.py`.

Every setting is optional. Anything you leave out, or having no
`settings.toml` at all, uses the value in `code.py`.

| Setting | Values | Default |
|---|---|---|
| `OTL_BRIGHTNESS_MODE` | `"manual"`, `"auto"` or `"night_shift"` | `"manual"` |
| `OTL_NIGHT_SHIFT_DARK_LUX` | Whole lux, 0 or more. In night shift, the room light below which the lamp turns on at night brightness. | `15` |
| `OTL_NIGHT_SHIFT_PERCENT` | 1 to 100. Night brightness as a percent of normal. | `50` |
| `OTL_PRINT_TEMPERATURE` | `1` prints the temperature to the serial output every 3 seconds while the lamp is on. `0` doesn't. | `0` |
| `OTL_HIGH_TEMP` | Whole °C. Where the lamp starts reducing brightness to stay cool. Can only be lowered. | `50` |
| `OTL_MAX_TEMP` | Whole °C. Where the lamp turns off. Can only be lowered, and must stay above `OTL_HIGH_TEMP`. | `56` |

For example:

```toml
OTL_BRIGHTNESS_MODE = "night_shift"
OTL_NIGHT_SHIFT_PERCENT = 40
```

- CircuitPython's `settings.toml` only holds whole numbers and quoted text, so
  use `1` and `0` rather than `true` and `false`.
- Saving `settings.toml` restarts the lamp, which comes back on turned off.
  The settings it uses are printed to the serial output when it starts.
- A setting with the wrong type or an out-of-range value stops the lamp at
  startup with the LED off, and the serial output says which setting to fix.
- A thermal limit set higher than the value in `code.py` is ignored, with a
  message in the serial output.
- `settings.toml` can also hold other CircuitPython settings, such as Wi-Fi
  credentials. Only the `OTL_` settings above affect the lamp.

## Tests

The tests run `code.py` against simulated hardware on a computer:

```sh
python3 -m unittest discover -s "Open Task Light/QT Py Setup/tests"
```
