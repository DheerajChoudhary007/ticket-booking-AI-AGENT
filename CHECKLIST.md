# Development Checklist

## Phase 1: Backend foundation  ✅
- [x] Project structure and git repo
- [x] Environment-based configuration (pydantic-settings)
- [x] Configurable LLM factory (`init_chat_model`)
- [x] `GET /api/health`
- [x] `POST /api/chat` (plain LLM reply, validated input)
- [x] Centralized error handling (422 / 502 / 503 / 504)
- [x] CORS for the Vite dev origin
- [x] Tests (23 passing) and live server smoke test
- [x] README and checklist

## Phase 2: Structured extraction  ✅
## Phase 3: Conversational state  ✅
## Phase 4: MCP  ✅
## Phase 5: Agent workflow

- [x] Route chat turns with LangGraph and resume from SQLite session state
- [x] Search mock train, bus, and flight inventory and rank the results
- [x] Validate selections, collect mock passengers, and present a booking review
- [x] Require explicit confirmation and handle duplicate or interrupted booking requests
- [x] Return structured results and support booking lookup by ID
- [x] Add workflow and booking recovery tests

## Phase 6: Database

- [x] Add SQLAlchemy tables for travel requests and confirmed bookings
- [x] Save request and booking records with versioned session updates
- [x] Import existing session snapshots and their latest stored confirmations
- [x] Look up local bookings and retain provider lookup for earlier records
- [x] Verify restart, rollback, and booking retry using SQLite and MCP

## Phase 7: Frontend

- [x] Build the responsive Wayfare landing page and React chat planner
- [x] Show trip progress, travel options, review and booking confirmation
- [x] Restore active sessions and look up saved booking IDs
- [x] Handle loading and errors, support keyboard navigation and reduced motion
- [x] Verify the production build and booking flow in Chromium against FastAPI

## Phase 8: Testing and refinement  ⬜
