# Optional database publication

Excel remains the calculation input and existing GCS object paths stay unchanged.
`use_gcs` controls GCS independently of `write_database` (default false).
When database writes are enabled, set `publication.season` to an integer and
`publication.projection_system` and `publication.period` to explicit labels.
The projection refresher supplies its per-file projection system. Other callers
can override these values with keyword arguments to `publish_dataset`.
Use a composite system label for combined or derived exports; do not label them
as a single projection system unless that describes their contents.

Supply `DATABASE_URL` (for example a postgresql+pg8000 URL) through the environment,
or use `INSTANCE_CONNECTION_NAME`, `DB_USER`, `DB_PASSWORD`, and `DB_NAME` for a
Cloud SQL Unix socket. No credentials are stored in config.

Each file publication gets a UUID run, context, timestamps, status, total row
count, per-sheet counts, and immutable normalized JSON rows. The initial schema
uses publication_* tables so it does not overwrite the earlier experimental
mirror tables. Future schema changes require explicit migrations.
`latest_successful_run` filters by source path, season, system, and period.
Failed or interrupted (running) runs cannot become latest successful runs.

All enabled destinations must succeed for the publisher to return success.
Both destinations are attempted independently: GCS uploads happen before any
database transaction, and a GCS failure does not prevent database publication.
SQL row writes roll back on failure; a separate failed status is recorded when
the database remains reachable. If recording that status also fails, the original
exception is preserved with a note; the run may remain `running` and cannot become
the latest successful run. Error records store only the exception class.

On partial or total failure, `PublicationError.result` exposes `gcs`, `database`
(`successful`, `failed`, or `skipped`), and the successful database `run_id`, if any.
`PublicationError.errors` maps each failed destination to its original exception;
the first exception is also chained as the cause. A successful database status
means database ingestion succeeded, independently of GCS archival status.

GCS and SQL are not one transaction. Retry only a failed destination using the
existing switches: `use_gcs: false` for a database-only retry, or
`write_database: false` for a GCS-only retry. Use the same original file and context
and verify the database content with the CLI when reconciling a partial result.
Database retries append new immutable runs; they never rewrite successful history.
GCS-only retries do not add database runs. Retrying both destinations may overwrite
the same GCS object and adds another database version. If a commit acknowledgement
is lost, check successful runs and verify their content before retrying: a reported
database failure cannot establish that the server did not commit.
Concurrent uploads to the same GCS object should be serialized by the job caller.
Runs are per file, not an atomic batch of an entire refresh job.

Backfill a downloaded historical GCS file (database only; no GCS rewrite):

```powershell
python publication_cli.py backfill projections/fangraphs_hitting_atc.xlsx projections/fangraphs_hitting_atc.xlsx --season 2026 --projection-system atc --period preseason
python publication_cli.py verify RUN_UUID projections/fangraphs_hitting_atc.xlsx
```

Backfill verifies all normalized row content and counts before reporting success.
Repeat for each archive file with its actual context. Verification exits nonzero
on differences. Duplicate backfills intentionally create new immutable versions.

Run transaction and publisher tests with `python -m unittest discover -s tests`.
Tests use SQLite; deployment should also validate connectivity and transactions
against the target PostgreSQL instance before enabling production writes.

## Streamlit publication browser

The viewer offers **PostgreSQL publications** and **GCS archive** sources.
PostgreSQL discovery shows the latest successful run for each source path,
season, projection system, and period, including its sheets. Failed and running
runs are excluded. Select a source/context and dataset, then filter by exact
player ID or case-insensitive name prefix. Rows are fetched in pages of 25–250;
changing the dataset, player filters, or page size resets to the first page.
The database CSV download contains only the current filtered page. Use the GCS
archive view for the existing file viewer and full-file CSV export behavior.

The viewer uses the same `DATABASE_URL` or Cloud SQL environment variables listed
above; it does not read credentials from forms, repository files, or `config.yml`.
Supply them through the runtime environment or Secret Manager environment
bindings. Database reads do not depend on `write_database` being enabled in the UI.
Use a database role with SELECT access to the publication tables and schema USAGE.
The viewer never initializes, migrates, or writes the publication schema.

For local use, install `UI/requirements.txt`, supply the database environment,
and run from the repository root:

```powershell
python -m streamlit run UI/app.py
```

Build the UI container using its dedicated build helper (Bash or Git Bash):

```bash
bash UI/build_image.sh -t sgp-viewer
docker run --rm -p 8080:8080 -e DATABASE_URL sgp-viewer
```

`UI/build_image.sh` creates a temporary build folder containing only the UI
Dockerfile, UI runtime files and requirements, and a copy of the shared
`db_store.py`. Docker builds from that folder, which is removed when the helper
exits. The source database module stays in its original location. The UI Cloud
Build configuration and deployment script both use this helper, with either
BuildKit or the legacy builder. The job continues using the root `.dockerignore`,
which excludes `UI/`; the UI build does not use that ignore file.
Configure the deployed service's
environment/secrets separately. For Cloud SQL, mount the instance socket and grant
the service account Cloud SQL access; set `INSTANCE_CONNECTION_NAME`, `DB_USER`,
`DB_PASSWORD`, and `DB_NAME`. The existing deployment scripts do not provision a
database or assign these database credentials automatically.

The connection pool is shared across Streamlit reruns; metadata and row queries
are fresh on each interaction or **Refresh publications** click. Restart the
service after rotating database environment values. Missing configuration,
connection failures, query failures, empty publications, and empty filter results
have separate messages. Error messages never display exception text or credentials.
The UI uses one deployment-level database identity; all viewers can see data that
identity can read, consistent with the service's existing access configuration.
