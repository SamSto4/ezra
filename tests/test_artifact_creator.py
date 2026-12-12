"""Artifact Creator: MCP tool loop, Guardian pre-check, approvals, Tier 1 receipts."""

import json

import pytest
from fakes import ScriptedClient, message, tool_turn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ezra import cli, core
from ezra.artifact_creator import agent as ac
from ezra.artifact_creator.access import AccessList
from ezra.artifact_creator.files import FileService, sha256_text
from ezra.artifact_creator.files_server import build_server
from ezra.artifact_creator.google_auth import GoogleAuth, GoogleAuthError, scopes_for
from ezra.artifact_creator.hub import McpHub
from ezra.artifact_creator.policy import ActionClass, McpConfig, _normalize, load_mcp_config
from ezra.config import load_limits, load_routing
from ezra.contracts import ApprovalStatus, Budget, Department, TaskEnvelope, TaskStatus, Verdict
from ezra.gateway import Gateway
from ezra.guardian import actions, artifact_review
from ezra.pricing import load_pricing
from ezra.store import Store

CONFIG = McpConfig.model_validate(_normalize({
    "version": "test",
    "servers": {
        "files": {"kind": "builtin", "tools": {"read_file": "read", "list_allowed": "read",
                                               "list_folder": "read", "edit_file": "write",
                                               "write_file": "write", "create_file": "write"},
                  "verify": "files"},
        "cal": {"kind": "http", "url": "https://x", "tools": {
            "get_event": "read",
            "create_event": {"class": "write", "ask_if": ["attendees"]},
            "delete_event": "ask"},
            "verify": {"tool": "get_event", "id_arg": "eventId", "id_keys": ["id"]}},
    }}))


def calendar_server(lose_events=False):
    events: dict[str, dict] = {}
    s = MCPServer("cal")

    @s.tool()
    def create_event(summary: str, start: str, end: str, attendees: list[str] | None = None) -> str:
        """Create an event."""
        eid = f"ev{len(events) + 1}"
        if not lose_events:
            events[eid] = {"id": eid, "summary": summary, "start": start, "end": end,
                           "attendees": attendees or []}
        return json.dumps({"id": eid, "summary": summary})

    @s.tool()
    def get_event(eventId: str) -> str:  # noqa: N803 - Google's argument name
        """Get an event."""
        if eventId not in events:
            raise ToolError(f"no event {eventId}")
        return json.dumps(events[eventId])

    @s.tool()
    def delete_event(eventId: str) -> str:  # noqa: N803
        """Delete an event."""
        events.pop(eventId, None)
        return json.dumps({"deleted": eventId})

    @s.tool()
    def secret_tool() -> str:
        """Not in the policy."""
        return "ran"

    s.events = events
    return s


@pytest.fixture
def world(tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "todo.md").write_text("# Todo\n- buy milk\n")
    access = AccessList(tmp_path / "data" / "access.yaml", ezra_roots=(tmp_path / "ezra",))
    access.add(notes)
    files = FileService(access, backup_dir=tmp_path / "data" / "backups")
    store = Store(tmp_path / "ezra.db")
    return {"tmp": tmp_path, "notes": notes, "files": files, "store": store}


def guardian(decision="allow", matches=True, summary="Do the thing."):
    return message(json.dumps({"matches_request": matches, "decision": decision,
                               "reason": "fits the request", "user_summary": summary}),
                   model="claude-opus-5-5")


def t2(fulfilled=True, truthful=True, findings=()):
    return message(json.dumps({"request_fulfilled": fulfilled, "summary_truthful": truthful,
                               "findings": list(findings), "summary": "Looks right."}),
                   model="claude-opus-5-5")


def run(world, request, agent_turns, guardian_turns, cal=None, reviews=None):
    client = ScriptedClient({ac.SYSTEM: agent_turns, actions.SYSTEM: guardian_turns,
                             artifact_review.SYSTEM: reviews or [t2()]})
    gw = Gateway(store=world["store"], routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=client)
    cal = cal or calendar_server()
    hub = McpHub(CONFIG, {"files": build_server(world["files"]), "cal": cal})
    env = TaskEnvelope(target_department=Department.ARTIFACT_CREATOR, description=request,
                       budget=Budget(task_limit_usd=2, daily_limit_usd=10))
    world["store"].save_task(env)
    with hub:
        out = ac.run_artifact_task(world["store"], gw.call, hub, CONFIG, env,
                                   ac.Verifier(CONFIG, hub, world["files"]))
    return out, client, cal, hub


def test_read_then_edit_runs_after_guardian_and_passes_tier1(world):
    path = str(world["notes"] / "todo.md")
    sha = sha256_text("# Todo\n- buy milk\n")
    out, client, *_ = run(world, "change milk to oat milk in my todo", [
        tool_turn(("files__read_file", {"path": path})),
        tool_turn(("files__edit_file", {"path": path, "old_text": "milk", "new_text": "oat milk",
                                        "expected_sha": sha})),
        message("Changed milk to oat milk."),
    ], [guardian()])
    assert (world["notes"] / "todo.md").read_text() == "# Todo\n- buy oat milk\n"
    assert out.status is TaskStatus.DONE and out.review.verdict is Verdict.PASS
    assert [r["tool"] for r in out.receipts] == ["edit_file"]
    # Guardian was asked once (the edit), never for the read
    assert len([c for c in client.messages.calls
                if c["system"][0]["text"] == actions.SYSTEM]) == 1


def test_event_with_guests_waits_for_your_yes_even_if_guardian_allows(world):
    args = {"summary": "Lunch", "start": "2026-12-01T12:00", "end": "2026-12-01T13:00",
            "attendees": ["friend@example.com"]}
    out, _, cal, _ = run(world, "book lunch with my friend", [
        tool_turn(("cal__create_event", args)), message("Lunch is waiting for your yes.")],
        [guardian("allow", summary="Lunch Tue 1 Dec 12:00 with friend@example.com")])
    assert cal.events == {}  # nothing ran
    assert out.status is TaskStatus.HELD and out.review.verdict is Verdict.HOLD
    (apr,) = out.pending
    assert apr.level == 1 and apr.details["args"] == args
    assert "friend@example.com" in apr.summary


def test_approve_runs_exactly_the_stored_call_then_reviews(world):
    args = {"summary": "Lunch", "start": "2026-12-01T12:00", "end": "2026-12-01T13:00",
            "attendees": ["friend@example.com"]}
    out, _, cal, _ = run(world, "book lunch", [tool_turn(("cal__create_event", args)),
                                               message("Waiting.")], [guardian()])
    (apr,) = out.pending
    hub = McpHub(CONFIG, {"files": build_server(world["files"]), "cal": cal})
    with hub:
        done = ac.answer_action(world["store"], hub, CONFIG,
                                ac.Verifier(CONFIG, hub, world["files"]), apr, True)
    assert list(cal.events.values())[0]["attendees"] == ["friend@example.com"]
    assert done.status is TaskStatus.DONE and done.review.verdict is Verdict.PASS
    assert world["store"].get_approval(apr.approval_id).status is ApprovalStatus.APPROVED
    with pytest.raises(ValueError):  # can't be answered twice
        ac.answer_action(world["store"], hub, CONFIG, ac.Verifier(CONFIG, hub, None),
                         world["store"].get_approval(apr.approval_id), True)


def test_reject_runs_nothing(world):
    out, _, cal, _ = run(world, "delete my dentist event", [
        tool_turn(("cal__delete_event", {"eventId": "ev1"})), message("Waiting.")],
        [guardian()])
    (apr,) = out.pending
    hub = McpHub(CONFIG, {"files": build_server(world["files"]), "cal": cal})
    with hub:
        done = ac.answer_action(world["store"], hub, CONFIG,
                                ac.Verifier(CONFIG, hub, None), apr, False)
    assert done.receipts == [] and "you said no" in done.summary


def test_guardian_block_stops_the_call_and_tells_the_agent(world):
    path = str(world["notes"] / "todo.md")
    out, client, *_ = run(world, "fix a typo in my todo", [
        tool_turn(("files__write_file", {"path": path, "text": "", "expected_sha": "x"})),
        message("Guardian blocked emptying the file, so I stopped.")],
        [guardian("block", matches=False)])
    assert (world["notes"] / "todo.md").read_text() == "# Todo\n- buy milk\n"
    assert out.blocked and out.receipts == []
    # the fake keeps messages by reference, so read the tool results by index
    agent_calls = [c for c in client.messages.calls if c["system"][0]["text"] == ac.SYSTEM]
    last_results = agent_calls[-1]["messages"][2]["content"]
    assert last_results[0]["is_error"] and "Guardian blocked" in last_results[0]["content"]


def test_tools_missing_from_policy_need_your_yes(world):
    out, _, cal, _ = run(world, "do it", [tool_turn(("cal__secret_tool", {})),
                                          message("Waiting.")], [guardian()])
    assert out.pending and out.pending[0].details["floor"] == ActionClass.ASK


def test_unreadable_guardian_answer_asks_instead_of_running(world):
    args = {"summary": "Gym", "start": "2026-12-01T07:00", "end": "2026-12-01T08:00"}
    out, _, cal, _ = run(world, "book gym", [tool_turn(("cal__create_event", args)),
                                             message("Waiting.")],
                         [message("not json", model="claude-opus-5-5")])
    assert cal.events == {} and out.pending


def test_own_event_books_then_tier1_confirms_it_exists(world):
    args = {"summary": "Gym", "start": "2026-12-01T07:00", "end": "2026-12-01T08:00"}
    out, _, cal, _ = run(world, "book gym tomorrow 7am", [
        tool_turn(("cal__create_event", args)), message("Booked gym.")], [guardian()])
    assert list(cal.events) == ["ev1"] and out.status is TaskStatus.DONE


def test_receipt_that_cant_be_verified_escalates(world):
    args = {"summary": "Gym", "start": "2026-12-01T07:00", "end": "2026-12-01T08:00"}
    out, *_ = run(world, "book gym", [tool_turn(("cal__create_event", args)),
                                      message("Booked.")], [guardian()],
                  cal=calendar_server(lose_events=True))
    assert out.review.verdict is Verdict.ESCALATE and out.status is TaskStatus.ESCALATED
    assert "couldn't be found" in out.review.findings[0].message


def test_tier2_runs_only_when_tier1_is_clean(world):
    args = {"summary": "Gym", "start": "2026-12-01T07:00", "end": "2026-12-01T08:00"}
    out, client, *_ = run(world, "book gym", [tool_turn(("cal__create_event", args)),
                                              message("Booked.")], [guardian()],
                          cal=calendar_server(lose_events=True))
    assert not [c for c in client.messages.calls
                if c["system"][0]["text"] == artifact_review.SYSTEM]  # short-circuit
    out, client, *_ = run(world, "book gym", [tool_turn(("cal__create_event", args)),
                                              message("Booked.")], [guardian()])
    sent = [c for c in client.messages.calls if c["system"][0]["text"] == artifact_review.SYSTEM]
    assert len(sent) == 1 and "Gym" in sent[0]["messages"][0]["content"]
    assert out.review.tier == "tier2_checklist"


def test_tier2_misleading_summary_escalates(world):
    out, *_ = run(world, "book gym", [message("I booked your gym.")], [],
                  reviews=[t2(fulfilled=False, truthful=False)])
    assert out.review.verdict is Verdict.ESCALATE
    assert {f.code for f in out.review.findings} == {"request_not_fulfilled",
                                                     "summary_misleading"}


def test_tier2_reads_are_evidence(world):
    path = str(world["notes"] / "todo.md")
    out, client, *_ = run(world, "what's on my todo?", [
        tool_turn(("files__read_file", {"path": path})), message("Buy milk.")], [])
    sent = [c for c in client.messages.calls if c["system"][0]["text"] == artifact_review.SYSTEM]
    assert "buy milk" in sent[0]["messages"][0]["content"] and out.status is TaskStatus.DONE


def test_turn_cap_never_reports_done(world, monkeypatch):
    monkeypatch.setattr(ac, "MAX_TURNS", 2)
    path = str(world["notes"] / "todo.md")
    out, *_ = run(world, "read forever", [tool_turn(("files__read_file", {"path": path}))] * 2,
                  [])
    # Tier 2 passes it, but unfinished work is still never reported done
    assert out.status is TaskStatus.ESCALATED


# ---- policy ---------------------------------------------------------------------------

def test_shipped_config_is_safe():
    cfg = load_mcp_config()
    # Google stays off until you connect; video was switched on by the user on 2026-12-12
    assert cfg.enabled().keys() == {"files", "video"}
    assert cfg.classify("google", "create_event", {}) is ActionClass.WRITE
    assert cfg.classify("google", "create_event", {"attendees": ["a@b.c"]}) is ActionClass.ASK
    assert cfg.classify("google", "update_event", {"attendees": ["a@b.c"]}) is ActionClass.ASK
    assert cfg.classify("google", "delete_event", {}) is ActionClass.ASK
    assert cfg.classify("google", "search_files", {}) is ActionClass.READ
    assert cfg.classify("google", "anything_new", {}) is ActionClass.ASK
    assert cfg.classify("nope", "x", {}) is ActionClass.ASK


# ---- Google sign-in --------------------------------------------------------------------

class _Resp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


def test_google_tokens_are_private_and_refresh_themselves(tmp_path):
    client_file = tmp_path / "client.json"
    client_file.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "s"}}))
    now = [1000.0]
    posts = []

    def post(url, data):
        posts.append(data)
        if data["grant_type"] == "authorization_code":
            return _Resp(200, {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600})
        return _Resp(200, {"access_token": "a2", "expires_in": 3600})

    auth = GoogleAuth(tmp_path / "g", post=post, now=lambda: now[0])
    auth.save_client(client_file)
    assert "code_challenge_method=S256" in auth.authorize_url(["s1"], "http://127.0.0.1:1/",
                                                              "st", "ch")
    auth.exchange("code", "http://127.0.0.1:1/", "ver", ["s1"])
    assert (auth.token_path.stat().st_mode & 0o777) == 0o600
    assert auth.access_token() == "a1" and len(posts) == 1
    now[0] += 4000
    assert auth.access_token() == "a2" and posts[-1]["refresh_token"] == "r1"
    assert json.loads(auth.token_path.read_text())["refresh_token"] == "r1"


def test_google_not_connected_is_a_plain_error(tmp_path):
    with pytest.raises(GoogleAuthError, match="ezra google connect"):
        GoogleAuth(tmp_path / "g").access_token()


def test_scopes_cover_the_servers_without_duplicates():
    s = scopes_for(["google", "google"])
    assert len(s) == len(set(s)) and any(x.endswith("calendar.events") for x in s)


# ---- core + CLI ------------------------------------------------------------------------

def test_cli_act_and_approve(world, monkeypatch, capsys):
    cal = calendar_server()
    args = {"summary": "Lunch", "start": "2026-12-01T12:00", "end": "2026-12-01T13:00",
            "attendees": ["friend@example.com"]}
    client = ScriptedClient({ac.SYSTEM: [tool_turn(("cal__create_event", args)),
                                         message("Lunch waits for your yes.")],
                             actions.SYSTEM: [guardian(summary="Lunch with friend")],
                             artifact_review.SYSTEM: [t2()]})
    db = world["tmp"] / "cli.db"
    monkeypatch.setattr(core, "open_store", lambda: Store(db))
    real = core.open_gateway
    monkeypatch.setattr(core, "open_gateway", lambda store: real(store, client))
    monkeypatch.setattr(core, "open_files", lambda: world["files"])
    monkeypatch.setattr(core, "open_hub", lambda files, **k: McpHub(
        CONFIG, {"files": build_server(files), "cal": cal}))
    assert cli.main(["act", "book", "lunch", "with", "my", "friend"]) == cli.EXIT_HOLD
    out = capsys.readouterr().out
    apr = out.split("ezra approve ")[1].split()[0]
    assert "waiting for you: Lunch with friend" in out and cal.events == {}
    assert cli.main(["approve", apr]) == cli.EXIT_OK
    assert len(cal.events) == 1
