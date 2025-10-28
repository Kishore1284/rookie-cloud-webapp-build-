## Our Voice, Our Rights — Architecture

This document describes the high-level architecture of the project, component responsibilities, deployment targets, minimal contracts, and operational notes.

### Components

- Frontend (directory: `frontend`)
  - React 18 + Vite app
  - Provides UI components, routing, and client-side state
  - Communicates with Backend via REST API (JSON)

- Backend (directory: `backend/app`)
  - FastAPI-based Python service (approx. 3.x/3.11)
  - Exposes REST endpoints for district data, metrics, health
  - Uses Redis (caching) and a relational DB via `database_service` module
  - Authentication and rate limiting hooks in `security.py`

- Ingest worker (directory: `ingest`)
  - Periodic worker that fetches and seeds district data
  - Uses `seed_districts.py` / `worker.py`

- Infrastructure (directory: `infrastructure/terraform`)
  - Terraform definitions for deploying cloud resources
  - `cloudrun-service.yaml` present under `backend` for Cloud Run deployments

### Deployment targets

- Local development: run frontend with Vite and backend with local Python environment
- Production: Backend can be deployed to Google Cloud Run (see `backend/cloudrun-service.yaml`) and frontend served from an object store + CDN or static host

### Contracts (minimal)

- API: JSON REST endpoints. Example: GET /api/districts -> { data: [ { id, name, metrics } ] }
- Health: GET /health -> 200 OK, JSON { status: "ok" }

### Sequence / Data Flow (summary)

1. Frontend requests district list or metrics from Backend API.
2. Backend checks Redis cache; on cache miss, queries DB via `database_service.py`.
3. Ingest worker periodically updates DB with latest district data.
4. Backend exposes endpoints and pushes metrics to frontend; optional auditing via `audit.py`.

### Diagram (Mermaid)

```mermaid
graph TD
  Browser[User Browser]
  Frontend[Frontend (Vite + React)]
  Backend[Backend (FastAPI)]
  Redis[Redis Cache]
  DB[(Relational DB)]
  Ingest[Ingest Worker]
  Infra[Cloud / Terraform]

  Browser -->|HTTP| Frontend
  Frontend -->|REST JSON| Backend
  Backend -->|cache| Redis
  Backend -->|query| DB
  Ingest -->|update| DB
  Infra -->|provisions| Backend
  Infra -->|provisions| Redis
  Infra -->|provisions| DB

```

### Operational notes

- Make sure the environment variables used by `backend/config.py` are set for database, redis, and any cloud credentials.
- Local dev: activate virtualenv, `pip install -r backend/requirements.txt`, run tests under `backend/tests`.
- CI: repository contains Playwright tests for e2e under `frontend/tests/e2e` and pytest tests under `backend/tests`.

### Contracts and edge cases

- Empty data: API should return an empty array and 200 OK (not 500)
- Slow DB: Backend should respect a reasonable DB timeout and return cached data if available
- Authentication failures: return 401 with standard JSON error object

### Next steps (suggested)

- Add a visual architecture diagram (PNG/SVG) for README and release assets
- Add integration tests that cover ingest -> DB -> backend -> frontend flows

---

Document created/updated programmatically to reflect repository structure.
