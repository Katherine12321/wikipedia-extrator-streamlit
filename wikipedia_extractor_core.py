"""
wikipedia_extractor_core.py - logic layer for the Streamlit app (ISOM3400 Lab 12)

Refactored from wikipedia_extractor.py (the console app). This module contains
only constants, the parsing classes and pure helper functions:
  * no console input or output - the web UI (app.py) shows all messages;
  * no file writing        - format_txt() returns a string for st.download_button.

Fetching, parsing and block-extraction logic is unchanged from the console app.
"""

import re
import textwrap
import time
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Comment, Tag

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_URL = "https://en.wikipedia.org"
SEARCH_URL = f"{BASE_URL}/w/index.php"
# Wikimedia asks API/scraper users to identify themselves with a User-Agent.
HEADERS = {
    "User-Agent": "ISOM3400-WikipediaExtractor/1.0 (university course assignment; "
                  "python-requests)"
}
REQUEST_TIMEOUT = 10        # seconds
MAX_ATTEMPTS = 2            # one automatic retry for transient network problems
RETRY_DELAY = 1.5           # seconds between attempts
MAX_SEARCH_RESULTS = 5
MAX_TOPIC_LENGTH = 100
TEXT_WIDTH = 88             # wrap width of the generated .txt file
MAX_TABLE_COL_WIDTH = 40
LICENCE_NAME = "CC BY-SA 4.0"
LICENCE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"

# Boilerplate sections that are links/citations rather than readable content.
SKIP_SECTIONS = {
    "references", "notes", "footnotes", "citations", "external links",
    "further reading", "see also", "contents", "explanatory notes",
    "notes and references", "references and notes",
}
# Tags / CSS classes that never hold article prose.
SKIP_TAGS = {"style", "script", "link", "meta", "figure", "sup", "img", "noscript"}
SKIP_CLASSES = {
    "hatnote", "navbox", "navbox-styles", "thumb", "tright", "tleft", "infobox",
    "sidebar", "reflist", "refbegin", "mw-references-wrap", "metadata", "ambox",
    "toc", "shortdescription", "noprint", "mw-empty-elt", "gallery", "side-box",
    "navbar", "vertical-navbox", "rellink", "sistersitebox", "mbox-small",
}
HEADING_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6"]

CITATION_RE = re.compile(r"\[(?:\d+|[a-z]|note \d+|citation needed)\]", re.IGNORECASE)


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
class ExtractorError(Exception):
    """Base class for errors the program reports to the user and recovers from."""


class FetchError(ExtractorError):
    """Network problem or unexpected HTTP status."""


class ArticleNotFoundError(ExtractorError):
    """The topic does not correspond to a usable article."""


class ParseError(ExtractorError):
    """The page HTML did not look the way we expected."""


# --------------------------------------------------------------------------
# Networking
# --------------------------------------------------------------------------
def fetch_page(url, params=None):
    """Download a page and return (final_url, html_text).

    Transient problems (timeouts, dropped connections, HTTP 5xx) are retried
    once; everything else is converted into a FetchError / ArticleNotFoundError
    with a message suitable for showing to the user.
    """
    last_error = FetchError("Unknown network error.")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(
                url, params=params, headers=HEADERS, timeout=REQUEST_TIMEOUT
            )
        except requests.exceptions.Timeout:
            last_error = FetchError(
                "The request to Wikipedia timed out. Check your connection."
            )
        except requests.exceptions.ConnectionError:
            last_error = FetchError(
                "Could not connect to Wikipedia. Check your internet connection."
            )
        except requests.exceptions.RequestException as exc:
            raise FetchError(f"The request failed: {exc}") from exc
        else:
            status = response.status_code
            if status == 404:
                raise ArticleNotFoundError("Wikipedia has no page at that address.")
            if status == 429:
                raise FetchError(
                    "Wikipedia says we are sending too many requests (HTTP 429). "
                    "Please wait a minute and try again."
                )
            if status >= 500:
                last_error = FetchError(f"Wikipedia server error (HTTP {status}).")
            else:
                try:
                    response.raise_for_status()
                except requests.exceptions.HTTPError as exc:
                    raise FetchError(f"HTTP error {status} from Wikipedia.") from exc
                response.encoding = "utf-8"
                return response.url, response.text
        if attempt < MAX_ATTEMPTS:
            time.sleep(RETRY_DELAY)
    raise last_error


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
def clean_text(text):
    """Collapse whitespace and strip citation markers such as [1], [a], [note 2]."""
    text = text.replace("\xa0", " ")
    # Soft hyphens / zero-width characters are invisible but split words oddly.
    for invisible in ("\u00ad", "\u200b", "\u200c", "\u200d", "\ufeff"):
        text = text.replace(invisible, "")
    text = CITATION_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([,.;:!?])", r"\1", text)


def node_text(node):
    """Cleaned text of a tag or string (comments are ignored)."""
    if isinstance(node, Comment):
        return ""
    if isinstance(node, Tag):
        return clean_text(node.get_text())
    return clean_text(str(node))


def heading_info(node):
    """Return (level, title) if node is a heading (or Wikipedia's heading wrapper).

    Current Wikipedia wraps headings as <div class="mw-heading mw-heading2">
    <h2>..</h2></div>; older pages use a bare <h2>. Both are supported.
    Returns None for anything that is not a heading.
    """
    if not isinstance(node, Tag):
        return None
    if node.name in HEADING_TAGS:
        heading = node
    elif node.name == "div" and "mw-heading" in (node.get("class") or []):
        heading = node.find(HEADING_TAGS)
        if heading is None:
            return None
    else:
        return None
    return int(heading.name[1]), node_text(heading)


# --------------------------------------------------------------------------
# Block extractors: each returns plain Python data (lists / tuples / dicts)
# --------------------------------------------------------------------------
def extract_list(list_tag, depth=0):
    """Flatten a <ul>/<ol> (with nesting) into a list of (depth, marker, text)."""
    items = []
    ordered = list_tag.name == "ol"
    for number, li in enumerate(list_tag.find_all("li", recursive=False), start=1):
        # Join the raw pieces without adding spaces, so "<a>Microsoft</a>'s"
        # stays "Microsoft's"; clean_text() tidies the whitespace afterwards.
        own_parts = []
        for child in li.children:
            if isinstance(child, Tag):
                if child.name not in ("ul", "ol"):
                    own_parts.append(child.get_text())
            elif not isinstance(child, Comment):
                own_parts.append(str(child))
        text = clean_text("".join(own_parts))
        marker = f"{number}." if ordered else "•"
        if text:
            items.append((depth, marker, text))
        for nested in li.find_all(["ul", "ol"], recursive=False):
            items.extend(extract_list(nested, depth + 1))
    return items


def extract_definition_list(dl_tag):
    """<dl> terms/definitions -> list of (depth, marker, text)."""
    items = []
    for child in dl_tag.find_all(["dt", "dd"], recursive=False):
        text = node_text(child)
        if text:
            items.append((0 if child.name == "dt" else 1, "-", text))
    return items


def extract_table(table_tag):
    """Return (caption, rows, has_header) for a content table, else None.

    'wikitable' tables are always kept. Tables with no class (many data tables,
    e.g. "Largest cities") are kept only if they look like real data: at least
    three rows, at least two columns and no images. This skips image maps and
    layout tables. Infoboxes and navboxes never get here (see collect_blocks).
    """
    classes = table_tag.get("class") or []
    caption_tag = table_tag.find("caption")
    caption = node_text(caption_tag) if caption_tag else ""
    rows = []
    has_header = False
    for tr in table_tag.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        values = []
        for cell in cells:
            values.append(node_text(cell))
            try:  # keep columns aligned when a cell spans several columns
                span = int(cell.get("colspan", 1))
            except ValueError:
                span = 1
            values.extend([""] * (min(span, 20) - 1))
        values = tuple(values)
        if not any(values):
            continue
        if not rows and all(cell.name == "th" for cell in cells):
            has_header = True
        rows.append(values)
    if not rows:
        return None
    # A first row holding a single filled cell is a title, not data: use it as
    # the caption so it does not stretch the first column.
    if len(rows) > 1 and sum(1 for value in rows[0] if value) == 1:
        title = next(value for value in rows[0] if value)
        caption = caption or title
        rows = rows[1:]
        has_header = all(cell.name == "th" for cell in table_tag.find_all("tr")[1].find_all(["th", "td"])) if len(table_tag.find_all("tr")) > 1 else False
    if "wikitable" not in classes:
        looks_like_data = (
            not table_tag.find("img")
            and len(rows) >= 3
            and max(len(row) for row in rows) >= 2
        )
        if not looks_like_data:
            return None
    return caption, rows, has_header


def collect_blocks(node, blocks):
    """Recursively turn one page element into zero or more content blocks.

    A block is a tuple (kind, payload):
        ("subheading", (level, title))
        ("paragraph",  text)
        ("list",       [(depth, marker, text), ...])
        ("table",      (caption, rows, has_header))
    """
    if not isinstance(node, Tag):
        return
    if node.name in SKIP_TAGS or set(node.get("class") or []) & SKIP_CLASSES:
        return

    info = heading_info(node)
    if info:
        level, title = info
        if level >= 3 and title:
            blocks.append(("subheading", (level, title)))
        return

    if node.name == "blockquote":
        text = node_text(node)
        if text:
            blocks.append(("quote", text))
    elif node.name == "p":
        text = node_text(node)
        if text:
            blocks.append(("paragraph", text))
    elif node.name in ("ul", "ol"):
        items = extract_list(node)
        if items:
            blocks.append(("list", items))
    elif node.name == "dl":
        items = extract_definition_list(node)
        if items:
            blocks.append(("list", items))
    elif node.name == "table":
        table = extract_table(node)
        if table:
            blocks.append(("table", table))
    elif node.name in ("div", "section", "center"):
        for child in node.children:
            collect_blocks(child, blocks)


# --------------------------------------------------------------------------
# The article class
# --------------------------------------------------------------------------
class WikipediaArticle:
    """A parsed Wikipedia article.

    Responsibilities (and nothing else): know the article's title/URL, find its
    top-level sections, and extract the content of a section as plain data.
    Fetching and searching live outside the class, and so does turning the
    extracted data into text, so the class can be tested with a saved HTML page.
    """

    def __init__(self, url, soup):
        self.url = url
        self.soup = soup
        self.title = self._find_title()
        self.content = self._find_content()
        self._clean_content()
        self.sections = self._find_sections()

    # -- construction helpers ------------------------------------------------
    def _find_title(self):
        heading = self.soup.find("h1", id="firstHeading")
        if heading is not None and node_text(heading):
            return node_text(heading)
        if self.soup.title and self.soup.title.string:
            return self.soup.title.string.replace(" - Wikipedia", "").strip()
        raise ParseError("Could not find the article title in the page.")

    def _find_content(self):
        wrapper = self.soup.find("div", id="mw-content-text") or self.soup
        # A page can contain several 'mw-parser-output' boxes (some are empty
        # placeholders), so choose the one that actually holds the article text.
        candidates = wrapper.find_all("div", class_="mw-parser-output")
        if not candidates:
            raise ParseError(
                "Could not find the article body (Wikipedia's page layout may "
                "have changed)."
            )
        return max(candidates, key=lambda box: len(box.get_text()))

    def _clean_content(self):
        """Remove citation markers, edit links and other noise in one pass."""
        selector = "sup.reference, sup.noprint, span.mw-editsection, .navbar, style, script"
        for tag in self.content.select(selector):
            if not tag.decomposed:
                tag.decompose()
        for line_break in self.content.find_all("br"):
            line_break.replace_with(" ")

    def is_disambiguation(self):
        """True for 'X may refer to...' pages, which have no real content.

        Only markers that belong to the page itself are used: the disambiguation
        message box, or a 'disambiguation' category in the page footer. (A class
        like 'mw-disambig' also appears on ordinary links in hatnotes such as
        "For other uses, see Japan (disambiguation)", so it must not be used.)
        """
        if self.soup.select_one("#disambigbox, .dmbox-disambig"):
            return True
        for link in self.soup.select("#catlinks a"):
            if "disambiguation" in link.get_text().lower():
                return True
        return False

    def _find_sections(self):
        """Split the article body into top-level sections.

        Two page layouts are supported:
          * current Wikipedia: each top-level section is a <section> element
            holding its h2 heading plus the content (sub-sections are nested
            <section>s); the lead <section> has no heading;
          * older layout: a flat run of elements separated by <h2> headings.

        Each section is a dict {"title": str, "nodes": [Tag, ...]}. The lead
        paragraphs before the first heading become "Introduction".
        """
        intro = {"title": "Introduction", "nodes": []}
        sections = [intro]
        current = intro
        for child in self.content.children:
            if not isinstance(child, Tag):
                continue
            if child.name == "section":
                parts = [part for part in child.children if isinstance(part, Tag)]
                heading_at = None
                for position, part in enumerate(parts):
                    info = heading_info(part)
                    if info and info[0] <= 2:
                        heading_at = position
                        break
                if heading_at is None:  # headingless (lead) section
                    current["nodes"].extend(parts)
                else:
                    title = heading_info(parts[heading_at])[1]
                    current = {"title": title, "nodes": parts[:heading_at] + parts[heading_at + 1:]}
                    sections.append(current)
            else:
                info = heading_info(child)
                if info and info[0] <= 2:  # flat layout: heading starts a section
                    current = {"title": info[1], "nodes": []}
                    sections.append(current)
                else:
                    current["nodes"].append(child)

        kept = [
            section for section in sections
            if section["title"].lower() not in SKIP_SECTIONS
            and (section is not intro or section["nodes"])
        ]
        if not kept or not any(section["nodes"] for section in kept):
            raise ParseError("No readable sections were found on this page.")
        return kept

    # -- public API -----------------------------------------------------------
    def section_titles(self):
        """Titles in display order (index 0 is section number 1)."""
        return [section["title"] for section in self.sections]

    def extract_section(self, section):
        """Extract one section as {"title": str, "blocks": [...]}."""
        blocks = []
        try:
            for node in section["nodes"]:
                collect_blocks(node, blocks)
        except (AttributeError, TypeError, IndexError, KeyError, ValueError) as exc:
            raise ParseError(
                f"Could not parse the section '{section['title']}': {exc}"
            ) from exc
        return {"title": section["title"], "blocks": blocks}


# --------------------------------------------------------------------------
# Searching
# --------------------------------------------------------------------------
def validate_topic(topic):
    """Raise ValueError with a friendly message if the topic is unusable."""
    if not topic:
        raise ValueError("Please type a topic (for example: Ada Lovelace).")
    if len(topic) > MAX_TOPIC_LENGTH:
        raise ValueError(f"That topic is too long (max {MAX_TOPIC_LENGTH} characters).")
    if not any(ch.isalnum() for ch in topic):
        raise ValueError("The topic must contain at least one letter or number.")


def parse_search_results(soup):
    """Return up to MAX_SEARCH_RESULTS (title, url) tuples from a results page."""
    results = []
    for item in soup.select("li.mw-search-result"):
        link = item.find("a")
        if link is None or not link.get("href"):
            continue
        title = link.get("title") or node_text(link)
        results.append((title, urljoin(BASE_URL, link["href"])))
        if len(results) == MAX_SEARCH_RESULTS:
            break
    return results


def search_topic(topic):
    """Look a topic up on Wikipedia (one request).

    Returns either a WikipediaArticle (exact/redirect match) or a list of
    (title, url) candidates when Wikipedia shows a results page instead.
    """
    params = {"search": topic, "title": "Special:Search", "go": "Go", "ns0": 1}
    final_url, html = fetch_page(SEARCH_URL, params)
    soup = BeautifulSoup(html, "html.parser")

    on_search_page = "search=" in urlparse(final_url).query
    candidates = parse_search_results(soup)
    if candidates:
        return candidates
    if on_search_page or soup.select_one(".mw-search-nonefound"):
        raise ArticleNotFoundError(f"No Wikipedia article was found for '{topic}'.")
    return build_article(final_url, soup, topic)


def build_article(url, soup, topic=""):
    """Create a WikipediaArticle and reject pages that are not real articles."""
    article = WikipediaArticle(url, soup)
    if article.is_disambiguation():
        raise ArticleNotFoundError(
            f"'{topic or article.title}' is a disambiguation page (it lists several "
            "possible meanings). Please try a more specific topic."
        )
    return article


def load_article(url):
    """Fetch a specific article URL (used after picking from search results)."""
    final_url, html = fetch_page(url)
    return build_article(final_url, BeautifulSoup(html, "html.parser"))



# --------------------------------------------------------------------------
# Rendering extracted data as plain text (pure functions)
# --------------------------------------------------------------------------
def render_table(caption, rows, has_header):
    """Rows of cells -> aligned text lines separated by ' | '."""
    column_count = max(len(row) for row in rows)
    padded = [row + ("",) * (column_count - len(row)) for row in rows]
    widths = [
        min(max(len(row[col]) for row in padded), MAX_TABLE_COL_WIDTH)
        for col in range(column_count)
    ]
    lines = [f"Table: {caption}"] if caption else ["Table:"]
    for number, row in enumerate(padded):
        lines.append(" | ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
        if number == 0 and has_header and len(padded) > 1:
            lines.append("-+-".join("-" * w for w in widths))
    return "\n".join(lines)


def render_list(items):
    """List items -> wrapped, indented lines preserving bullets / numbering."""
    lines = []
    for depth, marker, text in items:
        prefix = f"{'    ' * depth}{marker} "
        lines.append(
            textwrap.fill(
                text, TEXT_WIDTH, break_on_hyphens=False,
                initial_indent=prefix, subsequent_indent=" " * len(prefix),
            )
        )
    return "\n".join(lines)


def render_section(section):
    """Render one extracted section as a block of readable plain text."""
    bar = "=" * TEXT_WIDTH
    parts = [f"{bar}\n{section['title']}\n{bar}"]
    if not section["blocks"]:
        parts.append("(No extractable text in this section.)")
    for kind, payload in section["blocks"]:
        if kind == "subheading":
            level, title = payload
            if level == 3:
                parts.append(f"{title}\n{'-' * len(title)}")
            else:
                parts.append(f"  >> {title}")
        elif kind == "paragraph":
            parts.append(textwrap.fill(payload, TEXT_WIDTH, break_on_hyphens=False))
        elif kind == "quote":  # indented so quotations stand out
            parts.append(textwrap.fill(
                payload, TEXT_WIDTH, break_on_hyphens=False,
                initial_indent="    ", subsequent_indent="    ",
            ))
        elif kind == "list":
            parts.append(render_list(payload))
        elif kind == "table":
            parts.append(render_table(*payload))
    return "\n\n".join(parts)


def summarise(section):
    """One-line description of what was extracted from a section."""
    counts = {"paragraph": 0, "quote": 0, "list": 0, "table": 0, "subheading": 0}
    items = 0
    for kind, payload in section["blocks"]:
        counts[kind] += 1
        if kind == "list":
            items += len(payload)
    return (
        f"{section['title']}: {counts['paragraph'] + counts['quote']} paragraph(s), {items} list item(s), "
        f"{counts['table']} table(s), {counts['subheading']} subheading(s)"
    )



# --------------------------------------------------------------------------
# Filenames and file content (no disk access)
# --------------------------------------------------------------------------
def sanitise_filename(name):
    """Make a safe filename stem: keep letters/digits/_/-, turn the rest into '_'."""
    stem = re.sub(r"[^\w\-]+", "_", name, flags=re.UNICODE).strip("_")
    return stem[:80] or "wikipedia_article"


def build_filename(title):
    """'Ada Lovelace' -> 'Ada_Lovelace.txt'."""
    return f"{sanitise_filename(title)}.txt"



def build_header(article_title, article_url, titles):
    """File header: source, timestamp, licence, and the sections included."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    return "\n".join([
        f"Article:    {article_title}",
        f"Source:     {article_url}",
        f"Extracted:  {stamp}",
        f"Licence:    Wikipedia text is available under {LICENCE_NAME} ({LICENCE_URL})",
        f"Sections:   {', '.join(titles)}",
        "",
    ])


def format_txt(article_title, article_url, sections):
    """Return the complete .txt file content as ONE string (no file is written).

    Same header and section layout as the console version, but nothing is
    written to disk: the web app passes this string to st.download_button.
    """
    header = build_header(article_title, article_url, [s["title"] for s in sections])
    body = "\n\n\n".join(render_section(section) for section in sections)
    return header + "\n" + body + "\n"


def numbered_filename(filename, taken):
    """Return filename, or 'name (2).txt', 'name (3).txt' ... if it is in `taken`.

    `taken` is a list of names already used (in the web app: the files
    downloaded in this session). The filesystem is never checked.
    """
    if filename not in taken:
        return filename
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){'.' + ext if ext else ''}"
        if candidate not in taken:
            return candidate
        counter += 1


# --------------------------------------------------------------------------
# Web-friendly wrapper: errors are stored on the instance, never raised/printed
# --------------------------------------------------------------------------
class WikipediaExtractor:
    """Search a topic (or open a URL) and expose the result for the web UI.

    After construction exactly one of these is true:
      * success:     .title / .url are set, .error is None
      * no match:    .title is None, .error is a message and .candidates holds
                     (title, url) suggestions from Wikipedia's search page
      * failure:     .title is None and .error is a non-empty message
    """

    def __init__(self, topic=None, url=None):
        self.error = None            # set first, so the UI can always read it
        self.title = None
        self.url = None
        self.candidates = []         # list of (title, url) tuples
        self._article = None         # the parsed WikipediaArticle
        try:
            if url:
                self._article = load_article(url)
            else:
                topic = (topic or "").strip()
                validate_topic(topic)
                outcome = search_topic(topic)
                if isinstance(outcome, list):
                    self.candidates = outcome
                    self.error = (f"No exact match for '{topic}'. "
                                  "Did you mean one of these?")
                    return
                self._article = outcome
            self.title = self._article.title
            self.url = self._article.url
        except ValueError as exc:            # invalid topic text
            self.error = str(exc)
        except ExtractorError as exc:        # network, not found, disambiguation, parsing
            self.error = str(exc)

    def __repr__(self):
        return f"WikipediaExtractor(title={self.title!r}, error={self.error!r})"

    def section_titles(self):
        """Top-level section titles, in page order ([] if nothing was loaded)."""
        return self._article.section_titles() if self._article else []

    def extract(self, section_title):
        """Extract one section by title -> {"title": str, "blocks": [...]}.

        Raises ParseError if the section is unknown or cannot be parsed.
        """
        if self._article is None:
            raise ParseError("No article is loaded.")
        for section in self._article.sections:
            if section["title"] == section_title:
                return self._article.extract_section(section)
        raise ParseError(f"Section '{section_title}' was not found.")
