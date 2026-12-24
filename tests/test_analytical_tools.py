"""Phase 2: verify SQL tool outputs, query-level permissions and feedback routing."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agents
from investigation.analytics import available_operations, execute_operation
from watcher import deterministic as watcher
from tests.test_investigation import VP, ENG, setup_model, verdict

ANCHOR = agents.ANOMALY_TIMESTAMP


def request(conf, operation):
    data = json.loads(verdict(conf))
    data["analysis_requests"] = [operation]
    return json.dumps(data)


def test_gateway_profile_is_read_only_aggregate():
    r = execute_operation("gateway_incident_profile", ENG, ANCHOR)
    assert r.status == "ok" and r.source_table == "platform_telemetry"
    assert r.values["incident"]["peak_timeout_errors"] == 500
    assert r.values["before"]["observed_minutes"] == 7
    assert r.values["after"]["observed_minutes"] == 8
    assert "retrospective" in r.scope


def test_latency_summary_retains_sparse_history():
    r = execute_operation("latency_history_summary", ENG, ANCHOR)
    assert r.status == "ok" and r.values["calendar_days"] == 3
    assert r.values["max_hourly_p99_ms"] == 3450
    assert "not the pooled p99" in r.note


def test_billing_summary_exec_authorised():
    r = execute_operation("billing_exposure_summary", VP, ANCHOR)
    assert r.status == "ok" and r.values["baseline_days"] == 27
    assert r.values["incident_failed_usd"] == 45000
    assert r.values["baseline_failed_usd"] == 452.78


def test_restricted_query_is_never_opened(monkeypatch):
    def disallowed():
        raise AssertionError("database must not be opened")
    monkeypatch.setattr(watcher, "_connect", disallowed)
    r = execute_operation("billing_exposure_summary", ENG, ANCHOR)
    assert r.status == "denied" and not r.values
    assert "billing_exposure_summary" not in available_operations(ENG)
    assert "billing_exposure_summary" in available_operations(VP)
    unknown = execute_operation("DROP TABLE billing_mrr", VP, ANCHOR)
    assert unknown.status == "denied" and not unknown.values


def test_missing_customer_data_does_not_invent_breakdown():
    r = execute_operation("customer_churn_breakdown", VP, ANCHOR)
    assert r.status == "unavailable" and r.values == {}
    assert "absent" in r.note


def test_quantitative_feedback_reaches_next_arbitration_and_action(monkeypatch):
    calls = setup_model(monkeypatch, [request(75, "gateway_incident_profile"), verdict(82)])
    r = agents.run_diagnostic_pipeline(ENG, 1)
    assert r.status == "success" and len(r.investigation_trace) == 2
    assert r.analytical_results[0]["values"]["incident"]["peak_timeout_errors"] == 500
    assert '"analytical_results":' in calls[1][1]
    assert '"peak_timeout_errors": 500' in calls[1][1]
    assert '"peak_timeout_errors": 500' in calls[-1][1]
    assert '"mrr":' not in calls[-1][1]
    assert r.investigation_trace[1]["new_evidence_ids"] == []


def test_restricted_analytical_request_blocks_action(monkeypatch):
    calls = setup_model(monkeypatch, [request(95, "billing_exposure_summary")])
    r = agents.run_diagnostic_pipeline(ENG, 1)
    assert r.status == "abstain" and r.structured_action is None
    assert r.investigation_stop == "analytical_data_unavailable"
    assert r.analytical_results[0]["status"] == "denied"
    assert len(calls) == 1


def test_repeated_operation_cannot_loop(monkeypatch):
    calls = setup_model(monkeypatch, [request(80, "gateway_incident_profile"), request(95, "gateway_incident_profile")])
    r = agents.run_diagnostic_pipeline(VP, 1, max_rounds=5)
    assert r.status == "abstain" and len(r.analytical_results) == 1 and len(calls) == 2


def test_unknown_model_operation_fails_closed(monkeypatch):
    calls = setup_model(monkeypatch, [request(90, "SELECT * FROM billing_mrr")])
    r = agents.run_diagnostic_pipeline(VP, 1)
    assert r.status == "abstain" and r.investigation_stop == "invalid_arbitration"
    assert len(calls) == 1


def test_analytics_demo_in_replay_runs_real_sql():
    r = agents.run_diagnostic_pipeline(VP, 1, use_live_mode=False, replay_analytics_demo=True)
    assert r.status == "success" and r.telemetry["mode"] == "replay"
    assert len(r.investigation_trace) == 2
    assert r.analytical_results[0]["status"] == "ok"


def test_ui_replay_analytical_trace(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=90).run()
    at.radio[1].set_value("Replay").run()
    next(c for c in at.checkbox if c.label == "Replay demo: request analytical check").set_value(True).run()
    at.button[0].click().run()
    assert not at.exception and not at.error
    assert any("Investigation rounds" in e.label for e in at.expander)
    r = at.session_state["diagnostic_result"]
    assert r["status"] == "success" and len(r["investigation_trace"]) == 2
    assert r["analytical_results"][0]["operation"] == "gateway_incident_profile"
