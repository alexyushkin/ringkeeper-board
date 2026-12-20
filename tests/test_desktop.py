"""The desktop app's setup: settings file, the Tailscale address and the first-run page. Tailscale itself is
faked: a test never changes the real Funnel setting."""

import json
import subprocess

import pytest
from starlette.testclient import TestClient

from board import desktop
from board.desktop import DesktopConfig, TailscaleProblem

NAME = "laptop.tail1234.ts.net"


class FakeTailscale:
    """Answers `tailscale status/funnel` like the real CLI, from canned state."""

    def __init__(self, state="Running", web=None, funnel_ok=True, funnel_text=""):
        self.state, self.web, self.funnel_ok, self.funnel_text = state, web or {}, funnel_ok, funnel_text
        self.calls = []

    def __call__(self, args, timeout=20):
        self.calls.append(args[1:])
        if args[1:] == ["status", "--json"]:
            out = {"BackendState": self.state, "Self": {"DNSName": NAME + "."}}
        elif args[1:] == ["funnel", "status", "--json"]:
            out = {"Web": self.web}
        else:
            return subprocess.CompletedProcess(args, 0 if self.funnel_ok else 1, self.funnel_text, "")
        return subprocess.CompletedProcess(args, 0, json.dumps(out), "")


def test_settings_are_saved_in_the_app_folder(tmp_path):
    assert not DesktopConfig.load(tmp_path).ready
    DesktopConfig(password="correct horse battery", public_url=f"https://{NAME}").save(tmp_path)
    cfg = DesktopConfig.load(tmp_path)
    assert cfg.ready and cfg.port == desktop.DEFAULT_PORT and cfg.public_url == f"https://{NAME}"


OTHER = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8780"}}}
MINE = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8790"}}}


def test_the_board_takes_the_standard_address_when_it_is_free_or_already_its_own():
    ts = FakeTailscale()
    assert desktop.publish("tailscale", 8790, run=ts) == f"https://{NAME}"
    assert ["funnel", "--bg", "http://127.0.0.1:8790"] in ts.calls
    ts = FakeTailscale(web={f"{NAME}:443": MINE})  # set up before: nothing to ask
    assert desktop.publish("tailscale", 8790, run=ts) == f"https://{NAME}"


def test_another_programs_address_is_never_taken_without_asking():
    # Claude and ChatGPT only connect on the standard port, so there is no fallback to another port.
    ts = FakeTailscale(web={f"{NAME}:443": OTHER})
    with pytest.raises(desktop.AddressTaken, match="already used by another program.*Take over the address"):
        desktop.publish("tailscale", 8790, run=ts)
    assert not any(c[:2] == ["funnel", "--bg"] for c in ts.calls)
    ts = FakeTailscale(web={f"{NAME}:443": OTHER})
    assert desktop.publish("tailscale", 8790, run=ts, take_over=True) == f"https://{NAME}"
    assert ts.calls.index(["funnel", "--https=443", "off"]) < ts.calls.index(["funnel", "--bg", "http://127.0.0.1:8790"])


@pytest.mark.parametrize("state, says", [
    ("Stopped", "turned off.*choose Connect"),
    ("NeedsLogin", "needs you to sign in"),
    ("NeedsMachineAuth", "approved"),
    ("Weird", "isn't connected"),
])
def test_each_tailscale_state_says_what_to_do(state, says):
    with pytest.raises(TailscaleProblem, match=says):
        desktop.publish("tailscale", 8790, run=FakeTailscale(state=state))


def test_funnel_not_allowed_yet_gives_the_approval_link():
    approve = "Funnel is not enabled on your tailnet. To enable, visit:\n\n https://login.tailscale.com/f/funnel?node=x"
    with pytest.raises(TailscaleProblem, match="allow Funnel for this PC once.*login.tailscale.com/f/funnel"):
        desktop.publish("tailscale", 8790, run=FakeTailscale(funnel_ok=False, funnel_text=approve))


def test_first_run_page_saves_the_password_and_shows_the_address(tmp_path):
    finished = []
    cfg = DesktopConfig()
    app = desktop.setup_app(tmp_path, cfg, 8790, finished.append, publish_fn=lambda port, take_over: f"https://{NAME}")
    client = TestClient(app)
    assert "Choose a board password" in client.get("/").text
    r = client.post("/", data={"password": "short", "again": "short", "autostart": "on"})
    assert r.status_code == 400 and "at least 10 characters" in r.text
    r = client.post("/", data={"password": "correct horse battery", "again": "correct horse batteyr"})
    assert r.status_code == 400 and "don&#x27;t match" in r.text
    assert finished == [] and not (tmp_path / "desktop.json").exists()
    r = client.post("/", data={"password": "correct horse battery", "again": "correct horse battery"})
    assert r.status_code == 200 and f"https://{NAME}/mcp" in r.text and "Add custom connector" in r.text
    saved = DesktopConfig.load(tmp_path)
    assert saved.password == "correct horse battery" and saved.public_url == f"https://{NAME}"
    assert saved.ntfy_topic.startswith("rb-") and saved.start_with_windows is False  # box was unticked
    assert finished and finished[0].ready


def test_first_run_page_reports_a_tailscale_problem(tmp_path):
    def broken(port, take_over):
        raise TailscaleProblem("Tailscale isn't connected. Open the Tailscale app, sign in and connect.")

    client = TestClient(desktop.setup_app(tmp_path, DesktopConfig(), 8790, lambda c: None, publish_fn=broken))
    r = client.post("/", data={"password": "correct horse battery", "again": "correct horse battery"})
    assert r.status_code == 400 and "Tailscale isn&#x27;t connected" in r.text
    assert not (tmp_path / "desktop.json").exists()


def test_desktop_board_settings_are_live_only_and_local(tmp_path):
    cfg = DesktopConfig(password="correct horse battery", public_url=f"https://{NAME}", ntfy_topic="rb-x")
    s = desktop.board_settings(tmp_path, cfg)
    assert s.live_only and s.host == "127.0.0.1" and s.port == desktop.DEFAULT_PORT
    assert s.public_url == f"https://{NAME}" and s.data_dir == tmp_path and s.ntfy_topic == "rb-x"


def test_desktop_board_has_no_webhook_unless_desktop_json_sets_one(tmp_path):
    from board import notify

    cfg = DesktopConfig(password="correct horse battery", public_url=f"https://{NAME}")
    s = desktop.board_settings(tmp_path, cfg)
    assert s.webhook_url is None and notify.build(s, echo=False).webhook is None


def test_desktop_board_sends_the_done_webhook_set_in_desktop_json(tmp_path):
    from board import notify

    (tmp_path / "desktop.json").write_text(json.dumps({
        "password": "correct horse battery", "public_url": f"https://{NAME}",
        "webhook_url": " http://127.0.0.1:18789/hooks/agent ", "webhook_token": "hook-secret",
        "webhook_fields": {"channel": "telegram", "to": "12345"}}), encoding="utf-8")
    cfg = DesktopConfig.load(tmp_path)
    assert cfg.webhook_problem(tmp_path) is None
    s = desktop.board_settings(tmp_path, cfg)
    assert s.live_only and s.webhook_url == "http://127.0.0.1:18789/hooks/agent"
    assert s.webhook_token == "hook-secret" and s.webhook_fields == {"channel": "telegram", "to": "12345"}
    hook = notify.build(s, echo=False).webhook
    assert hook is not None and hook.url == s.webhook_url
    # Saving again (setup does) keeps the webhook settings.
    cfg.save(tmp_path)
    assert DesktopConfig.load(tmp_path).webhook_token == "hook-secret"


@pytest.mark.parametrize("raw, word", [({"webhook_url": "127.0.0.1:18789/hooks/agent"}, "webhook_url"),
                                       ({"webhook_fields": ["telegram"]}, "webhook_fields")])
def test_bad_webhook_settings_stop_the_board_with_a_plain_message(tmp_path, monkeypatch, raw, word):
    (tmp_path / "desktop.json").write_text(json.dumps({
        "password": "correct horse battery", "public_url": f"https://{NAME}", "webhook_token": "hook-secret",
        **raw}), encoding="utf-8")
    monkeypatch.setenv("BOARD_DATA_DIR", str(tmp_path))
    shown, started = [], []
    monkeypatch.setattr(desktop, "alert", lambda text, wait=True: shown.append(text))
    monkeypatch.setattr(desktop, "whats_running", lambda port: None)
    monkeypatch.setattr(desktop, "port_free", lambda port: True)
    monkeypatch.setattr(desktop, "run_board", lambda *a, **k: started.append(a))
    assert desktop.main(["--no-tray"]) == 1
    [text] = shown
    assert word in text and "start the board again" in text and "hook-secret" not in text
    assert not started


def test_setup_offers_to_take_over_only_when_the_address_is_used(tmp_path):
    asked = []

    def taken_unless_allowed(port, take_over):
        asked.append(take_over)
        if not take_over:
            raise desktop.AddressTaken("http://127.0.0.1:8780")
        return f"https://{NAME}"

    client = TestClient(desktop.setup_app(tmp_path, DesktopConfig(), 8790, lambda c: None,
                                          publish_fn=taken_unless_allowed))
    assert "take_over" not in client.get("/").text
    form = {"password": "correct horse battery", "again": "correct horse battery"}
    r = client.post("/", data=form)
    assert r.status_code == 400 and "name='take_over'" in r.text and "8780" in r.text
    assert client.post("/", data={**form, "take_over": "on"}).status_code == 200 and asked == [False, True]


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, n):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_a_second_launch_knows_what_is_already_running(tmp_path):
    def opener(body):
        return lambda url, timeout: FakeResponse(body)

    def nothing(url, timeout):
        raise OSError("refused")

    assert desktop.whats_running(8790, opener(b"ok")) == "board"
    assert desktop.whats_running(8790, opener(b"setup")) == "setup"
    assert desktop.whats_running(8790, opener(b"<html>")) is None  # some other program
    assert desktop.whats_running(8790, nothing) is None
    client = TestClient(desktop.setup_app(tmp_path, DesktopConfig(), 8790, lambda c: None))
    assert client.get("/healthz").text == desktop.SETUP_HEALTH


def test_at_start_a_quiet_retry_while_tailscale_starts_and_an_alert_if_the_address_was_taken(tmp_path, monkeypatch):
    alerts = []
    monkeypatch.setattr(desktop, "tailscale_exe", lambda: "tailscale")
    monkeypatch.setattr(desktop, "alert", lambda text, wait=True: alerts.append(text))
    cfg = DesktopConfig(password="correct horse battery", public_url=f"https://{NAME}")
    starting = FakeTailscale(state="Starting")
    desktop.check_address(tmp_path, cfg, tries=3, pause=0, run=starting)
    assert alerts == [] and len([c for c in starting.calls if c == ["status", "--json"]]) == 3
    desktop.check_address(tmp_path, cfg, tries=3, pause=0, run=FakeTailscale(web={f"{NAME}:443": OTHER}))
    assert len(alerts) == 1 and "another program" in alerts[0] and "Take over the address" in alerts[0]
