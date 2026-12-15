import { generateReceiptPdfs } from "../api/_pdf.js";

process.env.TURSO_DATABASE_URL = "file:local.db";
delete process.env.TURSO_AUTH_TOKEN;

const competencyId = process.argv[2] ? Number(process.argv[2]) : null;
if (competencyId !== null && (!Number.isSafeInteger(competencyId) || competencyId < 1)) {
  console.error("Uso: npm run gerar-pdfs [competencia_id]");
  process.exitCode = 1;
} else {
  try {
    const result = await generateReceiptPdfs(competencyId);
    console.log(`PDFs gerados: ${result.generated} | Erros: ${result.errors.length}`);
    if (result.errors.length) process.exitCode = 1;
  } catch {
    console.error("Falha ao gerar PDFs localmente.");
    process.exitCode = 1;
  }
}
