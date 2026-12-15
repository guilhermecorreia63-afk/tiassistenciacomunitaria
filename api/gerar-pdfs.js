import { getBody, sendError } from "./_db.js";
import { generateReceiptPdfs } from "./_pdf.js";

export default async function handler(req, res) {
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ error:"Método não permitido." });
  }
  try {
    const body = getBody(req) || {};
    const competencyId = body.competencia_id === undefined || body.competencia_id === null || body.competencia_id === "" ? null : Number(body.competencia_id);
    if (competencyId !== null && (!Number.isSafeInteger(competencyId) || competencyId < 1)) return res.status(400).json({ error:"competencia_id inválido." });
    const result = await generateReceiptPdfs(competencyId);
    return res.status(200).json(result);
  } catch (error) {
    return sendError(res, error);
  }
}
