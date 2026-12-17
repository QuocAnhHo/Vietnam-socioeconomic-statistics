"""Shared, validated archive reader for the daily and monthly NSO jobs."""
from datetime import date
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse


class ArchiveUnavailable(ValueError):
    pass


def collect_release_details(items, make_detail):
    """Only complete new releases can enter the download catalogue.

    Failed releases are not marked collected, so later monthly runs retry them.
    """
    details, failures = [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(make_detail, item): item for item in items}
        for future in as_completed(futures):
            item = futures[future]
            try:
                details.append(future.result())
            except Exception as exc:
                failures.append(f"Skipped incomplete release {item['url']}: {exc}")
    return details, failures


class ArchiveParser(HTMLParser):
    """Read release cards independently of tag order, whitespace and wrappers.

    NSO also emits invalid <p><a ...></p><section ...> markup. Remember the
    preceding official release link rather than relying on DOM ancestry.
    """
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.links = []
        self.items = []
        self.last_release = None
        self.card = None
        self.heading = False
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            link = urljoin(self.url, attrs["href"])
            self.links.append(link)
            parsed = urlparse(link)
            if (parsed.hostname in ("www.nso.gov.vn", "nso.gov.vn")
                    and parsed.path.startswith("/en/")
                    and re.search(r"/20\d{2}/\d{1,2}/[^/]+", parsed.path)):
                self.last_release = link
                if self.card:
                    self.card["url"] = link
        if self.card:
            if tag == self.card["tag"]:
                self.depth += 1
            if tag in ("h2", "h3"):
                self.heading = True
        elif "item" in attrs.get("class", "").split() or tag == "article":
            self.card = {"tag": tag, "url": self.last_release, "title": [], "text": []}
            self.depth = 1

    def handle_data(self, data):
        if self.card:
            self.card["text"].append(data)
            if self.heading:
                self.card["title"].append(data)

    def handle_endtag(self, tag):
        if self.card:
            if tag in ("h2", "h3"):
                self.heading = False
            if tag == self.card["tag"]:
                self.depth -= 1
                if self.depth == 0:
                    self.items.append(self.card)
                    self.card = None
                    self.heading = False
                    self.last_release = None


def parse_archive(raw, url, archive_slug, category):
    parser = ArchiveParser(url)
    parser.feed(raw)
    rows = []
    for card in parser.items:
        title = re.sub(r"\s+", " ", "".join(card["title"])).strip()
        body = re.sub(r"\s+", " ", " ".join(card["text"]))
        issue = re.search(r"Date\s+of\s+issue\s*:\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4})", body, re.I)
        if not title or not issue or not card["url"]:
            raise ArchiveUnavailable(f"Release card missing an official URL, title or issue date: {url}")
        day, month, year = map(int, issue.groups())
        issued = date(year, month, day).isoformat()
        rows.append({"title": title, "date": issued, "url": card["url"],
                     "category": category, "archive": archive_slug})
    if not rows:
        raise ArchiveUnavailable(f"No validated release cards (empty or unexpected NSO response): {url}")
    return list({row["url"]: row for row in rows}.values()), parser.links


def read_archive(archive_slug, start, fetch, category, max_pages=30, sleep=time.sleep):
    rows, seen = [], set()
    url = f"https://www.nso.gov.vn/en/{archive_slug}/"
    for page in range(1, max_pages + 1):
        # HTTP 200 can still contain a temporary error/empty page. Retry the
        # parsed response as well as the transport, without accepting it as data.
        for attempt in range(3):
            try:
                raw = fetch(url).decode("utf-8", errors="replace")
                batch, links = parse_archive(raw, url, archive_slug, category)
                break
            except ValueError as exc:
                if attempt == 2:
                    raise ArchiveUnavailable(f"Archive check failed after 3 attempts at {url}: {exc}") from exc
                sleep(2 * (attempt + 1))
        new = [row for row in batch if row["url"] not in seen]
        if not new:
            raise ArchiveUnavailable(f"NSO pagination repeated a page at {url}")
        seen.update(row["url"] for row in new)
        rows.extend(row for row in new if row["date"] >= start)
        if min(row["date"] for row in batch) < start:
            return rows
        next_links = []
        for link in links:
            parsed = urlparse(link)
            if parsed.hostname not in ("www.nso.gov.vn", "nso.gov.vn"):
                continue
            if parsed.path.rstrip("/") == f"/en/{archive_slug}" and parse_qs(parsed.query).get("paged") == [str(page + 1)]:
                next_links.append(link)
            elif parsed.path.rstrip("/") == f"/en/{archive_slug}/page/{page + 1}":
                next_links.append(link)
        if not next_links:
            return rows
        url = next_links[0]
    raise ArchiveUnavailable(f"NSO archive exceeded {max_pages} pages before the requested cutoff: {url}")
