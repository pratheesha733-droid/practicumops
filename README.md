# PracticumOps

Phase 1 foundation for the autonomous laboratory readiness agent.

## Scope

This initial implementation contains the FastAPI foundation, typed domain models for the Firestore collections, deterministic business tools, an in-memory repository for tests, and a minimal Next.js application shell.

Gemini, Google ADK agents, uploads, workflow orchestration, and the operational dashboard are intentionally deferred to later roadmap phases.

## Backend

```powershell
cd backend
python -m pip install -r requirements.txt
uvicorn main:app --reload
```

Health checks: `http://localhost:8000/health` and `http://localhost:8000/readiness`.

Run tests with `pytest` from `backend`.
Run tests with `pytest` from the `backend` directory.

## Testing

From the `backend` directory, run:

pytest tests/ -q