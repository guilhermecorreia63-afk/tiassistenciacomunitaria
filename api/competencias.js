import { ensureTables, getBody, getClient, getId, sendError } from "./_db.js";

const fields = ["mes", "ano", "data_recibo", "clicksign_folder_url", "email_observador", "assunto_email", "mensagem_email"];

export default async function handler(req, res) {
  try {
    await ensureTables();
    const db = getClient();

    if (req.method === "GET") {
      const result = await db.execute("SELECT * FROM competencias ORDER BY ano DESC, id DESC");
      const grouped = await db.execute(`SELECT competencia_id, status_envio, COUNT(*) AS total
        FROM prebendas_mensais GROUP BY competencia_id, status_envio`);
      const countsByCompetencia = new Map();
      for (const row of grouped.rows) {
        const counts = countsByCompetencia.get(Number(row.competencia_id)) || {};
        counts[row.status_envio || "PENDENTE"] = Number(row.total);
        countsByCompetencia.set(Number(row.competencia_id), counts);
      }
      return res.status(200).json(result.rows.map((row) => ({
        ...row,
        contagens_status: countsByCompetencia.get(Number(row.id)) || {},
      })));
    }

    const body = getBody(req);
    if (req.method === "POST") {
      if (!body || typeof body !== "object" || Array.isArray(body)) return res.status(400).json({ error: "Corpo JSON inválido." });
      const mes = String(body.mes || "").trim();
      const ano = Number(body.ano);
      if (!mes || !Number.isInteger(ano) || ano < 2000 || ano > 2200) return res.status(400).json({ error: "Mês e ano válidos são obrigatórios." });
      const result = await db.execute({
        sql: "INSERT INTO competencias (mes, ano, data_recibo, clicksign_folder_url, email_observador, assunto_email, mensagem_email) VALUES (?, ?, ?, ?, ?, ?, ?)",
        args: [mes, ano, body.data_recibo || null, body.clicksign_folder_url || null, body.email_observador || null, body.assunto_email || null, body.mensagem_email || null],
      });
      return res.status(201).json({ id: Number(result.lastInsertRowid) });
    }

    if (req.method === "PUT") {
      if (!body || typeof body !== "object" || Array.isArray(body)) return res.status(400).json({ error: "Corpo JSON inválido." });
      const id = getId(req, body);
      if (!id) return res.status(400).json({ error: "Informe um id válido para atualizar a competência." });
      const updates = fields.filter((field) => body[field] !== undefined);
      if (!updates.length) return res.status(400).json({ error: "Nenhum campo da competência para atualizar." });
      if (body.mes !== undefined && !String(body.mes).trim()) return res.status(400).json({ error: "O mês não pode ficar vazio." });
      if (body.ano !== undefined && (!Number.isInteger(Number(body.ano)) || Number(body.ano) < 2000 || Number(body.ano) > 2200)) return res.status(400).json({ error: "Ano inválido." });
      const result = await db.execute({
        sql: `UPDATE competencias SET ${updates.map((field) => `${field} = ?`).join(", ")} WHERE id = ?`,
        args: [...updates.map((field) => body[field] === "" ? null : field === "ano" ? Number(body[field]) : body[field]), id],
      });
      if (!Number(result.rowsAffected)) return res.status(404).json({ error: "Competência não encontrada." });
      return res.status(200).json({ id, updated: true });
    }

    res.setHeader("Allow", "GET, POST, PUT");
    return res.status(405).json({ error: "Método não permitido." });
  } catch (error) {
    return sendError(res, error);
  }
}
