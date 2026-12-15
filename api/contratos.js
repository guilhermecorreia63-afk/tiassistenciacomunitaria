import { ensureTables, getBody, getClient, getId, sendError } from "./_db.js";

const fields = {
  nome: ["nome", "name"],
  cpf: ["cpf"],
  email: ["email"],
  email_secundario: ["email_secundario", "secondary"],
  whatsapp: ["whatsapp", "phone"],
  caminho_ou_url_pdf: ["caminho_ou_url_pdf", "pdf"],
  ordem_linha: ["ordem_linha", "line"],
};

function valueFrom(record, aliases) {
  for (const alias of aliases) if (record[alias] !== undefined) return record[alias];
  return undefined;
}

function normalizeRecord(record) {
  if (!record || typeof record !== "object" || Array.isArray(record)) return null;
  const result = {};
  for (const [column, aliases] of Object.entries(fields)) {
    const value = valueFrom(record, aliases);
    if (value !== undefined) result[column] = value === "" ? null : value;
  }
  return result;
}

function validRecord(record) {
  return typeof record.nome === "string" && record.nome.trim() && typeof record.email === "string" && record.email.trim();
}

export default async function handler(req, res) {
  try {
    await ensureTables();
    const db = getClient();

    if (req.method === "GET") {
      const result = await db.execute("SELECT * FROM contratos ORDER BY ordem_linha ASC, id ASC");
      return res.status(200).json(result.rows);
    }

    const body = getBody(req);
    if (req.method === "POST") {
      const input = Array.isArray(body) ? body : [body];
      if (!input.length || input.some((record) => !normalizeRecord(record) || !validRecord(normalizeRecord(record)))) {
        return res.status(400).json({ error: "Cada registro precisa conter nome e e-mail válidos." });
      }

      const statements = input.map((record) => {
        const normalized = normalizeRecord(record);
        const columns = Object.keys(normalized);
        const values = columns.map((column) => normalized[column]);
        return {
          sql: `INSERT INTO contratos (${[...columns, "status"].join(", ")}) VALUES (${[...columns.map(() => "?"), "?"].join(", ")})`,
          args: [...values, "PENDENTE"],
        };
      });
      const results = await db.batch(statements, "write");
      return res.status(201).json({ inserted: results.length });
    }

    if (req.method === "PUT") {
      if (!body || typeof body !== "object" || Array.isArray(body)) return res.status(400).json({ error: "Corpo JSON inválido." });
      if (body.action === "reprocessar_erros") {
        const result = await db.execute({
          sql: "UPDATE contratos SET status = 'PENDENTE', ultimo_erro = NULL, instrucao_resolucao = NULL WHERE status = 'ERRO'",
        });
        return res.status(200).json({ updated: Number(result.rowsAffected) });
      }

      const id = getId(req, body);
      if (!id) return res.status(400).json({ error: "Informe um id válido para atualizar o contrato." });
      if (body.status !== undefined) {
        const status = String(body.status).toUpperCase();
        const allowed = ["PENDENTE", "CRIADO/BAIXADO", "ENVIADO", "ASSINADO", "ERRO"];
        if (!allowed.includes(status)) return res.status(400).json({ error: "Status não permitido." });
        const attempts = body.tentativas === undefined ? null : Number(body.tentativas);
        if (attempts !== null && (!Number.isSafeInteger(attempts) || attempts < 0)) return res.status(400).json({ error: "tentativas deve ser um inteiro não negativo." });
        const result = await db.execute({
          sql: attempts === null ? "UPDATE contratos SET status = ? WHERE id = ?" : "UPDATE contratos SET status = ?, tentativas = ? WHERE id = ?",
          args: attempts === null ? [status, id] : [status, attempts, id],
        });
        if (!Number(result.rowsAffected)) return res.status(404).json({ error: "Contrato não encontrado." });
        return res.status(200).json({ id, status });
      }

      const normalized = normalizeRecord(body);
      const updates = Object.entries(normalized);
      if (!updates.length) return res.status(400).json({ error: "Nenhum campo cadastral válido para atualizar." });
      if (normalized.nome !== undefined && !String(normalized.nome || "").trim()) return res.status(400).json({ error: "O nome não pode ficar vazio." });
      if (normalized.email !== undefined && !String(normalized.email || "").trim()) return res.status(400).json({ error: "O e-mail não pode ficar vazio." });
      const result = await db.execute({
        sql: `UPDATE contratos SET ${updates.map(([column]) => `${column} = ?`).join(", ")} WHERE id = ?`,
        args: [...updates.map(([, value]) => value), id],
      });
      if (!Number(result.rowsAffected)) return res.status(404).json({ error: "Contrato não encontrado." });
      return res.status(200).json({ id, updated: true });
    }

    if (req.method === "DELETE") {
      const id = getId(req, body || {});
      if (!id) return res.status(400).json({ error: "Informe um id válido para excluir o contrato." });
      const result = await db.execute({ sql: "DELETE FROM contratos WHERE id = ?", args: [id] });
      if (!Number(result.rowsAffected)) return res.status(404).json({ error: "Contrato não encontrado." });
      return res.status(200).json({ id, deleted: true });
    }

    res.setHeader("Allow", "GET, POST, PUT, DELETE");
    return res.status(405).json({ error: "Método não permitido." });
  } catch (error) {
    return sendError(res, error);
  }
}
