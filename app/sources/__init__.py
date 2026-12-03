"""Registry of job sources. Each entry: name -> (label, fetch function, min hours between fetches)."""
from __future__ import annotations

from functools import partial

from . import adzuna, arbeitnow, ats, himalayas, reed, remote_boards

SOURCES = {
    "arbeitnow": ("Arbeitnow", partial(arbeitnow.fetch, source="arbeitnow"), 3),
    "arbeitnow_uk": ("Arbeitnow UK", partial(arbeitnow.fetch, source="arbeitnow_uk"), 3),
    "adzuna": ("Adzuna", adzuna.fetch, 6),
    "remotive": ("Remotive", remote_boards.fetch_remotive, 6),     # asks for <= ~4 fetches/day
    "remoteok": ("Remote OK", remote_boards.fetch_remoteok, 3),
    "himalayas": ("Himalayas (India)", himalayas.fetch, 6),       # API responses are cached for an hour
    "wwr": ("We Work Remotely", remote_boards.fetch_wwr, 6),      # feed asks for <= hourly polling
    "workingnomads": ("Working Nomads", remote_boards.fetch_workingnomads, 6),
    "reed": ("Reed (UK)", reed.fetch, 6),
    "ats": ("Company boards", ats.fetch, 3),
}

# What the UI shows next to each job; also used for required attribution links.
SOURCE_LABELS = {
    "arbeitnow": "Arbeitnow", "arbeitnow_uk": "Arbeitnow UK", "adzuna": "Adzuna",
    "remotive": "Remotive", "remoteok": "Remote OK", "himalayas": "Himalayas", "wwr": "We Work Remotely",
    "workingnomads": "Working Nomads", "reed": "Reed", "greenhouse": "Greenhouse",
    "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
    "recruitee": "Recruitee", "personio": "Personio",
}
