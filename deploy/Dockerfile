FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt && pip check \
    && useradd --system --uid 10001 --no-create-home crm
COPY api/ api/
COPY scripts/ scripts/
COPY db/migrations/ db/migrations/
COPY web/ web/
COPY deploy/migrate.py deploy/migrate.py
USER crm
EXPOSE 8784
CMD ["sh","-ec","python -m deploy.migrate && exec uvicorn api.rest:app --host 0.0.0.0 --port 8784 --no-access-log --proxy-headers --forwarded-allow-ips='*'"]
