import PDFDocument from "pdfkit";
import { S3Client, PutObjectCommand } from "@aws-sdk/client-s3";
import { createWriteStream } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { ensureTables, getClient } from "./_db.js";

function r2Configured() {
  return ["R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
    .every((name) => String(process.env[name] || "").trim().length > 0);
}

let cachedR2Client = null;
function getR2Client() {
  if (!cachedR2Client) {
    cachedR2Client = new S3Client({
      region: "auto",
      endpoint: String(process.env.R2_ENDPOINT || "").trim(),
      credentials: {
        accessKeyId: String(process.env.R2_ACCESS_KEY_ID || "").trim(),
        secretAccessKey: String(process.env.R2_SECRET_ACCESS_KEY || "").trim(),
      },
    });
  }
  return cachedR2Client;
}

async function uploadPdfToR2(key, buffer) {
  await getR2Client().send(new PutObjectCommand({
    Bucket: String(process.env.R2_BUCKET || "").trim(),
    Key: String(key).replace(/\\/g, "/").replace(/^\/+/, ""),
    Body: buffer,
    ContentType: "application/pdf",
  }));
}

const projectRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const months = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"];

function monthLabel(value) {
  const raw = String(value ?? "").trim();
  const numeric = Number(raw);
  if (Number.isInteger(numeric) && numeric >= 1 && numeric <= 12) return months[numeric - 1];
  const matching = months.find((month) => month.toLocaleLowerCase("pt-BR") === raw.toLocaleLowerCase("pt-BR"));
  if (matching) return matching;
  return raw ? raw.charAt(0).toLocaleUpperCase("pt-BR") + raw.slice(1) : "Competencia";
}

function safeFilename(value) {
  return String(value ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[\\/:*?"<>|]/g, "-")
    .replace(/\s+/g, " ")
    .trim();
}

function formatCpf(value) {
  const digits = String(value ?? "").replace(/\D/g, "");
  return digits.length === 11 ? digits.replace(/(\d{3})(\d{3})(\d{3})(\d{2})/, "$1.$2.$3-$4") : String(value ?? "");
}

function formatMoney(value) {
  return Number(value || 0).toLocaleString("pt-BR", { style:"currency", currency:"BRL" });
}

function formatDate(value) {
  if (!value) return "________________";
  const text = String(value).slice(0, 10);
  const iso = text.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  return iso ? `${iso[3]}/${iso[2]}/${iso[1]}` : text;
}

function writeReceipt(row, outputPath, month, year) {
  return new Promise((resolve, reject) => {
    const document = new PDFDocument({ size:"A4", margins:{ top:48, bottom:48, left:50, right:50 }, info:{ Title:"Recibo de Prebenda Pastoral", Author:"Sistema de Gestão de Prebendas" } });
    const chunks = [];
    let settled = false;
    const fail = (error) => { if (!settled) { settled = true; reject(error); } };
    document.on("data", (chunk) => chunks.push(chunk));
    document.once("error", fail);
    document.once("end", () => { if (!settled) { settled = true; resolve(Buffer.concat(chunks)); } });

    let y = 48;
    const usefulWidth = 495;
    const drawRule = (atY, color = "#dbe3ee") => document.moveTo(50, atY).lineTo(545, atY).lineWidth(0.7).strokeColor(color).stroke();
    const drawSection = (label) => {
      document.font("Helvetica-Bold").fontSize(11).fillColor("#102b52")
        .text(label.toLocaleUpperCase("pt-BR"), 50, y, { width:usefulWidth, align:"left", lineBreak:false });
      y += 20;
    };
    const drawAmount = (label, value, bold = false) => {
      document.font(bold ? "Helvetica-Bold" : "Helvetica").fontSize(10).fillColor(bold ? "#102b52" : "#243247")
        .text(label, 50, y, { width:340, align:"left", lineBreak:false });
      document.font(bold ? "Helvetica-Bold" : "Helvetica").fontSize(10).fillColor(bold ? "#102b52" : "#243247")
        .text(formatMoney(value), 395, y, { width:150, align:"right", lineBreak:false });
      y += 18;
    };

    document.font("Helvetica-Bold").fontSize(18).fillColor("#102b52")
      .text("RECIBO DE PREBENDA PASTORAL", 50, y, { width:usefulWidth, align:"center", characterSpacing:0.3, lineBreak:false });
    y += 30;
    document.font("Helvetica").fontSize(10).fillColor("#526175")
      .text(`Referência: ${month}/${year}    ·    Data do recibo: ${formatDate(row.data_recibo)}`, 50, y, { width:usefulWidth, align:"center", lineBreak:false });
    y += 25; drawRule(y); y += 20;

    document.font("Helvetica-Bold").fontSize(11).fillColor("#102b52")
      .text("DADOS DO MISSIONÁRIO", 50, y, { width:usefulWidth, align:"left", lineBreak:false });
    y += 19;
    const identity = [
      ["Nome completo", row.nome || ""],
      ["CPF", formatCpf(row.cpf)],
      ["PIS/PASEP/NIT", row.pis_nit || "Não informado"],
      ["Missão / Casa Comunitária", row.local_casa || row.nome_missao || "Não informada"],
      ["E-mail", row.email_principal || "Não informado"],
    ];
    for (const [label, value] of identity) {
      document.font("Helvetica").fontSize(9).fillColor("#243247")
        .text(`${label}: ${value}`, 50, y, { width:usefulWidth, align:"left", lineBreak:false });
      y += 18;
    }
    drawRule(y); y += 20;

    drawSection("Proventos");
    drawAmount("Sustento Pastoral", row.valor_sustento);
    drawAmount("Férias / Outros", row.valor_ferias_outros);
    drawAmount("INSS 11% (informativo)", row.inss);
    drawAmount("Despesas Médicas (informativo)", row.despesas_medicas);
    const totalProventos = Number(row.valor_sustento || 0) + Number(row.valor_ferias_outros || 0) + Number(row.inss || 0) + Number(row.despesas_medicas || 0);
    drawRule(y); y += 8; drawAmount("TOTAL DOS PROVENTOS", totalProventos, true); y += 14;

    drawSection("Descontos a repassar");
    drawAmount("INSS a Repassar", row.inss);
    drawAmount("Despesas Médicas a Repassar", row.despesas_medicas);
    drawAmount("IRRF", row.irrf);
    const totalDescontos = Number(row.inss || 0) + Number(row.despesas_medicas || 0) + Number(row.irrf || 0);
    drawRule(y); y += 8; drawAmount("TOTAL DOS DESCONTOS", totalDescontos, true);

    const liquido = Number(row.valor_sustento || 0) + Number(row.valor_ferias_outros || 0) - Number(row.irrf || 0);
    y += 20;
    document.roundedRect(50, y, usefulWidth, 48, 7).fillAndStroke("#edf4ff", "#c9dbf5");
    document.font("Helvetica-Bold").fontSize(11).fillColor("#102b52")
      .text("VALOR LÍQUIDO A RECEBER", 65, y + 17, { width:300, align:"left", lineBreak:false });
    document.font("Helvetica-Bold").fontSize(15).fillColor("#102b52")
      .text(formatMoney(liquido), 380, y + 15, { width:150, align:"right", lineBreak:false });
    y += 70;

    document.font("Helvetica").fontSize(9).fillColor("#526175")
      .text(`Local / Missão: ${row.local_casa || row.nome_missao || "________________"}`, 50, y, { width:usefulWidth, align:"left", lineBreak:false });
    y += 20;
    document.text(`Data: ${formatDate(row.data_recibo)}`, 50, y, { width:usefulWidth, align:"left", lineBreak:false });
    y += 34;
    const signY = y;
    document.moveTo(50, signY).lineTo(545, signY).lineWidth(0.8).strokeColor("#8391a5").stroke();
    y += 14;
    document.font("Helvetica-Bold").fontSize(9).fillColor("#526175")
      .text("ASSINATURA DIGITAL · CLICKSIGN", 50, y, { width:usefulWidth, align:"center", lineBreak:false });
    y += 20;
    document.font("Helvetica").fontSize(8).fillColor("#7d8998")
      .text("Documento emitido pelo Sistema de Gestão de Prebendas.", 50, y, { width:usefulWidth, align:"center", lineBreak:false });
    document.end();
  });
}

export async function generateReceiptPdfs(requestedCompetencyId = null) {
  await ensureTables();
  const db = getClient();
  let competencyId = requestedCompetencyId ? Number(requestedCompetencyId) : null;
  if (!competencyId) {
    const latest = await db.execute("SELECT id FROM competencias ORDER BY ano DESC, id DESC LIMIT 1");
    competencyId = latest.rows.length ? Number(latest.rows[0].id) : null;
  }
  if (!competencyId) return { competencia_id:null, generated:0, errors:[] };

  const competencyResult = await db.execute({ sql:"SELECT id, mes, ano, data_recibo FROM competencias WHERE id = ?", args:[competencyId] });
  const competency = competencyResult.rows[0];
  if (!competency) throw new Error("Competência não encontrada.");
  const items = await db.execute({
    sql:`SELECT p.id, p.competencia_id, p.valor_sustento, p.valor_ferias_outros, p.inss, p.despesas_medicas, p.irrf, p.caminho_pdf, c.data_recibo,
      m.nome, m.cpf, m.pis_nit, m.email_principal, mi.nome_missao, mi.local_casa
      FROM prebendas_mensais p JOIN missionarios m ON m.id = p.missionario_id
      LEFT JOIN missoes mi ON mi.id = m.missao_id JOIN competencias c ON c.id = p.competencia_id
      WHERE p.competencia_id = ? ORDER BY p.ordem_linha ASC, p.id ASC`,
    args:[competencyId],
  });
  if (!items.rows.length) return { competencia_id:competencyId, generated:0, errors:[] };

  const month = monthLabel(competency.mes);
  const year = Number(competency.ano);
  const folder = `${safeFilename(month)}-${year}`;
  const useR2 = r2Configured();
  const isVercel = Boolean(process.env.VERCEL);
  const outputDirectory = join(projectRoot, "recibos", folder);
  if (!isVercel) await mkdir(outputDirectory, { recursive:true });
  let generated = 0;
  const errors = [];
  for (const row of items.rows) {
    const filename = `${safeFilename(row.nome)}_${safeFilename(month)}-${year}.pdf`;
    const outputPath = join(outputDirectory, filename);
    const relativePath = `recibos/${folder}/${filename}`;
    try {
      const pdfBuffer = await writeReceipt({ ...row, data_recibo:row.data_recibo || competency.data_recibo }, outputPath, month, year);
      if (useR2) await uploadPdfToR2(relativePath, pdfBuffer);
      if (!isVercel) await writeFile(outputPath, pdfBuffer);
      await db.execute({ sql:"UPDATE prebendas_mensais SET caminho_pdf = ? WHERE id = ?", args:[relativePath, Number(row.id)] });
      generated += 1;
    } catch {
      errors.push({ id:Number(row.id), error:"Não foi possível gerar ou registrar o PDF." });
    }
  }
  return { competencia_id:competencyId, generated, errors };
}
