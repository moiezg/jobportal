"""UK Home Office Register of Licensed Sponsors (Worker and Temporary Worker).

The CSV link on gov.uk changes with each publication, so we read it off the publication
page. We keep only organisations licensed on the Skilled Worker route.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3

import httpx

PUBLICATION_PAGE = "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"
_CSV_LINK = re.compile(r"""https://assets\.publishing\.service\.gov\.uk/[^"'\s<>]+?\.csv""", re.I)
_SUFFIXES = {
    "ltd", "limited", "plc", "llp", "llc", "inc", "incorporated", "corp", "corporation",
    "co", "company", "uk", "u", "k", "group", "holdings", "holding", "the", "services",
    "international", "europe", "emea", "gb", "and",
}


def normalize_name(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    tokens = [t for t in s.split() if t not in _SUFFIXES]
    return " ".join(tokens)


def find_csv_url(page_html: str) -> str | None:
    """Pick the Worker/Temporary Worker CSV (not a different register) from the page."""
    links = _CSV_LINK.findall(page_html or "")
    for link in links:
        if "worker" in link.lower():
            return link
    return links[0] if links else None


def parse_register(csv_text: str) -> list[tuple[str, str, str, str]]:
    """Return (norm_name, name, town, rating) for Skilled Worker licences."""
    reader = csv.DictReader(io.StringIO(csv_text))
    seen: dict[str, tuple[str, str, str, str]] = {}
    for row in reader:
        route = (row.get("Route") or "").strip()
        if "skilled worker" not in route.lower():
            continue
        name = (row.get("Organisation Name") or "").strip()
        if not name:
            continue
        norm = normalize_name(name)
        if not norm:
            continue
        rating = (row.get("Type & Rating") or "").strip()
        town = (row.get("Town/City") or "").strip()
        key = f"{norm}|{town.lower()}"
        seen[key] = (norm, name, town, rating)
    return list(seen.values())


def download_register(client: httpx.Client) -> str:
    page = client.get(PUBLICATION_PAGE)
    page.raise_for_status()
    url = find_csv_url(page.text)
    if not url:
        raise RuntimeError("Could not find the register CSV link on the gov.uk page")
    resp = client.get(url, timeout=120)
    resp.raise_for_status()
    return resp.content.decode("utf-8-sig", errors="replace")


def replace_register(conn: sqlite3.Connection, rows: list[tuple[str, str, str, str]]) -> int:
    conn.execute("DELETE FROM uk_sponsors")
    conn.executemany("INSERT INTO uk_sponsors(norm_name, name, town, rating) VALUES(?,?,?,?)", rows)
    return len(rows)


class UKRegister:
    """Lookup helper bound to a connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        row = conn.execute("SELECT COUNT(*) AS n FROM uk_sponsors").fetchone()
        self.loaded = bool(row and row["n"])

    def find(self, company: str) -> tuple[str, str]:
        """Return (status, note). status: licensed | possible | not_found | '' (no register)."""
        if not self.loaded:
            return "", ""
        norm = normalize_name(company)
        if not norm:
            return "not_found", ""
        row = self.conn.execute(
            "SELECT name, town, rating FROM uk_sponsors WHERE norm_name=? LIMIT 1", (norm,)
        ).fetchone()
        if row:
            return "licensed", f"{row['name']} ({row['town'] or 'UK'}) - {row['rating'] or 'rating n/a'}"
        if len(norm) >= 5:
            like = norm.replace("%", "").replace("_", "") + " %"
            row = self.conn.execute(
                "SELECT name, town, rating FROM uk_sponsors WHERE norm_name LIKE ? LIMIT 1", (like,)
            ).fetchone()
            if row:
                return "possible", f"Possible match: {row['name']} ({row['town'] or 'UK'}) - {row['rating'] or 'rating n/a'}"
        return "not_found", ""
