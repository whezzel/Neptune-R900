# Neptune R900

REST service that reads meters with [rtl_433](https://github.com/merbanan/rtl_433) and serves the latest reading.

A message is kept when it includes `consumption`, `counter`, `total`, or `reading`. Set `METER_ID` to follow one meter, or `SCAN=1` to list every meter the radio hears.

The defaults are a Neptune R900: protocol `228` at `915M` with a `250000` sample rate. For another meter, set `PROTOCOL`, `FREQUENCY`, and `SAMPLE_RATE` to the values rtl_433 needs for that device. Scan mode, when no frequency is set, hops from `904M` to `928M` in 2 MHz steps at `2048k` so a meter on another channel in that band can still be heard.

The image is `ghcr.io/whezzel/neptune-r900:latest`. `.github/workflows/publish.yml` builds `linux/amd64`, `linux/arm64`, and `linux/arm/v7` and pushes that tag to GHCR on `main`, on `v*` tags, and on manual runs.

## Run

An RTL-SDR has to be passed into the container. On startup the service opens the dongle and, if none is detected, prints an error and exits. It also exits before it serves if `METER_ID` is unset and `SCAN` is not set.

```bash
docker run --rm \
  --device /dev/bus/usb \
  -p 8080:8080 \
  -e METER_ID=1234567890 \
  ghcr.io/whezzel/neptune-r900
```

`METER_ID` is the value rtl_433 reports as `id`. Readings from any other meter are ignored.

Another meter, for example protocol `385` at `912M`:

```bash
docker run --rm \
  --device /dev/bus/usb \
  -p 8080:8080 \
  -e METER_ID=1234567890 \
  -e PROTOCOL=385 \
  -e FREQUENCY=912M \
  ghcr.io/whezzel/neptune-r900
```

The same service in Compose:

```yaml
services:
  meter:
    image: ghcr.io/whezzel/neptune-r900
    restart: unless-stopped
    ports:
      - "8080:8080"
    devices:
      - /dev/bus/usb:/dev/bus/usb
    environment:
      METER_ID: "1234567890"
      # PROTOCOL: "228"
      # FREQUENCY: "915M"
      # SAMPLE_RATE: "250000"
```

Without `METER_ID` or `SCAN=1` the process prints which variables are missing and exits:

```text
Cannot start. These environment variables must be set:

  METER_ID
    Id of the meter to keep, matching the id field rtl_433 reports. Readings from other meters are ignored.

Set SCAN=1 instead of METER_ID to list nearby meters on /meters.

Optional variables, with their defaults (Neptune R900):
  FREQUENCY=915M
  SAMPLE_RATE=250000
  PROTOCOL=228
```

## Scan

`SCAN=1` does not require `METER_ID`. A `METER_ID` set at the same time is ignored. Every meter with a reading is kept, and `GET /meters` lists them. `freq` on each reading is the frequency rtl_433 heard it on. Use that value as `FREQUENCY` once you know which id is yours.

With no `FREQUENCY` or `FREQUENCIES` set, scan mode hops from `904M` to `928M` in 2 MHz steps, stays 30 seconds on each, and uses a `2048k` sample rate. A full pass takes about 6.5 minutes. Leave it running for at least 15 minutes. A meter that hops across the band will only be heard when the hop and the transmission land in the same slice.

```bash
docker run --rm \
  --device /dev/bus/usb \
  -p 8080:8080 \
  -e SCAN=1 \
  ghcr.io/whezzel/neptune-r900
```

```yaml
services:
  meter:
    image: ghcr.io/whezzel/neptune-r900
    restart: unless-stopped
    ports:
      - "8080:8080"
    devices:
      - /dev/bus/usb:/dev/bus/usb
    environment:
      SCAN: "1"
```

`curl localhost:8080/meters` returns one entry per id, with how many times it was heard and the latest reading. Set `FREQUENCY` to stay on one channel, or `FREQUENCIES` to a comma-separated list. `HOP_INTERVAL` is the seconds to stay on each frequency.

## Environment

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `SCAN` | no | false | `1` lists every meter on `/meters`. `METER_ID` is not required. |
| `METER_ID` | when `SCAN` is unset | | Meter id. Only this meter's readings are kept. |
| `FREQUENCY` | no | `915M` | One receive frequency, passed to `rtl_433 -f`. |
| `FREQUENCIES` | no | | Comma-separated frequencies. rtl_433 hops between them. |
| `HOP_INTERVAL` | no | `30` | Seconds to stay on each frequency when more than one is set. |
| `SAMPLE_RATE` | no | `250000` | Passed to `rtl_433 -s`. Scan mode uses `2048k` when no frequency is set. |
| `PROTOCOL` | no | `228` | rtl_433 protocol number. `228` is Neptune R900. |

## HTTP

| Method | Path | Response |
| --- | --- | --- |
| `GET` | `/` | Service status. |
| `GET` | `/meter` | Latest reading for `METER_ID`, or `{"status":"waiting"}` until the first burst. In scan mode, points at `/meters`. |
| `GET` | `/meters` | Every meter heard. Each entry has `id`, `count`, `last_updated`, and `reading`. |
| `GET` | `/docs` | OpenAPI UI. |

A reading includes the rtl_433 fields (such as `id`, `consumption`, `rssi`, `snr`, and `freq`) plus `last_updated`, the Unix time the reading was stored.

## Local

```bash
python3 -m venv .venv
.venv/bin/pip install fastapi 'uvicorn[standard]'
METER_ID=1234567890 .venv/bin/python app.py
```

`app.py` listens on port 8080. rtl_433 must already be on `PATH`. Scan from the same tree with `SCAN=1 .venv/bin/python app.py`.
