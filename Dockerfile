FROM node:24-bookworm-slim AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRAVELLER_SERVE_FRONTEND=true
WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --system traveller \
    && useradd --system --gid traveller --no-create-home traveller
COPY api/ api/
COPY db/ db/
COPY src/ src/
COPY alembic.ini ./
COPY --from=frontend-build /build/frontend/dist/ frontend/dist/
USER traveller
EXPOSE 10000
CMD ["sh", "-c", "exec python -m uvicorn api.main:app --host 0.0.0.0 --port \"${PORT:-10000}\" --workers 1"]
