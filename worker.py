#!/usr/bin/env python3
"""Local Clicksign UI worker. Logs contain counters and generic state only."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
import socket
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dotenv import load_dotenv
from playwright.sync_api import Locator, Page, Playwright, TimeoutError as PlaywrightTimeoutError, sync_playwright


ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "local.db"
WORKER_LOCK_PATH = ROOT / ".worker.lock"
DEFAULT_CDP_URL = "http://localhost:9222"
DEFAULT_CLICKSIGN_URL = "https://app.clicksign.com/signin"
MAX_ATTEMPTS = 3
POLL_SECONDS = 3

# Ordered semantic locators with CSS/XPath fallbacks for Clicksign UI revisions.
SELECTORS: dict[str, list[tuple[str, Any]]] = {
    "login_email": [
        ("label", re.compile(r"e-?mail|usu.rio", re.I)),
        ("placeholder", re.compile(r"e-?mail|usu.rio", re.I)),
        ("role", ("textbox", re.compile(r"e-?mail|usu.rio", re.I))),
        ("css", 'input[type="email"], input[name*="email" i], input[autocomplete="username"]'),
        ("xpath", '//input[contains(@placeholder,"mail") or contains(@name,"email")]'),
    ],
    "login_password": [
        ("label", re.compile(r"senha|password", re.I)),
        ("placeholder", re.compile(r"senha|password", re.I)),
        ("role", ("textbox", re.compile(r"senha|password", re.I))),
        ("css", 'input[type="password"], input[autocomplete="current-password"]'),
        ("xpath", '//input[@type="password"]'),
    ],
    "login_submit": [
        ("role", ("button", re.compile(r"^(entrar|acessar|login|sign in)$", re.I))),
        ("text", re.compile(r"^(entrar|acessar|login|sign in)$", re.I)),
        ("css", 'button[type="submit"], input[type="submit"]'),
        ("xpath", '//button[contains(.,"Entrar") or contains(.,"Acessar")]'),
    ],
    "login_continue": [
        ("role", ("button", re.compile(r"^(continuar|avançar|avancar|próximo|proximo|next)$", re.I))),
        ("text", re.compile(r"^(continuar|avançar|avancar|próximo|proximo|next)$", re.I)),
        ("css", 'button[data-testid*="continue" i], button[aria-label*="continuar" i]'),
    ],
    "login_access_password": [
        ("role", ("button", re.compile(r"^acessar com senha$", re.I))),
        ("text", re.compile(r"^acessar com senha$", re.I)),
        ("css", 'button[aria-label="Acessar com senha" i], button[data-testid*="password" i]'),
    ],
    "new_envelope": [
        ("role", ("button", re.compile(r"^\+?\s*adicionar documentos$", re.I))),
        ("text", re.compile(r"^\+?\s*adicionar documentos$", re.I)),
        ("role", ("button", re.compile(r"novo envelope|novo documento|adicionar envelope", re.I))),
        ("text", re.compile(r"novo envelope|novo documento|adicionar envelope", re.I)),
        ("css", 'button[data-testid*="new" i], a[href*="envelope/new"]'),
        ("role", ("button", re.compile(r"^adicionar$", re.I))),
        ("xpath", '//button[contains(.,"Novo") and (contains(.,"envelope") or contains(.,"documento"))]'),
    ],
    "upload_file": [
        ("css", 'input[type="file"]'),
        ("xpath", '//input[@type="file"]'),
        ("text", re.compile(r"arraste e solte os documentos aqui", re.I)),
        ("label", re.compile(r"arquivo|documento|upload|anexar", re.I)),
        ("role", ("button", re.compile(r"adicionar arquivo|selecionar arquivo|upload", re.I))),
    ],
    "advance": [
        ("role", ("button", re.compile(r"^(avan.ar|continuar|pr.ximo|next)$", re.I))),
        ("text", re.compile(r"^(avan.ar|continuar|pr.ximo|next)$", re.I)),
        ("css", 'button[data-testid*="next" i], button[aria-label*="continuar" i]'),
        ("xpath", '//button[contains(.,"Avançar") or contains(.,"Continuar")]'),
    ],
    "add_signer": [
        ("role", ("button", re.compile(r"^signat.rio novo$", re.I))),
        ("text", re.compile(r"^signat.rio novo$", re.I)),
        ("role", ("button", re.compile(r"adicionar signat.rio|adicionar participante|novo signat.rio", re.I))),
        ("text", re.compile(r"adicionar signat.rio|adicionar participante|novo signat.rio", re.I)),
        ("css", 'button[data-testid*="signer" i], button[aria-label*="signat" i]'),
        ("xpath", '//button[contains(.,"signatário") or contains(.,"signatario")]'),
    ],
    "signer_name": [
        ("label", re.compile(r"nome completo|nome do signat.rio", re.I)),
        ("placeholder", re.compile(r"nome completo|nome do signat.rio", re.I)),
        ("role", ("textbox", re.compile(r"nome completo|nome do signat.rio", re.I))),
        ("css", 'input[name*="name" i], input[name*="nome" i]'),
        ("xpath", '//input[contains(@placeholder,"nome") or contains(@name,"nome")]'),
    ],
    "signer_email": [
        ("label", re.compile(r"e-?mail do signat.rio|e-?mail", re.I)),
        ("placeholder", re.compile(r"e-?mail", re.I)),
        ("role", ("textbox", re.compile(r"e-?mail", re.I))),
        ("css", 'input[type="email"], input[name*="email" i]'),
        ("xpath", '//input[contains(@name,"email") or contains(@placeholder,"mail")]'),
    ],
    "email_token_auth": [
        ("role", ("radio", re.compile(r"e-?mail|token", re.I))),
        ("role", ("option", re.compile(r"e-?mail|token", re.I))),
        ("label", re.compile(r"autentica..o.*e-?mail|token.*e-?mail|c.digo.*e-?mail", re.I)),
        ("text", re.compile(r"autentica..o por e-?mail|token por e-?mail", re.I)),
        ("css", 'input[type="radio"][value*="email" i], select[name*="auth" i]'),
        ("xpath", '//label[contains(.,"e-mail") or contains(.,"token")]'),
    ],
    "confirm_signer": [
        ("role", ("button", re.compile(r"^(salvar signat.rio|salvar|confirmar)$", re.I))),
        ("role", ("button", re.compile(r"confirmar signat.rio|adicionar signat.rio|salvar participante", re.I))),
        ("text", re.compile(r"confirmar signat.rio|adicionar signat.rio|salvar participante", re.I)),
        ("css", 'button[data-testid*="confirm" i]'),
        ("xpath", '//button[contains(.,"Confirmar") or contains(.,"Adicionar")]'),
    ],
    "subject": [
        ("placeholder", re.compile(r"digite o assunto do e-mail aqui", re.I)),
        ("label", re.compile(r"assunto", re.I)),
        ("placeholder", re.compile(r"assunto", re.I)),
        ("role", ("textbox", re.compile(r"assunto", re.I))),
        ("css", 'input[name*="subject" i], input[name*="assunto" i]'),
    ],
    "message": [
        ("placeholder", re.compile(r"digite sua mensagem aqui\.?", re.I)),
        ("label", re.compile(r"mensagem|corpo do e-?mail", re.I)),
        ("placeholder", re.compile(r"mensagem|escreva.*e-?mail", re.I)),
        ("role", ("textbox", re.compile(r"mensagem|corpo", re.I))),
        ("css", 'textarea[name*="message" i], textarea[name*="mensagem" i], [contenteditable="true"]'),
    ],
    "observer_section": [
        ("role", ("button", re.compile(r"^observadores\s*\(opcional\)$", re.I))),
        ("text", re.compile(r"^observadores\s*\(opcional\)$", re.I)),
        ("css", '[data-testid*="observer" i], button[aria-label*="observador" i]'),
    ],
    "observer_email": [
        ("css", 'input[type="email"][name*="observer" i], input[name*="observador" i]'),
        ("label", re.compile(r"^e-?mail do observador$", re.I)),
        ("placeholder", re.compile(r"^e-?mail do observador$", re.I)),
        ("role", ("textbox", re.compile(r"e-?mail do observador", re.I))),
    ],
    "observer_add": [
        ("role", ("button", re.compile(r"^(adicionar|incluir) observador$", re.I))),
        ("text", re.compile(r"^(adicionar|incluir) observador$", re.I)),
        ("css", 'button[data-testid*="observer-add" i]'),
    ],
    "observer_confirm": [
        ("role", ("button", re.compile(r"^(confirmar|salvar) observadores?$", re.I))),
        ("text", re.compile(r"^(confirmar|salvar) observadores?$", re.I)),
        ("css", 'button[data-testid*="observer-confirm" i]'),
    ],
    "folder_current": [
        ("label", re.compile(r"pasta atual", re.I)),
        ("placeholder", re.compile(r"pasta atual", re.I)),
        ("role", ("combobox", re.compile(r"pasta atual", re.I))),
        ("role", ("button", re.compile(r"pasta atual", re.I))),
        ("css", 'select[name*="folder" i], [data-testid*="folder-select" i]'),
    ],
    "reminder_checkbox": [
        ("label", re.compile(r"enviar lembretes automaticamente", re.I)),
        ("role", ("checkbox", re.compile(r"enviar lembretes automaticamente", re.I))),
        ("css", 'input[type="checkbox"][name*="reminder" i]'),
    ],
    "reminder_frequency": [
        ("label", re.compile(r"a cada 3 dias", re.I)),
        ("role", ("combobox", re.compile(r"lembrete|frequ.ncia", re.I))),
        ("css", 'select[name*="reminder" i], select[name*="lembrete" i]'),
    ],
    "dispatch": [
        ("role", ("button", re.compile(r"^(avançar|avancar|enviar documento|enviar documentos|enviar para assinatura|enviar)$", re.I))),
        ("text", re.compile(r"^(avançar|avancar|enviar documento|enviar documentos|enviar para assinatura|enviar)$", re.I)),
        ("css", 'button[data-testid*="send" i], button[data-testid*="advance" i]'),
        ("xpath", '//button[normalize-space(.)="Avançar" or normalize-space(.)="Enviar documento" or normalize-space(.)="Enviar documentos" or normalize-space(.)="Enviar"]'),
    ],
    "send_confirmation": [
        ("text", re.compile(r"documento(s)? enviado(s)?|envelope enviado|enviado para assinatura|envio realizado", re.I)),
        ("role", ("alert", re.compile(r"enviado|envio realizado", re.I))),
        ("css", '[role="alert"], [data-testid*="success" i]'),
    ],
    "envelope_rows": [
        ("css", "table tbody tr, [role='row'], li, [data-testid*='document-row'], [data-testid*='envelope-row']"),
        ("xpath", '//table//tr | //*[@role="row"]'),
    ],
    "signed_status": [
        ("text", re.compile(r"^(assinado|finalizado|conclu.do|signed|completed)$", re.I)),
        ("css", '[class*="status" i], [data-testid*="status" i], [class*="badge" i]'),
    ],
    "cancelled_status": [
        ("text", re.compile(r"^(cancelado|cancelada|cancelled)$", re.I)),
        ("css", '[class*="status" i], [data-testid*="status" i], [class*="badge" i]'),
    ],
    "rejected_status": [
        ("text", re.compile(r"^(recusado|recusada|rejeitado|rejeitada|declined)$", re.I)),
        ("css", '[class*="status" i], [data-testid*="status" i], [class*="badge" i]'),
    ],
    "sidebar_finalizados": [
        ("role", ("link", re.compile(r"^finalizados$", re.I))),
        ("role", ("button", re.compile(r"^finalizados$", re.I))),
        ("text", re.compile(r"^finalizados$", re.I)),
    ],
    "sidebar_cancelados": [
        ("role", ("link", re.compile(r"^cancelados$", re.I))),
        ("role", ("button", re.compile(r"^cancelados$", re.I))),
        ("text", re.compile(r"^cancelados$", re.I)),
    ],
    "sidebar_em_processo": [
        ("role", ("link", re.compile(r"^em processo$", re.I))),
        ("role", ("button", re.compile(r"^em processo$", re.I))),
        ("text", re.compile(r"^em processo$", re.I)),
    ],
    "rejected_only_checkbox": [
        ("label", re.compile(r"ver apenas assinaturas recusadas", re.I)),
        ("role", ("checkbox", re.compile(r"ver apenas assinaturas recusadas", re.I))),
        ("css", 'input[type="checkbox"][name*="rejected" i]'),
    ],
    "compact_list": [
        ("role", ("button", re.compile(r"^lista compacta$", re.I))),
        ("role", ("radio", re.compile(r"^lista compacta$", re.I))),
        ("label", re.compile(r"^lista compacta$", re.I)),
        ("text", re.compile(r"^lista compacta$", re.I)),
    ],
    "pending_status": [
        ("text", re.compile(r"^(em andamento|aguardando assinatura|pendente|in progress)$", re.I)),
        ("css", '[class*="status" i], [data-testid*="status" i], [class*="badge" i]'),
    ],
    "envelope_id": [
        ("css", '[data-envelope-id], [data-testid*="envelope-id" i], a[href*="/envelopes/"], a[href*="/documents/"]'),
        ("xpath", '//*[@data-envelope-id] | //a[contains(@href,"envelope")]'),
    ],
}

SAFE_UI_LABEL = re.compile(
    r"^(entrar|acessar|login|sign in|sair|logout|novo envelope|novo documento|adicionar envelope|"
    r"\+?\s*adicionar documentos|signat.rio novo|adicionar signat.rio|adicionar participante|"
    r"selecionar arquivo|adicionar arquivo|upload|arraste e solte os documentos aqui|"
    r"avan.ar|continuar|pr.ximo|next|nome|nome completo|nome do signat.rio|signat.rio|participante|"
    r"e-?mail|e-?mail do signat.rio|senha|password|c.digo de verifica..o|assunto|"
    r"assunto personalizado do e-mail|digite o assunto do e-mail aqui|"
    r"mensagem|mensagem do e-mail|digite sua mensagem aqui\.?|enviar|enviar documento|enviar documentos|"
    r"enviar envelope|enviar para assinatura|disparar|a cada 3 dias|enviar lembretes automaticamente|"
    r"assinado|finalizado|em andamento|cancelado|recusado|ver apenas assinaturas recusadas|"
    r"status|salvar|cancelar|confirmar|pasta|pasta atual|documentos|lista compacta|menu)(\s*[:*])?$",
    re.I,
)
PERSONAL_PATTERN = re.compile(r"@|\b\d{3}[. -]?\d{3}[. -]?\d{3}[- .]?\d{2}\b|\b\d{10,13}\b")


def log(message: str, count: int | None = None) -> None:
    suffix = f": {count}" if count is not None else ""
    print(f"[worker] {message}{suffix}", flush=True)


def parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


class TursoRow:
    def __init__(self, columns: list[str], values: list[Any]):
        self._columns = columns
        self._values = values
        self._index = {name: index for index, name in enumerate(columns)}

    def __getitem__(self, key: int | str) -> Any:
        return self._values[key] if isinstance(key, int) else self._values[self._index[key]]

    def __len__(self) -> int:
        return len(self._values)


class TursoCursor:
    def __init__(self, rows: list[TursoRow], rowcount: int = -1, lastrowid: int | None = None):
        self._rows = rows
        self._position = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self) -> TursoRow | None:
        if self._position >= len(self._rows):
            return None
        row = self._rows[self._position]
        self._position += 1
        return row

    def fetchall(self) -> list[TursoRow]:
        rows = self._rows[self._position:]
        self._position = len(self._rows)
        return rows


def encode_turso_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"type":"null"}
    if isinstance(value, bool):
        return {"type":"integer", "value":"1" if value else "0"}
    if isinstance(value, int):
        return {"type":"integer", "value":str(value)}
    if isinstance(value, float):
        return {"type":"float", "value":value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type":"blob", "base64":base64.b64encode(bytes(value)).decode("ascii")}
    return {"type":"text", "value":str(value)}


def decode_turso_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    value_type = value.get("type")
    raw = value.get("value")
    if value_type == "null":
        return None
    if value_type == "integer":
        return int(raw)
    if value_type == "float":
        return float(raw)
    if value_type == "blob":
        return base64.b64decode(value.get("base64", ""))
    return raw


class TursoConnection:
    """Small urllib-only adapter for the Turso Hrana HTTP pipeline."""

    def __init__(self, url: str, token: str):
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://"):]
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError("TURSO_URL precisa usar libsql:// ou https://")
        path = parsed.path.rstrip("/")
        if not path.endswith("/v2/pipeline"):
            path += "/v2/pipeline"
        self.pipeline_url = parsed._replace(path=path, query="", fragment="").geturl()
        self.token = token
        self.closed = False

    def execute(self, sql: str, parameters: Any = ()) -> TursoCursor:
        if self.closed:
            raise RuntimeError("Conexão Turso fechada.")
        if parameters is None:
            parameters = ()
        if isinstance(parameters, dict):
            raise RuntimeError("Parâmetros nomeados não são suportados pelo worker Turso.")
        statement = {"sql":sql, "args":[encode_turso_value(value) for value in parameters], "want_rows":True}
        body = json.dumps({"requests":[{"type":"execute", "stmt":statement}, {"type":"close"}]}).encode("utf-8")
        request = Request(self.pipeline_url, data=body, headers={"Authorization":f"Bearer {self.token}", "Content-Type":"application/json"}, method="POST")
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            raise RuntimeError(f"Turso HTTP Pipeline retornou HTTP {error.code}.") from None
        except (URLError, TimeoutError, json.JSONDecodeError):
            raise RuntimeError("Falha de conexão ou resposta inválida no Turso HTTP Pipeline.") from None

        results = payload.get("results") or []
        if not results:
            raise RuntimeError("Turso HTTP Pipeline não retornou resultado.")
        outcome = results[0]
        if outcome.get("type") == "error":
            raise RuntimeError("Turso HTTP Pipeline rejeitou a instrução SQL.")
        response_data = outcome.get("response") or {}
        if response_data.get("type") == "error":
            raise RuntimeError("Turso HTTP Pipeline rejeitou a instrução SQL.")
        result = response_data.get("result") or {}
        columns = [str(column.get("name") or "") for column in result.get("cols") or []]
        rows = [TursoRow(columns, [decode_turso_value(cell) for cell in row]) for row in result.get("rows") or []]
        rowcount = int(result.get("affected_row_count", -1) or 0)
        raw_lastrowid = result.get("last_insert_rowid")
        lastrowid = int(raw_lastrowid) if raw_lastrowid is not None else None
        return TursoCursor(rows, rowcount, lastrowid)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def connect_db() -> sqlite3.Connection | TursoConnection:
    configured_url = (os.getenv("TURSO_URL") or os.getenv("TURSO_DATABASE_URL") or "").strip()
    if configured_url.startswith(("libsql://", "https://", "http://")):
        token = os.getenv("TURSO_TOKEN") or os.getenv("TURSO_AUTH_TOKEN")
        if not token:
            raise RuntimeError("TURSO_TOKEN ou TURSO_AUTH_TOKEN é necessário para conectar ao Turso.")
        return TursoConnection(configured_url, token)
    if configured_url and not configured_url.startswith("file:"):
        raise RuntimeError("Esquema de TURSO_URL não suportado.")
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def ensure_worker_columns(connection: sqlite3.Connection) -> None:
    if isinstance(connection, TursoConnection):
        # Node ensureTables() applies the shared Turso schema/migrations before starting this worker.
        return
    columns = {
        "prebendas_mensais": {"clicksign_envelope_id": "TEXT"},
        "controle_robo": {
            "modo_visivel": "INTEGER DEFAULT 1",
            "acao_pendente": "TEXT",
            "status": "TEXT DEFAULT 'PAUSADO'",
            "competencia_id": "INTEGER",
            "parar_ate_linha": "INTEGER",
            "continuar_no_erro": "INTEGER DEFAULT 1",
        },
    }
    for table, definitions in columns.items():
        existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        for column, definition in definitions.items():
            if column not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    connection.commit()


def query_control(connection: sqlite3.Connection) -> sqlite3.Row | None:
    return connection.execute("SELECT * FROM controle_robo WHERE id=1").fetchone()


def get_competency(connection: sqlite3.Connection, competency_id: int | None) -> sqlite3.Row | None:
    if competency_id:
        return connection.execute("SELECT * FROM competencias WHERE id=?", (competency_id,)).fetchone()
    return connection.execute("SELECT * FROM competencias ORDER BY ano DESC,id DESC LIMIT 1").fetchone()


def locator_candidates(scope: Page | Locator, key: str, allow_hidden: bool = False) -> Locator | None:
    for kind, value in SELECTORS[key]:
        try:
            if kind == "label":
                candidate = scope.get_by_label(value, exact=False)
            elif kind == "placeholder":
                candidate = scope.get_by_placeholder(value, exact=False)
            elif kind == "role":
                role, name = value
                candidate = scope.get_by_role(role, name=name, exact=False)
            elif kind == "text":
                candidate = scope.get_by_text(value, exact=False)
            else:
                candidate = scope.locator(value if kind == "css" else f"xpath={value}")
            if candidate.count() > 0:
                first = candidate.first
                if allow_hidden or first.is_visible():
                    return first
        except Exception:
            continue
    return None


def click_first(scope: Page | Locator, key: str, optional: bool = False) -> bool:
    target = locator_candidates(scope, key)
    if target is None:
        if optional:
            return False
        raise RuntimeError("seletor ausente")
    target.click(timeout=12_000)
    return True


def fill_first(scope: Page | Locator, key: str, value: str, optional: bool = False) -> bool:
    target = locator_candidates(scope, key)
    if target is None:
        if optional:
            return False
        raise RuntimeError("campo ausente")
    target.fill(value, timeout=12_000)
    return True


def wait_for_candidate(scope: Page | Locator, key: str, timeout_ms: int = 15_000) -> Locator | None:
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        target = locator_candidates(scope, key)
        if target is not None:
            return target
        try:
            scope.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
    return None


def is_clicksign_app(page: Page) -> bool:
    parsed = urlparse(page.url)
    return parsed.hostname == "app.clicksign.com" and (parsed.path == "/app" or parsed.path.startswith("/app/"))


def fechar_modais_promocionais(page: Page) -> bool:
    deadline = time.monotonic() + 1.5
    clicked = False
    close_selectors = [
        "button.appcues-button-close",
        '[role="dialog"] [data-testid*="close" i], [aria-modal="true"] [data-testid*="close" i]',
        '[role="dialog"] button[aria-label*="fechar" i], [role="dialog"] button[aria-label*="close" i]',
        '[aria-modal="true"] button[aria-label*="fechar" i], [aria-modal="true"] button[aria-label*="close" i]',
        '[role="dialog"] button[title*="fechar" i], [role="dialog"] button[title*="close" i]',
        '[aria-modal="true"] button[title*="fechar" i], [aria-modal="true"] button[title*="close" i]',
    ]
    for selector in close_selectors:
        if time.monotonic() >= deadline:
            break
        try:
            candidates = page.locator(selector)
            for index in range(min(candidates.count(), 5)):
                candidate = candidates.nth(index)
                if not candidate.is_visible():
                    continue
                candidate.click(timeout=max(50, min(300, int((deadline - time.monotonic()) * 1000))))
                clicked = True
                page.wait_for_timeout(80)
                break
            if clicked:
                break
        except Exception:
            continue

    if not clicked and time.monotonic() < deadline:
        dialogs = page.locator('[role="dialog"], [aria-modal="true"], .appcues-modal, [data-testid*="modal" i]')
        try:
            for dialog_index in range(min(dialogs.count(), 4)):
                if time.monotonic() >= deadline:
                    break
                dialog = dialogs.nth(dialog_index)
                if not dialog.is_visible():
                    continue
                buttons = dialog.locator("button")
                for button_index in range(min(buttons.count(), 20)):
                    remaining_ms = int((deadline - time.monotonic()) * 1000)
                    if remaining_ms <= 0:
                        break
                    button = buttons.nth(button_index)
                    if not button.is_visible():
                        continue
                    label = " ".join((button.get_attribute("aria-label") or "", button.get_attribute("title") or "").split())
                    text = " ".join((button.inner_text(timeout=max(1, min(100, remaining_ms))) or "").split())
                    if re.search(r"fechar|close", label, re.I) or text.casefold() in {"×", "x"}:
                        remaining_ms = int((deadline - time.monotonic()) * 1000)
                        if remaining_ms <= 0:
                            break
                        button.click(timeout=max(1, min(300, remaining_ms)))
                        clicked = True
                        break
                if clicked:
                    break
        except Exception:
            pass

    try:
        overlay = page.locator('[role="dialog"]:visible, [aria-modal="true"]:visible, .appcues-modal:visible, [data-testid*="modal" i]:visible')
        if overlay.count() and time.monotonic() < deadline:
            page.keyboard.press("Escape")
            clicked = True
    except Exception:
        pass
    return clicked


def is_signin_page(page: Page) -> bool:
    parsed = urlparse(page.url)
    return parsed.hostname == "app.clicksign.com" and parsed.path.rstrip("/").endswith(("signin", "sign-in"))


def wait_for_app_page(page: Page, timeout_ms: int = 20_000) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if is_clicksign_app(page):
            return True
        try:
            page.wait_for_timeout(250)
        except Exception:
            time.sleep(0.25)
    return is_clicksign_app(page)


def login_if_needed(page: Page, email: str, password: str) -> None:
    if is_clicksign_app(page):
        fechar_modais_promocionais(page)
        return
    email_field = locator_candidates(page, "login_email")
    password_field = locator_candidates(page, "login_password")
    if email_field is None and password_field is None:
        return
    if email_field is not None:
        if not email:
            raise RuntimeError("credencial de e-mail necessária")
        email_field.fill(email, timeout=12_000)
        page.wait_for_timeout(500)
        if password_field is None:
            accessed_password = click_first(page, "login_access_password", optional=True)
            if not accessed_password:
                click_first(page, "login_continue", optional=True)
            password_field = wait_for_candidate(page, "login_password", 20_000)
    if password_field is not None:
        if not password:
            raise RuntimeError("credencial de senha necessária")
        password_field.fill(password, timeout=12_000)
        click_first(page, "login_submit")
    try:
        page.wait_for_load_state("networkidle", timeout=15_000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(1200)
    if not wait_for_app_page(page, 20_000):
        raise RuntimeError("redirecionamento para o painel não foi concluído")
    fechar_modais_promocionais(page)


def safe_url_for_log(value: str) -> str:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.hostname:
        return "URL indisponível"
    static_segments = {"signin", "sign-in", "login", "app", "dashboard", "documents", "envelopes", "folders", "home", "settings", "signatures"}
    path = "/".join(segment if segment.casefold() in static_segments else "[redacted]" for segment in parsed.path.split("/") if segment)
    return f"{parsed.scheme}://{parsed.hostname}/{path}" if path else f"{parsed.scheme}://{parsed.hostname}/"


def safe_error_text(error: Exception, *secrets: str) -> str:
    message = str(error)
    for secret in secrets:
        if secret:
            message = re.sub(re.escape(secret), "[redacted]", message, flags=re.I)
    message = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email redigido]", message)
    message = PERSONAL_PATTERN.sub("[dado redigido]", message)
    message = re.sub(r"(?i)(https?://[^\s?]+)\?[^\s]+", r"\1?[consulta redigida]", message)
    message = re.sub(r"https?://[^\s\]\[()<>\"']+", lambda match: safe_url_for_log(match.group(0)), message, flags=re.I)
    return f"{type(error).__name__}: {message[:500]}"


def interactive_map_login(page: Page, login_url: str, email: str, password: str) -> None:
    if is_clicksign_app(page):
        print("[1/4] Sessão Clicksign ativa no Chrome; usando a aba existente.", flush=True)
        fechar_modais_promocionais(page)
        email_field = None
        password_field = None
    else:
        print("[1/4] Abrindo URL...", flush=True)
        try:
            if not is_signin_page(page):
                page.goto(login_url or "https://app.clicksign.com/signin", wait_until="domcontentloaded", timeout=45_000)
            try:
                page.wait_for_load_state("networkidle", timeout=15_000)
            except PlaywrightTimeoutError:
                pass
        except Exception as error:
            print(f"Erro técnico ao abrir URL: {safe_error_text(error, email, password)}", flush=True)
        email_field = locator_candidates(page, "login_email")
        password_field = locator_candidates(page, "login_password")
    print("[2/4] Preenchendo e-mail...", flush=True)
    try:
        if email_field is not None and email:
            email_field.fill(email, timeout=12_000)
            page.wait_for_timeout(500)
        elif email_field is None:
            print("[2/4] Campo de e-mail não visível; sessão existente ou próxima etapa.", flush=True)
        else:
            print("[2/4] CLICKSIGN_EMAIL não configurado; preenchimento automático ignorado.", flush=True)

        if email_field is not None and password_field is None:
            accessed_password = click_first(page, "login_access_password", optional=True)
            if not accessed_password:
                click_first(page, "login_continue", optional=True)
            password_field = wait_for_candidate(page, "login_password", 20_000)

        print("[3/4] Preenchendo senha...", flush=True)
        if password_field is not None and password:
            password_field.fill(password, timeout=12_000)
            click_first(page, "login_submit")
            try:
                page.wait_for_load_state("networkidle", timeout=15_000)
            except PlaywrightTimeoutError:
                pass
            wait_for_app_page(page, 20_000)
            if is_clicksign_app(page):
                fechar_modais_promocionais(page)
        elif password_field is not None:
            print("[3/4] CLICKSIGN_PASSWORD não configurado; conclua manualmente.", flush=True)
        else:
            print("[3/4] Campo de senha não visível; login/2FA pode exigir ação manual.", flush=True)
    except Exception as error:
        print(f"Erro técnico durante login: {safe_error_text(error, email, password)}", flush=True)

    print(f"[4/4] URL atual após login: {safe_url_for_log(page.url)}", flush=True)
    try:
        map_page(page)
    except Exception as error:
        print(f"Erro técnico ao listar controles: {safe_error_text(error, email, password)}", flush=True)
    try:
        input("Navegador aberto para conferência. Conclua o login/código 2FA se necessário e pressione ENTER aqui no terminal para salvar a sessão e fechar...")
        if is_clicksign_app(page):
            map_page(page)
    except EOFError:
        print("Entrada interativa indisponível; aguardando conclusão manual do login por até 30 segundos.", flush=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not is_clicksign_app(page):
            time.sleep(2)
        if is_clicksign_app(page):
            print(f"Painel aberto: {safe_url_for_log(page.url)}", flush=True)
            try:
                map_page(page)
            except Exception as error:
                print(f"Erro técnico ao listar controles da sessão: {safe_error_text(error, email, password)}", flush=True)
        else:
            print("Login manual não concluído no tempo disponível.", flush=True)


def find_chrome_executable() -> Path | None:
    candidates = [
        Path(os.getenv("PROGRAMFILES") or r"C:\Program Files") / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.getenv("PROGRAMFILES(X86)") or r"C:\Program Files (x86)") / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe")
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def obter_contexto_e_pagina(playwright: Playwright):
    cdp_url = os.getenv("CHROME_CDP_URL", DEFAULT_CDP_URL).strip() or DEFAULT_CDP_URL
    parsed = urlparse(cdp_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 9222
    try:
        browser = playwright.chromium.connect_over_cdp(cdp_url, timeout=2_000)
    except Exception:
        executable = find_chrome_executable()
        if executable is None:
            print("Google Chrome não foi localizado. Abra iniciar_chrome_clicksign.bat e tente novamente.", flush=True)
            return None
        profile = ROOT / ".chrome-clicksign"
        command = [
            str(executable),
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "https://app.clicksign.com/signin",
        ]
        try:
            creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation_flags)
        except Exception as error:
            print(f"Não foi possível iniciar o Chrome ({type(error).__name__}). Abra iniciar_chrome_clicksign.bat manualmente.", flush=True)
            return None

        deadline = time.monotonic() + 10
        browser = None
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((host, port), timeout=0.4):
                    pass
                browser = playwright.chromium.connect_over_cdp(cdp_url, timeout=1_500)
                break
            except Exception:
                time.sleep(0.35)
        if browser is None:
            print("Chrome não abriu a porta CDP em 10 segundos. Abra iniciar_chrome_clicksign.bat e tente novamente.", flush=True)
            return None

    if not browser.contexts:
        print("Chrome conectado, mas nenhum contexto de usuário foi disponibilizado pelo CDP.", flush=True)
        browser.close()
        return None

    context = browser.contexts[0]
    page = next((tab for tab in context.pages if is_clicksign_app(tab)), None)
    if page is None:
        page = next((tab for tab in context.pages if urlparse(tab.url).hostname == "app.clicksign.com"), None)
    if page is None:
        page = context.new_page()
    return browser, context, page


def ensure_login(page: Page, login_url: str, email: str, password: str) -> None:
    if is_clicksign_app(page):
        fechar_modais_promocionais(page)
        return
    if page.url in {"about:blank", ""}:
        page.goto(login_url or DEFAULT_CLICKSIGN_URL, wait_until="domcontentloaded", timeout=45_000)
    elif is_signin_page(page):
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeoutError:
            pass
    login_if_needed(page, email, password)
    if is_clicksign_app(page):
        fechar_modais_promocionais(page)


def extract_envelope_reference(page: Page, original_folder: str) -> str | None:
    pattern = re.compile(r"/(?:envelopes?|documents?)/([a-zA-Z0-9_-]{5,})", re.I)
    candidates = [page.url]
    for link in page.locator("a[href]").all():
        try:
            href = link.get_attribute("href")
            if href and original_folder not in href:
                candidates.append(href)
        except Exception:
            continue
    for candidate in candidates:
        match = pattern.search(candidate)
        if match:
            return match.group(1)
    target = locator_candidates(page, "envelope_id")
    if target is not None:
        for attribute in ("data-envelope-id", "data-testid", "href"):
            try:
                value = target.get_attribute(attribute)
                if value:
                    match = pattern.search(value)
                    if match:
                        return match.group(1)
                    if attribute == "data-envelope-id" and re.fullmatch(r"[a-zA-Z0-9_-]{5,}", value):
                        return value
            except Exception:
                pass
    return page.url if page.url and page.url != original_folder else None


def set_email_authentication(page: Page) -> None:
    target = locator_candidates(page, "email_token_auth")
    if target is None:
        return
    try:
        if target.get_attribute("type") == "radio":
            target.check(timeout=5_000)
        elif target.get_attribute("role") == "option":
            target.click(timeout=5_000)
        elif target.evaluate("element => element.tagName.toLowerCase()") == "select":
            for option in target.locator("option").all():
                if re.search(r"e-?mail|token", option.inner_text(), re.I):
                    target.select_option(value=option.get_attribute("value"), timeout=5_000)
                    break
        else:
            target.click(timeout=5_000)
    except Exception:
        pass


def select_current_folder(page: Page, folder_reference: str) -> None:
    if not folder_reference:
        return
    parsed = urlparse(folder_reference)
    desired = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]) if parsed.scheme else folder_reference.strip()
    dropdown = locator_candidates(page, "folder_current")
    if dropdown is None:
        return
    try:
        tag_name = dropdown.evaluate("element => element.tagName.toLowerCase()")
        if tag_name == "select":
            for option in dropdown.locator("option").all():
                label = option.inner_text().strip()
                option_value = option.get_attribute("value") or ""
                if desired.lower() in label.lower() or (parsed.scheme and folder_reference.rstrip("/") in option_value):
                    dropdown.select_option(value=option_value, timeout=5_000)
                    return
        else:
            dropdown.click(timeout=5_000)
            option = page.get_by_role("option", name=re.compile(re.escape(desired), re.I)).first
            if option.count() and option.is_visible():
                option.click(timeout=5_000)
    except Exception:
        # Direct navigation to the configured folder remains the safe fallback.
        return


def ensure_reminders(page: Page) -> None:
    checkbox = locator_candidates(page, "reminder_checkbox")
    if checkbox is not None:
        try:
            if not checkbox.is_checked():
                checkbox.check(timeout=5_000)
        except Exception:
            pass
    frequency = locator_candidates(page, "reminder_frequency")
    if frequency is not None:
        try:
            if frequency.evaluate("element => element.tagName.toLowerCase()") == "select":
                for option in frequency.locator("option").all():
                    if re.search(r"a cada 3 dias", option.inner_text(), re.I):
                        frequency.select_option(value=option.get_attribute("value"), timeout=5_000)
                        break
        except Exception:
            pass


class DispatchMayHaveSucceeded(RuntimeError):
    def __init__(self, envelope_reference: str | None):
        super().__init__("confirmação de envio ambígua")
        self.envelope_reference = envelope_reference


def wait_for_dispatch_confirmation(page: Page, original_folder: str) -> str | None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        confirmation = locator_candidates(page, "send_confirmation")
        if confirmation is not None:
            try:
                confirmation_text = confirmation.inner_text(timeout=1_000)
            except Exception:
                confirmation_text = ""
            if re.search(r"documento(s)? enviado(s)?|envelope enviado|enviado para assinatura|envio realizado", confirmation_text, re.I):
                return extract_envelope_reference(page, original_folder)
        page.wait_for_timeout(500)
    reference = extract_envelope_reference(page, original_folder)
    if reference:
        return reference
    raise DispatchMayHaveSucceeded(None)


def create_envelope(page: Page, item: sqlite3.Row, competency: sqlite3.Row, pdf_path: Path, dry_run: bool) -> str | None:
    folder_reference = str(competency["clicksign_folder_url"] or "").strip()
    base_url = os.getenv("CLICKSIGN_URL", "").strip() or DEFAULT_CLICKSIGN_URL
    navigation_url = folder_reference if urlparse(folder_reference).scheme in {"http", "https"} else base_url
    if not navigation_url:
        raise RuntimeError("pasta de assinatura ausente")
    if urlparse(folder_reference).scheme in {"http", "https"} or not is_clicksign_app(page):
        page.goto(navigation_url, wait_until="domcontentloaded", timeout=45_000)
    if is_clicksign_app(page):
        fechar_modais_promocionais(page)
    click_first(page, "new_envelope")
    page.wait_for_timeout(300)
    upload = locator_candidates(page, "upload_file", allow_hidden=True)
    if upload is None:
        raise RuntimeError("upload ausente")
    upload.set_input_files(str(pdf_path), timeout=15_000)
    select_current_folder(page, folder_reference)
    click_first(page, "advance", optional=True)
    click_first(page, "add_signer", optional=True)
    fill_first(page, "signer_name", str(item["nome"] or ""))
    fill_first(page, "signer_email", str(item["email_principal"] or ""))
    set_email_authentication(page)
    click_first(page, "confirm_signer", optional=True)
    click_first(page, "advance", optional=True)
    fill_first(page, "subject", str(competency["assunto_email"] or ""), optional=True)
    fill_first(page, "message", str(competency["mensagem_email"] or ""), optional=True)
    ensure_reminders(page)
    observer_email = str(competency["email_observador"] or "").strip()
    if observer_email:
        click_first(page, "observer_section")
        fill_first(page, "observer_email", observer_email)
        added = click_first(page, "observer_add", optional=True)
        if not added:
            click_first(page, "observer_confirm")
        else:
            click_first(page, "observer_confirm", optional=True)
    if dry_run:
        return None
    dispatch_button = locator_candidates(page, "dispatch")
    if dispatch_button is None:
        raise RuntimeError("botão de envio ausente")
    try:
        dispatch_button.click(timeout=15_000)
    except Exception as error:
        raise DispatchMayHaveSucceeded(extract_envelope_reference(page, navigation_url)) from error
    return wait_for_dispatch_confirmation(page, navigation_url)


def safe_pdf_path(value: str | None) -> Path | None:
    if not value:
        return None
    base = (ROOT / "recibos").resolve()
    candidate = (ROOT / value).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate if candidate.is_file() and candidate.suffix.lower() == ".pdf" else None


def update_item_error(connection: sqlite3.Connection, item_id: int, attempts: int, code: str) -> None:
    final = attempts >= MAX_ATTEMPTS
    connection.execute(
        "UPDATE prebendas_mensais SET tentativas=?,status_envio=?,codigo_erro=?,ultimo_erro=?,instrucao_resolucao=? WHERE id=?",
        (attempts, "ERRO" if final else "PENDENTE", code, "Falha no processamento automático do Clicksign.", "Revise o PDF e os dados do signatário e tente novamente.", item_id),
    )
    connection.commit()


def process_pending(connection: sqlite3.Connection, page: Page, control: sqlite3.Row, dry_run: bool = False, only_competency: int | None = None) -> tuple[int, int]:
    competency_id = only_competency or control["competencia_id"]
    competency = get_competency(connection, int(competency_id) if competency_id else None)
    if competency is None:
        return 0, 0
    cutoff = control["parar_ate_linha"] or control["parar_na_linha"]
    continue_on_error = control["continuar_no_erro"]
    if continue_on_error is None:
        continue_on_error = 1 if control["modo_erro"] == "CONTINUAR" else 0
    rows = connection.execute(
        """SELECT p.id,p.caminho_pdf,p.ordem_linha,p.tentativas,m.nome,m.email_principal,m.situacao_ativo,m.nao_enviar_padrao
           FROM prebendas_mensais p JOIN missionarios m ON m.id=p.missionario_id
           WHERE p.competencia_id=? AND p.status_envio='PENDENTE' AND p.caminho_pdf IS NOT NULL
             AND COALESCE(m.situacao_ativo,1)=1 AND COALESCE(m.nao_enviar_padrao,0)=0
           ORDER BY p.ordem_linha ASC,p.id ASC""",
        (int(competency["id"]),),
    ).fetchall()
    processed = 0
    failed = 0
    for item in rows:
        if not dry_run:
            active_control = query_control(connection)
            if active_control is None or (active_control["status"] != "RODANDO" and int(active_control["ativo"] or 0) != 1):
                break
        line = item["ordem_linha"]
        if cutoff and line is not None and int(line) > int(cutoff):
            break
        current_attempts = int(item["tentativas"] or 0)
        if current_attempts >= MAX_ATTEMPTS:
            update_item_error(connection, int(item["id"]), current_attempts, "MAX_ATTEMPTS")
            failed += 1
            if not continue_on_error:
                break
            continue
        pdf_path = safe_pdf_path(item["caminho_pdf"])
        if pdf_path is None:
            update_item_error(connection, int(item["id"]), min(current_attempts + 1, MAX_ATTEMPTS), "PDF_INVALID")
            failed += 1
            if not continue_on_error:
                break
            continue
        success = False
        for attempt in range(current_attempts + 1, MAX_ATTEMPTS + 1):
            try:
                envelope_id = create_envelope(page, item, competency, pdf_path, dry_run)
                if dry_run:
                    processed += 1
                    success = True
                    break
                connection.execute(
                    "UPDATE prebendas_mensais SET tentativas=?,status_envio='AGUARDANDO_ASSINATURA',clicksign_envelope_id=?,data_envio=CURRENT_TIMESTAMP,codigo_erro=NULL,ultimo_erro=NULL,instrucao_resolucao=NULL WHERE id=?",
                    (attempt, envelope_id, int(item["id"])),
                )
                connection.commit()
                processed += 1
                success = True
                break
            except DispatchMayHaveSucceeded as error:
                connection.execute(
                    "UPDATE prebendas_mensais SET tentativas=?,status_envio='AGUARDANDO_ASSINATURA',clicksign_envelope_id=?,data_envio=CURRENT_TIMESTAMP,codigo_erro='CONFIRMACAO_AMBIGUA',ultimo_erro='Envio submetido; confirmação visual pendente.',instrucao_resolucao='Sincronize a pasta Clicksign antes de reenviar.' WHERE id=?",
                    (attempt, error.envelope_reference, int(item["id"])),
                )
                connection.commit()
                processed += 1
                success = True
                break
            except Exception:
                if not dry_run:
                    update_item_error(connection, int(item["id"]), attempt, "CLICKSIGN_UI_ERROR")
                if attempt == MAX_ATTEMPTS:
                    failed += 1
        if not success and not continue_on_error:
            break
    return processed, failed


def limpar_pdfs_antigos(dias: int = 90, connection: sqlite3.Connection | None = None) -> int:
    receipts_root = ROOT / "recibos"
    if not receipts_root.is_dir():
        return 0
    owns_connection = connection is None
    db = connection or connect_db()
    cutoff = time.time() - max(0, int(dias)) * 24 * 60 * 60
    removed = 0
    try:
        for path in receipts_root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".pdf":
                continue
            try:
                if path.stat().st_mtime >= cutoff:
                    continue
                relative_path = f"recibos/{path.relative_to(receipts_root).as_posix()}"
                result = db.execute(
                    "SELECT COUNT(*) AS total, SUM(CASE WHEN status_envio='ASSINADO' THEN 1 ELSE 0 END) AS assinados FROM prebendas_mensais WHERE replace(caminho_pdf, char(92), '/') = ?",
                    (relative_path,),
                ).fetchone()
                total = int(result["total"] or 0)
                signed = int(result["assinados"] or 0)
                if total == 0 or signed != total:
                    continue
                path.unlink()
                db.execute(
                    "UPDATE prebendas_mensais SET caminho_pdf=NULL WHERE replace(caminho_pdf, char(92), '/') = ? AND status_envio='ASSINADO'",
                    (relative_path,),
                )
                removed += 1
            except OSError:
                continue
        db.commit()
        return removed
    finally:
        if owns_connection:
            db.close()


def mark_robot_stopped(connection: sqlite3.Connection) -> None:
    connection.execute("UPDATE controle_robo SET status='PARADO',ativo=0,acao_pendente=NULL,atualizado_em=CURRENT_TIMESTAMP WHERE id=1")
    connection.commit()


def release_worker_lock() -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            lock = json.loads(WORKER_LOCK_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception:
            time.sleep(0.1)
            continue
        if int(lock.get("workerPid") or 0) == os.getpid():
            try:
                WORKER_LOCK_PATH.unlink()
            except FileNotFoundError:
                pass
            return
        if lock.get("workerPid") is not None:
            return
        time.sleep(0.1)


def row_matches_receipt(page_row: Locator, item: sqlite3.Row) -> bool:
    envelope_id = str(item["clicksign_envelope_id"] or "").strip()
    filename = Path(str(item["caminho_pdf"] or "")).name.strip()
    missionary_name = str(item["nome"] or "").strip()
    if not filename and not missionary_name and not envelope_id:
        return False
    try:
        text = page_row.inner_text(timeout=2_000).casefold()
        hrefs = [link.get_attribute("href") or "" for link in page_row.locator("a[href]").all()]
        if filename and filename.casefold() in text:
            return True
        if filename and any(filename.casefold() in href.casefold() for href in hrefs):
            return True
        if envelope_id:
            identifier = envelope_id.rstrip("/").rsplit("/", 1)[-1]
            if identifier and (identifier.casefold() in text or any(identifier.casefold() in href.casefold() for href in hrefs)):
                return True
        return bool(missionary_name and missionary_name.casefold() in text)
    except Exception:
        return False


def current_list_matches(page: Page, item: sqlite3.Row) -> tuple[bool, str]:
    rows = page.locator(SELECTORS["envelope_rows"][0][1])
    try:
        count = min(rows.count(), 1000)
    except Exception:
        return False, ""
    for index in range(count):
        row = rows.nth(index)
        try:
            if not row_matches_receipt(row, item):
                continue
            text = row.inner_text(timeout=2_000)
            for key, result in (("signed_status", "ASSINADO"), ("cancelled_status", "CANCELADO"), ("rejected_status", "RECUSADO")):
                status = locator_candidates(row, key)
                status_text = status.inner_text(timeout=1_000) if status is not None else ""
                if re.search(r"assinado|finalizado|conclu.do|signed|completed", status_text or text, re.I) and result == "ASSINADO":
                    return True, result
                if re.search(r"cancelad|cancelled", status_text or text, re.I) and result == "CANCELADO":
                    return True, result
                if re.search(r"recusad|rejeitad|declined", status_text or text, re.I) and result == "RECUSADO":
                    return True, result
            return True, ""
        except Exception:
            continue
    return False, ""


def click_list_section(page: Page, selector_key: str) -> bool:
    changed = click_first(page, selector_key, optional=True)
    if changed:
        page.wait_for_timeout(400)
    compact = locator_candidates(page, "compact_list")
    if compact is not None:
        try:
            compact.click(timeout=3_000)
            page.wait_for_timeout(250)
        except Exception:
            pass
    return changed


def scan_receipt_section(page: Page, pending: dict[int, sqlite3.Row], section_key: str, section_status: str) -> list[tuple[int, str]]:
    if not click_list_section(page, section_key):
        return []
    refused_only = False
    if section_status == "RECUSADO":
        refused_checkbox = locator_candidates(page, "rejected_only_checkbox")
        if refused_checkbox is not None:
            try:
                if not refused_checkbox.is_checked():
                    refused_checkbox.check(timeout=4_000)
                    page.wait_for_timeout(350)
                refused_only = refused_checkbox.is_checked()
            except Exception:
                refused_only = False
        if not refused_only:
            return []
    updates = []
    for item_id, item in list(pending.items()):
        matched, discovered_status = current_list_matches(page, item)
        if not matched:
            continue
        status = discovered_status or (section_status if section_status != "RECUSADO" or refused_only else "")
        if status:
            updates.append((item_id, status))
            pending.pop(item_id, None)
    return updates


def synchronize_signatures(connection: sqlite3.Connection, page: Page, competency_id: int | None) -> int:
    control = query_control(connection)
    selected_id = competency_id or (int(control["competencia_id"]) if control and control["competencia_id"] else None)
    competency = get_competency(connection, selected_id)
    synchronized = 0
    try:
        if not competency or not competency["clicksign_folder_url"]:
            return 0
        page.goto(str(competency["clicksign_folder_url"]), wait_until="domcontentloaded", timeout=45_000)
        if is_clicksign_app(page):
            fechar_modais_promocionais(page)
        waiting = connection.execute(
            """SELECT p.id,p.clicksign_envelope_id,p.caminho_pdf,m.nome
               FROM prebendas_mensais p JOIN missionarios m ON m.id=p.missionario_id
               WHERE p.competencia_id=? AND p.status_envio='AGUARDANDO_ASSINATURA'""",
            (int(competency["id"]),),
        ).fetchall()
        pending = {int(item["id"]):item for item in waiting}
        sections = [
            ("sidebar_finalizados", "ASSINADO"),
            ("sidebar_cancelados", "CANCELADO"),
            ("sidebar_em_processo", "RECUSADO"),
        ]
        for section_key, status in sections:
            for item_id, found_status in scan_receipt_section(page, pending, section_key, status):
                if found_status == "ASSINADO":
                    connection.execute("UPDATE prebendas_mensais SET status_envio='ASSINADO',data_assinatura=CURRENT_TIMESTAMP WHERE id=?", (item_id,))
                else:
                    connection.execute("UPDATE prebendas_mensais SET status_envio=? WHERE id=?", (found_status, item_id))
                synchronized += 1
        connection.commit()
        return synchronized
    finally:
        connection.execute("UPDATE controle_robo SET acao_pendente=NULL,atualizado_em=CURRENT_TIMESTAMP WHERE id=1 AND acao_pendente='SINCRONIZAR'")
        connection.commit()


def safe_map_text(value: str) -> str | None:
    text = " ".join((value or "").split())
    if not text or len(text) > 100 or PERSONAL_PATTERN.search(text) or not SAFE_UI_LABEL.fullmatch(text):
        return None
    return text


def map_page(page: Page) -> None:
    elements = page.evaluate(
        """() => Array.from(document.querySelectorAll('button,a,[name],[placeholder],[aria-label]')).filter(el => {
          const style = window.getComputedStyle(el);
          return el.getClientRects().length > 0 && style.visibility !== 'hidden' && style.display !== 'none';
        }).map(el => ({
          tag: el.tagName.toLowerCase(), text: el.innerText || el.textContent || '',
          name: el.getAttribute('name') || '', placeholder: el.getAttribute('placeholder') || '',
          aria: el.getAttribute('aria-label') || '', inRow: Boolean(el.closest('tr,[role=row],tbody,[role=listitem]'))
        }))"""
    )
    printed: set[tuple[str, str]] = set()
    for element in elements:
        if element["inRow"]:
            continue
        tag = element["tag"]
        label = safe_map_text(element["text"])
        if tag in {"button", "a"} and label:
            printed.add(("BUTTON" if tag == "button" else "LINK", label))
        for attr in ("name", "placeholder", "aria"):
            safe_value = safe_map_text(element[attr])
            if safe_value:
                printed.add((attr.upper(), safe_value))
    for kind, label in sorted(printed):
        print(f"{kind}: {label}")


def resolve_folder_url(connection: sqlite3.Connection, competency_id: int | None) -> str:
    competency = get_competency(connection, competency_id)
    if competency and competency["clicksign_folder_url"]:
        return str(competency["clicksign_folder_url"])
    return os.getenv("CLICKSIGN_URL", "").strip() or DEFAULT_CLICKSIGN_URL


def worker_main(args: argparse.Namespace) -> int:
    load_dotenv(ROOT / ".env")
    login_url = os.getenv("CLICKSIGN_URL", "").strip() or DEFAULT_CLICKSIGN_URL
    email = os.getenv("CLICKSIGN_EMAIL", "").strip()
    password = os.getenv("CLICKSIGN_PASSWORD", "")
    connection = connect_db()
    ensure_worker_columns(connection)
    control = query_control(connection)

    if args.sincronizar:
        selected_id = args.competencia_id or (int(control["competencia_id"]) if control and control["competencia_id"] else None)
        with sync_playwright() as playwright:
            session = obter_contexto_e_pagina(playwright)
            if session is None:
                try:
                    log("PDFs antigos removidos", limpar_pdfs_antigos(connection=connection))
                except Exception:
                    log("falha na limpeza de PDFs antigos", 1)
                mark_robot_stopped(connection)
                connection.close()
                return 1
            browser, context, page = session
            try:
                ensure_login(page, login_url, email, password)
                count = synchronize_signatures(connection, page, selected_id)
                log("assinaturas sincronizadas", count)
            except Exception:
                log("falha na sincronização", 1)
                return 1
            finally:
                try:
                    current = query_control(connection)
                    if current and (current["status"] == "RODANDO" or int(current["ativo"] or 0) == 1):
                        ensure_login(page, login_url, email, password)
                        sent, failed = process_pending(connection, page, current)
                        log("processados", sent)
                        log("falhas", failed)
                except Exception:
                    log("falha no processamento pendente", 1)
                try:
                    log("PDFs antigos removidos", limpar_pdfs_antigos(connection=connection))
                except Exception:
                    log("falha na limpeza de PDFs antigos", 1)
                mark_robot_stopped(connection)
                try:
                    browser.close()
                except Exception:
                    pass
                connection.close()
        return 0

    if args.mapear:
        map_url = login_url or DEFAULT_CLICKSIGN_URL
        with sync_playwright() as playwright:
            session = obter_contexto_e_pagina(playwright)
            if session is None:
                connection.close()
                return 1
            browser, context, page = session
            try:
                interactive_map_login(page, map_url, email, password)
            except Exception as error:
                print(f"Erro técnico ao iniciar modo de mapeamento: {safe_error_text(error, email, password)}", flush=True)
                return 1
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
                connection.close()
        return 0

    one_shot = args.enviar or args.dry_run
    if one_shot:
        with sync_playwright() as playwright:
            session = obter_contexto_e_pagina(playwright)
            if session is None:
                if args.enviar:
                    mark_robot_stopped(connection)
                connection.close()
                return 1
            browser, context, page = session
            try:
                ensure_login(page, login_url, email, password)
                state = query_control(connection)
                if state is None:
                    log("controle indisponível", 0)
                    return 1
                sent, failed = process_pending(connection, page, state, dry_run=args.dry_run, only_competency=args.competencia_id)
                log("simulados" if args.dry_run else "processados", sent)
                log("falhas", failed)
            except Exception:
                log("falha no processamento", 1)
                return 1
            finally:
                if args.enviar:
                    try:
                        current = query_control(connection)
                        if current and current["acao_pendente"] == "SINCRONIZAR":
                            ensure_login(page, login_url, email, password)
                            count = synchronize_signatures(connection, page, int(current["competencia_id"]) if current["competencia_id"] else None)
                            log("assinaturas sincronizadas", count)
                    except Exception:
                        log("falha na sincronização pendente", 1)
                    finally:
                        mark_robot_stopped(connection)
                try:
                    browser.close()
                except Exception:
                    pass
                connection.close()
        return 0

    if not login_url:
        log("CLICKSIGN_URL ausente; configure o ambiente local", 0)
        connection.close()
        return 1
    log("monitoramento iniciado; verificação a cada 3 segundos")
    try:
        with sync_playwright() as playwright:
            session = obter_contexto_e_pagina(playwright)
            if session is None:
                return 1
            browser, context, page = session
            try:
                while True:
                    try:
                        state = query_control(connection)
                        if state is None:
                            time.sleep(POLL_SECONDS)
                            continue
                        action = state["acao_pendente"]
                        if action == "SINCRONIZAR":
                            ensure_login(page, login_url, email, password)
                            count = synchronize_signatures(connection, page, int(state["competencia_id"]) if state["competencia_id"] else None)
                            log("assinaturas sincronizadas", count)
                        elif state["status"] == "RODANDO" or int(state["ativo"] or 0) == 1:
                            ensure_login(page, login_url, email, password)
                            sent, failed = process_pending(connection, page, state)
                            if sent or failed:
                                log("processados", sent)
                                log("falhas", failed)
                    except Exception:
                        log("erro temporário no ciclo do worker", 1)
                    time.sleep(POLL_SECONDS)
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except KeyboardInterrupt:
        log("worker encerrado")
    finally:
        connection.close()
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Worker local para Clicksign")
    parser.add_argument("--enviar", action="store_true", help="processa a fila uma vez")
    parser.add_argument("--sincronizar", action="store_true", help="sincroniza assinaturas uma vez")
    parser.add_argument("--dry-run", action="store_true", help="simula o fluxo sem o clique final de envio")
    parser.add_argument("--mapear", action="store_true", help="mapeia controles genéricos da pasta Clicksign")
    parser.add_argument("--competencia-id", type=int, default=None, help="seleciona a competência")
    return parser.parse_args()


if __name__ == "__main__":
    try:
        raise SystemExit(worker_main(parse_args()))
    finally:
        release_worker_lock()
