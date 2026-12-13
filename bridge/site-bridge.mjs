// Мост к сервисам сайта. Протокол — одна JSON-строка на запрос.
// В stdout только протокол. Ошибки базы пишутся в stderr без текста обращения.

import { writeSync } from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { pathToFileURL } from "node:url";

const root = process.env.APPEALS_ROOT;
if (!root) {
  write({ ready: false, error: "APPEALS_ROOT" });
  process.exit(1);
}

process.chdir(root);
const rootUrl = pathToFileURL(path.join(root, "core", "index.js")).href;
const dbUrl = pathToFileURL(path.join(root, "db", "index.js")).href;
const { createServices } = await import(rootUrl);
const pool = (await import(dbUrl)).default;
const log = {
  error(...args) {
    console.error(...args);
  },
  info() {},
  log() {},
};
const services = createServices({ log });

write({ ready: true });

const input = readline.createInterface({ input: process.stdin });
input.on("line", (line) => {
  const text = line.trim();
  if (!text) return;
  let request;
  try {
    request = JSON.parse(text);
  } catch {
    write({ id: null, ok: false, error: "bad_json" });
    return;
  }
  handle(request).catch(() => {
    console.error("bridge call failed");
    write({ id: request.id ?? null, ok: false, error: "site_error" });
  });
});

async function handle(request) {
  const id = request.id ?? null;
  const op = request.op;
  if (op === "meta") {
    write({ id, ok: true, result: { publicUrl: process.env.PUBLIC_URL || "" } });
    return;
  }
  if (op === "catalog") {
    const categories = await services.repo.categoriesAll(true);
    const subcategories = await services.repo.subcategoriesAll(true);
    write({ id, ok: true, result: { categories, subcategories } });
    return;
  }
  if (op === "mine") {
    const rows = await pool.many(
      `SELECT id, reg_number, status, created_at
       FROM appeals WHERE citizen_id = $1
       ORDER BY created_at DESC, id DESC LIMIT 20`,
      [Number(request.userId)],
    );
    write({ id, ok: true, result: rows });
    return;
  }
  if (op === "claim") {
    const rows = await pool.many(
      `SELECT n.id, n.kind, n.appeal_id, n.payload, n.attempts, u.max_id,
              a.deadline_at, a.reg_number AS appeal_number
       FROM notifications n
       JOIN users u ON u.id = n.recipient_user_id
       LEFT JOIN appeals a ON a.id = n.appeal_id
       WHERE n.sent_at IS NULL AND n.attempts < 5
       ORDER BY n.id
       LIMIT 30`,
      [],
    );
    write({ id, ok: true, result: rows });
    return;
  }
  if (op === "mark") {
    const noteId = Number(request.notificationId);
    if (request.sent) {
      await pool.run(
        "UPDATE notifications SET sent_at = CURRENT_TIMESTAMP, last_error = NULL WHERE id = $1",
        [noteId],
      );
    } else {
      await pool.run(
        "UPDATE notifications SET attempts = attempts + 1, last_error = $2 WHERE id = $1",
        [noteId, String(request.error || "send_failed").slice(0, 200)],
      );
    }
    write({ id, ok: true, result: { id: noteId } });
    return;
  }
  if (op === "call") {
    const service = services[request.service];
    const method = service?.[request.method];
    if (typeof method !== "function") {
      write({ id, ok: false, error: "unknown_method" });
      return;
    }
    const result = await method.apply(service, request.args || []);
    write({ id, ok: true, result });
    return;
  }
  write({ id, ok: false, error: "unknown_op" });
}

function write(payload) {
  writeSync(1, `${JSON.stringify(payload)}\n`);
}
