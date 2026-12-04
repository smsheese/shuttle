#!/usr/bin/env python3
"""Instagram DM connector via instagrapi (isolated sidecar)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from shuttle_ipc import (
    account_dir,
    account_media_dir,
    creds,
    emit_auth,
    emit_error,
    emit_event,
    emit_status,
    log,
    now_iso,
    read_line,
    req_account_id,
    send,
    to_rfc3339,
)

CONNECTOR_ID = "instagram"
VERSION = "1.1.0"
CAPABILITIES = ["text", "media"]

# Media is only ever fetched from Instagram's own CDNs.
MEDIA_HOSTS = ("cdninstagram.com", "fbcdn.net", "fbsbx.com", "instagram.com")
MAX_MEDIA_BYTES = 200 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_REFS = 6000
MAX_PENDING_THUMBS = 1500
STORY_REFRESH_SECS = 15 * 60
MAX_STORY_AUTHORS = 40
STORY_FILE_TTL_SECS = 48 * 3600

MAX_COMMENT_CHARS = 2200
MAX_SHARE_TARGETS = 10
MAX_COLLECTION_PAGES = 5
SESSION_CHECK_SECS = 5 * 60
REFUSED_WAIT_SECS = 5 * 60
MAX_REFUSED_WAIT_SECS = 60 * 60

CONFIRM_LOGIN_TEXT = (
    "Instagram wants you to confirm your login. Approve it in the Instagram app or on "
    "instagram.com, then try again or log in again."
)
SIGNED_OUT_TEXT = "Instagram signed this account out. Approve any prompt in the app, then log in again."

DISAPPEARING_TEXT = "Disappearing photo or video. Open it on Instagram."


def _post_url(media: Any) -> str | None:
    """Permalink of a shared post, reel or IGTV video (the app turns the URL into a link card)."""
    code = getattr(media, "code", None)
    if not code:
        return None
    kind = "reel" if str(getattr(media, "product_type", "") or "") == "clips" else "p"
    return f"https://www.instagram.com/{kind}/{code}/"


def _first_url(value: Any) -> str | None:
    s = str(value or "")
    if not s.startswith("http"):
        return None
    # Drop tracking parameters (?id=…&is_sponsored=…) from post and reel permalinks.
    if "instagram.com/" in s:
        s = s.split("?", 1)[0]
    return s


def shared_text(item: Any) -> str:
    """The message text, plus the link of whatever was shared (reel, post, story, link).

    Instagram carries shares in separate fields with an empty `text`, so without this a shared
    reel shows as an empty message.
    """
    text = (getattr(item, "text", None) or "").strip()
    link = getattr(item, "link", None)
    if not text and link is not None:
        text = (getattr(link, "text", None) or "").strip()
    url = None
    caption = ""
    for field in ("clip", "media_share"):
        media = getattr(item, field, None)
        if media is not None:
            url = _post_url(media)
            caption = (getattr(media, "caption_text", None) or "").strip()
            if url:
                break
    if not url:
        for xma in [getattr(item, "xma_share", None), *(getattr(item, "generic_xma", None) or [])]:
            if xma is None:
                continue
            url = _first_url(getattr(xma, "video_url", None))
            caption = (getattr(xma, "title", None) or getattr(xma, "header_title_text", None) or "").strip()
            if url:
                break
    if not url:
        for field in ("story_share", "reel_share", "felix_share"):
            data = getattr(item, field, None)
            if isinstance(data, dict):
                media = data.get("media") or {}
                code = media.get("code") if isinstance(media, dict) else None
                if code:
                    url = f"https://www.instagram.com/p/{code}/"
                    break
                if not text:
                    text = (data.get("text") or data.get("message") or "").strip()
    if url and url not in text:
        text = f"{text}\n{url}".strip()
    if not text and caption:
        text = caption
    if not text:
        kind = str(getattr(item, "item_type", "") or "")
        if kind and kind != "text":
            text = f"[{kind.replace('_', ' ')}]"
    return text


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _str(value: Any) -> str:
    return str(value).strip() if value else ""


def _pick(candidates: Any, limit: int) -> str:
    """The largest rendition no wider than `limit`, else the smallest one."""
    rows = [c for c in (candidates or []) if isinstance(c, dict) and c.get("url")]
    if not rows:
        return ""

    def width(row: dict[str, Any]) -> int:
        return int(row.get("width") or 0)

    fits = [c for c in rows if width(c) <= limit]
    return str((max(fits, key=width) if fits else min(rows, key=width))["url"])


def raw_preview_url(raw: dict[str, Any], limit: int = 640) -> str:
    """Still picture of a raw private-API media object (the first slide of a carousel)."""
    slides = raw.get("carousel_media") or []
    if slides:
        raw = _dict(slides[0])
    return _pick(_dict(raw.get("image_versions2")).get("candidates"), limit)


def raw_media(raw: dict[str, Any]) -> tuple[str, str]:
    """`(media_type, url)` of the file in a raw private-API media object."""
    slides = raw.get("carousel_media") or []
    if slides:
        raw = _dict(slides[0])
    video = _pick(raw.get("video_versions"), 720)
    if video:
        return "video", video
    return "image", raw_preview_url(raw, 1080)


def permalink_ref(url: str) -> Optional[dict[str, str]]:
    """What an instagram.com permalink points at, as needed to fetch its file later."""
    parsed = urlparse(url)
    if not (parsed.hostname or "").endswith("instagram.com"):
        return None
    story = re.match(r"^/stories/([\w.]+)/(\d+)", parsed.path)
    if story:
        return {"src": "pk", "pk": story.group(2), "kind": "story", "author": story.group(1)}
    media = re.match(r"^/(?:[\w.]+/)?(reels?|p|tv)/([\w-]{5,40})", parsed.path)
    if media:
        kind = "post" if media.group(1) == "p" else "reel"
        return {"src": "code", "code": media.group(2), "kind": kind}
    return None


def _share_from_media(media: Any) -> Optional[dict[str, Any]]:
    """Facts about a post or reel that instagrapi parsed into a `Media` object."""
    url = _post_url(media)
    if not url:
        return None
    number = getattr(media, "media_type", None)
    resources = list(getattr(media, "resources", None) or [])
    thumb = getattr(media, "thumbnail_url", None)
    if not thumb and resources:
        thumb = getattr(resources[0], "thumbnail_url", None)
    if number == 8:
        kind = "carousel"
    elif "/reel/" in url:
        kind = "reel"
    else:
        kind = "video" if number == 2 else "post"
    first = getattr(resources[0], "media_type", None) if resources else number
    return {
        "url": url,
        "kind": kind,
        "media_type": "video" if first == 2 else "image",
        "author": _str(getattr(getattr(media, "user", None), "username", None)),
        "caption": _str(getattr(media, "caption_text", None)),
        "slides": len(resources),
        "thumb_url": _str(thumb),
        "ref": {"src": "code", "code": str(media.code)},
    }


def _share_from_raw(media: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Facts about a shared story (or felix video), which arrives as an unparsed dict."""
    pk = _str(media.get("pk") or media.get("id")).split("_")[0]
    if not pk.isdigit():
        return None
    media_type, url = raw_media(media)
    if not url:
        return None  # expired or withheld: nothing to show
    author = _str(_dict(media.get("user")).get("username"))
    code = _str(media.get("code"))
    if author:
        link = f"https://www.instagram.com/stories/{author}/{pk}/"
    else:
        link = f"https://www.instagram.com/p/{code}/" if code else ""
    return {
        "url": link,
        "kind": "story",
        "media_type": media_type,
        "author": author,
        "caption": "",
        "slides": 0,
        "thumb_url": raw_preview_url(media),
        "ref": {"src": "pk", "pk": pk},
    }


def share_facts(item: Any) -> Optional[dict[str, Any]]:
    """The photo, video or voice message carried, sent directly or shared from Instagram."""
    for field in ("clip", "media_share"):
        media = getattr(item, field, None)
        if media is not None:
            found = _share_from_media(media)
            if found:
                return found
    for xma in [getattr(item, "xma_share", None), *(getattr(item, "generic_xma", None) or [])]:
        if xma is None:
            continue
        url = _first_url(getattr(xma, "video_url", None))
        ref = permalink_ref(url) if url else None
        if not ref:
            continue
        kind = ref.pop("kind")
        author = ref.pop("author", "") or _str(getattr(xma, "header_title_text", None))
        return {
            "url": url,
            "kind": kind,
            # A /p/ link does not say whether it is a photo; the download reports the real type.
            "media_type": "video" if kind == "reel" else "image",
            "author": author,
            "caption": _str(getattr(xma, "title", None)),
            "slides": 0,
            "thumb_url": _str(getattr(xma, "preview_url", None)),
            "ref": ref,
        }
    for field in ("story_share", "reel_share", "felix_share"):
        data = _dict(getattr(item, field, None))
        found = _share_from_raw(_dict(data.get("media") or data.get("video")))
        if found:
            return found
    media = getattr(item, "media", None)
    if media is None:
        return None
    video = _str(getattr(media, "video_url", None))
    audio = _str(getattr(media, "audio_url", None))
    picture = _str(getattr(media, "thumbnail_url", None))
    url = audio or video or picture
    if not url:
        return None
    media_type = "audio" if audio else "video" if video else "image"
    return {
        "url": "",
        "kind": "",
        "media_type": media_type,
        "author": "",
        "caption": "",
        "slides": 0,
        "thumb_url": "" if audio else picture,
        "ref": {"src": "url", "url": url, "type": media_type},
    }


def message_fields(item: Any) -> tuple[str, Optional[dict[str, Any]]]:
    """Body text of a message and the media it carries."""
    if str(getattr(item, "item_type", "") or "") == "raven_media":
        return DISAPPEARING_TEXT, None
    share = share_facts(item)
    if share is None:
        return shared_text(item), None
    text = _str(getattr(item, "text", None))
    if not text:
        text = _str(_dict(getattr(item, "reel_share", None)).get("text"))
    if share["url"] and share["url"] not in text:
        text = f"{text}\n{share['url']}".strip()
    return text, share


def _count(raw: dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def social_facts(raw: dict[str, Any], now: float) -> dict[str, Any]:
    """Counts and words of a post or reel, as Instagram returned them to this account.

    A number Instagram did not send is left out, never reported as zero.
    """
    user = _dict(raw.get("user"))
    counts = {
        "views": _count(raw, "play_count", "ig_play_count", "view_count"),
        "likes": _count(raw, "like_count"),
        "comments": _count(raw, "comment_count"),
        "reposts": _count(raw, "media_repost_count", "repost_count"),
        "shares": _count(raw, "reshare_count", "share_count"),
        "saves": _count(raw, "save_count", "saved_count"),
    }
    if not _count(raw, "play_count", "ig_play_count") and counts["views"] == 0:
        counts["views"] = None  # photos report a view count of zero
    facts: dict[str, Any] = {k: v for k, v in counts.items() if v is not None}
    facts.update(
        {
            "media_id": _str(raw.get("id") or raw.get("pk")),
            "liked": bool(raw.get("has_liked")),
            "saved": bool(raw.get("has_viewer_saved")),
            # The author turned public counts off; what Instagram still sends may be rough.
            "counts_hidden": bool(raw.get("like_and_view_counts_disabled")),
            "collections": [str(c) for c in raw.get("saved_collection_ids") or []],
            "title": _str(raw.get("title"))[:300],
            "description": _str(_dict(raw.get("caption")).get("text"))[:MAX_COMMENT_CHARS],
            "author_name": _str(user.get("full_name")),
            "fetched_at": to_rfc3339(now),
        }
    )
    taken = raw.get("taken_at")
    if isinstance(taken, (int, float)):
        facts["posted_at"] = to_rfc3339(taken)
    return facts


def comment_row(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    raw = _dict(raw)
    text = _str(raw.get("text"))
    if not text:
        return None
    created = raw.get("created_at_utc") or raw.get("created_at")
    return {
        "id": _str(raw.get("pk")),
        "author": _str(_dict(raw.get("user")).get("username")),
        "text": text,
        "at": to_rfc3339(created) if created else None,
        "likes": _count(raw, "comment_like_count") or 0,
        "replies": _count(raw, "child_comment_count") or 0,
    }


def comment_rows(rows: Any) -> list[dict[str, Any]]:
    return [row for row in (comment_row(r) for r in rows or []) if row]


def comment_page(result: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """A page of top-level comments and the cursor of the next one ("" at the end)."""
    cursor = ""
    if result.get("next_max_id") and result.get("has_more_comments"):
        cursor = f"max_id:{result['next_max_id']}"
    elif result.get("next_min_id") and result.get("has_more_headload_comments"):
        cursor = f"min_id:{result['next_min_id']}"
    return comment_rows(result.get("comments")), cursor


def reply_page(result: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """A page of the replies under one comment, oldest first, and the next cursor."""
    cursor = ""
    if result.get("has_more_head_child_comments") and result.get("next_min_child_cursor"):
        cursor = f"min_id:{result['next_min_child_cursor']}"
    elif result.get("has_more_tail_child_comments") and result.get("next_max_child_cursor"):
        cursor = f"max_id:{result['next_max_child_cursor']}"
    return comment_rows(result.get("child_comments")), cursor


def cursor_params(cursor: str) -> dict[str, str]:
    key, _, value = cursor.partition(":")
    return {key: value} if key in {"min_id", "max_id"} and value else {}


def _comment_id(value: Any) -> str:
    text = str(value or "")
    if not text.isdigit():
        raise ValueError("That comment cannot be answered.")
    return text


def is_login_error(error: Exception) -> bool:
    name = type(error).__name__
    return any(word in name for word in ("Challenge", "LoginRequired", "Checkpoint"))


def refusal_detail(error: Exception) -> str:
    """Instagram's own reason for refusing a request, for the log."""
    parts = [type(error).__name__]
    for name in ("message", "error_title", "logout_reason"):
        value = getattr(error, name, None)
        if value not in (None, ""):
            parts.append(f"{name}={str(value)[:120]}")
    return " ".join(parts)


def refused_wait(times: int) -> int:
    """How long to leave Instagram alone after it asked for a login `times` in a row."""
    return min(REFUSED_WAIT_SECS * 2 ** max(0, min(times, 10) - 1), MAX_REFUSED_WAIT_SECS)


def social_error(error: Exception) -> str:
    """A reason the person can act on, without echoing Instagram's raw response."""
    if isinstance(error, ValueError):
        return str(error)
    name = type(error).__name__
    if any(word in name for word in ("Feedback", "Throttled", "RateLimit", "PleaseWait")):
        return "Instagram is limiting this action. Wait a while before trying again."
    if is_login_error(error):
        return CONFIRM_LOGIN_TEXT
    if "NotFound" in name:
        return "This post is no longer available."
    return "Instagram did not accept the request."


def story_entry(reel: dict[str, Any], me: str, now: float) -> Optional[dict[str, Any]]:
    """One author's live stories, oldest first, from a raw reel."""
    user = _dict(reel.get("user"))
    pk = _str(user.get("pk") or user.get("pk_id"))
    if not pk.isdigit():
        return None
    posts = []
    for raw in reel.get("items") or []:
        raw = _dict(raw)
        story_pk = _str(raw.get("pk")).split("_")[0]
        taken = raw.get("taken_at")
        if not story_pk.isdigit() or not isinstance(taken, (int, float)):
            continue
        expires = raw.get("expiring_at")
        if isinstance(expires, (int, float)) and expires <= now:
            continue
        media_type, url = raw_media(raw)
        if not url:
            continue
        posts.append(
            {
                "taken": taken,
                "id": story_pk,
                "media_type": media_type,
                "url": url,
                "thumb_url": raw_preview_url(raw, 480),
                "text": _str(_dict(raw.get("caption")).get("text"))[:500],
            }
        )
    if not posts:
        return None
    posts.sort(key=lambda p: p["taken"])
    return {
        "sender_id": pk,
        "sender_name": _str(user.get("full_name")) or _str(user.get("username")) or pk,
        "avatar_url": _str(user.get("profile_pic_url")),
        "from_me": pk == me,
        "posts": posts,
    }


def _allowed_media_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        host == h or host.endswith("." + h) for h in MEDIA_HOSTS
    )


def fetch_file(url: str, folder: Path, stem: str, media_type: str, limit: int) -> Path:
    """Stream one CDN file into the cache; a partial download never takes the final name."""
    import requests

    if not _allowed_media_url(url):
        raise ValueError("media is not hosted by Instagram")
    with requests.get(url, stream=True, timeout=30) as response:
        response.raise_for_status()
        if not _allowed_media_url(response.url):
            raise ValueError("media redirected away from Instagram")
        content = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content.startswith("text/"):
            raise ValueError("Instagram returned a page instead of the file")
        ext = {"video": ".mp4", "audio": ".m4a"}.get(media_type) or {
            "image/webp": ".webp",
            "image/png": ".png",
        }.get(content, ".jpg")
        target = folder / f"{stem}{ext}"
        part = folder / f"{stem}.{threading.get_ident()}.part"
        size = 0
        try:
            with open(part, "wb") as out:
                for chunk in response.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("file is too large")
                    out.write(chunk)
            if not size:
                raise ValueError("empty file")
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
    return target


def _stem(prefix: str, key: str) -> str:
    return f"{prefix}_{hashlib.sha1(key.encode()).hexdigest()[:24]}"


def _cached(folder: Path, stem: str) -> Optional[Path]:
    for ext in (".jpg", ".mp4", ".m4a", ".webp", ".png"):
        path = folder / f"{stem}{ext}"
        if path.is_file():
            return path
    return None


def cached_image(account_id: str, key: str, url: str) -> Optional[str]:
    """A small picture in the thumbnail cache, downloaded once. None when it cannot be had."""
    try:
        folder = account_media_dir(account_id, "thumbs")
        stem = _stem("ig", key)
        found = _cached(folder, stem)
        if not found and url:
            found = fetch_file(url, folder, stem, "image", MAX_IMAGE_BYTES)
        return str(found) if found else None
    except Exception as e:
        log(CONNECTOR_ID, f"thumbnail: {type(e).__name__}")
        return None


def chat_picture_url(thread: Any) -> str:
    """The other person's profile picture. Groups keep their initials."""
    users = list(getattr(thread, "users", None) or [])
    if getattr(thread, "is_group", False) or not users:
        return ""
    return _str(getattr(users[0], "profile_pic_url", None))


def picture_data_url(path: str) -> Optional[str]:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\x89PNG"):
        mime = "image/png"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


class InstagramSession:
    def __init__(self, account_id: str, credentials: dict[str, Any]):
        self.account_id = account_id
        self.credentials = dict(credentials)
        # "Log in again" asks for a new session instead of reusing the saved one.
        self.fresh = bool(self.credentials.pop("fresh_login", False))
        if self.fresh:
            self.credentials.pop("code", None)
            self.credentials.pop("verification_code", None)
        self._session_checked = 0.0
        # Inbox reads in a row that Instagram refused until someone confirms the login.
        self._refused = 0
        self.dir = account_dir(CONNECTOR_ID, account_id)
        self.client = None
        self.stop = threading.Event()
        self._seen: set[str] = set()
        self._history_done = False
        self._syncing = False
        # instagrapi shares one HTTP session and is not thread safe.
        self.api = threading.RLock()
        # message id -> how to fetch its file; kept on disk so older messages still download.
        self._refs_path = self.dir / "media_refs.json"
        self._refs: dict[str, dict[str, Any]] = self._load_refs()
        self._refs_dirty = False
        self._refs_lock = threading.Lock()
        self._thumbs: queue.PriorityQueue = queue.PriorityQueue()
        self._thumb_seq = 0
        # conversation id -> profile picture URL, and the pictures already handed to the app.
        self._pictures: dict[str, str] = {}
        self._pictures_sent: dict[str, str] = {}
        self._downloading: set[str] = set()
        self._stories: dict[str, tuple[str, str]] = {}
        # message id -> last known counts of the shared post
        self._social: dict[str, dict[str, Any]] = {}
        self._stories_at = 0.0

    def _load_refs(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._refs_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_refs(self) -> None:
        with self._refs_lock:
            if not self._refs_dirty:
                return
            while len(self._refs) > MAX_REFS:
                self._refs.pop(next(iter(self._refs)))
            try:
                part = self._refs_path.with_suffix(".part")
                part.write_text(json.dumps(self._refs), encoding="utf-8")
                os.replace(part, self._refs_path)
                self._refs_dirty = False
            except OSError as e:
                log(CONNECTOR_ID, f"media refs: {e}")

    def _remember(self, mid: str, share: dict[str, Any]) -> str:
        """Keep the download reference and return the media type, as resolved earlier if it was."""
        with self._refs_lock:
            old = self._refs.get(mid)
            ref = dict(share["ref"])
            if old and old.get("resolved"):
                ref["resolved"] = old["resolved"]
            if ref != old:
                self._refs.pop(mid, None)
                self._refs[mid] = ref
                self._refs_dirty = True
        return ref.get("resolved") or share["media_type"]

    def _media_facts(self, mid: str, share: dict[str, Any]) -> dict[str, Any]:
        facts: dict[str, Any] = {"media_type": self._remember(mid, share)}
        if share["url"]:
            facts["share_url"] = share["url"]
            facts["share_kind"] = share["kind"]
            if share["author"]:
                facts["share_author"] = share["author"]
            if share["caption"]:
                facts["share_caption"] = share["caption"][:500]
            if share["slides"] > 1:
                facts["share_slides"] = share["slides"]
        if share["thumb_url"]:
            ready = cached_image(self.account_id, mid, "")
            if ready:
                facts["thumbnail_path"] = ready
        return facts

    def _queue_thumbnail(self, tid: str, mid: str, item: Any, url: str) -> None:
        if self._thumbs.qsize() >= MAX_PENDING_THUMBS:
            return
        stamp = getattr(item, "timestamp", None)
        order = -stamp.timestamp() if hasattr(stamp, "timestamp") else 0.0
        self._thumb_seq += 1
        self._thumbs.put((order, self._thumb_seq, tid, mid, url))

    def _want_picture(self, tid: str, url: str) -> None:
        """Queue a chat picture ahead of message previews, once per picture."""
        if not url:
            return
        self._pictures[tid] = url
        # The query string is a signature that changes; the path changes only with the picture.
        if self._pictures_sent.get(tid) == urlparse(url).path:
            return
        self._pictures_sent[tid] = urlparse(url).path
        self._thumb_seq += 1
        self._thumbs.put((float("-inf"), self._thumb_seq, tid, "", url))

    def fetch_avatar(self, tid: str) -> None:
        """Answer a request for one chat's picture. Unknown chats are covered by the next sync."""
        url = self._pictures.get(tid)
        if url:
            self._pictures_sent.pop(tid, None)
            self._want_picture(tid, url)

    def _publish_picture(self, tid: str, url: str) -> None:
        path = cached_image(self.account_id, f"avatar:{tid}:{urlparse(url).path}", url)
        data = picture_data_url(path) if path else None
        if data:
            emit_event(self.account_id, "avatar.updated", {"remote_id": tid, "avatar_data": data})
        else:
            self._pictures_sent.pop(tid, None)  # retried with a fresh URL on the next sync

    def _thumbnail_worker(self) -> None:
        """Previews are fetched behind the sync, newest message first."""
        batch: list[dict[str, str]] = []
        while not self.stop.is_set():
            try:
                _, _, tid, mid, url = self._thumbs.get(timeout=1)
            except queue.Empty:
                continue
            if not mid:
                self._publish_picture(tid, url)
                path = None
            else:
                path = cached_image(self.account_id, mid, url)
            if path:
                batch.append({"conversation_id": tid, "message_id": mid, "thumbnail_path": path})
            if batch and (len(batch) >= 12 or self._thumbs.empty()):
                emit_event(self.account_id, "media.thumbnails", {"items": batch})
                batch = []

    def _raw_info(self, ref: dict[str, Any]) -> dict[str, Any]:
        assert self.client
        with self.api:
            pk = ref.get("pk") or self.client.media_pk_from_code(ref["code"])
            result = self.client.private_request(f"media/{pk}/info/")
        items = result.get("items") or []
        if not items:
            raise ValueError("This post is no longer available.")
        return _dict(items[0])

    def _resolve_media(self, ref: dict[str, Any], mid: str = "") -> tuple[str, str]:
        if ref.get("src") == "url":
            return str(ref.get("type") or "image"), str(ref.get("url") or "")
        raw = self._raw_info(ref)
        if mid and ref.get("src") == "code":
            # The same answer carries the counts, so a download needs no second request.
            self._social[mid] = self._facts_of(raw)
        return raw_media(raw)

    def download_media(self, tid: str, mid: str) -> None:
        with self._refs_lock:
            if mid in self._downloading:
                return
            self._downloading.add(mid)
        threading.Thread(target=self._download_media, args=(tid, mid), daemon=True).start()

    def _download_media(self, tid: str, mid: str) -> None:
        payload: dict[str, Any] = {"conversation_id": tid, "message_id": mid}
        try:
            ref = self._refs.get(mid)
            if not ref:
                raise LookupError("unknown message")
            folder = account_media_dir(self.account_id, "media")
            stem = _stem("ig", mid)
            path = _cached(folder, stem)
            media_type = ref.get("resolved")
            if not path or not media_type:
                media_type, url = self._resolve_media(ref, mid)
                path = fetch_file(url, folder, stem, media_type, MAX_MEDIA_BYTES)
                with self._refs_lock:
                    ref["resolved"] = media_type
                    self._refs_dirty = True
                self._save_refs()
            payload.update({"media_type": media_type, "media_path": str(path)})
        except Exception as e:
            log(CONNECTOR_ID, f"media download: {type(e).__name__}")
            payload["error"] = (
                "Instagram did not return this media. It may be private, deleted or expired."
            )
        finally:
            with self._refs_lock:
                self._downloading.discard(mid)
        emit_event(self.account_id, "media.downloaded", payload)
        if mid in self._social:
            self._emit_social(tid, mid, {"social": self._social[mid]})

    def _emit_social(self, tid: str, mid: str, extra: dict[str, Any]) -> None:
        emit_event(
            self.account_id, "media.social", {"conversation_id": tid, "message_id": mid, **extra}
        )

    def social(self, tid: str, mid: str, op: dict[str, Any], request_id: str) -> None:
        threading.Thread(
            target=self._run_social, args=(tid, mid, op, request_id), daemon=True
        ).start()

    def _refresh_social(self, mid: str, ref: dict[str, Any]) -> dict[str, Any]:
        self._social[mid] = self._facts_of(self._raw_info(ref))
        return self._social[mid]

    def _facts_of(self, raw: dict[str, Any]) -> dict[str, Any]:
        sent = {k: v for k, v in raw.items() if k.endswith("_count") or k.endswith("counts_disabled")}
        log(CONNECTOR_ID, f"post counts: {json.dumps(sent, default=str)}")
        return social_facts(raw, time.time())

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        assert self.client
        with self.api:
            return _dict(self.client.private_request(path, params=params))

    def _collections(self) -> list[dict[str, str]]:
        """The account's own saved collections, without the automatic "All posts" one."""
        found: list[dict[str, str]] = []
        cursor = ""
        for _ in range(MAX_COLLECTION_PAGES):
            result = self._get(
                "collections/list/", {"collection_types": '["MEDIA"]', "max_id": cursor}
            )
            for item in result.get("items") or []:
                item = _dict(item)
                cid, name = _str(item.get("collection_id")), _str(item.get("collection_name"))
                if cid.isdigit() and name and item.get("collection_type", "MEDIA") == "MEDIA":
                    found.append({"id": cid, "name": name})
            cursor = _str(result.get("next_max_id"))
            if not result.get("more_available") or not cursor:
                break
        return found

    def _social_op(self, mid: str, op: dict[str, Any]) -> dict[str, Any]:
        """Run one thing the person asked for on a shared post. Writes are never retried."""
        assert self.client
        ref = self._refs.get(mid)
        if not ref or ref.get("src") != "code":
            raise ValueError("Details are only available for shared posts and reels.")
        kind = str(op.get("kind") or "")
        if kind == "stats":
            return {"social": self._refresh_social(mid, ref)}
        facts = dict(self._social.get(mid) or self._refresh_social(mid, ref))
        media_id = facts["media_id"]
        if kind in {"like", "save"}:
            on = bool(op.get("on"))
            collection = str(op.get("collection") or "") if kind == "save" else ""
            if collection and not collection.isdigit():
                raise ValueError("Unknown collection.")
            with self.api:
                if kind == "like":
                    done = self.client.media_like(media_id, revert=not on)
                else:
                    done = self.client.media_save(
                        media_id,
                        collection_pk=int(collection) if collection else None,
                        revert=not on,
                    )
            if not done:
                raise RuntimeError("refused")
            flag, counter = ("liked", "likes") if kind == "like" else ("saved", "saves")
            if facts.get(flag) != on and counter in facts:
                facts[counter] = max(0, facts[counter] + (1 if on else -1))
            facts[flag] = on
            if kind == "save":
                kept = list(facts.get("collections") or []) if on else []
                if collection and collection not in kept:
                    kept.append(collection)
                facts["collections"] = kept
            self._social[mid] = facts
            return {"social": facts}
        if kind == "collections":
            return {"social": facts, "collections": self._collections()}
        if kind == "comments":
            params = {"can_support_threading": "true", "permalink_enabled": "false"}
            params.update(cursor_params(str(op.get("cursor") or "")))
            rows, cursor = comment_page(self._get(f"media/{media_id}/comments/", params))
            return {"social": facts, "comments": rows, "next": cursor}
        if kind == "replies":
            parent = _comment_id(op.get("comment_id"))
            rows, cursor = reply_page(
                self._get(
                    f"media/{media_id}/comments/{parent}/inline_child_comments/",
                    cursor_params(str(op.get("cursor") or "")),
                )
            )
            return {"social": facts, "comments": rows, "next": cursor}
        if kind == "comment":
            text = str(op.get("text") or "").strip()
            if not text or len(text) > MAX_COMMENT_CHARS:
                raise ValueError(f"A comment needs 1 to {MAX_COMMENT_CHARS} characters.")
            parent = _comment_id(op["reply_to"]) if op.get("reply_to") else ""
            with self.api:
                posted = self.client.media_comment(
                    media_id, text, replied_to_comment_id=int(parent) if parent else None
                )
            if "comments" in facts:
                facts["comments"] += 1
            self._social[mid] = facts
            mine = {
                "id": str(getattr(posted, "pk", "") or ""),
                "author": str(getattr(self.client, "username", "") or "you"),
                "text": text,
                "at": to_rfc3339(time.time()),
                "likes": 0,
                "replies": 0,
            }
            return {"social": facts, "posted": mine}
        if kind == "share":
            targets = [str(t) for t in op.get("to") or []]
            if not targets or len(targets) > MAX_SHARE_TARGETS:
                raise ValueError(f"Pick 1 to {MAX_SHARE_TARGETS} chats.")
            if not all(t.isdigit() for t in targets):
                raise ValueError("That chat cannot receive a shared post.")
            with self.api:
                self.client.direct_media_share(
                    media_id,
                    thread_ids=[int(t) for t in targets],
                    media_type="video" if ref.get("resolved") == "video" else "photo",
                )
            return {"social": facts}
        raise ValueError("Unknown action.")

    def _run_social(self, tid: str, mid: str, op: dict[str, Any], request_id: str) -> None:
        try:
            result = self._social_op(mid, op)
        except Exception as e:
            log(CONNECTOR_ID, f"social {op.get('kind')}: {type(e).__name__}")
            signed_out = self.check_session(e)
            result = {"error": SIGNED_OUT_TEXT if signed_out else social_error(e)}
        self._emit_social(tid, mid, {"request_id": request_id, **result})

    def _fetch_reels(self) -> list[dict[str, Any]]:
        """The stories tray, with the items of authors the tray only names."""
        from instagrapi import config

        assert self.client
        me = str(self.client.user_id or "")
        with self.api:
            tray = self.client.get_reels_tray_feed("pull_to_refresh").get("tray") or []
        reels: dict[str, dict[str, Any]] = {}
        for reel in tray:
            user = _dict(_dict(reel).get("user"))
            pk = _str(user.get("pk") or user.get("pk_id"))
            if pk.isdigit() and len(reels) < MAX_STORY_AUTHORS:
                reels[pk] = reel
        if me.isdigit() and me not in reels:
            reels[me] = {}
        missing = [pk for pk, reel in reels.items() if not reel.get("items")]
        for start in range(0, len(missing), 20):
            data = {
                "exclude_media_ids": "[]",
                "supported_capabilities_new": json.dumps(config.SUPPORTED_CAPABILITIES),
                "source": "feed_timeline",
                "_uid": me,
                "_uuid": self.client.uuid,
                "user_ids": missing[start : start + 20],
            }
            with self.api:
                found = self.client.private_request("feed/reels_media/", data).get("reels") or {}
            for pk, reel in found.items():
                if str(pk) in reels:
                    reels[str(pk)] = _dict(reel)
        return list(reels.values())

    def refresh_stories(self) -> None:
        self._stories_at = time.time()
        try:
            me = str(getattr(self.client, "user_id", "") or "")
            now = time.time()
            entries = [e for e in (story_entry(r, me, now) for r in self._fetch_reels()) if e]
        except Exception as e:
            log(CONNECTOR_ID, f"stories: {type(e).__name__}: {e}")
            return
        entries.sort(key=lambda e: not e["from_me"])  # own story first, then Instagram's order
        wanted = {f"story:{p['id']}": p["thumb_url"] for e in entries for p in e["posts"]}
        wanted.update({f"avatar:{e['sender_id']}": e["avatar_url"] for e in entries})
        with ThreadPoolExecutor(max_workers=4) as pool:
            found = pool.map(lambda kv: cached_image(self.account_id, kv[0], kv[1]), wanted.items())
            paths = dict(zip(wanted, found))
        self._stories = {p["id"]: (p["media_type"], p["url"]) for e in entries for p in e["posts"]}
        items = []
        for entry in entries:
            posts = []
            for post in entry["posts"]:
                published = {
                    "id": post["id"],
                    "media_type": post["media_type"],
                    "text": post["text"],
                    "timestamp": to_rfc3339(post["taken"]),
                }
                if paths.get(f"story:{post['id']}"):
                    published["thumbnail_path"] = paths[f"story:{post['id']}"]
                posts.append(published)
            item = {
                "sender_id": entry["sender_id"],
                "sender_name": entry["sender_name"],
                "timestamp": posts[-1]["timestamp"],
                "media_type": posts[-1]["media_type"],
                "preview": posts[-1]["text"][:160],
                "from_me": entry["from_me"],
                "count": len(posts),
                "posts": posts,
            }
            if paths.get(f"avatar:{entry['sender_id']}"):
                item["avatar_path"] = paths[f"avatar:{entry['sender_id']}"]
            items.append(item)
        if not self.stop.is_set():
            emit_event(self.account_id, "status.feed", {"items": items})
        self._prune_story_files()

    def _prune_story_files(self) -> None:
        try:
            cutoff = time.time() - STORY_FILE_TTL_SECS
            for path in account_media_dir(self.account_id, "media").glob("igstory_*"):
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
        except OSError as e:
            log(CONNECTOR_ID, f"story cache: {e}")

    def download_status_media(self, story_pk: str) -> None:
        threading.Thread(target=self._download_story, args=(story_pk,), daemon=True).start()

    def _download_story(self, story_pk: str) -> None:
        payload: dict[str, Any] = {"message_id": story_pk}
        try:
            if not story_pk.isdigit():
                raise ValueError("bad story id")
            folder = account_media_dir(self.account_id, "media")
            stem = _stem("igstory", story_pk)
            known = self._stories.get(story_pk)
            path = _cached(folder, stem)
            if path:
                media_type = "video" if path.suffix == ".mp4" else "image"
            else:
                media_type, url = known or self._resolve_media({"src": "pk", "pk": story_pk})
                path = fetch_file(url, folder, stem, media_type, MAX_MEDIA_BYTES)
            payload.update({"media_type": media_type, "media_path": str(path)})
        except Exception as e:
            log(CONNECTOR_ID, f"story download: {type(e).__name__}")
            payload["error"] = "download failed"
        emit_event(self.account_id, "status.media", payload)

    def start(self) -> None:
        try:
            from instagrapi import Client
            from instagrapi.exceptions import ChallengeRequired, TwoFactorRequired
        except ImportError as e:
            raise ImportError(
                "instagrapi is not installed. Run: pip install -r connectors/requirements.txt"
            ) from e

        username = self.credentials.get("username") or self.credentials.get("email")
        password = self.credentials.get("password")
        if not username or not password:
            emit_auth("password", message="Enter your Instagram username and password")
            emit_status(self.account_id, "awaiting_auth")
            return

        cl = Client()
        settings = self.dir / "session.json"
        if settings.exists():
            try:
                cl.load_settings(settings)
            except Exception as e:
                log(CONNECTOR_ID, f"session load: {e}")
        code = str(
            self.credentials.get("verification_code") or self.credentials.get("code") or ""
        )

        # instagrapi's default handlers read from the terminal; here stdin carries the app's
        # requests, so a challenge is only answered with a code the person typed into Shuttle.
        def no_new_password(*_args: Any) -> str:
            raise ChallengeRequired("Instagram asks for a new password. Change it in the app.")

        cl.challenge_code_handler = lambda *_args: code
        cl.change_password_handler = no_new_password
        try:
            if code:
                cl.login(username, password, relogin=self.fresh, verification_code=code)
            else:
                cl.login(username, password, relogin=self.fresh)
        except TwoFactorRequired:
            emit_auth("code", message="Enter the Instagram two-factor code")
            emit_status(self.account_id, "awaiting_auth")
            return
        except ChallengeRequired:
            emit_auth(
                "code",
                message="Instagram wants you to confirm this login. Approve it in the Instagram "
                "app or on instagram.com. If it sent you a code, enter it here.",
            )
            emit_status(self.account_id, "awaiting_auth")
            return
        cl.dump_settings(settings)
        try:
            settings.chmod(0o600)
        except OSError:
            pass
        self.client = cl
        self.fresh = False
        # Background requests must never start a challenge on their own.
        cl.with_challenge_flow = False
        identity = username
        try:
            me = cl.account_info()
            identity = getattr(me, "username", None) or username
        except Exception:
            pass
        emit_status(self.account_id, "connected", identity)
        emit_event(self.account_id, "account.connected", {"identity": identity})
        threading.Thread(target=self._thumbnail_worker, daemon=True).start()
        threading.Thread(target=self._poll, daemon=True).start()

    def check_session(self, error: Exception) -> bool:
        """After a login error, find out whether the whole session is gone and say so.

        True when the account is now marked as signed out. One blocked request does not sign
        the account out while the session still answers.
        """
        if not is_login_error(error) or not self.client:
            return False
        # With a logout reason Instagram has said it outright, even if other requests still pass.
        if getattr(error, "logout_reason", None) is not None:
            return self._signed_out(error)
        if time.time() - self._session_checked < SESSION_CHECK_SECS:
            return self.stop.is_set()
        self._session_checked = time.time()
        try:
            with self.api:
                self.client.account_info()
            return False
        except Exception as e:
            if not is_login_error(e):
                return False
        return self._signed_out(error)

    def _signed_out(self, error: Exception) -> bool:
        log(CONNECTOR_ID, f"signed out: {type(error).__name__}")
        self.stop.set()
        emit_status(self.account_id, "awaiting_auth")
        return True

    def _sync(self, initial: bool = False) -> None:
        assert self.client
        if initial:
            if self._syncing or self._history_done:
                return
            self._syncing = True
            emit_event(self.account_id, "history.sync.started", {})
        try:
            amount = 80 if initial else 8
            with self.api:
                threads = self.client.direct_threads(amount=amount, thread_message_limit=20)
        except TypeError:
            try:
                with self.api:
                    threads = self.client.direct_threads(amount=amount)
            except Exception as e:
                log(CONNECTOR_ID, f"threads: {e}")
                if initial:
                    self._syncing = False
                    emit_event(self.account_id, "history.sync.completed", {})
                return
        except Exception as e:
            log(CONNECTOR_ID, f"threads: {refusal_detail(e)}")
            if is_login_error(e) and not self.check_session(e):
                self._refused += 1
                log(CONNECTOR_ID, f"inbox refused; next try in {refused_wait(self._refused) // 60} min")
            if initial:
                self._syncing = False
                emit_event(self.account_id, "history.sync.completed", {})
            return
        self._refused = 0
        for thread in threads or []:
            if self.stop.is_set():
                break
            tid = str(getattr(thread, "id", "") or "")
            title = getattr(thread, "thread_title", None) or tid
            if not tid:
                continue
            emit_event(
                self.account_id,
                "conversation.updated",
                {
                    "remote_id": tid,
                    "title": title,
                    "conversation_type": "group" if getattr(thread, "is_group", False) else "direct",
                },
            )
            self._want_picture(tid, chat_picture_url(thread))
            items = list(getattr(thread, "messages", None) or [])
            if initial:
                try:
                    with self.api:
                        extra = self.client.direct_messages(int(tid), amount=100)
                    if extra:
                        items = list(extra)
                except Exception as e:
                    log(CONNECTOR_ID, f"messages {tid}: {e}")
            names = {
                str(getattr(user, "pk", "")): getattr(user, "full_name", None) or getattr(user, "username", None)
                for user in (getattr(thread, "users", None) or [])
            }
            for item in reversed(items):
                self._emit_item(tid, item, history=initial, names=names)
        self._save_refs()
        if initial:
            self._history_done = True
            self._syncing = False
            emit_event(self.account_id, "history.sync.completed", {})

    def _emit_item(
        self, tid: str, item: Any, history: bool, names: Optional[dict[str, Any]] = None
    ) -> None:
        mid = str(getattr(item, "id", "") or "")
        if mid and mid in self._seen:
            return
        if mid:
            self._seen.add(mid)
        if str(getattr(item, "item_type", "") or "") == "action_log":
            return  # "X liked a message" style system rows, not chat content
        text, share = message_fields(item)
        facts = self._media_facts(mid, share) if share and mid else {}
        user_id = str(getattr(item, "user_id", "") or "")
        me = str(getattr(self.client, "user_id", "") or "")
        from_me = bool(user_id and me and user_id == me)
        sender_name = None if from_me else (names or {}).get(user_id)
        emit_event(
            self.account_id,
            "message.sent" if from_me else "message.received",
            {
                "conversation_id": tid,
                "remote_id": tid,
                "history": history,
                "message": {
                    "id": mid,
                    "sender_id": user_id,
                    "text": text,
                    "timestamp": to_rfc3339(getattr(item, "timestamp", None)),
                    "from_me": from_me,
                    **({"sender_name": str(sender_name)} if sender_name else {}),
                    **facts,
                },
            },
        )
        if facts and share["thumb_url"] and "thumbnail_path" not in facts:
            self._queue_thumbnail(tid, mid, item, share["thumb_url"])

    def _poll(self) -> None:
        self.refresh_stories()
        while not self.stop.is_set():
            try:
                # Until the first sync succeeds, old messages must stay marked as history.
                self._sync(initial=not self._history_done)
                if time.time() - self._stories_at >= STORY_REFRESH_SECS:
                    self.refresh_stories()
            except Exception as e:
                self._syncing = False
                log(CONNECTOR_ID, f"poll: {e}")
            if self._refused:
                # Asking again every few seconds can only deepen the restriction.
                self.stop.wait(refused_wait(self._refused))
            else:
                self.stop.wait(12 if self._history_done else 60)

    def submit(self, credentials: dict[str, Any]) -> None:
        self.credentials.update(credentials)
        try:
            self.start()
        except Exception as e:
            emit_error(str(e))

    def send_text(self, remote_id: str, text: str) -> None:
        if not self.client:
            emit_error("not connected")
            return
        try:
            thread_id = int(remote_id)
        except ValueError:
            thread_id = remote_id
        with self.api:
            self.client.direct_send(text, thread_ids=[thread_id])
        send({"type": "ok", "request_id": None})

    def shutdown(self) -> None:
        self.stop.set()


def main() -> None:
    sessions: dict[str, InstagramSession] = {}
    fallback_id = os.environ.get("SHUTTLE_ACCOUNT_ID")
    while True:
        req = read_line()
        if req is None:
            break
        rtype = req.get("type")
        account_id = req_account_id(req, fallback_id)
        session = sessions.get(account_id) if account_id else None
        if rtype == "handshake":
            send(
                {
                    "type": "handshake_ok",
                    "connector_id": CONNECTOR_ID,
                    "version": VERSION,
                    "capabilities": CAPABILITIES,
                }
            )
        elif rtype in {"authenticate", "connect"}:
            if not account_id:
                emit_error("missing account_id")
                continue
            try:
                old = sessions.pop(account_id, None)
                if old:
                    old.shutdown()
                session = InstagramSession(account_id, creds(req))
                sessions[account_id] = session
                session.start()
            except Exception as e:
                log(CONNECTOR_ID, str(e))
                emit_error(str(e), account_id)
        elif rtype == "submit_auth":
            if session:
                session.submit(creds(req))
        elif rtype == "sync_history":
            # The poll thread runs the history sync; this only brings the stories up to date.
            if session and session.client and time.time() - session._stories_at > 60:
                threading.Thread(target=session.refresh_stories, daemon=True).start()
            send({"type": "ok", "request_id": None})
        elif rtype == "send_message":
            if session:
                session.send_text(req.get("conversation_id") or "", req.get("text") or "")
            else:
                emit_error("not connected", account_id)
        elif rtype in {"download_media", "download_status_media"}:
            if not session or not session.client:
                emit_error("not connected", account_id)
            elif rtype == "download_media":
                session.download_media(
                    str(req.get("conversation_id") or ""), str(req.get("message_id") or "")
                )
            else:
                session.download_status_media(str(req.get("message_id") or ""))
        elif rtype == "media_social":
            if not session or not session.client:
                emit_error("not connected", account_id)
            else:
                session.social(
                    str(req.get("conversation_id") or ""),
                    str(req.get("message_id") or ""),
                    _dict(req.get("op")),
                    str(req.get("request_id") or ""),
                )
        elif rtype == "fetch_avatar":
            if session:
                session.fetch_avatar(str(req.get("conversation_id") or ""))
        elif rtype == "mark_read":
            send({"type": "ok", "request_id": None})
        elif rtype == "disconnect":
            if account_id:
                old = sessions.pop(account_id, None)
                if old:
                    old.shutdown()
        elif rtype == "shutdown":
            for old in sessions.values():
                old.shutdown()
            sessions.clear()
            break


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        emit_error(str(e))
        raise
