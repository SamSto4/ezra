"""ezra-video: a thin MCP front over watch_safe.py (fake script, no network, no watch-skill)."""

import json
import textwrap

import anyio
import pytest
from mcp.client.client import Client

from ezra.artifact_creator.policy import ActionClass, load_mcp_config
from ezra.artifact_creator.video_server import VideoError, VideoService, build_server

FAKE = textwrap.dedent('''
    import json, sys
    a = sys.argv[1:]
    if a[0] == "fetch":
        if "bad" in a[1]:
            sys.stderr.write("refused: only https YouTube links are allowed\\n"); sys.exit(1)
        print(json.dumps({"id": "abcdefghijk", "title": "T", "words": 5}))
        print("saved: /x/transcript.txt")
    elif a[0] == "show":
        off, lim = int(a[a.index("--offset") + 1]), int(a[a.index("--limit") + 1])
        t = "0123456789" * 3
        print(t[off:off + lim])
        if off + lim < len(t):
            print(f"\\n[... more: next --offset {off + lim} of {len(t)} chars]")
    elif a[0] == "search":
        print("abcdefghijk @01:00: ...hit...")
    elif a[0] == "list":
        pass
''')


@pytest.fixture
def svc(tmp_path):
    script = tmp_path / "watch_safe.py"
    script.write_text(FAKE)
    return VideoService(script)


def call(service, name, args):
    async def go():
        async with Client(build_server(service)) as c:
            return await c.call_tool(name, args)
    res = anyio.run(go)
    return res.is_error, res.content[0].text


def test_fetch_returns_metadata(svc):
    err, text = call(svc, "fetch_video", {"url": "https://youtu.be/abcdefghijk"})
    assert not err
    meta = json.loads(text)
    assert meta["id"] == "abcdefghijk" and "saved" in meta["note"]


def test_a_refusal_comes_back_as_a_plain_tool_error(svc):
    err, text = call(svc, "fetch_video", {"url": "bad"})
    assert err and "refused" in text


def test_show_pages_and_reports_next_offset(svc):
    err, text = call(svc, "show_transcript", {"video_id": "abcdefghijk", "offset": 0, "limit": 10})
    page = json.loads(text)
    assert not err and page["text"].strip() == "0123456789" and page["next_offset"] == 10
    _, text = call(svc, "show_transcript", {"video_id": "abcdefghijk", "offset": 20, "limit": 50})
    assert json.loads(text)["next_offset"] is None


def test_show_clamps_the_page_size(svc):
    assert svc.show("abcdefghijk", -5, 10**9)["offset"] == 0


def test_search_and_empty_list(svc):
    assert "hit" in call(svc, "search_transcripts", {"term": "x"})[1]
    assert call(svc, "list_videos", {})[1] == "no videos saved yet"


def test_missing_script_is_a_clear_error(tmp_path):
    with pytest.raises(VideoError, match="not found"):
        VideoService(tmp_path / "nope.py").list()


def test_child_gets_no_secrets(tmp_path, monkeypatch):
    script = tmp_path / "env.py"
    script.write_text("import os, json; print(json.dumps(sorted(os.environ)))")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    out = VideoService(script)._run()
    assert "ANTHROPIC_API_KEY" not in out and "PATH" in out


def test_video_tools_are_all_read():
    cfg = load_mcp_config()
    assert "video" in cfg.servers  # enabled by the user on 2026-12-12
    for tool in ("fetch_video", "show_transcript", "search_transcripts", "list_videos"):
        assert cfg.classify("video", tool, {}) is ActionClass.READ
    assert cfg.classify("video", "anything_else", {}) is ActionClass.ASK


def test_policy_lists_exactly_the_tools_the_server_has(svc):
    async def names():
        async with Client(build_server(svc)) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert anyio.run(names) == set(load_mcp_config().servers["video"].tools)
