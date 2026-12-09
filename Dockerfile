# Multi-stage slim production image for Telegram Job Hunter v3.0.0
FROM python:3.12-slim AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


FROM python:3.12-slim AS runtime

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/bin:$PATH"

RUN useradd --create-home --shell /bin/bash sniper

COPY --from=builder /install /usr/local
COPY --chown=sniper:sniper . .

RUN mkdir -p /app/data && chown -R sniper:sniper /app/data
USER sniper

CMD ["python", "main.py", "--bot"]
