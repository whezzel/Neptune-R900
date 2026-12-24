import json
import os
import pty
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI

# rtlamr's R900 parser tunes here and samples at DataRate * symbol length.
# The default symbol length is 72, which is 32768 * 72 = 2359296 Hz.
R900_FREQUENCY = "912.38M"
R900_SAMPLE_RATE = "2.359296M"
RTL_TCP_HOST = "127.0.0.1"
RTL_TCP_PORT = 1234

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}

# Left over from the rtl_433 build. rtlamr does not hop and only decodes R900.
IGNORED_VARIABLES = ("FREQUENCIES", "HOP_INTERVAL", "PROTOCOL")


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


def missing_meter_id_message() -> str:
    return (
        "Cannot start. These environment variables must be set:\n\n"
        "  METER_ID\n"
        "    Id of the meter to keep. Readings from other meters are ignored.\n\n"
        "Set SCAN=1 instead of METER_ID to list nearby meters on /meters.\n\n"
        "Optional variables:\n"
        "  FREQUENCY\n"
        "    Center frequency. Unset uses 912.38 MHz.\n"
        "  SAMPLE_RATE\n"
        "    Sample rate. Unset uses rtlamr's native R900 rate, about 2.359296M.\n"
    )


def require_settings() -> Dict[str, Any]:
    scan = env_flag("SCAN")
    meter_id = os.getenv("METER_ID", "").strip()
    if not scan and not meter_id:
        raise SystemExit(missing_meter_id_message())

    return {
        "scan": scan,
        "meter_id": meter_id,
        "frequency": os.getenv("FREQUENCY", "").strip(),
        "sample_rate": os.getenv("SAMPLE_RATE", "").strip(),
    }


def rtlamr_command(cfg: Dict[str, Any]) -> List[str]:
    command = [
        "rtlamr",
        f"-server={RTL_TCP_HOST}:{RTL_TCP_PORT}",
        "-msgtype=r900,r900bcd",
        "-format=json",
    ]
    if cfg["frequency"]:
        command.append(f"-centerfreq={cfg['frequency']}")
    if cfg["sample_rate"]:
        command.append(f"-samplerate={cfg['sample_rate']}")
    if not cfg["scan"] and cfg["meter_id"]:
        command.append(f"-filterid={cfg['meter_id']}")
    return command


def ignored_note() -> str:
    ignored = [name for name in IGNORED_VARIABLES if os.getenv(name, "").strip()]
    if not ignored:
        return ""
    return (
        "Ignoring "
        + ", ".join(ignored)
        + ". rtlamr stays on one frequency and only decodes R900."
    )


def describe_radio(cfg: Dict[str, Any]) -> str:
    frequency = cfg["frequency"] or f"{R900_FREQUENCY} (rtlamr R900 default)"
    if cfg["sample_rate"]:
        rate = (
            f"{cfg['sample_rate']} (overrides the native R900 rate, "
            f"about {R900_SAMPLE_RATE})"
        )
    else:
        rate = f"native (about {R900_SAMPLE_RATE})"
    return f"{frequency}, sample rate {rate}"


settings = require_settings()

latest_data: Dict[str, Any] = {}
meters: Dict[str, Dict[str, Any]] = {}
data_lock = threading.Lock()
children: List[subprocess.Popen] = []
children_lock = threading.Lock()
fail_lock = threading.Lock()
# rtl_tcp accepts one client. A port probe would be that client, so readiness
# is the "listening..." line instead of a test connection.
rtl_tcp_ready = threading.Event()


def message_body(payload: Dict[str, Any]) -> Dict[str, Any]:
    message = payload.get("Message")
    if isinstance(message, dict):
        return message
    return payload


def normalize(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    source = message_body(payload)
    meter_id = source.get("ID", source.get("id", source.get("EndpointID")))
    consumption = source.get("Consumption", source.get("consumption"))
    if meter_id is None or consumption is None or not str(meter_id).strip():
        return None

    reading: Dict[str, Any] = {
        "id": meter_id,
        "consumption": consumption,
        "freq": settings["frequency"] or R900_FREQUENCY,
    }
    msg_type = payload.get("Type") or source.get("Type")
    if msg_type:
        reading["type"] = msg_type
    heard_at = payload.get("Time")
    if heard_at:
        reading["time"] = heard_at
    for key in ("Unkn1", "NoUse", "BackFlow", "Unkn3", "Leak", "LeakNow"):
        if key in source:
            reading[key.lower()] = source[key]
    return reading


def accepted(reading: Dict[str, Any]) -> bool:
    if not settings["scan"] and str(reading["id"]) != settings["meter_id"]:
        return False
    return True


def remember(reading: Dict[str, Any]) -> None:
    global latest_data
    meter_key = str(reading["id"])
    now = int(time.time())
    with data_lock:
        previous = meters.get(meter_key)
        count = 1 if previous is None else previous["count"] + 1
        stored = reading.copy()
        stored["last_updated"] = now
        latest_data = stored
        meters[meter_key] = {
            "id": meter_key,
            "count": count,
            "last_updated": now,
            "reading": stored,
        }
    print(
        f"Heard id={meter_key} value={reading['consumption']} "
        f"freq={reading.get('freq')} count={count}",
        flush=True,
    )


def register(proc: subprocess.Popen) -> None:
    with children_lock:
        children.append(proc)


def stop_children() -> None:
    with children_lock:
        procs = list(children)
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def fail(message: str) -> None:
    if not fail_lock.acquire(blocking=False):
        return
    print(message, file=sys.stderr, flush=True)
    stop_children()
    os._exit(1)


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


def note_radio_line(prefix: str, text: str) -> None:
    if text:
        print(f"{prefix}: {text}", flush=True)
    if prefix == "rtl_tcp" and "listening..." in text:
        rtl_tcp_ready.set()


def stream_pipe(pipe, prefix: str) -> None:
    if pipe is None:
        return
    for line in pipe:
        note_radio_line(prefix, line.rstrip("\n"))


def stream_pty(master: int, prefix: str) -> None:
    pending = b""
    try:
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                note_radio_line(prefix, line.decode("utf-8", "replace").rstrip("\r"))
    finally:
        leftover = pending.decode("utf-8", "replace").strip()
        if leftover:
            note_radio_line(prefix, leftover)
        os.close(master)


def start_rtl_tcp() -> subprocess.Popen:
    command = ["rtl_tcp", "-a", RTL_TCP_HOST, "-p", str(RTL_TCP_PORT)]
    print(f"Starting rtl_tcp: {' '.join(command)}", flush=True)
    master: Optional[int] = None
    slave: Optional[int] = None
    try:
        master, slave = pty.openpty()
    except OSError:
        master = None
        slave = None

    try:
        if master is None or slave is None:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        else:
            proc = subprocess.Popen(
                command,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                close_fds=True,
            )
    except FileNotFoundError:
        if slave is not None:
            os.close(slave)
        if master is not None:
            os.close(master)
        raise

    register(proc)
    if master is None or slave is None:
        threading.Thread(
            target=stream_pipe,
            args=(proc.stdout, "rtl_tcp"),
            name="rtl_tcp-log",
            daemon=True,
        ).start()
        return proc

    os.close(slave)
    threading.Thread(
        target=stream_pty,
        args=(master, "rtl_tcp"),
        name="rtl_tcp-log",
        daemon=True,
    ).start()
    return proc


def wait_for_rtl_tcp(proc: subprocess.Popen, timeout: float = 15) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rtl_tcp_ready.wait(timeout=0.2):
            # listen() runs just after the line is printed.
            time.sleep(0.3)
            return proc.poll() is None
        if proc.poll() is not None:
            return False
    return False


def watch_exit(proc: subprocess.Popen, name: str) -> None:
    code = proc.wait()
    fail(f"{name} exited with status {code}")


def rtlamr_listener() -> None:
    note = ignored_note()
    if note:
        print(note, flush=True)

    rtl_tcp_ready.clear()
    command = rtlamr_command(settings)
    mode = "Scanning" if settings["scan"] else f"Following meter {settings['meter_id']}"
    print(f"{mode} with rtlamr at {describe_radio(settings)}: {' '.join(command)}", flush=True)

    try:
        tcp = start_rtl_tcp()
    except FileNotFoundError:
        fail("Cannot start. rtl_tcp was not found on PATH.")
        return
    if not wait_for_rtl_tcp(tcp):
        code = tcp.poll()
        if code is None:
            fail("rtl_tcp did not start listening.")
        fail(f"rtl_tcp exited with status {code} before it was listening.")

    threading.Thread(
        target=watch_exit, args=(tcp, "rtl_tcp"), name="rtl_tcp-watch", daemon=True
    ).start()

    try:
        amr = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
    except FileNotFoundError:
        fail("Cannot start. rtlamr was not found on PATH.")
        return
    register(amr)
    threading.Thread(
        target=stream_pipe,
        args=(amr.stderr, "rtlamr"),
        name="rtlamr-log",
        daemon=True,
    ).start()
    threading.Thread(
        target=watch_exit, args=(amr, "rtlamr"), name="rtlamr-watch", daemon=True
    ).start()

    assert amr.stdout is not None
    for line in amr.stdout:
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            print(f"rtlamr: {line.rstrip()}", flush=True)
            continue
        if not isinstance(payload, dict):
            continue
        reading = normalize(payload)
        if reading is None or not accepted(reading):
            continue
        remember(reading)

    fail(f"rtlamr exited with status {amr.wait()}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    require_rtlsdr()
    threading.Thread(target=rtlamr_listener, name="rtlamr", daemon=True).start()
    try:
        yield
    finally:
        stop_children()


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
