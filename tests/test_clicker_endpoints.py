"""Endpoints for the Mac app (Clicker): lesson context for quick replies, and a screenshot
sent with /api/ask. No live model calls; image bytes must never be stored."""

import base64
import hashlib
import json

from fakes import FakeClient
from test_api import H, client  # noqa: F401
from test_code_joe import env, project  # noqa: F401
from test_intake import decision, intake, store  # noqa: F401
from test_learner import lesson

from ezra.config import load_limits, load_routing
from ezra.contracts import LessonStatus
from ezra.gateway import Gateway
from ezra.intake import SYSTEM_PROMPT, Image, run_intake
from ezra.pricing import load_pricing
from ezra.store import Store

# Bytes whose base64 is long and distinctive, so a leak anywhere is easy to spot.
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8
PNG_B64 = base64.b64encode(PNG).decode()
PNG_SHA = hashlib.sha256(PNG).hexdigest()


def all_stored_text(db_path) -> str:
    """Every value in every table, as one string."""
    s = Store(db_path)
    try:
        tables = [r[0] for r in s.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        out = []
        for t in tables:
            for row in s.conn.execute(f'SELECT * FROM "{t}"').fetchall():
                out.extend(str(v) for v in tuple(row))
        return "\n".join(out)
    finally:
        s.close()


def assert_no_image_bytes(db_path):
    dump = all_stored_text(db_path)
    assert PNG_B64 not in dump and PNG_B64[:200] not in dump
    assert PNG_SHA in dump  # the hash is what's kept


# -- GET /api/lessons/context ------------------------------------------------------------


def _seed_lessons(tmp):
    s = Store(tmp / "ezra.db")
    try:
        a = lesson(text="Handle empty input explicitly before looping.",
                   trigger="a criterion mentions empty input")
        b = lesson(text="Prefer pathlib over os.path for file paths.",
                   trigger="the task reads or writes files")
        c = lesson(text="Retired lesson about files.", trigger="files are involved")
        s.save_lesson(a, "added")
        s.save_lesson(b, "added")
        s.save_lesson(c.model_copy(update={"status": LessonStatus.RETIRED}), "retired")
        return a, b, c
    finally:
        s.close()


def test_lessons_context_empty_store(client):  # noqa: F811
    c, _, _ = client
    r = c.get("/api/lessons/context")
    assert r.status_code == 200
    assert r.json() == {"lessons": [], "prompt_text": ""}


def test_lessons_context_ranks_by_keyword_overlap_and_skips_retired(client, env):  # noqa: F811
    c, _, _ = client
    a, b, retired = _seed_lessons(env[2])

    r = c.get("/api/lessons/context", params={"q": "How should I write the files?"}).json()
    assert [x["lesson_id"] for x in r["lessons"]] == [b.lesson_id]
    assert r["lessons"][0]["text"] == b.text
    assert r["prompt_text"] == f"When the task reads or writes files: {b.text}"

    # Empty q: every active lesson, retired ones never, one line per lesson.
    r = c.get("/api/lessons/context").json()
    ids = {x["lesson_id"] for x in r["lessons"]}
    assert ids == {a.lesson_id, b.lesson_id} and retired.lesson_id not in ids
    assert len(r["prompt_text"].splitlines()) == 2

    assert len(c.get("/api/lessons/context", params={"limit": 1}).json()["lessons"]) == 1
    assert c.get("/api/lessons/context", params={"q": "zebra"}).json() == \
        {"lessons": [], "prompt_text": ""}


def test_lessons_context_limit_is_checked(client):  # noqa: F811
    c, _, _ = client
    assert c.get("/api/lessons/context", params={"limit": 11}).status_code == 400
    assert c.get("/api/lessons/context", params={"limit": 0}).status_code == 400
    assert c.get("/api/lessons/context", params={"limit": "x"}).status_code == 422
    assert c.get("/api/lessons/context", params={"limit": 10}).status_code == 200


def test_lessons_context_records_no_use(client, env):  # noqa: F811
    c, _, _ = client
    _seed_lessons(env[2])
    before = c.get("/api/events").json()
    c.get("/api/lessons/context", params={"q": "files"})
    assert c.get("/api/events").json() == before


# -- POST /api/ask with a screenshot -----------------------------------------------------


def _ask(c, **body):
    return c.post("/api/ask", headers=H, json={"request": "What's on my screen?", **body})


def test_ask_with_a_screenshot_stores_only_its_hash(client, env):  # noqa: F811
    c, _, holder = client
    holder["scripts"] = {SYSTEM_PROMPT: [decision("direct")]}
    r = _ask(c, image_base64=PNG_B64, image_media_type="image/png")
    assert r.status_code == 200, r.text
    assert r.json()["route"] == "direct" and r.json()["answer"] == "4"

    events = [e for e in c.get("/api/events").json() if e["kind"] == "intake_image"]
    assert len(events) == 1
    assert PNG_SHA in json.dumps(events[0]) and str(len(PNG)) in json.dumps(events[0])
    assert_no_image_bytes(env[2] / "ezra.db")


def test_ask_rejects_bad_images(client):  # noqa: F811
    c, _, holder = client
    holder["scripts"] = {}  # any model call would fail the test
    assert _ask(c, image_base64=PNG_B64, image_media_type="image/bmp").status_code == 400
    assert _ask(c, image_base64=PNG_B64).status_code == 400
    assert _ask(c, image_media_type="image/png").status_code == 400
    assert _ask(c, image_base64="not base64!!", image_media_type="image/png").status_code == 400
    big = base64.b64encode(b"\0" * (5 * 1024 * 1024 + 1)).decode()
    assert _ask(c, image_base64=big, image_media_type="image/jpeg").status_code == 400


def test_ask_without_an_image_is_unchanged(client):  # noqa: F811
    c, _, holder = client
    holder["scripts"] = {SYSTEM_PROMPT: [decision("direct")]}
    r = _ask(c)
    assert r.status_code == 200 and r.json()["answer"] == "4"
    assert not [e for e in c.get("/api/events").json() if e["kind"] == "intake_image"]


# -- intake: the model sees the image; the store doesn't keep it ---------------------------


def test_intake_sends_the_image_to_the_model(store, git_repo):  # noqa: F811
    img = Image("image/png", PNG)
    fake = FakeClient([decision("direct")])
    gw = Gateway(store=store, routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=fake)
    run_intake(gw, "What's this?", project=git_repo, limits=load_limits(), image=img)
    content = fake.messages.stream_calls[0]["messages"][0]["content"]
    assert content[0] == {"type": "image", "source": {"type": "base64",
                                                      "media_type": "image/png",
                                                      "data": PNG_B64}}
    assert content[1]["type"] == "text" and "What's this?" in content[1]["text"]
    assert_no_image_bytes(_db(store))


def test_intake_repair_resends_the_image_and_still_stores_none(store, git_repo):  # noqa: F811
    fake = FakeClient([decision("direct", answer=""), decision("direct")])
    gw = Gateway(store=store, routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=fake)
    result = run_intake(gw, "What's this?", project=git_repo, limits=load_limits(),
                        image=Image("image/png", PNG))
    assert result.answer == "4" and len(fake.messages.stream_calls) == 2
    second = fake.messages.stream_calls[1]["messages"][0]["content"]
    assert second[0]["source"]["data"] == PNG_B64
    assert_no_image_bytes(_db(store))


def test_intake_without_an_image_sends_plain_text(store, git_repo):  # noqa: F811
    _, fake = intake(store, git_repo, [decision("direct")], "what's 2+2")
    assert isinstance(fake.messages.stream_calls[0]["messages"][0]["content"], str)


def _db(st):
    return st.conn.execute("PRAGMA database_list").fetchone()[2]


def test_code_route_with_an_image_saves_the_task_but_not_the_bytes(store, git_repo):  # noqa: F811
    from ezra import core
    fake = FakeClient([decision("code")])
    gw = Gateway(store=store, routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=fake)
    result = run_intake(gw, "Fix what's on screen", project=git_repo, limits=load_limits(),
                        image=Image("image/png", PNG))
    assert result.envelope is not None and store.get_task(result.request_id) is not None
    assert core.get_trace(store, result.request_id) is not None
    assert_no_image_bytes(_db(store))


def test_more_overlap_ranks_first(client, env):  # noqa: F811
    c, _, _ = client
    s = Store(env[2] / "ezra.db")
    try:
        one = lesson(text="Check the file exists.", trigger="a task opens a file")
        two = lesson(text="Write file paths with pathlib and check the file exists.",
                     trigger="paths are written")
        s.save_lesson(one, "added")
        s.save_lesson(two, "added")
    finally:
        s.close()
    r = c.get("/api/lessons/context", params={"q": "write paths to a file"}).json()
    assert [x["lesson_id"] for x in r["lessons"]] == [two.lesson_id, one.lesson_id]
