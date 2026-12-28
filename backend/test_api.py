"""Endpoint tests: who may call what, sessions, and the panel to site container protocol.

Run: python -m pytest test_api.py
They need no running services. Without Redis the panel falls back to its in-database checks.
"""

import asyncio
import importlib.util
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx
import pyotp
import pytest

_TMP = tempfile.TemporaryDirectory()
os.environ.update(
    PANEL_DB_PATH=f"{_TMP.name}/panel.db",
    TRAEFIK_DYNAMIC_DIR=_TMP.name,
    SITES_ROOT=f"{_TMP.name}/sites",
    LOCALDNS_HOSTS_FILE=f"{_TMP.name}/localdns/panel.hosts",
    DOCKER_API_URL="http://127.0.0.1:9",  # nothing listens there: Docker is "down"
    CONTAINER_API_TOKEN="",
    METRICS_TOKEN="",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:9/0")
for _name in ("SECRET_KEY", "ENCRYPTION_KEY", "ENCRYPTION_SALT"):
    os.environ.setdefault(_name, "test-only-value-0123456789abcdef0123456789")
sys.path.insert(0, str(Path(__file__).parent))

from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app.auth import create_access_token, hash_password  # noqa: E402
from app.database import AsyncSessionLocal  # noqa: E402
from app.docker_client import _with_stdin, demux_stream  # noqa: E402
from app.main import app  # noqa: E402
from app.models.data_subject_request import DataSubjectRequest  # noqa: E402
from app.models.domain import Domain  # noqa: E402
from app.models.user import Role, User  # noqa: E402

PASSWORD = "Correct-Horse-42!"
PASSWORD_HASH = hash_password(PASSWORD)
VICTIM_SITE = "victim.example.org"
SITE_TOKEN = "site-token-of-victim"


@pytest.fixture(scope="session")
def client():
    # The periodic DNS and IP loops would call outside services
    with mock.patch("app.main._claim_leadership", return_value=None), TestClient(app) as c:
        c.headers["X-Requested-With"] = "XMLHttpRequest"
        yield c


@pytest.fixture(scope="session")
def ids(client):
    async def seed():
        async with AsyncSessionLocal() as db:
            users = {
                name: User(username=name, email=f"{name}@example.org", hashed_password=PASSWORD_HASH, role=role)
                for name, role in [
                    ("root", Role.superadmin),
                    ("admin", Role.admin),
                    ("victim", Role.user),
                    ("other", Role.user),
                ]
            }
            db.add_all(users.values())
            await db.flush()
            db.add(Domain(name=VICTIM_SITE, owner_id=users["victim"].id, container_api_token=SITE_TOKEN))
            await db.commit()
            return {name: u.id for name, u in users.items()}

    return client.portal.call(seed)


@pytest.fixture
def as_user(client, ids):
    """Return headers that sign a request in as the named user."""
    roles = {"root": "superadmin", "admin": "admin", "victim": "user", "other": "user"}

    def headers(name: str, mfa: bool = True) -> dict:
        token = create_access_token(ids[name], roles.get(name, "user"), mfa_verified=mfa)
        return {"Authorization": f"Bearer {token}"}

    client.cookies.clear()
    return headers


def new_user(client, ids, name: str, **fields) -> int:
    async def add():
        async with AsyncSessionLocal() as db:
            user = User(
                username=name,
                email=f"{name}@example.org",
                hashed_password=PASSWORD_HASH,
                **{"role": Role.user, **fields},
            )
            db.add(user)
            await db.commit()
            return user.id

    ids[name] = client.portal.call(add)
    return ids[name]


# ── Access ────────────────────────────────────────────────────────────────────

ADMIN_ONLY = [
    ("GET", "/api/crons/"),
    ("POST", "/api/crons/"),
    ("GET", "/api/users/"),
    ("POST", "/api/compliance/erasure/confirm"),
    ("GET", "/api/localdns/hosts"),
    ("GET", "/api/localdns/setup"),
    ("GET", "/api/setup/status"),
    ("GET", "/api/setup/secrets/vault"),
    ("GET", "/api/setup/secrets/manifest"),
    ("POST", "/api/setup/step"),
    ("POST", "/api/setup/complete"),
    ("POST", "/api/setup/reset"),
    ("POST", "/api/setup/crons"),
    ("GET", "/api/setup/crons/status"),
    ("POST", "/api/setup/admin-password"),
    ("POST", "/api/setup/setup-fail2ban"),
    ("GET", "/api/terminal/token"),
    ("GET", "/api/server/services"),
    ("POST", "/api/server/services/mysql/stop"),
    ("GET", "/api/server/panel-config"),
]

SUPERADMIN_ONLY = [
    ("GET", "/api/crons/"),
    ("POST", "/api/crons/"),
    ("GET", "/api/setup/status"),
    ("POST", "/api/setup/crons"),
    ("GET", "/api/terminal/token"),
    ("GET", "/api/server/panel-config"),
]

OWNER_ONLY = [
    ("GET", f"/api/services/{VICTIM_SITE}"),
    ("POST", f"/api/services/{VICTIM_SITE}/nginx"),
    ("GET", f"/api/services/{VICTIM_SITE}/nginx/status"),
    ("GET", f"/api/docker/containers/{VICTIM_SITE}/ports"),
    ("GET", f"/api/security/check/{VICTIM_SITE}"),
    ("POST", f"/api/security/fix/{VICTIM_SITE}"),
    ("GET", f"/api/container/{VICTIM_SITE}/info"),
    ("GET", f"/api/marketplace/installed/{VICTIM_SITE}"),
]


def _call(client, method, path, **kwargs):
    if method != "GET":
        kwargs.setdefault(
            "json",
            {
                "action": "enable",
                "check_id": "header_csp",
                "field": "completed",
                "schedule": "* * * * *",
                "command": "true",
                "new_password": PASSWORD,
            },
        )
    return client.request(method, path, **kwargs)


@pytest.mark.parametrize("method,path", ADMIN_ONLY + OWNER_ONLY)
def test_anonymous_is_refused(client, ids, method, path):
    client.cookies.clear()
    assert _call(client, method, path).status_code == 401


@pytest.mark.parametrize("method,path", ADMIN_ONLY)
def test_customer_cannot_use_admin_endpoints(client, as_user, method, path):
    assert _call(client, method, path, headers=as_user("other")).status_code == 403


@pytest.mark.parametrize("method,path", SUPERADMIN_ONLY)
def test_admin_cannot_use_superadmin_endpoints(client, as_user, method, path):
    assert _call(client, method, path, headers=as_user("admin")).status_code == 403


@pytest.mark.parametrize("method,path", OWNER_ONLY)
def test_customer_cannot_touch_another_customers_site(client, as_user, method, path):
    assert _call(client, method, path, headers=as_user("other")).status_code == 403


@pytest.mark.parametrize("method,path", [r for r in OWNER_ONLY if r[0] == "GET"])
def test_owner_passes_the_access_check(client, as_user, method, path):
    assert _call(client, method, path, headers=as_user("victim")).status_code not in (401, 403)


def test_every_api_route_needs_a_sign_in(client, ids):
    """A new endpoint without any access check fails here."""
    public = {
        "/api/auth/token",
        "/api/auth/mfa-verify",
        "/api/auth/register",
        "/api/auth/refresh",
        "/api/auth/session",
        "/api/auth/logout",  # only ends the caller's own session
        "/api/plans/",
        "/api/plans/{plan_id}",  # the public price list
        "/api/services/catalogue",
        "/api/marketplace/catalogue",
        "/api/server/secondary/catalogue",
        "/api/compliance/consent/templates",  # shown before sign-up
        "/api/email-security/events",  # needs the container token
    }
    client.cookies.clear()
    open_routes = []
    for path, methods in app.openapi()["paths"].items():
        if path in public or not path.startswith("/api/"):
            continue
        for method in methods:
            url = path
            for param in {p["name"] for p in methods[method].get("parameters", []) if p["in"] == "path"}:
                url = url.replace("{" + param + "}", "1")
            status = client.request(method.upper(), url, json={}).status_code
            if status not in (401, 403):
                open_routes.append((method.upper(), path, status))
    assert open_routes == []


def test_admin_cannot_change_or_delete_a_superadmin(client, as_user, ids):
    url = f"/api/users/{ids['root']}"
    assert client.patch(url, json={"password": PASSWORD}, headers=as_user("admin")).status_code == 403
    assert client.delete(url, headers=as_user("admin")).status_code == 403


def test_server_stats_hide_network_details_from_customers(client, as_user):
    stats = client.get("/api/server/stats", headers=as_user("other")).json()
    assert set(stats) == {"cpu_percent", "mem_percent", "disk_percent"}
    assert "net_interfaces" in client.get("/api/server/stats", headers=as_user("admin")).json()


def test_site_owner_cannot_change_admin_only_fields(client, as_user):
    site = client.get("/api/domains/", headers=as_user("victim")).json()[0]
    for change in ({"status": "active"}, {"doc_root": "/etc"}):
        r = client.patch(f"/api/domains/{site['id']}", json=change, headers=as_user("victim"))
        assert r.status_code == 403, change


def test_lists_are_paged(client, as_user):
    first = client.get("/api/users/?limit=2", headers=as_user("admin")).json()
    second = client.get("/api/users/?limit=2&offset=2", headers=as_user("admin")).json()
    assert len(first) == 2 and {u["id"] for u in first}.isdisjoint(u["id"] for u in second)


def test_setup_step_only_accepts_wizard_fields(client, as_user):
    r = client.post("/api/setup/step", json={"field": "completed"}, headers=as_user("root"))
    assert r.status_code == 400
    r = client.post("/api/setup/step", json={"field": "geo_block_done"}, headers=as_user("root"))
    assert r.status_code == 200


def test_email_events_and_metrics_are_closed_without_a_token(client):
    client.cookies.clear()
    event = {"ip": "192.0.2.1", "action": "reject"}
    assert client.post("/api/email-security/events", json=event).status_code == 403
    assert client.get("/api/metrics").status_code == 401


def test_cron_command_must_be_one_line(client, as_user):
    body = {"schedule": "* * * * *", "command": "true\n* * * * * evil"}
    assert client.post("/api/crons/", json=body, headers=as_user("root")).status_code == 400


# ── Sessions ──────────────────────────────────────────────────────────────────


def _login(client, name, password=PASSWORD):
    client.cookies.clear()
    return client.post("/api/auth/token", data={"username": name, "password": password})


def test_sign_out_ends_the_session(client, ids):
    new_user(client, ids, "leaver")
    token = _login(client, "leaver").json()["access_token"]
    cookies = dict(client.cookies)
    header = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/me", headers=header).status_code == 200

    assert client.post("/api/auth/logout", headers=header).status_code == 204

    assert client.get("/api/auth/me", headers=header).status_code == 401
    client.cookies.update(cookies)
    assert client.get("/api/auth/session").status_code == 401
    client.cookies.update(cookies)
    assert client.post("/api/auth/refresh").status_code == 401


def test_suspended_account_loses_access_at_once(client, as_user, ids):
    new_user(client, ids, "suspended", is_suspended=True)
    assert client.get("/api/auth/me", headers=as_user("suspended")).status_code == 401


def test_password_change_keeps_this_browser_and_ends_other_sessions(client, ids):
    new_user(client, ids, "changer")
    old = _login(client, "changer").json()["access_token"]
    new_password = "Different-Horse-43!"
    r = client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {old}"},
        json={"current_password": PASSWORD, "new_password": new_password},
    )
    assert r.status_code == 200, r.text
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/api/auth/me", headers=fresh).status_code == 200
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old}"}).status_code == 401
    assert _login(client, "changer").status_code == 401
    assert _login(client, "changer", new_password).status_code == 200


def test_admin_without_mfa_is_sent_to_enrolment(client, as_user):
    r = client.get("/api/users/", headers=as_user("admin", mfa=False))
    assert (r.status_code, r.headers.get("x-mfa-required")) == (403, "1")


@pytest.mark.parametrize("name, app_uses_qr_algorithm", [("second", True), ("third", False)])
def test_mfa_enrolment_sign_in_and_recovery_code(client, ids, name, app_uses_qr_algorithm):
    new_user(client, ids, name, role=Role.admin)
    header = {"Authorization": f"Bearer {_login(client, name).json()['access_token']}"}
    enrolled = client.post("/api/mfa/enroll", headers=header, params={"device_name": "Phone"}).json()
    totp = pyotp.parse_uri(enrolled["uri"]) if app_uses_qr_algorithm else pyotp.TOTP(enrolled["secret"])
    verified = client.post(
        "/api/mfa/verify", headers=header, json={"device_id": enrolled["device_id"], "code": totp.now()}
    ).json()

    def challenge(code):
        first = _login(client, name).json()
        assert first["mfa_required"] and "access_token" not in first
        return client.post("/api/auth/mfa-verify", json={"mfa_token": first["mfa_token"], "code": code})

    assert challenge("000000").status_code == 400
    session = challenge(totp.now())
    assert session.status_code == 200
    header = {"Authorization": f"Bearer {session.json()['access_token']}"}
    assert client.get("/api/users/", headers=header).status_code == 200

    code = verified["recovery_codes"][0]
    assert challenge(code).status_code == 200
    assert challenge(code).status_code == 400, "a recovery code works once"


# ── WebSockets ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/api/server/ws/stats",
        f"/api/security/ws/{VICTIM_SITE}",
        "/api/terminal/ws",
    ],
)
def test_websocket_refuses_missing_token(client, ids, path):
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(path):
        pass


def _ws(client, headers, path, origin="http://testserver"):
    client.cookies.set("access_token", headers["Authorization"].split()[1])
    return client.websocket_connect(path, headers={"Origin": origin})


def test_security_websocket_checks_the_owner(client, as_user):
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        _ws(client, as_user("other"), f"/api/security/ws/{VICTIM_SITE}"),
    ):
        pass
    assert refused.value.code == 4003


def test_websocket_uses_the_session_cookie_of_this_panel_only(client, as_user):
    with _ws(client, as_user("other"), "/api/server/ws/stats") as ws:
        assert set(ws.receive_json()) == {"cpu_percent", "mem_percent", "disk_percent"}
    for origin in ("https://evil.example.org", ""):
        with pytest.raises(WebSocketDisconnect), _ws(client, as_user("other"), "/api/server/ws/stats", origin):
            pass


def test_terminal_does_not_accept_a_session_token(client, as_user):
    token = as_user("root")["Authorization"].split()[1]
    for query in (f"token={token}", f"ws_token={token}"):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/api/terminal/ws?{query}"):
            pass


def test_terminal_token_opens_a_shell_without_the_panels_secrets(client, as_user):
    ws_token = client.get("/api/terminal/token", headers=as_user("root")).json()["ws_token"]
    with client.websocket_connect(f"/api/terminal/ws?ws_token={ws_token}") as ws:
        ws.send_text("echo key=[$SECRET_KEY] end\n")
        output = ""
        while "key=[]" not in output:
            output += ws.receive_text()
            assert os.environ["SECRET_KEY"] not in output


# ── Account erasure ───────────────────────────────────────────────────────────


def test_erasure_waits_for_the_grace_period(client, as_user, ids):
    now = datetime.now(timezone.utc)
    for name, due in (("waiting", now + timedelta(days=3)), ("due", now - timedelta(days=1))):
        user_id = new_user(client, ids, name, erasure_scheduled=due)

        async def request(user_id=user_id):
            async with AsyncSessionLocal() as db:
                db.add(DataSubjectRequest(user_id=user_id, request_type="erasure", status="processing"))
                await db.commit()

        client.portal.call(request)

    assert client.post("/api/compliance/erasure/confirm", headers=as_user("admin")).status_code == 200
    names = {u["id"]: u["username"] for u in client.get("/api/users/", headers=as_user("admin")).json()}
    assert names[ids["waiting"]] == "waiting"
    assert names[ids["due"]] == f"deleted_user_{ids['due']}"


# ── Panel to site container ───────────────────────────────────────────────────


@pytest.fixture(scope="module")
def site_api():
    """The real site container API, with its folders moved to a temporary one."""
    path = Path(__file__).parent.parent / "docker" / "site-template" / "container_api.py"
    spec = importlib.util.spec_from_file_location("container_api", path)
    module = importlib.util.module_from_spec(spec)
    with (
        mock.patch.dict(os.environ, CONTAINER_API_TOKEN=SITE_TOKEN, DOMAIN=VICTIM_SITE),
        mock.patch.object(Path, "mkdir"),
    ):
        spec.loader.exec_module(module)
    web_root = Path(_TMP.name) / "web"
    web_root.mkdir()
    module.PUBLIC_ROOT = module.AREA_ROOTS["public"] = web_root
    with mock.patch.object(module.shutil, "chown"):
        yield module


@pytest.fixture
def linked(site_api):
    """Send the panel's container calls to the real container API."""
    wsgi = httpx.WSGITransport(app=site_api.app, remote_addr="172.30.0.5")

    class Bridge(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await request.aread()

            def call():
                answer = wsgi.handle_request(
                    httpx.Request(request.method, request.url, headers=request.headers, content=request.content)
                )
                return httpx.Response(answer.status_code, headers=answer.headers, content=answer.read())

            return await asyncio.to_thread(call)

    real = httpx.AsyncClient.__init__

    def init(self, *args, **kwargs):
        real(self, *args, **{**kwargs, "transport": Bridge()})

    with mock.patch.object(httpx.AsyncClient, "__init__", init):
        yield site_api


def test_panel_and_container_agree_on_signatures(client, as_user, linked):
    files = f"/api/container/{VICTIM_SITE}/files"
    header = as_user("victim")
    name = "my page é+@x.html"
    r = client.post(f"{files}/write", json={"path": name, "content": "hi"}, headers=header)
    assert r.status_code == 200, r.text
    r = client.get(f"{files}/read", params={"path": name}, headers=header)
    assert (r.status_code, r.json().get("content")) == (200, "hi")
    assert name in client.get(files, headers=header).text
    assert client.delete(files, params={"path": name}, headers=header).status_code == 200
    assert client.get(f"{files}/read", params={"path": name}, headers=header).status_code == 404
    assert client.get(files, params={"path": "../../etc"}, headers=header).status_code == 400


def test_container_refuses_wrong_token_and_replay(linked):
    from app.http_client import sign_request

    http = linked.app.test_client()

    def call(token, request_id, signature):
        return http.get(
            "/info",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Request-Id": request_id,
                "X-Signature": signature,
            },
        ).status_code

    request_id, signature = sign_request(SITE_TOKEN, "GET", "/info")
    assert call(SITE_TOKEN, request_id, "0" * 64) == 403
    request_id, signature = sign_request(SITE_TOKEN, "GET", "/info")
    assert call(SITE_TOKEN, request_id, signature) == 200
    assert call(SITE_TOKEN, request_id, signature) == 403, "a request id works once"
    assert call("another-sites-token", *sign_request("another-sites-token", "GET", "/info")) == 403


@pytest.mark.parametrize("result,saved", [("clean", True), ("infected", False), ("scan_timeout", False)])
def test_upload_is_kept_only_when_scanned_clean(client, as_user, linked, result, saved):
    with mock.patch.object(linked, "_scan_upload", return_value=result):
        r = client.post(
            f"/api/container/{VICTIM_SITE}/files/upload",
            headers=as_user("victim"),
            files={"file": (f"{result}.txt", b"data")},
            data={"path": ""},
        )
    assert (r.status_code == 200) is saved
    assert (linked.PUBLIC_ROOT / f"{result}.txt").exists() is saved


def test_site_backup_restores_files_and_databases(client, as_user, linked, tmp_path):
    url = f"/api/container/{VICTIM_SITE}/site-backup"
    header = as_user("victim")
    page = linked.PUBLIC_ROOT / "restore me.html"
    page.write_text("before")
    commands = []
    real_run = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] in ("runuser", "chown"):
            commands.append((cmd, kwargs["stdin"].read() if "stdin" in kwargs else None))
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        return real_run(cmd, **kwargs)

    def dump(folder):
        (folder / "database-local.sql").write_text("SELECT 1;")
        return [folder / "database-local.sql"]

    # In the container the folder is called html, and restore looks for that name
    html = tmp_path / "html"
    html.mkdir()
    (html / "restore me.html").write_text("before")
    with (
        mock.patch.object(linked, "BACKUPS_DIR", tmp_path / "backups"),
        mock.patch.object(linked, "PUBLIC_ROOT", html),
        mock.patch.object(linked, "_dump_databases", dump),
        mock.patch.object(linked.subprocess, "run", run),
    ):
        created = client.post(f"{url}/create", json={"type": "website"}, headers=header)
        assert created.status_code == 200, created.text
        name = created.json()["filename"]
        archive = (tmp_path / "backups" / name).read_bytes()
        (html / "restore me.html").write_text("after")
        (html / "added later.php").write_text("x")

        restored = client.post(f"{url}/restore/{name}", headers=header)
        assert restored.json() == {"ok": True, "restored": ["database", "files"]}, restored.text
        assert [f.name for f in html.iterdir()] == ["restore me.html"]
        assert (html / "restore me.html").read_text() == "before"
        assert any(cmd[:3] == ["runuser", "-u", "www-data"] and sql == b"SELECT 1;" for cmd, sql in commands)

        for content, status in ((archive, 200), (b"not an archive", 400)):
            r = client.post(f"{url}/upload", headers=header, files={"file": ("backup.tar.gz", content)})
            assert r.status_code == status, r.text
    page.unlink()


# ── Docker client ─────────────────────────────────────────────────────────────


def test_docker_output_is_demultiplexed():
    def chunk(stream, data):
        return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data

    assert demux_stream(chunk(1, b"out ") + chunk(2, b"err")) == "out err"
    assert demux_stream(b"plain terminal output") == "plain terminal output"


def test_stdin_reaches_the_command_unchanged():
    cmd, env = _with_stdin(["cat"], 'it\'s $HOME\n"quoted"\n', None)
    result = subprocess.run(cmd, env={**os.environ, **env}, capture_output=True, text=True, check=True)
    assert result.stdout == 'it\'s $HOME\n"quoted"\n'


def test_port_check_works_without_ipv6(monkeypatch):
    """Containers usually have no IPv6. That must not make every port look taken."""
    import errno
    import socket

    from app.routers import docker_mgr

    real_bind = socket.socket.bind

    def bind(self, address):
        if self.family == socket.AF_INET6:
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")
        return real_bind(self, address)

    monkeypatch.setattr(socket.socket, "bind", bind)
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        assert not docker_mgr._port_is_free(port)
    assert docker_mgr._port_is_free(port)


@pytest.mark.parametrize("kind", ["main", "subdomain", "redirect"])
def test_dns_record_sets_are_unique(kind, tmp_path, monkeypatch):
    """PowerDNS refuses a change that names the same record set twice."""
    from types import SimpleNamespace

    from app import dns_helper
    from app.models.domain import DomainType

    monkeypatch.setattr(dns_helper, "DKIM_KEYS_DIR", tmp_path)
    domain = SimpleNamespace(name="records.example.com", domain_type=DomainType(kind))
    rrsets = dns_helper._build_rrsets(domain, "192.0.2.1", "mail.example.com")
    names = [(r["name"], r["type"]) for r in rrsets]
    assert len(names) == len(set(names))
    if kind == "main":
        caa = next(r for r in rrsets if r["type"] == "CAA")
        assert '0 issue "letsencrypt.org"' in [r["content"] for r in caa["records"]]


def test_docker_page_lists_sites_and_controls_any_container(client, as_user, monkeypatch):
    from app.routers import docker_mgr

    stopped = []

    async def containers(**_):
        return [{"Names": [f"/{docker_mgr.container_name(VICTIM_SITE)}"]}, {"Names": ["/webpanel_mysql"]}]

    async def stop(name):
        stopped.append(name)

    monkeypatch.setattr(docker_mgr, "dc_list_containers", containers)
    monkeypatch.setattr(docker_mgr, "stop_container", stop)
    listed = client.get("/api/docker/containers", headers=as_user("admin")).json()
    assert [c["domain"] for c in listed] == [VICTIM_SITE, None]
    for c in listed:
        r = client.post(f"/api/docker/containers/{c['name']}/action", headers=as_user("admin"), json={"action": "stop"})
        assert r.status_code == 200
    assert stopped == [c["name"] for c in listed]


def test_new_owner_of_a_deleted_name_gets_new_volumes(client, as_user):
    from app.routers import docker_mgr

    async def launch() -> list[str]:
        create = mock.AsyncMock()
        with (
            mock.patch.multiple(
                docker_mgr,
                provision_site_database=mock.AsyncMock(),
                create_container=create,
                start_container=mock.AsyncMock(),
                _allocate_port=mock.AsyncMock(return_value=10222),
            ),
            mock.patch("os.makedirs"),
        ):
            async with AsyncSessionLocal() as db:
                await docker_mgr.launch_site_container(db, "reused.example.org", "8.2")
        return [bind.split(":")[0] for bind in create.call_args.kwargs["volumes"] if not bind.startswith("/")]

    def register_and_launch(owner: str) -> list[str]:
        with mock.patch.multiple(
            "app.routers.domains",
            provision_domain_dns=mock.AsyncMock(),
            notify_push=mock.Mock(),
            _localdns_sync_bg=mock.Mock(),
            _create_container_for_domain=mock.Mock(),
            spawn=mock.Mock(),
        ):
            created = client.post("/api/domains/", json={"name": "reused.example.org"}, headers=as_user(owner))
        assert created.status_code == 201, created.text
        volumes = asyncio.run(launch())
        assert volumes == asyncio.run(launch()), "a new container for the same site must keep its data"

        async def remove():
            async with AsyncSessionLocal() as db:
                await db.delete(await db.get(Domain, created.json()["id"]))
                await db.commit()

        asyncio.run(remove())
        return volumes

    first, second = register_and_launch("victim"), register_and_launch("other")
    assert first and not set(first) & set(second)
