# Application Workflow

This guide follows the application from its command-line entry point through account authentication, the LangGraph workflow, flight search, and a no-payment Duffel hold. It describes the behavior wired into the current code, rather than every capability mentioned in prompts or older design notes.

## What is currently implemented

- FastAPI registration, login, current-user, and authenticated travel-chat endpoints.
- A supervisor-led flight search that can pause for missing information, offer selection, and passenger details.
- Duffel flight search and creation of a hold order after the user selects an offer.
- PostgreSQL persistence for users and LangGraph checkpoints.
- Holds support exactly one adult and do not support children or infants. Payment is not integrated.

The graph currently has no hotel agent node or hotel route. Hotel fields and tools in the wider repository do not mean hotel booking is available through `/travel/chat`.

## 1. Process entry and application startup

The `ai-travel` console command is declared in [pyproject.toml](./pyproject.toml):

```text
ai-travel = "ai_travel:main"
```

The installed command calls `main()` in [src/ai_travel/__init__.py](./src/ai_travel/__init__.py). That function starts Uvicorn and points it at `main:app`. It adds the current directory to Uvicorn's import path, so run the command from the repository root.

The FastAPI `app` is created in [main.py](./main.py). During application startup, its lifespan:

1. Reads `DATABASE_URL`.
2. Opens a LangGraph `PostgresSaver` checkpointer and runs its setup.
3. Builds the travel graph with that PostgreSQL checkpointer and stores it on `app.state.travel_graph`.
4. Keeps the checkpointer open while the server is running.

The SQLAlchemy database connection used by account endpoints and the LangGraph checkpointer both use PostgreSQL. The account table is created by the Alembic migration; the graph checkpointer initializes its own tables at startup.

The application exposes Swagger UI at `http://127.0.0.1:8000/docs` by default. `HOST` and `PORT` can override the address and port.

## 2. Account and authentication flow

The API defines four routes in [main.py](./main.py):

| Route | Authentication | Purpose |
|---|---|---|
| `POST /auth/register` | No | Validate account fields, hash the password, and create a user |
| `POST /auth/login` | No | Verify the password and return a JWT access token |
| `GET /auth/me` | Bearer token | Return the signed-in user's public profile |
| `POST /travel/chat` | Bearer token | Start or resume that user's travel conversation |

Registration and travel request/response shapes are in [schemas.py](./schemas.py). Registration validates the email, E.164 phone number, ISO alpha-2 country code, and required profile fields. Passwords are stored as hashes, not plaintext. Login issues an HS256 JWT that expires after 60 minutes.

For protected routes, [auth.py](./auth.py) reads the bearer token, verifies its signature and expiry, then loads the user from the database. The user's profile fields are returned as context to the travel graph; the password hash is not included.

The SQLAlchemy `User` model is in [models.py](./models.py). The initial users-table migration is [0001_create_users.py](./migrations/versions/0001_create_users.py).

## 3. Travel-chat request and thread identity

`POST /travel/chat` accepts a message and an optional UUID `conversation_id`. If omitted, the API generates one. It constructs a thread ID in this form:

```text
user:<authenticated-user-id>:conversation:<conversation-id>
```

This keeps each user's graph checkpoint separate from another user's conversation, even if they provide the same conversation UUID.

The route also passes the authenticated user's name, contact details, and home location into the graph. The location is only an origin hint when the conversation does not already specify an origin.

`run_travel_agent()` in [agents/graph.py](./agents/graph.py) checks the checkpoint for pending interrupts:

- If one is pending, it resumes that graph thread with the new `message`.
- Otherwise, it starts a fresh graph run with a `HumanMessage` and initializes the travel state.

Therefore, every answer to a clarification, offer-selection, or passenger-details prompt must use the same `conversation_id`. Leaving it out creates a new thread instead of continuing the paused one.

The API response includes the conversation ID, latest assistant message, status, interrupt data (when paused), flight options, and hold summary. Passenger IDs returned by Duffel are removed from the user-facing flight options.

## 4. Graph and supervisor

The state fields are declared in [state.py](./state.py). They include the message history, user context, extracted flight details, search results, selected offer, booking details, and hold result.

The graph is assembled in [agents/graph.py](./agents/graph.py):

```text
START -> supervisor
          |
          +-> flight_agent -> flight_selection -> flight_hold
```

Nodes choose their next destination by returning LangGraph `Command` objects. Search, selection, and passenger-detail steps can pause with `interrupt()` and resume on a later request. A `MemorySaver` graph is available for direct development/test use when no checkpointer is supplied; the running FastAPI app supplies a PostgreSQL checkpointer.

The supervisor in [agents/supervisor.py](./agents/supervisor.py):

1. Checks whether the latest conversation is travel-related using structured JSON output.
2. Extracts trip information from the conversation history.
3. Supplies the authenticated user's home location as a default-origin hint only.
4. Routes a flight request to `flight_agent`.

The extraction prompt is [extraction_prompt.md](./prompts/extraction_prompt.md). It asks the extractor to inspect all user messages, resolve relative dates with `get_today_date`, and use Tavily when it needs to identify airport codes. The extractor is initialized as a Groq model in [llm/extractor_llm.py](./llm/extractor_llm.py). The classifier uses the shared provider wrapper in [llm/provider.py](./llm/provider.py), which can retry rate-limit failures with Gemini.

If the query is not travel-related, the supervisor returns a scope-limiting reply. If it does not identify a flight request, it returns a message saying it could not identify a flight search request. Although the extraction schema contains hotel fields, the current graph does not route hotel requests to a hotel node.

## 5. Flight validation and search

The flight logic lives in [agents/flight_agent.py](./agents/flight_agent.py). Before searching, `flight_agent_node` requires:

- A three-letter IATA origin.
- A three-letter IATA destination.
- A valid departure date in `YYYY-MM-DD` form.

If any are missing, the graph pauses with an interrupt of type `flight_search_details`. The user replies in the same conversation. The node appends the clarification to the graph's messages and routes back to the supervisor so it can re-extract from the full conversation.

Defaults are economy, one adult, no children, and no infants. If the extracted passenger counts exceed the supported one-adult-only flow, the graph stops without searching.

Once the required details are valid, `flight_agent_node` calls `search_flight()` from [tools/flight_tool.py](./tools/flight_tool.py). That function:

1. Builds one Duffel slice for a one-way trip, or two slices when a return date is supplied.
2. Calls Duffel to create an offer request.
3. Sorts the offers by total amount and keeps up to five.
4. Compacts each offer into the route, schedule, airline, price, and offer ID used by the selection flow.
5. Keeps the offer-request passenger IDs in graph state for a later order; these IDs are not shown to the user.

If no offers are returned, the graph ends with a no-options message. Otherwise, it saves the results and moves to `flight_selection`.

## 6. Human selection and resume

`flight_selection_node` pauses with an interrupt of type `flight_offer_selection`. The interrupt contains a question and the available options. The API also returns those options as `flight_options`.

The user selects by sending the offer ID in a new `POST /travel/chat` request with the same conversation ID:

```json
{
  "conversation_id": "the-uuid-from-the-previous-response",
  "message": "the-selected-offer-id"
}
```

The node matches the reply against the current search results. An unrecognized or ambiguous ID causes it to ask again. A valid selection must have exactly one adult Duffel passenger record before it can continue to `flight_hold`.

## 7. Passenger details and Duffel hold

The selected offer already has a Duffel passenger ID from the offer request. The authenticated account supplies given name, family name, email, and phone. If not supplied earlier in the conversation, `flight_hold_node` pauses for:

- Title (`mr`, `mrs`, `ms`, `miss`, or `mstr`)
- Birth date (`YYYY-MM-DD`, not in the future)
- Gender (`m`, `f`, or `x`)

Reply with the same conversation ID, for example:

```json
{
  "conversation_id": "the-same-uuid",
  "message": "title: ms; born_on: 1990-01-31; gender: f"
}
```

After validation, `build_passenger_for_booking()` assembles the passenger object and `book_flight()` calls Duffel's order-creation API with the chosen offer, that passenger, and `hold=True`. No payment is submitted. The returned state contains a limited order summary (such as ID, booking reference, and expiry when present), not the full passenger data. A successful response has `status: "hold_created"` and `flight_hold_created: true`.

Selecting the offer authorizes this hold; there is no separate payment or ticket-purchase step in the current flow.

## 8. Configuration and running locally

Create a `.env` file in the repository root. The application loads environment variables from it. The main integrations use:

| Variable | Used for |
|---|---|
| `DATABASE_URL` | PostgreSQL account database and graph checkpointer |
| `JWT_SECRET_KEY` | Signing and verifying access tokens; use at least 32 random bytes |
| `GROQ_API_KEY` | Primary LLM provider |
| `GOOGLE_API_KEY` or `GEMINI_API_KEY` | Gemini fallback or provider configuration |
| `TAVILY_API_KEY` | Web search used during extraction |
| `DUFFEL_ACCESS_TOKEN` | Live flight search and order holds |
| `HOST`, `PORT` | Optional server bind address |

The model provider and model names can also be customized with `LLM_PRIMARY_PROVIDER`, `GROQ_*_MODEL`, and `GEMINI_*_MODEL` variables; see [llm/provider.py](./llm/provider.py).

From the repository root:

```powershell
uv sync
uv run alembic upgrade head
uv run ai-travel
```

Then open `http://127.0.0.1:8000/docs`. Register, log in, authorize Swagger with the returned access token, and call `/travel/chat`. Keep `.env` private and do not commit credentials.

## 9. Important implementation notes

- `FLIGHT_AGENT_PROMPT` is loaded from [flight_agent_prompt.md](./prompts/flight_agent_prompt.md), but the current flight nodes do not invoke an LLM with that prompt. Search, ID validation, clarification, and hold decisions are implemented directly in Python.
- `resume_travel_agent()` exists as a graph helper, but the FastAPI route resumes through `run_travel_agent()` by detecting the checkpoint's pending interrupt.
- Live Duffel and LLM credentials are needed to exercise real external calls. Automated tests mock those services.
- A Duffel hold is not a paid ticket. Payment integration and hotel routing are outside the current graph.
