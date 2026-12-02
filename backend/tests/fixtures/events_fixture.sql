-- Synthetic events.db used by backend tests (schema = SPEC section 5.2).
-- Metrics: 60 minutes starting 2026-10-30T21:00:00Z (= 2026-10-31 02:30 IST), peak at minute 28
-- (02:58 IST). Events cluster around the peak. Epoch base: 1793394000 s.

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           INTEGER NOT NULL,
  topic        TEXT NOT NULL CHECK (topic IN
                 ('cpu','memory','disk','network','services','kernel','process','security')),
  severity     TEXT NOT NULL CHECK (severity IN ('info','warning','error','critical')),
  source       TEXT NOT NULL,
  type         TEXT NOT NULL,
  unit         TEXT,
  pid          INTEGER,
  process_name TEXT,
  message      TEXT NOT NULL,
  count        INTEGER NOT NULL DEFAULT 1,
  fields_json  TEXT,
  context_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_topic_ts ON events(topic, ts);
CREATE INDEX IF NOT EXISTS idx_events_ts       ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_unit_ts  ON events(unit, ts);
CREATE INDEX IF NOT EXISTS idx_events_sev_ts   ON events(severity, ts);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
  message, unit, process_name, content='events', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
  INSERT INTO events_fts(rowid, message, unit, process_name)
  VALUES (new.id, new.message, new.unit, new.process_name);
END;
CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
  INSERT INTO events_fts(events_fts, rowid, message, unit, process_name)
  VALUES ('delete', old.id, old.message, old.unit, old.process_name);
END;
CREATE TRIGGER IF NOT EXISTS events_au AFTER UPDATE ON events BEGIN
  INSERT INTO events_fts(events_fts, rowid, message, unit, process_name)
  VALUES ('delete', old.id, old.message, old.unit, old.process_name);
  INSERT INTO events_fts(rowid, message, unit, process_name)
  VALUES (new.id, new.message, new.unit, new.process_name);
END;

CREATE TABLE IF NOT EXISTS metrics_1m (
  ts_minute              INTEGER PRIMARY KEY,
  samples                INTEGER NOT NULL,
  cpu_pct_avg REAL, cpu_pct_max REAL,
  load1_avg   REAL, load1_max   REAL,
  mem_used_pct_avg REAL, mem_used_pct_max REAL,
  mem_avail_mb_min REAL, swap_used_mb_max  REAL,
  psi_cpu_some_max REAL,
  psi_mem_some_max REAL, psi_mem_full_max REAL,
  psi_io_some_max  REAL, psi_io_full_max  REAL,
  disk_read_kbps_avg REAL,  disk_read_kbps_max REAL,
  disk_write_kbps_avg REAL, disk_write_kbps_max REAL,
  disk_util_pct_max REAL,
  disk_used_pct_max REAL,
  net_rx_kbps_avg REAL, net_rx_kbps_max REAL,
  net_tx_kbps_avg REAL, net_tx_kbps_max REAL,
  net_errdrop_total INTEGER,
  top_cpu_json TEXT,
  top_mem_json TEXT
);

CREATE TABLE IF NOT EXISTS inventory (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);

INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1'), ('daemon_version', 'test');
INSERT INTO inventory(key, value) VALUES
  ('hostname', 'testbox'), ('kernel', '6.1.0'), ('cpu_count', '4'), ('mem_total_mb', '7900');

WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 59)
INSERT INTO metrics_1m (
  ts_minute, samples,
  cpu_pct_avg, cpu_pct_max, load1_avg, load1_max,
  mem_used_pct_avg, mem_used_pct_max, mem_avail_mb_min, swap_used_mb_max,
  psi_cpu_some_max, psi_mem_some_max, psi_mem_full_max, psi_io_some_max, psi_io_full_max,
  disk_read_kbps_avg, disk_read_kbps_max, disk_write_kbps_avg, disk_write_kbps_max,
  disk_util_pct_max, disk_used_pct_max,
  net_rx_kbps_avg, net_rx_kbps_max, net_tx_kbps_avg, net_tx_kbps_max, net_errdrop_total,
  top_cpu_json, top_mem_json
)
SELECT
  1793394000 + i * 60, 6,
  30 + (i % 10),
  CASE i WHEN 28 THEN 97.0 WHEN 27 THEN 95.0 WHEN 29 THEN 94.0 ELSE 40.0 + (i % 7) END,
  2.0,
  CASE i WHEN 28 THEN 6.2 ELSE 2.5 END,
  60.0,
  CASE i WHEN 28 THEN 95.0 ELSE 62.0 END,
  CASE i WHEN 28 THEN 390.0 ELSE 3000.0 END,
  CASE i WHEN 28 THEN 812.0 ELSE 0.0 END,
  CASE i WHEN 28 THEN 40.0 ELSE 5.0 END,
  CASE i WHEN 28 THEN 31.0 ELSE 1.0 END,
  CASE i WHEN 28 THEN 8.2 ELSE 0.0 END,
  CASE i WHEN 28 THEN 31.0 ELSE 2.0 END,
  CASE i WHEN 28 THEN 12.0 ELSE 0.0 END,
  100.0, 200.0, 300.0,
  CASE i WHEN 28 THEN 90500.0 ELSE 500.0 END,
  CASE i WHEN 28 THEN 97.0 ELSE 10.0 END,
  71.0,
  20.0, 50.0, 10.0, 30.0,
  CASE i WHEN 41 THEN 7 ELSE 0 END,
  CASE i WHEN 28
    THEN '[{"pid":4211,"name":"java","cpu_pct":87.2,"rss_mb":6120.4,"threads":42,"state":"R"},{"pid":4300,"name":"backup.sh","cpu_pct":40.0,"rss_mb":12.0,"threads":1,"state":"R"}]'
    ELSE '[{"pid":1,"name":"systemd","cpu_pct":0.3,"rss_mb":20.0,"threads":1,"state":"S"}]' END,
  CASE i WHEN 28
    THEN '[{"pid":4211,"name":"java","cpu_pct":87.2,"rss_mb":6120.4,"threads":42,"state":"R"}]'
    ELSE '[{"pid":900,"name":"postgres","cpu_pct":1.0,"rss_mb":300.0,"threads":4,"state":"S"}]' END
FROM n;

-- Event older than the main window (21:00Z - 3h), warning on memory.
INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message, count)
VALUES (4400, 1793383200000, 'memory', 'warning', 'collector', 'memory_low', NULL, NULL, NULL,
        'Memory low: MemAvailable 9.0% for 15 s', 1);

-- Informational noise (must not appear in the notable-events list).
INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message)
VALUES (4401, 1793394600000, 'kernel', 'info', 'journald', 'log', NULL, NULL, NULL,
        'usb 1-1: new high-speed USB device number 4'),
       (4402, 1793395200000, 'security', 'info', 'journald', 'sudo_used', NULL, NULL, 'sudo',
        'sudo: alice : TTY=pts/0 ; USER=root');

INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message, count)
VALUES (4410, 1793394900000, 'security', 'warning', 'journald', 'auth_failure', 'ssh.service', 811,
        'sshd', 'Failed password for root from 10.0.0.5 port 4022', 5);

INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message, context_json)
VALUES (4411, 1793395620000, 'cpu', 'warning', 'trigger', 'cpu_high', NULL, NULL, NULL,
        'CPU high: 95% for 15 s',
        '{"captured_at":1793395620123,"top_cpu":[{"pid":4211,"name":"java","cpu_pct":87.2,"rss_mb":6120.4,"threads":42,"state":"R"},{"pid":4300,"name":"backup.sh","cpu_pct":40.0,"rss_mb":12.0,"threads":1,"state":"R"}],"psi":{"cpu_some":40.0,"mem_some":31.0,"mem_full":8.2},"memory":{"total_mb":7900,"avail_mb":390,"swap_used_mb":812},"load":{"l1":6.2,"l5":4.1,"l15":2.0},"recent_logs":["02:58:10 kernel: java invoked oom-killer","02:58:11 kernel: Out of memory: Killed process 4211 (java)"]}');

INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message, context_json)
VALUES (4412, 1793395691000, 'memory', 'critical', 'journald', 'oom_kill', NULL, 4211, 'java',
        'Process java (pid 4211) was OOM-killed',
        '{"captured_at":1793395691100,"top_cpu":[{"pid":4211,"name":"java","cpu_pct":87.2,"rss_mb":6120.4,"threads":42,"state":"R"}],"top_mem":[{"pid":4211,"name":"java","cpu_pct":87.2,"rss_mb":6120.4,"threads":42,"state":"R"}],"psi":{"mem_full":8.2},"memory":{"avail_mb":390,"swap_used_mb":812},"failed_units":["app.service"]}');

INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message, fields_json)
VALUES (4415, 1793395692000, 'services', 'error', 'systemd', 'service_failed', 'app.service', NULL, NULL,
        'app.service failed (exit-code)', '{"result":"exit-code"}');

INSERT INTO events (id, ts, topic, severity, source, type, unit, pid, process_name, message)
VALUES (4416, 1793396100000, 'disk', 'error', 'journald', 'disk_io_error', NULL, NULL, NULL,
        'blk_update_request: I/O error, dev sda, sector 2048'),
       (4417, 1793396400000, 'network', 'warning', 'journald', 'network_link_change', NULL, NULL, NULL,
        'eth0: link is down'),
       (4418, 1793396940000, 'services', 'warning', 'systemd', 'log', 'nginx.service', NULL, 'nginx',
        'nginx: worker process exited AND was restarted (OR NOT)');
