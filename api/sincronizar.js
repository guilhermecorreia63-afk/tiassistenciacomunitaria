import { ensureTables, getBody, getClient, sendError } from "./_db.js";
import { iniciarWorker } from "./_worker-runner.js";

export default async function handler(req, res) {
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ error:"Método não permitido." });
  }
  try {
    await ensureTables();
    const db = getClient();
    const body = getBody(req) || {};
    let competenciaId = body.competencia_id === undefined || body.competencia_id === null || body.competencia_id === "" ? null : Number(body.competencia_id);
    if (competenciaId === null) {
      const latest = await db.execute("SELECT id FROM competencias ORDER BY ano DESC, id DESC LIMIT 1");
      competenciaId = latest.rows.length ? Number(latest.rows[0].id) : null;
    }
    if (!competenciaId || !Number.isSafeInteger(competenciaId) || competenciaId < 1) return res.status(400).json({ error:"Não há competência válida para sincronizar." });
    const exists = await db.execute({ sql:"SELECT id FROM competencias WHERE id = ?", args:[competenciaId] });
    if (!exists.rows.length) return res.status(404).json({ error:"Competência não encontrada." });
    await db.execute({
      sql:"UPDATE controle_robo SET acao_pendente='SINCRONIZAR', competencia_id=?, mensagem_status='Sincronização solicitada; iniciando o worker local.', atualizado_em=CURRENT_TIMESTAMP WHERE id=1",
      args:[competenciaId],
    });
    const worker = await iniciarWorker("--sincronizar");
    return res.status(202).json({ queued:true, action:"SINCRONIZAR", competencia_id:competenciaId, worker });
  } catch (error) {
    return sendError(res, error);
  }
}
