"""Match rows of a platform export to the videos this pipeline generated.

Exports carry the title as published, not our video ID, and people often tweak the title
or append hashtags when posting. Matching, in order:

1. the row has our video ID (a "视频编号" column the user added) -> that video;
2. the same platform title was matched before -> the same video again;
3. fuzzy title match against our title and theme, only among videos created before the
   post was published. A weak or tied best match is reported, never guessed.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher

MATCH_THRESHOLD = 0.72
TIE_MARGIN = 0.08
CONTAIN_MIN_LEN = 6
# A video is posted after it is generated; allow clock skew, and ignore videos made long before.
PUBLISH_AFTER_SLACK = timedelta(days=1)
PUBLISH_WINDOW = timedelta(days=90)

_HASHTAG = re.compile(r"#[^#\s]+#?")
_MENTION = re.compile(r"@\S+")


@dataclass(frozen=True)
class Candidate:
    video_id: str
    title: str
    theme: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class MatchResult:
    video_id: str | None
    how: str  # id | known | title | unknown_id | ambiguous | unmatched
    score: float = 0.0
    alternatives: tuple[str, ...] = ()


def normalize_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = _HASHTAG.sub(" ", text)
    text = _MENTION.sub(" ", text)
    # keep letters, digits and CJK; drop punctuation, emoji and spaces
    text = "".join(ch for ch in text if ch.isalnum())
    return text.lower()


def title_score(a: str, b: str) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    short, long_ = sorted((na, nb), key=len)
    if len(short) >= CONTAIN_MIN_LEN and short in long_:
        ratio = max(ratio, 0.9)
    return round(ratio, 4)


def _naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _in_window(candidate: Candidate, published_at: datetime | None) -> bool:
    pub, made = _naive(published_at), _naive(candidate.created_at)
    if pub is None or made is None:
        return True
    return pub - PUBLISH_WINDOW <= made <= pub + PUBLISH_AFTER_SLACK


def match_row(
    *,
    title: str,
    our_video_id: str = "",
    published_at: datetime | None = None,
    candidates: list[Candidate],
    known_links: dict[str, str] | None = None,
) -> MatchResult:
    by_id = {c.video_id: c for c in candidates}
    if our_video_id:
        if our_video_id in by_id:
            return MatchResult(our_video_id, "id", 1.0)
        return MatchResult(None, "unknown_id")

    known = (known_links or {}).get(normalize_title(title))
    if known and known in by_id:
        return MatchResult(known, "known", 1.0)

    scored: list[tuple[float, str]] = []
    for c in candidates:
        if not _in_window(c, published_at):
            continue
        score = max(title_score(title, c.title), title_score(title, c.theme) - 0.05)
        if score > 0:
            scored.append((score, c.video_id))
    if not scored:
        return MatchResult(None, "unmatched")
    scored.sort(reverse=True)
    best_score, best_id = scored[0]
    if best_score < MATCH_THRESHOLD:
        return MatchResult(None, "unmatched", best_score)
    rivals = tuple(vid for s, vid in scored[1:] if best_score - s < TIE_MARGIN)
    if rivals:
        return MatchResult(None, "ambiguous", best_score, (best_id, *rivals))
    return MatchResult(best_id, "title", best_score)
