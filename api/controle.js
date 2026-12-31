import { ensureTables, getBody, getClient, sendError } from "./_db.js";
import { iniciarWorker } from "./_worker-runner.js";

export default async function handler(req, res) {
  try {
    await ensureTables();
    const db = getClient();

    if (req.method === "GET") {
      const result = await db.execute("SELECT ativo, parar_na_linha, parar_ate_linha, modo_erro, continuar_no_erro, modo_visivel, cadastrar_novo_signatario, status, competencia_id, acao_pendente, mensagem_status, ultima_sync_em, ultima_sync_resumo, ultimo_envio_em, ultimo_envio_resumo FROM controle_robo WHERE id = 1");
      return res.status(200).json(result.rows[0] || { ativo:0, parar_na_linha:null, parar_ate_linha:null, modo_erro:"CONTINUAR", continuar_no_erro:1, modo_visivel:1, cadastrar_novo_signatario:1, status:"PAUSADO", competencia_id:null, acao_pendente:null, mensagem_status:null, ultima_sync_em:null, ultima_sync_resumo:null, ultimo_envio_em:null, ultimo_envio_resumo:null });
    }

    if (req.method === "POST" || req.method === "PUT") {
      const body = getBody(req);
      if (!body || typeof body !== "object" || Array.isArray(body)) return res.status(400).json({ error: "Corpo JSON inválido." });
      const currentResult = await db.execute("SELECT ativo, parar_na_linha, parar_ate_linha, modo_erro, continuar_no_erro, modo_visivel, cadastrar_novo_signatario, status, competencia_id, mensagem_status FROM controle_robo WHERE id = 1");
      const current = currentResult.rows[0] || { ativo:0, parar_na_linha:null, parar_ate_linha:null, modo_erro:"CONTINUAR", continuar_no_erro:1, modo_visivel:1, cadastrar_novo_signatario:1, status:"PAUSADO", competencia_id:null, mensagem_status:null };
      const activeValue = body.ativo ?? body.active;
      const lineValue = body.parar_ate_linha !== undefined ? body.parar_ate_linha : body.parar_na_linha !== undefined ? body.parar_na_linha : body.stopLine;
      const modeValue = body.modo_erro ?? body.failureMode;
      const ativo = activeValue === undefined ? Number(current.ativo) : (activeValue === true || Number(activeValue) === 1 ? 1 : 0);
      let pararNaLinha = lineValue === undefined ? current.parar_na_linha : lineValue;
      if (pararNaLinha !== null && pararNaLinha !== "") {
        pararNaLinha = Number(pararNaLinha);
        if (!Number.isSafeInteger(pararNaLinha) || pararNaLinha < 1) return res.status(400).json({ error: "parar_na_linha deve ser um inteiro positivo ou null." });
      } else pararNaLinha = null;
      const rawMode = modeValue ?? current.modo_erro;
      const modoErro = String(rawMode).toUpperCase() === "PARAR" || rawMode === "stop" ? "PARAR" : String(rawMode).toUpperCase() === "CONTINUAR" || rawMode === "continue" ? "CONTINUAR" : null;
      if (!modoErro) return res.status(400).json({ error: "modo_erro deve ser CONTINUAR ou PARAR." });
      const status = body.status === undefined ? activeValue === undefined ? current.status || (ativo ? "RODANDO" : "PAUSADO") : (ativo ? "RODANDO" : "PAUSADO") : String(body.status).toUpperCase();
      if (!["RODANDO", "PAUSADO", "PARADO", "OFFLINE"].includes(status)) return res.status(400).json({ error:"status de controle inválido." });
      const visibleValue = body.modo_visivel === undefined ? Number(current.modo_visivel ?? 1) : Number(body.modo_visivel);
      if (![0, 1].includes(visibleValue)) return res.status(400).json({ error:"modo_visivel deve ser 0 ou 1." });
      const autoCreateValue = body.cadastrar_novo_signatario === undefined ? Number(current.cadastrar_novo_signatario ?? 1) : Number(body.cadastrar_novo_signatario);
      if (![0, 1].includes(autoCreateValue)) return res.status(400).json({ error:"cadastrar_novo_signatario deve ser 0 ou 1." });
      const continueOnError = body.continuar_no_erro === undefined ? (body.modo_erro === undefined ? Number(current.continuar_no_erro ?? (modoErro === "CONTINUAR" ? 1 : 0)) : (modoErro === "CONTINUAR" ? 1 : 0)) : (body.continuar_no_erro === true || Number(body.continuar_no_erro) === 1 ? 1 : 0);
      const competencyValue = body.competencia_id === undefined ? current.competencia_id : body.competencia_id;
      const competenciaId = competencyValue === null || competencyValue === "" ? null : Number(competencyValue);
      if (competenciaId !== null && (!Number.isSafeInteger(competenciaId) || competenciaId < 1)) return res.status(400).json({ error:"competencia_id inválido." });
      const mensagemStatus = activeValue !== undefined
        ? (status === "RODANDO" ? "Robô acionado automaticamente; aguardando o worker local." : "Robô pausado pelo operador.")
        : current.mensagem_status || null;
      await db.execute({
        sql: "UPDATE controle_robo SET ativo = ?, parar_na_linha = ?, parar_ate_linha = ?, modo_erro = ?, continuar_no_erro = ?, modo_visivel = ?, cadastrar_novo_signatario = ?, status = ?, competencia_id = ?, mensagem_status = ?, atualizado_em = CURRENT_TIMESTAMP WHERE id = 1",
        args: [ativo, pararNaLinha, pararNaLinha, modoErro, continueOnError, visibleValue, autoCreateValue, status, competenciaId, mensagemStatus],
      });
      const worker = status === "RODANDO" ? await iniciarWorker("--enviar") : null;
      return res.status(200).json({ ativo, parar_na_linha:pararNaLinha, parar_ate_linha:pararNaLinha, modo_erro:modoErro, continuar_no_erro:continueOnError, modo_visivel:visibleValue, cadastrar_novo_signatario:autoCreateValue, status, competencia_id:competenciaId, mensagem_status:mensagemStatus, worker });
    }

    res.setHeader("Allow", "GET, POST, PUT");
    return res.status(405).json({ error: "Método não permitido." });
  } catch (error) {
    return sendError(res, error);
  }
}
