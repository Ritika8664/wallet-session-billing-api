# Wallet-Based Per-Minute Consultation Billing API

A backend-only Django REST Framework service for a paid 1:1 consultation platform with role-based JWT authentication, prepaid wallet management, idempotent mock recharge callbacks, consultation session state-machine enforcement, and synchronous per-minute billing.

## Tech Stack

- **Python** 3.13
- **Django** 5.2
- **Django REST Framework** 3.18
- **SimpleJWT** (`djangorestframework-simplejwt`)
- **SQLite** (local development & automated tests)

---

## Setup & Running Locally

### 1. Create and activate a virtual environment

```bash
python -m venv .venv
```

On Windows (PowerShell):

```powershell
.\.venv\Scripts\Activate.ps1
```

On macOS / Linux:

```bash
source .venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment variables (optional)

```bash
cp .env.example .env
```

Default development settings work out of the box with SQLite if `.env` is omitted.

### 4. Apply database migrations

```bash
python manage.py migrate
```

### 5. Start the development server

```bash
python manage.py runserver
```

### 6. Run the automated test suite

```bash
python manage.py test --verbosity=2
```

---

## State Machine Diagram

```mermaid
stateDiagram-v2
    [*] --> unassigned: User creates session
    unassigned --> assigned: User assigns provider
    assigned --> accepted_by_provider: Provider accepts session
    accepted_by_provider --> in_progress: User starts session (balance >= 5 x per_minute_cost)
    in_progress --> completed: User ends session (settles unbilled mins; ended_by=user or system if insufficient balance)
    in_progress --> completed: Provider ends session (settles unbilled mins; ended_by=provider or system if insufficient balance)
    in_progress --> completed: Billing detects insufficient balance for next minute (ended_by=system, reason=insufficient_balance)
    completed --> [*]
```

---

## Entity-Relationship (ER) Diagram

```mermaid
erDiagram
    USER {
        int id PK
        string username UK
        string email UK
        string password
        string role "USER | PROVIDER"
        datetime date_joined
    }

    WALLET {
        int id PK
        int user_id FK, UK
        decimal balance ">= 0.00"
        datetime created_at
        datetime updated_at
    }

    RECHARGE_TRANSACTION {
        int id PK
        int user_id FK
        decimal amount "> 0.00"
        string reference UK
        string status "pending | success | failed"
        datetime created_at
        datetime updated_at
    }

    CONSULTATION_SESSION {
        int id PK
        int user_id FK
        int provider_id FK "nullable"
        decimal per_minute_cost "> 0.00"
        string status "unassigned | assigned | accepted_by_provider | in_progress | completed"
        datetime start_time "nullable"
        datetime end_time "nullable"
        int billed_minutes
        decimal total_amount_charged ">= 0.00"
        string ended_by "user | provider | system (nullable)"
        string ending_reason
        datetime created_at
        datetime updated_at
    }

    USER ||--|| WALLET : "owns one"
    USER ||--o{ RECHARGE_TRANSACTION : "initiates"
    USER ||--o{ CONSULTATION_SESSION : "books (user_id)"
    USER ||--o{ CONSULTATION_SESSION : "consults (provider_id)"
```

---

## API Documentation

All protected endpoints require the header:

```text
Authorization: Bearer <access_token>
```

### Authentication & Profile

#### 1. Register Account
- **Endpoint:** `POST /api/auth/register/`
- **Role / Auth:** Public (`AllowAny`)
- **Request Body:**
```json
{
  "username": "alice",
  "email": "alice@example.com",
  "password": "password123",
  "role": "USER"
}
```
  *(Supported `role` values: `"USER"`, `"PROVIDER"`. Defaults to `"USER"`.)*
- **Example Response (`201 Created`):**
```json
{
  "user": {
    "id": 1,
    "username": "alice",
    "email": "alice@example.com",
    "role": "USER",
    "date_joined": "2026-12-11T12:00:00Z"
  },
  "tokens": {
    "refresh": "<refresh_jwt>",
    "access": "<access_jwt>"
  }
}
```

#### 2. Login
- **Endpoint:** `POST /api/auth/login/`
- **Role / Auth:** Public (`AllowAny`)
- **Request Body:**
```json
{
  "username": "alice",
  "password": "password123"
}
```
- **Example Response (`200 OK`):**
```json
{
  "refresh": "<refresh_jwt>",
  "access": "<access_jwt>",
  "user": {
    "id": 1,
    "username": "alice",
    "email": "alice@example.com",
    "role": "USER",
    "date_joined": "2026-12-11T12:00:00Z"
  }
}
```

#### 3. Refresh Access Token
- **Endpoint:** `POST /api/auth/token/refresh/`
- **Role / Auth:** Public (`AllowAny`)
- **Request Body:**
```json
{
  "refresh": "<refresh_jwt>"
}
```
- **Example Response (`200 OK`):**
```json
{
  "access": "<new_access_jwt>"
}
```

#### 4. Get Current User
- **Endpoint:** `GET /api/auth/me/`
- **Role / Auth:** Authenticated (`USER` or `PROVIDER`)
- **Example Response (`200 OK`):**
```json
{
  "id": 1,
  "username": "alice",
  "email": "alice@example.com",
  "role": "USER",
  "date_joined": "2026-12-11T12:00:00Z"
}
```

---

### Wallet & Recharges

#### 5. View Wallet Balance
- **Endpoint:** `GET /api/wallet/`
- **Role / Auth:** Authenticated (`USER` or `PROVIDER`)
- **Example Response (`200 OK`):**
```json
{
  "id": 1,
  "user_id": 1,
  "username": "alice",
  "balance": "100.00",
  "updated_at": "2026-12-11T12:05:00Z"
}
```

#### 6. Initiate Mock Recharge
- **Endpoint:** `POST /api/wallet/recharge/`
- **Role / Auth:** `USER` role only
- **Request Body:**
```json
{
  "amount": "100.00",
  "reference": "RCH-CUSTOM-001"
}
```
  *(`reference` is optional; if omitted, a unique reference is generated.)*
- **Example Response (`201 Created`):**
```json
{
  "id": 1,
  "user_id": 1,
  "amount": "100.00",
  "reference": "RCH-CUSTOM-001",
  "status": "pending",
  "created_at": "2026-12-11T12:04:00Z",
  "updated_at": "2026-12-11T12:04:00Z"
}
```

#### 7. Mock Payment Callback / Webhook
- **Endpoint:** `POST /api/wallet/recharge/callback/`
- **Role / Auth:** Public webhook endpoint (`AllowAny`)
- **Request Body:**
```json
{
  "reference": "RCH-CUSTOM-001",
  "status": "success"
}
```
  *(Supported `status` values: `"success"`, `"failed"`.)*
- **Example Response (`200 OK`):**
```json
{
  "transaction": {
    "id": 1,
    "user_id": 1,
    "amount": "100.00",
    "reference": "RCH-CUSTOM-001",
    "status": "success",
    "created_at": "2026-12-11T12:04:00Z",
    "updated_at": "2026-12-11T12:05:00Z"
  },
  "already_processed": false,
  "wallet_balance": "100.00"
}
```
  *(Duplicate callbacks for already-finalized transactions return `200 OK` with `"already_processed": true` and do not credit the wallet again.)*

#### 8. List Recharge Transactions
- **Endpoint:** `GET /api/wallet/recharges/`
- **Role / Auth:** Authenticated (`USER` or `PROVIDER`, scoped to own transactions)
- **Example Response (`200 OK`):**
```json
[
  {
    "id": 1,
    "user_id": 1,
    "amount": "100.00",
    "reference": "RCH-CUSTOM-001",
    "status": "success",
    "created_at": "2026-12-11T12:04:00Z",
    "updated_at": "2026-12-11T12:05:00Z"
  }
]
```

---

### Consultation Sessions & Billing

#### 9. List My Sessions
- **Endpoint:** `GET /api/sessions/`
- **Role / Auth:** Authenticated (`USER` sees owned sessions; `PROVIDER` sees assigned sessions)
- **Example Response (`200 OK`):**
```json
[
  {
    "id": 1,
    "user_id": 1,
    "provider_id": 2,
    "per_minute_cost": "10.00",
    "status": "in_progress",
    "start_time": "2026-12-11T12:10:00Z",
    "end_time": null,
    "billed_minutes": 2,
    "total_amount_charged": "20.00",
    "ended_by": null,
    "ending_reason": "",
    "created_at": "2026-12-11T12:06:00Z",
    "updated_at": "2026-12-11T12:12:00Z"
  }
]
```

#### 10. Create Consultation Session
- **Endpoint:** `POST /api/sessions/`
- **Role / Auth:** `USER` role only
- **Request Body:**
```json
{
  "per_minute_cost": "10.00"
}
```
  *(`per_minute_cost` is optional and defaults to `DEFAULT_PER_MINUTE_COST`.)*
- **Example Response (`201 Created`):**
```json
{
  "id": 1,
  "user_id": 1,
  "provider_id": null,
  "per_minute_cost": "10.00",
  "status": "unassigned",
  "start_time": null,
  "end_time": null,
  "billed_minutes": 0,
  "total_amount_charged": "0.00",
  "ended_by": null,
  "ending_reason": "",
  "created_at": "2026-12-11T12:06:00Z",
  "updated_at": "2026-12-11T12:06:00Z"
}
```

#### 11. Get Session Details
- **Endpoint:** `GET /api/sessions/<session_id>/`
- **Role / Auth:** Session participant (`session.user` or `session.provider`)
- **Example Response (`200 OK`):** Returns the session object shown above.

#### 12. Assign Provider
- **Endpoint:** `POST /api/sessions/<session_id>/assign-provider/`
- **Role / Auth:** `USER` role (must own the session)
- **Request Body:**
```json
{
  "provider_id": 2
}
```
- **Example Response (`200 OK`):** Returns session with `"status": "assigned"` and `"provider_id": 2`.

#### 13. Provider Accepts Session
- **Endpoint:** `POST /api/sessions/<session_id>/accept/`
- **Role / Auth:** `PROVIDER` role (must be the assigned provider)
- **Request Body:** `{}` (empty)
- **Example Response (`200 OK`):** Returns session with `"status": "accepted_by_provider"`.

#### 14. User Starts Session
- **Endpoint:** `POST /api/sessions/<session_id>/start/`
- **Role / Auth:** `USER` role (must own the session)
- **Request Body:** `{}` *(or optional `{"per_minute_cost": "10.00"}` to fix the rate at start)*
- **Example Response (`200 OK`):** Returns session with `"status": "in_progress"` and `"start_time"` set.
- **Error Response (`400 Bad Request` if balance < 5 × `per_minute_cost`):**
```json
{
  "detail": "Insufficient wallet balance to start session. Minimum required is 50.00 (5 x 10.00), current balance is 40.00."
}
```

#### 15. Trigger Per-Minute Billing (and System Auto-End)
- **Endpoint:** `POST /api/sessions/<session_id>/bill/`
- **Role / Auth:** Authenticated session participant (`session.user` or `session.provider`)
- **Request Body:** `{}`
- **Example Response (`200 OK`, normal billing):**
```json
{
  "session": {
    "id": 1,
    "user_id": 1,
    "provider_id": 2,
    "per_minute_cost": "10.00",
    "status": "in_progress",
    "start_time": "2026-12-11T12:10:00Z",
    "end_time": null,
    "billed_minutes": 2,
    "total_amount_charged": "20.00",
    "ended_by": null,
    "ending_reason": "",
    "created_at": "2026-12-11T12:06:00Z",
    "updated_at": "2026-12-11T12:12:00Z"
  },
  "newly_billed_minutes": 2,
  "amount_charged_now": "20.00",
  "auto_ended": false,
  "wallet_balance": "80.00"
}
```
- **Example Response (`200 OK`, insufficient balance auto-end):**
```json
{
  "session": {
    "id": 1,
    "user_id": 1,
    "provider_id": 2,
    "per_minute_cost": "10.00",
    "status": "completed",
    "start_time": "2026-12-11T12:10:00Z",
    "end_time": "2026-12-11T12:16:05Z",
    "billed_minutes": 5,
    "total_amount_charged": "50.00",
    "ended_by": "system",
    "ending_reason": "insufficient_balance",
    "created_at": "2026-12-11T12:06:00Z",
    "updated_at": "2026-12-11T12:16:05Z"
  },
  "newly_billed_minutes": 5,
  "amount_charged_now": "50.00",
  "auto_ended": true,
  "wallet_balance": "5.00"
}
```

#### 16. User Ends Session
- **Endpoint:** `POST /api/sessions/<session_id>/end/`
- **Role / Auth:** `USER` role (must own the session)
- **Request Body:** `{"reason": "consultation_finished"}` *(optional)*
- **Behavior:** Settles all completed, unbilled minutes before completing the session (partial minutes remain uncharged). If the wallet cannot cover the next minute, system termination (`ended_by="system"`, `ending_reason="insufficient_balance"`) takes precedence.
- **Example Response (`200 OK`):** Returns session with `"status": "completed"`, `"ended_by": "user"` (or `"system"` if insufficient balance).

#### 17. Provider Ends Session
- **Endpoint:** `POST /api/sessions/<session_id>/provider-end/`
- **Role / Auth:** `PROVIDER` role (must be the assigned provider)
- **Request Body:** `{"reason": "completed_by_provider"}` *(optional)*
- **Behavior:** Settles all completed, unbilled minutes before completing the session (partial minutes remain uncharged). If the wallet cannot cover the next minute, system termination (`ended_by="system"`, `ending_reason="insufficient_balance"`) takes precedence.
- **Example Response (`200 OK`):** Returns session with `"status": "completed"`, `"ended_by": "provider"` (or `"system"` if insufficient balance).

---

## Key Implementation Decisions

1. **Service-Layer Separation:** Business logic lives in `accounts/services.py`, `wallet/services.py`, and `consultations/services.py`, keeping DRF views thin and focused on HTTP serialization and permissions.
2. **Exact Decimal Money Math & DB Constraints:** All monetary amounts use `DecimalField` (never `float`), backed by model validators and database `CheckConstraint` guards (`wallet_balance_non_negative`, `recharge_amount_positive`, `session_per_minute_cost_positive`).
3. **Atomic Idempotent Callbacks & Billing:** Both `process_recharge_callback` and `bill_session` (plus manual session ending settlement) run inside `transaction.atomic()` with `select_for_update()` row locking (database-level transaction locking on SQLite, row-level locking on PostgreSQL/MySQL). Recharge callbacks exit early if status is no longer `pending`, and billing tracks `billed_minutes` against `floor((now - start_time) / 60)` so the same minute can never be charged twice. After every minute deduction, the remaining balance is checked against `per_minute_cost` and the session immediately auto-ends if the next minute cannot be covered.
4. **Explicit State Machine Validation:** `ALLOWED_TRANSITIONS` defines every valid lifecycle edge. Disallowed transitions raise `InvalidStateTransitionError`, mapped by `config.exceptions.custom_exception_handler` to HTTP `400 Bad Request`.
5. **Single Active Session Rule:** A user cannot create a new session while holding an open session (`unassigned`, `assigned`, `accepted_by_provider`, or `in_progress`), enforced both via `lock_user_wallet` serialization in `create_session` and a database partial `UniqueConstraint` (`unique_active_session_per_user`).
6. **Automatic Wallet Provisioning:** Users receive a single `OneToOneField` wallet both inside `register_user` and via a `post_save` signal in `wallet/signals.py` so even users created directly in tests always have one wallet.

---

## Assumptions & Limitations

1. **Synchronous Billing Model:** Per-minute charges are applied synchronously when `POST /api/sessions/<id>/bill/` is called or when a session is ended manually via `/end/` or `/provider-end/` (no background Celery/cron worker is included).
2. **Whole-Minute Rounding:** Only completed 60-second minutes (`floor((now - start_time) / 60)`) are billed; partial minutes remain uncharged on both billing and manual session ending.
3. **Minimum Start Balance & Immediate Auto-End:** Starting a session requires `wallet.balance >= 5 x per_minute_cost`. After every minute deduction, if the remaining balance is less than `per_minute_cost`, the session completes immediately with `ended_by="system"` and `ending_reason="insufficient_balance"`.
4. **Mock Payment Webhook:** `POST /api/wallet/recharge/callback/` uses `AllowAny` for local mock testing. A production deployment must verify payment-gateway webhook signatures (e.g., HMAC) and IP/secret headers.
5. **SQLite Concurrency vs. PostgreSQL:** Default local setup uses SQLite, where `select_for_update()` is a no-op and concurrent conflicting writes raise `database is locked` rather than queueing cleanly on row locks. True PostgreSQL row-level locking (`select_for_update()`) has not been executed against a live PostgreSQL server in this environment.
6. **Simulated Elapsed Time in Tests:** Automated and local E2E tests simulate elapsed minutes by adjusting `ConsultationSession.start_time` rather than sleeping real wall-clock minutes.

---

## AI Assistance Disclosure

Portions of the project boilerplate, service structure, automated tests, and documentation in this repository were drafted and verified with AI coding assistance, then tested locally using Django's test runner.
