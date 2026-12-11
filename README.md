# Travel Ticket Booking Agent

A FastAPI prototype for searching and simulating train, bus, and flight bookings in chat. The LLM extracts trip details. LangGraph routes each turn through validation, MCP search, selection, passenger collection, and confirmation. The bundled mock provider supplies the inventory and booking records.

## Run locally

From the repository root in an Anaconda prompt or a PowerShell session initialized for Conda:

~~~powershell
cd backend
pip install -e ".[dev]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
~~~

Set `LLM_API_KEY` in `.env` and configure `LLM_PROVIDER` and `LLM_MODEL` as needed. For a fresh environment, install dependencies with `python -m pip install -e ".[dev]"`. Start the backend with:

~~~powershell
python -m uvicorn app.main:app --reload
~~~

Visit `http://127.0.0.1:8000/docs` for the interactive API. The mock MCP subprocess starts on the first tool call.

## Run the React frontend

Keep the backend running. In a separate terminal, use Node.js 20.19+ or 22.12+ and run these commands from the repository root:

~~~powershell
cd frontend
npm.cmd ci
npm.cmd run dev
~~~

Open `http://localhost:5173`. Wayfare sends requests through Vite’s development proxy to the backend at `http://127.0.0.1:8000`. Set `API_PROXY_TARGET` in `frontend/.env.local` if the backend runs elsewhere.

The planner supports chat, trip resumption, structured results, passenger review, explicit confirmation, and booking lookup. The browser stores the active session ID and recent booking IDs locally. It restores the trip state from the backend on reload. API keys belong in `backend/.env`.

Run `npm.cmd test` for the frontend API client tests and `npm.cmd run build` to create `frontend/dist`. When hosting the build, forward same-origin `/api` requests to FastAPI. A deployment with a separate API origin can set `VITE_API_BASE_URL` at build time and allow the frontend origin in the backend’s `CORS_ORIGINS`.

## Try a booking

Send these messages to `POST /api/chat`. The first message can omit `session_id`. Reuse the returned ID for every follow-up.

1. `Train from Jaipur to Delhi tomorrow for two people`
2. `Select option 1`
3. `Alex Demo, 30; Casey Demo, 27`
4. `Confirm booking`

Use fictional names and ages. You can submit passengers across multiple messages. At review, `Change passengers` starts passenger entry again and `Decline booking` returns to the search results. Changing trip details invalidates the previous selection and review. Use `Search again` to retry a search or `Retry booking` when a confirmed booking is awaiting a provider result.

The chat response includes the workflow status and structured results, selected option, summary, or confirmation as applicable. `GET /api/session/{session_id}` retrieves the saved conversation. After booking, use `GET /api/bookings/{booking_id}` or send `Booking status` in the same session. Run this prototype locally with mock data since the API has no authentication.

## Workflow and persistence

Each request runs a bounded graph and saves its conversation state in the existing SQLite session repository. Waiting for the next message ends the current run. The next request loads the saved session and routes from that stage. The same session IDs from earlier phases still work.

Search results are ordered by fare, departure time, and option ID. Explicit confirmation is matched against the user's message and the current review. The repository records the approved review with an optimistic version check before the provider is called. The provider uses its own SQLite database to prevent booking the same session and option twice, including when a response is lost and the user retries.

The application database configured by `DATABASE_URL` stores the session checkpoint, one travel-request record for each distinct request in a session, and confirmed bookings linked to their request. The checkpoint and its records commit together. The first database access automatically creates the Phase 6 tables and imports the latest saved request and confirmation from each earlier session. Provider-only historical bookings remain available by booking ID through `MOCK_PROVIDER_DB`. Confirmed bookings saved in the application database can be retrieved while the provider is offline.

If extraction fails, `503 llm_unavailable` indicates a temporary model outage, `504 llm_timeout` indicates a deadline, and `429 llm_rate_limited` indicates that the provider reported a usage limit. A failed extraction leaves the saved trip state available for a retry.

## Tests

From `backend` in the `minorProject` environment, run `python -m pytest`. The default suite uses a scripted LLM and the mock MCP provider. The optional live LLM tests run with `python -m pytest -m live` and make calls with your configured provider key.

For browser integration tests, activate `minorProject` and run the following from `frontend`:

~~~powershell
npm.cmd ci
npx.cmd playwright install chromium
npm.cmd run test:e2e
~~~

The browser suite builds the frontend and starts isolated FastAPI and Vite processes on ports 8767 and 5177. It uses SQLite and the mock MCP provider to check session resumption, booking review, duplicate confirmation, and lookup. It also checks mobile layout and error recovery with the LLM disabled. To use an existing Chromium installation, set `WAYFARE_CHROMIUM_PATH` to its executable path. Set `WAYFARE_TEST_PYTHON` if the backend's Python is outside your PATH.
