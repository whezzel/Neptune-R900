import json
import os
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List

from fastapi import FastAPI

READING_KEYS = ("consumption", "counter", "total", "reading")

# The R900 decoder author and people comparing it with rtlamr use
# rtl_433 -f 912600155 -Y classic -s 2000k -R 228.
DEFAULTS = {
    "FREQUENCY": "912.6M",
    "SAMPLE_RATE": "2000k",
    "PROTOCOL": "228",
}

# 902–928 MHz ISM band, stepped so a 2000k sample rate overlaps the next stop.
SCAN_FREQUENCIES = (
    "904M",
    "906M",
    "908M",
    "910M",
    "912M",
    "914M",
    "916M",
    "918M",
    "920M",
    "922M",
    "924M",
    "926M",
    "928M",
)
SCAN_SAMPLE_RATE = "2000k"
DEFAULT_HOP_INTERVAL = "30"

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def env_flag(name: str) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return False
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise SystemExit(
        f"Cannot start. {name} must be true or false, got {raw.strip()!r}.\n"
    )


def split_frequencies(raw: str) -> List[str]:
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts:
        raise SystemExit("Cannot start. FREQUENCIES is empty.\n")
    return parts


def require_hop_interval(raw: str) -> str:
    if not raw.isdigit() or int(raw) < 1:
        raise SystemExit(
            "Cannot start. HOP_INTERVAL must be a positive number of seconds.\n"
        )
    return raw


def missing_meter_id_message() -> str:
    description = (
        "Id of the meter to keep, matching the id field rtl_433 reports. "
        "Readings from other meters are ignored."
    )
    optional = "\n".join(f"  {name}={default}" for name, default in DEFAULTS.items())
    return (
        "Cannot start. These environment variables must be set:\n\n"
        "  METER_ID\n"
        f"    {description}\n\n"
        "Set SCAN=1 instead of METER_ID to list nearby meters on /meters.\n\n"
        "Optional variables, with their defaults (Neptune R900):\n"
        f"{optional}\n"
    )


def require_settings() -> Dict[str, Any]:
    scan = env_flag("SCAN")
    meter_id = os.getenv("METER_ID", "").strip()
    if not scan and not meter_id:
        raise SystemExit(missing_meter_id_message())

    frequencies_raw = os.getenv("FREQUENCIES", "").strip()
    frequency_raw = os.getenv("FREQUENCY", "").strip()
    sample_raw = os.getenv("SAMPLE_RATE", "").strip()
    hop_raw = os.getenv("HOP_INTERVAL", "").strip()

    if frequencies_raw:
        frequencies = split_frequencies(frequencies_raw)
    elif frequency_raw:
        frequencies = [frequency_raw]
    elif scan:
        frequencies = list(SCAN_FREQUENCIES)
    else:
        frequencies = [DEFAULTS["FREQUENCY"]]

    if sample_raw:
        sample_rate = sample_raw
    elif scan and not frequencies_raw and not frequency_raw:
        sample_rate = SCAN_SAMPLE_RATE
    else:
        sample_rate = DEFAULTS["SAMPLE_RATE"]

    return {
        "scan": scan,
        "meter_id": meter_id,
        "frequencies": frequencies,
        "sample_rate": sample_rate,
        "hop_interval": require_hop_interval(hop_raw or DEFAULT_HOP_INTERVAL),
        "protocol": os.getenv("PROTOCOL", "").strip() or DEFAULTS["PROTOCOL"],
    }


def rtl433_command(cfg: Dict[str, Any]) -> List[str]:
    command = ["rtl_433", "-R", cfg["protocol"]]
    for frequency in cfg["frequencies"]:
        command.extend(["-f", frequency])
    if len(cfg["frequencies"]) > 1:
        command.extend(["-H", cfg["hop_interval"]])
    command.extend(
        [
            "-s",
            cfg["sample_rate"],
            "-Y",
            "classic",
            "-F",
            "json",
            "-M",
            "time:unix",
            "-M",
            "level",
        ]
    )
    return command


settings = require_settings()

latest_data: Dict[str, Any] = {}
meters: Dict[str, Dict[str, Any]] = {}
data_lock = threading.Lock()


def accepted(data: Dict[str, Any]) -> bool:
    meter_id = data.get("id")
    if meter_id is None or not str(meter_id).strip():
        return False
    if not settings["scan"] and str(meter_id) != settings["meter_id"]:
        return False
    return any(key in data for key in READING_KEYS)


def remember(data: Dict[str, Any]) -> None:
    global latest_data
    meter_key = str(data["id"])
    now = int(time.time())
    with data_lock:
        previous = meters.get(meter_key)
        count = 1 if previous is None else previous["count"] + 1
        reading = data.copy()
        reading["last_updated"] = now
        latest_data = reading
        meters[meter_key] = {
            "id": meter_key,
            "count": count,
            "last_updated": now,
            "reading": reading,
        }
    value = next(data[key] for key in READING_KEYS if key in data)
    print(
        f"Heard id={meter_key} value={value} freq={data.get('freq')} count={count}",
        flush=True,
    )


def require_rtlsdr() -> None:
    command = ["rtl_433", "-v", "-T", "1", "-F", "null", "-R", "0"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        print("Cannot start. rtl_433 was not found on PATH.\n", file=sys.stderr, flush=True)
        raise SystemExit(1)
    except subprocess.TimeoutExpired:
        print(
            "Cannot start. Timed out while opening the RTL-SDR.\n",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)

    if result.returncode == 0:
        device = next(
            (
                line.strip()
                for line in result.stderr.splitlines()
                if "Using device" in line
            ),
            "",
        )
        if device:
            print(f"RTL-SDR detected: {device}", flush=True)
        else:
            print("RTL-SDR detected.", flush=True)
        # librtlsdr can refuse a second open until the probe releases the USB interface.
        time.sleep(0.5)
        return

    detail = "\n".join(line for line in result.stderr.splitlines() if line.strip())
    message = (
        "Cannot start. No RTL-SDR was detected.\n\n"
        "Plug the dongle in and pass the USB bus into the container:\n"
        "  --device /dev/bus/usb\n"
    )
    if detail:
        message += f"\nrtl_433 said:\n{detail}\n"
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(1)


def stream_stderr(pipe) -> None:
    if pipe is None:
        return
    for line in pipe:
        text = line.rstrip("\n")
        if text:
            print(f"rtl_433: {text}", flush=True)


def rtl433_listener() -> None:
    command = rtl433_command(settings)
    if settings["scan"]:
        print(f"Scanning for meters: {' '.join(command)}", flush=True)
    else:
        print(
            f"Starting rtl_433 for meter {settings['meter_id']}: {' '.join(command)}",
            flush=True,
        )

    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
    except FileNotFoundError:
        print("Cannot start. rtl_433 was not found on PATH.\n", file=sys.stderr, flush=True)
        os._exit(1)
    threading.Thread(
        target=stream_stderr,
        args=(proc.stderr,),
        name="rtl_433-log",
        daemon=True,
    ).start()
    assert proc.stdout is not None
    for line in iter(proc.stdout.readline, ""):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            print(f"rtl_433: {line.rstrip()}", flush=True)
            continue
        if not isinstance(data, dict) or not accepted(data):
            continue
        remember(data)

    return_code = proc.wait()
    print(f"rtl_433 exited with status {return_code}", flush=True)
    os._exit(1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    require_rtlsdr()
    threading.Thread(target=rtl433_listener, name="rtl433", daemon=True).start()
    yield


app = FastAPI(title="Neptune R900", lifespan=lifespan)


@app.get("/meter")
async def get_meter():
    if settings["scan"]:
        return {
            "status": "scanning",
            "message": "Scan mode lists every meter on /meters.",
        }
    with data_lock:
        if latest_data:
            return latest_data
        return {"status": "waiting", "message": "Waiting for first burst"}


@app.get("/meters")
async def get_meters():
    with data_lock:
        rows = sorted(
            meters.values(),
            key=lambda row: row["last_updated"],
            reverse=True,
        )
    return {"meters": rows}


@app.get("/")
async def root():
    if settings["scan"]:
        with data_lock:
            count = len(meters)
        return {
            "status": "scanning",
            "endpoint": "/meters",
            "meters": count,
            "docs": "/docs",
        }
    return {"status": "running", "endpoint": "/meter", "docs": "/docs"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080)
