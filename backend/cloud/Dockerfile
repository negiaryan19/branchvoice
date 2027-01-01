FROM python:3.12-slim AS runtime
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
COPY backend/cloud/requirements.txt backend/cloud/requirements.txt
RUN pip install --no-cache-dir -r backend/cloud/requirements.txt
COPY backend/__init__.py backend/__init__.py
COPY backend/checks.py backend/checks.py
COPY backend/agent_api.py backend/agent_api.py
COPY backend/repository.py backend/repository.py
COPY backend/sentinel.py backend/sentinel.py
COPY backend/storage.py backend/storage.py
COPY backend/cloud backend/cloud
COPY fixtures fixtures
COPY config config
COPY alembic.ini .
COPY migrations migrations

FROM runtime AS test
RUN pip install --no-cache-dir pytest==8.4.2 httpx==0.28.1
COPY backend backend
COPY tests/cloud tests/cloud
CMD ["python", "-m", "pytest", "-q", "-s", "tests/cloud"]
