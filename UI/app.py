from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st
from google.cloud import storage

BUCKET = "fantasysgpsystem-outputs"
ARCHIVE_PREFIXES = (
    "projections/",
    "stats/",
    "ros/",
    "eoy/",
    "auction_calculator_exports/",
    "results/",
)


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
    folder = st.selectbox("Folder", ["", *ARCHIVE_PREFIXES])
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


st.title("Fantasy SGP - Data Viewer")
archive_view()
