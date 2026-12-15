// Мост к сервисам сайта. Протокол — одна JSON-строка на запрос.
// В stdout только протокол. Ошибки базы пишутся в stderr без текста обращения.

import { readFileSync, writeSync } from "node:fs";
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
              a.deadline_at, a.reg_number AS appeal_number,
              CASE WHEN n.kind = 'answer_ready' THEN (
                SELECT ans.text FROM answers ans
                WHERE ans.id = (
                  SELECT picked.id FROM answers picked
                  WHERE picked.appeal_id = n.appeal_id AND picked.status = 'approved'
                    AND (
                      picked.id::text = n.payload->>'answer_id'
                      OR COALESCE(n.payload->>'answer_id', '') = ''
                    )
                  ORDER BY CASE WHEN picked.id::text = n.payload->>'answer_id' THEN 0 ELSE 1 END,
                           picked.id DESC
                  LIMIT 1
                )
              ) END AS answer_text,
              CASE WHEN n.kind = 'answer_ready' THEN COALESCE((
                SELECT json_agg(json_build_object(
                  'name', substring(att.url from '/appeals/files/([a-f0-9]{32}\\.(?:jpg|png|gif))$'),
                  'mime', att.mime
                ))
                FROM answers ans
                JOIN attachments att ON att.owner_type = 'answer' AND att.owner_id = ans.id
                WHERE ans.id = (
                  SELECT picked.id FROM answers picked
                  WHERE picked.appeal_id = n.appeal_id AND picked.status = 'approved'
                    AND (
                      picked.id::text = n.payload->>'answer_id'
                      OR COALESCE(n.payload->>'answer_id', '') = ''
                    )
                  ORDER BY CASE WHEN picked.id::text = n.payload->>'answer_id' THEN 0 ELSE 1 END,
                           picked.id DESC
                  LIMIT 1
                )
                  AND att.kind = 'photo'
                  AND att.url ~ '/appeals/files/[a-f0-9]{32}\\.(jpg|png|gif)$'
              ), '[]'::json) END AS photos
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
  if (op === "photo") {
    const name = String(request.name || "");
    if (!/^[a-f0-9]{32}\.(jpg|png|gif)$/.test(name)) {
      write({ id, ok: false, error: "not_found" });
      return;
    }
    const dir = path.resolve(root, "data", "answer-photos");
    const full = path.resolve(dir, name);
    if (full !== path.join(dir, name)) {
      write({ id, ok: false, error: "not_found" });
      return;
    }
    let data;
    try {
      data = readFileSync(full);
    } catch {
      write({ id, ok: false, error: "not_found" });
      return;
    }
    const mime = name.endsWith(".png") ? "image/png"
      : name.endsWith(".gif") ? "image/gif"
        : "image/jpeg";
    write({ id, ok: true, result: { mime, data: data.toString("base64") } });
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
