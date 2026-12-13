"""Normalize song and artist metadata from different music platforms."""

import re
import unicodedata
from urllib.parse import urlsplit

_BRACKETS = {
    "(": ")",
    "[": "]",
    "{": "}",
    "<": ">",
    "【": "】",
    "《": "》",
    "「": "」",
    "『": "』",
    "〈": "〉",
    "〔": "〕",
    "〖": "〗",
    "⟨": "⟩",
    "⟪": "⟫",
    "⦅": "⦆",
    "〘": "〙",
    "〚": "〛",
    "〝": "〞",
}
_SEPARATORS = re.compile(
    r"\s*(?:[^\w\s]+|_+|\b(?:feat(?:uring)?|ft)\b\.?)\s*",
    re.I,
)


def is_known_preview_url(url):
    """QQ Music RS02 files are preview clips, not full tracks."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        return (
            host == "qqmusic.qq.com" or host.endswith(".qqmusic.qq.com")
        ) and parsed.path.rsplit("/", 1)[-1].upper().startswith("RS02")
    except (TypeError, ValueError):
        return False


def strip_song_brackets(value):
    """Remove balanced bracketed content, including nested groups anywhere."""
    value = unicodedata.normalize("NFKC", str(value or ""))
    stack = []
    spans = []
    for index, char in enumerate(value):
        if char in _BRACKETS:
            stack.append((char, index))
        elif stack and char == _BRACKETS[stack[-1][0]]:
            _, start = stack.pop()
            spans.append((start, index + 1))
    removed = set()
    for start, end in spans:
        removed.update(range(start, end))
    return re.sub(
        r"\s+", " ", "".join(c for i, c in enumerate(value) if i not in removed)
    ).strip()


def song_key(value):
    return strip_song_brackets(value).casefold()


def artist_names(value):
    value = unicodedata.normalize("NFKC", str(value or ""))
    return {
        part.strip().casefold() for part in _SEPARATORS.split(value) if part.strip()
    }


def artists_match(expected, actual, *, partial=True):
    left, right = artist_names(expected), artist_names(actual)
    if not left:
        return False
    return len(left & right) * 2 >= len(left) if partial else left == right


def voice_song_parts(keyword):
    singer, separator, title = keyword.partition("的")
    singer, title = singer.strip(), title.strip()
    if not separator or not singer or not title:
        return None
    singer = re.sub(r"(?:演唱|唱过|唱)$", "", singer).strip()
    return (singer, title) if singer else None


def voice_song_matches(keyword, songs):
    """Honor an explicit singer's song; also allow titles containing 的."""
    parts = voice_song_parts(keyword)
    if not parts:
        return songs
    singer, title = parts
    matching = [
        song
        for song in songs
        if song_key(song.get("title")) == song_key(title)
        and artists_match(singer, song.get("artist"), partial=False)
    ]
    if matching:
        return matching
    return [song for song in songs if song_key(song.get("title")) == song_key(keyword)]
