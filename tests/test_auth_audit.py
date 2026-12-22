"""Authentication, roles, the audit log and retention."""

import json
import sqlite3
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from docintel.api.app import create_app
from docintel.api.auth import Authenticator, new_key
from docintel.api.jobs import JobStore
from docintel.cli import main as cli_main

from .conftest import case_pdf, make_settings
from .test_api_and_eval import upload, wait_done

ISSUER, AUDIENCE = "https://sso.bank.example.com", "docintel"
IDP_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ROLE_MAP = {"AP-Clerks": "uploader", "AP-Reviewers": "reviewer", "Audit": "auditor"}


class FakeJwks:
    """Stands in for the identity provider's published keys."""

    def get_signing_key_from_jwt(self, _):
        return jwt.PyJWK.from_dict(
            json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(IDP_KEY.public_key())) | {"alg": "RS256"}
        )


def token(key=IDP_KEY, alg="RS256", **claims) -> str:
    base = {"iss": ISSUER, "aud": AUDIENCE, "sub": "u1", "exp": time.time() + 60, "email": "ana@bank.example.com",
            "roles": ["AP-Reviewers"]}  # fmt: skip
    return jwt.encode({k: v for k, v in (base | claims).items() if v is not None}, key, algorithm=alg)


@pytest.fixture
def keys():
    return {role: new_key() for role in ("uploader", "reviewer", "auditor", "admin")}


@pytest.fixture
def bank(tmp_path, keys):
    settings = make_settings(
        data_dir=tmp_path / "rt", oidc_issuer=ISSUER, oidc_audience=AUDIENCE, oidc_jwks_url=f"{ISSUER}/keys",
        oidc_role_map=ROLE_MAP, api_keys=[{"name": f"{r}-app", "role": r, "sha256": h} for r, (_, h) in keys.items()],
    )  # fmt: skip
    with TestClient(create_app(settings, auth=Authenticator(settings, jwks=FakeJwks()))) as c:
        yield c


def as_(keys, role):
    return {"X-API-Key": keys[role][0]}


def sso(**claims):
    return {"Authorization": f"Bearer {token(**claims)}"}


def test_every_v1_route_requires_a_caller(bank):
    for route in bank.app.routes:
        if route.path.startswith("/v1"):
            for method in route.methods - {"HEAD"}:
                r = bank.request(method, route.path.replace("{job_id}", "x"), params={"reason": "test"})
                assert r.status_code == 401, (method, route.path)


def test_roles(bank, keys):
    assert bank.get("/v1/info", headers=as_(keys, "uploader")).json()["you"] == {
        "name": "uploader-app",
        "role": "uploader",
    }
    job = bank.post("/v1/jobs", files=upload(), headers=as_(keys, "uploader")).json()["job_id"]
    review = {"action": "reject"}
    assert bank.post(f"/v1/jobs/{job}/review", json=review, headers=as_(keys, "uploader")).status_code == 403
    assert bank.post("/v1/extract", files=upload(), headers=as_(keys, "auditor")).status_code == 403
    assert bank.get("/v1/audit", headers=as_(keys, "reviewer")).status_code == 403
    assert (
        bank.delete(f"/v1/jobs/{job}", params={"reason": "request"}, headers=as_(keys, "reviewer")).status_code == 403
    )


def test_sso_decides_the_role_and_signs_the_review(bank):
    job = bank.post("/v1/jobs", files=upload("m.pdf", "defect_math_total"), headers=sso(roles="AP-Clerks")).json()[
        "job_id"
    ]
    deadline = time.time() + 30
    while bank.get(f"/v1/jobs/{job}", headers=sso()).json()["state"] != "done" and time.time() < deadline:
        time.sleep(0.05)
    r = bank.post(f"/v1/jobs/{job}/review", json={"action": "approve", "reviewer": "someone else"}, headers=sso())
    assert r.status_code == 200 and r.json()["review"]["reviewer"] == "ana@bank.example.com"
    log = bank.get("/v1/audit", params={"job_id": job}, headers=sso(roles=["Audit"])).json()
    assert [(e["actor"], e["action"]) for e in log["entries"]] == [
        ("ana@bank.example.com", "document.submitted"), ("ana@bank.example.com", "job.approved")]  # fmt: skip
    assert log["chain"]["ok"]


@pytest.mark.parametrize(
    ("claims", "status"),
    [
        ({"exp": time.time() - 60}, 401),
        ({"exp": None}, 401),
        ({"aud": "another-app"}, 401),
        ({"iss": "https://evil.example.com"}, 401),
        ({"key": rsa.generate_private_key(public_exponent=65537, key_size=2048)}, 401),
        ({"key": "x" * 40, "alg": "HS256"}, 401),
        ({"key": None, "alg": "none"}, 401),
        ({"roles": ["Marketing"]}, 403),
        ({"roles": None}, 403),
    ],
)
def test_bad_tokens(bank, claims, status):
    assert bank.get("/v1/info", headers=sso(**claims)).status_code == status


def test_without_authentication_only_this_machine_is_served(tmp_path, capsys, monkeypatch):
    app = create_app(make_settings(data_dir=tmp_path / "rt"))
    with TestClient(app, client=("203.0.113.9", 1)) as c:
        assert c.get("/healthz").status_code == 200 and c.get("/v1/info").status_code == 403
    monkeypatch.chdir(tmp_path)  # no .env here
    for name in ("DOCINTEL_API_KEY", "DOCINTEL_API_KEYS", "DOCINTEL_OIDC_ISSUER"):
        monkeypatch.delenv(name, raising=False)
    assert cli_main(["--provider", "rules", "serve", "--host", "0.0.0.0"]) == 2
    assert "refusing" in capsys.readouterr().err


def test_bad_configuration_is_refused():
    with pytest.raises(ValueError, match="unknown role"):
        Authenticator(make_settings(api_keys=[{"name": "x", "role": "boss", "sha256": "0" * 64}]))
    with pytest.raises(ValueError, match="AUDIENCE"):
        Authenticator(make_settings(oidc_issuer=ISSUER, oidc_jwks_url="https://x"))


def test_audit_log_is_append_only_and_tamper_evident(tmp_path):
    store = JobStore(tmp_path / "j.sqlite3")
    for i in range(3):
        store.audit("ana", "document.viewed", f"job{i}")
    assert store.verify_audit()["entries"] == 3
    raw = sqlite3.connect(tmp_path / "j.sqlite3")
    for sql in ("UPDATE audit SET actor='eva'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute(sql)
    raw.executescript("DROP TRIGGER audit_no_update; UPDATE audit SET actor='eva' WHERE id=2;")  # someone with the file
    assert store.verify_audit() | {"head": ""} == {"ok": False, "entries": 1, "broken_at": 2, "head": ""}


def test_erasing_removes_the_file_and_the_data_but_not_the_audit(bank, keys, tmp_path):
    h = as_(keys, "admin")
    job = bank.post("/v1/jobs", files=upload(), headers=h).json()["job_id"]
    bank.headers.update(h)
    wait_done(bank, job)
    assert len(list((tmp_path / "rt/uploads").iterdir())) == 1
    assert bank.delete(f"/v1/jobs/{job}").status_code == 422  # a reason is required
    assert bank.delete(f"/v1/jobs/{job}", params={"reason": "request of the data subject"}).status_code == 204
    assert bank.get(f"/v1/jobs/{job}").status_code == 404 and not list((tmp_path / "rt/uploads").iterdir())
    last = bank.get("/v1/audit", params={"job_id": job}).json()["entries"][-1]
    assert (last["actor"], last["action"], last["detail"]) == (
        "admin-app",
        "job.erased",
        {"reason": "request of the data subject"},
    )


def test_retention_keeps_what_nobody_reviewed(tmp_path, monkeypatch, capsys):
    store = JobStore(tmp_path / "jobs.sqlite3")
    ids = {}
    rows = [
        ("old", "done", "auto_approved", None, 100),
        ("new", "done", "auto_approved", None, 5),
        ("waiting", "done", "needs_review", None, 100),
        ("reviewed", "done", "needs_review", "{}", 100),
        ("failed", "failed", None, None, 100),
    ]
    for name, state, decision, review, age in rows:
        f = tmp_path / f"{name}.bin"
        f.write_bytes(case_pdf("digital_classic_a")[0][:100])
        ids[name] = store.create(name, "0", f)
        store._exec("UPDATE jobs SET state=?, decision=?, review=?, updated_at=datetime('now', ?) WHERE id=?",
                    (state, decision, review, f"-{age} days", ids[name]))  # fmt: skip
    monkeypatch.setenv("DOCINTEL_DATA_DIR", str(tmp_path))
    assert cli_main(["purge", "--days", "90", "--dry-run"]) == 0
    assert "would erase 3" in capsys.readouterr().out and store.get(ids["old"])
    assert store.purge(90, "test") == {"erased": 3, "waiting_for_review": 1}
    assert {n for n, i in ids.items() if store.get(i)} == {"new", "waiting"}
    assert {p.stem for p in tmp_path.glob("*.bin")} == {"new", "waiting"}
    assert cli_main(["audit"]) == 0
