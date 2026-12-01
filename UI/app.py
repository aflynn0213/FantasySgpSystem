from io import BytesIO
from pathlib import Path
import sys

import pandas as pd
import streamlit as st
from google.cloud import storage

# Resolve the shared module in local and container launches.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publication.db_store as db
from UI.database import get_read_engine

BUCKET = "fantasysgpsystem-outputs"


@st.cache_data(ttl=300)
def list_files(prefix: str = ""):
    blobs = storage.Client().list_blobs(BUCKET, prefix=prefix)
    return sorted(b.name for b in blobs if b.name.lower().endswith((".csv", ".xlsx")))


@st.cache_data(ttl=300)
def load_blob_to_df(blob_name: str) -> pd.DataFrame:
    data = storage.Client().bucket(BUCKET).blob(blob_name).download_as_bytes()
    if blob_name.lower().endswith(".csv"):
        return pd.read_csv(BytesIO(data))
    return pd.read_excel(BytesIO(data), engine="openpyxl")


def archive_view():
    folder = st.selectbox("Folder", ["", *db.MIRRORED_PREFIXES])
    try:
        files = list_files(prefix=folder)
    except Exception:
        st.error("Could not load the archive. Check the storage connection and try again.")
        return
    if not files:
        st.info("No files found in that folder.")
        return
    pick = st.selectbox("Select file", files, index=len(files) - 1)
    st.caption(f"gs://{BUCKET}/{pick}")
    try:
        frame = load_blob_to_df(pick)
    except Exception:
        st.error("Could not read this archive file. Try again or select another file.")
        return
    st.dataframe(frame, width="stretch")
    st.download_button("Download as CSV", frame.to_csv(index=False).encode("utf-8"),
                       file_name=Path(pick).stem + ".csv", mime="text/csv")


def change_page(delta):
    st.session_state.publication_page += delta


def postgres_view():
    if not db.configured():
        st.info("The publication database is not configured. Use the GCS archive view "
                "or ask the administrator to connect the database.")
        return
    st.button("Refresh publications")  # Rerun fresh metadata/row queries.
    try:
        engine = get_read_engine()
    except Exception:
        st.error("Could not connect to the publication database. Check the database "
                 "configuration and availability, then refresh to retry.")
        return
    try:
        available = db.list_datasets(engine)
    except Exception:
        st.error("Could not load published datasets. Check database access and schema "
                 "setup, then refresh to retry.")
        return
    st.caption("Connected to the publication database. Showing the latest successful "
               "publication for each source, season, projection system, and period.")
    if not available:
        st.info("No successful publications are available yet.")
        return
    # Filter metadata; player rows are fetched only by page from the database.
    selected = available
    for label, field in (("Source path", "source_path"), ("Season", "season"),
                         ("Projection system", "projection_system"), ("Period", "period")):
        options = sorted({item[field] for item in selected})
        choice = st.selectbox(label, [None, *options],
                              format_func=lambda value: "All" if value is None else str(value))
        if choice is not None:
            selected = [item for item in selected if item[field] == choice]
    by_id = {item["id"]: item for item in selected}

    def dataset_label(dataset_id):
        item = by_id[dataset_id]
        return (f"{item['source_path']} / {item['sheet_name']} | {item['season']} | "
                f"{item['projection_system']} | {item['period']}")

    dataset_id = st.selectbox("Dataset", list(by_id), format_func=dataset_label)
    dataset = by_id[dataset_id]
    st.caption(f"Published: {dataset['finished_at']} | {dataset['row_count']:,} rows")
    player_id = st.text_input("Player ID", help="Exact player ID match.").strip()
    name_prefix = st.text_input("Player name starts with", help="Case-insensitive prefix.").strip()
    page_size = st.selectbox("Rows per page", [25, 50, 100, 250], index=2)
    signature = (dataset_id, player_id, name_prefix, page_size)
    if st.session_state.get("publication_query") != signature:
        st.session_state.publication_query = signature
        st.session_state.publication_page = 0
    page = st.session_state.publication_page
    try:
        frame, total = db.query_rows(engine, dataset_id, player_id=player_id,
                                     name_prefix=name_prefix, limit=page_size,
                                     offset=page * page_size)
        if total and page * page_size >= total:
            page = st.session_state.publication_page = (total - 1) // page_size
            frame, total = db.query_rows(engine, dataset_id, player_id=player_id,
                                         name_prefix=name_prefix, limit=page_size,
                                         offset=page * page_size)
    except Exception:
        st.error("Could not load rows from this dataset. Refresh to retry or select another dataset.")
        return
    if not total:
        st.info("No players match these filters." if player_id or name_prefix
                else "This dataset contains no rows.")
        return
    st.caption(f"Rows {page * page_size + 1:,}-{page * page_size + len(frame):,} "
               f"of {total:,} | Page {page + 1} of {(total - 1) // page_size + 1}")
    st.dataframe(frame, width="stretch")
    previous, following = st.columns(2)
    previous.button("Previous page", disabled=page == 0, on_click=change_page, args=(-1,))
    following.button("Next page", disabled=(page + 1) * page_size >= total,
                     on_click=change_page, args=(1,))
    st.download_button("Download current page as CSV", frame.to_csv(index=False).encode("utf-8"),
                       file_name=f"{Path(dataset['source_path']).stem}_page_{page + 1}.csv",
                       mime="text/csv")


st.title("Fantasy SGP - Data Viewer")
source = st.radio("Data source", ["PostgreSQL publications", "GCS archive"], horizontal=True)
if source == "PostgreSQL publications":
    postgres_view()
else:
    archive_view()
