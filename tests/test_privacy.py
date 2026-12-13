"""The send guard: no-send files, paths and Google files never reach the model; secrets in
tool results are blanked; your own list can only add protection."""

import json

import test_artifact_creator as tac
import yaml
from fakes import ScriptedClient, message, tool_turn
from test_artifact_creator import CONFIG, calendar_server, guardian, t2

from ezra.artifact_creator import agent as ac
from ezra.artifact_creator.files_server import build_server
from ezra.artifact_creator.hub import McpHub
from ezra.config import load_limits, load_routing
from ezra.contracts import Budget, Department, TaskEnvelope
from ezra.gateway import Gateway
from ezra.guardian import actions, artifact_review
from ezra.pricing import load_pricing
from ezra.privacy import PrivacyConfig, SendGuard, load_privacy_config

world = tac.world


def guard(**kw):
    return SendGuard(PrivacyConfig(**kw))


FAKE_KEY = "sk-" + "ant-" + "abcdefghijklmnop1234"  # built in pieces: not a real key


def test_name_and_path_rules_refuse_before_anything_is_read(tmp_path):
    g = guard(no_send_names=["*.pem", ".env"], no_send_paths=[str(tmp_path / "taxes") + "/**"])
    assert "no-send" in g.check_call("files", "read_file", {"path": str(tmp_path / "a" / "k.pem")})
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "x" / ".env")})
    assert g.check_call("files", "list_folder", {"path": str(tmp_path / "taxes")})
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "taxes" / "2025.txt")})
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "notes.txt")}) is None
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "taxes2" / "a")}) is None


def test_upper_and_lower_case_names_are_the_same_file(tmp_path):
    g = guard(no_send_names=["*.pem"], no_send_paths=[str(tmp_path / "Taxes") + "/**"])
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "Secret.PEM")})
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "TAXES" / "a.txt")})


def test_symlink_into_a_no_send_folder_is_still_refused(tmp_path):
    (tmp_path / "taxes").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "taxes")
    g = guard(no_send_paths=[str(tmp_path / "taxes") + "/**"])
    assert g.check_call("files", "read_file", {"path": str(tmp_path / "link" / "a.txt")})


def test_a_no_send_google_file_is_refused_under_any_argument_name():
    g = guard(no_send_google_ids=["abc123"])
    for arg in ("file_id", "doc_id", "spreadsheet_id", "some_new_name"):
        assert g.check_call("google", "append_to_doc", {arg: "abc123", "text": "x"}), arg
    assert g.check_call("google", "get_file", {"file_id": "other"}) is None


def test_prose_with_a_slash_or_a_file_name_in_it_is_not_mistaken_for_a_path(tmp_path):
    g = guard(no_send_names=["*.key", ".env"], no_send_paths=["~/.ssh/**"])
    note = "see docs/setup, then copy server.key\nand ~/.ssh/config stays put"
    ok = {"path": str(tmp_path / "notes.md"), "text": note, "old_text": "a/b.key",
          "new_text": "/etc/x.key", "query": "name contains '.env'", "title": "keys/.env"}
    assert g.check_call("files", "write_file", ok) is None
    assert g.check_call("files", "write_file", {**ok, "path": str(tmp_path / "server.key")})
    assert g.check_call("x", "new_tool", {"target": "~/.ssh/config"})   # a bare path anywhere


def test_a_write_receipt_is_never_left_out_and_keeps_what_guardian_checks():
    g = guard(no_send_title_words=["payslip"], no_send_google_ids=["abc123"])
    receipt = {"action": "edit", "path": "/n/payslip-2026-12-13-175610-123.md",
               "sha_before": "ab" * 32, "sha_after": "cd" * 32,
               "backup_id": "20261213-175610-123456", "at": "2026-12-13T17:56:10+00:00"}
    text, note, data = g.clean_result("files", "edit_file", json.dumps(receipt), receipt,
                                      write=True)
    assert (text, note, data) == (json.dumps(receipt), None, receipt)
    made = {"id": "abc123", "name": "Payslip", "password": "hunter2"}
    _text, note, data = g.clean_result("google", "create_doc", json.dumps(made), made, write=True)
    assert data == {"id": "abc123", "name": "Payslip", "password": "[redacted]"} and note


def test_search_results_drop_no_send_items_and_say_so():
    g = guard(no_send_google_ids=["abc123"], no_send_title_words=["Payslip"])
    found = [{"id": "x1", "name": "Trip plan"}, {"id": "x2", "name": "my payslip march"},
             {"id": "abc123", "name": "Budget"}]
    text, note, data = g.clean_result("google", "search_files", json.dumps(found), found)
    assert data == [{"id": "x1", "name": "Trip plan"}]
    assert "payslip" not in text and "abc123" not in text and "Trip plan" in text
    assert "2 item(s) left out" in note and "[privacy:" in text


def test_a_single_result_that_mentions_a_title_word_is_withheld_whole():
    g = guard(no_send_title_words=["payslip"])
    doc = {"id": "x2", "name": "Payslip March", "text": "net pay 1,234"}
    text, note, data = g.clean_result("google", "read_file", json.dumps(doc), doc)
    assert "net pay" not in text and "withheld" in text and data is None and note
    assert g.clean_result("files", "read_file", "plain payslip text")[0].startswith("[withheld")


def test_secrets_inside_json_results_are_blanked_and_ids_are_kept():
    g = guard()
    doc = {"id": "1234567890123456", "sha256": "ab" * 32, "password": "hunter2",
           "text": f"buy milk\npassword: hunter2hunter2\nkey {FAKE_KEY} done"}
    text, note, data = g.clean_result("files", "read_file", json.dumps(doc), doc)
    assert "hunter2" not in text and FAKE_KEY not in text and "buy milk" in text
    assert data["id"] == "1234567890123456" and data["sha256"] == "ab" * 32
    assert data["password"] == "[redacted]" and "write" in note
    assert json.loads(text.split("\n\n[privacy:")[0]) == data


def test_clean_results_come_back_untouched():
    g = guard()
    doc = {"id": "x", "text": "buy milk"}
    raw = json.dumps(doc, indent=2)
    assert g.clean_result("files", "read_file", raw, doc) == (raw, None, doc)
    assert g.clean_result("files", "read_file", "buy milk") == ("buy milk", None, None)


def test_your_list_adds_protection_and_cannot_switch_it_off(tmp_path):
    cfg = tmp_path / "c"
    cfg.mkdir()
    (cfg / "privacy.yaml").write_text(yaml.dump({"enabled": True, "no_send_names": ["a"]}))
    mine = tmp_path / "mine.yaml"
    mine.write_text(yaml.dump({"enabled": False, "redact_tool_results": False,
                               "no_send_names": ["b"], "no_send_title_words": ["w"]}))
    c = load_privacy_config(cfg, mine)
    assert c.enabled and c.redact_tool_results
    assert c.no_send_names == ["a", "b"] and c.no_send_title_words == ["w"]


def test_shipped_defaults_cover_keys_and_ssh():
    c = load_privacy_config()
    assert c.enabled and c.redact_tool_results
    assert ".env" in c.no_send_names and any(".ssh" in p for p in c.no_send_paths)


def test_code_joe_cannot_read_list_or_write_a_no_send_file(tmp_path):
    from ezra.code_joe.tools import FileTools
    from ezra.code_joe.workspace import Role
    (tmp_path / ".env").write_text("API_KEY=real")
    (tmp_path / "app.py").write_text("token = load()\n")
    tools = FileTools(tmp_path, Role.BUILDER, send_guard=guard(no_send_names=[".env"]))
    text, is_error = tools.run("read_file", {"path": ".env"})
    assert is_error and "real" not in text and "no-send" in text
    assert tools.run("list_files", {"path": "."}) == ("app.py", False)
    assert tools.run("write_file", {"path": ".env", "content": "x"})[1] is True
    assert (tmp_path / ".env").read_text() == "API_KEY=real"
    # source is never rewritten: a blanked line would be written back into the file
    assert tools.run("read_file", {"path": "app.py"}) == ("token = load()\n", False)


def test_project_context_names_a_no_send_file_but_leaves_its_text_out(tmp_path):
    import subprocess

    from ezra.code_joe.agents import project_context
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".env").write_text("API_KEY=real")
    (tmp_path / "app.py").write_text("x = 1\n")
    ctx = project_context(tmp_path, send_guard=guard(no_send_names=[".env"]))
    assert "x = 1" in ctx and "real" not in ctx and "not shown" in ctx


def _run(world, turns, g):
    client = ScriptedClient({ac.SYSTEM: turns, actions.SYSTEM: [guardian()],
                             artifact_review.SYSTEM: [t2()]})
    gw = Gateway(store=world["store"], routing=load_routing(), limits=load_limits(),
                 pricing=load_pricing(), client=client)
    hub = McpHub(CONFIG, {"files": build_server(world["files"]), "cal": calendar_server()})
    env = TaskEnvelope(target_department=Department.ARTIFACT_CREATOR, description="read it",
                       budget=Budget(task_limit_usd=2, daily_limit_usd=10))
    world["store"].save_task(env)
    with hub:
        out = ac.run_artifact_task(world["store"], gw.call, hub, CONFIG, env,
                                   ac.Verifier(CONFIG, hub, world["files"]), guard=g)
    return out, client, env


def test_agent_never_sees_a_no_send_file_and_the_refusal_is_logged(world):
    secret = world["notes"] / "secret.txt"
    secret.write_text("TOP SECRET BODY")
    out, client, env = _run(world, [tool_turn(("files__read_file", {"path": str(secret)})),
                                    message("It is off limits.")],
                            guard(no_send_names=["secret.txt"]))
    assert any("no-send" in b for b in out.blocked)
    assert "TOP SECRET BODY" not in str(client.messages.calls)
    assert [e for e in world["store"].events_for_task(env.task_id)
            if e["kind"] == "send_refused"]


def test_an_edit_to_a_file_with_a_title_word_still_passes_guardians_check(world):
    """The receipt of a write is what Tier 1 verifies, so it must survive the guard."""
    from ezra.artifact_creator.files import sha256_text
    from ezra.contracts import TaskStatus, Verdict
    f = world["notes"] / "payslip.md"
    f.write_text("net: 1\n")
    out, _client, _env = _run(world, [
        tool_turn(("files__edit_file", {"path": str(f), "old_text": "1", "new_text": "2",
                                        "expected_sha": sha256_text("net: 1\n")})),
        message("Changed it.")], guard(no_send_title_words=["payslip"]))
    assert f.read_text() == "net: 2\n"
    assert out.status is TaskStatus.DONE and out.review.verdict is Verdict.PASS


def test_agent_sees_a_file_with_the_secret_blanked(world):
    f = world["notes"] / "todo.md"
    f.write_text("buy milk\npassword: hunter2hunter2\n")
    _out, client, env = _run(world, [tool_turn(("files__read_file", {"path": str(f)})),
                                     message("Read it.")], guard())
    sent = str(client.messages.calls)
    i = sent.find("hunter2hunter2")
    assert i < 0, sent[max(0, i - 300):i + 80]
    assert "buy milk" in sent
    assert [e for e in world["store"].events_for_task(env.task_id)
            if e["kind"] == "result_cleaned"]
