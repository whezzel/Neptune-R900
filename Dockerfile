FROM golang:1.24-alpine AS rtlamr

# Pinned past v0.9.7. That tag forces manual gain at 0 dB and hears nothing.
# 14c9b33 leaves the tuner in automatic gain when no gain flags are set.
RUN CGO_ENABLED=0 go install github.com/bemasher/rtlamr@14c9b33c01afe1c8f446d1b1118c0b630c2bdf4d

FROM hertzg/rtl_433:master-alpine

COPY --from=rtlamr /go/bin/rtlamr /usr/local/bin/rtlamr

RUN apk add --no-cache python3 py3-pip rtl-sdr

# Create a virtual environment and install dependencies into it
RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN /opt/venv/bin/pip install --no-cache-dir fastapi uvicorn

WORKDIR /app
COPY app.py .

EXPOSE 8080

# Override the base image ENTRYPOINT so we can run uvicorn
ENTRYPOINT []
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
