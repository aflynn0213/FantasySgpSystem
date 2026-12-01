"""Backfill local archival files and verify immutable publication runs."""
import argparse
from publication.db_store import get_engine, initialize, ingest_file, verify_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backfill = commands.add_parser("backfill")
    backfill.add_argument("local_path")
    backfill.add_argument("source_path")
    backfill.add_argument("--season", type=int, required=True)
    backfill.add_argument("--projection-system", required=True)
    backfill.add_argument("--period", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("run_id")
    verify.add_argument("local_path")
    commands.add_parser("migrate", help="Apply ordered schema migrations")
    commands.add_parser("schema-status", help="Check that the schema is current")
    args = parser.parse_args()
    engine = get_engine()
    try:
        if args.command == "migrate":
            from publication.publication_migrations.runner import migrate
            migrate(engine)
            print("Publication schema is current")
            return
        if args.command == "schema-status":
            from publication.publication_migrations.runner import check_schema
            try:
                status = check_schema(engine)
            except RuntimeError as exc:
                parser.exit(1, f"{exc}\n")
            print(f"Publication schema is current ({status})")
            return
        initialize(engine)
        if args.command == "backfill":
            run_id = ingest_file(engine, args.local_path, args.source_path,
                                 season=args.season, projection_system=args.projection_system,
                                 period=args.period)
            count = verify_file(engine, run_id, args.local_path)
            print(f"Verified run {run_id}: {count} rows")
        else:
            count = verify_file(engine, args.run_id, args.local_path)
            print(f"Verified {count} rows")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
