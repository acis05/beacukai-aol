FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home appuser
COPY reconciliation.py pagination.py app.py ui.py accurate_read.py scope_diag.py sync_inventory.py master_sync.py opname.py bc_mapping.py beabridge-logo.webp favicon.png .
USER appuser
CMD ["sh", "-c", "exec uvicorn app:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
