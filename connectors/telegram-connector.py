#!/usr/bin/env python3
"""Telegram connector: Shuttle JSON protocol on stdin/stdout, TDLib (tdjson) locally."""

from __future__ import annotations

import base64
import ctypes
import heapq
import json
import os
import shutil
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from shuttle_ipc import (
    account_dir,
    creds,
    data_dir,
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

CONNECTOR_ID = "telegram"
VERSION = "1.0.0"
CAPABILITIES = ["text", "media", "read_receipts", "groups", "channels", "calls:audio"]

# Messages read per chat in the background, newest first, one page at a time. Opening a chat
# reads it at once, and HISTORY_MORE further back each time after (see `load_more_history`).
HISTORY_PAGE = 100
HISTORY_CAP = 100
HISTORY_MORE = 200
# Rounds of `loadChats` per folder (100 chats each) before the folder is read as it stands.
FOLDER_LOAD_ROUNDS = 30
# This many of the newest chats are read before the rest of the chat list is even loaded.
RECENT_CHATS = 100
# Breathing room between background requests, and how long to wait for one before moving on.
BACKGROUND_PAUSE = 0.1
BACKGROUND_TIMEOUT = 30.0
# Chats fetched per background step when a folder names ones that are not loaded yet.
FOLDER_BATCH = 50
# Pictures fetched without being asked. The app asks for the others as their rows are shown.
EAGER_AVATARS = 200
# Seconds between saves of how far each chat has been read.
MARKS_SAVE_EVERY = 30.0


def folder_list(folder_id: int) -> dict[str, Any]:
    return {"@type": "chatListFolder", "chat_folder_id": folder_id}


def folder_title(info: dict[str, Any]) -> str:
    name = info.get("name")
    if isinstance(name, dict):  # newer TDLib: a formatted text inside a folder name
        name = (name.get("text") or {}).get("text") if isinstance(name.get("text"), dict) else name.get("text")
    return str(name or "").strip() or "Folder"


def data_url(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        mime = "image/png"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def content_text(content: dict[str, Any]) -> str:
    """Text for a message: the words when there are any, else a short label for what it carries."""
    kind = content.get("@type") or ""
    if kind == "messageText":
        return ((content.get("text") or {}).get("text")) or ""
    caption = ((content.get("caption") or {}).get("text")) or ""
    labels = {
        "messagePhoto": "Photo",
        "messageVideo": "Video",
        "messageVideoNote": "Video message",
        "messageVoiceNote": "Voice message",
        "messageAudio": "Audio",
        "messageAnimation": "GIF",
        "messageSticker": "Sticker",
        "messageLocation": "Location",
        "messageContact": "Contact",
        "messagePoll": "Poll",
        "messageCall": "Call",
    }
    if kind == "messageDocument":
        name = (content.get("document") or {}).get("file_name") or ""
        label = f"Document {name}".strip()
    elif kind == "messageSticker":
        emoji = (content.get("sticker") or {}).get("emoji") or ""
        label = f"{emoji} Sticker".strip()
    elif kind in labels:
        label = labels[kind]
    elif kind:
        label = "Message"
    else:
        return caption
    return f"{label}: {caption}" if caption else label


def full_name(user: dict[str, Any]) -> str:
    return " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p).strip()


def last_message_facts(message: dict[str, Any]) -> dict[str, Any]:
    """When a chat last had a message and what it said, so the app can order the chat list
    before the chat's messages are read."""
    if not message or not message.get("date"):
        return {}
    return {
        "preview": content_text(message.get("content") or {}) or None,
        "last_message_at": to_rfc3339(message["date"]),
    }


def load_marks(path: Path) -> dict[int, int]:
    try:
        return {int(k): int(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


# Content type -> (field holding the media, key of its TDLib file, the app's media kind).
MEDIA_CONTENT = {
    "messageVideo": ("video", "video", "video"),
    "messageAnimation": ("animation", "animation", "video"),
    "messageVideoNote": ("video_note", "video", "video"),
    "messageVoiceNote": ("voice_note", "voice", "ptt"),
    "messageAudio": ("audio", "audio", "audio"),
    "messageDocument": ("document", "document", "document"),
    "messageSticker": ("sticker", "sticker", "sticker"),
}
DEFAULT_EXT = {"image": ".jpg", "video": ".mp4", "ptt": ".ogg", "audio": ".mp3", "sticker": ".webp"}


def message_media(content: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The viewable or downloadable media of a message: its facts plus the TDLib file.

    None for anything else, including animated (Lottie / WebM) stickers, which keep their label.
    """
    kind = content.get("@type") or ""
    if kind == "messagePhoto":
        holder = content.get("photo") or {}
        sizes = [s for s in holder.get("sizes") or [] if isinstance(s, dict) and s.get("photo")]
        if not sizes:
            return None
        best = max(sizes, key=lambda s: (s.get("width") or 0) * (s.get("height") or 0))
        file, media_type = best["photo"], "image"
    elif kind in MEDIA_CONTENT:
        field, file_key, media_type = MEDIA_CONTENT[kind]
        holder = content.get(field) or {}
        file = holder.get(file_key)
        if media_type == "sticker" and (holder.get("format") or {}).get("@type") != "stickerFormatWebp":
            return None
    else:
        return None
    if not isinstance(file, dict) or file.get("id") is None:
        return None
    facts: dict[str, Any] = {"media_type": media_type}
    if holder.get("file_name"):
        facts["filename"] = holder["file_name"]
    mime = "image/jpeg" if media_type == "image" else holder.get("mime_type")
    if mime:
        facts["mime"] = mime
    if holder.get("duration"):
        facts["duration"] = holder["duration"]
    size = file.get("size") or file.get("expected_size")
    if size:
        facts["file_length"] = size
    thumb = (holder.get("minithumbnail") or {}).get("data")
    return {"facts": facts, "file": file, "thumb": thumb}


def account_media_dir(account_id: str, sub: str) -> Path:
    """The app's per-account cache folder (`media/`, `thumbs/`); the app only reads files from there."""
    root = os.environ.get("SHUTTLE_FILES_ROOT")
    safe = "".join(c if (c.isascii() and (c.isalnum() or c in "_-")) else "_" for c in account_id)
    folder = (Path(root) if root else data_dir() / "media_cache") / safe / sub
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def find_tdjson() -> Optional[Path]:
    env = os.environ.get("SHUTTLE_TDLIB")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    here = Path(__file__).resolve().parent
    for name in ("libtdjson.so", "libtdjson.dylib", "tdjson.dll", "tdjson.so"):
        candidates.append(here / "tdlib" / name)
        candidates.append(here / "bin" / "tdlib" / name)
    for c in candidates:
        if c.is_file():
            return c
    return None


class TdJson:
    def __init__(self, lib_path: Path):
        lib = ctypes.CDLL(str(lib_path))
        lib.td_create_client_id.restype = ctypes.c_int
        lib.td_send.restype = None
        lib.td_send.argtypes = [ctypes.c_int, ctypes.c_char_p]
        lib.td_receive.restype = ctypes.c_char_p
        lib.td_receive.argtypes = [ctypes.c_double]
        lib.td_execute.restype = ctypes.c_char_p
        lib.td_execute.argtypes = [ctypes.c_char_p]
        self.lib = lib
        # TDLib logs every request at its default verbosity, and Shuttle forwards stderr to its log.
        lib.td_execute(json.dumps({"@type": "setLogVerbosityLevel", "new_verbosity_level": 1}).encode())
        self.client_id = lib.td_create_client_id()
        # A new client stays silent until its first request; this one makes TDLib start
        # reporting authorization states (waiting for parameters, phone number, ...).
        self.send({"@type": "getOption", "name": "version"})

    def send(self, obj: dict[str, Any]) -> None:
        self.lib.td_send(self.client_id, json.dumps(obj).encode())

    def receive(self, timeout: float = 1.0) -> Optional[dict[str, Any]]:
        raw = self.lib.td_receive(timeout)
        if not raw:
            return None
        return json.loads(raw.decode())

    def execute(self, obj: dict[str, Any]) -> Optional[dict[str, Any]]:
        raw = self.lib.td_execute(json.dumps(obj).encode())
        if not raw:
            return None
        return json.loads(raw.decode())


class Backfill:
    """Everything still to be read from Telegram, newest chats first, one request at a time.

    The app handles connector events strictly in order, so whatever is written ahead of a new
    message delays it. Only one background request is out at any moment, and the next one goes
    after its answer has been written to the app. A large account therefore syncs in the
    background while new messages still arrive right away.
    """

    def __init__(self) -> None:
        self._order: list[tuple[int, int]] = []  # heap of (-last message date, chat id)
        self._chats: dict[int, tuple[int, int]] = {}  # chat id -> (date, read from message id)
        self._recent: set[int] = set()
        self._tasks: deque[Any] = deque()  # lists of TDLib requests, or callables
        self._token = 0
        self._inflight: Optional[int] = None
        self._deadline = 0.0
        self._ready_at = 0.0

    def history(self, chat_id: int, date: int, from_message_id: int = 0) -> None:
        self._chats[chat_id] = (date, from_message_id)
        heapq.heappush(self._order, (-date, chat_id))

    def bump(self, chat_id: int, date: int) -> None:
        """A newer message arrived: a chat still waiting moves up."""
        pending = self._chats.get(chat_id)
        if pending and date > pending[0]:
            self.history(chat_id, date, pending[1])

    def drop(self, chat_id: int) -> None:
        self._chats.pop(chat_id, None)

    def task(self, task: Any) -> None:
        self._tasks.append(task)

    def waiting(self) -> bool:
        return bool(self._chats or self._tasks or self._inflight is not None)

    def answered(self, token: Any, now: float) -> None:
        if token == self._inflight:
            self._inflight = None
            self._ready_at = now + BACKGROUND_PAUSE

    def _newest(self) -> Optional[int]:
        while self._order:
            key, chat_id = self._order[0]
            pending = self._chats.get(chat_id)
            if pending and -key == pending[0]:
                return chat_id
            heapq.heappop(self._order)  # dropped, or moved up since this entry was made
        return None

    def next(self, now: float) -> list[dict[str, Any]]:
        """The requests to send now: at most one step, and none while one is unanswered."""
        if self._inflight is not None and now < self._deadline:
            return []
        self._inflight = None
        if now < self._ready_at:
            return []
        while True:
            chat_id = self._newest()
            recent = chat_id is not None and (
                chat_id in self._recent or len(self._recent) < RECENT_CHATS
            )
            if self._tasks and not recent:
                task = self._tasks.popleft()
                if callable(task):
                    task()
                    continue
                requests = [dict(r) for r in task]
            elif chat_id is not None:
                _, from_id = self._chats.pop(chat_id)
                if len(self._recent) < RECENT_CHATS:
                    self._recent.add(chat_id)
                requests = [history_request(chat_id, from_id)]
            else:
                return []
            self._token += 1
            self._inflight = self._token
            self._deadline = now + BACKGROUND_TIMEOUT
            # The answer to the last request of a step frees the slot.
            requests[-1]["@extra"] = {**requests[-1].get("@extra", {}), "bg": self._token}
            return requests


def history_request(chat_id: int, from_message_id: int) -> dict[str, Any]:
    return {
        "@type": "getChatHistory",
        "chat_id": chat_id,
        "from_message_id": from_message_id,
        "offset": 0,
        "limit": HISTORY_PAGE,
        "only_local": False,
        "@extra": {"history": chat_id, "from": from_message_id},
    }


class TelegramSession:
    def __init__(self, account_id: str, credentials: dict[str, Any]):
        self.account_id = account_id
        self.credentials = dict(credentials)
        self.stop = threading.Event()
        self.ready = False
        self.td: Optional[TdJson] = None
        self.dir = account_dir(CONNECTOR_ID, account_id)
        self._lock = threading.RLock()
        self._backfill = Backfill()
        # Newest message already read per chat, kept between runs so a restart only fetches
        # what is new. `_current` are the chats known to be complete up to now.
        self._marks_path = self.dir / "backfill.json"
        self._marks: dict[int, int] = load_marks(self._marks_path)
        self._marks_dirty = False
        self._marks_saved_at = time.monotonic()
        self._current: set[int] = set()
        self._urgent: set[int] = set()  # chats opened by the user: read without queueing
        self._dates: dict[int, int] = {}
        self._chat_facts: dict[int, dict[str, str]] = {}
        self._eager_avatars: set[int] = set()
        self._user_names: dict[int, str] = {}  # TDLib reports a user before any message of theirs
        self._history_count: dict[int, int] = {}
        self._history_requested: set[int] = set()
        self._history_seen: dict[int, set[int]] = {}
        self._history_cap: dict[int, int] = {}
        # Telegram chat folders: folder id -> chat ids inside it, and what was last told to the app.
        self._folder_members: dict[int, set[int]] = {}
        self._folder_ids_sent: dict[int, tuple[str, ...]] = {}
        self._chats_emitted: set[int] = set()
        # Whether each chat is pinned at the top of Telegram's main list or archive.
        self._pinned: dict[int, bool] = {}
        self._history_done: set[int] = set()
        # TDLib file id -> what is waiting for that picture ("account" or "chat:<id>").
        self._avatar_wait: dict[int, list[str]] = {}
        self._chat_photo: dict[int, dict[str, Any]] = {}

    def start(self) -> None:
        lib = find_tdjson()
        if lib is None:
            raise FileNotFoundError(
                "TDLib (tdjson) not found. Run ./connectors/tdlib/fetch.sh or set SHUTTLE_TDLIB."
            )
        self.td = TdJson(lib)
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        assert self.td
        while not self.stop.is_set():
            # Wake up often while there is background work, so it keeps moving when quiet.
            event = self.td.receive(0.05 if self._backfill.waiting() else 1.0)
            try:
                with self._lock:
                    if event:
                        self._handle(event)
                    now = time.monotonic()
                    if self.ready:
                        self._pump(now)
                    if self._marks_dirty and now - self._marks_saved_at >= MARKS_SAVE_EVERY:
                        self._save_marks()
            except Exception as e:
                log(CONNECTOR_ID, f"event error: {e}")

    def _pump(self, now: float) -> None:
        """Send the next background request, if it is time for one."""
        if not self.td:
            return
        for request in self._backfill.next(now):
            self.td.send(request)

    def _save_marks(self) -> None:
        self._marks_dirty = False
        self._marks_saved_at = time.monotonic()
        try:
            part = self._marks_path.with_name(self._marks_path.name + ".part")
            part.write_text(json.dumps({str(k): v for k, v in self._marks.items()}), encoding="utf-8")
            part.replace(self._marks_path)
        except OSError as e:
            log(CONNECTOR_ID, f"backfill state: {e}")

    def _handle(self, event: dict[str, Any]) -> None:
        tag = event.get("@extra")
        try:
            self._route(event, tag)
        finally:
            # Only now, with the answer written out, may the next background request go.
            if isinstance(tag, dict) and "bg" in tag:
                self._backfill.answered(tag["bg"], time.monotonic())

    def _route(self, event: dict[str, Any], tag: Any) -> None:
        extra = event.get("@type") or ""
        if isinstance(tag, dict) and "chat_list" in tag:
            if extra == "ok":  # more chats were loaded; an error means the list is complete
                self._load_chat_list(tag["chat_list"])
            return
        if isinstance(tag, dict) and "history" in tag:
            if extra == "messages":
                self._on_history_page(event, tag)
                return
            self._urgent.discard(int(tag["history"]))  # failed: the error is handled below
        if isinstance(tag, dict) and "folder" in tag:
            self._on_folder_reply(event, tag)
            return
        if isinstance(tag, dict) and "media" in tag:
            self._on_media_reply(event, tag)
            return
        if extra == "updateAuthorizationState":
            self._on_auth(event.get("authorization_state") or {})
        elif extra == "updateNewMessage":
            self._on_message(event.get("message") or {})
        elif extra == "updateChatLastMessage":
            self._on_last_message(event)
        elif extra == "updateNewChat":
            chat = event.get("chat") or {}
            if isinstance(chat, dict) and chat.get("id") is not None:
                self._emit_chat(chat)
        elif extra == "chats":
            for cid in event.get("chat_ids") or []:
                try:
                    self._request_chat(int(cid))
                except (TypeError, ValueError):
                    continue
        elif extra == "chat":
            self._emit_chat(event)
        elif extra == "user":
            self._on_me(event)
        elif extra == "updateUser":
            self._on_user(event.get("user") or {})
        elif extra == "updateChatPhoto":
            chat_id = event.get("chat_id")
            photo = event.get("photo")
            if chat_id is not None and isinstance(photo, dict):
                self._on_chat_photo(int(chat_id), photo)
        elif extra == "updateChatFolders":
            self._on_folders(event)
        elif extra == "updateChatPosition":
            self._on_position(event.get("chat_id"), event.get("position") or {})
        elif extra == "updateChatAddedToList":
            self._set_member(event.get("chat_id"), event.get("chat_list") or {}, True)
        elif extra == "updateChatRemovedFromList":
            self._set_member(event.get("chat_id"), event.get("chat_list") or {}, False)
        elif extra == "updateFile":
            self._on_file(event.get("file") or {})
        elif extra == "file":
            self._on_file(event)
        elif extra == "messages":
            self._on_history_page(event, {})
        elif extra == "error":
            message = event.get("message") or json.dumps(event)
            if self.ready and "access the chat" in message:
                return  # a chat we are not a member of (for example in a shared folder): expected
            if self.ready:
                # One request failed (a chat we cannot read, a picture that is gone): the account
                # itself is fine, so do not flip it to an error state.
                log(CONNECTOR_ID, f"request failed: {message}")
            else:
                emit_error(message, self.account_id)

    def _on_auth(self, state: dict[str, Any]) -> None:
        kind = state.get("@type") or ""
        if kind == "authorizationStateWaitTdlibParameters":
            api_id = self.credentials.get("api_id") or os.environ.get("SHUTTLE_TELEGRAM_API_ID")
            api_hash = self.credentials.get("api_hash") or os.environ.get("SHUTTLE_TELEGRAM_API_HASH")
            if not api_id or not api_hash:
                emit_auth(
                    "credentials",
                    message="Telegram needs api_id and api_hash from https://my.telegram.org",
                )
                emit_status(self.account_id, "awaiting_auth")
                return
            assert self.td
            self.td.send(
                {
                    "@type": "setTdlibParameters",
                    "database_directory": str(self.dir / "td.bin"),
                    "files_directory": str(self.dir / "files"),
                    "use_file_database": True,
                    "use_chat_info_database": True,
                    "use_message_database": True,
                    "use_secret_chats": False,
                    "api_id": int(api_id),
                    "api_hash": str(api_hash),
                    "system_language_code": "en",
                    "device_model": "Shuttle",
                    "system_version": "desktop",
                    "application_version": VERSION,
                }
            )
        elif kind == "authorizationStateWaitPhoneNumber":
            phone = self.credentials.get("phone")
            if phone:
                assert self.td
                self.td.send(
                    {
                        "@type": "setAuthenticationPhoneNumber",
                        "phone_number": str(phone),
                    }
                )
            elif self.credentials.get("login_method") == "phone":
                emit_auth("phone", message="Enter the phone number for this Telegram account")
                emit_status(self.account_id, "awaiting_auth")
            else:
                # Same as Telegram Desktop: show a QR code the phone scans under
                # Settings > Devices > Link Desktop Device. No phone number or SMS needed.
                assert self.td
                self.td.send({"@type": "requestQrCodeAuthentication", "other_user_ids": []})
        elif kind == "authorizationStateWaitOtherDeviceConfirmation":
            # TDLib issues a new link about every 30 seconds until the phone confirms one.
            link = state.get("link")
            if link:
                emit_auth(
                    "qr_link",
                    url=str(link),
                    message="Scan the code with Telegram on your phone",
                )
                emit_status(self.account_id, "awaiting_auth")
        elif kind == "authorizationStateWaitCode":
            code = self.credentials.pop("code", None) or self.credentials.pop("verification_code", None)
            if code:
                assert self.td
                self.td.send({"@type": "checkAuthenticationCode", "code": str(code)})
            else:
                emit_auth("code", message="Enter the code Telegram sent you")
                emit_status(self.account_id, "awaiting_auth")
        elif kind == "authorizationStateWaitPassword":
            password = self.credentials.get("two_factor_password") or self.credentials.get("password")
            if password:
                assert self.td
                self.td.send({"@type": "checkAuthenticationPassword", "password": str(password)})
            else:
                emit_auth("password", message="Enter your Telegram two-step password")
                emit_status(self.account_id, "awaiting_auth")
        elif kind == "authorizationStateReady":
            self.ready = True
            emit_status(self.account_id, "connected")
            emit_event(self.account_id, "account.connected", {})
            assert self.td
            self.td.send({"@type": "getMe"})
            self.td.send(
                {
                    "@type": "loadChats",
                    "chat_list": {"@type": "chatListMain"},
                    "limit": 200,
                }
            )
            self.td.send(
                {
                    "@type": "getChats",
                    "chat_list": {"@type": "chatListMain"},
                    "limit": 200,
                }
            )
            emit_event(self.account_id, "history.sync.started", {})
            # The rest of the chat list, and the archive, load after the newest chats are read.
            for name in ("chatListMain", "chatListArchive"):
                self._load_chat_list(name)
            threading.Thread(target=self._finish_history_later, daemon=True).start()
        elif kind == "authorizationStateClosed":
            emit_status(self.account_id, "disconnected")

        if extra := state.get("@type"):
            log(CONNECTOR_ID, extra)

    def _finish_history_later(self) -> None:
        time.sleep(15)
        emit_event(self.account_id, "history.sync.completed", {})

    def submit(self, credentials: dict[str, Any]) -> None:
        self.credentials.update(credentials)
        if not self.td:
            return
        if credentials.get("phone"):
            self.td.send(
                {
                    "@type": "setAuthenticationPhoneNumber",
                    "phone_number": str(credentials["phone"]),
                }
            )
        if credentials.get("code") or credentials.get("verification_code"):
            self.td.send(
                {
                    "@type": "checkAuthenticationCode",
                    "code": str(credentials.get("code") or credentials.get("verification_code")),
                }
            )
        if credentials.get("two_factor_password") or (
            credentials.get("password") and not credentials.get("email")
        ):
            self.td.send(
                {
                    "@type": "checkAuthenticationPassword",
                    "password": str(
                        credentials.get("two_factor_password") or credentials.get("password")
                    ),
                }
            )
        if credentials.get("api_id") and credentials.get("api_hash"):
            # Parameters are sent from WaitTdlibParameters; nudge a dummy getAuthorizationState.
            self.td.send({"@type": "getAuthorizationState"})

    def _load_chat_list(self, name: str) -> None:
        self._backfill.task(
            [{"@type": "loadChats", "chat_list": {"@type": name}, "limit": 100, "@extra": {"chat_list": name}}]
        )

    def _request_chat(self, chat_id: int) -> None:
        assert self.td
        self.td.send({"@type": "getChat", "chat_id": chat_id})

    def _emit_chat(self, chat: dict[str, Any]) -> None:
        chat_id = chat.get("id")
        if chat_id is None:
            return
        title = chat.get("title") or str(chat_id)
        ctype = "direct"
        kind = (chat.get("type") or {}).get("@type")
        if kind == "chatTypeSupergroup" and (chat.get("type") or {}).get("is_channel"):
            ctype = "channel"
        elif kind in {"chatTypeBasicGroup", "chatTypeSupergroup"}:
            ctype = "group"
        last = chat.get("last_message") or {}
        self._chat_facts[int(chat_id)] = {"title": title, "conversation_type": ctype}
        payload: dict[str, Any] = {
            "remote_id": str(chat_id),
            "title": title,
            "conversation_type": ctype,
            **last_message_facts(last),
        }
        positions = [p for p in (chat.get("positions") or []) if isinstance(p, dict)]
        in_list = {
            (p.get("list") or {}).get("@type"): str(p.get("order") or "0") != "0" for p in positions
        }
        # A chat sits in the main list or the archive; folders only add to that.
        if "chatListArchive" in in_list or "chatListMain" in in_list:
            payload["archived"] = bool(in_list.get("chatListArchive")) and not in_list.get("chatListMain")
            payload["pinned"] = any(
                p.get("is_pinned") and str(p.get("order") or "0") != "0"
                for p in positions
                if (p.get("list") or {}).get("@type") in ("chatListMain", "chatListArchive")
            )
            self._pinned[int(chat_id)] = payload["pinned"]
        emit_event(self.account_id, "conversation.updated", payload)
        for p in positions:
            self._on_position(chat_id, p, announce=False)
        self._chats_emitted.add(int(chat_id))
        self._announce_chat_folders(int(chat_id))
        cid = int(chat_id)
        if isinstance(chat.get("photo"), dict):
            self._on_chat_photo(cid, chat["photo"])
        self._queue_history(cid, last)

    def _queue_history(self, chat_id: int, last: dict[str, Any]) -> None:
        """Put a chat in line for reading, unless it has nothing newer than was already read."""
        date = int(last.get("date") or 0)
        self._dates[chat_id] = max(date, self._dates.get(chat_id, 0))
        if chat_id in self._history_requested:
            self._backfill.bump(chat_id, date)
            return
        if last.get("id") and self._marks.get(chat_id, 0) >= int(last["id"]):
            self._current.add(chat_id)
            return
        self._current.discard(chat_id)
        self._history_requested.add(chat_id)
        self._backfill.history(chat_id, date)

    def _on_last_message(self, event: dict[str, Any]) -> None:
        chat_id = event.get("chat_id")
        if not chat_id:
            return
        cid = int(chat_id)
        if cid not in self._chats_emitted:
            self._request_chat(cid)
            return
        # The chat is known: report what changed without fetching the whole of it again.
        last = event.get("last_message") or {}
        if last:
            emit_event(
                self.account_id,
                "conversation.updated",
                {"remote_id": str(cid), **self._chat_facts.get(cid, {}), **last_message_facts(last)},
            )
            if cid not in self._current:
                self._queue_history(cid, last)
        for position in event.get("positions") or []:
            if isinstance(position, dict):
                self._on_position(cid, position)

    # ------------------------------------------------------------------ folders

    def _on_folders(self, event: dict[str, Any]) -> None:
        """The account's chat folders (names and order). Each one is then read for its chats."""
        folders = []
        for info in event.get("chat_folders") or []:
            if not isinstance(info, dict) or info.get("id") is None:
                continue
            icon = (info.get("icon") or {}).get("name") if isinstance(info.get("icon"), dict) else None
            folders.append({"id": str(info["id"]), "title": folder_title(info), "icon": icon})
        emit_event(self.account_id, "folders.updated", {"folders": folders})
        wanted = {int(f["id"]) for f in folders}
        for gone in set(self._folder_members) - wanted:
            for chat_id in self._folder_members.pop(gone):
                self._announce_chat_folders(chat_id)
        for fid in wanted:
            self._folder_members.setdefault(fid, set())
            self._read_folder(fid)

    def _read_folder(self, folder_id: int, step: str = "load", rounds: int = 1) -> None:
        """Ask TDLib for a folder's chats: load them from the server, then list what it has."""
        if not self.td:
            return
        tag = {"folder": folder_id, "step": step, "n": rounds}
        if step == "load":
            request = {"@type": "loadChats", "chat_list": folder_list(folder_id), "limit": 100, "@extra": tag}
        else:
            request = {"@type": "getChats", "chat_list": folder_list(folder_id), "limit": 10000, "@extra": tag}
        self._backfill.task([request])

    def _on_folder_reply(self, event: dict[str, Any], tag: dict[str, Any]) -> None:
        folder_id = int(tag["folder"])
        kind = event.get("@type")
        if tag.get("step") == "load":
            # `ok` means more chats were loaded; an error (404) means the folder is fully loaded.
            rounds = int(tag.get("n") or 1)
            if kind == "ok" and rounds < FOLDER_LOAD_ROUNDS:
                self._read_folder(folder_id, "load", rounds + 1)
            else:
                self._read_folder(folder_id, "list")
        elif kind == "chats":
            listed = [int(c) for c in event.get("chat_ids") or []]  # newest first
            ids = set(listed)
            before = self._folder_members.get(folder_id, set())
            self._folder_members[folder_id] = ids
            for chat_id in ids | before:
                if chat_id in self._chats_emitted:
                    self._announce_chat_folders(chat_id)

            def synced() -> None:
                emit_event(self.account_id, "folder.synced", {"folder_id": str(folder_id)})

            synced()
            # Chats not seen yet go out with their folders once fetched. A folder can name
            # thousands, so they are fetched a batch at a time.
            unknown = [c for c in listed if c not in self._chats_emitted]
            for start in range(0, len(unknown), FOLDER_BATCH):
                batch = unknown[start : start + FOLDER_BATCH]
                self._backfill.task([{"@type": "getChat", "chat_id": c} for c in batch])
            if unknown:
                self._backfill.task(synced)
        elif kind == "error":
            log(CONNECTOR_ID, f"folder {folder_id}: {event.get('message')}")

    def _on_position(self, chat_id: Any, position: dict[str, Any], announce: bool = True) -> None:
        chat_list = position.get("list") or {}
        if chat_id is not None and chat_list.get("@type") in ("chatListMain", "chatListArchive"):
            # The order changes with every message; only a pin or unpin needs the chat read again.
            cid = int(chat_id)
            pinned = bool(position.get("is_pinned")) and str(position.get("order") or "0") != "0"
            if announce and cid in self._pinned and self._pinned[cid] != pinned and str(position.get("order") or "0") != "0":
                self._pinned[cid] = pinned
                self._request_chat(cid)
        self._set_member(chat_id, chat_list, str(position.get("order") or "0") != "0", announce)

    def _set_member(self, chat_id: Any, chat_list: dict[str, Any], inside: bool, announce: bool = True) -> None:
        if chat_id is None or chat_list.get("@type") != "chatListFolder":
            return
        folder_id = int(chat_list.get("chat_folder_id"))
        members = self._folder_members.setdefault(folder_id, set())
        cid = int(chat_id)
        if inside == (cid in members):
            return
        members.add(cid) if inside else members.discard(cid)
        if announce:
            self._announce_chat_folders(cid)

    def _announce_chat_folders(self, chat_id: int) -> None:
        """Tell the app which folders a chat is in, once its row exists and only when it changed."""
        if chat_id not in self._chats_emitted:
            return
        ids = tuple(sorted(str(f) for f, members in self._folder_members.items() if chat_id in members))
        if self._folder_ids_sent.get(chat_id, ()) == ids:
            return
        self._folder_ids_sent[chat_id] = ids
        emit_event(self.account_id, "chat.folders", {"remote_id": str(chat_id), "folder_ids": list(ids)})

    def _request_history(self, chat_id: int, from_message_id: int) -> None:
        assert self.td
        self.td.send(history_request(chat_id, from_message_id))

    def _on_history_page(self, event: dict[str, Any], tag: dict[str, Any]) -> None:
        """TDLib answers with however many messages it has at hand, often just the newest one,
        so keep asking from the oldest message seen until a page brings nothing new."""
        msgs = [m for m in (event.get("messages") or []) if isinstance(m, dict)]
        chat_id = tag.get("history") or (msgs[0].get("chat_id") if msgs else None)
        if chat_id is None:
            return
        cid = int(chat_id)
        asked_from = int(tag.get("from") or 0)
        seen = self._history_seen.setdefault(cid, set())
        fresh = [m for m in msgs if m.get("id") not in seen]
        if not fresh:
            # Nothing older than what was asked from: the start of the chat. An answer to an
            # earlier, overlapping request says nothing about that.
            if seen and asked_from and asked_from <= min(seen):
                self._history_done.add(cid)
                self._finish_history(cid)
            elif not seen:
                self._finish_history(cid)
            return
        seen.update(m.get("id") for m in fresh)
        for msg in reversed(fresh):
            self._on_message(msg, history=True)
        self._history_count[cid] = self._history_count.get(cid, 0) + len(fresh)
        oldest = min(int(m.get("id") or 0) for m in msgs)
        # Reached what an earlier run already read: only the gap was missing.
        caught_up = cid not in self._urgent and oldest <= self._marks.get(cid, 0)
        if not oldest or caught_up or self._history_count[cid] >= self._history_cap.get(cid, HISTORY_CAP):
            self._finish_history(cid)
        elif cid in self._urgent:
            self._request_history(cid, oldest)
        else:
            self._backfill.history(cid, self._dates.get(cid, 0), oldest)

    def _finish_history(self, chat_id: int) -> None:
        self._urgent.discard(chat_id)
        self._current.add(chat_id)
        self._mark(chat_id, max(self._history_seen.get(chat_id) or [0]))

    def _mark(self, chat_id: int, message_id: int) -> None:
        if message_id > self._marks.get(chat_id, 0):
            self._marks[chat_id] = message_id
            self._marks_dirty = True

    def load_more_history(self, remote_id: str) -> None:
        """A chat was opened: read it now, ahead of the queue, or another stretch further back."""
        try:
            cid = int(remote_id)
        except (TypeError, ValueError):
            return
        with self._lock:
            if not self.td or cid in self._history_done:
                return
            seen = self._history_seen.get(cid)
            self._backfill.drop(cid)
            self._history_requested.add(cid)
            self._urgent.add(cid)
            self._history_cap[cid] = self._history_count.get(cid, 0) + HISTORY_MORE
            self._request_history(cid, min(seen) if seen else 0)

    # ---------------------------------------------------------------- pictures

    def _on_me(self, user: dict[str, Any]) -> None:
        """The logged-in user (reply to getMe): name for the account, picture for the rail."""
        self._on_user(user)
        name = full_name(user)
        usernames = (user.get("usernames") or {}).get("active_usernames") or []
        phone = user.get("phone_number")
        identity = name or (f"@{usernames[0]}" if usernames else None) or (f"+{phone}" if phone else None)
        emit_status(self.account_id, "connected", identity)
        photo = user.get("profile_photo")
        if isinstance(photo, dict):
            self._want_avatar("account", photo.get("small"))

    def _on_chat_photo(self, chat_id: int, photo: dict[str, Any]) -> None:
        """Fetch the pictures of the first chats; the rest wait until the app asks."""
        self._chat_photo[chat_id] = photo
        if chat_id in self._eager_avatars or len(self._eager_avatars) < EAGER_AVATARS:
            self._eager_avatars.add(chat_id)
            self._want_chat_avatar(chat_id, photo)

    def _on_user(self, user: dict[str, Any]) -> None:
        name = full_name(user)
        if user.get("id") is not None and name:
            self._user_names[int(user["id"])] = name

    def _sender_name(self, chat_id: int, sender: dict[str, Any]) -> Optional[str]:
        """Who wrote a message: a person, or a chat posting as itself in another one."""
        if sender.get("user_id"):
            return self._user_names.get(int(sender["user_id"]))
        other = sender.get("chat_id")
        if other and int(other) != chat_id:
            return self._chat_facts.get(int(other), {}).get("title")
        return None

    def _want_chat_avatar(self, chat_id: int, photo: dict[str, Any]) -> None:
        self._chat_photo[chat_id] = photo
        self._want_avatar(f"chat:{chat_id}", photo.get("small"))

    def _want_avatar(self, key: str, file: Any) -> None:
        """Send the picture for `key` as soon as it is on disk, downloading it first if needed."""
        if not isinstance(file, dict) or not self.td:
            return
        local = file.get("local") or {}
        if local.get("is_downloading_completed") and local.get("path"):
            self._emit_avatar_file(key, str(local["path"]))
            return
        file_id = file.get("id")
        if file_id is None:
            return
        waiting = self._avatar_wait.setdefault(int(file_id), [])
        if key in waiting:
            return
        waiting.append(key)
        self.td.send(
            {
                "@type": "downloadFile",
                "file_id": int(file_id),
                "priority": 1,
                "offset": 0,
                "limit": 0,
                "synchronous": False,
            }
        )

    def _on_file(self, file: dict[str, Any]) -> None:
        local = file.get("local") or {}
        file_id = file.get("id")
        if file_id is None or not (local.get("is_downloading_completed") and local.get("path")):
            return
        for key in self._avatar_wait.pop(int(file_id), []):
            self._emit_avatar_file(key, str(local["path"]))

    def _emit_avatar_file(self, key: str, path: str) -> None:
        try:
            raw = Path(path).read_bytes()
        except OSError:
            return
        if not raw:
            return
        data = data_url(raw)
        if key == "account":
            emit_event(self.account_id, "account.avatar", {"avatar_data": data})
        elif key.startswith("chat:"):
            emit_event(
                self.account_id,
                "avatar.updated",
                {"remote_id": key[len("chat:") :], "avatar_data": data},
            )

    def emit_avatar(self, remote_id: str) -> None:
        """Answer a request for one chat's picture."""
        try:
            chat_id = int(remote_id)
        except (TypeError, ValueError):
            return
        with self._lock:
            photo = self._chat_photo.get(chat_id)
            if photo:
                self._want_avatar(f"chat:{chat_id}", photo.get("small"))

    def _on_message(self, msg: dict[str, Any], history: bool = False) -> None:
        chat_id = msg.get("chat_id")
        if chat_id is None:
            return
        content = msg.get("content") or {}
        media = message_media(content)
        facts: dict[str, Any] = {}
        if media:
            facts = dict(media["facts"])
            thumb = self._save_thumbnail(chat_id, msg.get("id"), media["thumb"])
            if thumb:
                facts["thumbnail_path"] = thumb
            # The body is the caption; without one, the placeholder the app shows as media.
            kind = "audio" if facts["media_type"] == "ptt" else facts["media_type"]
            text = ((content.get("caption") or {}).get("text")) or f"[{kind}]"
        else:
            text = content_text(content)
        outgoing = bool(msg.get("is_outgoing"))
        timestamp = to_rfc3339(msg.get("date"))
        if not history:
            cid, date = int(chat_id), int(msg.get("date") or 0)
            self._dates[cid] = max(date, self._dates.get(cid, 0))
            self._backfill.bump(cid, date)
        sender_name = None if outgoing else self._sender_name(int(chat_id), msg.get("sender_id") or {})
        if sender_name:
            facts["sender_name"] = sender_name
        emit_event(
            self.account_id,
            "message.sent" if outgoing else "message.received",
            {
                "conversation_id": str(chat_id),
                "remote_id": str(chat_id),
                "history": history,
                "message": {
                    "id": str(msg.get("id")),
                    "sender_id": str(((msg.get("sender_id") or {}).get("user_id")) or chat_id),
                    "text": text,
                    "timestamp": timestamp,
                    "from_me": outgoing,
                    **facts,
                },
            },
        )
        # A message still being sent has a temporary id, so only incoming ones count.
        if not history and not outgoing and int(chat_id) in self._current:
            self._mark(int(chat_id), int(msg.get("id") or 0))

    # ------------------------------------------------------------------ media

    def _save_thumbnail(self, chat_id: Any, message_id: Any, data: Optional[str]) -> Optional[str]:
        """Store the tiny preview Telegram sends inside the message (no download needed)."""
        if not data:
            return None
        try:
            path = account_media_dir(self.account_id, "thumbs") / f"{chat_id}_{message_id}.jpg"
            if not path.is_file():
                path.write_bytes(base64.b64decode(data))
            return str(path)
        except (OSError, ValueError) as e:
            log(CONNECTOR_ID, f"thumbnail: {e}")
            return None

    def download_media(self, remote_id: str, message_id: str) -> None:
        """Fetch one message's file. The answer is always a `media.downloaded` event."""
        try:
            chat_id, mid = int(remote_id), int(message_id)
        except (TypeError, ValueError):
            self._media_done(remote_id, message_id, {"error": "invalid message id"})
            return
        if not self.td or not self.ready:
            self._media_done(remote_id, message_id, {"error": "Telegram is not connected"})
            return
        self.td.send(
            {
                "@type": "getMessage",
                "chat_id": chat_id,
                "message_id": mid,
                "@extra": {"media": [chat_id, mid]},
            }
        )

    def _on_media_reply(self, event: dict[str, Any], tag: dict[str, Any]) -> None:
        """First the message (to learn its current file), then the finished download."""
        chat_id, mid = tag["media"]
        kind = event.get("@type")
        if kind == "message":
            media = message_media(event.get("content") or {})
            if not media:
                self._media_done(chat_id, mid, {"error": "This message has no downloadable file"})
                return
            assert self.td
            self.td.send(
                {
                    "@type": "downloadFile",
                    "file_id": int(media["file"]["id"]),
                    "priority": 16,
                    "offset": 0,
                    "limit": 0,
                    "synchronous": True,
                    "@extra": {"media": [chat_id, mid], "facts": media["facts"]},
                }
            )
            return
        local = event.get("local") or {}
        if kind != "file" or not (local.get("is_downloading_completed") and local.get("path")):
            reason = event.get("message") if kind == "error" else None
            self._media_done(chat_id, mid, {"error": reason or "Telegram could not download this file"})
            return
        facts = tag.get("facts") or {}
        source = Path(str(local["path"]))
        media_type = facts.get("media_type") or "document"
        suffix = Path(str(facts.get("filename") or "")).suffix or source.suffix
        letters = "".join(c for c in suffix[1:] if c.isascii() and c.isalnum())[:10]
        ext = f".{letters}" if letters else DEFAULT_EXT.get(media_type, "")
        try:
            target = account_media_dir(self.account_id, "media") / f"{chat_id}_{mid}{ext}"
            part = target.with_name(target.name + ".part")
            shutil.copyfile(source, part)
            part.replace(target)
        except OSError as e:
            log(CONNECTOR_ID, f"media copy: {e}")
            self._media_done(chat_id, mid, {"error": "Could not save the file. Check free disk space."})
            return
        # The app's cache holds the file now; drop TDLib's copy so it is not stored twice.
        if self.td and event.get("id") is not None:
            self.td.send({"@type": "deleteFile", "file_id": int(event["id"])})
        self._media_done(
            chat_id,
            mid,
            {"media_type": media_type, "media_path": str(target), "filename": facts.get("filename")},
        )

    def _media_done(self, chat_id: Any, message_id: Any, result: dict[str, Any]) -> None:
        emit_event(
            self.account_id,
            "media.downloaded",
            {"conversation_id": str(chat_id), "message_id": str(message_id), **result},
        )

    def send_text(self, remote_id: str, text: str) -> None:
        if not self.td:
            emit_error("not connected")
            return
        try:
            chat_id = int(remote_id)
        except ValueError:
            emit_error(f"invalid telegram chat id: {remote_id}")
            return
        self.td.send(
            {
                "@type": "sendMessage",
                "chat_id": chat_id,
                "input_message_content": {
                    "@type": "inputMessageText",
                    "text": {"@type": "formattedText", "text": text},
                },
            }
        )
        send({"type": "ok", "request_id": None})

    def fetch_contact_profile(self, remote_id: str) -> None:
        profile = {
            "username": remote_id,
            "phone": None,
            "about": None,
            "business_name": None,
        }
        if self.td:
            try:
                chat_id = int(remote_id)
                self.td.send({"@type": "getChat", "chat_id": chat_id})
            except ValueError:
                pass
        send({"type": "contact_profile", "conversation_id": remote_id, "profile": profile})

    def start_call(self, remote_id: str, mode: str) -> None:
        if not self.td:
            emit_error("not connected")
            return
        try:
            chat_id = int(remote_id)
        except ValueError:
            emit_error(f"invalid telegram chat id: {remote_id}")
            return
        call_id = str(chat_id)
        self.td.send(
            {
                "@type": "createCall",
                "user_id": chat_id,
                "protocol": {
                    "@type": "callProtocol",
                    "udp_p2p": True,
                    "udp_reflector": True,
                    "min_layer": 65,
                    "max_layer": 92,
                    "library_versions": ["2.7.7"],
                },
                "is_video": mode == "video",
            }
        )
        emit_event(
            self.account_id,
            "call.ringing",
            {
                "call_id": call_id,
                "conversation_id": remote_id,
                "direction": "outbound",
                "mode": mode,
                "status": "ringing",
            },
        )

    def accept_call(self, call_id: str) -> None:
        if not self.td:
            return
        try:
            self.td.send({"@type": "acceptCall", "call_id": int(call_id)})
        except Exception as e:
            emit_event(self.account_id, "call.error", {"call_id": call_id, "message": str(e)})

    def reject_call(self, call_id: str) -> None:
        if not self.td:
            return
        try:
            self.td.send({"@type": "discardCall", "call_id": int(call_id), "is_disconnected": True, "duration": 0, "is_video": False, "connection_id": 0})
        except Exception:
            pass
        emit_event(self.account_id, "call.ended", {"call_id": call_id, "status": "rejected"})

    def hangup_call(self, call_id: str) -> None:
        if not self.td:
            return
        try:
            self.td.send({"@type": "discardCall", "call_id": int(call_id), "is_disconnected": True, "duration": 0, "is_video": False, "connection_id": 0})
        except Exception:
            pass
        emit_event(self.account_id, "call.ended", {"call_id": call_id, "status": "ended"})

    def shutdown(self) -> None:
        self.stop.set()
        with self._lock:
            if self._marks_dirty:
                self._save_marks()
        if self.td:
            self.td.send({"@type": "close"})


def main() -> None:
    sessions: dict[str, TelegramSession] = {}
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
                session = TelegramSession(account_id, creds(req))
                sessions[account_id] = session
                session.start()
            except Exception as e:
                log(CONNECTOR_ID, str(e))
                emit_error(str(e), account_id)
        elif rtype == "submit_auth":
            if session:
                session.submit(creds(req))
            else:
                emit_error("not connected", account_id)
        elif rtype == "sync_history":
            if session and session.ready and session.td:
                session.td.send(
                    {
                        "@type": "loadChats",
                        "chat_list": {"@type": "chatListMain"},
                        "limit": 200,
                    }
                )
                session.td.send(
                    {
                        "@type": "getChats",
                        "chat_list": {"@type": "chatListMain"},
                        "limit": 200,
                    }
                )
            send({"type": "ok", "request_id": None})
        elif rtype == "send_message":
            if not session:
                emit_error("not connected", account_id)
                continue
            session.send_text(req.get("conversation_id") or "", req.get("text") or "")
        elif rtype == "download_media":
            if session:
                session.download_media(req.get("conversation_id") or "", req.get("message_id") or "")
            else:
                emit_error("not connected", account_id)
        elif rtype == "mark_read":
            send({"type": "ok", "request_id": None})
        elif rtype == "fetch_contact_profile":
            if session:
                session.fetch_contact_profile(req.get("conversation_id") or "")
            else:
                emit_error("not connected", account_id)
        elif rtype == "sync_chat":
            if session:
                session.load_more_history(req.get("conversation_id") or "")
            send({"type": "ok", "request_id": None})
        elif rtype == "fetch_avatar":
            if session:
                session.emit_avatar(req.get("conversation_id") or "")
            send({"type": "ok", "request_id": None})
        elif rtype == "start_call":
            if session:
                session.start_call(req.get("conversation_id") or "", req.get("mode") or "audio")
            else:
                emit_error("not connected", account_id)
        elif rtype == "accept_call":
            if session:
                session.accept_call(req.get("call_id") or "")
        elif rtype == "reject_call":
            if session:
                session.reject_call(req.get("call_id") or "")
        elif rtype == "hangup_call":
            if session:
                session.hangup_call(req.get("call_id") or "")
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

    for old in sessions.values():  # the app closed our input without asking us to shut down
        old.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        emit_error(str(e))
        raise
