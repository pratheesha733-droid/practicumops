# Initial Architecture

The Phase 1 backend exposes health checks and defines the domain boundary for Firestore-backed records. Deterministic tools perform calculations and validated mutations through a repository interface. The in-memory repository supports local tests; the Firestore adapter is credential-driven and does not initialize until explicitly constructed.

Agents, Gemini calls, uploads, and workflow APIs are deferred.
