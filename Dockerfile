FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/data

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY *.py ./
COPY fonts/ ./fonts/

# Database, place names and card images live here - mount a volume on it.
VOLUME ["/app/data"]

LABEL org.opencontainers.image.title="aircraft-tracker" \
      org.opencontainers.image.description="Detects takeoffs and landings of nominated aircraft; logs them and optionally posts to X" \
      org.opencontainers.image.source="https://github.com/IanWesterGitHub/aircraft-tracker" \
      org.opencontainers.image.licenses="MIT"

CMD ["python", "main.py"]
