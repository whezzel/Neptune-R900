FROM hertzg/rtl_433:master-alpine

RUN apk add --no-cache python3 py3-pip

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
