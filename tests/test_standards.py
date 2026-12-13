"""The user's Standards reaching the worker prompts (Phase 1, step 2). No network."""

import pytest
from fakes import FakeClient

from ezra.config import StandardsConfig, load_limits, load_routing, load_standards_config
from ezra.contracts import Department, ModelInvocation
from ezra.gateway import Gateway
from ezra.pricing import load_pricing
from ezra.standards import (
    HEADER,
    StandardsProvider,
    load_standards,
    parse_standard,
    render,
    select_standards,
)
from ezra.store import Store


def std_file(sid, title="T", severity="major", status="draft", scope="global",
             applies="[all]", project="null", req="Do the thing. Then more."):
    head = [f"id: {sid}", f'title: "{title}"', f"status: {status}", f"scope: {scope}",
            f"applies_to: {applies}", f"project: {project}", f"severity: {severity}"]
    return "---\n" + "\n".join(head) + f"\n---\n\n## Requirement\n{req}\n\n## Rationale\nBecause.\n"


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "standards"
    (d / "global").mkdir(parents=True)
    (d / "global" / "STD-G-001.md").write_text(std_file("STD-G-001", severity="critical"))
    (d / "global" / "STD-G-002.md").write_text(std_file("STD-G-002", applies="[builder]"))
    (d / "global" / "STD-G-003.md").write_text(std_file("STD-G-003", status="deprecated"))
    (d / "global" / "STD-G-004.md").write_text(std_file("STD-G-004", applies="[guardian]"))
    (d / "CHANGELOG.md").write_text("| not a standard |")
    (d / "NOTES.md").write_text("no frontmatter")
    return d


CFG = StandardsConfig()


def test_parse_reads_the_requirement_and_rejects_non_standards():
    s = parse_standard(std_file("STD-G-009", req="Line one.\nLine two."))
    assert s and s.requirement == "Line one. Line two." and s.applies_to == ("all",)
    assert parse_standard("just text") is None
    assert parse_standard("---\nid: X\n---\nno requirement") is None
    assert parse_standard("---\n: : bad\n---\n## Requirement\nx") is None


def test_load_skips_changelog_and_plain_notes(folder):
    assert [s.standard_id for s in load_standards(folder)] == [
        "STD-G-001", "STD-G-002", "STD-G-003", "STD-G-004"]


def test_selection_filters_by_agent_status_and_scope(folder):
    all_ = load_standards(folder)
    ids = lambda op: [s.standard_id for s in select_standards(all_, op, None, CFG)[0]]  # noqa: E731
    assert ids("builder.implement") == ["STD-G-001", "STD-G-002"]  # all + builder only
    assert ids("tester.write_tests") == ["STD-G-001"]
    assert ids("guardian.tier2") == []  # never for Guardian
    assert ids("ezra.intake") == []
    only_active = StandardsConfig(include_status=["active"])
    assert select_standards(all_, "builder.implement", None, only_active)[0] == []


def test_project_standards_only_for_their_project(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "p.md").write_text(std_file("STD-P-001", scope="project", project="blog"))
    all_ = load_standards(d)
    assert select_standards(all_, "builder.implement", "blog", CFG)[0]
    assert select_standards(all_, "builder.implement", "other", CFG)[0] == []
    assert select_standards(all_, "builder.implement", None, CFG)[0] == []


def test_token_cap_drops_the_least_severe_first(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    long = "word " * 80
    (d / "a.md").write_text(std_file("STD-G-001", severity="minor", req=long))
    (d / "b.md").write_text(std_file("STD-G-002", severity="critical", req=long))
    chosen, left_out = select_standards(load_standards(d), "builder.implement", None,
                                        StandardsConfig(token_cap=200))
    assert [s.standard_id for s in chosen] == ["STD-G-002"] and left_out == ["STD-G-001"]


def test_render_is_stable_and_empty_when_nothing_applies(folder):
    chosen = select_standards(load_standards(folder), "builder.implement", None, CFG)[0]
    assert render(chosen) == render(list(chosen)) and render(chosen).startswith(HEADER)
    assert "[STD-G-001] (critical)" in render(chosen)
    assert render([]) == ""


def test_shipped_config_injects_into_the_three_workers_only():
    cfg = load_standards_config()
    assert cfg.enabled and set(cfg.inject_into) == {
        "code_joe.plan", "builder.implement", "tester.write_tests"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "ezra.db")
    yield s
    s.close()


def test_provider_chooses_once_logs_and_ignores_other_operations(store, folder):
    prov = StandardsProvider(store, CFG, folder)
    text, ids = prov.for_call("task_x", "builder.implement")
    assert ids == ["STD-G-001", "STD-G-002"] and text.startswith(HEADER)
    assert prov.for_call("task_x", "builder.implement") == (text, ids)  # same block every turn
    assert prov.for_call("task_x", "guardian.tier2") == ("", [])
    assert prov.for_call(None, "builder.implement") == ("", [])
    rows = store.conn.execute(
        "SELECT kind FROM events WHERE kind='standards_injected'").fetchall()
    assert len(rows) == 1  # logged once, not on every turn
    off = StandardsProvider(store, StandardsConfig(enabled=False), folder)
    assert off.for_call("task_y", "builder.implement") == ("", [])


def test_gateway_sends_standards_as_their_own_cached_block_with_attribution(store):
    client = FakeClient()
    gw = Gateway(store=store, routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=client)
    gw.call(operation="builder.implement", department=Department.CODE_JOE,
            system="You are Builder.", messages=[{"role": "user", "content": "go"}], max_tokens=500,
            standards_context="## rules\n- [STD-G-001] x", standards_refs=["STD-G-001"],
            system_context="## lessons\n- y", context_refs=["lsn_1"])
    sent = client.messages.stream_calls[0]["system"]
    assert [b["text"][:8] for b in sent] == ["You are ", "## rules", "## lesso"]
    assert all(b["cache_control"] == {"type": "ephemeral"} for b in sent)
    row = store.conn.execute("SELECT record FROM model_invocations").fetchone()
    inv = ModelInvocation.model_validate_json(row["record"])
    assert [c.label for c in inv.context] == ["standards", "lessons"]
    assert inv.context_refs == ["STD-G-001", "lsn_1"]


def test_no_standards_means_the_request_is_unchanged(store):
    client = FakeClient()
    gw = Gateway(store=store, routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=client)
    gw.call(operation="ezra.intake", department=Department.EZRA, system="You are Ezra.",
            messages=[{"role": "user", "content": "hi"}], max_tokens=500)
    assert len(client.messages.stream_calls[0]["system"]) == 1
