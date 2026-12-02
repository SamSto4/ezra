"""Getting Google ready before the one-time sign-in (roadmap Stage 3). No network."""

import json

from ezra.artifact_creator.google_auth import GoogleAuth
from ezra.artifact_creator.policy import load_mcp_config


def test_google_is_off_until_signed_in_then_on_without_editing_config():
    cfg = load_mcp_config()
    assert "google" not in cfg.with_google(False).enabled()
    on = cfg.with_google(True)
    assert "google" in on.enabled() and "files" in on.enabled()
    assert "google" not in cfg.enabled()  # the loaded config itself is unchanged


def test_status_says_the_next_step_and_never_a_secret(tmp_path):
    auth = GoogleAuth(tmp_path / "google")
    lines = auth.status_lines()
    assert "no" in lines[0] and "--client-file" in lines[1]
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "s3cr3t"}}))
    auth.save_client(client)
    assert auth.status_lines()[-1].strip() == "Next: ezra google connect"
    auth.token_path.write_text(json.dumps({
        "access_token": "tok-SECRET", "refresh_token": "ref-SECRET", "expires_at": 0,
        "scopes": ["https://www.googleapis.com/auth/calendar.events"]}))
    text = "\n".join(auth.status_lines())
    assert "calendar.events" in text and "Google is on" in text
    assert "SECRET" not in text and "s3cr3t" not in text
