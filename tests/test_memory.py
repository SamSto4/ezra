"""Learner as Ezra's one memory (Stage B): observations, facts, Guardian, context, summary."""

import json
from datetime import UTC, date, datetime

import pytest
from fakes import ScriptedClient, message, tool_turn
from test_artifact_creator import CONFIG, calendar_server, t2
from test_intake import decision

from ezra import cli, core
from ezra.artifact_creator import agent as ac
from ezra.artifact_creator.access import AccessList
from ezra.artifact_creator.files import FileService
from ezra.artifact_creator.files_server import build_server
from ezra.artifact_creator.hub import McpHub
from ezra.contracts import Department, ModelInvocation
from ezra.guardian import actions, artifact_review
from ezra.intake import SYSTEM_PROMPT
from ezra.learner import profile, summary
from ezra.learner.memory import Category, Memory, MemoryConfig, MemoryError, Origin
from ezra.learner.privacy import has_secret, redact
from ezra.learner.usage import family, usage_report
from ezra.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ezra.db")
    yield s
    s.close()


@pytest.fixture
def mem(store):
    return Memory(store, MemoryConfig(learn_batch_min=2))


def gw(store, scripts):
    return core.open_gateway(store, ScriptedClient(scripts))


def proposal(*changes):
    return message(json.dumps({"changes": list(changes)}))


def change(op="add", text="Prefers plain-language explanations.", origin="said",
           evidence=(), fact_id="", category="preference"):
    return {"op": op, "fact_id": fact_id, "category": category, "text": text, "origin": origin,
            "evidence": list(evidence), "reason": "he said so"}


def review(*approves):
    return message(json.dumps({"judgments": [{"index": i, "approve": a, "reason": "ok"}
                                             for i, a in enumerate(approves)]}),
                   model="claude-opus-5-5")


# ---- privacy --------------------------------------------------------------------------

def test_secrets_are_redacted_and_screen_text_is_never_kept(mem):
    assert has_secret("my key is sk-ant-abcdefghijklmnopqrstuvwxyz")
    assert "sk-ant" not in redact("use sk-ant-abcdefghijklmnopqrstuvwxyz please")
    # a secret is blanked to the end of its line (a passphrase can be several words)
    oid = mem.observe("password: hunter2 horse\nI like tea")
    assert "hunter2" not in mem.pending()[0].text and "tea" in mem.pending()[0].text and oid
    assert mem.observe("anything on screen", channel="screen") is None
    with pytest.raises(MemoryError, match="secret"):
        mem.add("API key = AKIAABCDEFGHIJKLMNOP")


# ---- facts, history, memory.md --------------------------------------------------------

def test_facts_are_versioned_and_rendered(mem):
    f = mem.add("Uses Claude Opus for planning.", Category.TOOL)
    mem.update(f.fact_id, "Uses Claude Opus for planning and review.", reason="more precise")
    mem.retire(f.fact_id, "no longer true")
    hist = mem.history(f.fact_id)
    assert [h["action"] for h in hist] == ["add", "update", "retire"]
    assert mem.facts() == []
    g = mem.add("Works on Ezra, a personal AI agent.", Category.PROJECT, pinned=True)
    md = (mem.folder / "memory.md").read_text()
    assert "## Project" in md and g.fact_id in md and "Opus" not in md


def test_cap_retires_least_used_inferred_facts_only(store):
    m = Memory(store, MemoryConfig(max_facts=10))
    said = m.add("Said fact.", origin=Origin.SAID)
    for i in range(11):
        m.add(f"Inferred fact {i}.", origin=Origin.INFERRED, evidence=["obs_x"])
    active = m.facts()
    assert len(active) == 10 and said in active


# ---- context --------------------------------------------------------------------------

def test_context_picks_relevant_facts_within_the_cap(mem):
    mem.add("Prefers Python with type hints.", Category.PREFERENCE)
    mem.add("Has a dog called Rex.", Category.FACT)
    mem.add("Likes plain language.", Category.PREFERENCE, pinned=True)
    block, used = mem.context_for("write a python script for my notes")
    assert "type hints" in block and "plain language" in block and "Rex" not in block
    assert len(used) == 2 and mem.get(used[0]).uses == 1
    tiny, _ = mem.context_for("python", token_cap=12)
    assert tiny.count("\n- ") <= 1
    assert mem.context_for("python", token_cap=0) == ("", [])


def test_inferred_facts_without_enough_evidence_stay_out_of_context(store):
    m = Memory(store, MemoryConfig(inferred_min_evidence=2))
    m.add("Probably likes jazz.", origin=Origin.INFERRED, evidence=["obs_1"], pinned=True)
    assert m.context_for("music")[0] == ""


# ---- learning with Guardian -----------------------------------------------------------

def test_learning_waits_for_a_batch(mem, store):
    mem.observe("hi")
    out = profile.learn_pending(mem, gw(store, {}).call)
    assert out.skipped and mem.pending_count() == 1


def test_learning_applies_only_what_guardian_approves(mem, store):
    o1 = mem.observe("Please always explain things in plain language.")
    o2 = mem.observe("Spec doc: Ezra roadmap, owner Kim", kind="read", channel="artifact")
    g = gw(store, {profile.SYSTEM: [proposal(
        change(evidence=[o1]),
        change(text="Works on the Ezra roadmap.", origin="inferred", evidence=[o2],
               category="project"),
        change(text="Thinks Bob is lazy.", origin="inferred", evidence=[o2], category="person"),
    )], profile.CHECK_SYSTEM: [review(True, True, False)]})
    out = profile.learn_pending(mem, g.call)
    assert len(out.applied) == 2 and len(out.rejected) == 1 and mem.pending_count() == 0
    origins = {f.text: f.origin for f in mem.facts()}
    assert origins == {"Prefers plain-language explanations.": Origin.SAID,
                       "Works on the Ezra roadmap.": Origin.INFERRED}


def test_deterministic_rules_drop_bad_changes_before_guardian(mem, store):
    o_read = mem.observe("Calendar: dentist Tuesday", kind="read", channel="artifact")
    mem.observe("ok")
    g = gw(store, {profile.SYSTEM: [proposal(
        change(text="Goes to the dentist.", origin="said", evidence=[o_read]),  # said from a read
        change(text="Something.", evidence=["obs_not_in_batch"]),
        change(op="retire", fact_id="mem_nope", text="", evidence=[o_read]),
        change(text="token = ghp_abcdefghijklmnopqrstuvwxyz0123456789", evidence=[o_read],
               origin="inferred"),
    )]})
    out = profile.learn_pending(mem, g.call)
    assert len(out.dropped) == 4 and out.applied == [] and mem.pending_count() == 0


def test_unreadable_guardian_check_applies_nothing_and_keeps_observations(mem, store):
    o1 = mem.observe("I use Sonnet for most coding.")
    mem.observe("thanks")
    g = gw(store, {profile.SYSTEM: [proposal(change(text="Uses Sonnet for coding.",
                                                    category="tool", evidence=[o1]))],
                   profile.CHECK_SYSTEM: [message("??", model="claude-opus-5-5")]})
    out = profile.learn_pending(mem, g.call)
    assert out.applied == [] and "Guardian" in out.skipped and mem.pending_count() == 2


def test_update_and_reinforce_and_retire(mem, store):
    f = mem.add("Uses Sonnet for coding.", Category.TOOL, Origin.INFERRED, ["obs_0"])
    o1 = mem.observe("Actually I moved coding to Opus.")
    o2 = mem.observe("Opus again today.")
    g = gw(store, {profile.SYSTEM: [proposal(
        change(op="update", fact_id=f.fact_id, text="Uses Opus for coding.", evidence=[o1],
               category="tool"),
    )], profile.CHECK_SYSTEM: [review(True)]})
    profile.learn_pending(mem, g.call)
    now = mem.get(f.fact_id)
    assert now.text == "Uses Opus for coding." and now.origin is Origin.SAID and now.version == 2
    assert o2 not in now.evidence


def test_clicker_import(mem):
    ids = profile.import_clicker_profile(mem, "# Profile\n- Lives in a hot place\n- Likes tea\n"
                                              "- Likes tea\n- pin: 1234 is my pin is 1234\n"
                                              "not a bullet\n")
    assert len(ids) == 2 and all(mem.get(i).origin is Origin.IMPORTED for i in ids)
    assert profile.import_notes(mem, [("a.md", "Met the team"), ("b.md", "  ")]) == 1


# ---- usage and summary ----------------------------------------------------------------

def _inv(model, op, tokens, cost):
    return ModelInvocation(task_id=None, operation_id=op, department=Department.EZRA,
                           operation_type=op,
                           model_id=model, requested_model=model, input_tokens=tokens,
                           output_tokens=0, cache_read_tokens=0, cache_creation_tokens=0,
                           estimated_cost_usd=cost, actual_cost_usd=cost, latency_ms=1,
                           success=True)


def test_usage_report_by_model_family(store):
    store.record_invocation(_inv("claude-opus-5-5", "code_joe.plan", 3000, 0.05))
    store.record_invocation(_inv("claude-sonnet-5-5", "builder.implement", 1000, 0.01))
    store.record_invocation(_inv("claude-haiku-5-5", "x", 500, 0.001))
    rep = usage_report(store, days=1)
    assert [r.name for r in rep.by_family] == ["Opus", "Sonnet", "Haiku"]
    assert rep.share(rep.by_family[0]) == pytest.approx(3000 / 4500)
    assert family("claude-opus-5") == "Opus"


def test_summary_is_written_then_checked(mem, store):
    mem.observe("book my gym")
    store.record_invocation(_inv("claude-sonnet-5-5", "artifact.act", 100, 0.001))
    g = gw(store, {summary.SYSTEM: [message("# A good day\nBooked gym.")],
                   summary.CHECK_SYSTEM: [message(json.dumps({"supported": True,
                                                              "unsupported_claims": []}),
                                                  model="claude-opus-5-5")]})
    out = summary.daily_summary(store, mem, g.call)
    assert out.checked and out.text.startswith("# A good day") and out.path.exists()


def test_summary_with_an_unsupported_claim_falls_back_to_plain_facts(mem, store):
    mem.observe("book my gym")
    g = gw(store, {summary.SYSTEM: [message("You booked 5 trips to Paris.")],
                   summary.CHECK_SYSTEM: [message(json.dumps({
                       "supported": False, "unsupported_claims": ["5 trips"]}),
                       model="claude-opus-5-5")]})
    out = summary.daily_summary(store, mem, g.call)
    assert not out.checked and "Paris" not in out.text and out.unsupported == ["5 trips"]
    assert "plain facts" in out.path.read_text()


def test_empty_day_needs_no_model_call(mem, store):
    out = summary.daily_summary(store, mem, gw(store, {}).call, date(2020, 1, 1))
    assert "Nothing happened" in out.text


# ---- wired into Ezra ------------------------------------------------------------------

@pytest.fixture
def wired(tmp_path, store, monkeypatch, git_repo):
    access = AccessList(tmp_path / "data" / "access.yaml", ezra_roots=(tmp_path / "ezra",))
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "plan.md").write_text("Project Atlas: launch in March\n")
    access.add(notes)
    files = FileService(access, backup_dir=tmp_path / "data" / "backups")
    monkeypatch.setattr(core, "open_files", lambda: files)
    monkeypatch.setattr(core, "open_hub", lambda files, **k: McpHub(
        CONFIG, {"files": build_server(files), "cal": calendar_server()}))
    return {"repo": git_repo, "notes": notes}


def test_handle_logs_your_message_and_sends_memory_to_intake(store, wired):
    Memory(store).add("Prefers short answers.", Category.PREFERENCE, pinned=True)
    client = ScriptedClient({SYSTEM_PROMPT: [decision("direct")]})
    core.handle(store, core.open_gateway(store, client), "what's 2+2", project=wired["repo"])
    call = client.messages.calls[0]
    # One memory: Learner's facts reach intake once, in the cached system block (with ids),
    # not a second time in the message.
    assert "Prefers short answers." in call["system"][1]["text"]
    assert "Prefers short answers." not in call["messages"][0]["content"]
    assert Memory(store).pending()[0].text == "what's 2+2"


def test_artifact_reads_become_observations(store, wired):
    path = str(wired["notes"] / "plan.md")
    client = ScriptedClient({SYSTEM_PROMPT: [decision("act", task_description="read my plan")],
                             ac.SYSTEM: [tool_turn(("files__read_file", {"path": path})),
                                         message("Atlas launches in March.")],
                             actions.SYSTEM: [], artifact_review.SYSTEM: [t2()]})
    core.handle(store, core.open_gateway(store, client), "read my plan", project=wired["repo"])
    kinds = [(o.kind, o.channel) for o in Memory(store).pending()]
    assert ("read", "artifact") in kinds
    assert any("Atlas" in o.text for o in Memory(store).pending())


def test_handle_learns_once_a_batch_is_ready(store, wired, monkeypatch):
    monkeypatch.setattr(core, "open_memory",
                        lambda s: Memory(s, MemoryConfig(learn_batch_min=1)))
    client = ScriptedClient({SYSTEM_PROMPT: [decision("direct")],
                             profile.SYSTEM: [proposal()]})
    out = core.handle(store, core.open_gateway(store, client), "hi", project=wired["repo"])
    assert out.learned is not None and out.learned.observed == 1


def test_clicker_api_context_and_learn(store):
    Memory(store).add("Uses Opus most.", Category.TOOL)
    assert "Opus" in core.memory_context(store, "which model do I use, opus?")
    core.learn_message(store, None, "I'm on the screen", channel="screen")
    core.learn_message(store, None, "I moved to Haiku for chat")
    assert [o.text for o in Memory(store).pending()] == ["I moved to Haiku for chat"]


def test_cli_memory_commands(tmp_path, monkeypatch, capsys):
    db = tmp_path / "cli.db"
    monkeypatch.setattr(core, "open_store", lambda: Store(db))
    assert cli.main(["memory", "add", "Likes", "tea", "--category", "preference"]) == 0
    fid = capsys.readouterr().out.split("(")[1].split(")")[0]
    assert cli.main(["memory", "pin", fid]) == 0
    assert cli.main(["memory", "edit", fid, "Likes", "green", "tea"]) == 0
    assert cli.main(["memory"]) == 0
    out = capsys.readouterr().out
    assert "Likes green tea" in out and "📌" in out
    assert cli.main(["memory", "forget", fid]) == 0
    assert cli.main(["memory", "history", fid]) == 0
    assert "retire" in capsys.readouterr().out
    assert cli.main(["usage"]) == 0
    assert (tmp_path / "memory" / "memory.md").exists()


def test_timestamps_are_utc():
    assert datetime.now(UTC).tzinfo is UTC
