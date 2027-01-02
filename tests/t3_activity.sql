-- Minimal projection columns used by the offline updater and deployment VM tests.
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_threads (
    thread_id TEXT PRIMARY KEY, deleted_at TEXT, payload_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_runs (
    run_id TEXT PRIMARY KEY, thread_id TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_nodes (thread_id TEXT, run_id TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_provider_sessions (thread_id TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_provider_turns (thread_id TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_runtime_requests (thread_id TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_subagents (
    thread_id TEXT, status TEXT, payload_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_turn_items (
    thread_id TEXT, run_id TEXT, type TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS orchestration_v2_projection_provider_threads (
    thread_id TEXT, status TEXT, payload_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS orchestration_v2_effect_outbox (thread_id TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS workflow_runs (status TEXT);
CREATE TABLE IF NOT EXISTS pending_settle_scripts (thread_id TEXT);
