# macOS FreeWili 2 discovery — 2026-12-02

## Observed failure

On an Apple Silicon Mac, the default `python3` selected Apple Python 3.9.
Its installed `pyfwfinder 0.5.0` imported successfully but `find_all()`
returned an empty list with FreeWili 2 FX0106 connected. The operating system
still listed the MAIN serial port. This was a discovery failure, independent
of whether another process owned that port.

## Correction and verification

Created a BSP-local `.venv` with Python 3.13.15 and installed the published
`pyfwfinder 0.6.0` wheel and `pyserial 3.5`. Discovery returned FREE-WILi2
FX0106, and the BSP's MAIN selection returned `/dev/cu.usbmodemFX01061`.
The Python package requires Python 3.11 or newer; upgrading with Apple's
Python 3.9 alone cannot select that release.

The POSIX launcher now prefers the BSP-local virtual environment when it is
configured. A requirements file pins the verified device dependencies. Empty
macOS discovery errors report the Python interpreter and finder version,
along with setup guidance. Direct Python invocations still use the interpreter
the caller selects.

Regression checks cover the old-version diagnostic, MAIN port selection,
multiple-device refusal, and launcher behavior with and without a virtual
environment, including paths containing spaces. The existing tool tests and
private-reference documentation checks also pass (50 tests total).

## Limits

Only enumeration was exercised against hardware. FreeWili GUI owned MAIN;
this investigation did not disconnect it, transfer to the SD card, launch an
app, or flash firmware. Successful discovery does not establish that concurrent
serial clients are safe. Windows and Linux were not run. The environment is
local to this BSP checkout; other app checkouts need their own configured
environment or must invoke this environment's Python explicitly.
