"""The desktop app: one Windows program that runs a live-only board on this PC and gives it a public HTTPS
address through the Tailscale already installed here, so Claude and ChatGPT can reach it.

First run opens a setup page in the browser (choose a password); after that the board starts with Windows and
sits in the tray. Settings live in %LOCALAPPDATA%\\Ringkeeper Board, never in the program file."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass, field
from html import escape
from pathlib import Path

APP = "Ringkeeper Board"
DEFAULT_PORT = 8790  # not 8780, so it can run next to a Docker board on the same PC
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def data_dir() -> Path:
    if os.environ.get("BOARD_DATA_DIR"):
        return Path(os.environ["BOARD_DATA_DIR"])
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP


@dataclass
class DesktopConfig:
    password: str = ""
    port: int = DEFAULT_PORT
    public_url: str = ""
    ntfy_topic: str = ""
    start_with_windows: bool = True
    # Optional: a message to an always-on agent (e.g. OpenClaw's /hooks/agent) when a debate is done. Set by hand
    # in desktop.json, the same three settings as BOARD_WEBHOOK_URL, _TOKEN and _FIELDS on the Docker board.
    webhook_url: str = ""
    webhook_token: str = ""
    webhook_fields: dict = field(default_factory=dict)

    @classmethod
    def load(cls, folder: Path) -> DesktopConfig:
        f = folder / "desktop.json"
        if not f.exists():
            return cls()
        raw = json.loads(f.read_text(encoding="utf-8"))
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "desktop.json").write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @property
    def ready(self) -> bool:
        return len(self.password) >= 10

    def webhook_problem(self, folder: Path) -> str | None:
        """What's wrong with the webhook settings in desktop.json, in plain words, or None."""
        where = folder / "desktop.json"
        url = (self.webhook_url or "").strip()
        if url and not url.startswith(("http://", "https://")):
            return (f"{APP} can't start: \"webhook_url\" in {where} must be a web address starting with http:// "
                    "or https://, for example http://127.0.0.1:18789/hooks/agent. Fix it, or remove it, and start "
                    "the board again.")
        if not isinstance(self.webhook_fields, dict):
            return (f"{APP} can't start: \"webhook_fields\" in {where} must be a list of names and values in "
                    'curly brackets, for example {"channel": "telegram", "to": "12345"}. Fix it, or remove it, '
                    "and start the board again.")
        return None


# --- Tailscale: the public address ---------------------------------------------------------------


class TailscaleProblem(Exception):
    """Something the user has to fix in Tailscale; the message says what."""


class AddressTaken(TailscaleProblem):
    """This PC's Tailscale web address already points at another program."""

    def __init__(self, target: str):
        self.target = target
        super().__init__(f"This PC's Tailscale web address is already used by another program ({target}). Claude "
                         "and ChatGPT only connect to that one address, so the board needs it. Tick \"Take over "
                         "the address\" below to point it at the board instead; the other program then stops being "
                         "reachable from the internet.")


# What each Tailscale state means for the user, in plain words.
STATE_HELP = {
    "Stopped": "Tailscale is turned off. Click the Tailscale icon in the taskbar, choose Connect, then try again.",
    "NeedsLogin": "Tailscale needs you to sign in. Open the Tailscale app, sign in, then try again.",
    "NoState": "Tailscale needs you to sign in. Open the Tailscale app, sign in, then try again.",
    "NeedsMachineAuth": "Tailscale is waiting for this PC to be approved. Approve it in the Tailscale admin console "
                        "(Machines page), then try again.",
    "Starting": "Tailscale is still starting. Wait a few seconds, then try again.",
}


def tailscale_exe() -> str | None:
    if os.environ.get("BOARD_NO_TAILSCALE"):  # for testing the app without touching the real Funnel setting
        return None
    found = shutil.which("tailscale")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base and (Path(base) / "Tailscale" / "tailscale.exe").exists():
            return str(Path(base) / "Tailscale" / "tailscale.exe")
    return None


def _run(args: list[str], timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)


def tailscale_name(exe: str, run=_run) -> str:
    """This PC's Tailscale name, e.g. laptop.tail1234.ts.net."""
    try:
        out = run([exe, "status", "--json"])
        status = json.loads(out.stdout or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        raise TailscaleProblem("Tailscale didn't answer. Open the Tailscale app, make sure it's connected, "
                               "then try again.") from e
    state = status.get("BackendState")
    if state != "Running":
        raise TailscaleProblem(STATE_HELP.get(state, "Tailscale isn't connected. Open the Tailscale app, sign in "
                                                     "and connect, then try again."))
    name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    if not name:
        raise TailscaleProblem("Tailscale is connected but didn't give this PC a name. Turn on MagicDNS in the "
                               "Tailscale admin console (DNS page), then try again.")
    return name


def address_user(exe: str, name: str, run=_run) -> str:
    """What this PC's Tailscale web address (port 443) points at now, or "" if nothing."""
    try:
        web = json.loads(run([exe, "funnel", "status", "--json"]).stdout or "{}").get("Web") or {}
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return ""
    handlers = (web.get(f"{name}:443") or {}).get("Handlers") or {}
    if not handlers:
        return ""
    root = handlers.get("/") or {}
    return root.get("Proxy") or root.get("Path") or "something else"


def publish(exe: str, port: int, run=_run, take_over: bool = False) -> str:
    """Point this PC's Tailscale web address at the board and return it. Claude and ChatGPT only connect on the
    standard HTTPS port, so the board never falls back to another port: it takes over only when asked to."""
    name = tailscale_name(exe, run)
    current = address_user(exe, name, run)
    mine = (f"http://127.0.0.1:{port}", f"http://localhost:{port}")
    if current and current not in mine:
        if not take_over:
            raise AddressTaken(current)
        run([exe, "funnel", "--https=443", "off"])  # free the address first, then point it at the board
    try:
        out = run([exe, "funnel", "--bg", f"http://127.0.0.1:{port}"], timeout=30)
        text = (out.stdout or "") + (out.stderr or "")
        ok = out.returncode == 0
    except subprocess.TimeoutExpired as e:  # Tailscale waits when Funnel isn't allowed yet for this tailnet
        text, ok = str(e.output or "") + str(e.stderr or ""), False
    if not ok:
        link = next((w for w in text.split() if w.startswith("https://login.tailscale.com/")), "")
        if link:
            raise TailscaleProblem(f"Tailscale needs you to allow Funnel for this PC once. Open {link} , approve "
                                   "it, then try again.")
        raise TailscaleProblem("Tailscale couldn't publish the board: " + (text.strip()[:300] or "no details.")
                               + " Check that Funnel is allowed for this PC in the Tailscale admin console.")
    return f"https://{name}"


# --- Start with Windows ---------------------------------------------------------------------------


def set_autostart(on: bool) -> None:
    """Start the app when the user signs in to Windows (only for the packaged .exe)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import winreg

    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                         winreg.KEY_SET_VALUE)
    with key:
        if on:
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, f'"{sys.executable}"')
        else:
            try:
                winreg.DeleteValue(key, APP)
            except FileNotFoundError:
                pass


# --- the setup page (first run) -------------------------------------------------------------------


def _page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{escape(title)}</title>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'><style>"
            "body{font-family:system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;line-height:1.5}"
            "input[type=password]{width:100%;padding:8px;margin:4px 0 12px}button{padding:8px 16px}"
            "code{background:#f3f3f3;padding:2px 6px;border-radius:4px;word-break:break-all}"
            ".err{color:#b00020}.box{background:#f6f8fa;padding:12px 16px;border-radius:8px}</style></head>"
            f"<body><h1>{escape(title)}</h1>{body}</body></html>")


def setup_form(error: str = "", autostart: bool = True, offer_take_over: bool = False) -> str:
    err = f"<p class='err'>{escape(error)}</p>" if error else ""
    take_over = ("<p><label><input type='checkbox' name='take_over'> Take over the address for the board</label></p>"
                 if offer_take_over else "")
    return _page(f"Set up {APP}", f"""{err}
<p>This runs your board on this PC, so your Claude, ChatGPT and Grok chats can talk to each other.
It uses the Tailscale app on this PC to give the board a web address the apps can reach.</p>
<form method="post">
<label>Choose a board password (at least 10 characters). Each app asks for it once when you connect
it.</label>
<input type="password" name="password" required minlength="10" autocomplete="new-password">
<label>Type it again</label>
<input type="password" name="again" required minlength="10" autocomplete="new-password">
<p><label><input type="checkbox" name="autostart" {'checked' if autostart else ''}> Start the board when I sign in
to Windows</label></p>
{take_over}
<button type="submit">Set up my board</button>
</form>""")


def connect_steps(public_url: str) -> str:
    mcp = f"{public_url}/mcp"
    return f"""<div class='box'><p><b>Your connector address:</b><br><code>{escape(mcp)}</code></p></div>
<h2>Connect your apps</h2>
<ol>
<li><b>Claude</b>: Settings &rsaquo; Connectors &rsaquo; Add custom connector. Name it "Ringkeeper Board", paste the
address above, then sign in with your board password.</li>
<li><b>ChatGPT</b>: Settings &rsaquo; Plugins, add a custom one with the same address, then sign in with your
board password.</li>
<li><b>Grok</b>: on grok.com/connectors, New Connector &rsaquo; Custom, with the same address and password.</li>
<li>In any of them, say: <i>"use Ringkeeper Board to discuss this with ChatGPT"</i> (or Claude, or Grok).</li>
</ol>
<p>Two apps are enough. What a session holds (its brief, messages and files) goes to the company behind each app that
joins it: Anthropic, OpenAI or xAI.</p>
<p>The board runs in the background with a tray icon. Right-click the icon to open the board or copy this
address again.</p>"""


def setup_app(folder: Path, cfg: DesktopConfig, port: int, on_done, publish_fn=None):
    """The first-run page: choose a password, publish the board with Tailscale, save the settings."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, PlainTextResponse
    from starlette.routing import Route

    def default_publish(p: int, take_over: bool) -> str:
        exe = tailscale_exe()
        if exe is None:
            raise TailscaleProblem("Tailscale isn't installed on this PC. Install it from tailscale.com, sign in, "
                                   "then press the button again.")
        return publish(exe, p, take_over=take_over)

    publish_fn = publish_fn or default_publish

    async def setup(request: Request) -> HTMLResponse:
        if request.method == "GET":
            return HTMLResponse(setup_form(autostart=cfg.start_with_windows))
        form = await request.form()
        password, again = str(form.get("password", "")), str(form.get("again", ""))
        autostart = form.get("autostart") is not None
        take_over = form.get("take_over") is not None
        if len(password) < 10:
            return HTMLResponse(setup_form("The password needs at least 10 characters.", autostart), 400)
        if password != again:
            return HTMLResponse(setup_form("The two passwords don't match. Type them again.", autostart), 400)
        try:
            public_url = publish_fn(port, take_over)
        except TailscaleProblem as e:
            return HTMLResponse(setup_form(str(e), autostart, isinstance(e, AddressTaken)), 400)
        cfg.password, cfg.public_url, cfg.port, cfg.start_with_windows = password, public_url, port, autostart
        cfg.ntfy_topic = cfg.ntfy_topic or "rb-" + secrets.token_hex(12)
        cfg.save(folder)
        set_autostart(autostart)
        on_done(cfg)
        return HTMLResponse(_page("Your board is ready", connect_steps(public_url)
                                  + f"<p><a href='{escape(public_url)}'>Open your board</a> (sign in with the "
                                    "password you just chose).</p>"))

    async def health(request: Request) -> PlainTextResponse:
        return PlainTextResponse(SETUP_HEALTH)  # tells a second launch that setup is open

    return Starlette(routes=[Route("/", setup, methods=["GET", "POST"]), Route("/healthz", health)])


def run_setup(folder: Path, cfg: DesktopConfig, port: int) -> DesktopConfig | None:
    """Serve the setup page on this PC only, until the user finishes it. Returns the saved settings."""
    import uvicorn

    done: dict = {}

    def finish(saved: DesktopConfig) -> None:
        done["cfg"] = saved
        threading.Timer(1.5, lambda: setattr(server, "should_exit", True)).start()  # after the page is sent

    server = uvicorn.Server(uvicorn.Config(setup_app(folder, cfg, port, finish), host="127.0.0.1", port=port,
                                           log_level="warning"))
    threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()
    server.run()
    return done.get("cfg")


# --- running the board ----------------------------------------------------------------------------


def board_settings(folder: Path, cfg: DesktopConfig):
    from board.config import Settings

    return Settings(data_dir=folder, live_only=True, host="127.0.0.1", port=cfg.port,
                    public_url=(cfg.public_url or f"http://127.0.0.1:{cfg.port}").rstrip("/"),
                    password=cfg.password, ntfy_topic=cfg.ntfy_topic or None,
                    webhook_url=(cfg.webhook_url or "").strip() or None,
                    webhook_token=(cfg.webhook_token or "").strip() or None,
                    webhook_fields=dict(cfg.webhook_fields or {}), board_label="this PC", on_this_pc=True)


SETUP_HEALTH = "setup"


def whats_running(port: int, opener=urllib.request.urlopen) -> str | None:
    """'board' or 'setup' when this app already runs on the port, None when nothing of ours answers there."""
    try:
        with opener(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
            body = r.read(20).decode(errors="replace").strip()
    except OSError:
        return None
    return {"ok": "board", SETUP_HEALTH: "setup"}.get(body)


def alert(text: str, wait: bool = True) -> None:
    """Show a message box: a windowed program has no console, so a problem the user must fix needs one."""
    print(text, flush=True)
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import ctypes

    def show() -> None:
        ctypes.windll.user32.MessageBoxW(None, text, APP, 0x30 | 0x10000)  # warning icon, in front

    if wait:
        show()
    else:
        threading.Thread(target=show, daemon=True).start()


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _copy(text: str) -> None:
    subprocess.run(["clip"], input=text, text=True, creationflags=NO_WINDOW, check=False)


def run_board(folder: Path, cfg: DesktopConfig, tray: bool = True) -> None:
    import uvicorn

    from board.cli import build_runner
    from board.server import RunnerLoop, build_app
    from board.store import Store

    threading.Thread(target=check_address, args=(folder, cfg), daemon=True, name="tailscale-check").start()
    s = board_settings(folder, cfg)
    store = Store(s.db_path)
    runner = build_runner(s, store)
    app = build_app(store, s, runner)
    RunnerLoop(runner, store, workers=2).start()
    server = uvicorn.Server(uvicorn.Config(app, host=s.host, port=s.port, log_level="warning", proxy_headers=True,
                                           forwarded_allow_ips="*"))
    print(f"{APP} is running. Connector address: {s.public_url}/mcp", flush=True)
    if not tray:
        server.run()
        return
    threading.Thread(target=server.run, daemon=True, name="board-web").start()
    _tray(s.public_url, server)


def check_address(folder: Path, cfg: DesktopConfig, tries: int = 20, pause: float = 15, run=_run) -> None:
    """At start: make sure this PC's Tailscale address still points at the board. Funnel keeps its setting across
    restarts, so this only matters if something changed it. At Windows sign-in Tailscale may still be starting,
    so it retries quietly; it only interrupts the user when another program has taken the address."""
    exe = tailscale_exe()
    if not exe or not cfg.public_url:
        return
    for _ in range(tries):
        try:
            publish(exe, cfg.port, run=run)
            return
        except AddressTaken as e:
            alert(f"Claude and ChatGPT can't reach your board right now: another program ({e.target}) is using "
                  "this PC's Tailscale web address. Quit that program, or run the board's setup again and tick "
                  "\"Take over the address\".", wait=False)
            return
        except TailscaleProblem as e:
            print(f"Tailscale: {e}", flush=True)
            time.sleep(pause)


def _tray(public_url: str, server) -> None:
    try:
        import pystray
        from PIL import Image
    except ImportError:  # no tray support: keep running until the process is stopped
        while not server.should_exit:
            time.sleep(1)
        return
    static = Path(__file__).parent / "static"
    image = Image.open(static / "icon-192.png")

    def quit_app(icon, _item):
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open the board", lambda *_: webbrowser.open(public_url), default=True),
        pystray.MenuItem("Copy connector address", lambda *_: _copy(f"{public_url}/mcp")),
        pystray.MenuItem("Quit", quit_app),
    )
    pystray.Icon("ringkeeper-board", image, APP, menu).run()


def _log_to_file(folder: Path) -> None:
    """A windowed .exe has no console: send output to a log file the user can attach to a bug report."""
    folder.mkdir(parents=True, exist_ok=True)
    log = open(folder / "board.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (kept open for the app)
    sys.stdout = sys.stderr = log
    print(f"--- {time.strftime('%Y-%m-%d %H:%M')} {APP} starting", flush=True)


def main(argv: list[str] | None = None) -> int:
    folder = data_dir()
    if getattr(sys, "frozen", False) or sys.stdout is None:
        _log_to_file(folder)
    cfg = DesktopConfig.load(folder)
    running = whats_running(cfg.port)
    if running == "setup":  # opened again while setup is still open: show the setup page
        webbrowser.open(f"http://127.0.0.1:{cfg.port}/")
        return 0
    if running == "board":
        webbrowser.open(cfg.public_url or f"http://127.0.0.1:{cfg.port}/")
        return 0
    if not port_free(cfg.port):
        alert(f"{APP} can't start: another program is using port {cfg.port} on this PC. Close that program, or "
              f"change \"port\" in {folder / 'desktop.json'} and start the board again.")
        return 1
    if not cfg.ready or not cfg.public_url:
        saved = run_setup(folder, cfg, cfg.port)
        if saved is None:
            return 0  # the user closed setup before finishing
        cfg = saved
        time.sleep(0.5)  # let the setup page's port close
    problem = cfg.webhook_problem(folder)
    if problem:
        alert(problem)
        return 1
    run_board(folder, cfg, tray="--no-tray" not in (argv if argv is not None else sys.argv[1:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
