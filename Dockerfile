FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KONTUR_AUTH=0

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir ".[web,platform,reports]"

RUN useradd --create-home --uid 10001 kontur \
    && mkdir -p /data/documents /data/.kontur \
    && chown -R kontur:kontur /data /app
USER kontur

ENV KONTUR_ROOT=/data
EXPOSE 8000
VOLUME ["/data"]

CMD ["python", "-m", "kontur.cli", "web", "--root", "/data", "--host", "0.0.0.0", "--port", "8000"]
