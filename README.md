# AI Log Debugger

A backend service that takes application logs, pulls out the error events, asks Google Gemini to explain what went wrong, and stores every result in PostgreSQL.

Built to practice the full path from code to production: a REST API, a SQL database, automated tests, a CI/CD pipeline, and a deployment on AWS.

![Analyze request in Postman](docs/images/postman-analyze.png)

## What it does

| Endpoint | Purpose |
|---|---|
| `GET /health` | Check that the service is up (no key needed) |
| `POST /analyze` | Send log text as JSON, get back a summary of the likely cause |
| `POST /analyze/file` | Same, but upload a log file |
| `GET /analyses` | List past analyses, with filters and pagination (`limit`, `offset`) |
| `GET /analyses/{id}` | One analysis, with its extracted error events |

Every endpoint except `/health` needs an `X-API-Key` header. Interactive docs are at `/docs` when the service is running.

## Architecture

```mermaid
flowchart LR
    Dev[Developer] -->|git push to main| GH[GitHub Actions]
    GH -->|1. test| Tests[pytest + Postgres]
    GH -->|2. push image| ECR[(Amazon ECR)]
    GH -->|3. deploy| ECS[ECS Fargate]
    ECR -->|image| ECS
    Client[curl / Postman] -->|HTTP + X-API-Key| ECS
    ECS --> RDS[(RDS PostgreSQL)]
    ECS --> Gemini[Gemini API]
    SM[Secrets Manager] -->|keys at startup| ECS
```

**How a request flows:** the log text is parsed to find error events (timeouts, connection failures, and so on), then sent to Gemini for a plain-language summary. The summary and the extracted events are saved to Postgres, and the result is returned to the caller. If Gemini fails, the request is still saved with a `failed` status and the API returns a 502.

**Tech:** Python 3.13, FastAPI, SQLAlchemy, Alembic, PostgreSQL 16, Podman, pytest, GitHub Actions, AWS (ECR, ECS Fargate, RDS, Secrets Manager, IAM, CloudWatch).

## Try it

Replace `<host>` with the address of a running instance (`localhost` for a local run).

```bash
# health check
curl http://<host>:8000/health

# analyze some logs
curl -X POST http://<host>:8000/analyze \
  -H "X-API-Key: <your-key>" \
  -H "Content-Type: application/json" \
  -d '{"log_text": "2026-12-01 10:00:01 ERROR connection refused to db:5432\n2026-12-01 10:00:05 ERROR request timeout after 30s"}'

# or upload a log file (sample files are in sample_logs/)
curl -X POST http://<host>:8000/analyze/file \
  -H "X-API-Key: <your-key>" \
  -F "file=@sample_logs/test.log"

# list past analyses
curl -H "X-API-Key: <your-key>" "http://<host>:8000/analyses?limit=5"
```

The live demo is not linked on purpose. The AWS deployment runs on a free plan that ends in May 2027, and its IP address changes on every deploy (see Design decisions). The screenshots below show it running.

## Run it locally

You need Podman (with `podman compose`) and a Gemini API key.

1. Copy the example settings and fill in your own values:
   ```bash
   cp .env.example .env
   ```
2. Start the database and the API:
   ```bash
   podman compose up --build
   ```
3. Create the tables (first run only, in a second terminal):
   ```bash
   podman compose exec api alembic upgrade head
   ```
4. Open `http://localhost:8000/docs`.

## Tests

The test suite uses a real PostgreSQL database, not a mock, so queries are tested the way they run in production. Gemini is replaced by a fake, so tests are free and never call the network.

```bash
# one-time: create the test database (the database container must be running)
podman compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE DATABASE logdebugger_test;"'

# one-time: add this line to .env
# TEST_DATABASE_URL=postgresql://<POSTGRES_USER>:<POSTGRES_PASSWORD>@localhost:5432/logdebugger_test

# install and run
pip install -r requirements-dev.txt
pytest
```

74 tests cover the log parser, error extraction, authentication, validation, size limits, pagination and filters, file upload, and the Gemini-failure path. A safety guard refuses to run if the database name does not end in `_test`, so tests can never wipe real data.

## CI/CD

Defined in [`.github/workflows/ci.yml`](.github/workflows/ci.yml). It runs on every push and pull request:

1. **test**: starts a Postgres 16 service container and runs `pytest`
2. **build**: builds the container image to prove it still builds
3. **deploy**: only on a push to `main`, after test and build pass. Builds the image, pushes it to ECR tagged with the commit SHA, and updates the ECS service. It waits until the new task is healthy.

![GitHub Actions run](docs/images/github-actions.png)

GitHub authenticates to AWS with **OIDC**, so no AWS keys are stored in GitHub. The deploy role can only be assumed by workflows running on `main` of this repository, and its permissions are limited to this project's ECR repository, ECS service and one `PassRole`.

## Deployment on AWS

| Piece | What it does |
|---|---|
| ECR | Stores the container images |
| ECS Fargate | Runs the container, with no servers to manage |
| RDS (PostgreSQL) | Stores analyses; not publicly accessible |
| Secrets Manager | Holds the Gemini key, the API key, and the database URL; injected into the container at startup |
| IAM | Execution role (pull image, read secrets) and a separate deploy role for GitHub |
| Security groups | The database accepts connections only from the API's security group |
| CloudWatch | Container logs |
| Budgets | Alerts so a forgotten resource cannot run up a bill |

![Task running in ECS](docs/images/ecs-running.png)
![Image stored in ECR](docs/images/ecr-image.png)

## Design decisions and trade-offs

- **Real Postgres in tests.** Mocks hide SQL mistakes. A real test database catches them, at the cost of a slightly slower suite.
- **Failed analyses are saved.** If Gemini errors, the request is stored with status `failed` so there is a record, and the API returns 502.
- **Constant-time key comparison.** The API key is checked with `hmac.compare_digest` to avoid timing attacks.
- **Separate secrets per environment.** The AWS deployment uses its own API key, different from local development.
- **Secrets never in the repo or the image.** They come from `.env` locally and from Secrets Manager on AWS.
- **No load balancer (HTTP only).** A load balancer would give a stable address and HTTPS, but costs about $16 a month, which is too much for a demo. The trade-off is that the public IP changes on every deploy and traffic is not encrypted. For a real service, I would add an Application Load Balancer with an HTTPS certificate and a domain name.
- **Single task, single AZ database.** Fine for a demo. Production would run several tasks and a multi-AZ database.
- **Migrations with Alembic.** Schema changes are versioned and run as a one-off ECS task, not on app startup.

## Cost and cleanup

Running this on AWS costs roughly $30 a month (database about $15, Fargate about $10, secrets and logs the rest). To stop all charges, delete the RDS instance, the ECS service and cluster, the secrets, and the ECR images.

## Project layout

```
api.py              FastAPI app and endpoints
analyzer.py         Gemini call
prompts.py          Prompt sent to Gemini
log_parser.py       Log parsing
error_events.py     Error event extraction
models.py, db.py    SQLAlchemy models and database session
main.py             Original command-line version
migrations/         Alembic migrations
tests/              pytest suite
sample_logs/        Made-up logs for trying the API
Containerfile       Container image
compose.yaml        Local API + Postgres
.github/workflows/  CI/CD pipeline
```