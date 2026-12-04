import importlib.util
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("instagram_connector", ROOT / "instagram-connector.py")
ig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ig)

CDN = "https://scontent.cdninstagram.com/v/file"


def item(**fields):
    base = dict(
        id="m1",
        item_type="text",
        text="",
        user_id="7",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    base.update(fields)
    return NS(**base)


def reel_media(**fields):
    base = dict(
        code="AbCdE12345",
        product_type="clips",
        media_type=2,
        resources=[],
        thumbnail_url=f"{CDN}.jpg",
        user=NS(username="someone"),
        caption_text="Brain vs heart",
    )
    base.update(fields)
    return NS(**base)


class ShareFactsTest(unittest.TestCase):
    def test_parsed_reel_is_a_playable_video(self):
        text, share = ig.message_fields(item(item_type="clip", clip=reel_media()))
        self.assertEqual(text, "https://www.instagram.com/reel/AbCdE12345/")
        self.assertEqual(share["media_type"], "video")
        self.assertEqual(share["kind"], "reel")
        self.assertEqual(share["author"], "someone")
        self.assertEqual(share["ref"], {"src": "code", "code": "AbCdE12345"})

    def test_xma_share_is_read_from_its_permalink(self):
        xma = NS(
            video_url="https://www.instagram.com/reel/AbCdE12345/?id=1_2",
            title="A title",
            header_title_text="someone",
            preview_url=f"{CDN}.jpg",
        )
        text, share = ig.message_fields(item(item_type="xma_clip", xma_share=xma))
        self.assertEqual(text, "https://www.instagram.com/reel/AbCdE12345/")
        self.assertEqual((share["media_type"], share["author"]), ("video", "someone"))

    def test_direct_voice_message(self):
        media = NS(video_url=None, audio_url=f"{CDN}.m4a", thumbnail_url=None)
        text, share = ig.message_fields(item(item_type="voice_media", media=media))
        self.assertEqual((text, share["media_type"], share["thumb_url"]), ("", "audio", ""))

    def test_disappearing_media_is_never_fetched(self):
        media = NS(video_url=f"{CDN}.mp4", audio_url=None, thumbnail_url=None)
        text, share = ig.message_fields(item(item_type="raven_media", media=media))
        self.assertIsNone(share)
        self.assertEqual(text, ig.DISAPPEARING_TEXT)

    def test_plain_text_stays_plain(self):
        self.assertEqual(ig.message_fields(item(text="hello")), ("hello", None))


class StoryTest(unittest.TestCase):
    def reel(self, now):
        picture = {"image_versions2": {"candidates": [{"url": f"{CDN}.jpg", "width": 480}]}}
        return {
            "user": {"pk": 7, "username": "someone", "full_name": "Some One"},
            "items": [
                {"pk": "12", "taken_at": now - 10, "expiring_at": now + 100, **picture},
                {
                    "pk": "11",
                    "taken_at": now - 20,
                    "expiring_at": now + 100,
                    "video_versions": [
                        {"url": f"{CDN}-big.mp4", "width": 1080},
                        {"url": f"{CDN}-small.mp4", "width": 720},
                    ],
                    **picture,
                },
                {"pk": "10", "taken_at": now - 90000, "expiring_at": now - 1, **picture},
            ],
        }

    def test_live_posts_oldest_first(self):
        now = time.time()
        entry = ig.story_entry(self.reel(now), "99", now)
        self.assertEqual([p["id"] for p in entry["posts"]], ["11", "12"])
        self.assertEqual(entry["posts"][0]["media_type"], "video")
        self.assertTrue(entry["posts"][0]["url"].endswith("-small.mp4"))
        self.assertFalse(entry["from_me"])

    def test_nothing_live_means_no_entry(self):
        now = time.time()
        self.assertIsNone(ig.story_entry(self.reel(now), "7", now + 1000))


class MediaHostTest(unittest.TestCase):
    def test_only_instagram_cdns(self):
        self.assertTrue(ig._allowed_media_url(f"{CDN}.jpg"))
        for bad in (
            "http://scontent.cdninstagram.com/a.jpg",
            "https://cdninstagram.com.evil.test/a.jpg",
            "https://evilfbcdn.net/a.jpg",
            "file:///etc/passwd",
        ):
            self.assertFalse(ig._allowed_media_url(bad), bad)


class DownloadTest(unittest.TestCase):
    def test_message_facts_then_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"SHUTTLE_DATA_DIR": tmp, "SHUTTLE_FILES_ROOT": str(Path(tmp) / "cache")}
            events = []
            with mock.patch.dict("os.environ", env), mock.patch.object(
                ig, "emit_event", lambda _a, name, payload: events.append((name, payload))
            ):
                session = ig.InstagramSession("acc", {})
                session.client = NS(user_id="99")
                session._emit_item("t1", item(item_type="clip", clip=reel_media()), history=True)
                message = events[-1][1]["message"]
                self.assertEqual(message["media_type"], "video")
                self.assertEqual(message["share_kind"], "reel")
                session._save_refs()

                def fake_fetch(url, folder, stem, media_type, limit):
                    path = folder / f"{stem}.mp4"
                    path.write_bytes(b"x")
                    return path

                # A new session still knows how to fetch an already reported message.
                again = ig.InstagramSession("acc", {})
                with mock.patch.object(ig, "fetch_file", fake_fetch), mock.patch.object(
                    again, "_resolve_media", lambda *_: ("video", f"{CDN}.mp4")
                ):
                    again._download_media("t1", "m1")
                name, payload = events[-1]
                self.assertEqual(name, "media.downloaded")
                self.assertEqual(payload["media_type"], "video")
                self.assertTrue(Path(payload["media_path"]).is_file())

                again._download_media("t1", "unknown")
                self.assertIn("error", events[-1][1])


class ChatPictureTest(unittest.TestCase):
    def test_only_direct_chats_use_the_other_persons_picture(self):
        user = NS(profile_pic_url=f"{CDN}.jpg")
        self.assertEqual(ig.chat_picture_url(NS(is_group=False, users=[user])), f"{CDN}.jpg")
        self.assertEqual(ig.chat_picture_url(NS(is_group=True, users=[user])), "")
        self.assertEqual(ig.chat_picture_url(NS(is_group=False, users=[])), "")

    def test_picture_is_sent_once_and_again_on_request(self):
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            picture = Path(tmp) / "face.jpg"
            picture.write_bytes(b"\xff\xd8face")
            with mock.patch.object(ig, "account_dir", lambda *_: Path(tmp)), mock.patch.object(
                ig, "cached_image", lambda *_: str(picture)
            ), mock.patch.object(ig, "emit_event", lambda _a, name, payload: events.append((name, payload))):
                session = ig.InstagramSession("acc", {})
                session._want_picture("t1", f"{CDN}.jpg?sig=1")
                session._want_picture("t1", f"{CDN}.jpg?sig=2")
                self.assertEqual(session._thumbs.qsize(), 1)
                _, _, tid, mid, url = session._thumbs.get()
                self.assertEqual(mid, "")
                session._publish_picture(tid, url)
                name, payload = events[-1]
                self.assertEqual(name, "avatar.updated")
                self.assertEqual(payload["remote_id"], "t1")
                self.assertTrue(payload["avatar_data"].startswith("data:image/jpeg;base64,"))
                session.fetch_avatar("t1")
                self.assertEqual(session._thumbs.qsize(), 1)


class SocialTest(unittest.TestCase):
    RAW = {
        "id": "55_7",
        "play_count": 1000,
        "like_count": 10,
        "comment_count": 2,
        "has_liked": False,
        "caption": {"text": "Brain vs heart"},
        "user": {"full_name": "Some One"},
    }

    def test_missing_numbers_are_left_out(self):
        facts = ig.social_facts(self.RAW, time.time())
        self.assertEqual((facts["views"], facts["likes"], facts["comments"]), (1000, 10, 2))
        for absent in ("saves", "shares", "reposts"):
            self.assertNotIn(absent, facts)
        hidden = ig.social_facts({**self.RAW, "like_and_view_counts_disabled": True}, time.time())
        # Whatever Instagram still sends is shown, marked as hidden by the author.
        self.assertEqual((hidden["likes"], hidden["counts_hidden"]), (10, True))

    def session(self, tmp):
        with mock.patch.dict("os.environ", {"SHUTTLE_DATA_DIR": tmp}):
            session = ig.InstagramSession("acc", {})
        calls = []

        def call(name):
            return lambda *a, **kw: calls.append((name, a, kw)) or True

        session.client = NS(
            media_like=call("like"),
            media_save=call("save"),
            direct_media_share=call("share"),
            media_comment=call("comment"),
        )
        session._refs["m1"] = {"src": "code", "code": "AbCdE12345"}
        session._raw_info = lambda _ref: self.RAW
        return session, calls

    def test_like_then_unlike(self):
        with tempfile.TemporaryDirectory() as tmp:
            session, calls = self.session(tmp)
            facts = session._social_op("m1", {"kind": "like", "on": True})["social"]
            self.assertEqual((facts["liked"], facts["likes"]), (True, 11))
            facts = session._social_op("m1", {"kind": "like", "on": False})["social"]
            self.assertEqual((facts["liked"], facts["likes"]), (False, 10))
            self.assertEqual([c[2]["revert"] for c in calls], [False, True])

    def test_save_into_a_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            session, calls = self.session(tmp)
            facts = session._social_op("m1", {"kind": "save", "on": True, "collection": "42"})["social"]
            self.assertEqual((facts["saved"], facts["collections"]), (True, ["42"]))
            self.assertEqual(calls[-1][2], {"collection_pk": 42, "revert": False})
            facts = session._social_op("m1", {"kind": "save", "on": False})["social"]
            self.assertEqual((facts["saved"], facts["collections"]), (False, []))

    def test_collections_comments_and_replies(self):
        with tempfile.TemporaryDirectory() as tmp:
            session, calls = self.session(tmp)
            answers = {
                "collections/list/": {"items": [
                    {"collection_id": "42", "collection_name": "Health", "collection_type": "MEDIA"},
                    {"collection_id": "ALL", "collection_name": "All", "collection_type": "AUTO"},
                ]},
                "media/55_7/comments/": {
                    "comments": [{"pk": 9, "text": "hi", "child_comment_count": 3}],
                    "next_min_id": "abc", "has_more_headload_comments": True,
                },
                "media/55_7/comments/9/inline_child_comments/": {
                    "child_comments": [{"pk": 10, "text": "yo"}],
                },
            }
            session._get = lambda path, _params: answers[path]
            found = session._social_op("m1", {"kind": "collections"})["collections"]
            self.assertEqual(found, [{"id": "42", "name": "Health"}])
            page = session._social_op("m1", {"kind": "comments"})
            self.assertEqual((page["comments"][0]["replies"], page["next"]), (3, "min_id:abc"))
            page = session._social_op("m1", {"kind": "replies", "comment_id": "9"})
            self.assertEqual((page["comments"][0]["text"], page["next"]), ("yo", ""))
            session._social_op("m1", {"kind": "comment", "text": "@x ok", "reply_to": "9"})
            self.assertEqual(calls[-1][2], {"replied_to_comment_id": 9})
            for op in ({"kind": "replies", "comment_id": "../x"},
                       {"kind": "comment", "text": "a", "reply_to": "x"},
                       {"kind": "save", "on": True, "collection": "x"}):
                with self.assertRaises(ValueError):
                    session._social_op("m1", op)

    def test_bad_requests_never_reach_instagram(self):
        with tempfile.TemporaryDirectory() as tmp:
            session, calls = self.session(tmp)
            for op in ({"kind": "comment", "text": "  "}, {"kind": "share", "to": []},
                       {"kind": "share", "to": ["abc"]}, {"kind": "nonsense"}):
                with self.assertRaises(ValueError):
                    session._social_op("m1", op)
            with self.assertRaises(ValueError):
                session._social_op("unknown", {"kind": "like", "on": True})
            self.assertEqual(calls, [])


class LoginRequired(Exception):
    pass


class SessionTest(unittest.TestCase):
    def check(self, account_info):
        statuses = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            "os.environ", {"SHUTTLE_DATA_DIR": tmp}
        ), mock.patch.object(ig, "emit_status", lambda _a, status, *_: statuses.append(status)):
            session = ig.InstagramSession("acc", {"fresh_login": True, "code": "123456"})
            self.assertTrue(session.fresh)
            self.assertNotIn("code", session.credentials)
            session.client = NS(account_info=account_info)
            return session.check_session(LoginRequired()), statuses

    def test_dead_session_is_marked_signed_out(self):
        def refused():
            raise LoginRequired()

        self.assertEqual(self.check(refused), (True, ["awaiting_auth"]))

    def test_a_refused_inbox_is_retried_ever_less_often(self):
        self.assertEqual([ig.refused_wait(n) // 60 for n in (1, 2, 3, 4, 5, 99)], [5, 10, 20, 40, 60, 60])

    def test_a_logout_reason_signs_out_without_asking_again(self):
        error = LoginRequired()
        error.logout_reason = 8
        statuses = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            "os.environ", {"SHUTTLE_DATA_DIR": tmp}
        ), mock.patch.object(ig, "emit_status", lambda _a, status, *_: statuses.append(status)):
            session = ig.InstagramSession("acc", {})
            session.client = NS(account_info=lambda: self.fail("no further request"))
            self.assertTrue(session.check_session(error))
            self.assertTrue(session.stop.is_set())
        self.assertEqual(statuses, ["awaiting_auth"])

    def test_one_blocked_request_keeps_the_account(self):
        self.assertEqual(self.check(lambda: NS()), (False, []))


if __name__ == "__main__":
    unittest.main()
