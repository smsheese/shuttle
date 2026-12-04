"""Unit tests for the Telegram connector (stdlib only)."""

from __future__ import annotations

import atexit
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TEST_DATA = tempfile.mkdtemp(prefix="shuttle-tg-tests-")
os.environ["SHUTTLE_DATA_DIR"] = _TEST_DATA
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)

CONNECTORS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CONNECTORS))

_spec = importlib.util.spec_from_file_location("telegram_connector", CONNECTORS / "telegram-connector.py")
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

import shuttle_ipc  # noqa: E402


class FakeTd:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send(self, obj: dict) -> None:
        self.sent.append(obj)


def make_session(credentials: dict) -> tuple["tg.TelegramSession", FakeTd]:
    session = tg.TelegramSession("acc-1", credentials)
    session.td = FakeTd()
    return session, session.td


def pump(session) -> None:
    """Let the background queue take its next step, past its short pause."""
    session._pump(time.monotonic() + 1)


def forget_read_marks() -> None:
    """Remove what an earlier test saved about which chats are already read."""
    make_session({})[0]._marks_path.unlink(missing_ok=True)


def asked(td) -> list[tuple[int, int]]:
    """(chat, from message) of every history request sent."""
    return [(r["chat_id"], r["from_message_id"]) for r in td.sent if r["@type"] == "getChatHistory"]


class QrLoginTests(unittest.TestCase):
    def run_auth(self, session, state):
        out: list[dict] = []
        with mock.patch.object(shuttle_ipc, "send", side_effect=out.append):
            session._on_auth(state)
        return out

    def test_no_phone_asks_telegram_for_a_qr_login(self):
        session, td = make_session({"api_id": "1", "api_hash": "x", "login_method": "qr"})
        out = self.run_auth(session, {"@type": "authorizationStateWaitPhoneNumber"})
        self.assertEqual(td.sent, [{"@type": "requestQrCodeAuthentication", "other_user_ids": []}])
        self.assertEqual([m for m in out if m.get("type") == "auth_required"], [])

    def test_the_login_link_is_passed_on_for_drawing(self):
        session, _ = make_session({})
        link = "tg://login?token=abc"
        out = self.run_auth(session, {"@type": "authorizationStateWaitOtherDeviceConfirmation", "link": link})
        auth = [m for m in out if m.get("type") == "auth_required"]
        self.assertEqual(len(auth), 1)
        self.assertEqual((auth[0]["method"], auth[0]["url"]), ("qr_link", link))
        self.assertIn("awaiting_auth", [m.get("status") for m in out if m.get("type") == "status"])

    def test_a_refreshed_link_replaces_the_old_one(self):
        session, _ = make_session({})
        for token in ("one", "two"):
            out = self.run_auth(
                session,
                {"@type": "authorizationStateWaitOtherDeviceConfirmation", "link": f"tg://login?token={token}"},
            )
            self.assertEqual(out[0]["url"], f"tg://login?token={token}")

    def test_phone_login_still_uses_the_phone_number(self):
        session, td = make_session({"login_method": "phone", "phone": "+15551234567"})
        self.run_auth(session, {"@type": "authorizationStateWaitPhoneNumber"})
        self.assertEqual(
            td.sent, [{"@type": "setAuthenticationPhoneNumber", "phone_number": "+15551234567"}]
        )

    def test_phone_login_without_a_number_asks_for_it(self):
        session, td = make_session({"login_method": "phone"})
        out = self.run_auth(session, {"@type": "authorizationStateWaitPhoneNumber"})
        self.assertEqual(td.sent, [])
        self.assertEqual([m["method"] for m in out if m.get("type") == "auth_required"], ["phone"])


def page(chat_id, ids):
    """A getChatHistory answer: newest first, like TDLib."""
    return {"@type": "messages", "messages": [{"id": i, "chat_id": chat_id, "date": 1700000000 + i, "content": {"@type": "messageText", "text": {"text": f"m{i}"}}} for i in sorted(ids, reverse=True)]}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        forget_read_marks()

    def feed(self, session, event):
        out: list[dict] = []
        with mock.patch.object(shuttle_ipc, "send", side_effect=out.append):
            session._handle(event)
        return out

    def reply(self, session, td, ids, request=None):
        """Answer a history request (the latest one by default)."""
        request = request or [r for r in td.sent if r["@type"] == "getChatHistory"][-1]
        out = self.feed(session, {**page(request["chat_id"], ids), "@extra": request["@extra"]})
        pump(session)
        return out

    def start(self, session, chat_id=7, newest=500):
        session._queue_history(chat_id, {"id": newest, "date": 1700000000 + newest})
        pump(session)

    def test_a_one_message_first_page_does_not_end_the_history(self):
        session, td = make_session({})
        self.start(session)
        out = self.reply(session, td, [500])
        self.assertEqual(len([m for m in out if m.get("event") == "message.received"]), 1)
        # TDLib often answers the first call with only the newest message: ask for older ones.
        self.assertEqual(asked(td), [(7, 0), (7, 500)])

    def test_paging_continues_until_a_page_brings_nothing_new(self):
        session, td = make_session({})
        self.start(session)
        self.reply(session, td, [500])
        self.reply(session, td, [500, 400, 300])
        self.assertEqual(asked(td), [(7, 0), (7, 500), (7, 300)])
        sent_before = len(td.sent)
        out = self.reply(session, td, [300])  # only what we already have: the start of the chat
        self.assertEqual([m for m in out if m.get("event")], [])
        self.assertEqual(len(td.sent), sent_before)

    def test_messages_are_not_sent_twice(self):
        session, _ = make_session({})
        first = self.feed(session, page(7, [500, 400]))
        again = self.feed(session, page(7, [500, 400]))
        self.assertEqual(len([m for m in first if m.get("event")]), 2)
        self.assertEqual(again, [])

    def test_media_messages_get_a_label_not_a_type_name(self):
        self.assertEqual(tg.content_text({"@type": "messagePhoto", "caption": {"text": "Beach"}}), "Photo: Beach")
        self.assertEqual(tg.content_text({"@type": "messageVoiceNote"}), "Voice message")
        self.assertEqual(tg.content_text({"@type": "messageText", "text": {"text": "hi"}}), "hi")

    def test_opening_a_chat_reads_further_back_until_the_start(self):
        session, td = make_session({})
        self.start(session, newest=1099)
        self.reply(session, td, list(range(1000, 1100)))  # one full page: stops at the cap
        self.assertEqual(asked(td), [(7, 0)])
        session.load_more_history("7")
        self.assertEqual(asked(td)[-1], (7, 1000))
        self.reply(session, td, [1000, 990])  # older messages arrive
        self.reply(session, td, [990])  # nothing older: the start of the chat
        td.sent.clear()
        session.load_more_history("7")
        self.assertEqual(td.sent, [])


def chat_with_last(chat_id, date, message_id=None, text="hello"):
    return {
        "@type": "chat",
        "id": chat_id,
        "title": f"c{chat_id}",
        "type": {"@type": "chatTypePrivate"},
        "last_message": {
            "id": message_id or date,
            "chat_id": chat_id,
            "date": date,
            "content": {"@type": "messageText", "text": {"text": text}},
        },
    }


class BackfillTests(unittest.TestCase):
    def setUp(self):
        forget_read_marks()
        self.session, self.td = make_session({})
        self.out: list[dict] = []

    def feed(self, event, session=None):
        with mock.patch.object(shuttle_ipc, "send", side_effect=self.out.append):
            (session or self.session)._handle(event)

    def answer(self, ids):
        request = [r for r in self.td.sent if r["@type"] == "getChatHistory"][-1]
        self.feed({**page(request["chat_id"], ids), "@extra": request["@extra"]})

    def test_the_chat_list_is_ordered_before_any_message_is_read(self):
        self.feed(chat_with_last(1, 1700000000, text="latest words"))
        [chat] = [m["payload"] for m in self.out if m.get("event") == "conversation.updated"]
        self.assertEqual(chat["preview"], "latest words")
        self.assertTrue(chat["last_message_at"].startswith("2023-11-14"))
        self.assertEqual(asked(self.td), [])  # listing a chat does not read it yet

    def test_newest_chats_are_read_first_one_request_at_a_time(self):
        for chat_id, date in ((1, 100), (2, 300), (3, 200)):
            self.feed(chat_with_last(chat_id, date))
        pump(self.session)
        pump(self.session)  # still unanswered: nothing more goes out
        self.assertEqual(asked(self.td), [(2, 0)])
        self.answer([300])
        pump(self.session)
        self.assertEqual(asked(self.td), [(2, 0), (2, 300)])  # finish it before older chats
        self.answer([300])
        pump(self.session)
        self.assertEqual(asked(self.td)[-1], (3, 0))

    def test_a_request_that_is_never_answered_does_not_stall_the_queue(self):
        self.feed(chat_with_last(1, 200))
        self.feed(chat_with_last(2, 100))
        pump(self.session)
        self.session._pump(time.monotonic() + tg.BACKGROUND_TIMEOUT + 1)
        self.assertEqual(asked(self.td), [(1, 0), (2, 0)])

    def test_the_rest_of_the_chat_list_loads_after_the_recent_chats(self):
        with mock.patch.object(tg, "RECENT_CHATS", 1):
            self.session._load_chat_list("chatListMain")
            self.feed(chat_with_last(1, 200))
            self.feed(chat_with_last(2, 100))
            pump(self.session)
            self.assertEqual(asked(self.td), [(1, 0)])
            self.answer([])
            pump(self.session)
            load = self.td.sent[-1]
            self.assertEqual((load["@type"], load["chat_list"]), ("loadChats", {"@type": "chatListMain"}))
            self.feed({"@type": "ok", "@extra": load["@extra"]})  # more chats exist: ask again
            pump(self.session)
            self.assertEqual(self.td.sent[-1]["@type"], "loadChats")
            self.feed({"@type": "error", "code": 404, "message": "Not Found", "@extra": self.td.sent[-1]["@extra"]})
            pump(self.session)
            self.assertEqual(asked(self.td)[-1], (2, 0))  # list complete: back to older chats

    def test_a_new_message_moves_a_waiting_chat_to_the_front(self):
        self.feed(chat_with_last(1, 300))
        self.feed(chat_with_last(2, 100))
        message = {"id": 900, "chat_id": 2, "date": 900, "content": {"@type": "messageText", "text": {"text": "x"}}}
        self.feed({"@type": "updateNewMessage", "message": message})
        pump(self.session)
        self.assertEqual(asked(self.td), [(2, 0)])

    def test_opening_a_waiting_chat_reads_it_ahead_of_the_queue(self):
        self.feed(chat_with_last(1, 300))
        self.feed(chat_with_last(2, 100))
        pump(self.session)
        self.session.load_more_history("2")
        self.assertEqual(asked(self.td), [(1, 0), (2, 0)])
        self.answer([100])
        self.assertEqual(asked(self.td)[-1], (2, 100))  # keeps going without waiting its turn

    def test_a_late_answer_to_an_older_request_does_not_end_the_history(self):
        self.feed(chat_with_last(1, 500))
        pump(self.session)
        self.answer([500, 400])
        self.feed({**page(1, [500, 400]), "@extra": {"history": 1, "from": 0}})
        self.assertNotIn(1, self.session._history_done)

    def test_a_restart_reads_only_what_is_new(self):
        self.feed(chat_with_last(1, 500))
        pump(self.session)
        self.answer([500, 400])
        pump(self.session)
        self.answer([400])
        self.session.shutdown()

        again, td = make_session({})
        self.td = td
        self.feed(chat_with_last(1, 500), again)  # unchanged: nothing to read
        pump(again)
        self.assertEqual(asked(td), [])
        newer, td = make_session({})
        self.feed(chat_with_last(1, 700), newer)
        pump(newer)
        request = td.sent[-1]
        self.feed({**page(1, [700, 600, 500]), "@extra": request["@extra"]}, newer)
        pump(newer)
        self.assertEqual(asked(td), [(1, 0)])  # reached what was already read: stop

    def test_a_new_last_message_does_not_fetch_a_known_chat_again(self):
        self.feed(chat_with_last(1, 100))
        self.td.sent.clear()
        self.out.clear()
        last = chat_with_last(1, 200, text="newer")["last_message"]
        self.feed({"@type": "updateChatLastMessage", "chat_id": 1, "last_message": last, "positions": []})
        self.assertEqual(self.td.sent, [])
        [chat] = [m["payload"] for m in self.out if m.get("event") == "conversation.updated"]
        self.assertEqual((chat["title"], chat["preview"]), ("c1", "newer"))
        self.assertNotIn("archived", chat)

    def test_only_the_first_pictures_are_fetched_unasked(self):
        photo = lambda n: {"small": {"id": n, "local": {"is_downloading_completed": False}}}
        with mock.patch.object(tg, "EAGER_AVATARS", 2):
            for chat_id in (1, 2, 3):
                self.session._on_chat_photo(chat_id, photo(chat_id))
        downloads = lambda: [r["file_id"] for r in self.td.sent if r["@type"] == "downloadFile"]
        self.assertEqual(downloads(), [1, 2])
        self.session.emit_avatar("3")  # its row is on screen
        self.assertEqual(downloads(), [1, 2, 3])


PHOTO = {
    "@type": "messagePhoto",
    "caption": {"text": "Beach"},
    "photo": {
        "minithumbnail": {"data": "aGk="},
        "sizes": [
            {"width": 90, "height": 60, "photo": {"id": 1}},
            {"width": 1280, "height": 853, "photo": {"id": 2, "size": 5000}},
        ],
    },
}


class MediaTests(unittest.TestCase):
    def events(self, run):
        out: list[dict] = []
        with mock.patch.object(shuttle_ipc, "send", side_effect=out.append):
            run()
        return [m["payload"] for m in out if m.get("type") == "event"]

    def test_a_photo_is_reported_as_media_with_its_caption(self):
        session, _ = make_session({})
        msg = {"id": 7, "chat_id": 5, "date": 1700000000, "content": PHOTO}
        [payload] = self.events(lambda: session._on_message(msg, history=True))
        message = payload["message"]
        self.assertEqual((message["text"], message["media_type"]), ("Beach", "image"))
        self.assertEqual(Path(message["thumbnail_path"]).read_bytes(), b"hi")

    def test_a_download_asks_for_the_largest_size_and_copies_it_into_the_cache(self):
        session, td = make_session({})
        session.ready = True
        session.download_media("5", "7")
        tag = td.sent[-1]["@extra"]
        session._handle({"@type": "message", "content": PHOTO, "@extra": tag})
        self.assertEqual(td.sent[-1]["file_id"], 2)
        source = Path(_TEST_DATA) / "tdlib-file.jpg"
        source.write_bytes(b"jpeg")
        done = {
            "@type": "file",
            "id": 2,
            "local": {"is_downloading_completed": True, "path": str(source)},
            "@extra": td.sent[-1]["@extra"],
        }
        [payload] = self.events(lambda: session._handle(done))
        self.assertEqual(Path(payload["media_path"]).read_bytes(), b"jpeg")
        self.assertIn("media_cache", payload["media_path"])
        self.assertEqual(payload["message_id"], "7")

    def test_a_failed_download_reports_an_error(self):
        session, _ = make_session({})
        reply = {"@type": "error", "message": "gone", "@extra": {"media": [5, 7]}}
        [payload] = self.events(lambda: session._handle(reply))
        self.assertEqual(payload["error"], "gone")


class SenderNameTests(unittest.TestCase):
    def setUp(self):
        forget_read_marks()
        self.session, _ = make_session({})
        self.out: list[dict] = []

    def feed(self, event):
        with mock.patch.object(shuttle_ipc, "send", side_effect=self.out.append):
            self.session._handle(event)

    def message(self, sender, outgoing=False, chat_id=-100):
        self.out.clear()
        content = {"@type": "messageText", "text": {"text": "hi"}}
        msg = {"id": 1, "chat_id": chat_id, "date": 1700000000, "content": content,
               "sender_id": sender, "is_outgoing": outgoing}
        self.feed({"@type": "updateNewMessage", "message": msg})
        [payload] = [m["payload"] for m in self.out if str(m.get("event")).startswith("message.")]
        return payload["message"].get("sender_name")

    def test_a_message_names_the_person_who_wrote_it(self):
        self.feed({"@type": "updateUser", "user": {"id": 42, "first_name": "Sam", "last_name": "Lee"}})
        self.assertEqual(self.message({"@type": "messageSenderUser", "user_id": 42}), "Sam Lee")
        self.assertIsNone(self.message({"@type": "messageSenderUser", "user_id": 42}, outgoing=True))
        self.assertIsNone(self.message({"@type": "messageSenderUser", "user_id": 7}))

    def test_a_channel_posting_as_itself_names_nobody_else(self):
        self.feed({"@type": "chat", "id": -5, "title": "News", "type": {"@type": "chatTypeSupergroup"}})
        self.assertEqual(self.message({"@type": "messageSenderChat", "chat_id": -5}), "News")
        self.assertIsNone(self.message({"@type": "messageSenderChat", "chat_id": -100}))


class AvatarTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tg-avatar-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "p.jpg")
        with open(self.path, "wb") as f:
            f.write(bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"photo")

    def run_with(self, session, fn):
        out: list[dict] = []
        with mock.patch.object(shuttle_ipc, "send", side_effect=out.append):
            fn()
        return out

    def test_a_downloaded_chat_picture_is_sent_right_away(self):
        session, td = make_session({})
        file = {"id": 9, "local": {"is_downloading_completed": True, "path": self.path}}
        out = self.run_with(session, lambda: session._want_chat_avatar(42, {"small": file}))
        ev = [m for m in out if m.get("event") == "avatar.updated"][0]["payload"]
        self.assertEqual(ev["remote_id"], "42")
        self.assertTrue(ev["avatar_data"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(td.sent, [])

    def test_a_missing_picture_is_downloaded_then_sent_when_it_lands(self):
        session, td = make_session({})
        pending = {"id": 9, "local": {"is_downloading_completed": False, "path": ""}}
        out = self.run_with(session, lambda: session._want_chat_avatar(42, {"small": pending}))
        self.assertEqual(out, [])
        self.assertEqual(td.sent[0]["@type"], "downloadFile")
        done = {"id": 9, "local": {"is_downloading_completed": True, "path": self.path}}
        out = self.run_with(session, lambda: session._handle({"@type": "updateFile", "file": done}))
        self.assertEqual([m["payload"]["remote_id"] for m in out if m.get("event") == "avatar.updated"], ["42"])

    def test_the_account_picture_and_name_come_from_getme(self):
        session, _ = make_session({})
        file = {"id": 3, "local": {"is_downloading_completed": True, "path": self.path}}
        user = {"@type": "user", "first_name": "Sam", "last_name": "Lee", "profile_photo": {"small": file}}
        out = self.run_with(session, lambda: session._handle(user))
        self.assertIn("account.avatar", [m.get("event") for m in out])
        status = [m for m in out if m.get("type") == "status"][0]
        self.assertEqual((status["status"], status["identity"]), ("connected", "Sam Lee"))


class ErrorTests(unittest.TestCase):
    def errors(self, session, event):
        out: list[dict] = []
        with mock.patch.object(shuttle_ipc, "send", side_effect=out.append):
            session._handle(event)
        return [m for m in out if m.get("type") == "error"]

    def test_a_login_error_is_reported_for_the_account(self):
        session, _ = make_session({})
        errors = self.errors(session, {"@type": "error", "message": "PHONE_CODE_INVALID"})
        self.assertEqual([(e["message"], e["account_id"]) for e in errors], [("PHONE_CODE_INVALID", "acc-1")])

    def test_a_failed_request_after_login_does_not_break_the_account(self):
        session, _ = make_session({})
        session.ready = True
        self.assertEqual(self.errors(session, {"@type": "error", "message": "Chat not found"}), [])


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.session, self.td = make_session({})
        self.out: list[dict] = []

    def feed(self, event):
        with mock.patch.object(shuttle_ipc, "send", side_effect=self.out.append):
            self.session._handle(event)

    def events(self, name):
        return [m["payload"] for m in self.out if m.get("event") == name]

    def folders_event(self, *names):
        return {
            "@type": "updateChatFolders",
            "chat_folders": [
                {"@type": "chatFolderInfo", "id": 10 + i, "name": {"text": {"text": n}}, "icon": {"name": "Work"}}
                for i, n in enumerate(names)
            ],
        }

    def chat(self, chat_id, positions=()):
        return {"@type": "chat", "id": chat_id, "title": f"c{chat_id}", "type": {"@type": "chatTypePrivate"}, "positions": list(positions)}

    def test_folders_are_reported_with_their_names(self):
        self.feed(self.folders_event("Work", "Family"))
        listed = self.events("folders.updated")[0]["folders"]
        self.assertEqual([(f["id"], f["title"]) for f in listed], [("10", "Work"), ("11", "Family")])

    def test_an_older_tdlib_name_string_is_accepted(self):
        self.feed({"@type": "updateChatFolders", "chat_folders": [{"id": 3, "name": "Old"}]})
        self.assertEqual(self.events("folders.updated")[0]["folders"][0]["title"], "Old")

    def test_a_folder_is_loaded_until_telegram_has_no_more_then_listed(self):
        self.feed(self.folders_event("Work"))
        pump(self.session)
        sent = [r for r in self.td.sent if r["@type"] == "loadChats"]
        self.assertEqual(len(sent), 1)
        self.td.sent.clear()
        self.feed({"@type": "ok", "@extra": sent[0]["@extra"]})  # more were loaded: ask again
        pump(self.session)
        self.assertEqual([r["@type"] for r in self.td.sent], ["loadChats"])
        again = self.td.sent.pop()
        self.feed({"@type": "error", "code": 404, "message": "Not Found", "@extra": again["@extra"]})
        pump(self.session)
        self.assertEqual([r["@type"] for r in self.td.sent], ["getChats"])

    def test_chats_in_a_folder_are_told_to_the_app_once_their_row_exists(self):
        self.feed(self.folders_event("Work"))
        self.session._backfill = tg.Backfill()  # drop the folder load queued by the line above
        self.feed({"@type": "chats", "chat_ids": [1, 2], "@extra": {"folder": 10, "step": "list", "n": 1}})
        pump(self.session)
        # Neither chat is known yet: they are fetched, and nothing is announced before the row.
        self.assertEqual([r["chat_id"] for r in self.td.sent if r["@type"] == "getChat"], [1, 2])
        self.assertEqual(self.events("chat.folders"), [])
        self.assertEqual(self.events("folder.synced"), [{"folder_id": "10"}])
        self.feed(self.chat(1))
        self.assertEqual(self.events("chat.folders"), [{"remote_id": "1", "folder_ids": ["10"]}])

    def test_a_chat_moving_between_folders_is_announced_once_each_time(self):
        self.feed(self.folders_event("Work", "Family"))
        self.feed(self.chat(5))
        self.out.clear()
        move = lambda fid, order: {"@type": "updateChatPosition", "chat_id": 5, "position": {"list": {"@type": "chatListFolder", "chat_folder_id": fid}, "order": order}}
        self.feed(move(10, "999"))
        self.feed(move(10, "1000"))  # order changes with every message: no news for the app
        self.feed(move(11, "5"))
        self.feed(move(10, "0"))
        self.assertEqual([e["folder_ids"] for e in self.events("chat.folders")], [["10"], ["10", "11"], ["11"]])

    def test_archived_chats_are_reported_as_archived(self):
        arch = {"list": {"@type": "chatListArchive"}, "order": "7"}
        main = {"list": {"@type": "chatListMain"}, "order": "0"}
        self.feed(self.chat(8, [arch, main]))
        self.assertTrue(self.events("conversation.updated")[0]["archived"])
        self.out.clear()
        self.feed(self.chat(9, [{"list": {"@type": "chatListMain"}, "order": "4"}]))
        self.assertFalse(self.events("conversation.updated")[0]["archived"])


class PinnedTests(unittest.TestCase):
    def setUp(self):
        self.session, self.td = make_session({})
        self.out: list[dict] = []

    def feed(self, event):
        with mock.patch.object(shuttle_ipc, "send", side_effect=self.out.append):
            self.session._handle(event)

    def chat(self, chat_id, pinned):
        pos = {"list": {"@type": "chatListMain"}, "order": "50", "is_pinned": pinned}
        return {"@type": "chat", "id": chat_id, "title": "t", "type": {"@type": "chatTypePrivate"}, "positions": [pos]}

    def pinned_flags(self):
        return [m["payload"]["pinned"] for m in self.out if m.get("event") == "conversation.updated"]

    def test_pinned_chats_are_reported_as_pinned(self):
        self.feed(self.chat(1, True))
        self.feed(self.chat(2, False))
        self.assertEqual(self.pinned_flags(), [True, False])

    def test_pinning_a_chat_reads_it_again_but_new_messages_do_not(self):
        self.feed(self.chat(1, False))
        self.td.sent.clear()
        move = lambda order, pinned: {"@type": "updateChatPosition", "chat_id": 1, "position": {"list": {"@type": "chatListMain"}, "order": order, "is_pinned": pinned}}
        self.feed(move("60", False))  # a new message moved the chat: nothing to do
        self.assertEqual(self.td.sent, [])
        self.feed(move("70", True))  # pinned
        self.assertEqual([r["@type"] for r in self.td.sent], ["getChat"])


if __name__ == "__main__":
    unittest.main()
