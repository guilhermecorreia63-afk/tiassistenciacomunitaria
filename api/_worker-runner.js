import { spawn } from "node:child_process";
import { appendFile, open, readFile, unlink, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { getClient } from "./_db.js";

const projectRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const workerPath = join(projectRoot, "worker.py");
const lockPath = join(projectRoot, ".worker.lock");

function isProcessAlive(pid) {
  if (!Number.isSafeInteger(Number(pid)) || Number(pid) <= 0) return false;
  try {
    process.kill(Number(pid), 0);
    return true;
  } catch (error) {
    return error?.code === "EPERM";
  }
}

async function readLock() {
  try { return JSON.parse(await readFile(lockPath, "utf8")); }
  catch { return null; }
}

async function removeLockFor(workerPid) {
  const current = await readLock();
  if (current && Number(current.workerPid) === Number(workerPid)) {
    try { await unlink(lockPath); } catch {}
  }
}

async function recordWorkerFailure(message) {
  try {
    await getClient().execute({
      sql:"UPDATE controle_robo SET status='PARADO',ativo=0,mensagem_status=?,atualizado_em=CURRENT_TIMESTAMP WHERE id=1 AND status='RODANDO'",
      args:[message],
    });
  } catch {}
  try {
    await appendFile(join(projectRoot, "worker.log"), `${new Date().toISOString()} [runner] ${message}\n`, "utf8");
  } catch {}
}

export async function iniciarWorker(action) {
  if (!["--enviar", "--sincronizar"].includes(action)) throw new TypeError("Ação de worker não suportada.");
  if (process.env.VERCEL) throw new Error("O worker local só pode ser iniciado pelo servidor de desenvolvimento.");

  let lockHandle;
  let ownsLock = false;
  try {
    lockHandle = await open(lockPath, "wx");
    ownsLock = true;
    await lockHandle.writeFile(JSON.stringify({ ownerPid:process.pid, workerPid:null, action, startedAt:Date.now() }), "utf8");
  } catch (error) {
    if (error?.code !== "EEXIST") {
      try { await lockHandle?.close(); } catch {}
      lockHandle = null;
      if (ownsLock) try { await unlink(lockPath); } catch {}
      throw error;
    }
    const current = await readLock();
    if (!current) return { started:false, alreadyRunning:true };
    const pid = current.workerPid || current.ownerPid;
    if (isProcessAlive(pid)) return { started:false, alreadyRunning:true, pid:Number(pid) };
    try { await unlink(lockPath); } catch {}
    return iniciarWorker(action);
  } finally {
    await lockHandle?.close();
  }

  let child;
  try {
    child = spawn(process.env.PYTHON || "python", [workerPath, action], {
      cwd:projectRoot,
      detached:true,
      stdio:"ignore",
      windowsHide:false,
    });
    let spawnError = null;
    child.once("error", (error) => {
      spawnError = error;
      setTimeout(() => { void removeLockFor(child.pid); }, 100);
      const code = /^[A-Z0-9_]+$/.test(String(error?.code || "")) ? error.code : "SPAWN_ERROR";
      void recordWorkerFailure(`Erro ao iniciar worker Python (${code}); verifique Python/PATH.`);
    });
    child.once("exit", (code) => {
      void removeLockFor(child.pid);
      if (code !== 0 && code !== null) void recordWorkerFailure(`Worker encerrou com código ${Number(code)}; consulte worker.log.`);
    });
    if (!child.pid) throw new Error("Não foi possível obter o PID do worker.");
    const lock = { ownerPid:process.pid, workerPid:child.pid, action, startedAt:Date.now() };
    await writeFile(lockPath, JSON.stringify(lock), { encoding:"utf8", flag:"w" });
    if (spawnError) {
      await removeLockFor(child.pid);
      throw new Error("Não foi possível iniciar o worker Python.");
    }
    child.unref();
    return { started:true, pid:child.pid, action };
  } catch (error) {
    if (child?.pid) {
      try { child.kill(); } catch {}
    }
    try { await unlink(lockPath); } catch {}
    throw error;
  }
}
