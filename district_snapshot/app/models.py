"""Normalized event model — the single shape every source adapter must emit."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

Source = Literal["bookmyshow", "skillbox", "sortmyscene", "swiggy_scenes", "district", "thumpn", "offlyn"]


class NormalizedEvent(BaseModel):
    source: Source
    source_event_id: str          # stable ID from the source platform
    title: str
    city: str
    city_slug: Optional[str] = None       # normalized slug via app.cities
    venue: Optional[str] = None
    category: Optional[str] = None        # parties / night-life / music / ...
    start_date: Optional[date] = None
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    currency: str = "INR"
    event_url: Optional[str] = None
    flyer_url: Optional[str] = None     # the key input for vision enrichment later
    artists_raw: list[str] = Field(default_factory=list)
    extra: dict = Field(default_factory=dict)   # source-specific rich data (offers,
    #                                             showtime, ticket tiers, T&Cs, address...)
    raw_hash: str = ""                 # content hash of the raw payload (dedup)
    scraped_at: datetime = None        # set by pipeline if omitted

    def model_post_init(self, __context) -> None:
        if self.scraped_at is None:
            from datetime import datetime as dt, timezone
            self.scraped_at = dt.now(timezone.utc)
