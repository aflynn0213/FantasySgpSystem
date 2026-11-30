# Tests and deployment gates

Use Docker to run the tests with Python 3.15, matching both application images
and the GitHub/Cloud Build test jobs. From the repository root in PowerShell:

```powershell
docker run --rm --mount "type=bind,source=$($PWD.Path),target=/workspace,readonly" -w /workspace -e PYTHONDONTWRITEBYTECODE=1 python:3.15-slim sh -c "python -m pip install --no-cache-dir -r requirements.txt && python -m pip check && python -m pytest -q tests -p no:cacheprovider --basetemp=/tmp/pytest"
```

Dependencies and temporary test files live inside the disposable container.
The repository is mounted read-only; no virtual environment or caches are created
in it. Docker retains the downloaded Python image for reuse.
Python itself is selected by the Docker image or `setup-python` workflow step,
not by `requirements.txt`. All select the 3.12 series, not an exact patch version.

`requirements.txt` includes the application dependencies and pytest, and is used
by local development, the test workflows, and the job image.
The tests use temporary Excel files and stub cloud uploads; they need no GCP
credentials, FanGraphs account, Chrome installation, or live downloads.
They cover calculations, parameter normalization, Excel loading, and Excel export.
They do not establish live browser, cloud, or Streamlit compatibility.

## PostgreSQL integration tests

The suite uses `TEST_DATABASE_URL` only, never the application's `DATABASE_URL`.
Use a disposable PostgreSQL database and the `postgresql+pg8000` driver. Each
test creates a random schema and drops only that schema during cleanup. The test
user needs schema creation permission. Without the variable, database integration
tests skip; a configured but unreachable database fails the tests.

For Docker-only local validation in PowerShell:

```powershell
docker network create sgp-test-network
docker run -d --rm --name sgp-test-postgres --network sgp-test-network -e POSTGRES_USER=publication_test -e POSTGRES_PASSWORD=publication_test -e POSTGRES_DB=publication_test postgres:16
docker exec sgp-test-postgres pg_isready -U publication_test -d publication_test
# Wait until pg_isready reports accepting connections, then:
docker run --rm --network sgp-test-network --mount "type=bind,source=$($PWD.Path),target=/workspace,readonly" -w /workspace -e PYTHONDONTWRITEBYTECODE=1 -e TEST_DATABASE_URL=postgresql+pg8000://publication_test:publication_test@sgp-test-postgres:5432/publication_test python:3.15-slim sh -c "python -m pip install -r requirements.txt && python -m pytest -q tests -p no:cacheprovider --basetemp=/tmp/pytest"
docker stop sgp-test-postgres
docker network rm sgp-test-network
```

GitHub Actions runs the **PostgreSQL integration tests** check with a PostgreSQL
16 service and the same driver. Add this check to the branch ruleset alongside
**Python tests**. Require it before enabling production database writes.
Cloud Build's existing unit test step does not provision PostgreSQL; production
deployment must use a revision that passed the GitHub PostgreSQL check.

Coverage includes JSONB, index definitions, query filters/pagination, transaction
rollback, failed/interrupted runs, latest-success selection, and a real
`DATABASE_URL` connection. Cloud SQL environment-to-Unix-socket configuration is
unit-tested; live Cloud SQL networking, IAM, and socket connectivity still need
deployment-environment validation.

## Pull requests

`.github/workflows/tests.yml` runs on every pull request, pushes to `master`,
merge queues, and manual dispatch. It installs `requirements.txt`
on Python 3.15, checks dependency compatibility, and runs the suite on Linux.
It needs no repository secrets.

After pushing the workflow and letting it run once:

1. Open the repository's **Settings > Rules > Rulesets**.
2. Create or edit an active branch ruleset targeting `master`.
3. Enable **Require a pull request before merging** and
   **Require status checks to pass**.
4. Add **Python tests** as a required check, with GitHub Actions as its source.
5. Enable **Require branches to be up to date before merging** if appropriate
   for your team's merge workflow, then save the ruleset.

The workflow reports a check; the ruleset makes its success mandatory to merge.
It does not submit a review approval or change repository settings itself.
See [GitHub's ruleset documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository).

## Google Cloud Build

Both `cloudbuild.yaml` and `UI/cloudbuild.yaml` begin with `python-tests`.
Cloud Build runs steps sequentially by default, so a dependency-installation,
compatibility-check, or test failure stops the build before image push/deployment.
These steps deliberately have no `allowFailure` or parallel `waitFor` override.

Both configurations expect the full repository as their source root. For manual
submissions, run from that root and select `--config=cloudbuild.yaml` or
`--config=UI/cloudbuild.yaml`. The UI image uses `bash UI/build_image.sh` to create
its own temporary build context containing the UI and shared database reader.
It does not use the job's root build context or ignore rules.
The UI gate installs both requirement files and runs the backend suite plus
`UI/tests`. The **Streamlit tests** GitHub Actions job independently installs the
UI requirements and runs `python -m pytest -q UI/tests`. It checks pagination,
filter resets, source/context selection, empty/error states, credential-safe
messages, and continued GCS viewing using Streamlit's headless AppTest framework.
Run these tests locally after installing `UI/requirements.txt` and pytest, or in
a disposable Python container using the same read-only mount shown above.
Database discovery tests in the backend suite run against SQLite and, when
`TEST_DATABASE_URL` is set, PostgreSQL. Live GCS, Cloud SQL IAM/socket connectivity,
and browser rendering still need deployment-environment validation.

Configure deployment triggers for pushes/merges to `master`. Use GitHub Actions
for PR validation: the Cloud Build configurations also deploy (and the job build
executes the job), so they are not test-only PR workflows. Direct Docker builds
or the deployment shell scripts do not execute these YAML test gates.

## Dependency update policy for this change

Both application requirements files pin pandas 3.1.1 and NumPy 2.5.4.
Other libraries retain their existing versions; openpyxl remains at 3.1.5.
Direct dependency pins do not lock transitive packages.
Before deployment, also exercise the live scraping/upload path in your normal
staging process, particularly after Selenium or Cloud Storage updates.
