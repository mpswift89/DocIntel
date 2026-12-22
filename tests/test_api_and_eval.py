"""HTTP API (TestClient) and the evaluation harness."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from docintel.api.app import create_app
from docintel.cli import main as cli_main
from docintel.evaluation import evaluate, field_correct, gate, render_markdown
from docintel.synth import generate_dataset

from .conftest import case_pdf, make_settings


@pytest.fixture
def client(tmp_path):
    settings = make_settings(data_dir=tmp_path / "rt", max_upload_mb=1)
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def secured(tmp_path):
    settings = make_settings(data_dir=tmp_path / "rt", api_key="s3cret-test")
    with TestClient(create_app(settings)) as c:
        yield c


def upload(name="doc.pdf", case="digital_classic_a"):
    data, _ = case_pdf(case)
    return {"file": (name, data, "application/pdf")}


def test_health_and_info(client):
    assert client.get("/healthz").json()["status"] == "ok"
    ready = client.get("/readyz")
    assert ready.json()["checks"]["llm"]["ok"] is True
    info = client.get("/v1/info").json()
    assert info["provider"] == "rules"
    assert {f["name"] for f in info["fields"]} >= {"total", "invoice_number"}
    assert "x-request-id" in client.get("/healthz").headers


def test_sync_extract(client):
    r = client.post("/v1/extract", files=upload())
    assert r.status_code == 200, r.text
    body = r.json()
    _, truth = case_pdf("digital_classic_a")
    assert body["fields"]["total"]["value"] == truth["fields"]["total"]
    assert body["decision"]["status"] in ("auto_approved", "needs_review")
    assert body["fields"]["total"]["citation"]["bbox"]["x1"] > 0


def test_rejects_unsupported_and_oversized(client):
    r = client.post("/v1/extract", files={"file": ("a.zip", b"PK\x03\x04 nope", "application/zip")})
    assert r.status_code == 415 and r.json()["error"]["code"] == "unsupported_document"
    r = client.post("/v1/extract", files={"file": ("big.pdf", b"%PDF-" + b"0" * (1024 * 1024 + 10), "application/pdf")})
    assert r.status_code == 413
    r = client.post("/v1/extract", files={"file": ("bad.pdf", b"%PDF-1.7 broken", "application/pdf")})
    assert r.status_code == 422


def test_api_key(secured):
    assert secured.get("/healthz").status_code == 200  # probes stay open
    assert secured.get("/v1/info").status_code == 401
    assert secured.get("/v1/info", headers={"X-API-Key": "wrong"}).status_code == 401
    assert secured.get("/v1/info", headers={"X-API-Key": "s3cret-test"}).status_code == 200


def wait_done(client, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/v1/jobs/{job_id}").json()
        if job["state"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_async_jobs_review_queue(client):
    accepted = client.post("/v1/jobs", files=upload("bad-math.pdf", "defect_math_total"))
    assert accepted.status_code == 202
    job_id = accepted.json()["job_id"]
    job = wait_done(client, job_id)
    assert job["state"] == "done" and job["decision"] == "needs_review"
    assert job["result"]["decision"]["status"] == "needs_review"

    queue = client.get("/v1/jobs", params={"decision": "needs_review", "reviewed": False}).json()
    assert [j["job_id"] for j in queue] == [job_id]
    assert client.get(f"/v1/jobs/{job_id}/document").content.startswith(b"%PDF")

    bad = client.post(f"/v1/jobs/{job_id}/review", json={"action": "approve", "reviewer": "qa",
                                                         "corrections": {"nonsense": "1"}})  # fmt: skip
    assert bad.status_code == 422
    r = client.post(f"/v1/jobs/{job_id}/review", json={"action": "approve", "reviewer": "qa",
                                                       "corrections": {"total": "1.00"}, "note": "ok"})  # fmt: skip
    assert r.status_code == 200
    review = r.json()["review"]
    assert review["final_values"]["total"] == "1.00" and review["pipeline_decision"] == "needs_review"
    assert client.get("/v1/jobs", params={"decision": "needs_review", "reviewed": False}).json() == []
    assert client.get("/v1/jobs/nope").status_code == 404


def test_failed_job_records_error(client):
    job_id = client.post("/v1/jobs", files={"file": ("x.pdf", b"%PDF-1.7 broken", "application/pdf")}).json()["job_id"]
    job = wait_done(client, job_id)
    assert job["state"] == "failed" and job["error"]["code"] == "corrupt_document"
    assert client.post(f"/v1/jobs/{job_id}/review", json={"action": "reject", "reviewer": "qa"}).status_code == 409


# -- evaluation ------------------------------------------------------------------------------------


def test_field_comparison_rules():
    assert field_correct("vendor_name", "Harbor & Pine Hardware.", "harbor & pine hardware")
    assert field_correct("total", "130.4", "130.40")
    assert field_correct("discount", "-10.00", "10.00")
    assert field_correct("due_date", None, None)
    assert not field_correct("due_date", "2026-01-01", None)


def test_eval_on_digital_subset_passes_gates(tmp_path):
    data_dir = tmp_path / "synthetic"
    generate_dataset(data_dir)
    ids = ["digital_classic_a", "digital_receipt_dr", "defect_math_total", "defect_missing_number",
           "defect_not_invoice"]  # fmt: skip
    report = evaluate(data_dir, make_settings(llm_provider="rules"), ids=ids)
    m = report["metrics"]
    assert m["documents"] == 5 and m["errors"] == 0
    assert m["unsafe_auto_approvals"] == 0
    assert m["must_review_recall"] == 1.0
    assert gate(report, 0.9) == []
    assert "Unsafe auto-approvals" in render_markdown(report)


def test_gate_reports_failures():
    report = {"metrics": {"unsafe_auto_approvals": 2, "must_review_recall": 0.5, "errors": 0, "field_accuracy": 0.7},
              "unsafe_documents": ["a", "b"]}  # fmt: skip
    failures = gate(report, 0.9)
    assert len(failures) == 3


def test_cli_synth_extract_and_eval(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("DOCINTEL_LLM_PROVIDER", "rules")
    out = tmp_path / "syn"
    assert cli_main(["synth", "--out", str(out)]) == 0
    assert (out / "manifest.json").exists()
    assert "wrote 29 documents" in capsys.readouterr().out
    assert cli_main(["extract", str(out / "digital_receipt_dr.pdf"), "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["document_type"] == "invoice"
    code = cli_main(["eval", "--data", str(out), "--out", str(tmp_path / "reports"), "--ids", "digital_receipt_dr",
                     "defect_math_total", "--gate"])  # fmt: skip
    assert code == 0
    assert list((tmp_path / "reports").glob("eval-rules-*.md"))
