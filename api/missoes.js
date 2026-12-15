import { ensureTables, getClient, sendError } from "./_db.js";

export default async function handler(req, res) {
  try {
    await ensureTables();
    if (req.method !== "GET") {
      res.setHeader("Allow", "GET");
      return res.status(405).json({ error: "Método não permitido." });
    }
    const result = await getClient().execute("SELECT * FROM missoes ORDER BY local_casa ASC");
    return res.status(200).json(result.rows);
  } catch (error) {
    return sendError(res, error);
  }
}
