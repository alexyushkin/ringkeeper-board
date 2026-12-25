// Turns a board back to how version 9 left it, for the tests that open an older board: no tasks of their own, no change
// count, and sessions that go on in one line.
import type { Sql } from "../src/core";

export function beforeTasks(sql: Sql): void {
  for (const r of sql("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'count_%'")) sql(`DROP TRIGGER ${r.name}`);
  for (const x of ["grants_runner", "debates_going"]) sql(`DROP INDEX IF EXISTS ${x}`);
  sql("DROP TABLE IF EXISTS session_tasks");
  sql("ALTER TABLE turns DROP COLUMN task_id");
  sql("ALTER TABLE debates DROP COLUMN changes");
  sql("ALTER TABLE session_seats DROP COLUMN shown");
  for (const r of sql("SELECT id, settings_json FROM debates")) {
    const { perTask: _, ...rest } = JSON.parse(String(r.settings_json)) as { perTask?: boolean };
    sql("UPDATE debates SET settings_json = ? WHERE id = ?", JSON.stringify(rest), r.id);
  }
}
