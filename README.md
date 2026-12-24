# Neptune R900

REST service that reads Neptune R900 meters with [rtlamr](https://github.com/bemasher/rtlamr) and serves the latest reading.

The image runs `rtl_tcp` and `rtlamr`. It decodes `r900` and `r900bcd` only. With `FREQUENCY` and `SAMPLE_RATE` unset, rtlamr uses its R900 center frequency, 912.38 MHz, and its native sample rate, about 2.359296M. The tuner stays in automatic gain. That is the receiver that already hears these meters.

`SCAN=1` stays on that one frequency and lists every meter on `/meters`. It does not hop. Set `METER_ID` to keep one meter.

Startup opens the dongle once with rtl_433. If none is detected, the process prints an error and exits. It also exits before it serves if `METER_ID` is unset and `SCAN` is not set.

The image is `ghcr.io/whezzel/neptune-r900:latest`. `.github/workflows/publish.yml` builds `linux/amd64`, `linux/arm64`, and `linux/arm/v7` and pushes that tag to GHCR on `main`, on `v*` tags, and on manual runs.

## Run

An RTL-SDR has to be passed into the container.

```bash
docker pull ghcr.io/whezzel/neptune-r900:latest

docker run --rm \
  --device /dev/bus/usb \
  -p 8080:8080 \
  -e METER_ID=1234567890 \
  ghcr.io/whezzel/neptune-r900:latest
```

`METER_ID` is the endpoint id rtlamr reports as `ID`. Readings from any other meter are ignored.

The same service in Compose:

```yaml
services:
  meter:
    image: ghcr.io/whezzel/neptune-r900:latest
    restart: unless-stopped
    ports:
      - "8080:8080"
    devices:
      - /dev/bus/usb:/dev/bus/usb
    environment:
      METER_ID: "1234567890"
      # Leave FREQUENCY and SAMPLE_RATE unset.
```

Without `METER_ID` or `SCAN=1` the process prints which variables are missing and exits:

```text
Cannot start. These environment variables must be set:

  METER_ID
    Id of the meter to keep. Readings from other meters are ignored.

Set SCAN=1 instead of METER_ID to list nearby meters on /meters.

Optional variables:
  FREQUENCY
    Center frequency. Unset uses 912.38 MHz.
  SAMPLE_RATE
    Sample rate. Unset uses rtlamr's native R900 rate, about 2.359296M.
```

## Scan

`SCAN=1` does not require `METER_ID`. A `METER_ID` set at the same time is ignored. Every R900 with a consumption field is kept, and `GET /meters` lists them.

Leave `FREQUENCY` and `SAMPLE_RATE` unset. A sample rate of `2048k` is the old rtl_433 setting. rtlamr decodes R900 at about 2.359296M, and passing `2048k` overrides that.

Meters transmit about every 14 seconds. On 912.38 MHz, a meter this radio can hear should show up within a minute.

```bash
docker run --rm \
  --device /dev/bus/usb \
  -p 8080:8080 \
  -e SCAN=1 \
  ghcr.io/whezzel/neptune-r900:latest
```

```yaml
services:
  meter:
    image: ghcr.io/whezzel/neptune-r900:latest
    restart: unless-stopped
    ports:
      - "8080:8080"
    devices:
      - /dev/bus/usb:/dev/bus/usb
    environment:
      SCAN: "1"
```

`curl localhost:8080/meters` returns one entry per id, with how many times it was heard and the latest reading.

`FREQUENCIES`, `HOP_INTERVAL`, and `PROTOCOL` are ignored. The log says so.

## Environment

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `SCAN` | no | false | `1` lists every R900 on `/meters`. `METER_ID` is not required. |
| `METER_ID` | when `SCAN` is unset | | Endpoint id. Only this meter's readings are kept. |
| `FREQUENCY` | no | 912.38 MHz | Passed to rtlamr as `-centerfreq` only when set. |
| `SAMPLE_RATE` | no | about 2.359296M | Passed to rtlamr as `-samplerate` only when set. |

## HTTP

| Method | Path | Response |
| --- | --- | --- |
| `GET` | `/` | Service status. |
| `GET` | `/meter` | Latest reading for `METER_ID`, or `{"status":"waiting"}` until the first burst. In scan mode, points at `/meters`. |
| `GET` | `/meters` | Every meter heard. Each entry has `id`, `count`, `last_updated`, and `reading`. |
| `GET` | `/docs` | OpenAPI UI. |

A reading includes `id`, `consumption`, `type` (`R900` or `R900BCD`), `time`, `freq`, the leak flags, and `last_updated`, the Unix time the reading was stored. `consumption` is the raw counter.

## Local

```bash
python3 -m venv .venv
.venv/bin/pip install fastapi uvicorn
METER_ID=1234567890 .venv/bin/python app.py
```

`app.py` listens on port 8080. `rtl_tcp`, `rtlamr`, and `rtl_433` must already be on `PATH`. The process starts `rtl_tcp` itself. Scan from the same tree with `SCAN=1 .venv/bin/python app.py`.
