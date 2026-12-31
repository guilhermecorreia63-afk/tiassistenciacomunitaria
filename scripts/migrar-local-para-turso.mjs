import "dotenv/config";
import { createClient } from "@libsql/client";

const tursoUrl = (process.env.TURSO_URL || process.env.TURSO_DATABASE_URL || "").trim();
const tursoToken = (process.env.TURSO_TOKEN || process.env.TURSO_AUTH_TOKEN || "").trim();

if (!tursoUrl || (!tursoUrl.startsWith("libsql://") && !tursoUrl.startsWith("https://"))) {
  console.error("ERRO: Configure TURSO_URL (libsql:// ou https://) no .env antes de rodar este script.");
  process.exit(1);
}

const localDb = createClient({ url: "file:local.db" });
const remoteDb = createClient({ url: tursoUrl, authToken: tursoToken || undefined });

async function getColumns(db, table) {
  const info = await db.execute(`PRAGMA table_info(${table})`);
  return info.rows.map((r) => String(r.name));
}

async function copyTable(table, excludeCols = []) {
  const localCols = await getColumns(localDb, table);
  const remoteCols = new Set(await getColumns(remoteDb, table));
  const cols = localCols.filter((c) => remoteCols.has(c) && !excludeCols.includes(c));
  if (!cols.length) return { total: 0, inserted: 0 };

  const selectSql = `SELECT ${cols.join(", ")} FROM ${table} ORDER BY id ASC`;
  const placeholders = cols.map(() => "?").join(", ");
  const insertSql = `INSERT OR IGNORE INTO ${table} (${cols.join(", ")}) VALUES (${placeholders})`;

  const data = await localDb.execute(selectSql);
  let inserted = 0;
  for (const row of data.rows) {
    const res = await remoteDb.execute({
      sql: insertSql,
      args: cols.map((c) => row[c] ?? null),
    });
    if (Number(res.rowsAffected) > 0) inserted += 1;
  }
  return { total: data.rows.length, inserted };
}

async function main() {
  const missoes = await copyTable("missoes");
  const missionarios = await copyTable("missionarios", ["id"]);
  console.log(`Concluído! Missões: ${missoes.total} lidas (${missoes.inserted} novas) | Missionários: ${missionarios.total} lidos (${missionarios.inserted} novos).`);
}

main().catch((err) => {
  console.error("Falha na migração:", err?.message || err);
  process.exit(1);
});
