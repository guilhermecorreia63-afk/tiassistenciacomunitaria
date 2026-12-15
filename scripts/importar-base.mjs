import { readdir } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { createClient } from "@libsql/client";
import XLSX from "xlsx";
import { ensureTables } from "../api/_db.js";

const root = fileURLToPath(new URL("../", import.meta.url));
const fundNames = ["cabo verde", "lubango", "guiana francesa", "madagascar", "mocambique"];

function normalized(value) {
  return String(value ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

function findColumn(headers, aliases) {
  const normalizedHeaders = headers.map(normalized);
  for (const alias of aliases) {
    const index = normalizedHeaders.indexOf(normalized(alias));
    if (index >= 0) return index;
  }
  for (const alias of aliases) {
    const needle = normalized(alias);
    if (needle.length < 4) continue;
    const index = normalizedHeaders.findIndex((header) => header.includes(needle));
    if (index >= 0) return index;
  }
  return -1;
}

function findCell(headers, row, aliases) {
  const index = findColumn(headers, aliases);
  return index < 0 ? "" : row[index] ?? "";
}

function findSheet(workbook, name) {
  const target = normalized(name);
  const sheetName = workbook.SheetNames.find((candidate) => normalized(candidate) === target);
  return sheetName ? workbook.Sheets[sheetName] : null;
}

function rowsWithHeader(sheet, headerRowIndex) {
  if (!sheet) return null;
  const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, range: headerRowIndex, defval: null, raw: true });
  if (!rows.length) return null;
  return { headers: rows[0].map((value) => String(value ?? "").trim()), rows: rows.slice(1) };
}

function detectHeaderRows(sheet) {
  if (!sheet) return null;
  const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, range: 0, defval: null, raw: true });
  const index = rows.slice(0, 30).findIndex((row) => {
    const headers = row.map(normalized);
    return headers.some((header) => header === "nome" || header.includes("nome completo")) && headers.some((header) => header.includes("cpf"));
  });
  return index < 0 ? null : rowsWithHeader(sheet, index);
}

function cleanText(value) {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

function cleanCpf(value) {
  const digits = cleanText(value).replace(/\D/g, "");
  return digits && digits.length <= 11 ? digits.padStart(11, "0") : "";
}

function cleanPis(value) {
  return cleanText(value).replace(/\D/g, "");
}

function excelDate(value) {
  if (value instanceof Date && !Number.isNaN(value.valueOf())) return value.toISOString().slice(0, 10);
  if (typeof value === "number" && Number.isFinite(value)) {
    const parsed = XLSX.SSF.parse_date_code(value);
    if (!parsed) return "";
    return `${String(parsed.y).padStart(4, "0")}-${String(parsed.m).padStart(2, "0")}-${String(parsed.d).padStart(2, "0")}`;
  }
  const text = cleanText(value);
  if (!text) return "";
  const match = text.match(/^(\d{1,2})[/. -](\d{1,2})[/. -](\d{4})$/);
  if (match) return `${match[3]}-${match[2].padStart(2, "0")}-${match[1].padStart(2, "0")}`;
  const parsed = new Date(text);
  return Number.isNaN(parsed.valueOf()) ? text : parsed.toISOString().slice(0, 10);
}

function fundFlag(...values) {
  const haystack = normalized(values.join(" "));
  return fundNames.some((name) => haystack.includes(name)) ? 1 : 0;
}

function missionRecord(name, local, country = "Brasil") {
  const nomeMissao = cleanText(name) || cleanText(local);
  const localCasa = cleanText(local) || nomeMissao;
  if (!nomeMissao || !localCasa) return null;
  const pais = cleanText(country) || "Brasil";
  return { nome_missao:nomeMissao, local_casa:localCasa, pais, eh_fundo_missoes:fundFlag(nomeMissao, localCasa, pais) };
}

function missionFromControl(headers, row) {
  const name = findCell(headers, row, ["MISSÃO", "MISSAO", "NOME DA MISSÃO"]);
  const local = findCell(headers, row, ["MISSÃO / CASA COMUNITÁRIA", "MISSÃO/CASA COMUNITÁRIA", "CASA COMUNITÁRIA", "LOCAL/CASA", "MISSÃO"]);
  const country = findCell(headers, row, ["PAÍS", "PAIS"]);
  return missionRecord(name || local, local || name, country);
}

function missionaryFromRow(headers, row, missionLookup) {
  const nome = cleanText(findCell(headers, row, ["NOME", "NOME COMPLETO", "MISSIONÁRIO", "MISSIONARIO"]));
  const cpf = cleanCpf(findCell(headers, row, ["CPF", "CPF OU DOCUMENTO ANÁLOGO NO CASO DE NÃO BRASILEIROS"]));
  if (!nome || !cpf) return null;

  const missionName = cleanText(findCell(headers, row, ["MISSÃO", "MISSAO", "NOME DA MISSÃO"]));
  const missionLocal = cleanText(findCell(headers, row, ["MISSÃO / CASA COMUNITÁRIA", "MISSÃO/CASA COMUNITÁRIA", "CASA COMUNITÁRIA", "LOCAL/CASA"])) || missionName;
  const missionId = missionLookup.get(normalized(missionLocal)) ?? missionLookup.get(normalized(missionName)) ?? null;
  const noSend = normalized(findCell(headers, row, ["NÃO ENVIAR", "NAO ENVIAR"])) === "sim" ? 1 : 0;
  const childrenValue = cleanText(findCell(headers, row, ["QTD FILHOS", "QUANTIDADE DE FILHOS", "FILHOS"])).replace(",", ".");

  return {
    nome,
    cpf,
    pis_nit:cleanPis(findCell(headers, row, ["PIS/NIT", "PIS NIT", "INSCRIÇÃO PIS/PASEP/NIT", "INSCRIÇÃO PIS/NIT/PASEP", "PIS", "NIT"])),
    nacionalidade:cleanText(findCell(headers, row, ["NACIONALIDADE"])),
    naturalidade:cleanText(findCell(headers, row, ["NATURALIDADE"])),
    data_nascimento:excelDate(findCell(headers, row, ["DATA DE NASCIMENTO", "DATA NASCIMENTO", "NASCIMENTO"])),
    sexo:cleanText(findCell(headers, row, ["SEXO"])),
    estado_civil:cleanText(findCell(headers, row, ["ESTADO CIVIL"])),
    qtd_filhos:Number.isFinite(Number(childrenValue)) ? Number(childrenValue) : 0,
    email_principal:cleanText(findCell(headers, row, ["E-MAIL PRINCIPAL", "EMAIL PRINCIPAL", "E-MAIL PESSOAL", "EMAIL PESSOAL", "E-MAIL", "EMAIL", "E MAIL"])),
    email_secundario:cleanText(findCell(headers, row, ["E-MAIL SECUNDÁRIO", "EMAIL SECUNDARIO", "E-MAIL ALTERNATIVO", "EMAIL SECUNDARIO"])),
    whatsapp:cleanText(findCell(headers, row, ["WHATSAPP", "TELEFONE", "CELULAR", "TELEFONE/WHATSAPP"])),
    missao_id:missionId,
    situacao_ativo:1,
    nao_enviar_padrao:noSend,
  };
}

async function main() {
  const databaseUrl = process.env.TURSO_DATABASE_URL || "file:local.db";
  process.env.TURSO_DATABASE_URL = databaseUrl;
  if (databaseUrl.startsWith("file:")) delete process.env.TURSO_AUTH_TOKEN;
  const db = createClient({ url:databaseUrl, ...(process.env.TURSO_AUTH_TOKEN ? { authToken:process.env.TURSO_AUTH_TOKEN } : {}) });
  await db.execute("PRAGMA foreign_keys = ON");
  await ensureTables();
  const files = (await readdir(root)).filter((file) => /\.xlsx$/i.test(file));
  const controlFile = files.find((file) => normalized(file).includes("controle") && normalized(file).includes("prebenda"));
  const baseFile = files.find((file) => normalized(file).includes("base de dados") && (normalized(file).includes("pastoral") || normalized(file).includes("prebenda")));
  if (!controlFile) throw new Error("Planilha de controle não localizada.");

  const controlWorkbook = XLSX.readFile(join(root, controlFile), { cellDates:true });
  const baseWorkbook = baseFile ? XLSX.readFile(join(root, baseFile), { cellDates:true }) : null;
  const missions = new Map();
  const controlMissionRows = rowsWithHeader(findSheet(controlWorkbook, "Valores por Missão"), 5);
  if (controlMissionRows) {
    for (const row of controlMissionRows.rows) {
      const mission = missionRecord(row[0], row[1], row[2]);
      if (mission) missions.set(normalized(mission.local_casa), mission);
    }
  }

  const controlPeople = rowsWithHeader(findSheet(controlWorkbook, "Cadastro de Pessoas"), 2);
  if (controlPeople) {
    for (const row of controlPeople.rows) {
      const mission = missionFromControl(controlPeople.headers, row);
      if (mission && !missions.has(normalized(mission.local_casa))) missions.set(normalized(mission.local_casa), mission);
    }
  }

  const missionStatements = [...missions.values()].map((mission) => ({
    sql: `INSERT INTO missoes (nome_missao, local_casa, pais, eh_fundo_missoes) VALUES (?, ?, ?, ?)
      ON CONFLICT(local_casa) DO UPDATE SET nome_missao=excluded.nome_missao, pais=excluded.pais, eh_fundo_missoes=excluded.eh_fundo_missoes`,
    args: [mission.nome_missao, mission.local_casa, mission.pais, mission.eh_fundo_missoes],
  }));
  if (missionStatements.length) await db.batch(missionStatements, "write");

  const missionRows = await db.execute("SELECT id, nome_missao, local_casa FROM missoes");
  const missionLookup = new Map();
  for (const mission of missionRows.rows) {
    missionLookup.set(normalized(mission.local_casa), Number(mission.id));
    missionLookup.set(normalized(mission.nome_missao), Number(mission.id));
  }

  const candidates = [];
  const generalSheet = baseWorkbook && findSheet(baseWorkbook, "Do Cadastro Geral");
  const generalData = detectHeaderRows(generalSheet);
  if (generalData) candidates.push(...generalData.rows.map((row) => missionaryFromRow(generalData.headers, row, missionLookup)).filter(Boolean));
  if (controlPeople) candidates.push(...controlPeople.rows.map((row) => missionaryFromRow(controlPeople.headers, row, missionLookup)).filter(Boolean));

  const missionaries = new Map();
  for (const person of candidates) missionaries.set(person.cpf, person);
  const missionaryStatements = [...missionaries.values()].map((person) => ({
    sql: `INSERT INTO missionarios (nome, cpf, pis_nit, nacionalidade, naturalidade, data_nascimento, sexo, estado_civil, qtd_filhos, email_principal, email_secundario, whatsapp, missao_id, situacao_ativo, nao_enviar_padrao)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(cpf) DO UPDATE SET nome=excluded.nome, pis_nit=excluded.pis_nit, nacionalidade=excluded.nacionalidade, naturalidade=excluded.naturalidade, data_nascimento=excluded.data_nascimento, sexo=excluded.sexo, estado_civil=excluded.estado_civil, qtd_filhos=excluded.qtd_filhos, email_principal=excluded.email_principal, email_secundario=excluded.email_secundario, whatsapp=excluded.whatsapp, missao_id=excluded.missao_id, situacao_ativo=excluded.situacao_ativo, nao_enviar_padrao=excluded.nao_enviar_padrao`,
    args: [person.nome, person.cpf, person.pis_nit || null, person.nacionalidade || null, person.naturalidade || null, person.data_nascimento || null, person.sexo || null, person.estado_civil || null, person.qtd_filhos, person.email_principal, person.email_secundario || null, person.whatsapp || null, person.missao_id, person.situacao_ativo, person.nao_enviar_padrao],
  }));
  if (missionaryStatements.length) await db.batch(missionaryStatements, "write");
  await db.close();
  console.log(`Missões importadas/atualizadas: ${missionStatements.length} | Missionários importados/atualizados: ${missionaryStatements.length}`);
}

main().catch(() => {
  console.error("Falha na importação local.");
  process.exitCode = 1;
});
