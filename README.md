# AI Travel Agent: System Design

A **travel-only** conversational agent. Users sign in, describe a trip in natural language, and a **supervisor agent** delegates to specialised **flight** and **hotel** sub-agents. The flight flow asks for missing information, presents offers for user selection, and can place a no-payment Duffel hold. Payment is not integrated.

> It is deliberately *not* a general-purpose chatbot: non-travel queries are turned away.

---

## 1. High-level architecture

```mermaid
flowchart TB
    User([User])

    subgraph AUTH["Authentication Layer (JWT)"]
        direction LR
        SU["Create Account"]
        SI["Sign In"]
        JWT["JWT Token"]
        SI --> JWT
    end

    DB[("PostgreSQL<br/>users table")]

    subgraph AGENTS["Travel Agent Layer"]
        direction TB
        GUARD{"Wants to travel?"}
        SUP{{"Supervisor Agent"}}
        FLIGHT["Flight Sub Agent"]
        HOTEL["Hotel Sub Agent"]
        GUARD -- Yes --> SUP
        SUP <--> FLIGHT
        SUP <--> HOTEL
    end

    PAY["Payment"]

    subgraph EXT["External services (proposed)"]
        direction LR
        FAPI["Flight API<br/>e.g. Duffel"]
        HAPI["Hotel API<br/>e.g. Duffel Stays"]
        PSP["Payment provider"]
    end

    User -->|"create account / sign in"| AUTH
    AUTH -->|"saves to"| DB
    AUTH -->|"authenticated user query"| GUARD
    SUP -->|"enough information"| PAY

    FLIGHT -.-> FAPI
    HOTEL -.-> HAPI
    PAY -.-> PSP
```

| Layer | Responsibility |
|---|---|
| **Authentication** | Account creation, sign-in, and issuing a JWT that authorises every later request |
| **PostgreSQL** | Persistent storage of user accounts |
| **Travel Agent** | Scope check, orchestration, flight search and booking, hotel search and booking |
| **Payment** | Takes over once the supervisor has all the information it needs |
| **External services** | Third-party providers behind the sub-agents and payment (proposed, not in the original sketch) |

### Hotelbeds sandbox

Hotel availability and booking use direct HTTP requests to the Hotelbeds test endpoint only (`https://api.test.hotelbeds.com/hotel-api/1.0`). Configure sandbox credentials in the local environment as `HOTELBEDS_API_KEY` and `HOTELBEDS_SECRET`. Each request sends `Api-key` and an `X-Signature` calculated as the lowercase hexadecimal SHA-256 digest of the API key, secret, and current Unix timestamp in seconds concatenated without separators. The API key and secret are never put in prompts or tool arguments. No live endpoint is configured.

Hotel flow: availability search → option selection → rate recheck → explicit user confirmation → guest details → booking. Existing bookings can be looked up by reference; cancellation and booking changes require separate confirmation, and changes are simulated before an update. An existing booking reference is required for booking management. Sandbox data may be limited; no booking is created or changed during tests.

---

## 2. Authentication flow

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant API as Auth API
    participant DB as PostgreSQL
    participant AG as Travel Agent Layer

    U->>API: Create account (name, email, username, password)
    API->>API: Hash password
    API->>DB: Insert user
    DB-->>API: User id (uuid)
    API-->>U: Account created

    U->>API: Sign in (email or username + password)
    API->>DB: Look up user
    DB-->>API: User record with password hash
    API->>API: Verify password hash
    API-->>U: JWT token

    U->>AG: User query + JWT
    AG-->>U: Agent response
```

---

## 3. Agent orchestration flow

```mermaid
flowchart TD
    Q["User Query<br/>authenticated via JWT"] --> G{"Wants to travel?"}

    G -- No --> R["Out-of-scope reply<br/>Not a regular chatbot, travel only"]
    G -- Yes --> S{{"Supervisor Agent"}}

    S -- "Need flight?" --> F["Flight Sub Agent<br/>Get suitable flight<br/>Book flight"]
    S -- "Need accommodation?" --> H["Hotel Sub Agent<br/>Get suitable hotel<br/>Book hotel"]

    F -- results --> S
    H -- results --> S

    S --> E{"Have enough information?"}
    E -- "No (implied)" --> S
    E -- Yes --> P["Payment"]
```

**How it works**

1. **Scope check.** Every authenticated query is first classified as travel-related or not. Non-travel queries get a polite refusal.
2. **Supervisor.** Decides what the trip needs and routes work to the right sub-agent.
3. **Flight Sub Agent.** Finds suitable flights and books the chosen one.
4. **Hotel Sub Agent.** Finds suitable accommodation and books the chosen one.
5. **Loop.** Sub-agents report back to the supervisor, which keeps going until it has enough information.
6. **Payment.** Once the supervisor is satisfied, the flow hands off to payment.

---

## 4. Data model

```mermaid
erDiagram
    USERS {
        uuid id PK
        string first_name
        string last_name
        string email UK
        string hashed_password
        string username UK
        datetime created_at
    }
```

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | Primary key |
| `first_name`, `last_name` | string | |
| `email` | string | Identifier and sign-in credential |
| `hashed_password` | string | Never store the plain password |
| `username` | string | Alternative sign-in credential |
| `created_at` | datetime | |

Sign-in accepts **either** the username or the email, so both need to be unique.

---

## 5. Proposed tech stack

The original sketch does not name technologies. This is a suggested fit:

| Concern | Suggestion |
|---|---|
| API and auth | FastAPI, JWT (e.g. `python-jose` or `PyJWT`), `passlib`/`bcrypt` for hashing |
| Database | PostgreSQL with SQLAlchemy and Alembic migrations |
| Agent orchestration | LangGraph (supervisor plus sub-agent graph), LangSmith for tracing |
| Flights | Duffel API (search, offers, orders) |
| Hotels | Duffel Stays or another accommodation API |
| Payment | Duffel Payments, Stripe, or another provider |
| Deployment | Docker, AWS (EC2 and RDS) or GCP |

### LLM provider fallback

LangSmith tracing is disabled by default so the application does not wait for an unreachable tracing endpoint. Set `AI_TRAVEL_LANGSMITH_TRACING=true` to enable tracing when LangSmith is available and configured.

The agents use Groq as the primary provider and retry a request with Gemini when Groq reports a rate limit or quota exhaustion, including token-per-minute limits returned as HTTP 413 and standard HTTP 429 responses. Set `GROQ_API_KEY` and either `GOOGLE_API_KEY` or `GEMINI_API_KEY` in the environment (a `.env` file is loaded automatically). To make Gemini primary instead, set `LLM_PRIMARY_PROVIDER=gemini`.

Model defaults can be overridden with `GROQ_SUPERVISOR_MODEL`, `GROQ_FLIGHT_MODEL`, `GROQ_HOTEL_MODEL`, `GEMINI_SUPERVISOR_MODEL`, `GEMINI_FLIGHT_MODEL`, and `GEMINI_HOTEL_MODEL`. `GEMINI_MODEL` overrides all Gemini task models unless a task-specific value is set.

---

## 6. Open questions

Things the sketch leaves undecided:

- **`verified` field.** The sign-up form lists a *verified* flag, but the users table does not include it. Decide whether email verification is required, and add the column if so.
- **JWT details.** Access-token lifetime, refresh tokens and logout or revocation.
- **Out-of-scope behaviour.** The exact reply for non-travel queries, and how borderline queries are classified.
- **Supervisor loop.** What counts as "enough information" (dates, origin, destination, passengers, budget) and how many clarifying questions to allow.
- **Booking safety.** Explicit offer selection authorizes a no-payment hold; payment is not integrated.
- **Payment.** Which provider to use and what happens on failure or timeout remain undecided.

## Current API and flight-hold workflow

The FastAPI application exposes these endpoints:

| Method and path | Purpose |
|---|---|
| `POST /auth/register` | Create an account with name, email, E.164 phone, city, state/province, ISO alpha-2 country code, and password |
| `POST /auth/login` | Exchange email and password for a 60-minute bearer token |
| `GET /auth/me` | Return the authenticated user's profile |
| `POST /travel/chat` | Send a message to the authenticated travel agent |

Send `Authorization: Bearer <access_token>` to `/auth/me` and `/travel/chat`. A travel request accepts `message` and an optional `conversation_id`. When the response status is `needs_input`, send the user's answer with the same `conversation_id`; this resumes the paused LangGraph conversation. The flight flow presents offer IDs, accepts a selected offer ID, and then accepts passenger title, birth date, and explicitly stated gender in natural language. It asks a conversational follow-up for missing details and does not infer gender from the account name; the account profile remains the source of the passenger's name and contact details. Current holds support one adult only (no children or infants). A hold is created without payment.

If a transient checkpoint database failure persists through one safe retry before the agent runs, `/travel/chat` returns HTTP 503. Retry the same message and `conversation_id`; the graph was not invoked for that failed request.

Flight search waits up to 30 seconds for supplier results and returns up to five matching offers, sorted by price. It preserves the requested route, dates, and cabin; fewer than five are returned if fewer valid offers are available.

Configure `DATABASE_URL` for PostgreSQL and `JWT_SECRET_KEY` (at least 32 random bytes), plus the existing model-provider credentials and `DUFFEL_ACCESS_TOKEN` for live flight search/holds. Apply the account migration and start the API with:

```shell
uv run alembic upgrade head
uv run ai-travel
```
