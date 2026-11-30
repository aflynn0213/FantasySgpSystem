"""Shared read connection for the viewer; credentials come from the environment."""
import streamlit as st
from sqlalchemy import text

import publication.db_store as db_store


@st.cache_resource
def get_read_engine():
    engine = db_store.get_engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        engine.dispose()
        raise
    return engine
