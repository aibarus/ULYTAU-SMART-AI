from tests.api.helpers import ADMIN, CAMERA, make_user


def test_setup_flow(client):
    assert client.get("/api/setup/status").json() == {"needs_setup": True}
    r = client.post("/api/setup", json={**ADMIN, "language": "ru", "modules": ["parking"]})
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["role"] == "admin" and body["user"]["language"] == "ru"
    assert client.get("/api/setup/status").json() == {"needs_setup": False}
    # only once
    assert client.post("/api/setup", json=ADMIN).status_code == 409
    s = client.get("/api/settings", headers={"Authorization": f"Bearer {body['token']}"}).json()
    assert s["modules_enabled"] == ["parking"] and s["language_default"] == "ru"


def test_login(api):
    c = api.c
    assert c.post("/api/login", json={"username": "admin", "password": "nope"}).status_code == 401
    assert c.post("/api/login", json={"username": "ghost", "password": "x"}).status_code == 401
    r = c.post("/api/login", json={"username": "admin", "password": ADMIN["password"]})
    assert r.status_code == 200
    assert set(r.json()["user"]) == {"id", "username", "role", "language"}


def test_requires_token(api):
    anon = api.as_(None)
    assert anon.get("/api/cameras").status_code == 401
    assert anon.get("/api/cameras", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert api.get("/api/cameras").status_code == 200
    # query-string token works on any route
    assert anon.get(f"/api/cameras?token={api.token}").status_code == 200


def test_roles(api):
    op = make_user(api, "op", "operator")
    viewer = make_user(api, "view", "viewer")
    # viewer reads, cannot write
    assert viewer.get("/api/cameras").status_code == 200
    assert viewer.post("/api/cameras", json=CAMERA).status_code == 403
    # operator writes cameras but cannot manage users, keys or settings
    assert op.post("/api/cameras", json=CAMERA).status_code == 201
    assert op.get("/api/users").status_code == 403
    assert op.post("/api/api-keys", json={"name": "x", "scope": "read"}).status_code == 403
    assert op.put("/api/settings", json={"mrp_kzt": 1}).status_code == 403
    # module routers: viewers read, operators write
    assert viewer.get("/api/yellow_line/ping").status_code == 200
    assert viewer.post("/api/yellow_line/poke").status_code == 403
    assert op.post("/api/yellow_line/poke").status_code == 200
    assert api.as_(None).get("/api/yellow_line/ping").status_code == 401


def test_users_crud(api):
    users = api.get("/api/users").json()
    assert [u["username"] for u in users] == ["admin"]
    r = api.post("/api/users", json={"username": "op", "password": "pass-1234", "role": "operator", "language": "en"})
    uid = r.json()["id"]
    assert api.post("/api/users", json={"username": "op", "password": "pass-1234", "role": "viewer"}).status_code == 409
    assert api.post("/api/users", json={"username": "x", "password": "pass-1234", "role": "boss"}).status_code == 422
    r = api.put(f"/api/users/{uid}", json={"role": "viewer"})
    assert r.json()["role"] == "viewer"
    # last admin protected, self-delete refused
    assert api.put("/api/users/1", json={"role": "viewer"}).status_code == 409
    assert api.delete("/api/users/1").status_code == 409
    assert api.delete(f"/api/users/{uid}").status_code == 204
    assert len(api.get("/api/users").json()) == 1


def test_me(api):
    r = api.put("/api/users/me", json={"language": "en"})
    assert r.status_code == 200 and r.json()["language"] == "en"
    assert api.put("/api/users/me", json={"language": "de"}).status_code == 422
    assert api.put("/api/users/me", json={"password": "new-pass-1"}).status_code == 200
    assert api.c.post("/api/login", json={"username": "admin", "password": "new-pass-1"}).status_code == 200
    me = api.get("/api/users/me").json()
    assert me["language"] == "en"


def test_api_keys(api):
    r = api.post("/api/api-keys", json={"name": "Табло", "scope": "read"})
    assert r.status_code == 201
    key = r.json()["key"]
    assert key.startswith("ck_")
    listed = api.get("/api/api-keys").json()
    assert len(listed) == 1 and "key" not in listed[0] and listed[0]["last_used_ts"] is None
    k = api.as_(None)
    assert k.get("/api/cameras", headers={"X-API-Key": key}).status_code == 200
    assert k.get("/api/cameras", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    # read scope cannot write
    assert k.post("/api/cameras", json=CAMERA, headers={"X-API-Key": key}).status_code == 403
    assert api.get("/api/api-keys").json()[0]["last_used_ts"] is not None
    assert api.delete(f"/api/api-keys/{listed[0]['id']}").status_code == 204
    assert k.get("/api/cameras", headers={"X-API-Key": key}).status_code == 401
    ingest = api.post("/api/api-keys", json={"name": "ingest", "scope": "ingest"}).json()["key"]
    assert k.post("/api/cameras", json=CAMERA, headers={"X-API-Key": ingest}).status_code == 201


def test_localhost_signs_in_without_password_but_lan_does_not(app, api):
    from fastapi.testclient import TestClient

    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        r = local.post("/api/login/local")
        assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
        tok = r.json()["token"]
        assert local.get("/api/cameras", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    with TestClient(app, client=("192.168.1.50", 50000)) as lan:
        assert lan.post("/api/login/local").status_code == 403
    api.put("/api/settings", json={"auth": {"local_auto_login": False}})
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        assert local.post("/api/login/local").status_code == 403
