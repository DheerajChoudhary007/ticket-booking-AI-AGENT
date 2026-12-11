"""Start FastAPI with isolated test state for the browser suite."""
import os
from datetime import timedelta

import uvicorn


def main() -> None:
    os.environ.update(
        DATABASE_URL="sqlite://", MOCK_PROVIDER_DB=":memory:", LLM_API_KEY="",
        APP_ENV="test", APP_TIMEZONE="Asia/Kolkata",
    )

    from app.agent.state import ConversationState, WorkflowStatus
    from app.db.repository import SessionRepository
    from app.domain.dates import get_now
    from app.domain.travel import TravelRequest
    from app.main import create_app

    app = create_app()
    request = TravelRequest(
        origin="Jaipur", destination="Delhi", transport_mode="train",
        travel_date=get_now("Asia/Kolkata").date() + timedelta(days=1), passenger_count=1,
    )
    with app.state.travel_tools.for_mock_provider() as tools:
        options = tools.search_for_request(request).options[:3]
    if not options:
        raise RuntimeError("No mock travel options for the browser test")
    with app.state.database.session() as session:
        SessionRepository(session).save(ConversationState(
            session_id="browser-review", workflow_status=WorkflowStatus.AWAITING_SELECTION,
            travel_request=request, missing_fields=[], search_results=options,
        ), expected_version=None)
    uvicorn.run(app, host="127.0.0.1", port=8767)


if __name__ == "__main__":
    main()
