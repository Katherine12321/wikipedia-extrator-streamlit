"""
app.py - Streamlit web UI for the Wikipedia Article Extractor (ISOM3400 Lab 12)

All scraping and parsing comes from wikipedia_extractor_core.py; this file only
handles the page layout, session state and the browser download.

Run locally:  streamlit run app.py
"""

import re

import pandas as pd
import streamlit as st

from wikipedia_extractor_core import (
    ExtractorError,
    WikipediaExtractor,
    build_filename,
    format_txt,
    numbered_filename,
)

# st.set_page_config must be the first Streamlit call.
st.set_page_config(page_title="Wikipedia Extractor", layout="wide")

# --------------------------------------------------------------------------
# Session state: anything that must survive a button click lives here
# --------------------------------------------------------------------------
DEFAULTS = {
    "topic": None,
    "article": None,
    "titles": [],
    "selected": [],
    "sections": [],
    "saved_path": None,           # name of the last file downloaded
    "pending_overwrite": None,
    "pending_filename": None,
    "downloaded_filenames": [],   # files downloaded in this session
}
for key, value in DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = list(value) if isinstance(value, list) else value

# Characters Streamlit Markdown would otherwise interpret ($ starts LaTeX,
# * and _ make bold/italic, # makes a heading ...).
MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]<>#+\-.!|~$])")


def md_escape(text):
    """Escape Markdown so Wikipedia text is shown exactly as written."""
    return MARKDOWN_SPECIAL.sub(r"\\\1", text)


def table_to_dataframe(rows, has_header):
    """Rows of cells (tuples) -> DataFrame with unique column names."""
    width = max(len(row) for row in rows)
    padded = [list(row) + [""] * (width - len(row)) for row in rows]
    if has_header and len(padded) > 1:
        header, data = padded[0], padded[1:]
    else:
        header, data = [""] * width, padded
    columns, seen = [], {}
    for number, name in enumerate(header, start=1):
        name = name or f"Column {number}"
        seen[name] = seen.get(name, 0) + 1
        columns.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return pd.DataFrame(data, columns=columns)


def reset_flow():
    """Forget the current article and everything that depends on it."""
    for key in ("article", "titles", "selected", "sections"):
        st.session_state[key] = list(DEFAULTS[key]) if isinstance(DEFAULTS[key], list) else DEFAULTS[key]


def record_download(filename):
    """on_click callback for the download button."""
    st.session_state.downloaded_filenames.append(filename)
    st.session_state.saved_path = filename


# --------------------------------------------------------------------------
# Robustness: repair inconsistent session state
# --------------------------------------------------------------------------
if st.session_state.article is None and (st.session_state.titles or st.session_state.sections):
    st.session_state.titles = []
    st.session_state.selected = []
    st.session_state.sections = []
    st.session_state.downloaded_filenames = []
    st.rerun()

# --------------------------------------------------------------------------
# Sidebar
# --------------------------------------------------------------------------
with st.sidebar:
    st.header("Wikipedia Extractor")
    st.write("Search a topic, pick sections, preview them and download a .txt file.")
    if st.button("Start Over"):
        for key in list(st.session_state.keys()):
            del st.session_state[key]
        st.rerun()

# --------------------------------------------------------------------------
# Header, guide and progress
# --------------------------------------------------------------------------
st.title("Wikipedia Article Extractor")
with st.expander("How to use this app"):
    st.markdown(
        "1. **Enter a topic** (for example *Ada Lovelace*) and click **Search**.\n"
        "2. **Select sections** from the list (or click **Select all**).\n"
        "3. Click **Extract** and check the preview.\n"
        "4. Click **Download .txt** to save the file to your device."
    )

# Progress row: a placeholder here, filled in at the end of the script so it
# reflects what happened during this run (e.g. a click on Extract).
progress_slot = st.empty()

# --------------------------------------------------------------------------
# Stage 1: search
# --------------------------------------------------------------------------
with st.form("search_form"):
    topic_input = st.text_input("Enter a topic", placeholder="e.g. Ada Lovelace")
    submitted = st.form_submit_button("Search")

if submitted:
    topic = topic_input.strip()
    if not topic:
        st.warning("Please enter a topic before searching.")
    else:
        st.session_state.topic = topic
        reset_flow()
        with st.spinner(f"Searching Wikipedia for '{topic}' ..."):
            article = WikipediaExtractor(topic)
        st.session_state.article = article
        if article.error and not article.candidates:
            st.error(article.error)
        elif not article.error:
            st.session_state.titles = article.section_titles()

article = st.session_state.article

# No exact match: let the user open one of Wikipedia's suggestions.
if article is not None and article.candidates:
    st.info(article.error)
    names = [name for name, _url in article.candidates]
    choice = st.radio("Search results", names)
    if st.button("Open article"):
        url = dict(article.candidates)[choice]
        with st.spinner("Loading article ..."):
            opened = WikipediaExtractor(url=url)
        if opened.error:
            st.error(opened.error)
        else:
            reset_flow()
            st.session_state.article = opened
            st.session_state.titles = opened.section_titles()
            article = opened

# --------------------------------------------------------------------------
# Article info, Stage 2 (select) and Stage 3 (extract)
# --------------------------------------------------------------------------
if article is not None and article.title:
    st.success(f"Found: {article.title}")
    st.write(article.url)
    titles = st.session_state.titles

    if len(titles) <= 1:
        st.warning(
            "This article has no separate sections to choose from. "
            "Please try a different topic."
        )
    else:
        if st.button("Select all"):
            st.session_state.selected = list(titles)
        st.session_state.selected = st.multiselect(
            "Choose the sections to extract",
            options=titles,
            default=[t for t in st.session_state.selected if t in titles],
        )

        if st.button("Extract", type="primary"):
            if not st.session_state.selected:
                st.warning("Please select at least one section first.")
            else:
                try:
                    st.session_state.sections = [
                        article.extract(title) for title in st.session_state.selected
                    ]
                except ExtractorError as exc:
                    st.session_state.sections = []
                    st.error(str(exc))

# --------------------------------------------------------------------------
# Stage 4: preview
# --------------------------------------------------------------------------
if article is not None and article.title and st.session_state.sections:
    with st.container(border=True):
        for section in st.session_state.sections:
            st.markdown(f"### {md_escape(section['title'])}")
            if not section["blocks"]:
                st.caption("(no extractable content)")
            for kind, payload in section["blocks"]:
                if kind == "subheading":
                    st.markdown(f"#### {md_escape(payload[1])}")
                elif kind == "paragraph":
                    st.markdown(md_escape(payload))
                elif kind == "quote":
                    st.markdown("> " + md_escape(payload))
                elif kind == "list":
                    lines = []
                    for depth, marker, text in payload:
                        bullet = marker if marker.endswith(".") else "-"
                        lines.append(f"{'    ' * depth}{bullet} {md_escape(text)}")
                    st.markdown("\n".join(lines))
                elif kind == "table":
                    caption, rows, has_header = payload
                    if caption:
                        st.markdown(f"**{md_escape(caption)}**")
                    st.dataframe(table_to_dataframe(rows, has_header), hide_index=True)

    # ----------------------------------------------------------------------
    # Download (no file is written on the server)
    # ----------------------------------------------------------------------
    proposed = build_filename(article.title)
    if proposed in st.session_state.downloaded_filenames:
        st.warning(
            "You already downloaded a file with this name in this session. "
            "Downloading again will add (2) to the name."
        )
    file_name = numbered_filename(proposed, st.session_state.downloaded_filenames)
    content = format_txt(article.title, article.url, st.session_state.sections)
    st.download_button(
        label="Download .txt",
        data=content,
        file_name=file_name,
        mime="text/plain",
        key="download_btn",
        on_click=record_download,
        args=(file_name,),
    )
    if st.session_state.saved_path:
        st.success(f"Downloaded: {st.session_state.saved_path}")

# --------------------------------------------------------------------------
# Footer and debug
# --------------------------------------------------------------------------
st.caption("Content from Wikipedia, CC BY-SA 4.0.")

progress = [
    ("Search", bool(st.session_state.topic)),
    ("Select", bool(st.session_state.titles)),
    ("Extract", bool(st.session_state.sections)),
    ("Download", bool(st.session_state.downloaded_filenames)),
]
with progress_slot.container():
    for column, (label, done) in zip(st.columns(4), progress):
        column.caption(f"{'✅' if done else '⬜'} {label}")
with st.expander("Debug: session state"):
    st.write(st.session_state)
